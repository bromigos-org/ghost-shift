# ghost-bench: replay past tickets against a candidate

ghost-bench answers one question before a rule, a prompt or a model changes: on the tickets we already solved, does the candidate still solve them? A fix for one incident that breaks three other tickets shows up here, not in production. This page covers its engine, the first of three parts: the runner and the report; and its packaged tickets, the second: 32 closed tickets of this repository as cases. The CI gate on rule and model changes is the third part.

## Try it

```sh
python3 -m ghost_bench run --cases ghost_bench/fixtures/mock-cases.json \
    --mock ghost_bench/fixtures/mock-attempts.json --rules main --model mock
```

It replays five made-up tickets with canned attempts and prints the report, ending with `5 cases: 3 passed, 1 failed, 1 not judged, 0 errors`. It exits 1, because one case failed. The tests: `python3 -m unittest discover -s ghost_bench/tests -v`.

## What it does

For each case, one after the other, in a temporary folder removed afterwards:

1. **A fresh checkout.** Empty for a mock replay. With `--repos DIR`, a clone of `DIR/<repo>` (a local clone, no network) checked out at the case's `base` commit. A commit the clone lacks is an error of that case, never a replay on another commit.
2. **The writer's attempt** in that checkout (below).
3. **The case's checks**, each `check:` command run with bash in the checkout, and judged by the same judge the QA step uses (`agentlib/contract.py`): `exit <n>`, `prints "<text>"`, `does not print "<text>"`, `file <path> exists`. Checks get only `PATH`, `LANG` and a `HOME` of their own: none of the caller's variables, so no credential reaches them. A check that runs past `--check-seconds` (default 300) is an error. A check this machine cannot run (a command that is not installed, a server that is not listening: `contract.unrunnable`) is `unrunnable`, not a failure of the attempt.

## A case

The bench's case shape (`agentlib/benchcases.py`, docs/bench.md "The cases"), so a frozen bench list (`data/bench-cases.json`) and ghost-bench's own fixtures are read by one rule: `{"schema": 1, "cases": [{"id": "<repo>#<n>", "repo", "issue", "set": "regression" | "capability", "base": "<40-hex commit>", "title", "body", "checks": [{"n", "check", "pass"}]}]}`. A file out of that shape is refused whole, with exit 2.

## Writers

A writer is called as `writer(case, candidate, checkout)`, changes files in the checkout, and answers `{"status": "done" | "stopped", "note"}`.

| Writer | Flag | What it is |
|---|---|---|
| `ScriptedWriter` | `--mock FILE` | canned attempts, `{"schema": 1, "attempts": {"<repo>#<n>": {"status", "files": {"<path>": "<text>"}, "note"}}}`. A case with no attempt is an error; a path that is absolute or leaves the checkout is refused. |
| `CommandWriter` | `--writer-command CMD` | any command run with bash in the checkout: a harness, a model's CLI. The ticket's text (`benchcases.task_text`) is on its standard input; `GHOST_BENCH_RULES`, `GHOST_BENCH_MODEL` and `GHOST_BENCH_CASE` say what the candidate is. Its environment is `PATH`, `LANG`, its own `HOME` and only the variables named with `--pass-env NAME`. Exit 0 is done, any other exit stopped; running past `--writer-seconds` (default 1800) is an error. |

## Outcomes

| Outcome | When |
|---|---|
| `passed` | the writer finished, at least one check passed, and none failed or broke |
| `failed` | a check the judge decides failed, or the writer stopped (a stopped run publishes nothing, so its checks are not run) |
| `unjudged` | nothing could be judged: no checks, or only ones whose `pass:` the judge cannot decide by itself |
| `error` | the replay broke, not the attempt: the writer raised or ran past its time, the checkout could not be made, or a check could not run or finish (and none failed) |

## The report

A table (case, set, outcome, each check's state, a note), the totals line (`N cases: a passed, b failed, c not judged, d errors`) and the same per case set. `--json FILE` also writes it as JSON (`schema`, `candidate`, `totals`, `by_set`, `exit`, `cases`). The exit code is the gate's: 0 when every judged case passed and nothing broke, 1 when a case failed or broke or nothing at all could be judged (no evidence is no pass), 2 when the input could not be read.

## The packaged tickets

`ghost_bench/data/closed-tickets.json` holds 32 closed agents tickets, in the case shape above. Each was closed by a ghost's merged pull request that added a test file:

- `body` and `title` are the ticket's own text as it was filed, so a writer gets what the ghost got; only the lab tracker's private address is taken out of the Plane item link at the end (the item's key stays), since no file here may hold a lab host (tests/test_workflows.py).
- `base` is the default branch's commit just before the merge; `merged` is the merge, `pr` its pull request.
- Each check puts back every file under `tests/` that the merge added or changed (`git checkout <merged> -- tests/...`) and runs one test file the merge added. The expected outcome is `exit 0`. The tests are put back after the writer is done, so a writer cannot pass by editing them.

Each check was run on `base` (with the merge's tests put back), where it failed, and on `merged`, where it passed. A replay of all 32 with a writer that applies each merge minus its tests gave `32 cases: 32 passed`; with a writer that does nothing it gave `0 passed, 26 failed, 0 not judged, 6 errors`. The six errors are tickets whose test imports a module the ticket has to create: the contract judge counts a missing module as unrunnable (`contract.unrunnable`), not as a failed attempt.

A replay needs a clone of agents that holds both commits, under the folder named with `--repos`:

```sh
git clone https://github.com/example-org/control /tmp/repos/agents
python3 -m ghost_bench run --cases ghost_bench/data/closed-tickets.json --repos /tmp/repos \
    --writer-command '<the candidate>' --rules <label> --model <name>
```

The tickets come only from this repository: these are the merges in this repository's last 200 commits that added a test which fails before the change and passes after it, that a ghost wrote, and whose ticket is closed. Every case is in the `regression` set, since each was merged and its outcome is known; the list does not record which ones needed corrections on the way. Its test: `python3 -m unittest discover -s tests -p test_ghost_bench_data.py (in `tests/`, so CI runs it)`.

## Where it lives

`ghost_bench/` (`cases.py`, `writers.py`, `runner.py`, `report.py`, `__main__.py`), its fixtures in `ghost_bench/fixtures/`, its packaged tickets in `ghost_bench/data/`, its tests in `ghost_bench/tests/`. It is this business's own folder, like `data/`: a copy of the engine and the public tree do not carry it, so `tests/test_ghost_bench_data.py` skips itself in a copy. CI's unit-test suites run `tests/` only; running `ghost_bench/tests` in CI is a workflow step a person adds.
