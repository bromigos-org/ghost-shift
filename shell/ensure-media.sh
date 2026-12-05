#!/usr/bin/env bash
# The shell media kit's tools, installed into a prefix (docs/media.md):
#
#   ffmpeg (H.264, AAC, GIF, WebP, libass for burned-in captions, x11grab)
#   Xvfb   a virtual display, so desktop apps run and are recorded with no screen
#   fonts  DejaVu, Liberation, Noto (with colour emoji), so pages and captions
#          render as they do for people
#   Playwright (Python, exact version, every file checked against its hash)
#          and its headless Chromium, with the system libraries it needs
#   <prefix>/bin/media, the kit's command
#
#   shell/ensure-media.sh <prefix>
#
# One script for both places the kit runs, so they cannot drift: the shell
# image (shell/Dockerfile runs it as root at build time) and a business lane,
# whose runner is GitHub's public runner image with `sudo` (the agent job runs
# it when its run has a media grant; scripts/work.py). A tool that is already
# there is not installed again.
set -euo pipefail

prefix="${1:-}"
if [ -z "$prefix" ] || [ "$#" -ne 1 ]; then
  echo "usage: ensure-media.sh <prefix>" >&2
  exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sudo=""
if [ "$(id -u)" != 0 ]; then
  sudo="sudo"
fi

packages=()
command -v ffmpeg >/dev/null 2>&1 || packages+=(ffmpeg)
command -v Xvfb >/dev/null 2>&1 || packages+=(xvfb xauth)
# xclock and friends: a known desktop app for the kit's own display test.
command -v xclock >/dev/null 2>&1 || packages+=(x11-apps)
command -v fc-match >/dev/null 2>&1 || packages+=(fontconfig)
[ -e /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ] || packages+=(fonts-dejavu-core)
[ -d /usr/share/fonts/truetype/liberation ] || [ -d /usr/share/fonts/truetype/liberation2 ] || packages+=(fonts-liberation)
[ -d /usr/share/fonts/truetype/noto ] || packages+=(fonts-noto-core fonts-noto-color-emoji)
python3 -c 'import ensurepip' >/dev/null 2>&1 || packages+=(python3-venv)
# Playwright's bundled Node needs it; GitHub's runner image lacks it.
ldconfig -p 2>/dev/null | grep -q 'libatomic\.so\.1 ' || packages+=(libatomic1)
if [ "${#packages[@]}" -gt 0 ]; then
  echo "media kit: installing ${packages[*]}"
  $sudo apt-get update -qq
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}" >/dev/null
fi

mkdir -p "$prefix/bin"
if [ ! -x "$prefix/venv/bin/python" ]; then
  python3 -m venv "$prefix/venv"
fi
"$prefix/venv/bin/pip" install --quiet --disable-pip-version-check --require-hashes --only-binary=:all: -r "$here/requirements.txt"
export PLAYWRIGHT_BROWSERS_PATH="$prefix/browsers"
# The headless shell only (no full browser), with the system libraries it
# needs (Playwright asks apt for them, with sudo when not root).
if [ "$(id -u)" = 0 ]; then
  "$prefix/venv/bin/python" -m playwright install --with-deps --only-shell chromium
else
  # install-deps needs root; the browser itself goes into the prefix as this user.
  sudo env PATH="$PATH" "$prefix/venv/bin/python" -m playwright install-deps chromium >/dev/null
  "$prefix/venv/bin/python" -m playwright install --only-shell chromium
fi

# The command. The kit's code is read from this checkout (shell/shellmedia).
cat > "$prefix/bin/media" <<EOF
#!/bin/sh
PLAYWRIGHT_BROWSERS_PATH="$prefix/browsers" PYTHONPATH="$here\${PYTHONPATH:+:\$PYTHONPATH}" exec "$prefix/venv/bin/python" -m shellmedia "\$@"
EOF
chmod 755 "$prefix/bin/media"
"$prefix/bin/media" doctor
