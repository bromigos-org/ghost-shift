# Ticket sources: hand work to ghosts from the company's tracker

A company tracks its work in a tracker of its own. Its founders hand an item there to the ghosts, the company's agents, by putting one label on it, without opening GitHub. Two trackers work today, each one *ticket source* behind the same code:

| Source | business.yml | Its items | Page |
| --- | --- | --- | --- |
| Plane (self-hosted) | `tickets.plane` | work items of `projects` | [plane.md](plane.md) |
| Linear | `tickets.linear` | issues of `teams` | [linear.md](linear.md) |

A business names one, both, or neither. An item stays in its tracker: the ghosts' work happens in a GitHub issue the system files for it, and what happens flows back to the item as comments, a link and a state. A Linear issue stays in Linear, a Plane work item in Plane.

## What every source guarantees

The same for Plane and Linear, because it is one piece of code (`scripts/agentlib/trackers.py`, the planner's `handle_tickets`, act.py's `file_ticket`, `scripts/tickets_tick.py`):

- **A ready label, or an assignment.** An item is handed over when a workspace member puts the ready label on it (`ghost-ready`, `ready_label`), or assigns it to a ghost: in Plane a ghost's own account or the shared `ghosts` one ([plane.md](plane.md#ghosts-in-plane)), in Linear a delegation to the ghosts' app ([linear.md](linear.md#delegating-an-issue-to-the-ghosts)). A guest's label or assignment, or one the tracker cannot attribute to a member, is refused; a bot's or an integration's never counts. Assigned to a named ghost, that ghost runs it; to the shared account, the wheel picks; to VECTOR or a ghost whose role writes no code, nothing starts.
- **The assignee follows the work.** Picked up: assigned to the ghost doing it. Stuck, blocked or closed without a merge: assigned back to whoever handed it over. Merged: the ghost stays, and the item is Done.
- **A comment in the tracker is not read by the ghost at work.** To tell it something, one of the business's `allowed_actors` writes it on the GitHub issue: it reaches the ghost once, at its next step or its next run ([sessions.md](sessions.md#comments-that-steer)). VECTOR can be told too. To change the task itself, see [plane.md](plane.md).
- **`agent-may-edit:` lines in the item.** They count in the issue the bot files only when the tracker's records say every one who wrote the description is a member or an admin (the broker's `written_by`); then the issue keeps them and the ledger line says so. Otherwise they are taken apart ([plane.md](plane.md), [linear.md](linear.md)).
- **Routing by `repo:` label.** One label `repo:<name>` says which repository (`repo:app` is `<org>/app`), else the project's or team's `default_repo`. None, two, one the agents do not work on, or a **public** repository is refused: an item's text is the company's own words and is never filed where anyone can read it.
- **Refusals said on the item.** Each refusal is one comment ("No ghost takes this: ...") once per version of the item, and nothing is filed.
- **Report-back.** One comment each when a ghost picks it up, when its pull request opens, when it merges (the item moves to the done state), when the issue closes without a merge, and when it needs a person (with the reason). Each comment is keyed, so the tracker keeps it once however often the tick sends it.
- **The token is with the broker.** The tracker's token is a file the lab's secret store fills for the account broker. It is never at GitHub, never in a workflow, never on a machine that runs a model. The tick asks the broker for two things only (the ready items, and keyed updates) with the identity token GitHub signs for its job ([security.md](security.md#planes-routes)).
- **A start like any other.** The filed issue goes through every check, reviewer and limit an owner's ticket does. The bot's start label counts only with the item's line in the source's ledger issue here (`Plane 2026-11`, `Linear 2026-11`), written before the label.
- **Limits per source.** `open_at_once` (items whose issue waits ready and unstarted at once: not working, stuck, blocked, parked, or waiting on a review or an account; one that no free place would start counts for its own repository only) and `per_tick` (filed per tick), each source its own. The ticket of a red default branch doesn't wait for `open_at_once` ([lead.md](lead.md#which-ticket-is-next), place 0), nor do the few a round that the owner asked for or VECTOR's seat accepted when it filed them (there, "A few places each round").

## The interface

| Step | Where | What |
| --- | --- | --- |
| Fetch the ready items | `scripts/tickets_tick.py fetch "$RUNNER_TEMP"`, before the plan | For each configured source: `POST /v1/<kind>/items` at the broker, the answer in `<kind>.json`. |
| Decide (file, refuse, wait) and follow | `agentlib/planner.py` `handle_tickets(source)` | Reads `<kind>.json` and the source's ledger; actions `file_<kind>_ticket`, updates in the plan's `<kind>_updates`. |
| File | `scripts/act.py` `file_ticket` | The issue (labels `agent-filed` and `agent-<kind>`), its ledger line, the start label; `<kind>-results.json`. |
| Report back | `scripts/tickets_tick.py report "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"`, after the status feed | `POST /v1/<kind>/updates` at the broker, which posts each key once. |

Each source is a `trackers.Source`: its kind (`plane`, `linear`), its name, what holds its items, the field and markup of a description (Plane's HTML, Linear's Markdown) and its ledger's words. The broker answers both in the same document shape (`{"schema": 1, "workspace", "web", "projects": [{"identifier", "id", "label", "items", "more"}]}`), so the planner does not know which tracker an item came from beyond the source it was fetched for. A third tracker is a new `Source`, a desk in the broker that answers in that shape, and a `tickets.<kind>` block.

## Creating items

The other way round: the tick files a new item in the tracker, for a decision it made (an owner's "file a ticket for X" through the lead, or a scheduled job's vetted findings). The broker holds the tracker's credentials and creates the item; nothing else may ask it.

| Route | Body | Answer |
| --- | --- | --- |
| `POST /v1/plane/create`, `POST /v1/linear/create` | `{"items": [{"key", "project", "title", "text", "labels", "assignee", "link", "fields"?, "doc"?}]}`, at most 10 (`doc`: `{"sections": [{"heading", "text"}], "details": [{"label", "text"}]}`, plain text the broker renders) | `{"schema": 1, "results": [{"key", "result", "why", "id", "ref", "url", "assignee", "labels", "link", "fields"?}]}` |

- **Keyed.** The same key twice is one item, whatever a person did to its title or text since: Plane keeps the key as the item's `external_id` (a proposal in the intake too, set right after it is made: [plane.md](plane.md#proposals-into-the-intake)); a Linear issue's id is derived from the workspace and the key. `result` is `created`, `present` (made before, with its `ref` and `url`), `failed` (with `why`: `unknown_project`, `unknown_team`, the tracker's answer) or `refused` (`daily_cap`).
- **Labelled.** Always `agent-filed` and the item's kind, `kind:<word>`, plus up to 7 more of two kinds. The kind is a label because Plane's work item types are a paid feature; the broker reads it from the item itself (`kind_of`) and makes the label when missing: `kind:decision` for an item that asks a question (its document's "The question"), `kind:owner-step` for a `needs-owner` item that asks nothing, else the ticket's own kind (its document's Kind detail, or a `Kind:` line in its text: `fix`, `feature`, `docs`, ...), else `kind:task`. One the tick names itself is kept, never a second. A proposal into Plane's intake carries no labels, as before; it gets its kind's label when accepted only if the member gives one. The lab's Plane setup has a Decisions and an Owner steps view on these labels (lab-infra docs/plane.md, "Project setup"). The system's own labels are made in the project or team when they are missing: `meeting:<YYYY-MM-DD>` (the call it came from), `board:todo` or `board:research` (the master plan's boards), `roadmap` (the roadmap planner's), and `from:<repo>#<n>` (where a ghost noticed it). Any other label must already be in the tracker (its catalog, below); one that is not is left off, never made, and the result says `labels: unknown`. Never a ready label (any name ending in `ready`): a created item is for people until someone hands it to the ghosts.
- **Fields** (Plane and Linear), all optional, each set only where the project has it: `module` (a module's name), `cycle` (`current` or `next`, by the cycles' dates), `estimate` (a value of the project's scale), `parent` (an open item's ref), `due` (a date) and `priority` (`urgent`, `high`, `medium`, `low`, `none`), sent only for a ticket that keeps its parent's, a person's word, and for an alert's, whose words are the broker's (source `event`): never for what a ghost writes. In Plane, `estimate`, `parent`, `due` and `priority` go in the item itself, and `module` and `cycle` are memberships made after it. In Linear all six go into the issue as it is made: the team's project (the catalog's module), its cycle, `estimate` (a value of the team's scale, as a number), `parentId` (an issue of the same team, by its identifier) and `dueDate`. The result's `fields` says `ok` or `unknown` for each, or `failed_<status>` for a membership Plane refused. The tick sends `fields` only to a broker that described its tracker (a catalog in the document), so the order in which the broker and the engine deploy does not matter.

**A ticket's size in Plane** (ticket 367; tracker.md, "Size"). Plane 1.5.1 serves no estimates to the API, so the tick's create step (`tickets_tick.create`, `trackeritems.sized`) turns a Plane item's `estimate` of the one scale (S, M, L, XL) into the label `size:<size>` and leaves the field out; an item that already has a `size:` label keeps it, and Linear keeps its real `estimate`. The broker makes the label when the project lacks it (its fact labels, the same family the lead's worth sets), so the item, the index's labels and the store's card (`sessions/tracker.py` `size_of`: `size` is S, M, L, XL or null) all say the same size.
- **Assigned** to the member whose display name the request gives (business.yml `people:` maps a person to it), or to nobody (`assignee: unknown`) when there is no such member, it is a guest, or two members share the name.
- **Plain text.** A title is plain text in every tracker and in GitHub, and nothing escapes it. The tick sends the text as plain text too, with no entity in it, and the broker escapes it into the tracker's markup exactly once (Plane's HTML, Linear's Markdown); only an issue's own Markdown body is escaped by the tick ([ticket-style.md](ticket-style.md)); an optional `https://` link becomes the item's link (Plane) or attachment (Linear).
- **Capped.** 10 per request. Linear: 500 created a day per business, because its service limits what one app may do. Plane: no cap on a day since 2026-12-18 (it was 120, and held back what people and VECTOR had asked for); a day with 600 or more is said by the shift doctor (`create_cap`). Who may ask, and why: [security.md](security.md#creating-tracker-items).

### In the tick

The tick is the only caller, in three steps (`scripts/agentlib/trackeritems.py`):

| Step | Where | What |
| --- | --- | --- |
| Decide | `agentlib/planner.py` `handle_tracker_items` | An item asked for (a `file_to: tracker` schedule's digest, [schedules.md](schedules.md#filing-to-the-tracker)) and not in the `Tracker <yyyy-mm>` ledger: action `file_tracker_item`. The ledger's lines of the last 48 hours whose tick checks out: the plan's `tracker_resend`, less the ones whose item the tracker lists already by its key (`listed_keys`: its backlog and ready items, the items the keeper saw closed, VECTOR's refiles, the lead's closed parts; their count is `tracker_listed`). A key the broker did not list (its list not read, cut, or of a state it doesn't list) is sent again as before, so an item a tick wrote down and died before sending is still created, once. So is a listed one whose answer a later step still waits for (decided when the plan is written, `tracker_resend_now`): a lead's request filed as that item and not yet answered with its reference (`lead_tick.py _with_refs` answers from the item step's `present`), and a finding with no line in the Findings ledger yet (`status.py findings_ledger` writes it from that `present`). A round that created such an item and died before telling, or could not read its plan, leaves both to the next round, which learns them only from that answer. 2026-12-24: 943 of the 1,054 items sent were made before, at 10 to a call. An item that only the tracker's daily cap still refuses is never given up: once its line is a day old the Status step writes an `agent-tracker-waiting` line that names it (one line a tick at most, an item in it once a day), and it counts as written anew from there. |
| Write down | `scripts/act.py` `file_tracker_item` | The item's ledger line, with the whole item, before anything reaches the tracker; the item into `tracker-create.json`. |
| Send | `scripts/tickets_tick.py create "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP"` (tick.yml "File the tracker items", right after Act) | Act's items and the plan's again, each key once, to `POST /v1/<kind>/create`, ten at a time; for Plane, which has no cap, Act's first. After 200 seconds nothing more is sent, nor once the job's end leaves less than the steps after it need (`agentlib/jobclock.py`: 150 s after this step, 20 s after the trackers' updates, counted from the job's start, `JOB_BEGAN`); the first ten always go: the rest waits for the next tick, with a warning that says which. The trackers' updates ("Tell the trackers what the ghosts did") are fitted the same way, so a round near its end leaves them for the next one and says so, rather than being cancelled with the steps after them. What became of each in `tracker-results.json`. Never a failed tick. The broker remembers for seven days, over a restart too, the items it made in Plane, and answers for them without asking Plane. |

Where created items go and for whom, in business.yml:

```yaml
tickets:
  plane:
    file_project: BROMI          # optional: where created items go (one of `projects`; default the first)
people:                          # optional: a GitHub login -> the person's display name in each tracker
  some-login:
    plane: Their Name            # the member's display name in Plane
    linear: their-name           # and in Linear
    role: coordinator            # optional, at most one: who takes a ticket an owner hands off from a card (docs/sessions.md, "Choices")
```

## One request, one ticket

A request is one ticket for as long as it lives. In the 17 days to 2026-12-17 one company's tracker took 3,249 new tickets and closed 1,085, and most of the new ones were the system's copies of its own. The rules are switches in business.yml `filing:` (`agentlib/filing.py`); each has a word that puts the old way back.

### Things that are not tickets

`filing.notes: keep` (the default; `file` is the old way). A ticket asks for something to change. What asks for nothing stays where it is shown already, which says so, and is not filed (`agentlib/nottickets.py`):

- **A line of a call's notes** about the system that nobody said and that asks for nothing: a highlight or an open question with no speaker. Also, at the home, another company's report whose title only says how things stand ("No decisions recorded", "Two earlier call records read"). Anything a person said in the call is still filed, a complaint too, and so is every action and automation ask. The line stays in the wrap-up.
- **A count of the reviewer's remarks** (the friction pass's `finding` pattern). It stays on the shift doctor's page. A step that stops tickets, and the owner's reverts, are still tickets. A ticket that is open for one already is still updated and closed as before.
- **A job's look to take once**: kind `ops` or `research`, no file named, about one changed line, and a title that says check, confirm, verify, find, name, record or decide. It stays in the job's digest.
- **The GitHub copy of a ticket** in the control repository, idle for a day: closed, and the ticket it is the copy of goes back to the lead ([lead.md](lead.md#the-pile)). Filing it made a second ticket beside the first.

A person's request is never read by these rules.

## The tracker's catalog

What a ticket's optional fields may name, per project. The broker adds it to every project of the items document (`POST /v1/<kind>/items`) and of a scheduled job's snapshot (`tracker-read`), as `catalog`:

| Key | What |
| --- | --- |
| `modules` | `[{name, status, start, target, about}]`, not the archived ones |
| `cycles` | `[{name, start, end, when}]`; `when` is `current` (today is in it), `next` (the first to start after today), `past` or `later` |
| `labels` | `[{name, about}]`: the project's labels and what each is for, without the system's own and without any ready label |
| `estimates` | the estimate scale's values in order (`["S", "M", "L", "XL"]`), or `[]`. Always `[]` for Plane: Plane 1.5.1's public API serves no estimates (the broker cannot learn a point's id), so the tick sends a ticket's `estimate` (S, M, L or XL) to Plane as the label `size:<size>` instead (below), and the broker answers an `estimate` field `unsupported`. Where the scale is `[]`, the tick holds a ticket's estimate to S, M, L, XL (`trackercatalog.flat`), so a ghost's and a scheduled job's size both reach that label; an item full of labels still takes it, as the one more the create route allows (`MAX_CREATE_LABELS`) |
| `refs` | the refs of up to 300 open items (`ACME-12`), for a parent or a blocker |

Names, dates and refs: no id leaves the broker. Plane serves it from its modules, cycles, labels, estimate points and work items. Linear serves it from the team's projects (as `modules`), cycles (a nameless cycle as `Cycle <number>`), labels (a label in a group as `<group>:<name>`, the way the items name them), its estimate scale (exponential, Fibonacci or linear, with zero and the extended points as the team set them; a T-shirt team has `[]`, because Linear does not publish the numbers its sizes are stored as) and its open issues. Both are cached for 5 minutes; when Plane does not answer for it, `catalog` is null and the items are served all the same. The tick (`agentlib/trackercatalog.py`) shapes it strictly, adds the ghost roster (callsigns and roles) and holds each ticket to it with `ticketshape.apply_catalog`; a scheduled job's model reads it in `_tracker.json`.

**GitHub.** A ticket filed as an issue (a business without a tracker, or a ghost ticket that starts by itself) is held to its repository instead (`agentlib/githubcatalog.py`): its labels (never the engine's own, a `*ready` or a `from:` one), its open milestones' titles as `modules`, `current` and `next` where open milestones with due dates make them (current: the one due first, today or later; next: the one after), no estimate scale and no refs. The issue gets the ticket's labels the repository has (by the repository's spelling) and a milestone: the one titled as the ticket's module, else the current or next one. Nothing is made.

## The ticket shape

One shape for every ticket a model of the system writes: a ghost's `tickets.json`, a reviewer's out-of-scope findings, and the tickets the roadmap planner and the schedules file. One checker, `scripts/agentlib/ticketshape.py`, which every one of them imports; this table is the same as its docstring.

| Field | Type | Required | Limits |
| --- | --- | --- | --- |
| `title` | one line of text | yes | 8 to 120 characters |
| `why` | text | yes | 1 to 1000: what is wrong and why it matters |
| `acceptance` | text | yes | 1 to 500: one check that says it is done ("Done when") |
| `kind` | word | yes | `[a-z][a-z0-9-]{0,30}`: `fix`, `test`, `docs`, `chore`, `ci-fix`, `follow-up`, `research`, ... |
| `repo` | repository name | yes | the repository it belongs in (a reviewer's finding carries none: it is for the one under review) |
| `size` | whole number | yes | 1 to 100000 expected changed lines |
| `evidence` | list of citations | yes | 1 to 5, each `path:line` or `path:line-line`, an `https://` URL, `<repo>#<n>`, or a tracker ref `ABC-12` (one string is a list of one) |
| `paths` | list of globs | no | at most 20 repository paths or globs the change would touch (what a self-start is held to) |
| `goal` | goal id | no | `G<n>` or `O<n>`, an id this repository's goals.md has |
| `module` | name | no | at most 80 characters; a module the tracker has |
| `labels` | list of names | no | at most 6, each at most 50 characters; labels the tracker has |
| `estimate` | one of | no | `S`, `M`, `L`, `XL` (the tracker's scale) |
| `parent` | ref | no | `ABC-12` or `<repo>#<n>`: the item this is a sub-item of |
| `blocked_by` | list of refs | no | at most 5, each `ABC-12` or `<repo>#<n>` |
| `due` | date | no | `YYYY-MM-DD` |
| `cycle` | one of | no | `current`, `next` |
| `assignee` | word | no | a ghost's callsign, a role, or `ghosts` (any ghost): a suggestion, never a start |
| `what` | text | to file | 20 to 600: what this is, in everyday words ([ticket-style.md](ticket-style.md)) |
| `if_accepted` | text | to file | 20 to 600: what happens if a person says yes |
| `if_declined` | text | to file | 20 to 600: what happens, or stays, if they say no |
| `risk` | text | to file | 10 to 400: size and risk in everyday words |
| `risk_level` | one of | no | `low`, `medium`, `high`: the risk at a glance, for a screen's badge |
| `priority` | one of | no | a suggestion, only with `priority_why`: `low` or `medium` (`high` and `urgent` count as `medium`); it becomes the label `suggested:<priority>`, never the tracker's own priority ([lead.md](lead.md#which-ticket-is-next)) |
| `priority_why` | one line | no | 10 to 200 characters: the fact that makes it so |
| `question` | one line | no | 10 to 200: the one decision, for a decision only the owner makes |
| `options` | list | no | 2 to 3 of `{"choice", "leads_to"}` |
| `recommendation` | text | no | 1 to 300: what we recommend, and why |
| `start` | text | no | 1 to 1500: where whoever does the work should start |
| `not_in_scope` | text | no | 1 to 500: what this does not do |

`why` is the person-facing "Why it matters". "Who raised it" is never a model's: the tick writes it from its own data. The four fields marked *to file* are the ones a person needs to decide: a ticket without them is not refused by the shape (old producers keep working), but it falls short of the standard ([ticket-style.md](ticket-style.md#what-the-engine-checks)), and the tick's notes say so.

**How a ticket reads.** Code lays it out from the fields, so no ghost or model writes layout (`agentlib/ticketstyle.py` `document`): the person-facing sections under their headings (a decision's question, options and recommendation first; then What this is, Why it matters, If you accept, If you decline, Size and risk, Who raised it), then "Details for whoever does the work" (files, evidence, Done when, starting point, not in scope, kind and size, the optional fields), then one line `For the system: key ...`. A GitHub issue gets it as Markdown (the key under a rule: the system's issues carry no HTML). A tracker gets it as a document the broker renders in its own markup, every text escaped once and the key line written by the broker itself (`doc` on the create route, sent only to a broker whose items document says `"renders": ["doc"]`), and as plain lines for an older broker. The session, the run and the depth are in the Ghost tickets ledger, never in the text.

A missing or malformed required field refuses the ticket; a malformed optional field is left out with a note (the job summary, the tick's), so one bad extra does not lose a good ticket. The tick then holds the optional fields to the tracker's real catalog (its modules, labels, estimate scale, open items' refs, the ghost roster): a value it does not have is dropped with a note, never invented or corrected (`ticketshape.apply_catalog`). Without a tracker, the tracker-only fields (`module`, `labels`, `estimate`, `parent`, `blocked_by`, `cycle`) are dropped the same way.

## Tickets from the ghosts

A ghost that notices something outside its own ticket (a bug, a missing test, tech debt, a follow-up its change makes necessary) files it, so it is not lost. The guards are on starting, scope and review, not on creating. No model files anything itself or holds a tracker or GitHub credential for it; the code is `scripts/agentlib/ghosttickets.py`.

| Step | Where | What |
| --- | --- | --- |
| Propose | the agent job (work.yml, new work and fix runs) | The author may write `tickets.json` beside its other output files: a JSON list of at most 3 tickets in [the ticket shape](#the-ticket-shape). |
| Check | the verify job | The shape, deterministically (`ticketshape.check`, with this repository's goals.md for `goal`). An item of another shape is left out and the job summary says why, and so is an optional field of another shape; a string shaped like a credential in any of them refuses the commits, as one in the pull request text does. |
| Review | the review job, and the second reviewer | The items are shown to the reviewer in a data block of their own, PROPOSED TICKETS, numbered. They do not count for or against the verdict. A reviewer may strike any (`"strike_tickets": [numbers]`, an optional eighth key of its answer); one that steers anyone is a reason to request changes. |
| Write down | the finish job | When the change was published: the items no reviewer struck, in one line of the `Reviews` ledger here (`<!-- agent-ghost-tickets repo=... issue=... pr=... run=... source=author -->` and the items as escaped JSON). The pull request's receipt lists them under "Proposed as tickets". When the reviewers turned the change down, only a CI workflow change (below) is written down. It files nothing. |
| Reviewers' findings | the review job, the second reviewer, and review.yml's report | A reviewer may also name problems that are real but out of scope for the change under review (`"out_of_scope"`, another optional key of its answer: at most 2, each `{"title", "why", "kind", "acceptance", "size", "evidence"}`, for the repository under review), so they become tickets rather than being lost. They never count for or against the change. Written down the same way, `source=gate` or `source=second`, whatever the verdict (a rejected change's reviewer still saw them), but never from an answer that did not count as an answer (`unavailable`). In review.yml the gate's findings travel to the report job as a job output when the second reviewer is asked. |
| Decide and file | the tick (`agentlib/planner.py` `handle_ghost_tickets`, `scripts/act.py` `file_ghost_ticket`) | For each item of a line whose run checks out (work.yml for exactly that repository and issue; for a reviewer's findings also review.yml for exactly that repository and pull request; on the default branch, alive when the line was written) and whose key (`ghost/<run>/<source>/<n>`) is not decided yet: its line in the `Ghost tickets <yyyy-mm>` ledger, and the ticket. |

**A CI workflow change.** Agents may never change `.github/workflows/` (the checks refuse any commit that touches it), so when the work needs a workflow edit (a step CI must run, a spec CI must pick up), the brief tells the ghost to say it in the pull request text and to propose it as a ticket: `kind` `ci-fix`, `paths` naming the workflow files. A ticket every one of whose declared paths is under `.github/workflows/` (`ghosttickets.workflow_change`) is the one kind the finish job writes down even when the reviewers turned the change down (`final` rejected; never when the reviewer could not answer or the checks refused first, and never one a reviewer struck): it is often the very thing the reviewer asked for, and the next attempt cannot do it either. The receipt (the pull request's, or the run record's on the issue when nothing was published) lists it with a note that it is for a person. It is always a proposal: any declared `.github/` path is asked about, in code, and one without paths is proposed too. Once the tick files it as a GitHub issue in the same repository, it comments on the pull request it came from (on the issue, when nothing was published) with the new issue's number. Rounds or attempts that propose the same edit again are caught by the duplicate rule. With fix rounds ([how-it-works.md](how-it-works.md#fix-rounds)) it is written down once, by the attempt's last round: a round that goes on carries it in the author's files.

**Where it goes.** In the company's tracker when business.yml names one (the first, in its `file_project`), as an item the tick creates exactly once by its key ([Creating items](#creating-items)): labelled `agent-filed`, linked to the pull request it came from. With Plane's `proposals: intake`, into that project's intake instead, pending a member's decision, filed as the ghost that proposed it ([plane.md](plane.md#ghosts-in-plane)); a pending intake item's title counts for the duplicate check like an open item's. Otherwise a GitHub issue in the item's repository, filed as the bot, labelled `agent-filed` and `from:<repo>#<issue>` (the work it came from), never the start label: it waits in the Proposed lane for a person's `agent-ready`. Never a GitHub issue in a public repository (rule `repo-public`): the text was written in a private run.

**Whose it is** (with policy.yml's `triage:`; [lead.md](lead.md#triage)). A kind that needs a person (`always_ask`) needs a yes of the lead's when `triage.roles.coordinator.kinds` names it (a release, a major dependency upgrade, a migration, ops work), and is otherwise the owner's; no ghost ever decides one. A proposal gets one lane, by code: **queued** (held only by the switch or a cap, and it would start with them lifted) and **a kind that needs a yes** are ordinary items, not the intake, labelled `queued` or `for:coordinator`, which the next tick reads and moves on ([lead.md](lead.md#nothing-waits-on-a-session)); **the owner's** waits in the intake assigned to him, labelled `needs-owner`, the question first; **the lead's** is an ordinary item labelled `for:lead`, which the lead accepts (the label comes off, it stays in the backlog) or declines (Cancelled), with a reason, as its own account ([lead.md](lead.md#the-leads-lane)). Each item's first section says whose it is. A GitHub issue (no tracker) carries the same label. Without the block, every proposal goes where it always did. A proposal's lane is checked again while it waits, and one filed before triage is moved out of the owner's intake when it isn't his ([lead.md](lead.md#a-lane-checked-again)).

**Who filed it.** The item says it under "Who raised it", from the tick's own data, never from anything the run said about itself: the ghost on the session (its callsign and role), or for a reviewer's finding the ghost in that reviewer's seat, and the work it came from (the repository and issue, the pull request); the details carry the kind, the evidence, what it may touch and its expected size, and the last line the key. The Ghost tickets ledger line keeps the rest (the session's id, the run, the depth), without the text.

**Not filed** (a `never` line, so the key is not decided again): a repository agents do not work on (`repo-not-in-scope`); a public one without a tracker (`repo-public`); a title that agrees with an open issue's in that repository, or with a ticket the ghosts filed there in the last 30 days (`duplicate`, by the lead's title rule: at least half of all the words either title has are in both, or one's words are all in the other's). No ticket is refused for a count: past `ghost_filed.per_day` in 24 hours it waits for a tick with room, and past `ghost_filed.per_origin` from the same work it is a proposal ([lead.md](lead.md#the-limits-on-self-starts)). At most 6 are decided per tick; the rest wait. A run's line is taken up for 14 days.

**Exactly once.** For the tracker, the Tracker ledger line comes first and a key there is never decided again. For a GitHub issue, the issue comes first, carrying a line `Key: ghost/...`; a tick that dies before writing the Ghost tickets line is followed by one that finds the bot's open issue with that line and writes it down instead of filing another.

**Depth.** A ticket filed from work on a ticket the ghosts filed has its origin's depth plus one; one filed from any other work has depth 1. The ledger keeps it.

**Starting by itself.** A ghost's ticket is a proposal unless policy.yml says otherwise ([lead.md](lead.md#policyyml)): provenance `ghost_filed` in `start_alone.provenance` (Bromigos lists it), and then it is decided like a ticket of the lead's, by every line of the file: a kind in `start_alone.kinds` (or a ghost's `follow-up` of at most `ghost_filed.follow_up_lines`), concrete declared `paths` with nothing high-risk, under `.github/`, CODEOWNERS, a licence or SQL, a size within `max_changed_lines`, a repository that runs checks and is not in `start_alone.exclude_repos` (a private one, or a public one where `start_alone.public_repos` is on, under the guards in [lead.md](lead.md#public-repositories)), `LEAD_AUTOSTART` on, `limits.open_at_once` and `per_repo_at_once` over the lead's and the ghosts' open starts. The runaway guards are code, not prompt: past a chain `ghost_filed.max_depth` deep (2) the lead decides, `limits.open_at_once` and the merge-share guard bound how many are open ([lead.md](lead.md#the-limits-on-self-starts)), a business may set `ghost_filed.starts_per_day` too, and never a kind in `always_ask` (but a small ghost `follow-up`) or `never`. A start is always a GitHub issue, whatever tracker the business has (the work happens there): the issue as the bot with `agent-filed` and `from:<origin>`, then its `start` line in the Ghost tickets ledger, then `agent-ready`, last. The bot's label counts only with that line, and the work run is held to the line's paths and size as a ticket of the lead's is (`lead_scope`). A tick that died between the line and the label is followed, within the hour, by one that puts the label on if nobody touched it since. Everything else is filed as a proposal, as above.

**A scheduled job's tickets** take the same path with provenance `schedule_filed` and caps of their own ([schedules.md](schedules.md#starting-a-schedules-tickets)).

**An alert's tickets** take the same path too ([events.md](events.md#subscribers)): the broker's event bus files one per incident, in fixed words from the alert's allowlisted facts, in the repository the source's `facts.repo` map names. The tick writes it down as a request line of its own (source `event`, origin the control repository, `planner.handle_event_tickets`, Act's `event_tickets_line`, at most 3 a tick) and decides it next tick as a ghost's: provenance `ghost_filed`, the ghosts' daily cap counted apart, no per-origin cap (every alert has the same origin; the broker's one-per-incident and hourly and daily caps hold instead), never a start in a public repository. One marked `start: false` (an investigation of a money alert) is filed as `ops` and always asks. When its incident closes, a ticket filed as an issue and never started is closed with a comment, and one that was started is noted (`event_ticket_close`); what became of each goes back to the broker, which records it in the session store beside the alert.

**The size check's parts** take the same path too ([how-it-works.md](how-it-works.md#the-size-check)). A ticket the check split before its first start, or narrowed after its reviews, is cut into 2 to 4 tickets (1 to 4 for a narrowing), each in the ticket shape and the ticket standard: the model writes the title, what it is, why it matters, its "Done when", its size and paths; the system writes the rest ("If you accept", "If you decline", "Size and risk", "Who raised it": "The size check split app#12, which was too wide for one attempt."), and in the details where it starts ("Part 2 of 3 of app#12 ... Start it after part 1 has landed"), what it leaves to the other parts, and for a narrowing what the reviewer objected to ("Do not repeat ..."). The tick writes them in one request line in the Reviews ledger, `source=split` (key `ghost/<tick run>/split/<n>`), right after the decision's line in the Split ledger; the line counts only from a `tick.yml` run that checks out, for a ticket whose Split line counts. From there each is decided like a ghost's ticket, by policy.yml and its lane, with provenance `ghost_filed` and caps of their own (`split.starts_per_day` starts in 24 hours; at most twice `split.max_children` from one ticket). A part is never refused as a duplicate of the ticket it was cut from, or of another part of it. A part that comes after another waits, before its first start, until that one's issue is closed. The ticket they came from closes when all of them are done.

**Held proposals: the switch and the caps delay, they don't demote.** A ghost's or a scheduled job's ticket that would have started is written down as `propose` with the rule that held it back, and filed as a proposal (in the tracker, or a GitHub issue in a private repository). The rules that hold one back are the switch (`autostart-off`) and the rate caps: `ghost.starts_per_day`, `schedule.starts_per_day`, `limit.open_at_once`, `limit.per_repo_at_once`.

While the switch is on, the tick decides each such line again every tick, oldest first (request lines of the last 14 days), by every rule and cap as if it were new: the kind, paths, size, checks, the public guards, the daily start caps, open-at-once, at most 6 a tick together with the new ones.

First, a stale check. If a declared path changed on the default branch after the proposal was written, its gap may already be closed: it becomes `never, rule=stale`, with a note. A path that doesn't exist yet doesn't count, since a docs item may add a file.

Then the decision:
- **Start.** It files its GitHub issue and writes a `start` line, with rule `switch-on.<rule>` (held by the switch) or `queued.<rule>` (held by a cap). The ledger takes that line, or the `stale` one, in place of the held line. This is the one exception to "the first line for a key counts".
- **Held by a cap again.** It waits for the next window.
- **Anything else.** A real reason now: it stays a proposal, said in the plan's notes.

A proposal for any other reason is never decided again. The proposal the tracker got stays there and is told: for two days the tick sends it one comment, "Started by the system: <issue>", with the issue's link, and moves it to its project's started state. The update finds the item by the key it was created with (`item: key:<key>` in `/v1/plane/updates`): Plane's external id (Plane 1.5.1 answers that lookup with the one item, or 404), else, for an item filed before external ids, the key's footer in its description (`Key: ...` or `For the system: key ...`, however the rest was rewritten), which gives the item its external id. The broker and Plane keep the comment once. An update whose item cannot be found is reported once (the tick's warning) and then dropped: the broker answers `dropped` without asking Plane, lists it in the items document as `unlandable`, and the tick stops sending it and shows a standing warning in the status feed for seven days.

**Already done.** A ticket can turn out to need no change: a docs gap someone closed meanwhile, or a fix that landed. The author then commits nothing and writes `OUT/done-already.md`: why, and the exact places on the default branch that already do what the issue asks, as `path:line` or `path:first-last` (at most six).

1. The verify job checks every cited file exists on the default branch and the lines are within it. Otherwise the claim is refused like failed checks, and the next attempt gets the reason.
2. The gate reviewer gets the claim as it gets a change: the cited lines, unchanged, stand in for the diff, and it approves only if they meet the issue's "Done when". The verdict is recorded in the Reviews ledger.
3. On an approval, the finish job comments "Already done", with the evidence, labels the issue `already-done`, takes the start label off and closes it as completed. A ticket whose last close an owner undid stays open instead: the reviewer read the claim, not why they opened it again, so the ticket stops with the evidence as its reason and goes to the lead (as does one where GitHub can't say who opened it again). A closed issue holds no open-at-once or per-repo slot.
4. On a rejection, the reviewer's reasons go to the next attempt, as with a rejected change.

`no-pr.md` stays for "I ran out of road", and still ends stuck for a person.

**Who filed it, everywhere.** The issue or item's text, the Ghost tickets ledger line, and the session store: a `ticket.filed` event (metadata only: the ghost, its role, the seat, the kind, the depth, the outcome and rule, where it went) on the session it was filed from, so the Command Center can say "FANDROID filed 2 follow-ups". The pull request's receipt lists the author's under "Proposed as tickets".

## From ghost on a desktop

People's own ghost, the coding agent in their terminal, files tickets too: its Lead's `ticket` tool and `ghost ticket "<title>"` write a ticket in [the ticket shape](#the-ticket-shape) and send it to a ticket service (ghost's docs/tickets.md, protocol `ghost-shift.tickets/1`). For our companies that service is the account broker's ghost tickets port ([security.md](security.md#the-ghost-tickets-port), code `broker/desktoptickets.py`):

- **A key per person.** `secret/fleet/ghost-tickets/<business>/<member>`, field `token`, where `<member>` is the person's Plane display name. They put it in their keyring once: `ghost tickets setup --url <the lab's address for it> --companies <map> --key-stdin`.
- **Where it goes.** ghost picks the company and project from the folder's git remote and the company map ([below](#the-company-map-for-ghost), generated from `business.yml`), and asks once when it could be several; the broker files the item in that project, keyed by ghost's key, labelled `agent-filed`, with a line saying who filed it.
- **Ready only when asked, and only for a member.** With `--ready` (or the tool's `ready`), the broker puts the ready label on for a key whose name is a member of the workspace, and the tick reads that label as the member's: it starts work exactly as if they had put it on in Plane. Any other key files the ticket without the label and says so.
- **Configuration.** The broker's `BROKER_GHOST_TICKETS_CONFIG` names the businesses that take them, their ready label and, optionally, the projects open to them (`broker/ghost-tickets.example.json`).

## The company map for ghost

People's own ghost, the coding agent in their terminal, files the tickets it
finds into the company's tracker through the account broker (ghost's
`ghost tickets`; the broker's ghost tickets port, docs/security.md). Which
company and project a folder's tickets go to is read from a **company map**,
`ghost-companies.json` at the top of this repository. ghost's tickets package
defines the shape: `{"schema": 1, "companies": [...]}`.

- **Who makes it:** `scripts/ghost_companies.py` makes it from business.yml,
  so it never drifts from what the system itself does. `--check` says whether
  the file is current, and `tests/test_this_business.py` fails when it isn't.
- **What's in it:** one company, with its id set to the business's name in
  lower case (the name the broker's port knows it by). Its `orgs` is
  business.yml's `org`, and its `exclude_repos` is business.yml's
  `exclude_repos`. Its projects are `tickets.plane.projects`, the one where
  the system creates items first, each with its `default_repo`. Its
  `people` maps each GitHub login in business.yml's `people` to their Plane
  display name, so a person's desktop finds their own name, and with it their
  own key.
- **What's not in it:** no host names, no keys and nothing of the lab.
- **Where it lives:** it's a business file, so a take never copies it to
  another business. A business without a Plane has no map.

`bromigos ghost setup` fetches the map with the person's own GitHub login and
points ghost.json's `tickets.companies` at it.

## On every screen

What the tracker holds reaches the session store as metadata, every tick, for the Command Center, the calendar, the crew and VECTOR: `POST /v1/plane/index` at the broker, by the tick's identity, never a description or a comment ([sessions.md](sessions.md#the-tracker)). Linear's index comes with the tracker hub.

## The internal ghost workspace

Whatever the people's tracker, the business also has an internal ghost workspace in the lab's Plane: there its ghosts are assigned and file proposals, and a ticket a ghost works on gets a linked internal item, copied one way under the business's privacy rule ([hub.md](hub.md)).

## Provisioning it with bromigOS

`bromigos business` describes a company in one manifest (`bromigos.business/v1`), with a `tickets` section of the same keys as here, and renders this repository's `business.yml` from it. `bromigos business provision tickets` renders what the lab needs for a Plane company (the workspace, the projects, the `ghost-ready` and `repo:*` labels) as values for the lab's GitOps repository, never applying anything to a cluster itself. See bromigOS's docs, "Business: tickets and provisioning".
