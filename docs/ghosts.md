# Ghosts on the shift

Every session the fleet runs wears a **ghost**: one of the cast, named by its **job** and one short, normal character name, shown as "Builder · Max" and called by its job (`@builder`). Decided by the owner on 2026-12-06: the old lore roster's callsigns were hard to read, so they stay in the universe and are never ghosts. The phone, the watch, the Lab board, the desktop, the terminal, Plane, Linear and GitHub all show the same ghost for the same work, because they all read it from one place: the start lines in the `Runs` ledger, and the session store's `session.ghost`.

It is display data. **Nothing decides by it.** The planner computes it only to write it down; whether work starts, which account it gets, what is reviewed and what merges are all exactly what they would be without it (the tests hold a plan with ghosts and one without to the same actions). The planner reads nothing of the session store to do it (`tests/test_sessions_boundary.py`).

## The cast

One ghost per job the system runs. `roles` are the role keys the engine uses for the job (a schedule's `ghost_role`, a review seat, `kind_roles`).

| Job | Name | Handle | Id | Role keys | What it does |
|---|---|---|---|---|---|
| Lead | VECTOR | `@lead` | `vector` | `lead` | Runs the shift: talks with you, sizes the work and hands it out. |
| Builder | Max | `@builder` | `builder` | `builder`, `coder` | Builds one ticket at a time in its own worktree and opens the pull request. |
| Reviewer | Ruth | `@reviewer` | `reviewer` | `reviewer`, `review.second` | Reads every pull request a second time and names what is wrong. |
| Gatekeeper | Grant | `@gatekeeper` | `gatekeeper` | `gatekeeper`, `review.gate` | The gate review: nothing merges until it passes here. |
| Tester | Tess | `@tester` | `tester` | `tester` | Runs the checks for real and writes the missing tests. |
| Scout | Skye | `@scout` | `scout` | `scout` | Looks around our code and the outside world and reports what it found. |
| Researcher | Ian | `@researcher` | `researcher` | `researcher` | Reads outside docs and projects and brings back linked answers. |
| Writer | Paige | `@writer` | `writer` | `writer`, `scribe`, `narrator`, `publisher` | Writes the docs, the manual, the site and the briefs. |
| Analyst | Nate | `@analyst` | `analyst` | `analyst` | Reads the numbers: cost, headroom, what worked and what to keep. |
| Triage | Tom | `@triage` | `triage` | `triage`, `support` | Sorts, sizes and tidies new and stale tickets. |
| Planner | Owen | `@planner` | `planner` | `planner`, `producer` | Turns a goal into a plan with a clear done contract. |
| Plan Reviewer | Lena | `@plan-reviewer` | `plan_reviewer` | `plan_reviewer` | Checks a plan and blocks it only on a real gap. |
| Architect | Hugo | `@architect` | `architect` | `architect` | Settles the hard design calls before anyone builds. |
| Risk Reviewer | Zoe | `@risk-reviewer` | `risk_reviewer` | `risk_reviewer` | A second look at anything touching money, sign-in or secrets. |
| Verifier | Vera | `@verifier` | `verifier` | `verifier` | Matches every claim to what really ran. |
| Design Judge | June | `@judge` | `judge` | `judge` | Scores renders against the approved design; never judges its own work. |
| Designer | Diego | `@designer` | `designer` | `designer` | Builds screens to the approved design. |
| Artist | Iris | `@artist` | `artist` | `artist` | Makes 3D models, technical art and renders in Blender, and turns them into the pictures and clips we ship. (Joined 2026-12-16; her portrait, expression sheet and voice (an old roster voice, shared with Plan Reviewer) landed 2026-12-17, made on the lab by brodec `tools/bromigos/ghost_cast.py`; migration 102 re-stamps the cast's version.) |
| CI Doctor | Cole | `@ci-doctor` | `ci_doctor` | `ci_doctor` | Fixes red builds, one fix at a time. |
| Shift Doctor | Nina | `@shift-doctor` | `shift_doctor` | `shift_doctor` | Watches the shift itself and unsticks stuck runs, queues and pipelines. |
| Security | Kai | `@security` | `security` | `security` | Watches secrets, traffic and risky dependencies. |
| Archivist | Ada | `@archivist` | `archivist` | `archivist` | Keeps handoffs, decisions and briefs filed and findable. |
| Ops | Otto | `@ops` | `ops` | `ops` | Changes the lab through the repo and keeps the accounts and connections up. |
| Release | Leo | `@release` | `release` | `release` | Ships releases and writes the changelog and release notes. |
| Meeting Host | Mia | `@meeting-host` | `meeting_host` | `meeting_host` | Greets each company call, keeps the agenda and turns it into tickets. |
| Desk | Ben | `@desk` | `desk` | `desk` | Answers at the founders' desk: pages, asks and quick lookups. |
| Mail | Ellie | `@mail` | `mail` | `mail` | Triages the mail: labels, filters and threads that become work. |

A ghost with no portrait yet (`portrait: null`) shows its job's icon (`icon`, a Material Symbols name) and its name, never a blank and never an old portrait. Portraits and voices are made per [the art and voice briefs](#portraits-and-voices) and land as `portrait` and `voice` in the file.

## The two files

| File | What it is |
|---|---|
| `ghosts/cast.json` | The cast: `{cast_version, decided, ghosts: [{id, job, name, display, handle, gender, line, roles, icon, portrait, voice}], kinds, kinds_note, legacy, legacy_from}`. Read strictly by `scripts/agentlib/ghosts.py` `parse_index`: two ghosts never share a name or a role key, and `display` is always "Job · Name". `kinds` names the ghost a session of each kind wears when nothing more specific does (`fleet_task` Builder · Max, `schedule` CI Doctor · Cole, `review` Gatekeeper · Grant, `call` Meeting Host · Mia, `calendar` Meeting Host · Mia, `tracker` Triage · Tom, `release` Release · Leo, `pages` Writer · Paige, `keeper` Ops · Otto, `accounts` Ops · Otto, `connections` Ops · Otto, `goals` Planner · Owen, `wakes` Lead · VECTOR, `events` Shift Doctor · Nina, `assistant` Lead · VECTOR, `mail` Mail · Ellie, `desk` Desk · Ben); a line (a channel), an interactive session and a machine job wear none. `legacy` maps each id of the old roster to the ghost of its old role, so an old record reads as a ghost of the cast. Its `identity_version` is the SHA-1 of the file's bytes. **Only ids of `ghosts` are ever assigned.** BRODEC, bromigOS and the lab's charts (the store's `ghostIds`, the Plane bot accounts) carry copies. |
| `ghosts.yml` | This business's mapping. Optional; without it the defaults below apply. Read by `scripts/agentlib/config.py` `parse_ghosts`, strictly: unknown keys are errors, and **an id that is not in the cast is refused** wherever it is named. |

A change to the cast affects new sessions; the store's migration `083_ghost_cast.sql` moved every stored record to it once (below).

```yaml
roster: public          # the cast, the only one this repository holds
lead: vector            # Lead · VECTOR runs the shift; never put on a session
pool: rotate            # rotate | pinned-only (rotate: the cast's ghost for the role; there is no rotation over the rest)
pins:
  review:
    gate: gatekeeper    # the gate reviewer's seat always wears this ghost
    second: reviewer
  schedule:
    ci-doctor: ci_doctor
roles:                  # narrow a role to the ghosts listed
  coder: [builder]
kind_roles:             # the lead's task kind -> the role (default coder)
  docs: scribe          # docs tasks: Writer · Paige
work_roles: [coder, tester, ci_doctor]   # the roles whose ghosts write code (the default, plus kind_roles'):
                        # an item assigned in the tracker to a ghost of another role never starts a work run
names:                  # this business's own character names; the job stays
  builder: Maxine       # Builder · Maxine on this company's screens
exclude: []             # never on this shift
```

Each tenant has the same cast by default, and its own names when its `ghosts.yml` gives `names`. A name must be one short word and not another ghost's.

### The lead's name

VECTOR is the person's own orchestrator above every company they belong to (orchestrator design, 2026-12-12), so a company can give its own lead a distinct display name. Set `names: {vector: Sam}` in its `ghosts.yml` to display **Lead · Sam**. The lead's id stays `vector`, so nothing the planner or the store decides changes. The engine (the tick, the feed, the tracker's ledger lines) reads it through `ghosts.load()`. The session store's image carries this repository's `business.yml` and `ghosts.yml` (`sessions/Dockerfile`), and `sessions/waitwords.py` `lead_names` applies the name **only** to the tenant `business.yml` names: the store's ghost names in that tenant ("Lead · Sam"), and its fixed lines about the lead ("Lead · Sam is sorting this out", "Lead · Sam decides whether it goes ahead", "Lead · Sam decided …", "Lead · Sam recommends"). Every other tenant reads "VECTOR" exactly as before: another company's agent and its name are its own. The lead service's own words (`lead/`: "VECTOR decided …" on a tracker item) do not read it yet: its image does not carry `ghosts.yml`.

## Who gets which ghost

For one session or seat, in this order:

1. **A pin** for the job (`pins.review.gate`, `pins.review.second`, `pins.schedule.<id>`).
2. **The role map**: the ids `roles.<role>` lists.
3. **The cast**: the ghost whose `roles` hold the role.

There is no rotation over the rest: the same job is always the same named ghost, so two Builders at work at once are both Builder · Max, told apart by their tickets (BRODEC adds a run tag, "Builder · Max · #2", where two of its runs share a channel).

### What the ticket needs

Every work run wears the ghost of the job its ticket needs, so the threads show the cast at work, not one Builder (the owner, 2026-12-15: only Builder · Max ever posted, because every Plane ticket came with no kind and so was `coder`). The kind, in this order (`agentlib/ghosts.py` `kind_of`, `need_of`):

1. **The lead's task kind** when it names a job (`docs`, `test`, `research`); its generic kinds (`fix`, `feature`, `chore`) give way to step 2.
2. **What the ticket's title and labels need**, the first rule that matches: `ci` (a red build, a flaky check), `security` (secrets, Vault, a CVE), `test` (a ticket about tests, an assertion, an acceptance run), `release` (release notes, a version, a package), `ops` (Helm, Argo, Ansible, the cluster, DNS, provisioning; or any ticket in the engine's infrastructure repository), `media` (a re-shoot, screenshots, store listing assets, a showcase, a media job), `design` (a screen, a render, a layout, icons, UI, a palette, buttons, hover hints, focus, accessibility; `media` and `design` only for what a person sees: a ticket that also names plumbing, such as CI or a workflow, polling, a stream or events, a backend, an API, a parser, config or the lead's context, skips both and is the Builder's unless a later rule matches, but a plumbing word that only names a screen (a screen, page, panel, dashboard, icons and the like within three words after it, as in "Redesign the Workflow screen", "New layout for the API keys page") or a redesign, restyle or mock-up of a screen leaves it the Designer's; measured 2026-12-22: 8 of 53 Designer tickets were plumbing, among them "Update UI to use event stream instead of polling"), `docs` (docs, the manual, a guide, a README, "Document …", "Write the post", "Site: …"), `research` (research, compare, evaluate, "Check whether …"), and from what a title asks first: `analysis` ("Measure …", "Count …", a cost or usage report, scores), `architecture` ("Specify …", an ADR, a design doc), `planning` ("Plan …", a roadmap, objectives, goals), `verify` ("Verify …", "Confirm …", "Prove …"), `scout` ("Map out …", "Find every …"). A `repo:` label is never read. Tickets that only mention a number or a plan in passing stay the Builder's; so do triage and archiving, which are not work runs (the lead's triage and the scheduled jobs do them).
3. Else the lead's kind, or none: the Builder.

The kind maps to a role by `config.GHOST_KIND_ROLES`, which every business has: `docs` Writer · Paige, `test` Tester · Tess, `design` and `media` Designer · Diego, `research` Researcher · Ian, `ops` Ops · Otto, `security` Security · Kai, `ci` CI Doctor · Cole, `release` Release · Leo, `analysis` Analyst · Nate, `architecture` Architect · Hugo, `planning` Planner · Owen, `verify` Verifier · Vera, `scout` Scout · Skye, `archive` Archivist · Ada ("Bring … into the company's rules", write-ups into Dossiers), `art` Artist · Iris (3D, Blender, glTF, turntables, technical art; an architecture or design-doc title goes to the Architect before any screen rule) (since 2026-12-16: over 12-14 to 12-16, 94 of the 156 tickets started went to the Builder with no rule matching, among them store re-shoots, a media showcase, a blog post and measurements). `ghosts.yml` `kind_roles` adds to them or changes one (`design: coder` gives screens back to the Builder). These roles write code (`work_roles`), so a person may hand a tracker item to any of them. A tracker item gets its ghost from its name and labels when the tick files it (`planner.item_need`).

### A specialist works as one

The ghost is not only a face. A work run's prompt ends with its job (`work.py` `ghost_job_words`, `ghosts.job_words`): "You are Designer · Diego, the company's designer: … This ticket was given to you because it needs that job." and the job's brief (`ghosts.JOB_BRIEFS`): the Designer renders every screen it changes before and after, the Tester writes tests that fail before and pass after and quotes the pass line, the Writer checks every claim against the code as it is, Ops changes the lab only through the repository and quotes the chart tests, the Analyst shows the query behind each number, and so on. The ghost is the one on this attempt's newest start, round or hand-over line in the run ledger, the same one the planner put there; the Builder's prompt is the default and gets nothing more. A ledger that cannot be read gives no block, never a wrong one.

### Every job of the cast has work

The coordinator asked on 2026-12-16 that no ghost of the cast sit idle. Who does what beyond the tickets above:

- **Plan Reviewer · Lena** reviews a big ticket's plan. When the size check holds a ticket's first start for its plan (`sizeplan.plan_gate`), the plan is posted in the ticket's thread as Planner · Owen's ("The plan for app#7 before its first start: done means …"), and its review as Lena's, to Owen ("the plan holds" or "the plan has a gap: …"). This comes from the plan's Split line, in the plan's `plan_reviews` (`workposts.Posts.plans`).
- **Risk Reviewer · Zoe** takes the second review seat on changes in the engine's infrastructure repository and on any change its reviewer rated high risk (`sessions.review_events`, `risky`). Reviewer · Ruth keeps the second seat everywhere else.
- **Verifier · Vera** runs the Done-when check after a merge: the tracker's `live/…` and `shipping/…/check` comments are hers, and in the thread she tells the writer "app#7 is live and its Done when holds there. Done." or what still fails (`workposts.Posts.verified`, from the feed's `shipping`). Tickets that open with "Verify …", "Confirm …" or "Prove …" are hers too.
- **Architect · Hugo** takes architecture tickets: "Specify …", an ADR, a design doc, or "Design the … protocol, service, pipeline, store, schema or API".
- **Archivist · Ada** files what the company decided or learned (above, `archive`).
- **Artist · Iris** does 3D and technical art with Blender. On amd64 shells with Blender installed, her brief names the `blender-render` skill (`inspect`, `still`, `turntable`, `convert`, with one `blender-render: {json}` line per command for the receipt). Blender has no arm64 build, so on a shell without it she stops and says so, and never fakes a render.

### The lead hands it out in the channel

A ticket's first start is preceded in its thread by VECTOR's post to the ghost it went to, "@Designer · Diego app#12 is yours: it's a Designer job.", and the ghost's own "Starting on app#12" answers it (`workposts.Posts.event`, kind `ruling`, so it always posts). A start again, a fix round or a hand-over is not handed out again. Nor is a start older than an hour (`HAND_OUT_MINUTES`), so a late or first batch never hands out old or closed tickets.

### Reviewers in the thread

The gate runs inside the work run (since 2026-12-03) and writes no review start line, so a verdict's seat ghost comes from the resolver's own seats (`sessions.review_events` with the registry): the gate's verdict and its stand-ins check's (the gate's prefilter) are Gatekeeper · Grant's, the second review's Reviewer · Ruth's, and the event's actor is that ghost. The system's own checks (`checks`) keep no face: "The checks". The verdict is posted in the ticket's thread as the reviewer, to the writer ("@Builder · Max 2 findings on PR #9: ..."), and the fix round answers the reviewer who sent it back ("@Gatekeeper · Grant Back on app#7: fixing what the review found.").

`pool: pinned-only` stops after step 2: a seat with no pin and no listed ghost has none. Within a step the candidates are put in id order and the first is taken from the position `SHA-256("ghost.assign.v1|" + tenant + "|" + session id) mod n`, going round past any ghost already on another in-flight item (a run in progress, an open pull request of the agents, or a start this same tick). A step whose candidates are all busy gives way to the next; when no step has a free one, the first step's choice stands. `tenant` is the broker's name for the business (`bromigos`) and the session id is the store's anchored `ses_…` id ([sessions.md](sessions.md#ids)), computed by `scripts/agentlib/ghosts.py` with the documented derivation.

| Session or seat | Role or pin | Notes |
|---|---|---|
| a fleet task (new, fix, restart, hand-over) | `kind_roles[<what the ticket needs>]`, else `coder` (Builder · Max), from its first start | **Kept for life**: a fix run, a clean restart and a hand-over wear the ghost on the session's first start line, until the ladder hands it to another model family (below, "A hand-off") |
| a tracker item (Plane, Linear) | the ghost a person assigned it to (`assigned_by: pin`), else the steps above | Put on when the tick files it and written into the tracker's ledger line, so the item is told who picked it up; the first start line wears it ([plane.md](plane.md#ghosts-in-plane)) |
| review seat `gate` | `pins.review.gate`, else `gatekeeper` (Gatekeeper · Grant) | Never the session's own ghost |
| review seat `second` | `pins.review.second`, else `reviewer` (Reviewer · Ruth) | Never the gate's ghost, never the session's own |
| review seat `checks` | none | The system's own checks never wear a face |
| a schedule | `pins.schedule.<id>`, else the schedule's `ghost_role` ([schedules.md](schedules.md)), else `ci_doctor` | Always the same face: no in-flight skip |
| VECTOR's own session | `vector`, Lead · VECTOR (`assigned_by: pin`) | Always the lead, never rotated |
| a call, the tracker, a release, the accounts, goals and the other standing sessions | the cast's `kinds` (a call: Meeting Host · Mia; the tracker: Triage · Tom; ...) | Put on by the store when the session opens |
| a machine job, an interactive session | none | The owner's own work |

A session whose first start line is older than the field gets the **hash-only** assignment (the same order, without the in-flight skip): the planner writes it into the session's later lines, and the session store's backfill computes the same, so an old session gets one stable face too.

## Where it is written

| Where | Shape |
|---|---|
| The start line of a work run (`Runs` ledger), and a hand-over's | `<!-- agent-run kind=start … run=<tick> ghost=builder ghostby=registry -->`, after every field the planner counts; its note ends `; Builder · Max on the shift` |
| A review start line | `<!-- agent-review-start … run=<tick> ghost=<gate> ghostby=<how> second=<id> secondby=<how> -->` |
| The plan | `ghost` on each `work` and `schedule` action, `ghosts: {gate, second}` on each `review` action, and `ghosts: {"repo#issue": {id, roster, assigned_by, identity_version}}` for every issue the tick knows of |
| The status feed | `ghost: {id, assigned_by}` on each entry ([status-feed.md](status-feed.md)) |
| The receipt | its last line, `_Builder · Max on the shift._`, from the cast, never from anything the agent wrote |
| The session store | `session.ghost` and the `ghost.assigned` event, sent by the tick from these lines, keyed `<ledger key>/ghost/1` (`/gate/1`, `/second/1`; the old roster's were `/ghost`, so the cast's are new keys, never a conflict) ([sessions.md](sessions.md)) |
| A page, a version, a comment | `made_by`/`by_who` `{kind: ghost, id: ghost:<anchor>:<run>, name: "Builder · Max"}`: the store names the run's session ghost when it writes |

The new keys are letters only (`ghostby`, `secondby`), so a reader from before the field reads a work start line as it always did; `agentlib/starts.py` and `start_check.py` read only the fields they know, and the digest that binds a start to its dispatch covers the run's inputs, not the line's display fields.

## Four allowlists

No one outside the cast can appear on any surface, because four separate checks each allow only the cast: the `ghosts.yml` parser here (it refuses any id not in ghosts/cast.json, and `act.py` writes into a start line only a ghost of the cast), the session store (`ghost_ids`, the lab's `ghostIds`: the cast's ids, plus the old roster's while the move lasts, which the store turns into the cast's ghost on every write), the Plane bot accounts (one per ghost of the cast, the lab's helm/plane), and every client (BRODEC, bromigOS and the board render only ids of their own bundled copy of the cast, an old roster id as its new ghost).

## Never a nameless ghost

No screen, comment or ledger line ever says "a ghost". A ghost is always named; a missing identity is a bug:

- **Where it is made.** Every path that creates work names a ghost of the cast: a run's start line (`ghost=`), a review seat, a schedule (its `ghost_role`), a ghost's filed ticket (the seat it came from), a page (its run's session ghost), a tracker comment (the ghost on the item), and every standing session the store opens (`kinds`).
- **When it is missing anyway.** The words fall back to the role's job ("Reviewer", "Builder"), never "a ghost", and the miss is logged: `ghost_unnamed` on the run's stderr (`agentlib/ghosts.py` `unnamed`) or in the store's log (`sessions.py` `ghost_name`).
- **The alarm.** The shift doctor's `nameless_ghosts` check reads the last 24 hours of start and hand-over lines and files one ticket a day for any that named no ghost of the cast ([shift-doctor.md](shift-doctor.md)).

## Moving to the cast

The store's migration `083_ghost_cast.sql` (data only, once) moved every stored record:

| Record | Became |
|---|---|
| a fleet task's `session.ghost` (an old callsign, or none) | Builder · Max; a person's pin keeps its ghost as the new one of its old role |
| a schedule's | its job's ghost by its `ghost_role` (another company's schedule: its old ghost's role) |
| any other kind the cast names, with none | that kind's ghost (`kinds`) |
| a ghost's post in a channel | Gatekeeper · Grant for a verdict, else Builder · Max; whom it speaks to: Builder · Max |
| a direction to a ghost | Builder · Max |
| a page, version or comment by a ghost | its name, from its run's session |

A later change to `ghosts/cast.json` that keeps every id, job and name changes only its `identity_version`: its own migration re-stamps the sessions that carry the old one (`084_ghost_cast_portraits.sql`, for the portraits and voices). An applied migration is never edited: the store stops when one's file changes.

On 2026-12-09, before it: 335 of 787 fleet tasks had no ghost (235 proposed tickets, 19 lead requests, the rest not yet started), every page and page version by a ghost (16 and 53) had only a run key, and 2,381 channel posts carried old callsigns. The posts' text keeps the words it was written with.

### Old names are never shown

The stored history stays as it was written: a post's words, an event's ids. Every read renders the old roster as the new cast:

- **Ids.** An old roster id (an author, a mention, a face, an event's actor, a `ghost.assigned` id, a verdict's ghost) reads as its new ghost through cast.json `legacy`.
- **Words.** An old callsign in a post's or an event's words reads as the new name where it is clearly a ghost's tag: after `@` ("@FANDROID I narrowed …" reads "@Builder · Max I narrowed …"), before "on the shift", "picked this up", "asks", "takes it" or "noticed it", and in "from … about". Anywhere else a bare word ("Sage", "Lynx") is left alone.
- **The table.** `ghosts/legacy-callsigns.json` is the old roster's callsigns, frozen, each with its old id. The store, BRODEC, bromigOS, the board and the sites read it beside cast.json.

## Portraits and voices

Each ghost of the cast has its own portrait, painted on the lab with free Apache-2.0 models only by BRODEC's `tools/bromigos/ghost_cast.py` (the codec house style, one glowing accent in the job's colour, no real person's likeness); `portrait` is its path in BRODEC, `assets/ghosts/<id>.webp`, and bromigOS and the site carry their own crops. Until a ghost's `portrait` is set, its job's icon stands in.

There are no new voices (the owner, 2026-12-09): `voice` is the id of the old roster character whose voice the ghost speaks with, picked by gender, then the character it replaces (`legacy`), then accent and manner. Twelve ghosts are women and the old roster has nine women's voices and one neutral, so Writer and Meeting Host share one, and Tester and Mail another. The mapping and why are in BRODEC's `tools/bromigos/ghost_cast_art.json`.

## In the channels

The ghosts' work reads as conversation in the company's line channels ([sessions.md](sessions.md), "Work in the channels"). After each tick the session step (`scripts/session_tick.py`, `scripts/agentlib/workposts.py`) turns the same records it sends the store into posts in each ticket's thread, as the ghost on the session (its callsign and face), from the last six hours only and never on a backfill:

| What happened | The post | As |
|---|---|---|
| a start, a start again, a fix round, a clean restart | "Starting on app#7: Fix the parser.", "Back on app#7: fixing what the review found." | the writer |
| its contract | "My plan for app#7: done means ..." | the writer |
| a review start on a new commit | "Pushed abc1234 to PR #9; the reviewers are on it." | the writer |
| its pull request | "Opened PR #9: ..." | the writer |
| a verdict | "@Builder · Max 2 findings on PR #9: 1) ... 2) ...", "@Builder · Max approved PR #9, low risk." | the reviewer seat's ghost, to the writer |
| merged, closed | "Merged PR #9: app#7 is done." | the writer |
| stopped for a decision | "Stuck on app#7: ... (VECTOR has it now)." | the writer, to VECTOR when it is VECTOR's |
| the run's pictures | "Before and after: ..." with the renders attached | the writer |
| the ladder, VECTOR's moves | [lead.md](lead.md#messages-in-a-channel) | the writer or VECTOR |
| a message to another ghost (the Messages ledger) | "@Builder · Max (a hand-over) ..." | the sender, to the receiver |
| a consult | "Asked the design judge's model (...): ... Answer: ..." (the account broker posts it as it answers) | the asker |
| its own `report` | "Work note: ..." (the store makes it) | the writer |

**Its card's edges** ([sessions.md](sessions.md), "Card edges"): a run's `ghosts` tool has `card_edges` (what this card waits on, what waits on it, its split, where it came from) and `add_dependency` (a ticket it found this work waits on or blocks, `repo#n` or `ABC-12`, with why), and the brief tells it to read the first before it starts. Display only: an edge starts and stops nothing.

## A hand-off

When the ladder's rung 2 hands a ticket to a writer of another model family ([lead.md](lead.md#moving-stopped-work-on)), the work keeps its ghost: with one ghost per job there is no other Builder to hand it to, so Builder · Max stays on it and the channel says which family took the branch (the Unstick line carries no `ghost`). A business that lists more than one ghost for the role in `ghosts.yml` (`roles.coder`) still gets the old behaviour: the tick picks another of them, never the one on it now, never VECTOR, keyed by the ticket and the family; its next start lines carry it with `ghostby=handoff`, the store puts it on the session (`ghost.assigned` with `assigned_by: handoff` and `from`), and the card shows whom it was handed off from (an edge `handed_off_from`, [sessions.md](sessions.md), "Card edges").
