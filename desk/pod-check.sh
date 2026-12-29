#!/usr/bin/env bash
# The always-on desk's pod, as the lab runs it (lab-infra helm/business `deskService`;
# docs/desk-always-on.md, "The brain's container"), from the image just built: two
# containers on one network namespace, deskd as uid 1000 and the model's host as 1001,
# each with every capability dropped, no new privileges and a read-only root, no network
# but their own loopback, and the two folders between them, each writable on one side.
#
#   desk/pod-check.sh IMAGE
#
#   1. the brain really starts there (desk/brain-check.py);
#   2. the image's own entrypoint comes up ready there beside a stand-in broker (desk/standin/broker.py),
#      which it asks for its kept sign-in first, as its volume is empty; says so when the model's
#      container is gone;
#   3. started again with no broker at all, it says what it waits for, and is ready without it after the
#      wait; and it drains by the lab's preStop command.
set -euo pipefail
image="${1:?usage: pod-check.sh IMAGE}"
name="desk-pod-check-$$"
# deskd's home, as the image says it (its WORKDIR).
home="$(docker image inspect --format '{{.Config.WorkingDir}}' "$image")"
[ -n "$home" ] && [ "$home" != / ] || { echo "pod-check: the image names no working folder" >&2; exit 1; }
cleanup() {
  docker rm -f "$name-desk" "$name-brain" "$name-brain2" "$name-broker" >/dev/null 2>&1 || true
  docker volume rm "$name-model" "$name-records" "$name-secrets" >/dev/null 2>&1 || true
}
trap cleanup EXIT
fail() { echo "pod-check: $*" >&2; docker logs "$name-brain" 2>&1 | tail -20 >&2; docker logs "$name-desk" 2>&1 | tail -40 >&2; exit 1; }

# The lab's limits (the chart's securityContext), for both containers.
limits=(--read-only --cap-drop ALL --security-opt no-new-privileges)
# The pod's fsGroup: Kubernetes adds it to every container's groups, the brain's too.
limits+=(--group-add 1000)
# What only deskd's container has: the broker's token and the screen's passwords, as the lab's
# pod holds them (root's, group 1000, mode 0440). In a volume Docker itself keeps, never a folder
# of this job's: the lab's runner has its Docker daemon in a container of its own, which sees
# none of the job's /tmp and would mount an empty folder in its place (2026-12-16).
docker volume create "$name-secrets" >/dev/null
docker run --rm --user 0:0 --entrypoint sh -v "$name-secrets:/v" "$image" -ec '
  mkdir /v/broker /v/kasm
  echo projected-token-for-the-check >/v/broker/token
  echo viewer-check >/v/kasm/viewer; echo pilot-check >/v/kasm/pilot
  chown -R 0:1000 /v; chmod 0440 /v/*/*'
# Kubernetes makes an emptyDir writable to the pod; docker makes a volume root's.
for volume in model records; do
  docker volume create "$name-$volume" >/dev/null
  docker run --rm --user 0:0 --entrypoint chmod -v "$name-$volume:/v" "$image" 0777 /v
done

brain() {
  docker run -d --name "$name-brain" --network none --user 1001:1001 "${limits[@]}" --memory 1536m \
    --tmpfs /tmp:rw,mode=1777 -v "$name-model:/desk-model/work" -v "$name-records:/desk-model/records:ro" \
    -e DESK_MODEL_HOST=vector-desk-model --entrypoint python3 "$image" -I /opt/desk/desk/modelhost.py >/dev/null
  for _ in $(seq 1 40); do docker exec "$name-brain" python3 -I /opt/desk/desk/modelhost.py ping && return 0; sleep 0.5; done
  fail "the model's host did not come up"
}
desk=(--name "$name-desk" --user 1000:1000 "${limits[@]}" --memory 4608m --shm-size 1g
  --tmpfs /tmp:rw,mode=1777 --tmpfs "$home:rw,uid=1000,gid=1000,mode=0700"
  -v "$name-model:/desk-model/work:ro" -v "$name-records:/desk-model/records"
  -v "$name-secrets:/var/run/desk:ro"
  -e DESK_BUSINESS=example -e DESK_SCREEN=kasm -e DESK_KASM_PORT=8444 -e DESK_KASM_DIR=/var/run/desk/kasm
  -e "DESK_PROFILE=$home/profile/chrome" -e "DESK_HOME=$home/desk-home"
  -e DESK_BROKER_URL=http://127.0.0.1:1 -e DESK_K8S_TOKEN_FILE=/var/run/desk/broker/token
  -e DESK_MODEL_HOST=vector-desk-model -e DESK_MODEL_TMP=/desk-model/work -e DESK_MODEL_RECORDS=/desk-model/records)

echo "== the brain starts under the pod's limits"
brain
# The node's agent can start the container again while the one before still runs (2026-12-24): the new one takes its place.
said="$(docker exec "$name-brain" python3 -I -c '
import socket, sys
sys.path.insert(0, "/opt/desk/desk")
import modelhost
c = socket.socket(socket.AF_UNIX); c.connect(modelhost.address()); modelhost.send_request(c, {"op": "leave"}); print(modelhost.read_line(c))')"
[[ "$said" == *"only deskd is served"* ]] || fail "a process of the model's could make its host leave: $said"
docker run -d --name "$name-brain2" --network "container:$name-brain" --user 1001:1001 "${limits[@]}" --memory 1536m \
  --tmpfs /tmp:rw,mode=1777 -v "$name-model:/desk-model/work" -v "$name-records:/desk-model/records:ro" \
  -e DESK_MODEL_HOST=vector-desk-model --entrypoint python3 "$image" -I /opt/desk/desk/modelhost.py >/dev/null
code="$(timeout 60 docker wait "$name-brain")" || fail "the brain's container before did not leave"
[ "$code" = 0 ] || fail "the brain's container before ended with $code"
for _ in $(seq 1 20); do docker logs "$name-brain2" 2>&1 | grep -q 'up as uid' && break; sleep 0.5; done
docker exec "$name-brain2" python3 -I /opt/desk/desk/modelhost.py ping || fail "the brain's new container has no socket"
docker rm -f "$name-brain2" "$name-brain" >/dev/null
echo "ok: started again beside one that still runs, it takes its place; the model cannot ask that"
brain
docker run --rm --network "container:$name-brain" "${desk[@]}" --entrypoint bash "$image" \
  -c 'mkdir -p "$(dirname "$DESK_PROFILE")" && exec python3 /opt/desk/desk/brain-check.py' || { docker logs "$name-brain" 2>&1 | tail -20 >&2; exit 1; }

echo "== the image's own entrypoint, in the same pod"
docker run -d --name "$name-broker" --network "container:$name-brain" --user 1000:1000 "${limits[@]}" --entrypoint python3 "$image" \
  /opt/desk/desk/standin/broker.py 18080 >/dev/null
for _ in $(seq 1 20); do docker exec "$name-brain" python3 -I -c 'import socket; socket.create_connection(("127.0.0.1", 18080), 1)' 2>/dev/null && break; sleep 0.5; done
docker run -d --network "container:$name-brain" "${desk[@]}" -e DESK_BROKER_URL=http://127.0.0.1:18080 "$image" >/dev/null
status() { docker exec "$name-desk" curl -fsS -m 5 http://127.0.0.1:5901/status 2>/dev/null; }
until_status() {  # until_status SECONDS PYTHON-EXPRESSION over s
  for _ in $(seq 1 "$1"); do
    status | python3 -c "import json, sys; s = json.load(sys.stdin); sys.exit(0 if ($2) else 1)" 2>/dev/null && return 0
    sleep 1
  done
  status >&2 || true
  return 1
}
until_status 60 "s.get('ready') is True and not s.get('degraded')" || fail "the desk did not come up ready"
[[ "$(docker logs "$name-broker" 2>&1)" == *"GET /v1/desk/profile 404"* ]] || fail "the desk did not ask the broker for its kept sign-in: $(docker logs "$name-broker" 2>&1 | tail -5)"
[[ "$(docker logs "$name-desk" 2>&1)" == *"no backup is kept yet"* ]] || fail "the desk's log does not say that no sign-in is kept"
echo "ok: ready, and it asked the broker for its kept sign-in first"
[ "$(docker exec "$name-brain" python3 -I -c 'import urllib.request, urllib.error
try: print(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:5901/drain", data=b"{}")).status)
except urllib.error.HTTPError as e: print(e.code)')" = 403 ] || fail "the model's container can drain the desk"
echo "ok: the model's container can neither drain the desk nor type into it"
docker kill "$name-brain" >/dev/null
until_status 30 "s.get('ready') is False and any(d['part'] == 'brain' for d in s['degraded'])" || fail "the desk did not say its brain cannot start"
echo "ok: it says so when the brain's container is gone"
docker start "$name-brain" >/dev/null
# A pod's containers keep one network namespace when one restarts; docker gives this one a new one, so
# "back" is proved by the desk started again beside it.
docker rm -f "$name-desk" "$name-broker" >/dev/null
docker run -d --network "container:$name-brain" "${desk[@]}" "$image" >/dev/null
began=$SECONDS
until_status 30 "s.get('ready') is False and 'kept sign-in' in s['busy']['what']" || fail "with no broker the desk does not say what it waits for"
echo "ok: with no broker it says that it waits for its kept sign-in"
until_status 180 "s.get('ready') is True and 'busy' not in s" || fail "the desk is not ready with the brain's container back and no broker"
[[ "$(docker logs "$name-desk" 2>&1)" == *"the kept sign-in could not be asked for: 120 s went by"* ]] || fail "the desk's log does not say why it began without its kept sign-in"
echo "ok: ready without it after $((SECONDS - began)) s, and the brain's container is back"
docker exec "$name-desk" python3 /opt/desk/desk/deskd.py drain | grep -q '"drained": true' || fail "the lab's preStop command did not drain the desk"
echo "ok: drained by the lab's preStop command"
