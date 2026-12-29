#!/usr/bin/env bash
# The official MCP SDK for our stdio MCP servers (scripts/ghosts_mcp.py,
# desk/desk_mcp.py; docs/how-it-works.md, "The ghosts tool"), in a venv of
# its own under a prefix:
#
#   scripts/ensure-mcp.sh <prefix>     -> <prefix>/venv/bin/python
#
# The servers run under that interpreter; the scripts that only borrow their
# helpers (schedule.py, work.py) stay on the standard library. Exact
# versions, every file checked against its hash, wheels only: nothing is
# compiled or run from a source archive (scripts/mcp-requirements.txt). The
# same as the media kit (shell/ensure-media.sh), whose venv step this follows.
# An SDK that is already there is not installed again.
#
# A ghost's run takes it from the business's sandbox cache first, when this
# run's trusted jobs announced the kit's archive (AGENT_MCP_CACHE, set by
# work.yml; docs/caches.md, "The MCP kit in a run"): the archive by its
# announced SHA-256 from the cache front, `python3 -m venv --without-pip`,
# pip run from its own wheel in the archive, `pip install --no-index
# --require-hashes`. No apt, no PyPI. Only without that archive (none
# announced, none for this machine, a front that does not answer, a hash
# that does not match) does it install from PyPI, as below; each case is one
# `mcp:` line on stdout.
set -euo pipefail

prefix="${1:-}"
if [ -z "$prefix" ] || [ "$#" -ne 1 ]; then
  echo "usage: ensure-mcp.sh <prefix>" >&2
  exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="$prefix/venv/bin/python"

if [ -x "$python" ] && "$python" -c 'import mcp.server.lowlevel' >/dev/null 2>&1; then
  exit 0
fi
if [ -n "${AGENT_MCP_CACHE+set}" ]; then
  mkdir -p "$prefix"
  absolute="$(cd "$prefix" && pwd)"
  if (cd "$here" && python3 -m agentlib.mcpkit from-cache "$absolute"); then
    exit 0
  fi
fi
if ! python3 -c 'import ensurepip' >/dev/null 2>&1; then
  sudo=""
  if [ "$(id -u)" != 0 ]; then
    sudo="sudo"
  fi
  echo "mcp: installing python3-venv"
  $sudo apt-get update -qq
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-venv >/dev/null
fi
mkdir -p "$prefix"
python3 -m venv "$prefix/venv"
"$prefix/venv/bin/pip" install --quiet --disable-pip-version-check --require-hashes --only-binary=:all: -r "$here/mcp-requirements.txt"
"$python" -c 'import mcp.server.lowlevel'
