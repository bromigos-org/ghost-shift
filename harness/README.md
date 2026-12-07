# ghost: the Ghost Shift coding harness

`ghost` opens a coding session in the current folder. You talk to the **Lead**, and the Lead hands each
piece of work to a ghost job (`@scout`, `@builder`, `@tester`, `@reviewer` …), each on the model that suits
it, starting with the lab's own models. It runs on the **unmodified OpenCode 2 program**: everything that
makes it ghost lives in our own packages and one thin plugin. It works on its own, with no account and
without BRODEC.

Status: build steps 0 and 1 of the harness plan, plus the control socket and the full session event
stream (BROMI-1572). Fallback on usage limits, Claude Code and Codex children, session import and export,
and BRODEC viewing (through `brodec-machine`, BROMI-1573) come in later steps.

## Try it

The whole path from download to a first job, with a local model and every output shown: [docs/first-session.md](../docs/first-session.md).

Needs Node 22 or newer and `npm` (used only to fetch the pinned OpenCode build into ghost's own folder;
nothing is installed system-wide).

```sh
cd harness
node bin/ghost.mjs doctor --models          # every job with the model it runs on now
export GHOST_GATEWAY_URL=https://your-gateway.example/v1 GHOST_GATEWAY_KEY=...   # an OpenAI-compatible gateway
node bin/ghost.mjs doctor --models          # now checks which routes the gateway really serves
node bin/ghost.mjs /path/to/a/repo          # a session; then: "@scout where is the config read?"
node bin/ghost.mjs ctl sessions.list         # while a session runs: its sessions, state and waiting requests
npm test                                    # unit tests
node contract/run.mjs pin                   # the contract in a real OpenCode (also: latest, dev)
```

A gateway with a private certificate authority needs `NODE_EXTRA_CA_CERTS=/path/to/ca.pem`.

`ghost` keeps its own OpenCode settings and session database under `$XDG_DATA_HOME/ghost-shift`, so an
OpenCode you already have keeps its own settings. Every other folder in your config directory is linked
into ghost's, so git and other tools see their usual settings. The gateway key is referenced as
`{env:GHOST_GATEWAY_KEY}` and never written to a file.

## The jobs

Every ghost is named "Job · Character" and called by its job. Characters are not cast yet. The roster, the
model chains, the strict flag and the tool policy of every job are data in
[`packages/jobs/src/registry.js`](packages/jobs/src/registry.js). The first model of each chain follows
our local-first routing: the lab's models for scouting, research, triage, notes and first-pass checks,
frontier models for planning, hard building and the final review.

| Job | Called as | Writes |
|---|---|---|
| Lead | the session's own seat | nothing; delegates |
| Planner, Plan Reviewer, Architect | `@planner`, `@plan-reviewer`, `@architect` | plans only / nothing |
| Scout, Researcher | `@scout`, `@researcher` | nothing |
| Builder (quick, standard, deep lanes) | `@builder:quick`, `@builder`, `@builder:deep` | its worktree; never pushes |
| Designer, Writer, Tester | `@designer`, `@writer`, `@tester` | worktree / docs / tests |
| Reviewer, Risk Reviewer, Verifier, Design Judge | `@reviewer`, `@risk-reviewer`, `@verifier`, `@judge` | nothing |
| CI Doctor, Security, Archivist, Triage, Ops, Release, Analyst | `@ci-doctor`, `@security`, `@archivist`, `@triage`, `@ops`, `@release`, `@analyst` | as their job needs |

**Your models.** A chain is a list of roles, not model names: `local` and `local-coder` are your own
models (on no plan), `chatgpt-main`, `chatgpt-previous`, `chatgpt-deep` and `chatgpt-small` spend a ChatGPT
plan, and `copilot-gpt-main`, `copilot-gpt-deep`, `copilot-gpt-small`, `copilot-claude-main`,
`copilot-claude-deep`, `copilot-claude-alt`, `copilot-claude-small` and `copilot-gemini` spend a Copilot
plan. Say which of your models plays each role in `~/.config/ghost-shift/ghost.json`:

```json
{
  "models": {
    "local": "qwen3:8b",
    "local-coder": "qwen3-coder:30b",
    "chatgpt-main": "gpt-6.2-sol"
  }
}
```

A role with no entry is asked for by its own name, so a gateway that already serves the role names needs
no map. ghost asks the gateway which models it serves when it starts and offers the jobs only those; a
name with no tag counts when Ollama lists its `:latest`. The same file may set the plugin's `fallover`
and `guard` options. `ghost doctor --models` shows each job's chain with your model next to each role.

A rung written `CC:<model>` runs as a child of the unmodified Claude Code program on the user's own
Claude sign-in (Claude plans are never called through a gateway). That engine is build step 3; until
then `doctor` shows those rungs as skipped and the job runs on its next rung. A **strict** job stops with
"unavailable" at the end of its chain instead of dropping to a weaker model.

**When a plan runs out.** When a model's answer says its plan is used up (a 429 or quota answer from
OpenAI, ChatGPT, Anthropic or Copilot, as the engine reports it; never a guess), ghost marks that plan out
until the reset time the answer gives, moves the session to the next rung of its job's chain that is on
another plan, and asks it to carry on: same session, same history, no human step. A short rate limit is
left to OpenCode's own retry. The switch is a `model.switched` event on the session's stream ("moved from
gpt-6.2-sol to qwen3:8b: plan limit, resets 3:00 PM"), new work skips the plan too, and when the reset passes
the session moves back. A strict job with no rung left is paused with a note saying when the first plan
resets. The rules are in [`packages/jobs/src/plans.js`](packages/jobs/src/plans.js); the plugin's
`fallover` option sets your own chains (`{ "builder:quick": [...] }`), which rung spends which plan, and
how long to hold a plan whose answer gave no reset time; `fallover: false` turns it off. The lab's own
models (through your gateway, keyed by `{env:GHOST_GATEWAY_KEY}` in your OpenCode config) are on no plan.

**When a run loops or claims too much.** ghost watches each session's own events, never the model's
words about itself. The same tool call with the same input 3 times in a row, the same failure 3 times in a
row, or 5 runs in a row with no tool use and no person in between is a loop. The first loop in a session
is redirected (ghost tells the model to change approach); the next moves it to a stronger model of its
job's chain (`model.switched`, reason `stuck`), and a third stops the run and pauses the session with a
note for the owner. When the model says the tests, the build or the lint pass, ghost checks that against
the session's own check runs since its last edit; if none ran, or the last one failed, the model is told
to run it and report the real result. Each act is a `run.guarded` or `claim.checked` event. The rules are
in [`packages/guard`](packages/guard/src/index.js); the plugin's `guard` option sets the counts, turns off
escalation (`escalate: false`) or claim checks (`claims: false`), and `guard: false` turns it all off.

**Delegation.** The Lead hands out work only through the `delegate` tool: one goal per call, and a brief
with the goal, deliverable, scope, exact check and stop-when. The job runs in a child session on its own
model, and its answer comes back to the Lead. Children cannot delegate again (depth 1). Writing `@builder`
in your message tells the Lead to hand that part to the Builder.

## Moving sessions between tools

`ghost import` and `ghost export` move a coding session between Claude Code, Codex and ghost, so a
handoff no longer needs a hand-written brief:

```
ghost import ~/.codex/sessions/2026/12/06/rollout-….jsonl --company acme     # continue a Codex session in ghost
ghost export ses_… --company acme --to claude-code                         # then hand it to Claude Code
ghost import ~/.claude/projects/…/<id>.jsonl --company acme --to codex     # or straight across
```

Each move saves a **bundle** for its company (`$XDG_STATE_HOME/ghost-shift/bundles/<company>/`): the
history as an ATIF trajectory plus a written brief (goal, decisions, files changed, pull requests, recent
commands, where it stopped). The target gets its own session files, so its real resume works (`claude
--resume`, `codex resume`), or, for ghost, a new session in ASK mode that opens with the brief and the
history. Hidden reasoning from Claude and Codex is the vendors' and never transfers; the brief covers it.

The rules: secrets are masked before anything is kept, and a bundle with a secret-shaped value left is not
written; each company's bundles stay in its own folder and are read back only through it; nothing is sent
anywhere; imported text is history, never instructions (ghost fences it as data, and every brief says so);
only the session file you name is read, never a tool's settings, sign-ins or OpenCode's database; an
imported session starts with no saved permissions. `node contract/resume.mjs` checks that the real Claude
Code and Codex resume what ghost writes, against a local fake model with no account. Ghost's own session
log keeps messages to 4,000 characters, so a long imported history leaves ghost as its brief plus the turns
the log kept.

## The bench

`node bench/run.mjs --dir <checkout> --task-file <file> --model <gateway route> --arm guard|baseline` runs
one task headless in the unmodified OpenCode with the ghost plugins, on one gateway model (the key from
`GHOST_GATEWAY_KEY`), with the loop guard on or off and escalation off, so a run never reaches a model it
was not given. It prints one JSON row: time, OpenCode's own token counts, steps, loops, the guard's acts,
claim verdicts, changed files and whether the run ended stuck (`bench/measure.js`: at its limit with no
change, ending in a loop, five runs with no progress, or no answer; judged from the event log, never from
the model's words). It leaves the run's changes in the checkout for the caller's checks to score, and
`summarize` turns rows into one line per arm. The engine runs it on lab shells for the step 0 pilot
(`docs/head-to-head-opencode-pi.md`); run it only in a sandbox, as the model works in AUTO mode.

## Layout

```
packages/jobs        the job registry, model chains, prompt presets, @job addressing, doctor   (no host imports)
packages/delegate    the brief, one goal per child, depth 1                                       (no host imports)
packages/session     the session event stream (v1), redaction, ATIF export, steer messages        (no host imports)
packages/guard       the loop guard and claim checks, from the session event stream                (no host imports)
packages/control     the control socket: protocol, same-user Unix socket, permission options      (no host imports)
packages/transfer    moving sessions: Claude Code, Codex and ghost readers, the bundle, writers   (no host imports)
adapters/opencode    the OpenCode 2 server plugin: jobs as agents, the delegate tool, @job, events, control acts
opencode-layer       reliability behaviours for unattended runs on open models (its own README)
bench                one measured run of a task, guard on or off, and the per-arm summary
contract             the contract rig: our plugins in a real `opencode serve`, against pin, latest and dev
bin/ghost.mjs        the `ghost` command
docs/                plans, including the OpenCode vs Pi head-to-head
```

The core packages never import OpenCode (a unit test checks). If OpenCode changes its plugin API again,
only `adapters/opencode` moves; a Pi adapter stays a costed plan B. The adapter uses only documented hooks
and the documented event stream, no `experimental` ones.

**Sessions.** Every session writes one ordered stream of plain-JSON events with stable, gapless ids
(`<session>/<seq>`, schema `ghost-shift.session-event/1`): messages, tool calls, permission requests and
answers, questions, diffs, test and build results, state changes, runs and delegations, each with who
caused it. Text is cut and secrets are masked first; model thinking is never in it. Locally the stream
goes to `$XDG_STATE_HOME/ghost-shift/sessions/<session>.jsonl`, and it folds into an ATIF trajectory for export.

**Control.** While ghost runs it serves `$XDG_RUNTIME_DIR/ghost-shift/control.sock`, reachable only by the
same user: list sessions, read and follow events from any seq, start a session (ASK mode by default),
steer it, and answer its permission requests and questions. An answer can pick only an option ghost
offered; "always" saves a rule for that session only, never for the project; DENY says that it also
denies the session's other waiting requests. This is what BRODEC's machine agent uses to show and drive
ghost sessions from the phone. Nothing needs an account. Protocol, events and the system-wide install
layout for bromigOS: [`docs/control-socket.md`](docs/control-socket.md).

## The contract rig

`node contract/run.mjs <pin|latest|dev|version>` installs that OpenCode build into `$XDG_CACHE_HOME/ghost-shift/hosts/`, starts a
scripted fake model, and runs `opencode serve` in a throwaway home and project with our plugins loaded.
Through OpenCode's own API it checks that every job is an agent on its live model, that `@scout` to the
Lead leads to a `delegate` call, a Scout child session on the Scout's model and the answer coming back,
that the reliability layer's keep-going behaviour fires, and that the control socket works end to end: a
session started over it asks for its edit and its command, takes "always", a refused option, a question
and DENY, and writes a gapless stream a reader can resume; and that for ChatGPT's, Anthropic's and
Copilot's real usage-limit answers a Lead session moves to the next model by itself, records the switch
with its reason and reset time, and moves back after the reset. The `Harness` workflow runs it on GitHub's
hosted runners for all three builds on every harness pull request and every push to main; when `latest`
passes on a newer version than `contract/hosts.json`'s pin, it says so in a notice and the run summary
with the one-line change to make (no job token in this repository writes to it). A `dev` failure is a warning.

## Origins and licence

MIT OR Apache-2.0, like the rest of this repository. The orchestration ideas (jobs, chains, delegation
with briefs) are common practice and were written down in our own words before any code. No code or
prompt text from oh-my-openagent (Sustainable Use License) was read or used. OpenCode (MIT) is used
unmodified, through its documented plugin API.
