# Setup

Do these in order. Leave `AGENTS_ENABLED` at `false` until the last step: while it is not `true`, no workflow here does anything.

The commands run in a checkout of this repository, the control repository, and take its name from business.yml (`org`, `control_repo`):

```sh
CONTROL="$(sed -n 's/^org: *//p' business.yml)/$(sed -n 's/^control_repo: *//p' business.yml)"
```

## 1. The GitHub App

One App, installed on every repository of the organisation (Organisation settings, Developer settings, GitHub Apps). The examples use an App named `example-agent`. Substitute your own App name.

- Webhook: not active.
- Repository permissions, exactly: **Contents** read and write, **Pull requests** read and write, **Issues** read and write, **Checks** read, **Actions** read, **Commit statuses** read, **Metadata** read. Everything else no access. In particular **Workflows: no access**: that is what stops any agent from changing a workflow file anywhere.
- Install it on **All repositories** of the organisation. `exclude_repos` in business.yml, not the installation, decides where agents work; the planner needs to see every repository to say which ones it leaves alone.
- Note the App ID, generate a private key, and get the bot user's numeric id:
  `gh api 'users/example-agent[bot]' --jq .id`

**A control repository on a person's own account** (a personal space: nothing personal in a company's organisation). `org` in business.yml is then the account's login, and `control_repo` the repository on it. The engine reads the account's repositories the same way (`agentlib/github.py` `org_repos`: an installation's own list; with a person's token, GitHub answers 404 for an account as an organisation, and the repositories that person owns there are listed instead). Two things differ from an organisation:

- **The App.** A company's App is private to its organisation and can't be installed on a person's account. Either set `AGENT_APP` to `none` (below), which suits a space whose only repository is its control repository, or make the App on the account itself (Settings, Developer settings, GitHub Apps), with the permissions above, installed on **Only select repositories**.
- **The runners.** An account has no organisation-level runners. The lab's lane for it is a repository-level scale set (`githubConfigUrl` is the repository's URL), registered with a runner App on the account that has **Administration** read and write and **Metadata** read, installed on that one repository. bromigOS's `bromigos business setup control-repo --repo LOGIN/NAME` makes it and writes its keys to the lab's Vault.

## 2. The environments and their secrets

Settings, Environments. Every environment is limited to the branch `main` (Deployment branches and tags: Selected, add `main`). Create each one by hand BEFORE anything runs: a workflow that names an environment that does not exist makes GitHub create it with no branch rule.

| Environment | Secrets | Used by |
| --- | --- | --- |
| `agents` | `AGENT_APP_ID` (the App ID), `AGENT_APP_PRIVATE_KEY` (the whole `.pem` file), `REVIEW_GATEWAY_KEY` (a key for the in-cluster model gateway, for the reviewers alone; **only with `accounts.source: github-secrets`**: with the account broker the gate's job gets the key for its own `review-gate` ticket and this secret is not read, [security.md](security.md#the-gates-key); with github-secrets it is required: without it no review can give a verdict and nothing is ever pushed) | Every job that talks to GitHub. None of them runs a model. |
| `agent-account-1` | **none** (the first Claude subscription's token is in the lab's Vault, below) | The small `ticket` jobs in front of the jobs that run a model, when account 1 is chosen. The environment's name is what tells the account broker which account the run uses. The model's own job is in no environment. |
| `agent-account-2`, … `agent-account-N` | **none** | The same, for each further subscription. Number them from 1 with no gaps. |

Do not create any of these as repository or organisation secrets: a secret outside an environment is sent to every job, and the whole design is that a model's job is sent one Claude token and nothing else.

```sh
gh secret set AGENT_APP_ID --env agents -R "$CONTROL"
gh secret set AGENT_APP_PRIVATE_KEY --env agents -R "$CONTROL" < example-agent.private-key.pem
gh secret set REVIEW_GATEWAY_KEY --env agents -R "$CONTROL"
```

**A company with no GitHub App yet** (the sandbox, the lab's `docs/sandbox.md`): set the repository variable `AGENT_APP` to `none` and leave the two App secrets out. The tick then mints no App token: its Plan and Act use the workflow's own token, which GitHub limits to the control repository, so the planner sees and changes nothing else (tests/test_tick_no_app.py). A scheduled job mints none either (`schedule.yml`): its prepare job takes the snapshot, and its file job reads, with the workflow's own token, so it sees this repository alone; it files its digest here as always, and files no ticket and reruns nothing in another repository (its digest says how many were not). Work, review and cache runs need the App to reach a target repository, so with `none` their first job is skipped and nothing runs. No workflow mints an App token with `none`: each mint is guarded, or its workflow is one of those three (tests/test_no_app.py; 3 Dec 2026: the sandbox's every scheduled run had failed at the schedule's unguarded mint since 2 Dec). A company whose heartbeat starts every tick can also set `AGENT_TICK_CRON` to `off`, so the clock's ticks are skipped and it never ticks twice. With neither variable set the tick is unchanged. A company with its own proof of the founders' stop (`scripts/act_proof.py`, listed in its `.engine-business`) asks for it with the tick's input `act_proof: yes`.

```sh
gh variable set AGENT_APP -b none -R "$CONTROL"
gh variable set AGENT_TICK_CRON -b off -R "$CONTROL"
```

### The Claude tokens: in the lab's Vault, not at GitHub

`accounts.source: broker` in business.yml (the default). The tokens are typed into Vault by the operator and nothing about them is stored at GitHub: no secret in the `agent-account-<n>` environments, none in the repository, none in the organisation. A small trusted `ticket` job gets a one-time ticket from the account broker in the lab, and the model's job exchanges it for its account's token at the moment it starts ([security.md](security.md#the-account-broker)).

The examples use `example-company` for the business slug. Substitute your own slug.

One Vault entry per business, one field per subscription, numbered like the environments: `claude_1`, `claude_2`, … at `<accounts prefix>/<business>` (mount `secret`), where the prefix is the business's secret store path for accounts (`accounts` in `data/vault-paths.json`). Here `<business>` is `bromigos`. Get each token on a machine signed in to that subscription with `claude setup-token`, then store it with `scripts/add_account.py` ([accounts.md](accounts.md)), which reads it without showing it, from standard input, never as an argument (an argument ends up in the shell's history and in the process list), creates the entry for the first account and changes one field for every further one or a rotation:

```sh
python3 scripts/add_account.py example-company      # the next free number: claude_1 the first time
python3 scripts/add_account.py example-company 2    # that number: add, or rotate
```

The broker serves a new or changed field within a few minutes, without a restart, and answers `404` for an account whose field does not exist. The prefix is one the Vault policies of the lab's other agents deny.

Check without printing a value (the field names only):

```sh
python3 -c 'import sys; sys.path.insert(0, "scripts"); import add_account; print(add_account.vault_fields("example-company"))'
```

### A business without a lab

Set `accounts.source: github-secrets` in business.yml and run `python3 scripts/account_source.py --write`: it rewrites the three workflows to take the token from the environment's secret instead (no ticket jobs, no identity token anywhere, no broker; the model job in its account's environment with an empty job token), takes the status feed's mirror out of the tick (its step and its `id-token: write`: there is no broker to leave a copy with), and the tests hold the files to that. Then each `agent-account-<n>` environment holds one secret, with the same name in each:

```sh
gh secret set CLAUDE_CODE_OAUTH_TOKEN --env agent-account-1 -R "$CONTROL"
```

## 3. The variables

Open Settings → Secrets and variables → Actions → Variables. Substitute your own runner labels and broker endpoints in the examples.

| Variable | Value |
| --- | --- |
| `AGENT_BOT_USER_ID` | The number from step 1. Agent commits are authored as the bot. |
| `AGENT_ACCOUNT_COUNT` | Only without the account broker, or with one from before 2026-12-03: how many accounts there are. With the broker the tick counts the Claude pool by the tokens it holds ([accounts.md](accounts.md#how-many-accounts-there-are)), and this is only the ring a usage-limited run hands its work around. |
| `AGENT_LANE` | The lab lane's runner label, the same as `runners.lane` in business.yml (`example-agents`). The tick runs there. A workflow cannot read business.yml before it has a runner, so this one value exists twice; the tick's first step fails with a clear message if the two differ. |
| `AGENT_TIMER` | The runner label of the heartbeat's own pool (`example-agents-timer`): one small machine at a time that reaches GitHub and nothing else. Never the lane's label: the heartbeat refuses that. Without this variable the heartbeat asks for no runner at all, and ticks are started by GitHub's schedule alone, which can be hours late (section 10). |
| `AGENT_LANE_AMD64` | Optional. The amd64 lane's label, always `AGENT_LANE` with `-amd64` (`example-agents-amd64`): the work and review runs of every repository that projects.yml does not mark `arch: any` ask for it, so they land only on amd64 machines ([how-it-works.md](how-it-works.md#lanes-and-architectures)). Set it after the lab has that pool and before the lab lets `AGENT_LANE` land on arm64 machines. Any other value stops the tick at its preflight. Unset: every job runs where it did before. |
| `AGENT_SHELL` | Optional. The runner label of the lane's shell pool (`example-agents-shell`): the jobs that run a model go there, whose only way out is the lane's egress proxy, and the author's ticket names the run's repository for its egress grant ([security.md](security.md#the-egress-grant)). Set it only after you deploy a shell pool and a broker that supports the egress grant. A broker from before the grant refuses a ticket that names a repository. Unset: every job runs on the lane, as before. |
| `AGENT_SHELL_ANY` | Optional. The shell pool's wide label, always `AGENT_SHELL` with `-any` (`example-agents-shell-any`). The author's model job of a repository that projects.yml marks `arch: any` asks for it, so it may land on a shell machine of either architecture ([how-it-works.md](how-it-works.md#lanes-and-architectures)). Every other model job keeps `AGENT_SHELL`. Set it only after the lab gives that label to its shell sets, and to the amd64 one too, so there is always an amd64 place. A work run's prepare job stops on any other value. Unset, nothing changes. |
| `AGENT_SHELL_SIZES` | Optional. The shell pool's other sizes the lab has, space-separated: `AGENT_SHELL` with `-small` or `-large`, optionally followed by `-any` (`example-agents-shell-small`). A repository whose `sandbox` in projects.yml is `small` or `large` gets that set when it is listed here, else the standard one ([how-it-works.md](how-it-works.md#sandbox-sizes)). A work run's prepare job stops on any other value. Unset, every model job asks for the standard set as before. |
| `GIT_MIRROR` | Optional, and usually not needed: business.yml `caches.git_mirror` is the company's lab git mirror's read address, `http://git-mirror.git-mirror-<business>.svc.cluster.local:8080`. This variable, when set to such an address, is used instead. With either one, a work run's prepare job asks the mirror to fetch the target and wait until it is current, then clones from it with no GitHub token. It clones from GitHub as before when the mirror is not current, is away, or a fetch from it fails, and its log says which (`Clone: from the lab's git mirror` or `Clone: from GitHub; ... (why)`). GitHub stays `origin`, and every push goes there. Set the address only once the mirror is verified and the lanes may reach it. |
| (business.yml `runners.shells`) | Not a variable: the shell pool's sets, each by its own label with `arch` and `runners`. Listed, the planner sends each standard-size run's model job to the set with the most free room its repository's architecture may use, instead of a label several sets share ([how-it-works.md](how-it-works.md#which-shell-set)). Unlisted, the variables above decide as before. |
| `AGENT_BROKER_URL` | The account broker's address inside the lab's cluster, with no path: `http://broker.fleet.svc.cluster.local:8080`. It is also the audience of the identity token a ticket job, and the tick's mirror step, asks GitHub for, so it must be exactly the audience the broker is configured with. Not needed with `accounts.source: github-secrets`. The tick's first step fails with a clear message if it is missing. |
| `AGENT_BROKER_WAKE_URL` | The account broker's wake port, with no path: `http://broker.fleet.svc.cluster.local:8087`. Only for a business with `tickets.plane.early_tick: true`: the heartbeat asks it whether Plane's webhook rang (docs/plane.md, "The early tick"); it is the one port of the broker the heartbeat's pod may reach. Without it the heartbeat only sleeps. |
| `LEAD_AUTOSTART` | `true` lets the lead's requests start work by themselves where `policy.yml` allows ([lead.md](lead.md)). Anything else, or unset: every ticket the lead asks for is only proposed. Leave it unset until the lead runs and you have watched a few proposals (section 11). Without the account broker it does nothing. |
| `AGENTS_ENABLED` | `true` to run. Anything else: everything stops. Set it last. |

```sh
gh variable set AGENT_ACCOUNT_COUNT -R "$CONTROL" --body 2
gh variable set AGENT_LANE -R "$CONTROL" --body example-agents
gh variable set AGENT_TIMER -R "$CONTROL" --body example-agents-timer
gh variable set AGENT_BROKER_URL -R "$CONTROL" --body http://broker.fleet.svc.cluster.local:8080
gh variable set AGENT_BROKER_WAKE_URL -R "$CONTROL" --body http://broker.fleet.svc.cluster.local:8087
```

If `AGENT_LANE` is missing when the system is switched on, the tick falls back to a GitHub-hosted runner, fails its first step every 10 minutes, and uses a billed minute each time. Set it first.

## 4. The gateway models

The reviewers are reached through the model gateway named in `business.yml` (`review.gateway_url`). The key in `REVIEW_GATEWAY_KEY` must be allowed to call every model named there:

| `business.yml` | Model here | How it is called | What for |
| --- | --- | --- | --- |
| `review.prefilter_model` | `hive` (local) | `POST /v1/chat/completions` | Notes for the reviewer. Advisory; set it to `""` to do without. |
| `review.gate_model` | `gpt-6.2-sol` (a frontier model the gateway forwards to) | `POST /v1/responses`, the prompt as one message in list form, `stream: true`, `store: false` | The verdict that gates every push. Required. |
| `review.gate_fallback_models` | `gpt-5.6-sol` | The same call | Stands in for the gate model, in the order listed, only when the gateway says the model before it cannot serve right now: HTTP 429 or 5xx twice, no connection twice, or an HTTP 400 or 404 that says the model is unknown, not supported or not allowed for the key. Never after a model answered, whatever it answered. Optional; at most four. |
| `review.vision_model` | `gpt-6.2-sol` (the gate model unless named) | `POST /v1/responses` as above, with each picture as an `input_image` data URL (`review.vision_api: chat` for an OpenAI-compatible chat model: `image_url` parts) | The design judge: a visual ticket's renders ([media.md](media.md#the-design-judge)). Must be of another family than `agent_model`. The schedule jobs' gateway key (the broker's `gateway_key`, for `schedule-local`) must list it too, for the UI review's eyes. |

The gate's answer is read from the stream (server-sent events). It counts only if the gateway answered HTTP 200, the stream holds exactly one `response.completed` event whose `response` has `"status": "completed"` and exactly one `output_text`, and the stream ended after that event: with `data: [DONE]`, or by ending. A `response.failed`, `response.incomplete` or `error` event, a stream over 8 MB or one that takes more than 10 minutes is no answer. The pieces of text the stream carries while the model writes are never put together. All gate models together get 18 minutes.

The second reviewer can use the same authorized gateway: set `review.second_reviewer: gateway` and `review.second_models: [copilot-gemini-4-neon, copilot-claude-sonnet-5.5, gpt-6.2-sol, gpt-5.6-sol]`. These are fleet gateway aliases, not local CLI model names. The list must contain one to five distinct model names whose families are known. Only candidates of another family than the gate that approved are asked, on every change (gated or not): with a GPT gate, Gemini then Claude. The model must be on the business's review key. `copilot.on: false` removes Copilot candidates from this list as from the gate's fallbacks. Each second review is a new tool-free request with `store: false`; no author transcript or gate answer is included. The list falls back only on unavailable models, never after a rejection or malformed answer. The gate and second each have an 18-minute request budget inside a 45-minute workflow step.

`review.second_reviewer: claude` retains Claude Code with no tools on an `agent-account-<n>` subscription; `""` disables the second tier. `review.high_risk_paths` lists paths requiring it. `work_gpt.merge: after_review` and `work_local.merge: after_review` require the configured second reviewer for every change those writers make. Explicit `after_claude` retains the Claude requirement for either writer. Gated engine paths require known, different gate and second families in either mode; if the configured routes cannot supply that pair, the result is unavailable with the missing-family reason.

Check them before switching on, from a machine that can reach the gateway:

```sh
curl -s "$GATEWAY/v1/chat/completions" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{"model":"hive","messages":[{"role":"user","content":"say ok"}]}'
curl -sN "$GATEWAY/v1/responses" -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{"model":"gpt-6.2-sol","instructions":"Answer in one word.","input":[{"type":"message","role":"user","content":[{"type":"input_text","text":"say ok"}]}],"stream":true,"store":false}'
```

The second must answer with a stream of `event:` and `data:` lines that holds exactly one `response.completed` event, with `"status": "completed"` and one `output_text` in its `response`, and then `data: [DONE]`. Run it again with each model of `review.gate_fallback_models` (here `gpt-5.6-sol`). An `input` that is plain text is not a valid check: the newer models refuse it with HTTP 400 `Input must be a list`, and the reviewers never send it.

## 5. Labels

Nothing to do. The workflows create labels where they are first needed: `agent-ready` is the only one a person applies, and GitHub offers to create it the first time you type it on an issue. `agent`, `agent-working`, `agent-stuck`, `agent-blocked`, `agent-filed`, `agent-lead` in the target repositories and `digest`, `schedule:<id>`, `agent-state` here appear on first use.

## 6. The runners, and artifacts

- Every repository, private and public: the lab lane, `runs-on: example-agents` (`runners.lane` and `runners.public` in business.yml are the same label here). One throwaway machine per job, `sudo`, no Docker. The image needs git (2.40 or newer is best), tar, Python 3.10 or newer and time zone data (the `tzdata` package). Most jobs install the time zone data themselves if it is missing; the tick's job does not, because nothing is installed on a machine that holds the App's key and can ask GitHub for identity tokens: without it the tick fails at "Check the runner" and says so. The lab's lane image has it. No `gh` is needed: the scripts talk to the API themselves, and the agent has no GitHub access.
- Two architectures: once the lab lets `example-agents` land on an arm64 machine too, the work and review runs of a repository that projects.yml does not mark `arch: any` must ask for the amd64 lane instead, `example-agents-amd64` (the variable `AGENT_LANE_AMD64`; [how-it-works.md](how-it-works.md#lanes-and-architectures)). Set the variable first, widen the lane after.
- Why public repositories too: agent jobs are started only from this private repository, by an allowed person or the bot, and run no outside contributor's code. The ordinary pull-request CI of public repositories is unrelated to this repository and stays on GitHub's runners.
- Egress the model's jobs need from the lab: Anthropic (api.anthropic.com and claude.ai), registry.npmjs.org (the pinned Claude Code CLI), GitHub's artifact service, and whatever each repository's own build needs. The other jobs need GitHub and, for reviews, the in-cluster model gateway (which in turn needs to reach the gate model's provider).
- The ticket jobs, the model's jobs and the tick also need the account broker (`AGENT_BROKER_URL`), which is inside the lab and answers only the business lanes; that is why the ticket jobs run on the lane too. The ticket jobs need GitHub's identity-token endpoint as well (on the internet, at the address the runner is given). The broker in turn fetches GitHub's signing keys over HTTPS. Its image is built here by `.github/workflows/broker.yml` (`agent-broker:sha-<commit>` in the organisation's package registry; the run's summary has the digest the lab pins).
- Artifacts carry the work between jobs (the clone and the prompt in, a git bundle and a few text files out). They are stored by GitHub against this repository's Actions storage, which is small on the Free plan (500 MB). Each run deletes its artifacts in its last job, and they expire after a day if that job never runs; a checkout larger than `max_artifact_megabytes` (1500) is not handed to an agent at all. If storage still runs out, uploads fail and runs end as stuck: lower `clone_depth`, or exclude the large repository.

## 7. Check before switching on

```sh
python3 -m unittest discover -s tests            # the rules
python3 scripts/plan.py --check                  # business.yml and schedules/ load
GH_TOKEN=$(gh auth token) python3 scripts/plan.py --dry-run --accounts 2    # what the first tick would do
```

The dry run uses your own token to read; it changes nothing. It also shows which schedules the next tick would start (only those whose time passed within the last 3 hours).

## 8. Switch on, and the first run

```sh
gh variable set AGENTS_ENABLED -R "$CONTROL" --body true
```

Once the workflows are on `main`, run these checks in order and read each run's summary.

1. **The tick.** Start the heartbeat (section 10), which starts a tick at once, or wait for GitHub's schedule (or `gh workflow run tick.yml -R "$CONTROL"`). Its summary lists the repositories in scope, "Nothing to do" or the schedules it started. If it fails at "Preflight", the message says which variable is wrong; at "Mint a read-only token", the App secrets or the installation. Its step "Mirror the status feed into the lab" never fails the run: read its log. It says that the feed was left with the account broker, or carries a warning that says why not (the broker in the lab is older than this workflow, the broker refused the job's identity, the step before left no feed). That step is the first test of the mirror; the second is a read from a workload the lab lets in (section 9).
2. **A schedule.** The tick starts one only within 3 hours after its time. To try one at once: `gh workflow run schedule.yml -R "$CONTROL" -f schedule=agent-summary -f runner=example-agents -f account=1`. Expect an issue here labelled `digest`. A run you start by hand like this needs no line of the planner's in the run ledger: its first step says "Started by hand by <you>", and the ledger gets a line that says so. (A run started with a workflow's own token is another matter: it must find the planner's line for exactly its inputs, or it stops in that first step: [security.md](security.md), "A start the planner did not decide".) This is also the first test of the artifact hand-over, of the account broker (the `Ticket (schedule)` job, then the model job's step "Exchange this job's ticket at the account broker": if either fails, its message says whether the broker did not answer, refused, or has no token for the account, and the broker's log has the reason) and of a Claude token on a runner. If a model job fails and you want to run it again, use "Re-run all jobs", not "Re-run failed jobs": a ticket is single-use, and only the ticket job can get a new one. Keep debug logging off in this repository (it would print tickets into logs).
3. **One small issue** in a private repository with CI: a typo, a stale sentence. Label it `agent-ready`, and do not edit it afterwards. Follow the list in the README; this month's `Runs` and `Reviews` issues here show the start and the verdict before anything appears in the target repository. This is also the first test of the artifact hand-over by id and hash, and of the gate reviewer.
4. **A fix run.** Easiest to see on an issue whose first attempt fails a check.

These checks cover the first start. Verify the usage-limit hand-over when a run reaches its account limit ([accounts.md](accounts.md)).

## 9. The status feed's mirror (with the account broker)

Nothing to set at GitHub: the tick's step uses `AGENT_BROKER_URL`, and the broker takes a feed from the tick's job of every business it has configured. In the lab:

- **The broker's image must be one that has the mirror** (built from this repository's `main` after the mirror was merged; the `Broker` workflow's summary has the digest the lab pins). An older image has no route for the feed and takes no body over 1024 bytes on any route, so it answers the tick's step `413` (`404` for a feed under 1024 bytes, which a real one never is); the step says "the account broker in the lab is older than this workflow", a warning on every tick until the lab pins the new one. The new workflows work with the old image, and the new image with the old workflows; neither order breaks tickets.
- **The lab's network policy must open the broker's readers' port (8082) to the screens that read the mirror, and to nothing else**: never to a business lane ([security.md](security.md#the-status-feeds-mirror)). The lab's lane check proves the second half from inside a lane.
- **Pinning a new image restarts the broker.** With its state volume (`BROKER_STATE_DIR`, local disk on its node) the tickets and grants of running jobs come back after the restart and the jobs go on; the mirror stays empty until the next tick ([security.md](security.md#the-account-broker), "What survives a restart"). Without the volume every outstanding ticket and grant is forgotten: then pin when no model job waits for a runner, or accept that such a run is started again (it takes its start back).

Check, from a workload the lab's policy lets in:

```sh
curl -s http://broker.fleet.svc.cluster.local:8082/v1/feed
```

`{"schema":1,"feeds":[]}` until the first tick after the broker started; then one entry per business, with `received_at` moving at every tick ([status-feed.md](status-feed.md#the-mirror-in-the-lab)).

## 10. The heartbeat (with a timer pool)

GitHub's `schedule` trigger is not a clock: it starts runs late or not at all (here, a schedule of ten minutes went more than two hours without one run). `heartbeat.yml` is the fleet's own. It needs a runner pool of its own in the lab, named in `AGENT_TIMER`:

- one machine at a time is enough (a beat holds it for the whole interval, asleep), small, **not root, no docker**, with git and Python 3.10 or newer; nothing is installed on it and no time zone data is needed;
- its network reaches **GitHub and nothing else**: not the model gateway, not web search, not the account broker on either port, nothing else in the lab. The job holds a token that can start workflows here ([security.md](security.md), "The heartbeat"), so it gets the smallest room there is;
- it is not the lane. The script refuses to start anything if `AGENT_TIMER` is the label the agents' jobs use.

**Start the chain, once,** after `AGENTS_ENABLED` is `true` and `AGENT_TIMER` is set:

```sh
gh workflow run heartbeat.yml -R "$CONTROL"
```

From then on each beat starts the next. The interval is `limits.tick_minutes` in business.yml (10; 2 to 30), changed with a pull request like every other setting; the beat after the merge uses it.

**See that it is alive:**

```sh
gh run list -R "$CONTROL" --workflow heartbeat.yml --limit 3   # one `in_progress` (asleep), sometimes one waiting behind it
gh run list -R "$CONTROL" --workflow tick.yml --limit 5        # a tick about every tick_minutes, event `workflow_dispatch`
python3 scripts/status.py --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["driver"])'   # heartbeat
```

A beat's log has three lines: what it did about the tick, when the next beat is due, and that it started the next heartbeat. Cancelled heartbeat runs in the list are normal: a run that arrived while another was already waiting (the hourly restarter, a second `gh workflow run`) and gave way; GitHub keeps one waiting run per workflow group.

**How it stops.** With the kill switch: the next heartbeat's job is skipped, starts no successor, and the chain is over (a beat that is asleep finishes its sleep first, and the tick and the heartbeat it then starts are both skipped at once, on no runner). Cancelling the running heartbeat also breaks the chain, but only until the restarter's next run. Disabling `heartbeat.yml` stops it for good while the rest keeps its state.

**How it starts again.** After switching on: `gh workflow run heartbeat.yml`. If a beat failed to start its successor (its run is red and says "THE CHAIN IS BROKEN"), or its machine went away mid-sleep: the same command, or wait for the restarter, the workflow's own hourly `schedule`, which is GitHub's and so may itself be hours late. Until one of the two happens, ticks come only from `tick.yml`'s own schedule.

**Without a timer pool** (`AGENT_TIMER` unset; a business without a lab): nothing to do, and no heartbeat. `tick.yml`'s schedule is the only clock, and the fleet moves when GitHub gets to it. Do not point `AGENT_TIMER` at a GitHub-hosted runner in a private repository: a beat sleeps for the whole interval on billed minutes.

## 11. The lead (with the account broker)

The lead lets the owner start work from his private chat ([lead.md](lead.md)). Nothing to set at GitHub until self-starts are wanted (`LEAD_AUTOSTART`, below); the tick's two steps for it use `AGENT_BROKER_URL`. Merged alone, nothing changes except that every tick asks the broker for pending requests: an older broker has no such route and the step says so in one warning ("the account broker in the lab is older than this workflow"), and a new broker with no lead deployed answers an empty list.

In the lab, in this order:

1. **The broker's image must be one that has the lead's port** (from this repository's `main` after the lead was merged; the `Broker` workflow's summary has the digest). Its chart gets the fourth port, `8083` (`BROKER_LEAD_PORT`), as a container port and a Service port, and, per business, one more key in the secret the account files come from: `lead_token`, a random value of 32 to 256 letters, digits, `-` or `_` (`openssl rand -hex 32`). The broker reads it from `<accounts>/<business>/lead_token` on every request. A business without the file has no lead. The network policy opens `8083` to the lead's pods of that business and to nothing else (never a lane), as it opens `8082` to the readers only. Pinning a new image restarts the broker ([security.md](security.md#the-account-broker), "What survives a restart").
2. **The lead itself**, one per business (`helm/lead` in the lab's repository, namespace `lead-<business>`). The image is `ghcr.io/<org>/agent-lead`, pinned by the digest the `Lead` workflow's summary reports. The container:
   - runs the image's entry point, as the image's user `65532:65532`, read-only root filesystem, no capabilities, `allowPrivilegeEscalation: false`;
   - listens on `8090` (`LEAD_PORT`; `LEAD_BIND` defaults to `0.0.0.0`): `POST /v1/intake` and `GET /healthz` (the liveness and readiness probe);
   - reads its settings from `/config/config.json` (`LEAD_CONFIG`; a ConfigMap, read-only), shaped like `lead/config.example.json`: `business` is the broker's name for the business (business.yml's `business` in lower case, other characters as hyphens: the tick drops a request that names another), `broker_url` the broker's Service on `8083`, `gateway_url` the model gateway, `local_model` and `frontier_models` (`hive`; `gpt-6.2-sol` then `gpt-5.6-sol`), `kinds` and `max_changed_lines` as in `policy.yml` (they only choose the words VECTOR says; the tick decides by the file);
   - reads three secrets from files it names, each mounted read-only from the secret store and read when used (a rotation needs no restart): the token the messenger bridge must show (`intake_token_file`), the broker's `lead_token` of that business (`broker_token_file`), and a gateway key allowed to call exactly its three models (`gateway_key_file`);
   - writes one thing, its append-only log, to a small volume at `/data` (`log_path`, at most `max_log_bytes`, 50 MB by default; past that it keeps no more and says so in its process log);
   - needs egress to the gateway and to the broker's `8083`, and nothing else (no GitHub, no internet); ingress on `8090` from the messenger bridge's pods only. The namespace goes on the operator identity's privileged list like the other lab services.
3. **The messenger bridge** gets the lead's address (`BRODEC_LEAD_URL`, `http://<the lead's Service>:8090`) and the same intake token as a file; it posts only the owner's own turns in his private chat, with `provenance: owner_verified`.

Check, from a pod the policy lets in (the lead's, for the broker):

```sh
curl -s -H "Authorization: Bearer $(cat /tokens/broker/token)" http://broker.fleet.svc.cluster.local:8083/v1/lead/results   # {"schema":1,"results":[],"next":0}
curl -s http://<the lead's Service>:8090/healthz                                                                                         # {"status":"ok"}
```

and from inside a lane (the lab's lane check), that neither `8083` nor `8090` answers.

**Then watch proposals first.** With `LEAD_AUTOSTART` unset, every request becomes a proposal in the Proposed lane ("Proposed by the lead"), with its rule in the Lead ledger here. When they look right, switch self-starts on:

```sh
gh variable set LEAD_AUTOSTART -R "$CONTROL" --body true
```

and off again with any other value. `policy.yml` (its owner, review date, kinds, limits) changes by pull request.

## 12. Plane (with the account broker)

Work items in the company's Plane can be handed to the ghosts ([plane.md](plane.md)). Three pieces:

1. **The broker**, in the lab's repository (`helm/agent-broker`): the business's Plane (its API's address inside the lab and the workspace's slug) in the chart's values, the Plane token from the secret store (the business's secret store path `plane` in `data/vault-paths.json`, field `api_token`) mounted as `<plane dir>/<business>/plane_token`, a network rule from the broker's pod to Plane's API, and the broker's pod in Plane's own `apiCallers`. An image built after Plane's routes were merged here (the `Broker` workflow's summary has the digest).
2. **Plane**: the label `ghost-ready` in each project, `repo:<name>` labels as wanted. The token's member must be able to comment on, link and change the state of the projects' items.
3. **business.yml**: `tickets.plane` ([plane.md](plane.md#businessyml)).

Then test it with one item ([plane.md](plane.md#test-it-with-one-item)).

## 13. The media kit (with the account broker)

Ghosts can record and narrate demos ([media.md](media.md)). Nothing needs to change here, because the switch is the broker's media configuration. Everything else is in the lab's repository (its `docs/business-lanes.md`, "Media"):

1. **A writer key for company storage**, which the operator stores in the lab's secret store at `<media prefix>/<business>` (the business's secret store path `media` in `data/vault-paths.json`; fields `s3_access_key` and `s3_secret_key`). The lab's storage setup makes the bucket `agent-media` and a user with that key that may only put and get objects under `<business>/`.
2. **The broker**: the media configuration in the chart's values (the voice service's and the storage's addresses inside the lab, the bucket, the business's voices, and which purposes get a grant: `author`), the writer key mounted as `<media dir>/<business>/s3_access_key` and `s3_secret_key`, the fifth port (8084) open to the lanes, and network rules from the broker's pod to the voice service and the storage. Also an image built after the media port was merged here. The `Broker` workflow's summary has the digest.
3. **The lanes' egress** to the broker's port 8084, and nothing else new. Lanes still reach neither the voice service nor the storage.

Then run the lab's lane check and start one run whose issue asks for a demo. Its receipt lists the files it stored under **Media**.

## 14. Linear (with the account broker)

For a business whose work is in Linear ([linear.md](linear.md)): the broker's Linear configuration and the key from the secret store in the lab's repository, a network rule from the broker's pod to `api.linear.app`, the labels in Linear, and `tickets.linear` in business.yml ([linear.md](linear.md#running-it)). Then test it with one issue ([linear.md](linear.md#test-it-with-one-issue)).

## Tuning

Public repositories are in scope while `scope.include_public` in `business.yml` is `true` (here it is, since 2026-11-27). With `false` the dry run lists them under "left out" with that reason. Change it with a pull request here.

Everything else is in `business.yml` too: how many agents at once, turns and minutes per run, fix rounds and review rounds, the largest change that is reviewed, the grace period for repositories without checks, the reviewers' models and the high-risk paths, the merge method. Change it with a pull request here; `ci.yml` checks that the file still loads.

The model an author or fix run uses is `agent_model` in business.yml; empty means the subscription's default. Scheduled jobs use `schedule_model`, set the same way and independent of it, or `local` for the lab's own model (`schedule_local`; [schedules.md](schedules.md#which-model)); a job can name `model: local` or `model: frontier` itself.

The Claude Code CLI is pinned in one place, `scripts/agentlib/pins.py`: version and SHA-512. Agent runs, the second reviewer and scheduled jobs all download that one binary from npm and check it before running it. The file says how to bump it. The actions the workflows use (`actions/checkout`, `actions/create-github-app-token`, `actions/upload-artifact`, `actions/download-artifact`) are pinned by commit SHA in the workflow files.
