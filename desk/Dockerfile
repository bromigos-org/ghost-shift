# VECTOR's desk, always on (docs/desk-always-on.md, "The image: agent-desk"):
# everything desk/ensure-desk.sh installs at the start of a desk job, baked in,
# so the desk starts in seconds instead of minutes. Built and pushed by
# .github/workflows/desk-image.yml, from the repository's root:
#
#   docker build -f desk/Dockerfile .
#
# One script for both places, so they cannot drift: this image runs
# desk/ensure-desk.sh itself at build time (as shell/Dockerfile runs
# shell/ensure-media.sh), after the two things it pins here by checksum and
# the script does not install:
#
#   Google Chrome   the stable .deb at a pinned version and SHA-256 (the
#                   script, which then finds Chrome there, takes Google's
#                   apt repository's newest). Google drops old versions from
#                   its pool: when the build answers 404, move both lines to
#                   the newest `Version`/`SHA256` of
#                   https://dl.google.com/linux/chrome/deb/dists/stable/main/binary-amd64/Packages
#   KasmVNC         the screen (docs/desk-always-on.md, "The screen"): its
#                   Xvnc is the X server, one port serves its client and its
#                   WebSocket. GPL-2.0, run unmodified as its own program
#                   (https://github.com/kasmtech/KasmVNC, release 1.5.2).
#                   Xvfb and x11vnc stay beside it for the kept noVNC path
#                   (DESK_SCREEN=x11vnc), from the script.
#
# And the brain: Claude Code at the version and SHA-512 agentlib/pins.py holds,
# fetched by agentlib/claude_cli.ensure_cli exactly as a job fetches it, into
# /opt/desk-kit/cli/claude (DESK_CLAUDE).
#
# Layout:
#   /opt/desk       this checkout's desk/, scripts/ (agentlib, the ghosts tool,
#                   the MCP kit's script and pins), prompts/ and shell/ (the
#                   media kit's code): deskd's ROOT is /opt/desk
#   /opt/desk-kit   DESK_KIT: the media kit (venv with Playwright and its
#                   headless shell, bin/media), the MCP SDK (mcp/venv), the
#                   Geist fonts and ECharts, the CLI
#
# The business's own files (desk.yml, business.yml) are not in the image:
# the lab mounts them. Runs as `desk` (1000:1000); only its home and the
# profile volume are written.

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

ARG CHROME_VERSION=159.0.8154.58-1
ARG KASMVNC_VERSION=1.5.2
# desk/ensure-desk.sh downloads this one, and checks it against its own pin.
ARG GEIST_FROM=https://github.com/vercel/geist-font/releases/download/v1.9.1/geist-font-v1.9.1.zip
ADD --checksum=sha256:5ab9d93f3a84a2b1d9b5f40ef0561a5f67a242c073988054654f97ba2fa98e9a \
    https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/google-chrome-stable_${CHROME_VERSION}_amd64.deb /tmp/chrome.deb
ADD --checksum=sha256:6ed957163275088a5ce52b525f82f145014e3289699d576ce26745a4249407f8 \
    https://github.com/kasmtech/KasmVNC/releases/download/v${KASMVNC_VERSION}/kasmvncserver_debian_trixie_${KASMVNC_VERSION}_amd64.deb /tmp/kasmvnc.deb

# What the script expects of GitHub's runner image and a slim Debian lacks
# (python3 and its venv, curl, gpg, unzip, certificates), the display's own
# checks (xdpyinfo: x11-utils; procps), sox for the media kit, and the two
# pinned packages with their dependencies.
RUN set -eux; \
    apt-get update -qq; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      ca-certificates curl gnupg unzip python3 python3-venv procps x11-utils sox fontconfig \
      /tmp/chrome.deb /tmp/kasmvnc.deb >/dev/null; \
    rm -f /tmp/chrome.deb /tmp/kasmvnc.deb; \
    groupadd -g 1000 desk; useradd -m -u 1000 -g 1000 -s /bin/bash desk; \
    groupadd -g 1001 desk-model; useradd -M -d /nonexistent -u 1001 -g 1001 -s /usr/sbin/nologin desk-model; \
    adduser desk ssl-cert >/dev/null 2>&1 || true

COPY desk/ /opt/desk/desk/
COPY scripts/agentlib/ /opt/desk/scripts/agentlib/
COPY scripts/ghosts_mcp.py scripts/ensure-mcp.sh scripts/mcp-requirements.txt /opt/desk/scripts/
COPY prompts/ /opt/desk/prompts/
# The board's stylesheet, VECTOR's face and the pages' shell: the live view's own.
COPY deskview/static/ /opt/desk/deskview/static/
COPY shell/ensure-media.sh shell/requirements.txt /opt/desk/shell/
COPY shell/shellmedia/ /opt/desk/shell/shellmedia/

# The desk job's own install, as root, into the kit. Then the TTFs it puts in
# root's fonts go where every user sees them, and the CLI is fetched by the
# pinned checksum.
RUN set -eux; \
    bash /opt/desk/desk/ensure-desk.sh /opt/desk-kit; \
    rm -f /etc/sudoers.d/desk-model; \
    mkdir -p /usr/local/share/fonts/geist; \
    cp /root/.local/share/fonts/Geist*.ttf /usr/local/share/fonts/geist/; \
    fc-cache -f >/dev/null; \
    cd /opt/desk/scripts && python3 -c 'from agentlib import claude_cli, pins; print(claude_cli.ensure_cli(pins.CLAUDE_CLI_VERSION, pins.CLAUDE_CLI_SHA512, "/opt/desk-kit/cli"))'; \
    /opt/desk-kit/cli/claude --version; \
    Xvnc -version 2>&1 | head -1; \
    rm -rf /var/lib/apt/lists/* /root/.cache /root/.local; \
    find /opt/desk -name __pycache__ -prune -exec rm -rf {} +; \
    chmod -R a+rX /opt/desk /opt/desk-kit

ENV DESK_KIT=/opt/desk-kit \
    DESK_CLAUDE=/opt/desk-kit/cli/claude \
    PLAYWRIGHT_BROWSERS_PATH=/opt/desk-kit/browsers \
    PATH=/opt/desk-kit/bin:/opt/desk-kit/cli:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8

# The lab runs this image twice in the desk's pod: deskd as `desk` (1000), and the
# model's host as `desk-model` (1001, `python3 -I /opt/desk/desk/modelhost.py`), each
# as Kubernetes starts it. Nobody becomes anyone here, so there is no sudo rule
# (docs/desk-always-on.md, "The brain's container").
USER 1000:1000
WORKDIR /home/desk
# 5900-5902: the kept x11vnc path's view, status and control ports; 6901:
# KasmVNC's client and WebSocket. Only the live view's pods reach them (the
# lab's network policy).
EXPOSE 5900 5901 5902 6901
# The always-on desk: deskd as the supervisor (docs/desk-always-on.md,
# "deskd as the supervisor"). Its `service` mode comes with deskd's own pull
# request; until then the image is built and tested, and nothing runs it.
ENTRYPOINT ["python3", "/opt/desk/desk/deskd.py", "service"]
