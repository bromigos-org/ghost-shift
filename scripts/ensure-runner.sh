#!/usr/bin/env bash
# Make sure the runner has what the scripts need beyond the standard library:
# Python 3.10+, and time zone data (the lab image may ship without tzdata;
# GitHub-hosted runners have it).
#
#   ensure-runner.sh               check, and install tzdata if it is missing
#   ensure-runner.sh --check-only  check Python and install NOTHING
#   ensure-runner.sh --no-install  check Python and time zone data, install
#                                  NOTHING, and fail if either is missing
#   ensure-runner.sh --bubblewrap  as with no argument, and install
#                                  bubblewrap if it is missing
#
# --bubblewrap is for the model jobs that run Claude Code with
# CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 (the second reviewer, scheduled jobs):
# with it the pinned CLI refuses to start unless it finds `bwrap`, which it
# uses to run the model's tool processes without the account's token in
# their environment (docs/security.md, "What each job can reach").
#
# The two modes that install nothing are for the jobs whose machine can ask
# GitHub for identity tokens: no package manager runs there, and no
# package's install script.
#
# --check-only is for the ticket jobs: the step that follows
# (scripts/account_ticket.py) needs Python's standard library and nothing
# else, not even time zone data.
#
# --no-install is for the tick's job, which also holds the App's key. The
# planner needs time zone data, so the runner image has to bring it; if it
# does not, this fails and says what to do, and nothing is installed.
set -euo pipefail

check_only=0
no_install=0
bubblewrap=0
case "${1:-}" in
  "") ;;
  --check-only) check_only=1 ;;
  --no-install) no_install=1 ;;
  --bubblewrap) bubblewrap=1 ;;
  *) echo "::error::ensure-runner.sh: unknown argument"; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
  echo "::error::ensure-runner.sh: one argument at most"
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "::error::python3 is missing on this runner"
  exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "::error::python3 is older than 3.10"
  exit 1
}
if [ "$check_only" = 1 ]; then
  exit 0
fi
if ! python3 -c 'import zoneinfo; zoneinfo.ZoneInfo("America/New_York"); zoneinfo.ZoneInfo("Europe/Berlin")' >/dev/null 2>&1; then
  if [ "$no_install" = 1 ]; then
    echo "::error::this runner has no time zone data, and nothing is installed in this job (it can ask GitHub for identity tokens and holds the App's key): add the tzdata package to the runner image this job runs on (docs/setup.md, The runners)"
    exit 1
  fi
  echo "No time zone data on this runner; installing tzdata."
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq tzdata
fi
if [ "$bubblewrap" = 1 ] && ! command -v bwrap >/dev/null 2>&1; then
  echo "No bubblewrap on this runner; installing it (Claude Code needs it with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1)."
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq bubblewrap || {
    echo "::error::bubblewrap could not be installed, and Claude Code does not start without it here: add the bubblewrap package to the runner image this job runs on"
    exit 1
  }
fi
