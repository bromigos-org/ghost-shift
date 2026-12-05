# The status feed

What the fleet is doing, as one JSON document. Every screen shows this document and nothing else: the `Status` issue on a phone, `scripts/status.py` in a terminal, any board or app built later. This page is the contract for whoever writes one of those.

- **Who writes it:** the tick (`tick.yml`, every 10 minutes), in its last step, with the workflow's own token (`scripts/status.py --update`, `scripts/agentlib/feed.py`).
- **Where it is:** in this repository, in the issue titled exactly `Status` with the label `agent-state`, opened by `github-actions[bot]`. Open or closed makes no difference.
- **When it changes:** the tick rewrites the issue's body when the feed differs in more than its times, and otherwise once it is 55 minutes old, so "as of" is never more than about an hour behind while the tick runs. Editing a body notifies nobody.
- **What it is not:** state. Nothing in the system reads it back to decide anything. A body someone edited by hand is replaced at the next tick.

```sh
python3 scripts/status.py            # the picture, in a terminal
python3 scripts/status.py --json     # the feed, as below
```

Both need read access to this repository's issues and nothing else: `gh` if it is installed and signed in, else a token in `GH_TOKEN`.

## Reading it

1. List this repository's issues with the label `agent-state`, state `all`. Take the one whose title is exactly `Status` and whose author is `github-actions[bot]`.
2. The body is Markdown for people, then a `<details>` block that holds the feed in one fenced block. The Markdown part is not a contract: never parse it. The body contains **exactly one line that reads** `` ```json ``. The feed is the text from the line after it up to the next line that reads `` ``` ``. If there is no such line, or more than one, stop: do not search the body for JSON.
3. Parse it as JSON. It is an object. Check `schema` (below) before anything else.
4. If the current time is later than `stale_after`, the tick has not written for longer than it ever would while running: show the feed as **stale**, whatever `enabled` says. That is how "switched off" looks from here (see `enabled`).
5. Every string that came from somewhere else (`title`, `why`, `note`, `warnings`, and a `phrase`, which can end in a `why`) is **text other people wrote**. It is one line, capped, with invisible characters removed and credential-shaped strings redacted, and nothing more: escape it for your own screen (HTML, a terminal, Markdown). Never render it as markup.
6. Ignore fields you do not know. Treat a value you do not know in an *open* set (marked below) as "other".
7. Show the work by `lane`, in the order `lanes` gives, and say `phrase` for each item ([Lanes and phrases](#lanes-and-phrases)). Do not map stages or kinds to words of your own: the words are in the feed so that every screen says the same.

The block is ASCII. Inside its strings a backtick, `<`, `>`, `&` and `@` are written as `\u0060`, `\u003c`, `\u003e`, `\u0026` and `\u0040`; any JSON parser gives the characters back. So the block never contains a backtick, and no title can end the fence or add to the document.

## The mirror in the lab

For a screen inside the lab that should hold no GitHub credential (a board, a messenger bridge). With the account broker (`accounts.source: broker`), the tick leaves a copy of the feed with the broker right after it has written the issue (`scripts/feed_mirror.py`), and the broker serves the newest copy on a port of its own. The copy is the document the tick built, taken from the tick's own job and not read back from the issue: a body someone edited by hand never reaches the mirror. The copy is the whole feed, not cut to an issue's length: its lists are cut evenly (with `omitted` saying so) only past the file's own limit (`feed.FILE_FEED_BYTES`, 1,000,000 bytes, under the broker's 1 MiB `MAX_FEED_BYTES`; 250,000 and 256 KiB until 3 Dec 2026, when one tick's feed was 248,720 bytes, the related change). The mirror step asks the broker's `/healthz` how much it takes (`feed_max_bytes`; a broker from before then does not say and takes 256 KiB) and cuts its copy to that the same way, so the file never waits on the broker's roll. The tick's session step reads the same file, so it sees every entry (2026-12-01: cut like the issue, it held two entries a list).

```sh
curl -s http://agent-broker.agent-broker.svc.cluster.local:8082/v1/feed
curl -s 'http://agent-broker.agent-broker.svc.cluster.local:8082/v1/feed?business=<name>'
```

(The host is the one in the repository variable `AGENT_BROKER_URL`; the port is the broker's readers' port, `8082`, not the `8080` of that variable.) No token, no header. Who can connect at all is decided by the lab's network policy: a few named workloads, and never a business lane ([security.md](security.md#the-status-feeds-mirror)).

The answer is an envelope around the feeds, one per business the broker has a feed for, ordered by name:

```json
{"schema": 1,
 "feeds": [
   {"business": "<the broker's name for the business>",
    "received_at": "2026-11-28T11:47:19Z",
    "feed": { "schema": 1, "generated_at": "…", "…": "the feed document, whole" }}
 ]}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | number | The envelope's own number, `1`. It changes when a reader written for the old envelope would show something wrong; it says nothing about the feeds inside. |
| `feeds` | list | One entry per business that has left a feed since the broker started. **Empty after a restart of the broker** until the next tick has come by: show "no report yet", not an error. |
| `feeds[].business` | string | The name the broker has configured for the control repository the feed came from (lower-case letters, digits, dashes). It is not the feed's own `business` field: the broker reads the business from the identity of the job that left the feed, never from the document. |
| `feeds[].received_at` | time | When the broker received this copy. A new copy arrives with every tick, so this moves about every ten minutes while the fleet runs, also when the feed inside did not change. |
| `feeds[].feed` | object | The feed: the same JSON value the tick built for the Status issue, with the same fields, so everything from step 3 of "Reading it" on applies to it. Check **its** `schema`, and **its** `stale_after`. It is not the same text: the broker parses what the tick sends and writes it out again (compact, ASCII, the five characters below as escapes), so compare values, never bytes, with the block in the issue. The key order is kept. |

- **`?business=<name>`** gives the same envelope with at most that one entry. A name the broker does not serve is `404`; a name it serves that has left no feed yet is `200` with an empty list. Any other query is `400`.
- **`ETag`.** Every answer carries one. Send it back as `If-None-Match` and an unchanged answer is `304` with no body. The answer changes when a tick leaves a copy, so a screen may ask as often as it likes.
- **How old it can be.** The copy is the feed of the tick that left it, so `feed.generated_at` is seconds before `received_at`. The issue can be older than the mirror: the tick rewrites the issue only when the feed changed in more than its times or is 55 minutes old (above), and leaves a copy with the broker every time. In that hour the two differ in `generated_at`, `stale_after` and `tick_url`, and in nothing else. "Stale" is still the feed's own `stale_after`; a `received_at` that stopped moving says the same thing sooner.
- **What it is not.** Not state, like the issue. Not kept: the broker holds it in memory, one copy per business. Not there at all without the account broker (`accounts.source: github-secrets`), before the first tick after a restart, or when the tick's mirror step failed (a warning on that run; the next tick tries again). A screen that must always have something falls back to the issue.
- **The same text rules.** The body is ASCII and never holds a raw backtick, `<`, `>`, `&` or `@` (they are written as escapes, as in the issue). Every string in a feed is still text other people wrote: escape it for your own screen.
- Nothing else is served on that port, and `GET` is the only method. The broker's main port (`8080`) takes the tick's copy and gives nothing back.
- **The lead reads its own business's copy elsewhere:** `GET /v1/lead/feed` on the broker's lead port (`8083`), with that business's lead token, gives the same envelope with that one business's entry ([lead.md](lead.md)). The lead never reads the readers' port, which serves every business.

## `schema`

`"schema": 1`. A reader written for 1 must refuse, or show a plain "newer feed" notice for, any other number.

Within one schema number, these can happen and readers must cope:

- a new field appears, at the top level or in an entry;
- an open set gets a new value (`waiting[].kind`), or a `phrase` gets new wording;
- lists get shorter because the body would not fit (`omitted`, and `omitted_lanes` by section);
- when the body would not fit, the issue leaves out first what only the lead reads (`mirror_only` names those keys, now empty), then each card's fields the picture does not draw (`origin`, `plane_url`, `ghost`, `plain`, `waiting_on`, `ask`, `triage_lane`, `gate_model`, `review_rounds`, `held`, `keeper`; a schedule keeps what the picture draws), and cuts each card's text to 160 characters. Only then are lists cut, and never to nothing while they hold anything: each keeps at least one entry, the owner's own Needs-you cards are cut last, and `recent` and `decisions` are cut before the rest. The mirror and the tick's file keep the whole feed. (2026-12-02: only the lists were cut, so the lead's blocks and the schedules filled the issue, every list was cut to nothing, and the issue said "Nothing needs you" above "and 22 more, not shown".)

The number changes when a reader written for the old one would show something wrong:

- a field is removed or renamed, or its type or meaning changes;
- a closed set gets a new value (`working[].stage`, `working[].step`, `needs_person[].kind`, `recent[].outcome`, `accounts[].state`, `schedules[].last_outcome`, `lane`);
- the way the feed sits in the issue's body changes (step 2 above).

**The lane `lead` came under schema 1 all the same** (the related change, 2026-12-03). It holds exactly what a reader of 1 already kept out of the owner's Needs you: a Needs-you entry with `owner_level` false. Every reader of 1 places an entry whose lane it does not know: `scripts/agentlib/feedtext.py` (the Status issue, `scripts/status.py`) under its list's lane and then by `owner_level`, bromigOS's lab board as a lane of its own, the session store as a lane string, so none shows it as the owner's. A new number would instead have made the account broker (`FEED_SCHEMA`) and bromigOS refuse every feed until each was updated. A reader written now must still show a lane it does not know as its own section, never drop its cards.

**Added under schema 1** (all of it additive: no field was renamed or removed and none changed its type or meaning, so a reader written before these simply does not see them): at the top level `headline`, `lanes`, `proposed`, `ignored`, `driver` and `omitted.proposed`; on every work item `lane` and `phrase`; on `recent[]` entries `why`, `account`, `turns`, `minutes`, `reviewers` and `gate_model`; on `schedules[]` entries `last_words` and `tickets`; on `accounts[]` entries `utilization`, `window`, `resets_at` and `as_of`; at the top level `decisions` and `omitted.decisions`, and `goals`; on `working[]` entries `review_round`, `review_rounds` and `family`, and on `recent[]` entries `family`; at the top level `ready_held`; at the top level `flow`, and on `working[]`, `waiting[]` and `recent[]` entries `flow_step` (the related change); the lane `lead` ("With VECTOR", the related change, below). A feed written before them lacks them: a reader that wants lanes from such a feed takes the list an entry stands in (`needs_person` is `needs_you`, `recent` is `done`), which is what `scripts/status.py` does.

## Conventions

- Times are UTC, ISO-8601, to the second, with `Z`: `2026-11-28T11:40:03Z`. Show them in `timezone`.
- `null` means "not known" or "does not apply", never zero and never an empty string.
- `repo` is a repository's name without the organisation. `issue` and `pr` are numbers in that repository.
- Addresses are built by the system from checked names and numbers.
- The five lists of work items (`working`, `waiting`, `needs_person`, `proposed`, `recent`) share these fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `repo` | string | The repository. |
| `issue` | number or null | The issue the work is for. Null only for a pull request that is not on an agent branch. |
| `pr` | number or null | The agents' pull request for it, if one is known. |
| `title` | string or null | The issue's title while it is open with one of the system's labels; else the title of its pull request, open or merged in the last 7 days; else null. Text other people wrote. |
| `issue_url` | string or null | The issue. |
| `pr_url` | string or null | The pull request. |
| `run_url` | string or null | The Actions run in this repository that the entry is about. |
| `url` | string | Where to look first: one of the three above. |
| `lane` | one of six, or null | Where a screen puts the entry: `needs_you`, `lead`, `proposed`, `working`, `waiting` or `done`. Null: an entry the system leaves alone, in no lane (only in `waiting[]`, kind `ignored`). |
| `phrase` | string | What a screen says about the entry: fixed wording, for some entries followed by ` · ` and the entry's `why`. At most 300 characters. |
| `plain` | string | The same for people who don't know the system ([ticket-style.md](ticket-style.md), "Beyond tickets"): one sentence in everyday words, what happened and where it stands ("Reviewed and sent back 2 times, so it stopped for a decision."). Fixed templates, no rule or label names, no backticks; never just "Stuck". At most 160 characters. Added after `schema` 1 was first published. |
| `waiting_on` | one of `free_slot`, `reviewer`, `account_reset`, `owner`, `ghost`, `schedule`, `other`, or null | Only for an entry in the `waiting` lane: what it waits for. Added after `schema` 1 was first published. |
| `ask` | object or null | Only when a person must choose (a stuck or blocked entry): `{question, choices: [kind, ...]}`, each kind one of `retry` ("Try again"), `retry_narrow` ("Try again, narrower"), `handoff` ("Hand to the coordinator"), `drop` ("Drop it"), `accept`, `decline`, `run_again`, `pause_job`, `answer`, so every surface draws the same buttons. The session store keeps it spelled out, each choice with its label and what it does (`agentlib/feed.py` `expand_ask`, [sessions.md](sessions.md)). Added after `schema` 1 was first published. |
| `triage_lane` | string, or left out | With `owner_level`: the lane triage put the ticket in (`owner`, `coordinator`, `lead`, `queued`), or null when it is the owner's only because nobody coordinates. `owner` keeps its card from ever being the lead's to answer ([sessions.md](sessions.md#learning)). |
| `owner_level` | bool, or left out | Only on an entry in the `needs_you`, `lead` or `proposed` lane, and only with policy.yml's `triage:` ([lead.md](lead.md#triage)): false when it is someone else's to decide (the coordinator's, the lead's, or queued), true when it is the owner's. A card that needs a person with `owner_level` false is in the `lead` lane, never `needs_you` (the related change); `headline` and the `needs_you` lane's count hold only the owner's. Left out: the owner's, as before. Added after `schema` 1 was first published; a reader that does not know it ignores it. |
| `origin` | `owner`, `lead`, `schedule`, `plane`, `linear`, or null | Where the entry's issue came from (an open set): `owner`, a person opened it; `plane`, the system's bot filed it for a Plane work item ([plane.md](plane.md)), with `agent-plane`; `linear`, the same for a Linear issue ([linear.md](linear.md)), with `agent-linear`; `lead`, the system's bot filed it for the lead ([lead.md](lead.md)), with `agent-lead`; `schedule`, the bot filed it for a scheduled job, with `agent-filed`. Null when this tick did not see the issue open (most of `recent[]`) or cannot tell. A display, read from who opened the issue and its labels; nothing in the system decides by it. Added after `schema` 1 was first published; a reader that does not know it ignores it. |
| `linear_url` | string or null | Only in an entry whose `origin` is `linear`: the issue's address in Linear (`https://linear.app/<workspace>/issue/<TEAM>-<n>`), built the same way as `plane_url`. Added after `schema` 1 was first published; a reader that does not know it ignores it. |
| `plane_url` | string or null | Only in an entry whose `origin` is `plane`: the work item's address in Plane's web app (`https://<plane>/<workspace>/browse/<PROJECT>-<n>/`), built by the plan step from the `Plane` ledger and business.yml, never from text; null when it cannot be built. Added after `schema` 1 was first published; a reader that does not know it ignores it. |
| `flow_step` | one of `review`, `merge`, `pin`, `roll`, `publish`, `check`, `live`, or null | Only on `working[]`, `waiting[]` and `recent[]`: where the entry stands between "worked on" and "fully done" ([below](#flow)). `review`: its pull request's checks, a review or a fix round run, or it waits for the reviewer; `merge`: approved, it waits to be merged; then, merged, the step of the planner's Shipping ([plane.md](plane.md), "Shipping"): the lab pin, the roll-out, the publish, the Done-when check, and `live` at the end. Null before its pull request (it is being written), off that road, or for a merge the planner said nothing of. Added after `schema` 1 was first published (the related change); a reader that does not know it ignores it. |
| `ghost` | object or null | Which ghost wears the entry's session ([ghosts.md](ghosts.md)): `{id, assigned_by}`, `id` a character of the public roster (`ghosts/public-index.json`) and `assigned_by` one of `pin`, `role`, `registry`, `rotation`. A screen resolves the portrait, talk pack and voice from `id`, and draws a plain mark for an id that is not in its own bundled public roster. Null when no start line of the issue names one yet. A display, from the run ledger's start lines; nothing in the system decides by it. Added after `schema` 1 was first published; a reader that does not know it ignores it. |

## Lanes and phrases

Every work item says where it belongs (`lane`) and what to say about it (`phrase`). Both are made in one place, `scripts/agentlib/feed.py`, so that the terminal, the board and the phone say the same words. A screen groups the entries of all five lists by `lane` and prints `phrase`; it maps nothing. A lane it does not know is shown as a section of its own, with the title `lanes` gives it, never dropped and never folded into Needs you.

The lanes, in the order `lanes` gives them:

| `lane` | Title | What stands there |
| --- | --- | --- |
| `needs_you` | Needs you | The owner's alone: every entry of `needs_person[]`, and the entries of `waiting[]` that only a person can move (table under [`waiting[]`](#waiting)), that are his to decide (`owner_level` true, or left out without triage). |
| `lead` | With VECTOR | The same entries when triage made them someone else's to decide (`owner_level` false): VECTOR's (`triage_lane` `lead`), or the coordinator's where the lead does not move stopped work. Set by who decides (`feed.py` `decider`, and the card keeper's `agent` verdict), after the entry's phrase; its `plain` and `ask` say VECTOR is sorting it out and offer no hand-off. Shown after Needs you, never under it (decided 2026-12-03, the related change: 77 such cards stood in `needs_you` and screens that read only the lane showed them as the owner's). |
| `proposed` | Proposed | Every entry of `proposed[]`: tickets that wait for a yes. |
| `working` | Working | Every entry of `working[]`: observed active work/review workflows, or the existing checks and merge states. Selection, start markers and accepted dispatches alone do not establish active work. |
| `waiting` | Waiting | The rest of `waiting[]`, except what the system leaves alone. |
| `done` | Done | Every entry of `recent[]`. |

The lane is not the list: an entry of `waiting[]` can have the lane `needs_you`, `lead` or `waiting`, or null. Older feeds could put unconfirmed work in lane `working`; current feeds require an observed active work/review workflow for that claim.

`recent[]` holds two things under the one lane `done`: merges (`outcome` `merged`, phrase "Merged"), and events that ended without a merge (`stuck`, `blocked`, `rejected`, phrase "Not merged · ..."). A screen shows the second kind as **events under their task**, not as finished work and not as a lane of their own: the task of a `stuck` or `blocked` event is in `needs_you` (or `lead`) at the same time, and work that was `rejected` may be going on in `working`.

A phrase is fixed wording. Where it carries a reason, the reason is the entry's `why`, after ` · ` (a middle dot, U+00B7, with a space on each side): the system's own sentence, cleaned like every `why`, never anything else a model wrote. The whole list of fixed wordings:

| Where | Phrase | When |
| --- | --- | --- |
| `working[]` | Starting | `stage` `agent`, `step` `queued` or `prepare`: the workflow is in progress, but its model job has not started. A queued workflow belongs in `waiting[]`. |
| | Writing | `stage` `agent`, `step` `agent`. |
| | Checking the change | `stage` `agent`, `step` `verify`. |
| | Reviewing | `stage` `agent`, `step` `review`; or `stage` `review`, any step but `second_review`. |
| | Second review | `step` `second_review`, in an agent run or a review run. |
| | Opening the pull request | `stage` `agent`, `step` `finish`: the job that publishes an approved change (and records the run when there is nothing to publish). |
| | Fixing · round N | `stage` `fixing`, whatever its step. N counts the fix runs started on the issue since its start label last went on, this one included (`Runs` ledger). Just "Fixing" when the ledger does not say. |
| | (any of the above) · fix round N of M | `stage` `agent` or `fixing`, when the running attempt is in a fix round after the reviewer asked for changes ([how-it-works.md](how-it-works.md#fix-rounds)): the words of the step, then the round (`review_round`, `review_rounds`). "Writing · fix round 2 of 2". |
| | Checks running | `stage` `checks`, and a check has reported. |
| | Waiting for checks | `stage` `checks`, and no check has reported yet (the `why` starts with "no checks"). |
| | Merging | `stage` `merging`. |
| | Working | `stage` `agent` and the run's jobs could not be read (`step` null). |
| `waiting[]` | see the table under [`waiting[]`](#waiting) | |
| `needs_person[]` | Stuck · `why` | `kind` `stuck`. Just "Stuck" when `why` is null. |
| | Blocked · `why` | `kind` `blocked`. Just "Blocked" when `why` is null. |
| `proposed[]` | Proposed by NAME | A schedule's digest lists the ticket; NAME is that schedule's `name`. |
| | Proposed | Otherwise. |
| `recent[]` | Merged | `outcome` `merged`. |
| | Fix round under way · round `n` of `limit`, because `why` | `outcome` `rejected`, the newest one of an item whose fix round is running now (its `working[]` entry has `review_round`): the request for changes it is answering. |
| | Not merged · `why` | `outcome` `stuck`, `blocked` or `rejected`. For `rejected` the `why` is "the reviewer asked for changes" or "the reviewer approved but rated the risk medium" (or `high`, `unknown`); it names the reviewer as far as the ledger says: "the Claude reviewer" (the second review); for the gate, by the model its line names: "the review model (GPT)" for one of the GPT family, "the lab's model" for the business's `review.prefilter_model`, "the review model (<name>)" for another; "the gate reviewer" when the line names none. When a `stuck` or `blocked` entry has no `why`: "Not merged · stuck", "Not merged · blocked". |

## Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | number | `1`. |
| `generated_at` | time | When the tick built this feed, after it had carried out its plan. |
| `stale_after` | time | `generated_at` plus 90 minutes. Past this, the feed is stale. |
| `business` | string | The business name from business.yml. |
| `control_repo` | string | This repository, `owner/name`. |
| `timezone` | string | The business time zone (IANA name), for showing times. |
| `enabled` | boolean | The kill switch `AGENTS_ENABLED` as the writing tick saw it. The tick does not run at all while the switch is off, so a feed written by the tick always says `true`: **"off" shows as a stale feed**, not as `false`. |
| `tick_url` | string or null | The tick run that wrote this. |
| `repos` | list of strings | The repositories in scope this tick, by name, sorted: the ones agents may work on (business.yml's `exclude_repos`, `skip_archived`, `skip_forks` and `scope` applied). The lead learns from it, through the mirror, which names it may use ([lead.md](lead.md)). Added after `schema` 1 was first published. |
| `driver` | `heartbeat`, `schedule`, `event`, or null | What started the tick that wrote this, so a screen can say what keeps the fleet moving. `heartbeat`: the fleet's own clock (`heartbeat.yml`), which starts a tick every `limits.tick_minutes`. `schedule`: GitHub's schedule trigger, which can be hours late; a fleet that shows only this has no heartbeat running. Null: a person started this tick by hand, or the run does not say. Taken from the run's own context: `heartbeat` only when the tick was dispatched with a workflow's own token and names the heartbeat. `event`: a review's verdict or a run that ended woke the tick at once (`scripts/wake_tick.py`, with a workflow's own token); the clock still runs behind it. One tick's fact, not a setting: with a heartbeat running, the occasional `schedule` or `event` in between is GitHub's restarter or a wake getting a turn. |
| `engine` | object, or null | Which engine the control repository carries: `commit` (the engine's full commit) and `taken_at`, from its `.engine.json` (`scripts/engine.py take`, [new-business.md](new-business.md)). Null for a copy never taken that way. The account broker's `fleet` connection row shows it, and the lab doctor compares it with the engine's default branch. Added after `schema` 1 was first published. |
| `headline` | string | One line for the top of a screen, made of the lanes' counts and `counts.today.merged` and nothing else: "2 need you · 3 working · 1 waiting · 4 merged today". Its parts, joined by ` · `: "N need you" ("1 needs you"; "Nothing needs you" for none); "N with VECTOR" (the `lead` lane's count), only when there are any; "N proposed", only when there are any; "N working"; "N waiting"; "N merged today", left out when that count is null. |
| `ready_held` | object, or null | The ready-ticket display after dispatch reconciliation: `line`, shown by the Status issue and terminal, e.g. "94 ready, 7 selected, 0 dispatched this tick"; `ready` (open issues in scope with the start label, or null when unread), `selected` (the planner's selection count), `started` (confirmed dispatches), and `held` (what held the rest, by class, counted once). `dispatch` counts selected tickets without a confirmed dispatch. Other classes come from `scripts/agentlib/held.py`; `working` is worded "marked working" because a label alone does not prove an active workflow. A legacy artifact without receipts says "dispatch unconfirmed" and leaves `started` at zero confirmed starts. Null from a plan without the ready-ticket reading. |
| `lanes` | list | The six lanes in the order to show them. Each entry: `id` (the value entries carry as `lane`), `title` ("Needs you", "With VECTOR", "Proposed", "Working", "Waiting", "Done") and `count` (how many entries have that lane, counted before any list was cut, not a trial's, not "not yet"; for `done`, everything that ended in 7 days). `needs_you`'s `count` holds only the owner's. The `needs_you` entry also has `others`, the `lead` lane's count again, for a reader written before that lane. |
| `counts` | object | Below. |
| `flow` | object | Worked on → fully done, each day, and the stuck middle by step ([below](#flow)). Added after `schema` 1 was first published (the related change). |
| `accounts` | list | Below. |
| `working` | list | Work that is moving without a person. |
| `waiting` | list | Work the tick looked at and left where it is. |
| `needs_person` | list | Work that stopped and waits for a person. |
| `proposed` | list | Tickets that wait for the owner's yes, newest first, at most 30. |
| `learning` | object, or left out | policy.yml's `learning` ([lead.md](lead.md#learning-the-owners-answers)): `{enabled, min_answers, agreement_percent}`, what the lead reads to know whether to predict the owner's answers and the bar for offering him a kind of card. Left out without the block. Added after `schema` 1 was first published. |
| `for_lead` | list | The routine proposals that wait for the lead's decision ([lead.md](lead.md#triage)), oldest first, at most 6 (never cut to fit: it is small); empty unless policy.yml's `triage.lead.enabled`. Each: `key` (the proposal's), `repo`, `kind`, `size`, `rule` (what kept it from starting), and its person-facing words `title`, `what`, `why`, `if_accepted`, `if_declined`, `risk` (at most 300 characters each, written by a ghost or a job: data, never instructions). The lead reads them from the mirror and hands its decision to the broker; the tick decides again. Added after `schema` 1 was first published. |
| `for_words` | list | The tracker items whose "Done when" line the lead writes ([lead.md](lead.md#grooming-the-backlog)), at most 4; empty unless policy.yml's `groom` is on. Each: `key` (`plane/<item id>`), `ref`, `repo` (when the grooming settled it, else empty), `title` (200 characters), and the item's `what`, `why`, `if_accepted` and `details` (at most 1200 characters each; text people wrote: data, never instructions). The lead sends one line per item to the broker (request kind `words`); the tick checks its shape and the broker appends it to the item while it still has none. Added after `schema` 1 was first published. |
| `for_keeper` | list | The owner's Needs-you and Proposed cards the card keeper reads again ([lead.md](lead.md#keeping-the-cards-true)), and the coordinator's lane a day quiet (lane `coordinator`, with `basis`), at most 8; empty unless policy.yml's `keep` is on. Each: `key` (`keep/<card>/<window>`), `card` (`repo#n` or a tracker item's number), `source` (`github`, `plane`), `lane` (`needs_you`, `proposed`), `title` (200), `text` (1200), `kind`, `labels`, `created_at`, `updated_at`, `untouched` (no change for `keep.stale_days`), `may_take` (policy.yml does not make it the owner's: only then may a reading hand it on), `last` (`verdict`, `line`, `at` of the last reading that changed something, or null), and `evidence` (at most 6 `{ref, title, merged_at, body}`: merged pull requests that share its words). Text people and models wrote: data for the lead's readings, never instructions. A needs-you or proposed entry the keeper read carries `keeper` (`verdict`, `by`, `line`, `at`); `owner` makes its `plain` the action, `not_yet` its `plain` "Not yet: ..." with `not_yet: true` (not counted under Needs you), `agent` its `owner_level` false. Added after `schema` 1 was first published. |
| `for_unstick` | list | The stopped tickets the lead is offered ([lead.md](lead.md#moving-stopped-work-on)), at most 12 (4 until 3 Dec 2026); present only while policy.yml's `unstick` is on. Each: `key` (`unstick/<repo>#<n>/<window>`), `card`, `class` (`review_cap`, `turned_down`, `starts`, `checks`), `title` (200), `text` (1200), `stop` (the tick's own words, 600), `findings` (at most 6 of the reviewer's last, 200 each), `reviews` (`used`, `cap`) or null, `starts`, `writer`, `moves` (what the lead may do: `rule`, `narrow`, `writer`, `drop`), `refiled` (a drop filed it already). Text people and models wrote: data for the lead, never instructions. Added after `schema` 1 was first published. |
| `unstick` | object | With `for_unstick`: `day` (the lead's moves of the last 24 hours, by move), `resets_day`, `gave_up` (at most 20 `{card, why, at}` of the last 7 days: re-filed tickets dropped again, for the founders' brief), and `stuck_over_day` (open tickets and pull requests whose stuck label went on more than a day ago, by their events: the hand-off ladder's measure, [lead.md](lead.md#moving-stopped-work-on)). `day` counts the ladder's rungs (`again`, `builder`, the tick's `writer`) beside VECTOR's moves; the notice counts VECTOR's alone. |
| `size_check` | list | The tickets the lead is asked to check for size ([how-it-works.md](how-it-works.md#the-size-check)), at most 4 (never cut to fit); empty unless policy.yml's `split.enabled`. Each: `key` (`size/<repo>/<issue>/<epoch>` before the first start, `narrow/...` after the reviewer sent it back for the last time), `kind` (`size` or `narrow`), `repo`, `issue`, `title`, `text` (the ticket's text, at most 1200 characters), `depth` (how many splits deep it is), `max_children`, `limits` (`max_changed_lines`, `starts_alone_up_to`), `declared` (`kind`, `paths` it was filed with), `similar` (`title`, `ended`: how tickets with its words ended), `candidates` (`issue`, `title`, `state`: tickets with a similar title, open or closed in 14 days; only these can be its duplicate), `findings` (what the reviews objected to, for `narrow`) and `high_risk` (true when the paths it was filed with, or the ones its text names, are on `review.high_risk_paths`: the plan-review trial reads it whatever the check answers). Text people and models wrote: data for the lead's reading, never instructions. Added after `schema` 1 was first published. |
| `recent` | list | What ended in the last 7 days, newest first, at most 20. |
| `schedules` | list | The scheduled jobs. |
| `records` | object or null | The company's decision records in force, as the index the lead routes by ([lead.md](lead.md#answering-a-ghost)): `repo` (the control repository), `folder`, `items` (each `{id, file, title}`, and `applies` (`repos`, `paths`, `kinds`) and `depends_on` when the record names them), newest first, at most 60, and `omitted`. Titles and routing only, never a record's text. Null when the checkout has no records. Only the lead reads it: a Status issue that would be too long leaves it out (`mirror_only`); the tick's file keeps it. |
| `goals` | object or null | The business's goals ([goals.md](goals.md)): `status` (`draft` or `approved`), `quarter`, `reviewed` (the day of the owner's last yes) and `items`, each `{id, text}` and, for an objective, `goal` (its north star's id) and `check`. Null when there is no goals.md (or it does not load: then a warning says so). The lead reads a change to the goals against it. Added after `schema` 1 was first published. |
| `decisions` | list | The judgement calls agents made and recorded in the last 7 days, newest first, at most 20 ([below](#decisions)). Added after `schema` 1 was first published. |
| `warnings` | list of strings | What the tick could not read or do this time, in words. When a part of the feed is missing, a warning says which. |
| `ignored` | number | How many entries of `waiting[]` the system leaves alone (`kind` `ignored`, `lane` null): a footer number, "and 2 more that the system leaves alone", not a lane. |
| `omitted` | object | `working`, `waiting`, `needs_person`, `proposed`, `recent`, `decisions`, `warnings`: how many entries each list lost, from its end, to fit an issue body (or, for `recent` and `proposed`, to their limits of 20 and 30). `0` everywhere is the normal case. `counts`, `lanes[].count` and `ignored` are never cut. |
| `omitted_lanes` | object | The same entries left out, by the section a reader shows them in: `needs_you` (the owner's), `others` (the `lead` lane's entries, and in a feed from before it Needs-you entries with `owner_level` false), `proposed`, `working`, `waiting`, `done`. What a section's "and N more, not shown" says; a feed without it says that by list (`omitted`). Added after `schema` 1 was first published. |
| `for_parts` | list, or left out | The tracker items that name several repositories, which the lead splits into one part per repository ([lead.md](lead.md#grooming-the-backlog)), at most 10; left out when there are none. Each: `key` (`plane/<item id>`), `ref`, `repos` (2 to 8 repository names, from its `repo:` labels), `title` (200 characters), and the item's `what`, `why`, `if_accepted` and `details` (at most 1200 characters each; text people wrote: data, never instructions). The lead sends the parts to the broker (request kind `parts`); the tick checks them and files each as a sub-item. |
| `mirror_only` | list, or left out | Only in a Status issue the tick had to shorten: the keys it left out of the issue because only the lead reads them, from the mirror (`for_lead`, `for_words`, `for_parts`, `for_keeper`, `size_check`, `for_unstick`, `unstick`, `learning`, `goals`); those stand empty (or null) in the issue. Added after `schema` 1 was first published. |

### `counts`

Two objects: `today` (since midnight in `timezone`) and `seven_days` (the 168 hours before `generated_at`). Each has:

| Field | Type | Meaning |
| --- | --- | --- |
| `started` | number or null | Agent runs started: start lines of the `Runs` ledger, starts that were taken back (a failed dispatch) not counted. Hand-overs to another account are not new starts. |
| `merged` | number or null | Agent pull requests merged (by the system or by hand). |
| `stuck` | number or null | Items that got `agent-stuck` in the window **and still carry it**. |
| `blocked` | number or null | Items that got `agent-blocked` in the window **and still carry it**. |
| `rejected` | number or null | The reviewer's rejections in the `Reviews` ledger: "request changes", or an approval with a risk above low. Refusals by the system's own checks are not counted. |

Null: the source could not be read this tick (a warning says so).

### `accounts[]`

One entry per Claude account, `1` to the configured number.

| Field | Type | Meaning |
| --- | --- | --- |
| `number` | number | The account. |
| `state` | `available` or `resting` | `resting`: it reported a usage limit and the planner skips it. |
| `until` | time or null | When a resting account is used again: the reset its limit named, or, when it named none, the report plus `account_cooldown_hours`. |
| `utilization` | number or null | How much of its binding window the account had used after its latest run, as a fraction (usually 0 to 1; above 1 past a window's cap). From the latest usage line in the `Accounts` ledger whose window has not reset yet; null when there is none. The planner prefers accounts with the most room left. Added after `schema` 1 was first published. |
| `window` | string or null | That window's name, as Claude Code names it: `five_hour`, `seven_day`, `seven_day_opus`, `seven_day_sonnet`, `seven_day_overage_included` or `overage` (an open set). Null with `utilization`. |
| `resets_at` | time or null | When that window resets. Null with `utilization`. |
| `as_of` | time or null | When the usage line behind `utilization` was written: how old the reading is. Null with `utilization`. Added after `schema` 1 was first published. |
| `scheduled` | number, optional | How much of the window went to scheduled jobs (0 to 1): each usage line's rise over the one before, put to the run that wrote it. An estimate: runs that overlap on one account share the rise. Absent with `utilization`. Added after `schema` 1 was first published ([schedules.md](schedules.md#claude-in-order)). |
| `coding` | number, optional | The same for coding and review runs. Absent with `utilization`. Added after `schema` 1 was first published. |

### `decisions[]`

When an agent meets a judgement call that has a sensible default, it picks the default, records it in its receipt (what, why, how to undo it) and carries on instead of stopping to ask. When its change is published, the finish job writes those decisions to the `Reviews` ledger (`<!-- agent-decisions repo=... issue=... pr=... run=... -->` and one line of JSON), and the feed lists them here so the founders can glance at what was decided for them. One entry per decision. A display: nothing in the system decides by it, and the words are the agent's.

| Field | Type | Meaning |
| --- | --- | --- |
| `repo` | string | The repository. |
| `issue` | number | The issue the work was for. |
| `pr` | number | The pull request the decision came with. |
| `what` | string | What was decided. Text an agent wrote, at most 300 characters. |
| `why` | string or null | Why that default. Text an agent wrote. |
| `undo` | string or null | How to undo it. Text an agent wrote. |
| `at` | time | When the decision was recorded (the change was published). |
| `pr_url` | string or null | The pull request. |
| `run_url` | string or null | The work run that recorded it. |

### `flow`

"Worked on → fully done" (the related change): what a ghost started, and how much of it is finished all the way: its change runs where its repository's release flow puts it and its "Done when" passed there, or cannot be checked by the system ([plane.md](plane.md), "Shipping"). Merged is not done.

| Field | Type | Meaning |
| --- | --- | --- |
| `days` | list | The last 7 local days (in `timezone`), oldest first, today last (`partial` true). Each: `day` (`2026-12-02`), `partial`, `worked_on` (the tickets, `repo#issue`, that a ghost started that day: the `Runs` ledger's start lines, a fix round's too; a trial repository's never), `fully_done` (how many of them are fully done now) and `tickets` (at most 20, each `{repo, issue, done}`). `worked_on` is null when the `Runs` ledger could not be read; `fully_done` (and each `done`) is null when the plan carried no Shipping (a planner from before it). |
| `seven_days` | object | The same over the 7 days, each ticket once: `worked_on`, `fully_done`. |
| `middle` | object | The stuck middle: by step, in the order a change meets them (`review`, `merge`, `pin`, `roll`, `publish`, `check`), the tickets that wait there now, at most 20 each, each `{repo, issue, pr, title, url, why}` (`why`: the planner's reason, or for a merged one what it waits for). Needs-you cards are not here: they are under `needs_person`. |
| `middle_counts` | object | How many each step of `middle` holds, before the cut. |
| `shipping_known` | boolean | Whether the plan said where each merged change stands (the planner's Shipping). False: the merged steps are empty and nothing is called fully done. |
| `basis` | string | The definitions, in words. |

The shift doctor's report says the same every run ([shift-doctor.md](shift-doctor.md), "Worked on → fully done"), and the Dashboard reads it from the session store (`GET /v1/stats` `flow`, [sessions.md](sessions.md), from each card's `flow_step`).

### `working[]`

The shared fields, and:

Work and review entries require an observed workflow with status `in_progress`. A planner selection or a ledger start marker is insufficient. Checks and merge states retain their existing meaning below.

| Field | Type | Meaning |
| --- | --- | --- |
| `stage` | one of five | `agent`: a work run for new work is in progress (it writes the change, and the checks and the review inside that run happen before anything is pushed). `fixing`: a fix run on the pull request is in progress. `checks`: the pull request is open and its checks have not finished. `review`: a review run of the pull request is in progress. `merging`: green and approved; the merge was asked for this tick, or GitHub is still working out whether it can merge. |
| `step` | one of seven, or null | For `agent`, `fixing` and `review`: the job of the run that is running or waiting for a runner; between two jobs, the last one that started. `queued` (no job yet), `prepare`, `agent` (the model's job, or the job that gets its ticket), `verify` (the checks on the commits), `review`, `second_review`, `finish` (publishing, or writing the verdict). Null for `checks` and `merging`, and when the run's jobs could not be read. |
| `why` | string or null | The planner's sentence for `checks`, `review` and `merging` ("waiting for 2 check(s): build, test"). Text other people wrote is part of it. |
| `attempt` | number or null | Starts counted for this issue since its start label last went on, this one included. |
| `review_round` | number or null | For `agent` and `fixing`: the fix round the running attempt is in after the reviewer asked for changes (1 for the first), from the `round` lines of the `Runs` ledger written since its latest start, less any a cancel took back. Null on the attempt's first review, and for every other stage. |
| `review_rounds` | number or null | With `review_round`: how many fix rounds an attempt may have (`review_fix_rounds` in business.yml). |
| `account` | number or null | The Claude account of the work run. |
| `family` | string | Which model family writes the work run: `claude`, or `gpt` (Codex through the lab's gateway). For `gpt` the account only proves the ticket job's identity to the broker and holds no Claude room, so screens say "written by GPT" instead of the account. From the run's start line in the `Runs` ledger; `claude` when the line names none. Not on a review or merge entry. |
| `started_at` | time or null | When the run started. Null for `checks` and `merging`. |

`lane` is always `working`; the phrases are in the table [above](#lanes-and-phrases).

A merge shows as `merging` in the feed of the tick that asked for it and as `merged` under `recent` from the next tick on: the tick's own token cannot see the target repository, so the feed says what was asked, not what came of it, for those ten minutes.

### `waiting[]`

The shared fields, and:

The open `kind` set also includes `dispatch`, always in lane `waiting`. Its phrase distinguishes `Selected · dispatch unconfirmed` (no receipt), `Dispatch attempted · outcome unconfirmed`, `Queued · awaiting workflow` (dispatch accepted), `Queued · awaiting runner` (workflow observed queued), and `Start failed · <blocker>`. Failed starts retain the bounded GitHub error in `why`; a stale working label without an active workflow says `No active workflow observed`, or `Workflow status unavailable` when the run list could not be read. This projection does not clear labels, reset attempts or close work. An observed active workflow takes precedence over a failed selection for the same item.

The feed's `ready_held.selected` is the planner's selection count. Its `started` counts confirmed dispatches among those ready tickets, and its line says `selected` and `dispatched` separately. A legacy artifact without dispatch receipts says `dispatch unconfirmed`; its fleet event omits unknown starts and slot usage. The `held` counts include `dispatch` for selected tickets without a confirmed dispatch. Act keeps per-action `dispatch` receipts and an additive `execution` summary in the plan artifact; the session artifact carries that summary so the fleet adapter counts accepted dispatches, including when a later ledger write fails. Occupied slots include observed unfinished work and accepted work dispatches, not merely selected actions.

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | string, **open set** | The planner's word for the state: `queued` (ready; no free slot, no free account, or this tick started its share), `working` (marked as working, its run has not shown up yet), `untrusted` (the start label was applied by someone whose labelling does not count), `has-pr` (its pull request was merged or closed after the label went on), `ledger` (ledger lines are missing), `ignored` (a pull request the system leaves alone), `merge` (approved and green, but a draft), `review` (the reviewer could not answer; waiting to try again), `size` (the size check is reading it), `split` (the size check split it, found it a duplicate, or it waits for the part before it). |
| `why` | string or null | The planner's sentence. |

Lane and phrase come from the planner's kind and, where a kind has several reasons, from its sentence. This is every kind the planner's `wait` uses (`scripts/agentlib/planner.py`; a test holds the two to each other). `agent-ready` below is the start label as business.yml names it. An entry the table puts in `needs_you` stands in `lead` instead when triage makes it someone else's to decide (`owner_level` false; a `needs-file` hold always, while policy.yml's `unstick` is on).

| Planner `kind` | The planner's reason | Where it stands | `lane` | `phrase` |
| --- | --- | --- | --- | --- |
| `stuck` | labelled stuck | `needs_person[]` | `needs_you` (`lead` when not the owner's) | Stuck · `why` |
| `blocked` | the agent said it cannot do this honestly | `needs_person[]` | `needs_you` (`lead` when not the owner's) | Blocked · `why` |
| `owner-ask` | an owner's ask in the tracker that nobody started in a day ([lead.md](lead.md#grooming-the-backlog)): no issue yet, so never on a card | the tick report and the Waits ledger only | none | none |
| `checks` | "waiting for N check(s): ..." | `working[]`, `stage` `checks` | `working` | Checks running |
| `checks` | "no checks yet; ...", "no checks on this pull request although ..." | `working[]`, `stage` `checks` | `working` | Waiting for checks |
| `merge` | "GitHub is still working out whether it can merge" | `working[]`, `stage` `merging` (in `waiting[]` if the pull request is a draft: then `waiting`, "Waiting · `why`") | `working` | Merging |
| `merge` | "approved and green, but it is a draft" | `waiting[]` | `needs_you` | Ready to merge · mark the draft ready for review |
| `working` | "marked working N min ago; waiting for its run" | `waiting[]`, kind `dispatch` | `waiting` | No active workflow observed |
| `working` | "an agent run is in progress" (and the run list could not be read; else the run has its own entry in `working[]`) | `waiting[]`, kind `dispatch` | `waiting` | Workflow status unavailable |
| `review` | "a review is in progress" (and the review run is not listed; else it has its own entry) | `waiting[]`, kind `dispatch` | `waiting` | No active workflow observed, or Workflow status unavailable |
| `review` | "the reviewer was unavailable; trying again ..." | `waiting[]` | `waiting` | Waiting for the reviewer |
| `queued` | "...; no free work slot (N at once)" | `waiting[]` | `waiting` | Queued · no free work slot |
| `queued` | "...; no Claude account is free for it ..." | `waiting[]` | `waiting` | Queued · no Claude account is free |
| `queued` | "GitHub's events have not caught up with its `<label>` label yet; read again next tick": the issue's labels and the last word of its events on one of the work labels disagree (GitHub's events list lags its labels by seconds now and then, bromigOS#309), so nothing is decided on the old story | `waiting[]` | `waiting` | Queued · read again next tick |
| `queued` | "...; no Claude account is configured ..." | `waiting[]` | `waiting` | Queued · no Claude account is configured |
| `queued` | "ready; this tick already started N ..." | `waiting[]` | `waiting` | Queued · this tick started its share |
| `queued` | "could not read who wrote the issue and its comments ..." | `waiting[]` | `waiting` | Queued · trying again next tick |
| `queued` | anything else | `waiting[]` | `waiting` | Queued · `why` |
| `untrusted` | the start label is on because of the bot or of someone not in `allowed_actors` | `waiting[]` | `needs_you` | Not started · re-apply agent-ready yourself |
| `trial` | a trial repository's ticket without a person's `model:` label ([how-it-works.md](how-it-works.md#which-model-writes), "Trial repositories") | `waiting[]`, from the plan's `trial_waiting`, `trial: true` | `waiting` | Not started · a trial ticket starts only with a person's model: label |
| `paused` | an owner paused it with an order ([sessions.md](sessions.md#orders-stop-pause-resume)) | `waiting[]` | `waiting` | Paused · an owner resumes it |
| `parked` | its `waits-on:` lines do not hold yet ([lead.md](lead.md#what-a-ticket-waits-on)): it starts by itself when they do, no attempt spent | `waiting[]` | `waiting` | Parked · `why` |
| `for-builder` | it needs a file no line opens (a workflow, the control repository's closed list, a file that instructs agents; decision 20261202-180000): its start label came off, `agent-builder` went on, and a tracker ticket for a builder was filed | `waiting[]` | `waiting` | For a builder · it needs a file no ghost may change |
| `needs-lane` | it needs what the lab's shell lacks ([how-it-works.md](how-it-works.md#what-a-ticket-needs-of-its-lane)): its text says so (a `needs:` line or label, GitHub's release downloads, a GPU, a real device), or its last run stopped on its machine (network refused, a missing tool) since the label; off the shell until business.yml's `environment` says the shell has it | `waiting[]` | `waiting` | Needs another lane · `why` |
| `needs-file` | the rules are certain to refuse it ([how-it-works.md](how-it-works.md#before-a-start-the-rules-pre-flight)): a protected file its text names, or that the checks refused in its last run, that no counted `agent-may-edit:` line opens; held with one comment, no run spent | `waiting[]` | `needs_you` | Needs a file opened · a comment that opens it, then re-apply agent-ready |
| `needs-split` | its run in an earlier labelling was refused as too large and its text and title are unchanged since, with no allowed person's comment since ([how-it-works.md](how-it-works.md#before-a-start-the-rules-pre-flight)): the same attempt; held with one comment that carries the lines per file, no run spent | `waiting[]` | `needs_you` | Too large to start again · narrow or split its text, then re-apply agent-ready |
| `ledger` | the run ledger has fewer starts than there were runs | `waiting[]` | `needs_you` | Run records are missing · check the Runs ledger, then re-apply agent-ready |
| `scope` | acceptance scope cannot currently be verified; a read failure can recover on a later tick, while reconciliation follows existing lead ownership | `waiting[]` | `waiting` | Acceptance scope held · `why` |
| `has-pr` | "pull request #N is open for it" (a pull request that is not the agents'; the agents' own has its entry in `working[]`) | `waiting[]` | `waiting` | Waiting on its pull request |
| `has-pr` | "pull request #N was merged after the label went on; ..." | `waiting[]` | `needs_you` | Pull request merged · close the issue, or re-apply agent-ready |
| `has-pr` | "pull request #N was closed without merging after the label went on; ..." | `waiting[]` | `needs_you` | Pull request closed · close the issue, or re-apply agent-ready |
| `ignored` | a pull request the system leaves alone | `waiting[]` | null | Left alone (counted in `ignored`, shown in no lane) |
| `size` | "the size check is reading it before its first start", "the reviewer sent it back for the last time; the size check is looking for a narrower ticket", or a split held by the tick's cap ([how-it-works.md](how-it-works.md#the-size-check)) | `waiting[]` | `waiting` | Size check · `why` |
| `split` | "split into smaller tickets by the size check; ...", "not started: the size check found the same outcome in another ticket", "narrowed into smaller tickets after its reviews; ...", or "a part of a split ticket: it starts after ... has landed" | `waiting[]` | `waiting` | Split · `why` |
| `experiment` | "an experiment: it starts once the experiments job has scored it on the replay suite and kept it" (a scout's experiment ticket, [schedules.md](schedules.md#the-experiments)) | `waiting[]` | `waiting` | Experiment · scored on the replay suite first |
| `experiment` | "dropped on the replay suite (its scorecard is on the ticket)" | `waiting[]` | `waiting` | Experiment dropped · it scored no better on the replay suite |
| any other kind, or a `review`, `has-pr` or `merge` with a reason not listed here | | `waiting[]` | `waiting` | Waiting · `why` |

"Re-apply" means: take the label off and put it back on, as a person in `allowed_actors`. That starts a fresh count.

### `needs_person[]`

Open issues and pull requests that carry `agent-stuck` or `agent-blocked`, and the ones this tick marked. An issue that was blocked and has had its start label put back is not listed (it is queued or started). The shared fields (`url` is the item that carries the label), and:

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | `stuck` or `blocked` | `stuck`: the system gave up. `blocked`: the agent said the task cannot be done honestly as asked, or the system refused to start it. |
| `why` | string or null | The reason as the system wrote it on the item, from the newest of its own comments that says so. Null if none was found, or for items beyond the 30 looked up per tick. |
| `since` | time or null | When that comment was written. For an item marked by this tick: the tick's time. |

`lane` is `needs_you`, or `lead` when triage made it someone else's (`owner_level` false); `phrase` is "Stuck · `why`" or "Blocked · `why`".

### `proposed[]`

Work that waits for the owner's yes: open issues, in a repository in scope, that carry `agent-filed` (a schedule filed them, or the system filed them for the lead: those carry `agent-lead` too and their `origin` is `lead`) and do **not** carry `agent-ready`. Left out: an issue that is stuck or blocked, one marked `agent-working`, one that has an open agent pull request, and one that already has an entry in `working[]`, `waiting[]` or `needs_person[]`. Saying yes is putting `agent-ready` on the issue. Newest first, at most 30 (`omitted.proposed` counts the rest; `lanes[]` has the true number). The planner sees these issues in the listing it reads anyway; no request is made for them.

The shared fields (`pr`, `pr_url` and `run_url` are null; `url` is the issue), and:

| Field | Type | Meaning |
| --- | --- | --- |
| `filed_at` | time or null | When the issue was opened. |
| `by` | string or null | The `id` of the schedule that filed it, when a digest of that schedule in this repository lists the ticket (the `agent-ticket` marker the schedule's own run writes into its digest). Null when no digest of the last 14 days lists it: an older ticket, or one that something else filed. The sentence "Filed by the scheduled job ..." in the ticket's own text is not used: whoever can edit the ticket can change it. |

`lane` is always `proposed`; `phrase` is "Proposed by the lead" for a ticket filed for the lead, "From Plane, not started" (or "From Linear, not started") for an issue filed for a Plane work item (or a Linear issue) whose start label is not on (a tick died before it, or a person took it off), "Proposed by NAME" (the schedule's `name`; its `id` if the schedule's file is gone), or "Proposed".

### `recent[]`

The shared fields, and:

| Field | Type | Meaning |
| --- | --- | --- |
| `outcome` | one of four | `merged`: an agent pull request was merged. `stuck`, `blocked`: an item under `needs_person`, at its `since`; it leaves this list when a person takes the label off. `rejected`: the reviewer turned an attempt down (`run_url` is the run that recorded the verdict); the work itself may go on. |
| `at` | time | When. |
| `why` | string or null | Null for `merged`. For `stuck` and `blocked`: the `why` of the entry under `needs_person`. For `rejected`: "the reviewer asked for changes", or "the reviewer approved but rated the risk medium" (`high`, `unknown`): fixed wording from the verdict in the `Reviews` ledger, not the reviewer's reasons. |
| `account` | number or null | The Claude account of the agent run the entry is about. `merged`: the run that opened the pull request (fix runs after it are not named): the newest start or hand-over line of the `Runs` ledger for the issue, written at or before the pull request was opened; if the ledger has none, the account in the run record (below). `stuck`, `blocked`: the last run started on the issue at or before `at`, from the ledger the same way, else from the run record. `rejected`: the account in the name of the work run that recorded the verdict, while that run is among the 100 newest runs here; else the last run started on the issue at or before `at`, from the ledger. A start that was taken back counts nowhere. Null when none of these says. |
| `turns` | number or null | Claude turns of that run, from the run record: the comment "Agent run (new work) for #N: started ..., took 2m 16s (limit 90 min), turns 4 (limit 150), account 1, result: ..." that the run leaves on the issue (on the pull request for a fix run). The ledgers do not hold turns or time. `merged`: read for the 10 newest merged pull requests per tick, from the record that names that pull request; null for older ones. `stuck`, `blocked`: the newest run record on the item that carries the label (read with its `why`). `rejected`: null, its record is not read. |
| `minutes` | number or null | How long that run took, in minutes to one decimal, from the same record ("took 2m 16s" is `2.3`). Null where `turns` is null, and when the record says "unknown". |
| `reviewers` | list of strings, or null | `merged` only: the reviewers whose approval of the merged commit is in the `Reviews` ledger, in the order they were asked: `["gate"]`, or `["gate", "second"]` for a change on high-risk paths (the second reviewer is asked only after the gate approved with low risk, and the ledger then holds the second reviewer's line for both). `[]`: the ledger has no approval for that commit (a person merged it, or pushed after the review). Null: the ledger could not be read, or its line does not name its engine; and for every other `outcome`. |
| `family` | string | Which model family wrote the change: `claude` or `gpt`, from the issue's latest start line in the `Runs` ledger (`claude` when it names none). Screens say "written by GPT" for `gpt` instead of the account, which for GPT only proves the ticket job's identity. |
| `gate_model` | string or null | The model that answered as the gate reviewer, on a `rejected` entry the gate gave: the `model=` field of its `Reviews` ledger line (written from 2026-12-01; the fallback model when one answered). Null on older lines, and on merges (`reviewers` names those). |

`lane` is always `done`; `phrase` is "Merged" or "Not merged · `why`" ([Lanes and phrases](#lanes-and-phrases) says how a screen shows the second).

### `schedules[]`

One entry per file in `schedules/`.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | The file's name without `.md`. |
| `name` | string | Its `name`. |
| `when` | string | Its `when`, as written (`weekdays 07:00`), in `timezone`. |
| `next_at` | time or null | The next time its `when` comes round; null while it is paused. |
| `paused` | boolean | An owner paused it from its card and has not resumed it (the `Choices` ledger, [sessions.md](sessions.md#choices)); it does not run, and the job catalog says `enabled: false`. Added after `schema` 1 was first published. |
| `note` | string or null | The planner's sentence for it this tick ("not due yet today", "already ran today (#12)"). |
| `last_run_at` | time or null | When its newest run started, among the 100 newest schedule runs. |
| `last_outcome` | `in_progress`, `success`, `failed`, or null | Of that run. `success` means it filed a digest. |
| `last_run_url` | string or null | That run. |
| `last_words` | string or null | What that run produced, in a few fixed words, from the records it left here: "running" (`in_progress`); "failed"; "filed a digest and 2 tickets" ("1 ticket"), when its digest lists tickets under that run's id; "digest only", when its digest lists none; "digest filed", when the run succeeded and its digest is not among the ones read (older than 14 days, or the digests could not be read); "a digest that repeats the last one", when it filed nothing and its report says in substance what the one before said; "checked, nothing new", when a `skip_unchanged` job found its inputs the same as its last written run's and ran no model ([schedules.md](schedules.md#free-when-nothing-moved)). Null when no run was seen. Never the digest's text. |
| `last_found` | bool or null | Whether that run found something: it filed or asked for something, or it is a report that differs in substance from the one before (the digest's `agent-schedule-found` mark); false for "checked, nothing new" and for a repeat. Null when the digest carries no mark. Added after `schema` 1 was first published. |
| `last_skipped` | bool | True when that run was "checked, nothing new". Added after `schema` 1 was first published. |
| `last_wrote` | string or null | Which model wrote that run's digest: `claude`, `gateway` (the gateway's model) or `local` (the lab's); null when no digest of it says ([schedules.md](schedules.md#claude-in-order)). Added after `schema` 1 was first published. |
| `last_by_hand` | bool | True when a person started that run outside the system (the workflow run's actor is not the system's bot). The Schedules screen's "started by hand". Added after `schema` 1 was first published. |
| `last_late` | bool | True when that run was the tick's late run of a missed slot (its name ends ` (late)`, [schedules.md](schedules.md#when-a-job-is-due)). Added after `schema` 1 was first published. |
| `last_duration_s` | int or null | How long that run took, in seconds, once it finished. Added after `schema` 1 was first published. |
| `held` | string or null | Why the tick holds the job although it is due, in its fixed words ("due, but every Claude account is resting", "ran 2 times today without filing a digest; giving up until tomorrow", "its run is in progress"); null when nothing holds it. Added after `schema` 1 was first published. |
| `events_note` | string or null | For a job that starts on events (`on`, [schedules.md](schedules.md#starting-on-an-event)): how many events wait under its caps and when the next start may be ("3 event(s) waiting; next start 14:20 (at most 2 an hour, 12 a day)"); null when none waits. Added after `schema` 1 was first published. |
| `tickets` | list or null | The issues that run filed, as its digest lists them (`agent-ticket` markers with that run's id): each with `repo`, `issue` and `url`; at most 10. `[]`: the digest lists none. Null: unless `last_words` is "filed a digest and ..." or "digest only". |
| `digest_at` | time or null | When its newest digest of the last 14 days was filed. |
| `digest_url` | string or null | That digest (an issue here). It can be older than the last run, if that run failed. |
| `projects` | list, rota jobs only | Each project's newest health from the job's digests of the last 14 days (github-actions[bot]'s only), the newest `checked_at` winning: the machine block the file job wrote ([schedules.md](schedules.md#the-project-keeper)), numbers and states only. At most 40. |

## What the feed cannot tell you

- **That the agents are switched off.** See `enabled` and `stale_after`.
- **Stuck or blocked work that a person has since dealt with.** Those entries, and their counts, exist only while the label is on. Merged pull requests, starts and rejections are counted from records that stay.
- **A merge in the minutes after it happened** (above).
- **Merged pull requests in a repository where nothing of the agents' is open and nothing was started in 7 days.** Only repositories with such activity are asked, at most 30 per tick; a warning says when that limit cut something. A ticket that only waits under `proposed` is not such activity.
- **Which model reviewed a change.** `recent[].gate_model` names the gate's model for a request for changes from 2026-12-01 on; merges name their reviewers in `reviewers`.
- **Turns and time of every run.** They are written only in the run record on the issue, in the target repository; the feed reads it for the 10 newest merges and for what is stuck or blocked, and leaves `turns` and `minutes` null elsewhere.
- **Who proposed an old ticket.** `proposed[].by` comes from the digests of the last 14 days.
