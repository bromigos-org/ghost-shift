# Your first ghost session

This page goes from a fresh download to a working `ghost` session: the coding harness, a model behind it,
your first job, and what happens when a plan runs out, when a run goes in circles, and when you want to
move a session to another tool. Everything here was run, in this order, in an empty home directory on
Linux on 2026-12-07, with no account of any kind. The output shown is what came back.

The fleet, where ghosts take tickets from your GitHub organisation on their own and open pull requests,
is a bigger install: a cluster, GitHub Apps and model plans for your company. [INSTALL.md](../INSTALL.md)
covers it; step 7 below starts it.

## What you need

- Linux or macOS with Git, Node.js 22 or newer and npm.
- A model. Any one of these:
  - **A local model** (no account): [Ollama](https://ollama.com) with one model pulled. This page uses it.
  - **An OpenAI-compatible gateway** you already run (LiteLLM, vLLM, a provider's endpoint) and its key.
  - **A ChatGPT or GitHub Copilot plan**, through a gateway that signs in to it (see step 3; not yet
    walked for this page).
- No GitHub account is needed for the harness. The fleet needs a GitHub organisation (INSTALL.md).

## 1. Get the engine and the harness

```sh
git clone https://github.com/bromigos-org/ghost-shift.git
cd ghost-shift
python3 scripts/account_source.py --write
python3 scripts/plan.py --check
python3 scripts/account_source.py
```

The three checks read the example company in the checkout and change nothing outside it:

```
business.yml, ghosts.yml and 1 schedule(s) are valid; timezone America/Los_Angeles.
The workflows match accounts.source `broker`.
```

They prove the configuration, not a running fleet. Put `ghost` on your path and fetch the OpenCode build
it runs on (into ghost's own folder; nothing is installed system-wide):

```sh
mkdir -p ~/.local/bin
ln -sf "$PWD/harness/bin/ghost.mjs" ~/.local/bin/ghost
export PATH="$HOME/.local/bin:$PATH"      # if it is not on your path already
ghost host pin
```

```
added 1 package in 4s
2.4.5	/home/you/.local/share/ghost-shift/hosts/2.4.5/node_modules/@opencode/cli-linux-x64/bin/opencode
```

The harness's own checks (141 unit tests, then the contract rig in a real OpenCode against a scripted
model, about a minute):

```sh
cd harness
npm test
node contract/run.mjs pin
cd ..
```

The rig ends `contract passed on OpenCode 2.4.5 (pin)`. It is worth running once: it exercises every
feature below without any model of yours.

## 2. See the jobs

```sh
ghost doctor --models
```

```
gateway: not checked (set the gateway URL and key to check live routes)
child engines: none on this host (CC: rungs are skipped)

JOB             LIVE MODEL           VIA      STRICT  CHAIN
@lead           chatgpt-main         gateway          chatgpt-main > chatgpt-previous > local
@planner        copilot-claude-deep  gateway  yes     CC:opus-5.5 > CC:fable-5.2 > copilot-claude-deep
@plan-reviewer  chatgpt-deep         gateway  yes     chatgpt-deep > copilot-gpt-deep  (first pass: local, reject only)
@architect      chatgpt-deep         gateway  yes     chatgpt-deep > CC:opus-5.5 > copilot-claude-alt
...
```

Every job has a chain, tried left to right. The chains name roles, not models: `local` and
`local-coder` are your own models, `chatgpt-main`, `chatgpt-deep` and the other `chatgpt-` roles spend a
ChatGPT plan, and the `copilot-` roles a Copilot plan. In step 3 you say which of your models plays each
role. `CC:` rungs will run on Claude Code with your own Claude sign-in; that engine is not built yet, so
they are skipped.

## 3. Connect a model

ghost talks to one OpenAI-compatible endpoint, set in two variables. The key is only ever referenced
from ghost's settings as `{env:GHOST_GATEWAY_KEY}`, never written to a file.

**A local model with Ollama.** Ollama serves an OpenAI-compatible endpoint itself, so nothing goes in
between. Start it with a larger context: its default is 4,096 tokens, and the Lead's first turn alone is
larger (without it the first job fails with `request (4267 tokens) exceeds the available context size
(4096 tokens)`). If Ollama already runs as a service, set `OLLAMA_CONTEXT_LENGTH` there instead.

```sh
OLLAMA_CONTEXT_LENGTH=32768 ollama serve
```

From another terminal, pull a model, tell ghost which roles it plays, and point ghost at Ollama (Ollama
takes any key):

```sh
ollama pull qwen3:4b-instruct
mkdir -p ~/.config/ghost-shift
cat > ~/.config/ghost-shift/ghost.json <<'EOF'
{
  "models": {
    "local": "qwen3:4b-instruct",
    "local-coder": "qwen3:4b-instruct"
  }
}
EOF
export GHOST_GATEWAY_URL=http://127.0.0.1:11434/v1
export GHOST_GATEWAY_KEY=ollama
ghost doctor --models
```

```
gateway: 1 model answers
child engines: none on this host (CC: rungs are skipped)

JOB             LIVE MODEL         VIA      STRICT  CHAIN
@lead           qwen3:4b-instruct  gateway          chatgpt-main > chatgpt-previous > local (qwen3:4b-instruct)
@planner        unavailable        -        yes     CC:opus-5.5 > CC:fable-5.2 > copilot-claude-deep
@plan-reviewer  unavailable        -        yes     chatgpt-deep > copilot-gpt-deep  (first pass: local, reject only)
@architect      unavailable        -        yes     chatgpt-deep > CC:opus-5.5 > copilot-claude-alt
@scout          qwen3:4b-instruct  gateway          local (qwen3:4b-instruct) > chatgpt-small > copilot-gpt-small > copilot-claude-small
@researcher     qwen3:4b-instruct  gateway          local (qwen3:4b-instruct) > chatgpt-small > chatgpt-main
@builder:quick  qwen3:4b-instruct  gateway          local-coder (qwen3:4b-instruct) > local (qwen3:4b-instruct) > chatgpt-small > copilot-gpt-main
@builder        unavailable        -                chatgpt-main > CC:opus-5.5 > copilot-claude-main > copilot-gpt-main
...
unavailable now: @planner, @plan-reviewer, @architect, @builder, @builder:deep, @designer, @reviewer, @risk-reviewer, @judge, @security
```

ghost asks the gateway which models it has and offers the jobs only those. The Lead skips the two
ChatGPT roles nobody plays and lands on your model. Jobs with no role you fill show `unavailable`;
strict ones (planner, reviewers) stop there rather than drop to a weaker model. Map more roles to light
up more jobs: a bigger model of yours on `chatgpt-main` brings in the standard Builder and the Reviewer.
A small local model runs the whole flow below, slowly on a CPU, and its answers are only as good as the
model. A name with no tag works too: `"local": "llama3.2"` counts when Ollama lists `llama3.2:latest`.

**An OpenAI-compatible gateway you already run** (LiteLLM, vLLM, a provider's endpoint). Set the two
variables to its base URL (ending in `/v1`) and key, and map the roles to the model names it serves in
the same `ghost.json`. A role with no entry is asked for by its own name, so a gateway that serves the
role names as aliases needs no map at all. A gateway with a private certificate authority also needs
`NODE_EXTRA_CA_CERTS=/path/to/ca.pem`.

**A ChatGPT or Copilot plan.** *Not yet walked for this page.* ghost reaches a plan the same way: through
a gateway that signs in to it (LiteLLM has sign-in providers for both), with the `chatgpt-` or `copilot-`
roles mapped to the models it serves. Claude plans will come through the `CC:` rungs on your own Claude
Code sign-in, never through a gateway; until that engine ships they are skipped.

## 4. The first job

Start a session in any Git repository. This walk used a two-file demo:

```sh
mkdir ~/demo && cd ~/demo && git init -q -b main
git config user.email you@example.com && git config user.name You   # only in a home with no Git identity yet
printf 'def greet(name):\n    return "hello " + name\n' > greet.py
printf 'import os\nPORT = int(os.environ.get("DEMO_PORT", "8000"))\n' > config.py
git add -A && git commit -qm init
```

`ghost` alone opens the interactive session; `ghost run "…"` sends one message and prints the answer.
You talk to the Lead; `@scout` asks it to hand that part to the Scout:

```sh
ghost run "@scout which environment variable sets the port in config.py?"
```

```
> lead · qwen3:4b-instruct
⚙ delegate {"job":"scout","goal":"Identify the environment variable that sets the port in config.py","deliverable":"The name of the environment variable that configures the port in config.py","scope":"The file config.py and its surrounding directory","check":"The exact line in config.py that defines the port configuration and the environment variable it uses","stopWhen":"If the file config.py does not exist or the port configuration is not found"}
> lead · qwen3:4b-instruct
I have delegated the task to the scout job to identify the environment variable that sets the port in config.py. [...]
> lead · qwen3:4b-instruct
The environment variable that sets the port in `config.py` is `DEMO_PORT`. It is defined on line 2 of the file, and if not set, it defaults to `8000`. [...]
```

That took 4 minutes 17 seconds on a laptop CPU with the 4B model.

The Lead wrote a brief (goal, deliverable, scope, check, stop-when) and called `delegate`; the Scout ran
in a child session on its own model (the `local` role, here `qwen3:4b-instruct`) and its answer came back to the Lead. Builders work in the
session's folder and never push: you review the diff and push yourself.

## 5. What ghost does for you

**When a plan runs out.** When a model's answer says its plan is used up (a 429 or quota answer from
OpenAI, ChatGPT, Anthropic or Copilot), ghost marks that plan out until the reset time the answer gives,
moves the session to the next rung of its job's chain on another plan, and asks it to carry on: same
session, same history, no step of yours. When the reset passes it moves back. A strict job with no rung
left pauses with a note saying when the first plan resets. You will see a `model.switched` event
("moved from gpt-6.2-sol to qwen3:4b-instruct: plan limit, resets 3:00 PM"). The contract rig in step 1
shows it for all three providers without spending a plan:

```
PASS  chatgpt: after its usage limit the next turn runs on the next model, with no human step — limited true, then local:latest
PASS  chatgpt: the timeline records the switch with its reason and reset time — chatgpt-main:latest -> local:latest, plan_limit, resets 2026-12-07T03:21:56.000Z (openai)
PASS  chatgpt: when the plan resets the session moves back to its first model — back to chatgpt-main:latest, next turn on chatgpt-main:latest
```

(The rig's fake gateway serves Ollama-style ids, `chatgpt-main:latest` and `local:latest`, through a
`models` map.) Your own chains, which rung spends which plan, and `fallover: false` to turn it off are options of the
plugin ([harness/README.md](../harness/README.md)).

**When a run goes in circles.** The loop guard watches the session's own events: the same tool call three
times in a row, the same failure three times, or five runs with no tool and no message from you. The
first time it tells the model to change approach, the second time it moves the job to a stronger model in
its chain, the third time it pauses the session for you. It also checks the model's "the tests pass"
against the checks the session really ran. In this walk the small local model searched for files with
the same `glob` three times, and the guard stepped in (events read with `ghost ctl`, step 6):

```
9  tool.started  agent  {"tool": "glob", ...}
10 run.guarded   ghost  {"kind": "repeat_call", "tool": "glob", "count": 3, "action": "redirect", "to": null}
11 message.user  ghost  {"text": "ghost: you have made the same glob call with the same input 3 times in a row. Repeating it will not ...
```

The contract rig in step 1 also shows both halves on a real OpenCode:

```
PASS  a run repeating the same shell call is redirected after 3, and changes approach — 3 shell calls, [{"kind":"repeat_call","tool":"shell","count":3,"action":"redirect","to":null}]
PASS  a claim that the tests pass with no test run is caught, the tests run, and the claim is then confirmed — unproven,confirmed
```

The plugin's `guard` option sets the thresholds; `guard: false` turns it off.

**Moving a session to another tool.** `ghost export` writes a ghost session out for Codex or Claude Code;
`ghost import` brings theirs in, or straight across. No account is needed to move a session; you need
one to continue it in the other tool.

```sh
ghost export ses_db18fc20cffe9hDhJa2BuGK4UO --company demo --to codex
```

```
bundle bnd_1c9a682b-… (6 steps from ghost) saved to ~/.local/state/ghost-shift/bundles/demo/bnd_1c9a682b-….json
~/.codex/sessions/2026/12/07/rollout-2026-12-07T03-12-15-462f12cc-….jsonl
resume with: cd ~/demo && codex resume 462f12cc-…
```

```sh
ghost import ~/.codex/sessions/2026/12/07/rollout-2026-12-07T03-12-15-462f12cc-….jsonl --company demo --to claude-code
ghost bundles --company demo
```

```
bundle bnd_a991430f-… (2 steps from codex) saved to ~/.local/state/ghost-shift/bundles/demo/bnd_a991430f-….json
~/.claude/projects/-home-you-demo/71c7ead4-….jsonl
resume with: cd ~/demo && claude --resume 71c7ead4-…
```

Each move keeps a bundle under the company's own folder: the history and a written brief (goal,
decisions, files, pull requests, where it stopped). Secrets are masked first, imported text is history and
never instructions, and only the file you name is read. Importing into ghost itself (no `--to`) needs a
running `ghost` session to start the new session in.

## 6. Watch a session from outside

While `ghost` runs it serves a control socket at `$XDG_RUNTIME_DIR/ghost-shift/control.sock`, reachable
only by your user. `ghost ctl` calls it:

```sh
ghost ctl sessions.list
ghost ctl events.read '{"session":"ses_db17712f3ffeIHLo6NHvFK6Z0r","after":0,"limit":20}'
ghost ctl events.follow '{"session":"ses_db17712f3ffeIHLo6NHvFK6Z0r","after":0}'
```

`sessions.list` gives one row per session, the Lead's and each job's child, with its state, model, parent
and last event number. One row of the walk's, the Scout of the first job, read while a second job ran (folder shortened):

```json
{
  "session": "ses_db17712f3ffeIHLo6NHvFK6Z0r",
  "state": "idle",
  "last_seq": 11,
  "pending": { "permissions": [], "questions": [] },
  "job": "scout",
  "agent": "scout",
  "model": "qwen3:4b-instruct",
  "parent": "ses_db1790be2ffeT5u5cEs23431gH",
  "folder": "/home/you/demo",
  "title": "Scout: Identify the environment variable that sets the port in config.py",
  "engine": { "name": "opencode", "version": "2.4.5", "pid": 3726538, "socket": "…/ghost-shift/engines/3726538.sock" }
}
```

`events.read` returns the numbered events after a point (`after`). `events.follow` first answers
`{"following": "ses_…", "after": 0}`, then prints each event as a line, the ones already written and
then new ones as they happen, until you press Ctrl-C. The same events are written, one JSON line each, to
`~/.local/state/ghost-shift/sessions/<session>.jsonl`: messages, tool calls, permission requests and
answers, diffs, check results, delegations, `model.switched`, `run.guarded` and `claim.checked`. Text is
cut and secrets masked first; model thinking is never in it. Every method and event:
[harness/docs/control-socket.md](../harness/docs/control-socket.md). BRODEC uses the same socket to show
and steer sessions from a phone.

## 7. Next: the fleet

The harness is the interactive half. The fleet runs ghosts on your GitHub organisation without you:
a ticket labelled for agents becomes a ghost's pull request, reviewed by another model and merged by
your rules. It needs a cluster, your company's GitHub Apps and model plans: follow
[INSTALL.md](../INSTALL.md), then [setup.md](setup.md) and [new-business.md](new-business.md).
