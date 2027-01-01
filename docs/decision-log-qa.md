# Decision-log QA: what was reported, and what is not verified

This note records the state of the decision-log acceptance check from
[control#1283](https://github.com/example-org/control/issues/1283)
("Decision-log entries are append-only and each is confirmed"), as narrowed into ticket 1792
([control#4127](https://github.com/example-org/control/issues/4127)).
It is a record of a report, not of a passing run (CR-40).

## What was reported

Reported result: the original acceptance check passed against disposable local PostgreSQL.
It ran in a locally provisioned environment, and the check itself was
not changed for that run.

- Source: the work on control#1283, as VECTOR restated it when it
  narrowed that ticket and filed ticket 1792. No run, log or output of
  that local pass is in this repository.
- Limits: the pass was in a locally provisioned environment with a
  disposable database, not on the clean CI runner. That runner has no `psycopg` and no
  PostgreSQL socket: the same check failed there with
  `ModuleNotFoundError: No module named 'psycopg'` (control#1283 run
  47996769997, quoted in `tests/test_contract.py`). No later run of
  the check is recorded here; the result has not been reproduced.

## What is on main

Neither the `bromigos decision-log status` command nor the acceptance check is on main.
The acceptance check is the `test_decision_log` module
(`DecisionLogTest`); neither it nor the command is in this repository.
As of 2026-12-18 nothing on main reads or reports on decision-log
entries in that way, so a founder cannot yet run the status
command and see whether entries are append-only and confirmed.

## Isolated QA

Isolated QA has not been verified. No QA environment
([qa-environments.md](qa-environments.md)) provides Psycopg,
`cryptography` and a PostgreSQL server at the socket the check needs, and
no run in such an environment has passed the check. Provisioning that
runner is separate work, outside this note.
