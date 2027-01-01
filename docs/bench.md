# The loop guard's bench

The harness's loop guard is judged here by a head-to-head run on the lab's own model: the same frozen cases, run once per arm in the unmodified OpenCode with the harness's plugins. The question it answers is the ticket's Done-when: fewer stuck runs and fewer tokens with the guard than without it, on the lab's model.

| Arm | The loop guard |
|---|---|
| `baseline` | off |
| `guard` | as it ships: the first confirmed loop is redirected, the next one stops the run |
| `stop_first` | the same detector, stopping the run at the first confirmed loop with no redirect (ghost#26; the harness's `redirects: 0`) |

Escalation and plan fallover are off in every arm. Batch b1 (2026-12-07) ran the first two on the harness in ghost-shift; batch b2 runs all three on the same 30 cases, on the harness in its own repository, `bromigos-org/ghost` (the whole repository is the harness; the bench packs it as `harness/`).

## The cases

`data/bench-cases.json`, the business's own file (a copy of the engine has none, and its bench refuses every run). It is frozen once by hand from the replay suite's cases of the last 30 days and committed, so every run gets the same ticket text, starting commit and checks:

```sh
CONTROL_TOKEN=... GH_TOKEN=... python3 scripts/bench.py freeze --model hive \
    --harness bromigos-org/ghost-shift@<commit> --started-by <login> [--regression 20] [--capability 10]
```

A case qualifies when the replay suite knows the commit its first attempt started from (`first_base`) and its repository is in projects.yml. Within each set (regression, capability), the cases whose contract has a check the system can judge by itself (`agentlib/contract.py`: an exit code, a printed line, a file) come first; the rest are the newest others, one repository at a time. A case's checks are its contract's `check:` rows, from the stored source or, for an older contract, its display text. Lab names and addresses in a ticket are written as `lab-host`.

The file also pins the model (one gateway route, `hive`), the per-arm limits (minutes, steps), the harness repository and commit, and `started_by`: accounts besides `allowed_actors` that may start a run.

## A run

`bench.yml`, started by hand, one run per case: `gh workflow run bench.yml -f case=<repo>#<issue> -f batch=<name>`. A run of the case `table` writes the table of every case run of its batch. A case run twice counts its latest finished run; a run whose failed jobs were re-run counts its newest `bench-rows-*` artifact.

| Job | Where | Holds | Does |
|---|---|---|---|
| prepare | the lane | the App's read token for the case's one repository | checks who started it (a person in `allowed_actors` or `started_by`, never a workflow's own token); packs the repository at the base commit (no files checked out), the ticket's text, the harness at its pin, Node and OpenCode at their hashes, and this repository's scripts; announces the archive's hash |
| ticket | the lane | an identity token | asks the broker for a ticket of purpose `bench` (same actor check) |
| bench | the shell pool | an empty job token, the lab-only key | exchanges the ticket; runs every arm one after the other on fresh checkouts, each arm first in a third of the cases; one row and one patch per arm |
| score | the shell pool | nothing | applies each arm's patch to a fresh checkout and commits it; runs the repository's test command (projects.yml), then the case's checks, as the engine's tests job does |
| table | the lane | a read-only token | holds the rows to their shape; the table in the job's summary and the `bench-rows-*` artifact; for `table`, the batch's runs of bench.yml and their rows |

**Which shell set.** Bench and score run on one set of the shell pool, which prepare picks (`bench.py` `bench_shell`). Before 2026-12-07 both asked for `AGENT_SHELL` (the amd64 machine's set) by name: five bench arms filled that machine while the arm64 machine's set sat empty, and CI waited Pending.
- **How it picks:** like the planner (`lanes.pick_shell`, ["Which shell set"](how-it-works.md#which-shell-set)), from business.yml's `runners.shells`.
- **Which sets a case may use:** the amd64 ones only, whatever the repository allows: the bench packs x86_64 Node and OpenCode, and its run refuses any other machine (batch b2's five `arch: any` cases stopped on the arm64 set on 2026-12-11).
- **Which wins:** the set with the most runners. Bench runs aren't in the planner's ledger, so free room isn't counted.
- **Size:** always the standard one.
- **Without `runners.shells`:** `AGENT_SHELL` as before.

## The key, and no subscription

The `bench` ticket redeems to the business's scout key (`scout_key` beside the account files; lab-infra `bromigos-scout`): a gateway key that reaches the lab's own models and no subscription route. It is never the schedules' gateway key (which can reach a plan) and never a Claude token. The broker accepts the purpose only where its configuration lists it for `bench.yml`. An entry without the key is refused with `no_scout_key`. With `accounts.source: github-secrets` there is no such key, and the bench says so and runs nothing.

The harness's `bench/run.mjs` pins the one model, turns escalation off in the guard arm and plan fallover off in both, so nothing in either arm can move to another model.

## What a row is

The harness's own measurement (its `bench/measure.js`): seconds, tokens (input, output, reasoning, cache read), steps, loops (three identical calls in a row that the run got out of), `stuck` (one or more of `limit` with no change, `repeat_call`, `no_progress`, `no_answer`), the guard's acts, changed files. A run the guard stopped on purpose (`guard_stop`, a `stop` among its acts) is not stuck by how it ended: its `repeat_call` and `no_answer` are dropped, and it is counted under guard stops; a limit hit with no change still counts. The harness's measure.js reports it the same way since ghost #8; rows from an older harness are read the same way, from the guard's acts. Then `pass`: true when the patch applied, the tests were green and no check failed, with at least one thing judged; empty (`-`) when nothing could be judged (no test command and no judgeable check).

Rows come from a machine a model ran on. They are held to their shape (`agentlib/benchcases.py`) before anything counts them; they measure our own model on our own cases and decide nothing else.

## The table

Per arm: runs (and those that did not run), stuck runs and by kind, guard stops, tokens (input plus output: median and total), steps (median and total), loops, the guard's acts by kind, passed out of scored, median time. Then the same split by case set.

When a batch has the `stop_first` arm, the table ends with it against each other arm, case by case: the cases that passed in the other arm and not in `stop_first` (passes lost, or "none"), the passes gained, the cases where either arm has no pass measured (flagged, never counted as a fail), and the tokens of each on the cases both ran, with the difference.

The batches' numbers, what they mean and the follow-up are on the Dossier "Loop guard: the head-to-head on the lab's model" (`pages/loop-guard-bench.json`).

**What it decided.** Batch b2 (11 December 2026): `stop_first` lost no passes against either other arm and used 27.7% fewer tokens than no guard. So it is the default since: in ghost (its guard's `mode`, ghost#39) and in this engine's lab runs (business.yml `work_local.loop_guard`, [how-it-works.md](how-it-works.md), "The lab's own model"). Only 17 of the 30 cases could be scored, so the shift doctor's weekly `loop_guard` check watches the live runs for a regression ([shift-doctor.md](shift-doctor.md)).

## Rereads after compaction (replay only)

The livelock study (arXiv 2612.29384) found that once an agent's context is compacted, it can reread the same files over and over without getting anywhere. ticket 4082 asks whether a signal for that would have caught stalls sooner than today's stop rule, and how often it would flag a run that was fine. The answer comes from replays only. The signal never runs in a live run: a valid retry looks the same as a stall.

**The signal** (`scripts/agentlib/rereadwatch.py`): after a compaction, three reads in a row of a file the run had already read, each bringing back a result it had already had, with no new tool result and no write in between. It reads Claude Code's stream-json (`compact_boundary`) and OpenCode's `--format json` (a `compaction` part); a reread counts only when it brings back exactly what the last read of the same file and range brought, and a read asked before a compaction or a write whose result comes after it does not count.

**The report** (offline, no credentials):

```sh
python3 scripts/reread_replay.py CASES.json [--json] [--rereads 3]
```

`CASES.json` is `{"cases": [{"id", "outcome": "loop" | "completed", "stream": "<file beside it>"}]}`, each stream one recorded run, a CLI message per line. Each run is replayed through the signal and through today's live stop rule (`agentlib/progresswatch.py`, with business.yml `limits.no_progress_turns` and `_repeats`; minutes are not replayed, and a write counts as the checkout moving). For each confirmed loop it prints the signal's first flag next to the turn where the live rule stopped it. A loop the live rule never stopped (the recording ends first) shows where the recording ends instead, and is not counted as a live stop or as flagged sooner. It also prints the false alarms (completed runs the signal flagged), and whether the signal can stop a live run: it parses every script and names each that imports it in any form (or cannot be parsed), which must be none, and exits 1 if one does. `tests/fixtures/reread_replay/` holds made-up recordings in both shapes.

Live stop rules, budgets and review are unchanged.
