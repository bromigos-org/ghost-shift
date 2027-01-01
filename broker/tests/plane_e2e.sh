#!/usr/bin/env bash
# The broker against a real Plane, end to end: the Plane backend image the lab runs, on a fresh
# Postgres, Valkey and RabbitMQ with a Celery worker (Plane writes its activity log there),
# seeded with the lab's own Job scripts (the lab's helm/plane/content, vendored at a pinned SHA in
# broker/tests/plane_lab/, VENDORED.json), and then the broker's PlaneDesk driven against it
# (broker/tests/plane_e2e.py): every call it makes, answered by the real server.
#
# Why: the tracker hub's first mirror in the lab failed every item on a verb Plane does not
# serve, while the fake accepted it (#170). plane_routes.py checks the verbs; this checks the
# answers, the fields Plane keeps and the activity log the broker reads.
#
#   broker/tests/plane_e2e.sh      (needs docker and python3; CI: .github/workflows/broker.yml)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
lab="$here/plane_lab"
PY="${PYTHON:-python3}"
PORT="${PLANE_PORT:-18800}"
pin() { "$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["images"][sys.argv[2]])' "$lab/VENDORED.json" "$1"; }
PLANE="$(pin plane_backend)"; PG="$(pin postgres)"; VALKEY="$(pin valkey)"; MQ="$(pin rabbitmq)"
net="plane-e2e-$$"
base="$(mktemp -d "${RUNNER_TEMP:-/tmp}/plane-e2e.XXXXXX")"
names=(plane-e2e-api plane-e2e-worker plane-e2e-pg plane-e2e-valkey plane-e2e-mq)
cleanup() {
  status=$?
  if [ "$status" != 0 ]; then
    docker logs plane-e2e-api 2>&1 | tail -40 || true
    docker logs plane-e2e-worker 2>&1 | tail -20 || true
  fi
  if [ -n "${PLANE_E2E_KEEP:-}" ]; then echo "kept: ${names[*]} on $net, $base"; return; fi    # to look at it by hand
  docker rm -f "${names[@]}" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf "$base"
}
trap cleanup EXIT

hex() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
owner_token="plane_api_$(hex 16)"; bot_token="plane_api_$(hex 16)"; seed="$(hex 32)"
cat > "$base/plane.env" <<ENV
DATABASE_URL=postgresql://plane:plane@plane-e2e-pg:5432/plane
REDIS_URL=redis://plane-e2e-valkey:6379/
AMQP_URL=amqp://guest:guest@plane-e2e-mq:5672/
SECRET_KEY=$(hex 32)
DEBUG=0
USE_MINIO=0
API_KEY_RATE_LIMIT=6000/minute
WEB_URL=https://plane.e2e.invalid
CORS_ALLOWED_ORIGINS=https://plane.e2e.invalid
GUNICORN_WORKERS=1
ENV

docker network create "$net" >/dev/null
docker run -d --name plane-e2e-pg --network "$net" -e POSTGRES_USER=plane -e POSTGRES_PASSWORD=plane -e POSTGRES_DB=plane "$PG" >/dev/null
docker run -d --name plane-e2e-valkey --network "$net" "$VALKEY" >/dev/null
docker run -d --name plane-e2e-mq --network "$net" "$MQ" >/dev/null
# The API, as the lab's (gunicorn with uvicorn workers), after its migrations; without the
# entrypoint's object-store steps (no bucket here: nothing the broker calls stores a file).
docker run -d --name plane-e2e-api --network "$net" --env-file "$base/plane.env" -p "127.0.0.1:$PORT:8000" --entrypoint sh "$PLANE" -c \
  'python manage.py wait_for_db && python manage.py migrate --noinput >/dev/null && exec gunicorn -w 1 -k uvicorn.workers.UvicornWorker plane.asgi:application --bind 0.0.0.0:8000 --access-logfile -' >/dev/null
up=""
for _ in $(seq 1 180); do
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PORT/api/v1/users/me/" || true)"
  if [ "$code" = 401 ] || [ "$code" = 403 ]; then up=1; break; fi
  sleep 2
done
[ -n "$up" ] || { echo "::error::Plane's API never answered"; exit 1; }
# The worker writes the activity log (the broker reads who labelled or assigned an item there).
docker run -d --name plane-e2e-worker --network "$net" --env-file "$base/plane.env" --entrypoint sh "$PLANE" -c \
  'python manage.py wait_for_migrations && exec celery -A plane worker -l warning --concurrency 1' >/dev/null
echo "Plane is up on 127.0.0.1:$PORT ($PLANE)"

# --- seed it the way the lab does: helm/plane's Job scripts, unchanged ------------------------
accounts='[{"id":"deepwire","callsign":"Deepwire","role":"coder"},{"id":"fandroid","callsign":"FANDROID","role":"coder"}]'
seed_step() {
  local script="$1"; shift
  docker run --rm --network "$net" --env-file "$base/plane.env" -v "$lab:/content:ro" "$@" --entrypoint python "$PLANE" \
    manage.py shell -c "exec(open('/content/$script').read())" 2>&1 | grep -vE '^\s*$|objects imported automatically' | sed "s/^/  $script: /"
  return "${PIPESTATUS[0]}"
}
seed_step seed_people.py -e E2E_OWNER_EMAIL=owner@example.invalid -e "E2E_OWNER_TOKEN=$owner_token"
seed_step workspace.py -e WORKSPACE_SLUG=acme -e WORKSPACE_NAME=Acme -e WORKSPACE_OWNER_OF=home -e WORKSPACE_PROJECT=GHOST -e "WORKSPACE_PROJECT_NAME=Ghost work"
seed_step bots.py -e GHOSTS_WORKSPACE=acme -e GHOSTS_USERNAME=ghosts -e GHOSTS_DISPLAY_NAME=ghosts -e GHOSTS_PROJECTS=GHOST -e GHOSTS_PROJECT_ROLE=member \
  -e GHOSTS_READY_LABEL=ghost-ready -e GHOSTS_REPO_LABELS=app -e GHOSTS_VAULT_PATH=e2e -e GHOSTS_JOB=plane-e2e -e "GHOSTS_API_TOKEN=$bot_token" \
  -e "GHOSTS_ACCOUNTS=$accounts" -e "GHOSTS_TOKEN_SEED=$seed"
seed_step setup.py -e SETUP_MODE=all -e SETUP_CONTENT=/content -e SETUP_CONFIG=ghost.yaml -e SETUP_WORKSPACE=acme -e SETUP_PROJECTS=GHOST \
  -e SETUP_SHARED_BOT=ghosts -e SETUP_HOST=plane.e2e.invalid -e "SETUP_ACCOUNTS=$accounts"

# --- the broker's PlaneDesk against it ------------------------------------------------------
echo "$owner_token $bot_token" > "$base/tokens"
PLANE_E2E_URL="http://127.0.0.1:$PORT" PLANE_E2E_OWNER_TOKEN="$owner_token" PLANE_E2E_BOT_TOKEN="$bot_token" PLANE_E2E_SEED="$seed" \
  "$PY" "$here/plane_e2e.py"
# The same bot as a project admin (Bromigos's BROMI: the lab's helm/plane `ghostsBot.projectRole: admin`;
# The other company's is a member, above): a proposal moved out of the intake is accepted in place, and a
# person's accept or decline from a card is taken (above, as a member: not taken, said so).
seed_step bots.py -e GHOSTS_WORKSPACE=acme -e GHOSTS_USERNAME=ghosts -e GHOSTS_DISPLAY_NAME=ghosts -e GHOSTS_PROJECTS=GHOST -e GHOSTS_PROJECT_ROLE=admin \
  -e GHOSTS_READY_LABEL=ghost-ready -e GHOSTS_REPO_LABELS=app -e GHOSTS_VAULT_PATH=e2e -e GHOSTS_JOB=plane-e2e -e "GHOSTS_API_TOKEN=$bot_token" \
  -e "GHOSTS_ACCOUNTS=$accounts" -e "GHOSTS_TOKEN_SEED=$seed"
PLANE_E2E_PHASE=admin PLANE_E2E_URL="http://127.0.0.1:$PORT" PLANE_E2E_OWNER_TOKEN="$owner_token" PLANE_E2E_BOT_TOKEN="$bot_token" PLANE_E2E_SEED="$seed" \
  "$PY" "$here/plane_e2e.py"
# A created ticket's blockers as Plane's own blocked-by, both ways (control#5452), the bot still the admin (it accepts a proposal).
PLANE_E2E_URL="http://127.0.0.1:$PORT" PLANE_E2E_OWNER_TOKEN="$owner_token" PLANE_E2E_BOT_TOKEN="$bot_token" PLANE_E2E_SEED="$seed" \
  "$PY" "$here/plane_e2e_create_relations.py"
echo "plane_e2e: every check ran"
