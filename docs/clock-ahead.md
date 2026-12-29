# The clock ahead

A test with a fixed date in it passes until the day the date is too old for what it tests. Then it fails on main and on every branch at once, with nothing changed. On 17 December 2026 at 04:00 UTC the mail store's tests did: their mails were dated 3 December and the store offers a proposal for 14 days. Nothing that ran the store's tests could merge until someone found the date.

So every suite runs once a week with the clock 30 days ahead (`.github/workflows/clock-ahead.yml`, Mondays, the engine's repository only). What fails only there is in a note on the run, and the shift doctor's `clock_ahead` check files one ticket from it on the coordinator's lane, a month early, naming each test. A run in which a suite could not be run is red.

## Run it yourself

```
tests/clock_ahead/suites.sh 30 /path/to/out            # every suite, 30 days ahead
tests/clock_ahead/suites.sh 100 /path/to/out broker    # one: queue lead tests broker copy sessions
```

It needs docker. The suites run in a container where a small library of our own (`tests/clock_ahead/ahead.c`) moves the time of day every process reads, and nothing else: waits and sleeps are timed as ever. libfaketime moves that clock too, and five of the broker's test files hung under it. The store asks its database for the time, so its tests get a database that is ahead too. The store's tests that need a Vault or the diagram engines are skipped here; their own workflow runs them.

Each test that fails ahead is run again by itself (`tests/clock_ahead/run.py`): with the real clock, with the library at today's date, and ahead. Only one that fails ahead alone is called a date's. One the library breaks on any date is listed as "ahead.c breaks it" and left alone. A file's own times stay real, so code that compares them with the time of day should be given one clock. A suite that is not done in 30 minutes is ended, and the test it hung in is named.

## Fix a test that is named

Build its dates from the current time (`datetime.now(timezone.utc) - timedelta(hours=1)`), or from a clock the test sets and passes in (`NOW` in `tests/fake_github.py`). Never write a newer fixed date: it expires too.

A test that writes a monthly ledger (`state_issue` in `tests/fake_github.py` titles it by `NOW`'s month, `Reviews 2026-11`) must run the code that reads it on that clock too. Ledgers are read for this month and the one before, by `runtime.now()` (`runtime.ledger_months`), so a month after `NOW`'s the reader finds no ledger and the test fails. Patch `agentlib.runtime.now` to `lambda: NOW` for the test, as the merge tests of `tests/test_merge_queue.py` and `tests/test_records.py` do. `tests/test_merges_a_month_on.py` runs those tests again 30 and 60 days ahead, with `ahead.c` and `run.py` where a C compiler is on the machine, so CI sees one come back before the weekly run does.
