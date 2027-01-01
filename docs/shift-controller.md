# The shift controller

Design, 2026-12-12 (architecture phase P2, [control#2828](https://github.com/example-org/control/issues/2828); the whole plan is the
architecture page "Less GitHub, fewer waits"). Status: shadow is being built. Nothing below acts until its row in
[Rollout](#rollout) says so.

The tick is a 15-minute GitHub Actions job on a throwaway runner. It forgets everything between runs, reads the whole
organisation again every 10 minutes, and falls back to reading every ledger from GitHub when the session store is down
(about 2,200 calls instead of about 680). On 2026-12-12, 69 of 86 ticks failed or were cancelled.

The shift controller is the same planner as a long-running service in the lab: one Deployment per company. It wakes on
events, keeps its cache between passes, and waits when the store is down instead of reading GitHub.

## Decision: a plain controller for the tick, Hatchet for the work runs

The infrastructure research (2026-12-12) recommends Hatchet (MIT, Postgres) as the fleet's durable engine. On 2026-12-12 the
owner gave standing permission to adopt better infrastructure, so cost and "something new to run" no longer count against it.
The question is only which base is better for each job. The decision:

- **The tick (P2) is a plain controller:** one process per company, running the existing plan code in a reconcile loop.
- **Hatchet is the engine for the work runs (P8).** It replaces the store-side `shift_queue` table this page used to plan.
  It may be deployed in the lab (helm, its Postgres in our database pattern, internal only) as soon as a builder takes it;
  it does not wait for P2.

Why not Hatchet for the tick:

1. **The tick is a reconcile loop, not a workflow.** A pass reads the world and decides. It is level-triggered and
   idempotent, and its state lives in the store, Plane and the forge, so a crash loses nothing and the next pass redoes it.
   Durable execution checkpoints steps so they can resume after a crash; a pass has nothing to checkpoint. The Kubernetes
   controller pattern (watch, cache, periodic resync) is the right shape for it.
2. **The shadow must compare like with like.** P2 runs `scripts/plan.py` unchanged, from the control repository's default
   branch, exactly as the tick does. A Hatchet durable task replays its code, so the code must be deterministic. The planner
   reads live state, so it would have to be rewritten first, and the shadow would then compare two programs instead of two
   runtimes.
3. **The planner should not depend on more than it needs.** With Hatchet under the tick, a pass needs Hatchet's engine,
   its Postgres and a gRPC SDK in an image that is standard library only today. Each is one more way for planning to stop,
   and none of them gives the tick anything. A single-replica Deployment is already the one-pass-at-a-time claim, and the
   broker's bell is already the trigger.

Why Hatchet for the work runs: they are many long, failure-prone runs, and Hatchet gives them per-key concurrency (per
repository, per company), rate-limit keys (per App installation, reset-aware), retries, and refreshable timeouts as
heartbeats. That is the queue the coordinator asked for (time-limited claims, quota re-queue, least-loaded placement)
without writing it ourselves. The controller becomes Hatchet's producer at takeover: in `act` it starts a work, review or
schedule run by pushing a Hatchet event instead of dispatching a GitHub workflow. Planning (controller) and running
(Hatchet) stay separate.

**Either forge.** The controller reads the control repository's code from GitHub or from the lab's Forgejo
(`SHIFT_FORGE`, #2858). It plans with the control repository's own scripts, so whichever forge those scripts talk to is the
forge it drives. The planner's forge seam (`agentlib/github.py` behind one interface, for issues, pull requests, checks and
merges) is its own step, needed when ghosts' internal pull requests move to Forgejo. The broker would mint a Forgejo token
the same way it mints the GitHub one.

## The design, and the patterns it follows

The research's transferable patterns (platforms research, 2026-12-12: patterns 1, 2, 3, 5 and 8). Each row says which phase
builds it.

| Pattern | Here | Phase |
|---|---|---|
| **A Postgres work queue with time-limited claims.** Webhooks and events only add rows; workers claim rows with `FOR UPDATE SKIP LOCKED` and renew a lease as a heartbeat; a lapsed claim goes back to the queue (OpenHands Automation's `dispatcher.py`) | The bus's `event.received` rows are the rows events add; the controller is woken for them and never acts on an event's content. The pass itself is single-writer: in shadow it is the one process of its Deployment (`Recreate`, one replica). At takeover the claim moves into the store as `shift_claim` (company, holder, `claim_until`), renewed each pass. The Actions tick claims the same row before it acts and yields while the controller's claim is fresh. A lapsed claim (a dead pod) is the tick's to take: that is the fallback. P8's queue is Hatchet's (time-limited claims with refreshable timeouts, concurrency keys per repository and company); the controller only adds runs to it | P2 (pass lease), P8 (Hatchet) |
| **The conversation is an append-only log in the store, so any worker can continue** | Transcripts and handoffs already go to the store per session. P7's `workspace` row and snapshot make a stopped attempt continuable by any family or account | P7 |
| **Quota-blocked work is re-queued for the provider's reset time** | The controller defers its own next pass to GitHub's `x-ratelimit-reset` when its token's allowance is below the floor, instead of failing. Claude accounts are already benched until their reset (holds.py). In Hatchet that is a rate-limit key per installation and account, re-queued at the reset | P2 (GitHub), P8 (runs) |
| **Least-loaded placement** | Slots become Hatchet worker slots from one lab-wide pool, and a run goes to the least-loaded pool with room. The capacity controller turns on after its comparison | P8 |
| **Short-lived, per-run App tokens** | The controller holds no App key. The broker mints its token: in shadow the events App's read-only token (at most an hour, re-minted 10 minutes before it lapses); at takeover a write token per pass, scoped to the plan's `write_repos`, as Act's is now | P2 |
| **GitHub as an event source, not a database** | Woken by the bus; every GitHub read is conditional (the kept ETags); P4 and P5 take the rest | P2 to P5 |

### What it is

`scripts/controller.py`, in its own image (`shift-controller:sha-<commit>`, built by `.github/workflows/controller.yml`), as
the lab-infra chart `helm/shift-controller`: a Deployment per company in its own namespace, one replica, `Recreate`, a
`local-path` volume for its state, read-only root, not root.

Each pass, in order:

1. **Wait for a reason.** Its own bell (`POST /v1/wake` on the broker's wake port, its own listener, so a ring it takes is
   never the heartbeat's), or the light resync timer (10 minutes), whichever comes first. Rings within two minutes of a pass
   are folded into the next one.
2. **The store first.** It asks the broker for the ledgers and runs the store keeps (`scripts/ledgers_fetch.py`, the tick's
   own step). Any ledger missing, or the fetch failing, means the store is down: it says so, plans nothing, reads nothing
   from GitHub, and tries again after a backoff (30 s doubling to 10 minutes). **It never falls back to GitHub.**
3. **Its token.** `POST /v1/controller/token`; the broker hands out the same token until 10 minutes before it lapses.
4. **The allowance.** `GET /rate_limit` (free). Below the floor (30% of the hour's allowance in shadow, so the events App's
   checks watcher and tick keeper keep theirs), it defers to the reset.
5. **The code.** The control repository's default branch, as the tick checks it out: one conditional read of its head (a
   304 is free), and the tarball only when the head moved. It runs that branch's `scripts/plan.py`, so a merged change to
   the planner reaches the controller without a new image, exactly as it reaches the tick.
6. **Plan.** With its token, the ledgers file, and the answers it kept from its last full plan (`plan-kept.json` becomes the
   next pass's `plan-kept-in.json` on its volume: no artifact, no download).
7. **Shadow: compare, never act.** It reads the newest finished tick's `cycle-plan` artifact and compares the two plans'
   decisions by kind, repository and number. One JSON log line per pass: outcome, calls, seconds, the decisions only the
   controller made, the ones only the tick made, and the counts so far.
8. **The open-ticket rule, every pass** (field research of 14 Dec 2026, idea 1). Every open ticket with the start label has
   a run (a work run active now, or its `working` label), something the plan does about it (an action naming it), or a
   wait with its reason. The plan lists the ones with none of these (`unexplained`, planner `unexplained`: repository,
   number, title; at most 50), and the pass's log line counts them (`unexplained`, and `unexplained_first`, the first five).
   Reported only: a wake for each through the hand-off ladder is the next step.

### Its identity

The controller proves what it is with its pod's projected ServiceAccount token (audience
`agent-broker-<company>-controller`, 10 minutes), which the broker checks with TokenReview (`broker/shiftcontroller.py`):
authenticated, for that audience, exactly `system:serviceaccount:<namespace>:shift-controller`, and bound to one pod. The
broker's configuration (`BROKER_CONTROLLER_CONFIG`) names each company's namespace, its GitHub organisation and its mode.

In **shadow** it may ask for its read token, the store's ledgers and runs, and its bell, and nothing else. Every route that
takes, files or writes (the lead's requests, the trackers' items, the desk's and the events' tickets, the feed, the
ledgers' writes, the holds) stays the tick's alone: a shadow that took a ticket would take it from the tick.

Its read token is the company's events App's, because that App is read-only by construction and its key is already in the
lab. Its allowance is its own, so the shadow never spends the tick's. The planner reads commit statuses, so the events
App gains **Commit statuses: read**. The owner approves that once with `bromigos connect github --company <name> --events`,
which opens the App's permissions page. Until then the broker reads the installation's permissions first and refuses the
token as `events_app_lacks_statuses` (its log line names the step), rather than asking GitHub, which answers a bare 422.

### What it reports

Per pass, one log line `{"event": "shift_pass", ...}`: `woke` (`event`, `resync`, `start`), `outcome` (`ok`, `store_down`,
`no_allowance`, `deferred`, `failed`), `calls` (what Plan cost, from its own count), `seconds`, and in shadow `same`,
`only_controller`, `only_tick` and the tick's run. Its health: `/healthz` on 8081 answers 200 while its loop has turned in the
last 20 minutes.

The done-when (control#2828): for 24 hours with the scheduled tick off, at least 95% of passes `ok`, the median full plan's
`calls` under 350, and no "no GitHub allowance left".

## Compare saved shadow records offline

From the repository root, run:

```sh
python3 scripts/shadow_compare.py cycle-plan.json plan.json github-comments.json ledgers.json
```

- Use the extracted `cycle-plan.json` artifact from an old scheduled tick and the corresponding shadow pass's
  `plan.json` from the controller's work directory. Choose a pair from the same company and comparable points in
  time. Use a file containing JSON `null` for either unavailable plan. An empty `actions` array represents a
  successful plan with zero decisions.
- Group the saved GitHub issue comments by ledger name, for example `{"reviews": []}`. Keep the GitHub
  fields `id`, `created_at`, `user.login` and `body`. Use the schema 2 `ledgers.json` from the store fetch.
  Select the same company, ledgers and observation window on both sides, within a period when both writers
  were expected to produce records. Keep the mirrored `gh-` rows referenced by any folded `same_as` entries.
  An absent ledger or a store ledger with ticket slices left out is reported under `missing_sources`.
  Use empty arrays only for captures known to contain zero records.

The JSON report counts shared scheduling decisions by the controller's decision identity and lists the full
sets of decisions unique to either plan. For each ledger, it pairs GitHub bot comments with their direct store
twins using the comment-derived key. It reports equal-text pairs, comment IDs with different text or a missing
store twin, and direct keys with no GitHub comment in the supplied capture. Body comparison trims surrounding
whitespace and trailing whitespace per line. Mirrored GitHub rows in the store can restore folded text but
cannot count as direct writes.

The command reads local inputs and prints its report to stdout. A report containing differences or missing
records still exits 0. Unreadable files and invalid inputs exit 2. Record the run pair and observation window
alongside any report used as cutover evidence. Fixture results exercise the comparison only.

```sh
python3 -m unittest discover -s tests -p test_shadow_compare.py
```

## Rollout

Each step is its own small pull request. A lab change that needs new engine code merges only after that code is in the lab's
pinned image.

| # | What | Repository | Merge when |
|---|---|---|---|
| 1 (#2849) | The broker knows the controller: TokenReview identity, the shadow routes, its own bell, its read token; the events App asks for Commit statuses: read; this page | agents | now |
| 2 (#2854) | `scripts/controller.py` in shadow, its image and its workflow | agents | after 1 (independent code; its image is published from main) |
| 2b (#2858) | The code from GitHub or the lab's Forgejo (`SHIFT_FORGE`) | agents | after 2 |
| 3 | The owner: `bromigos connect github --company bromigos --events` (Commit statuses: Read-only, Save, then accept on the installation) | none | after 1's session-store image is in the lab |
| 4 (lab-infra #944) | `helm/shift-controller` in shadow for Bromigos, and the broker's `controller.json` | lab-infra | after 1's broker image and 2's controller image are both in the lab's pins |
| 5 | 24 hours of shadow: passes, calls, differences | none | |
| 6 | Takeover: mode `act` (the broker's write routes for the controller, the store's `shift_claim` that the Actions tick yields to, a write token per pass from the controller's own App), ledgers written as the controller's identity (P3's writer identity first: today a ledger line counts only if `github-actions[bot]` wrote it) | agents, then lab-infra | after 5, and after P3's writer identity |
| 7 | Retire: `AGENT_TICK_CRON=off`, the heartbeat chain and the tick keeper off; tick.yml stays as a hand-started fallback | agents, lab-infra | after 24 hours of 6 meeting the done-when |

NORTHWIND follows the same steps in its own namespace once Bromigos's step 7 is done: its controller runs its own control
repository's code, as its tick does.
