#!/usr/bin/env bash
# VECTOR's desk: the tools of its machine (docs/desk.md), installed at the
# start of the desk job on the business lane's desk pool (GitHub's public
# runner image, with sudo inside the pod's own virtual machine), like the
# media kit (shell/ensure-media.sh, which this runs too).
#
#   Xvfb, openbox   a real desktop on a virtual display (X11: mature capture,
#                   and what Meet's Present picks up in step 2)
#   xterm, tmux     the terminal people see; the brain types into tmux
#   x11vnc          the display as VNC, twice: a view-only port and a
#                   control port, both reachable only from the live view's
#                   pod (helm/business, the desk's network policy)
#   Google Chrome   the browser people see (Meet needs Chrome, not the
#                   headless shell). From Google's apt repository, its key
#                   checked against Google's published fingerprint
#   pulseaudio      virtual speakers and microphone (step 3)
#   the media kit   ffmpeg, fonts, Playwright (shell/ensure-media.sh)
#   the MCP SDK     for the desk's and the ghosts' MCP servers, in <prefix>/mcp
#                   (scripts/ensure-mcp.sh)
#   desk-model      the model's own user (desk/modeluser.py): VECTOR's brain
#                   and its tools run as it and read nothing of deskd's. The
#                   user that runs deskd may run commands as it (sudo, no
#                   password) and gets no other right; desk-model has none.
#   Chrome's policy the desk's browser opens no file dialog and no local
#                   file, page source or DevTools page (a managed policy):
#                   what the model clicks and types reaches no file of deskd's
#
#   desk/ensure-desk.sh <prefix>
#
# A tool that is already there is not installed again. Nothing here opens a
# window anywhere but the desk's own virtual display.
set -euo pipefail

prefix="${1:-}"
if [ -z "$prefix" ] || [ "$#" -ne 1 ]; then
  echo "usage: ensure-desk.sh <prefix>" >&2
  exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sudo=""
if [ "$(id -u)" != 0 ]; then
  sudo="sudo"
fi

# Google's Linux package signing key (https://www.google.com/linux/linux_signing_key.pub),
# by the fingerprint Google publishes for it.
GOOGLE_KEY_FINGERPRINT="EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796"

packages=()
command -v Xvfb >/dev/null 2>&1 || packages+=(xvfb xauth)
command -v openbox >/dev/null 2>&1 || packages+=(openbox)
command -v xterm >/dev/null 2>&1 || packages+=(xterm)
command -v tmux >/dev/null 2>&1 || packages+=(tmux)
command -v x11vnc >/dev/null 2>&1 || packages+=(x11vnc)
command -v xdotool >/dev/null 2>&1 || packages+=(xdotool)
command -v xsetroot >/dev/null 2>&1 || packages+=(x11-xserver-utils)
command -v pulseaudio >/dev/null 2>&1 || packages+=(pulseaudio pulseaudio-utils)
command -v gpg >/dev/null 2>&1 || packages+=(gnupg)
command -v curl >/dev/null 2>&1 || packages+=(curl)
command -v sudo >/dev/null 2>&1 || packages+=(sudo)
if [ "${#packages[@]}" -gt 0 ]; then
  echo "desk: installing ${packages[*]}"
  $sudo apt-get update -qq
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}" >/dev/null
fi

if ! command -v google-chrome-stable >/dev/null 2>&1; then
  echo "desk: installing Google Chrome from Google's apt repository"
  key="$(mktemp)"
  curl -fsSL --retry 3 https://dl.google.com/linux/linux_signing_key.pub -o "$key"
  found="$(gpg --show-keys --with-colons "$key" 2>/dev/null | awk -F: '$1 == "fpr" { print $10 }' | tr -d '\n')"
  case "$found" in
    *"$GOOGLE_KEY_FINGERPRINT"*) ;;
    *) echo "desk: Google's signing key does not have the published fingerprint; not installing Chrome" >&2; exit 1 ;;
  esac
  $sudo install -d -m 0755 /etc/apt/keyrings
  gpg --dearmor < "$key" | $sudo tee /etc/apt/keyrings/google-linux.gpg >/dev/null
  rm -f "$key"
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/google-linux.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
    | $sudo tee /etc/apt/sources.list.d/google-chrome.list >/dev/null
  $sudo apt-get update -qq
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends google-chrome-stable >/dev/null
fi

# Geist and Geist Mono, the Ghost UI's faces (https://github.com/vercel/geist-font release 1.9.1,
# SIL OFL 1.1, checked against its SHA-256): the web fonts for VECTOR's page, and the TTFs for the
# desktop (the terminal is set in Geist Mono).
GEIST_URL="https://github.com/vercel/geist-font/releases/download/v1.9.1/geist-font-v1.9.1.zip"
GEIST_SHA256="f1194047382839bb3ad76a82b43694083cbb56201b2791d420282376fd592506"
if [ ! -f "$prefix/fonts/Geist.woff2" ]; then
  command -v unzip >/dev/null 2>&1 || { $sudo apt-get update -qq; $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends unzip >/dev/null; }
  work="$(mktemp -d)"
  curl -fsSL --retry 3 "${GEIST_FROM:-$GEIST_URL}" -o "$work/geist.zip"
  echo "$GEIST_SHA256  $work/geist.zip" | sha256sum -c - >/dev/null
  unzip -q "$work/geist.zip" -d "$work"
  mkdir -p "$prefix/fonts" "$HOME/.local/share/fonts"
  cp "$work/geist-font/Geist/webfonts/Geist[wght].woff2" "$prefix/fonts/Geist.woff2"
  cp "$work/geist-font/GeistMono/webfonts/GeistMono[wght].woff2" "$prefix/fonts/GeistMono.woff2"
  cp "$work/geist-font/OFL.txt" "$prefix/fonts/OFL.txt"
  cp "$work"/geist-font/Geist/ttf/Geist-*.ttf "$work"/geist-font/GeistMono/ttf/GeistMono-*.ttf "$HOME/.local/share/fonts/"
  fc-cache -f >/dev/null 2>&1 || true
  rm -rf "$work"
fi

# ECharts for living pages' charts (https://github.com/apache/echarts, npm package 5.6.0,
# Apache-2.0, checked against its SHA-256): the one built file, its licence and notice.
ECHARTS_URL="https://registry.npmjs.org/echarts/-/echarts-5.6.0.tgz"
ECHARTS_SHA256="e1b82487dd7f8d9f0438eec1f1433051148e0095ac7a15d4db890afda45cf610"
if [ ! -f "$prefix/echarts/echarts.min.js" ]; then
  work="$(mktemp -d)"
  curl -fsSL --retry 3 "$ECHARTS_URL" -o "$work/echarts.tgz"
  echo "$ECHARTS_SHA256  $work/echarts.tgz" | sha256sum -c - >/dev/null
  tar -xzf "$work/echarts.tgz" -C "$work"
  mkdir -p "$prefix/echarts"
  cp "$work/package/dist/echarts.min.js" "$work/package/LICENSE" "$work/package/NOTICE" "$prefix/echarts/"
  rm -rf "$work"
fi

# The media kit: ffmpeg (screenshots and recordings of the display), fonts,
# Playwright. One script, so the desk and a ghost's shell cannot drift.
bash "$here/../shell/ensure-media.sh" "$prefix"

# The official MCP SDK the desk's tools are served with (desk/desk_mcp.py,
# scripts/ghosts_mcp.py): its own venv, every file checked against its hash.
bash "$here/../scripts/ensure-mcp.sh" "$prefix/mcp"

# The model's own user, and the one right of deskd's user over it. In the
# desk's image this runs as root at build time, and deskd runs as `desk`.
model_user="${DESK_MODEL_USER:-desk-model}"
if [ -n "${DESK_USER:-}" ]; then
  desk_user="$DESK_USER"
elif [ "$(id -u)" = 0 ] && id -u desk >/dev/null 2>&1; then
  desk_user=desk
else
  desk_user="$(id -un)"
fi
if ! id -u "$model_user" >/dev/null 2>&1; then
  $sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$model_user"
fi
echo "$desk_user ALL=($model_user) NOPASSWD: ALL" | $sudo tee /etc/sudoers.d/desk-model >/dev/null
$sudo chmod 0440 /etc/sudoers.d/desk-model
$sudo visudo -cf /etc/sudoers.d/desk-model >/dev/null

# The desk's Chrome: no file dialog (a page's file input, Save as, Print to
# PDF would browse deskd's files) and no local file, page source or DevTools
# page. Its DevTools for deskd is a pipe (desk/devtools.py), not a page.
$sudo install -d -m 0755 /etc/opt/chrome/policies/managed
$sudo tee /etc/opt/chrome/policies/managed/desk.json >/dev/null <<'POLICY'
{"AllowFileSelectionDialogs": false, "URLBlocklist": ["file://*", "devtools://*", "view-source:*", "chrome://inspect", "chrome://inspect/*"]}
POLICY

google-chrome-stable --version
x11vnc -version 2>/dev/null | head -1 || true
echo "desk: ready"
