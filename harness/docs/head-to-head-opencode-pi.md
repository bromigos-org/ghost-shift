# OpenCode vs Pi on our own models: the head-to-head plan

Status: prepared, not run. This is build step 0's crossed test. Its result decides whether ghost stays on
OpenCode alone or also gets a Pi adapter. The result is published as a Dossier with the table below
filled in.

## The question

On our own models, does the unmodified OpenCode 2 or Pi finish more real tickets, with fewer tokens, less
time and fewer stuck runs? The one crossed study we have puts OpenCode ahead across open models (87.48
against 77.13). That is someone else's models and tasks, so we measure on ours.

## What runs

| | |
|---|---|
| Harnesses | OpenCode at the harness pin (`contract/hosts.json`), unmodified, run headless (`opencode run --standalone --format json --auto`). Pi 1.8.x, pinned to an exact version, run headless in its print/RPC mode. Both MIT, both unmodified. |
| Models | `hive` (lab, short structured answers), `qwen3.8-flash-next` (lab, coding with thinking on), `gpt-6.2-sol` (frontier, ChatGPT plan). All through the same gateway routes, so both harnesses see the same model behind the same API. |
| Cases | 30 from the replay suite (`scripts/replay.py cases --days 30 --json`): 20 regression cases (merged with no request for changes) and 10 capability cases (merged after corrections). Spread across repositories and languages; UI tickets that need renders are left out. Frozen into a case list file before the first run, so both harnesses get the same list. |
| Repeats | 2 per case, harness and model: 30 × 2 harnesses × 3 models × 2 = 360 runs. |
| Sandbox | One lab shell (sandboxed VM) per run, fresh checkout at the case's base commit, no network except the gateway, the same 30-minute limit and the same 60-step limit for both. |

**Fairness rules.**

- Single agent on both sides. Pi has no subagents, so OpenCode runs its plain `build` agent with no
  ghost jobs and no `delegate`.
- Each harness keeps its own default system prompt and tools, because the fit of prompt and tools to a
  model is what we are measuring. Both get the repository's own `AGENTS.md`.
- The same ticket text, starting commit, limits and gateway route on both sides.
- A third arm, OpenCode with our `opencode-layer` loaded, shows what our reliability layer adds. It is
  reported separately and not used for the base decision.

## What is measured, per run

| Measure | How |
|---|---|
| Pass | The case's contract checks, run by a script after the harness stops, then the gate replayed on the diff as `replay.py score` does. Pass = checks green and the gate approves. |
| Tokens | Input, output and cached input, from the gateway's records, matched by a per-run tag header. |
| Time | Wall time from start to exit. |
| Cache hits | Cached input tokens ÷ input tokens, from the same records. |
| Stuck | Any of: the time or step limit hit with no commit; the same tool call with the same arguments 3 times in a row; 5 steps in a row with no tool call and no file change; an empty or unparseable final answer. Judged by script from the run's event log, never by the model's own words. |

## The table the Dossier publishes

One row per harness and model: pass rate (with its 95% interval), median tokens per passed case, median
time, cache-hit rate, stuck rate. A second table splits regression from capability cases.

## Decision rule (set before the run)

OpenCode stays the only base unless Pi's pass rate is at least 5 points higher on at least two of the
three models, with a stuck rate no worse. If Pi wins, it gets an adapter as a second front door (the core
packages already have no OpenCode import); there is no fork either way. A tie keeps OpenCode, for its
official Copilot support and our existing plugin.

## Cost and order

- `hive` and `qwen3.8-flash-next`: lab GPUs, free; 240 runs. At 10 parallel shells and about 15 minutes
  a run, that is roughly 6 hours of lab time, run overnight.
- `gpt-6.2-sol`: 120 runs on the ChatGPT plan. The governor paces them across the week's headroom, so
  owner sessions and the fleet keep priority.
- First a pilot: 3 cases × 1 run × each harness on `hive` only, to prove the sandbox, the tags and the
  stuck detector end to end. The full run starts only when the pilot's numbers are complete.

## Unknowns to settle in the pilot

- Pi's exact headless flags and event log format for counting steps and tool calls.
- Whether both harnesses send the gateway the run tag header unchanged.
- Whether `replay.py` cases carry enough of each ticket's checks to score a pass without a person.
