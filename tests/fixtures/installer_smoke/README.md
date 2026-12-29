# Recorded ansible-playbook output

Real output of ansible-core 2.21.7's `ansible-playbook` (default callback,
`ANSIBLE_NOCOLOR=1`), recorded on 2026-12-23 for tests/test_installer_smoke.py
against `playbook.yml` here: an installer task, then a smoke task, each a
command that exits with the status the run chose. Trailing spaces and the
cryptography library's deprecation warning were removed; nothing else changed.

| File | Run | ansible-playbook exited |
| --- | --- | --- |
| installer-failed.txt | `-e installer_rc=3`, local host | 2 |
| smoke-failed.txt | `-e smoke_rc=5`, local host | 2 |
| passed.txt | both steps exit 0, local host | 0 |
| unreachable.txt | a host whose ssh port refused (127.0.0.1 port 1) | 4 |
| ignored.txt | the installer task with `ignore_errors: true`, `-e installer_rc=3` | 0 |
| no-hosts.txt | `--limit nohost` (matches no host) | 1 |
| missing-inventory.txt | `-i missing-inv` (no such file) | 0 |
| undefined-var.txt | `-e '{"installer":"a"}'` (no `smoke_check`) | 2 |
| playbook-not-found.txt | the playbook `nope.yml` (no such file) | 1 |
| bad-extra-vars.txt | `-e '{"installer":'` (cut short; only its `[ERROR]` line kept) | 4 |

The real one also refused, with argparse's usage message and exit 2: no
playbook, an unknown option (`--bogus`), and `--limit` without a value.
`fake_ansible_playbook.py` is the tests' stand-in: it refuses each of these
with the recorded status and message before it replays any log, and
`RealAnsible.test_the_stand_in_matches_the_real_one` in the tests runs every
refusal through both when ansible-playbook is installed.

The real playbook is the lab's infrastructure repository's (lab-infra#1681); its task names
and variables may differ, and the entry point's `--installer-task`,
`--smoke-task`, `--installer-var` and `--smoke-var` follow them.
