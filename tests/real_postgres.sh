#!/usr/bin/env bash
# tests/test_testtools_postgres.py with the real programs, on a clean Ubuntu as the ghosts' test runners are: the job's
# own code installs Postgres from apt, starts its throwaway cluster and stops it, and nothing may be skipped
# (docs/how-it-works.md, "The session store's database tests"). Run by sessions.yml, as root in a throwaway container:
#   docker run --rm -v "$PWD:/src:ro" ubuntu:24.04 bash /src/tests/real_postgres.sh
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv sudo git curl >/dev/null
# As on a runner: not root (initdb refuses root), with sudo that asks for nothing.
useradd -m runner
echo 'runner ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/runner
cp -r /src /home/runner/src
chown -R runner /home/runner/src
cd /home/runner/src/tests
sudo -u runner -H env TESTTOOLS_REAL=1 python3 -m unittest -v test_testtools_postgres
