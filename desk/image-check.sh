#!/usr/bin/env bash
# The desk image's own check (.github/workflows/desk-image.yml; docs/desk-always-on.md,
# "The image: agent-desk"): inside the image, as the lab runs it (read-only but for
# /tmp and the home, not root, no capabilities, no network), bring the display
# stack up and ask each part, then take it down. Installs nothing: everything it
# needs must already be in the image.
#
#   bash /opt/desk/desk/image-check.sh
#
# A failed check names the part and exits 1.
set -uo pipefail

fail() { echo "image-check: $*" >&2; exit 1; }
pids=()
cleanup() { for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null; done; wait 2>/dev/null; }
trap cleanup EXIT

wait_for() {  # wait_for SECONDS CMD...: until CMD succeeds
  local seconds="$1"; shift
  for _ in $(seq 1 $((seconds * 4))); do "$@" >/dev/null 2>&1 && return 0; sleep 0.25; done
  return 1
}

[ "$(id -u)" = 1000 ] || fail "runs as uid $(id -u), not the desk's 1000"
[ "${DESK_KIT:-}" = /opt/desk-kit ] || fail "DESK_KIT is not /opt/desk-kit"

# The tools, already there.
for tool in Xvnc Xvfb x11vnc openbox xterm tmux xdotool xdpyinfo xsetroot pulseaudio pactl ffmpeg sox google-chrome-stable; do
  command -v "$tool" >/dev/null || fail "$tool is not in the image"
done
"$DESK_CLAUDE" --version >/dev/null || fail "the Claude CLI does not run"
"$DESK_KIT/mcp/venv/bin/python" -c 'import mcp.server.lowlevel' || fail "the MCP SDK is not in the kit"
"$DESK_KIT/venv/bin/python" -c 'import playwright.sync_api' || fail "Playwright is not in the media kit"
[ -f "$DESK_KIT/fonts/Geist.woff2" ] && [ -f "$DESK_KIT/echarts/echarts.min.js" ] || fail "Geist or ECharts is missing from the kit"
fc-list : family >/tmp/families && grep -q "Geist Mono" /tmp/families || fail "Geist Mono is not a system font"
python3 -c 'import sys; sys.path[:0] = ["/opt/desk/desk", "/opt/desk/scripts"]; import deskd, meet, livecall, voice' || fail "deskd and its modules do not import"

# KasmVNC: its Xvnc is the display, one port serves its client and its WebSocket,
# which takes an upgrade only with an Origin (deskview's proxy must send one).
# No password here (no network either): the lab's desk sets its users (deskd).
# Not root, so the X socket directory is made first (an X server only makes it as
# root); -publicIP keeps it from asking STUN servers for an address it never uses.
mkdir -p -m 1777 /tmp/.X11-unix
Xvnc :1 -geometry 1280x720 -depth 24 -interface 127.0.0.1 -websocketPort 6901 \
  -disableBasicAuth -SecurityTypes None -sslOnly 0 -httpd /usr/share/kasmvnc/www -publicIP 127.0.0.1 \
  >/tmp/xvnc.log 2>&1 &
pids+=($!)
wait_for 20 xdpyinfo -display :1 || { tail -20 /tmp/xvnc.log >&2; fail "KasmVNC's Xvnc did not answer on :1"; }
wait_for 20 curl -fsS -o /dev/null http://127.0.0.1:6901/ || { tail -20 /tmp/xvnc.log >&2; fail "KasmVNC does not serve its client on 6901"; }
upgrade=$(curl -sS -m 5 -o /dev/null -w '%{http_code}' --http1.1 \
  -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' -H 'Sec-WebSocket-Protocol: binary' \
  -H 'Origin: http://127.0.0.1:6901' \
  http://127.0.0.1:6901/websockify 2>/dev/null || true)
[ "$upgrade" = 101 ] || { tail -20 /tmp/xvnc.log >&2; fail "KasmVNC's WebSocket did not upgrade (HTTP $upgrade)"; }

# The always-on desk's two KasmVNC users, as deskd makes them (kasm_passwords, from the
# lab's generated secrets): the password file written by the image's own kasmvncpasswd,
# read on its stdin with no terminal, `viewer` without write and `pilot` with it, and an
# Xvnc on that file that upgrades each with its password and refuses a wrong one.
mkdir -p /tmp/kasm-secrets
printf 'viewer-check-%s\n' "$$" >/tmp/kasm-secrets/viewer
printf 'pilot-check-%s\n' "$$" >/tmp/kasm-secrets/pilot
python3 - <<'PY' || fail "deskd did not write KasmVNC's users"
import os, sys
sys.path[:0] = ["/opt/desk/desk", "/opt/desk/scripts"]
import deskd
path = "/tmp/kasm-check.passwd"
written = deskd.kasm_passwords("/tmp/kasm-secrets", path)
assert written == ["viewer", "pilot"], written
assert os.stat(path).st_mode & 0o777 == 0o600, oct(os.stat(path).st_mode)
users = {line.split(":")[0]: line.rsplit(":", 1)[1] for line in open(path).read().split()}
assert set(users) == {"viewer", "pilot"}, sorted(users)
assert "w" not in users["viewer"], "the viewer has no keyboard or mouse"
assert "w" in users["pilot"], "the pilot has the keyboard and mouse"
PY
Xvnc :3 -geometry 640x480 -depth 24 -interface 127.0.0.1 -websocketPort 6902 \
  -KasmPasswordFile /tmp/kasm-check.passwd -sslOnly 0 -httpd /usr/share/kasmvnc/www -publicIP 127.0.0.1 \
  >/tmp/xvnc-users.log 2>&1 &
pids+=($!)
wait_for 20 xdpyinfo -display :3 || { tail -20 /tmp/xvnc-users.log >&2; fail "KasmVNC's Xvnc with users did not answer on :3"; }
kasm_upgrade() {  # kasm_upgrade USER PASSWORD: the HTTP status of a WebSocket upgrade as USER
  curl -sS -m 5 -o /dev/null -w '%{http_code}' --http1.1 -u "$1:$2" \
    -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
    -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' -H 'Sec-WebSocket-Protocol: binary' \
    -H 'Origin: http://127.0.0.1:6902' http://127.0.0.1:6902/websockify 2>/dev/null || true
}
wait_for 20 curl -fsS -o /dev/null -u "viewer:$(cat /tmp/kasm-secrets/viewer)" http://127.0.0.1:6902/ || { tail -20 /tmp/xvnc-users.log >&2; fail "KasmVNC with users does not serve on 6902"; }
for user in viewer pilot; do
  got=$(kasm_upgrade "$user" "$(cat "/tmp/kasm-secrets/$user")")
  [ "$got" = 101 ] || { tail -20 /tmp/xvnc-users.log >&2; fail "KasmVNC refused its $user (HTTP $got)"; }
done
got=$(kasm_upgrade viewer wrong-password)
[ "$got" = 401 ] || fail "KasmVNC took a wrong password for its viewer (HTTP $got)"

# Chrome on that display, its DevTools port answering, on a profile of its own.
# Its own sandbox needs user namespaces; without them (a container with no
# capabilities, like this check's) it runs without, as deskd decides it.
sandbox=()
unshare --user --map-root-user true >/dev/null 2>&1 || sandbox=(--no-sandbox)
DISPLAY=:1 google-chrome-stable --user-data-dir=/tmp/profile --no-first-run --no-default-browser-check "${sandbox[@]}" \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --disable-gpu about:blank >/tmp/chrome.log 2>&1 &
pids+=($!)
wait_for 30 curl -fsS http://127.0.0.1:9222/json/version || { tail -20 /tmp/chrome.log >&2; fail "Chrome's DevTools port did not answer"; }

# The kept path: Xvfb and x11vnc, the VNC banner on its port.
Xvfb :2 -screen 0 1280x720x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
pids+=($!)
wait_for 20 xdpyinfo -display :2 || fail "Xvfb did not answer on :2"
x11vnc -display :2 -rfbport 5900 -localhost -forever -shared -viewonly -nopw -quiet >/tmp/x11vnc.log 2>&1 &
pids+=($!)
banner() { python3 -c 'import socket; s = socket.create_connection(("127.0.0.1", 5900), 2); s.settimeout(2); assert s.recv(12).startswith(b"RFB 003.00")'; }
wait_for 20 banner || { tail -20 /tmp/x11vnc.log >&2; fail "x11vnc did not answer the VNC banner"; }

echo "image-check: ok ($(Xvnc -version 2>&1 | grep -o 'KasmVNC [0-9]*\.[0-9]*\.[0-9]*' | head -1), $(google-chrome-stable --version), Claude Code $("$DESK_CLAUDE" --version | head -1))"
