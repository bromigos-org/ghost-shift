#!/usr/bin/env bash
# The Lab board reads this store, end to end: the store's own image (agent-sessions:test, built
# by the step before) on a fresh database, seeded through its writers' port with a tracker pass
# and a scheduled job, and the real Lab board image (bromigOS's public
# ghcr.io/bromigos-org/bromigos-board, $BOARD_IMAGE, default :edge) with the settings and the
# token file the lab's chart gives it (helm/board: a plain root-owned file at the path
# labjobs.toml names). No fixtures and no mocks: the board's follower must read the store's
# service port (8094) with its reader token and say so in its own health route, and what it
# wrote must carry the seeded tracker items.
#
# Why: twice the board in the lab read nothing in ways the unit tests could not see (a token
# file that was a link; a datetime where the store client wanted seconds).
#
#   sessions/tests/board_e2e.sh            (needs docker, the Postgres service on 5432, and
#                                           $SUPER_DSN; CI: .github/workflows/sessions.yml)
set -euo pipefail

BOARD_IMAGE="${BOARD_IMAGE:-ghcr.io/bromigos-org/bromigos-board:edge}"
PY="${PYTHON:-python3}"
base="$(mktemp -d "${RUNNER_TEMP:-/tmp}/board-e2e.XXXXXX")"
mkdir -p "$base/config" "$base/writers" "$base/readers" "$base/keys" "$base/db" "$base/board" "$base/secrets"
cleanup() {
  docker logs board-e2e 2>&1 | tail -40 || true
  docker logs store-e2e 2>&1 | tail -20 || true
  docker rm -f board-e2e store-e2e >/dev/null 2>&1 || true
}
trap cleanup EXIT

# --- the store, as the lab runs it -------------------------------------------------------
cp sessions/config.example.json "$base/config/config.json"
for name in writer_broker writer_broker_ghosts writer_lead_example-co writer_bridge writer_publisher; do
  printf 'w%s\n' "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" > "$base/writers/$name"
done
for name in reader_board reader_bridge; do
  printf 'r%s\n' "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" > "$base/readers/$name"
done
openssl genpkey -algorithm ed25519 -out "$base/keys/resolution_key"
head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$base/db/password"
chmod -R a+rX "$base"
"$PY" - "$base/db/password" <<'PY'
import os, sys, psycopg
from psycopg import sql
password = open(sys.argv[1]).read().strip()
with psycopg.connect(os.environ["SUPER_DSN"], autocommit=True) as c:
    if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions_app'").fetchone():
        c.execute("CREATE ROLE sessions_app NOLOGIN")
    if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions'").fetchone():
        c.execute("CREATE ROLE sessions LOGIN")
    c.execute(sql.SQL("ALTER ROLE sessions PASSWORD {}").format(sql.Literal(password)))
    c.execute("GRANT sessions_app TO sessions")
    c.execute("DROP DATABASE IF EXISTS sessions_board_e2e")
    c.execute("CREATE DATABASE sessions_board_e2e OWNER sessions")
PY
docker run -d --name store-e2e --network host --read-only --cap-drop ALL --security-opt no-new-privileges \
  -e SESSIONS_DB_HOST=127.0.0.1 -e SESSIONS_DB_PORT="${DB_PORT:-5432}" -e SESSIONS_DB_NAME=sessions_board_e2e -e SESSIONS_WRITER_PORT=28091 -e SESSIONS_READER_PORT=28092 \
  -e SESSIONS_HEALTH_PORT=28093 -e SESSIONS_SERVICE_PORT=28094 -v "$base/config:/config:ro" -v "$base/writers:/writers:ro" \
  -v "$base/readers:/readers:ro" -v "$base/keys:/keys:ro" -v "$base/db:/db:ro" agent-sessions:test >/dev/null
for _ in $(seq 1 30); do
  curl -fsS -m 2 http://127.0.0.1:28093/readyz >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS -m 5 http://127.0.0.1:28093/readyz >/dev/null

# --- seed it through the writers' port, as the broker's relay does -------------------------
"$PY" - "$base/writers/writer_broker" <<'PY'
import hashlib, json, sys, urllib.request
from datetime import datetime, timedelta, timezone
now = datetime.now(timezone.utc)
day = lambda n: (now + timedelta(days=n)).strftime("%Y-%m-%d")
token = open(sys.argv[1]).read().strip()
def ev(kind, payload, anchor, session_kind, key):
    return {"type": kind, "session": {"anchor": anchor, "kind": session_kind, "title": anchor}, "occurred_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": key[0], "key": key[1]}, "class": "index", "payload": payload}
def tracker(kind, payload):
    payload = {"tracker": "plane", "project": "EX", "pass": "e2e", **payload}
    digest = hashlib.sha256(json.dumps({k: v for k, v in payload.items() if k != "pass"}, sort_keys=True).encode()).hexdigest()
    what = kind.split(".")[1]
    key = f"tracker/plane/EX/synced/{digest}" if what == "synced" else f"tracker/plane/EX/{what}/{payload[what]}/{digest}"
    return ev(kind, payload, "tracker:plane/EX", "tracker", ("tracker", key))
cycle = "77777777-7777-4777-8777-777777777771"
events = [
    tracker("tracker.cycle", {"cycle": cycle, "name": "Week of the test", "start": day(-2), "end": day(3), "total": 4, "done": 1}),
    tracker("tracker.item", {"item": "66666666-6666-4666-8666-66666666666a", "ref": "EX-12", "title": "Ship the settings page", "state": "Todo",
                             "group": "unstarted", "assignees": [{"kind": "ghost", "ghost": "deepwire", "name": None}], "due": day(1), "cycle": cycle,
                             "url": "https://tracker.example.com/ex/browse/EX-12/"}),
    tracker("tracker.synced", {"complete": True, "items": 1, "cycles": 1, "modules": 0, "timezone": "UTC"}),
]
job = {"id": "mission-control", "title": "Mission Control", "when": "daily 07:00", "timezone": "UTC", "kind": "digest", "ghost_role": "analyst",
       "ghost": "fandroid", "tools": ["github-read"], "may_file": 0, "auto_start": False, "visibility": "any", "model_tier": "local", "enabled": True}
events.append(ev("schedule.changed", job, "schedule:mission-control", "schedule",
                 ("catalog", "schedule/mission-control/" + hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest())))
req = urllib.request.Request("http://127.0.0.1:28091/v1/append", data=json.dumps({"schema": 1, "events": events}).encode(), method="POST",
                             headers={"Authorization": f"Bearer {token}", "Session-Tenant": "example-co", "Content-Type": "application/json"})
answer = json.load(urllib.request.urlopen(req, timeout=20))
statuses = [r["status"] for r in answer["receipts"]]
assert statuses == ["appended"] * len(events), answer
print(f"seeded the store: {len(events)} events")
PY

# --- the Lab board, with the chart's settings and token file -------------------------------
cat > "$base/board/server.toml" <<'TOML'
[board]
address = "board.ci.invalid"
world = "default"
actions = []
deployment = "cluster"
namespace = "board"
members = []
TOML
cat > "$base/board/labjobs.toml" <<'TOML'
[[shift]]
name = "example-co"
company = "example-co"
url = "http://store.e2e:28094"
token_file = "/run/secrets/session-store/example-co"
TOML
# helm/board mounts each company's token by subPath: a plain file, owned by root.
cp "$base/readers/reader_board" "$base/secrets/example-co"
chmod 0444 "$base/secrets/example-co" "$base/board/server.toml" "$base/board/labjobs.toml"
docker pull -q "$BOARD_IMAGE" >/dev/null
# root's file, as a Secret's is (the follower refuses a token file another user owns)
docker run --rm --user 0 --entrypoint chown -v "$base/secrets:/s" "$BOARD_IMAGE" root:root /s/example-co
docker run -d --name board-e2e --add-host store.e2e:host-gateway -p 127.0.0.1:"${BOARD_PORT:-18080}":8080 --hostname board-e2e --cap-drop ALL \
  --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add SETGID --cap-add SETUID --cap-add KILL \
  --security-opt no-new-privileges \
  -v "$base/board/server.toml:/etc/bromigos/server.toml:ro" -v "$base/board/labjobs.toml:/etc/bromigos/labjobs.toml:ro" \
  -v "$base/secrets/example-co:/run/secrets/session-store/example-co:ro" "$BOARD_IMAGE" >/dev/null

# --- the board must say it read the store, and what it wrote must carry the tracker --------
ok=""
for _ in $(seq 1 60); do
  health="$(curl -sS -m 3 http://127.0.0.1:"${BOARD_PORT:-18080}"/api/health 2>/dev/null || true)"
  if printf '%s' "$health" | "$PY" -c 'import json,sys; d=json.load(sys.stdin); r={s["company"]: s for s in d["stores"]}; sys.exit(0 if r.get("example-co",{}).get("state")=="ok" else 1)' 2>/dev/null; then
    ok=1; break
  fi
  sleep 2
done
if [ -z "$ok" ]; then
  echo "::error::the Lab board never read the store: /api/health said ${health:-nothing}"
  docker exec board-e2e sh -c 'grep -h "follow" /var/log/*.log 2>/dev/null | tail -5' || true
  exit 1
fi
curl -fsS -m 3 http://127.0.0.1:"${BOARD_PORT:-18080}"/api/metrics | grep -q '^bromigos_board_store_read_ok{company="example-co"} 1$'
docker exec board-e2e sh -c 'cat "$(find / -xdev -name overview.json -path "*bromigos*" 2>/dev/null | head -1)"' > "$base/overview.json"
# A heredoc, not -c '...': an apostrophe in a -c program ends it early, and what is left of the
# program runs without its checks and exits 0 (this check passed that way once, unchecked).
"$PY" - "$base/overview.json" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1]))
got = next(s["got"] for s in doc["stores"] if s.get("state") == "ok")
items = got["calendar"]["items"]
# the seeded ticket due date: its own line, or folded into its day line (the service port has no person)
assert any(i["kind"] == "due" and (i.get("ref") == "EX-12" or "EX-12" in (i.get("refs") or []) or i.get("title") == "1 ticket due") for i in items), items
assert any(i["kind"] == "cycle_end" for i in items), items
assert any(i["kind"] == "run" and i.get("schedule_id") == "mission-control" for i in items), items
print("the board read the store: health ok, the tracker due date and cycle end, the scheduled job")
PY
echo "board_e2e: every check ran"
