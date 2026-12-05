# Claude accounts

The agents run on Claude subscriptions, not on API keys. Every subscription is in **the Claude pool**, one development pool that every company shares (the owner, 2026-12-02): an account, numbered from 1, with its own environment, `agent-account-<n>`. A job that runs a model is placed in the environment of the account the planner picked, and gets that one account's token and no other.

## Where the tokens are

In the lab's Vault, typed there by the operator: one entry per business at `<accounts prefix>/<business>` (mount `secret`; the prefix is the business's secret store path `accounts` in `data/vault-paths.json`), one field per account, `claude_1`, `claude_2`, …. **Nothing is stored at GitHub**: the `agent-account-<n>` environments hold no secret. (`accounts.source: broker` in business.yml. A copy without a lab uses `github-secrets`, where each environment holds one secret, `CLAUDE_CODE_OAUTH_TOKEN`: [setup.md](setup.md).)

A model's job gets its token from the account broker in the lab, in two steps and two jobs. First a small `ticket` job, which runs no model and has nothing of a target repository on its machine, shows the broker an identity token that GitHub signed for it. The broker reads from it which repository, workflow file, branch and `agent-account-<n>` environment the job is, and answers with a one-time ticket. Then the model's job, which holds nothing from GitHub at all (an empty job token, no environment, no secret), exchanges that ticket for its account's token in the step before the model runs. No job can ask for another account: the number comes from the environment GitHub put in the identity token, not from any request. The token is masked in the job's log and passed to the one step that runs the model. What the broker checks, and what this does and does not protect against: [security.md](security.md#the-account-broker).

## The Claude pool: adding, rotating or labelling an account

A founder, once, on their own computer, signed in with `bromigos login`:

```sh
bromigos connect claude                         # the next free number
bromigos connect claude --label "company address"
bromigos connect claude --rotate 2              # a new token for account 2
bromigos connect claude --number 1 --label personal   # a label alone, no new token
```

It runs `claude setup-token` itself (the browser sign-in), takes the token from its output without ever showing it or writing it to a file (what passes to the terminal has it cut out), cleans it with the rules `scripts/add_account.py` uses (terminal control sequences and white space out), refuses anything that is not a setup token, and proves it signs in with one tiny request in an empty settings directory. Then it hands it to the lab's connections receiver (`POST /v1/connect/claude/store`, [connections.md](connections.md#connecting)), which writes it, as merged lab code, into the pool's entry: a JSON merge patch of that account's fields alone, `claude_<n>`, `claude_<n>_issued` (today) and `claude_<n>_label`, of the pool's entry (the lab's settings name the business whose entry it is: `claude_pool`), never reading it back. Only a founder of the business whose entry holds the pool may.

Every company's broker reads every `claude_<n>` of that entry (the lab's chart: the pool's own business copies its whole entry; every other business reads it through a template that keeps the `claude_<n>` fields and drops the rest, never a lead's token or a key), so an account added once reaches every company within the lab's refresh interval (about five minutes).

### How many accounts there are

The tick counts the pool by the tokens its broker holds: `GET /v1/lead/pending` answers the numbers of the `claude_<n>` files it has (names only), and the planner picks among 1 up to the first gap. The workflows let a run name any account up to 99, and the broker refuses, at the run's ticket job and before any model starts, an account it holds no token for. So adding an account changes nothing at GitHub: no variable to raise. `AGENT_ACCOUNT_COUNT` counts only when the broker says nothing (an older broker, no broker), and it is the ring a usage-limited run hands its work around (a run on an account above it still hands to the others). The environment `agent-account-<n>` is made by GitHub the first time a job names it; it holds no secret, and the broker checks the branch and the workflow file itself (security.md), so it needs no rule of its own.

`scripts/add_account.py` still writes the same fields with the store's own CLI, for a lab without the receiver; by hand, the same thing is a patch of the entry ([lab-secrets.md](lab-secrets.md#a-claude-account-by-hand)). A setup token lives a year: the broker reads `claude_<n>_issued` and the shift doctor warns 7 days before the year is up ([shift-doctor.md](shift-doctor.md), the `credentials` check), so it is rotated (`--rotate <n>`) before it stops a run.

To retire an account, remove its fields, `claude_<n>`, `claude_<n>_issued` and `claude_<n>_label` ([lab-secrets.md](lab-secrets.md#retiring-an-account)). A run that names an account with no field fails at its ticket job, before any model starts, with a message that says so.

## Rotation, by room left

Every run of Claude Code reports how much of its account's subscription it has used: run with `--output-format stream-json --verbose`, the CLI prints a `rate_limit_event` whenever that changes, with the utilization and reset time of each window (`five_hour`, `seven_day`, ...). `scripts/agentlib/claude_cli.py` keeps the last one of a run and the binding window (the most used one that has not reset) goes into the run's small report file. The trusted job after it (`finish` for an agent run, `file` for a scheduled job; never the model's job) checks that report field by field (a known window name, a utilization between 0 and 5, a reset at most eight days ahead) and writes one line to this month's `Accounts` issue:

    account 2 usage window=seven_day utilization=0.6200 resets=2026-12-01T10:00:00Z run=<run id>

The second review counts too (the related change): a GPT-written change's second review, and a high-risk change's, runs on a Claude account with no tools. Its job hands on the plan windows the CLI reported beside its answer; the trusted job after it (`finish` in a work run, `report` in a review run) checks them the same way and writes the same lines for that account. Before, only writing was counted, and an account could run out sooner than the planner read.

**The ChatGPT plan (account 0) is read the same way** (the related change). Every gate call through the lab's gateway looks at the answer's headers before it reads the answer: the backend's `x-codex-primary-*` and `x-codex-secondary-*` rate-limit headers (`used-percent`, `window-minutes`, `reset-after-seconds`, or `resets-in-seconds` or `reset-at`), bare or with the gateway's `llm_provider-` prefix. A 300-minute window becomes `five_hour`, a 10,080-minute one `seven_day`. The reading goes on with the gate's answer, and the trusted job (`report` in a review run, `review` in a work run) checks it field by field and writes `account 0 usage …` lines, so the plan's share used and its reset show beside the Claude accounts'. The run's summary also names every rate-limit header the gateway passed on (names only, never a value): the one-call check of which ones reach the lab. A banked reset moves the weekly reset, so each reading carries the reset as the headers say it then. Keep the plan's Fast and Ultrafast modes off: they spend 2 to 8 times the included usage.

The planner reads the latest such line per account whose window has not reset yet (a line counts only if github-actions[bot] wrote it from a `work.yml` run on that account, its name ends in `a<account>`, or a `schedule.yml` run) and prefers the free account with the most room left. Accounts within 0.10 of the least used one count as equal and take turns, after the one the last agent run used (read from the name of the latest `work` run); an account with no line counts as unused. With no lines at all this is plain round robin. Accounts that are benched are skipped (below). The status feed shows each account's utilization, window and reset ([status-feed.md](status-feed.md)).

## When an account hits its limit

1. The agent run ends early. The run step reads the CLI's JSON result, decides whether the run ended because of a usage limit, and writes that into a small file in its archive. The other jobs read the file with a size cap and accept only the boolean `true`.
2. The `finish` job adds one comment to this month's `Accounts` issue in this repository: `account <i> limited at <UTC time> by work <repo>#<issue> run=<run id> until=<UTC time>`. A scheduled job that hits a limit writes `... by schedule <id> run=<run id> until=...`. `until` is when the limit lifts, when the run said so: the `resetsAt` of the `rate_limit_event` that refused it, else the time in the limit message ("resets 3pm (America/Los_Angeles)", "resets Feb 8 at 10am", read the way nightshift reads Claude's usage screen). It is left out when neither is known. The issue is created the first time this happens.
3. The same work is started again on another account: one that is not benched and has not had this work yet. `agent-working` stays on. Unfinished work is not reviewed or pushed; the next account starts from the same place. The hand-over is written to the `Runs` ledger.
4. So for one piece of work, each account is used at most once through hand-overs, however often a run reports a limit. When no account is left, the run ends, the label comes off, and the planner starts the work again later; that start counts toward the issue's limit of 4 starts like any other.
5. Who is kept off the account, until the line's `until` (believed when it is after the report and at most seven days and an hour later), or, without one, for `account_cooldown_hours` (5) after the line:
   - **that one work item**, always. A report by a work run speaks for its own work only.
   - **everyone**, only when the report is corroborated: a second, different work item reported the same account, or a scheduled job did. A scheduled job's model has read-only tools and runs no code an agent wrote, so its word is enough. (A second reviewer that hits a limit is recorded as "reviewer unavailable"; the retry goes to the next account in the rotation.)
   - **every business that shares the account**, on one report of any kind, through the account broker's hold (below).
   To clear an account early, delete its lines on the `Accounts` issue: the hold is lifted at that business's next tick.

### Held for every business that shares it

The Claude pool is shared by every company, and each company's ledger is its own, so before 2 December 2026 a limit one company hit was unknown to the other, whose runs then started on the used-up account and failed. Now the account broker keeps a **hold** (`broker/holds.py`; how it is guarded: [security.md](security.md#holds-on-a-limited-account)):

1. **Reported.** After the plan, the tick's `Tell the lead what became of its requests` step (`scripts/lead_tick.py report`) sends the broker every limit report the planner believes from this business's `Accounts` issue, one per account with its latest end (the plan's `accounts.reports`): `POST /v1/holds`, with the tick's identity token. One report is enough, from a work, review or schedule run. The list replaces the last one, so an empty list (or a deleted line) lifts what this business held.
2. **Held.** The broker keeps it under the subscription (a hash of its token), so the same subscription is held in every business that has it, whatever its number there, until the reported reset plus 2 minutes: at most a week and an hour. Each company's broker reads the others' holds every 30 seconds.
3. **Obeyed.** The broker hands out no ticket and no token for a held account: the run's ticket or token step fails before any model starts, saying `account 2 is at its limit until 14:05 UTC`. And `GET /v1/lead/pending` lists the business's held accounts (`holds`), which `lead_tick.py fetch` keeps in the lead file: the planner benches each of them for everyone until its hold ends (`limited` and `until` in the plan, and `held` for the ones the broker named), exactly like an account its own ledger benched. The status feed and the start messages say "benched until" as before.

With no holds, or a broker from before them (no `holds` in its answer, `404` to the report), nothing changes. A hand-over (`work.py next_account`) does not read the holds: one that lands on a held account fails at its ticket step with those words, and the planner starts the work again when an account is free.

Only lines written by `github-actions[bot]` that name a run which checks out count ([security.md](security.md)). What a model's job reports about itself is not trusted beyond this. The worst a run that falsely reports a limit can do: keep its own work item off one account, and through the broker's hold keep that account from every business until the reset it named (at most a week and an hour after the report), and be handed to each other account once. Deleting its line lifts the hold at the next tick.

## What exactly is matched, and that it is unproven

`scripts/agentlib/claude_cli.py`, `usage_limited()`. A run is "limited" only when its final `result` message is an error (`is_error` is true, or its `subtype` is not `success`) AND at least one of these holds:

- the result's `api_error_status` is `429`;
- the result's text matches one of: `usage limit reached`, `hit your ... limit`, `<session|weekly|5-hour|five-hour|daily|opus|sonnet|fable> limit reached`, `limit reached ... resets`, `out of (extra) usage`, `usage limit ... reset` (case-insensitive);
- the run's messages hold a `rate_limit_event` whose `rate_limit_info.status` is `rejected` (the runs ask for the message stream, so this is seen whenever the CLI prints one).

A run that finished normally is never treated as limited, whatever its text says.

**This is unproven.** The shape of the `rate_limit_event` was seen on 2026-11-28 with a setup-token, and in the CLI's own schema; a refusing (`rejected`) event was not, nor was a real limit message. The rest was written from how this CLI version (2.1.332) reports other API errors in its JSON output (`is_error: true`, the message in `result`, an `api_error_status` field) and from the limit messages Claude Code is known to print. No run has hit a real limit yet. Two ways it can be wrong:

- **Missed.** The limit shows up in a shape that is not matched. Then the run is recorded as a plain failure: a new-work issue gets `agent-stuck` ("the Claude step ended failure"), a fix run uses up a start. Nothing loops. Fix: look at the run's log for the message, add the pattern to `LIMIT_PATTERNS`, add a test case in `tests/test_small_parts.py`, remove the `agent-stuck` label.
- **Falsely matched.** A failure that was not a limit is treated as one. Then the work moves to the next account, at most once per account, and an account sits out for 5 hours.

The first time a real limit is hit, read that run's summary and the `Accounts` issue, and confirm the hand-over happened.
