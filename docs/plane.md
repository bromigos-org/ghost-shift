# Plane: hand a work item to a ghost

The company tracks its work in Plane (self-hosted, in the lab). A founder can hand a Plane work item to the ghosts, the company's agents, without opening GitHub: put the label `ghost-ready` on it. Within a tick a ghost picks it up, and the item hears back what happened: a pull request, a merge, or something only a person can decide. Everything that guards any other start still applies.

For a short guide for people (assign, what you will see, messages, proposals in the intake), see [working-with-ghosts.md](working-with-ghosts.md). Plane is one of the company's possible ticket sources; Linear is the other, with the same guarantees ([tickets.md](tickets.md), [linear.md](linear.md)). This page is what it does, the setting in business.yml, how a ready item becomes an issue, what flows back, why an item is refused, and how to test it. What the broker does with the Plane token, and what each party can and cannot cause, is in [security.md](security.md#planes-routes).

**What became of each ready item.** The tick's Ready line ends with one line on them: "Plane ready items: 4 filed; 3 has an open issue already; 2 refused: repo-public; 1 repository settled by the lead; ...". An item that names no repository has it settled by the lead first (the item's words, the code, projects.yml `words`); only when nothing settles it is it refused with the question.

## In Plane

1. Write the work item so that someone with no context could do it and tell when it is done (the same advice as for an issue: the description is the task).
2. Say where it goes: a label `repo:<name>` (one; `repo:app` means `bromigos-org/app`), unless the project has a `default_repo` in business.yml.
3. Put the label `ghost-ready` on it, or assign it to a ghost ([Ghosts in Plane](#ghosts-in-plane)). Only a workspace member or admin can; a guest's label or assignment is refused.

   A label a bot account put on (the shared `ghosts` account a session files with, or the engine's own) hands nothing over by itself. Such an item stays in the backlog the lead grooms, and the lead promotes it like any other once it is decision-ready, under grooming's caps. The Ready line counts it as "made ready by a bot (the lead grooms it instead)".

What you will see on the item, each as a comment from the account whose token the lab holds:

| When | Comment | State |
| --- | --- | --- |
| The tick filed it | "FANDROID picked this up: it works on it as bromigos-org/app#12 on GitHub ...", with a link to the issue; the item is assigned to that ghost | the project's first *started* state (In Progress) |
| A pull request is open | "The ghost opened a pull request ...", what it delivered (from the receipt), and a link | unchanged (or the state named for `review`) |
| It merged | "Done: the ghost's pull request ... was merged ...", what it delivered, and a link | the first *completed* state (Done) |
| The ghost stopped (`agent-blocked`) or the system gave up (`agent-stuck`) | "The ghost stopped on ..., and it needs a person: <the reason>"; the item is assigned back to whoever handed it over | unchanged |
| The issue was closed without a merge | "... was closed on GitHub without a merge ..."; assigned back the same way | unchanged |
| It was refused | "No ghost takes this: <why>" | unchanged |

A state you change by hand stays: the tick sets a state only together with a comment it has not made before.

The GitHub issue is where the work happens from then on. The task is the item's title and description as they were when the issue was filed; later edits in Plane do not reach it. To change the task, close the issue on GitHub, edit the item, and take `ghost-ready` off and put it back on (or assign it to a ghost again). To stop a ghost: remove `agent-ready` from the issue and close any pull request, as for any issue.

## Ghosts in Plane

Every ghost of the roster has its own Plane account (a bot user the lab provisions: the callsign as its name, the portrait as its face; the lab's docs/plane.md, "Ghost accounts"), and so does `ghosts`, the shared "any ghost" account. business.yml lists them, by roster id, under `tickets.plane.ghosts`.

**Assigning is handing over.** Assigning an item to a ghost's account counts like the ready label, when a workspace member or admin does it:

| Assigned to | What happens |
| --- | --- |
| `ghosts`, the shared account | A ghost takes it; the wheel picks which ([ghosts.md](ghosts.md#who-gets-which-ghost)) |
| A named ghost whose role writes code (ghosts.yml `work_roles`: `coder`, `tester`, `ci_doctor` by default, and any role the lead's task kinds map to) | That ghost runs it: its face on the session and the item, from the first run to the merge |
| VECTOR, or a ghost of another role (a scout, a judge, a planner...) | Never a coding start. The tick does not even ask for such items; a note in the plan's summary at most |

The label and an assignment together: the label hands it over, and a person's assignment to a named ghost names the ghost. Who assigned it comes from Plane's activity log, the way who put the label on does: a guest's assignment is refused with a comment (`assigned-by-guest`); a bot's (any account at the lab's bot address, `@bots.invalid`: a ghost's own, the shared one, the engine's own reassignments) or an integration's never counts and is not said on the item, so one ghost cannot start another by assigning. While Plane has not written the activity yet, the item waits a tick. An assignment counts only when Plane's activity log records someone adding the ghost's account: a project's default assignee (Plane puts it on every new item, with no such entry) hands nothing over, and the broker reads the assigned-only items most recently changed first, so old default-assigned items never crowd out a real hand-over. An item on a ghost's account that a bot just edited (a title, a description, a state: the change Plane's log already shows is a bot's, not an assignment) is not listed at all; one changed a moment ago with nothing in the log yet is listed with `waiting: true`, and the tick's line counts it apart: "1 ready Plane item(s) handed over, 2 waiting for Plane's activity log".

**The assignee follows the work.** When the tick files the item it puts a ghost on it (the one named, else the wheel's) and writes it into the ledger line; the work wears that ghost, and the "picked this up" comment assigns the item to that ghost's account (the shared one when the ghost has none). The ghost's account replaces the item's bot assignees; people assigned stay. When the ghost stops or the system gives up, and when the issue is closed without a merge, the item is assigned back to whoever handed it over (the ledger line keeps their Plane id), with the reason in the comment. A merge keeps the ghost and moves the item to Done. An assignee is changed only together with a comment the item has not had, like a state, so an assignee someone changes by hand stays.

**Before the lab has the broker image.** A broker from before this answers no `assignment`: the tick asks it again with the ready label only (the label keeps working), sends it no assignee, and files proposals as items. Assignment starts working on the first tick after the lab pins an image with it.

**Each ghost writes as itself.** The ghost on an item writes its updates (picked up, the pull request, the merge, needs a person, closed) with its own Plane token, so they show under its name and face; a ghost's proposal is filed by the ghost that made it. Which ghost comes from the tick's own ledgers (the item's ledger line, else the session's first start line), never from anything a run wrote. The broker reads one token file per ghost, `<plane dir>/<business>/ghosts/<roster id>`, which the lab's secret store derives from one seed the broker never sees; without a ghost's file, or when Plane refuses it (the shift doctor sees `plane_ghosts` refused), the shared `ghosts` token writes. Refusals and waits are the shared account's.

**Proposals into the intake.** With `proposals: intake`, a ticket a ghost proposes from its work ([tickets.md](tickets.md#tickets-from-the-ghosts)) waits in `file_project`'s intake for a member to accept, decline or snooze, filed as that ghost's own account when the broker has its token, else as the shared one. The tick's duplicate check reads the pending intake items' names as well as the open items. A proposal's identity is its key, never its title or text: Plane's intake form takes no external id, so the broker gives the new work item `external_source` `ghosts` and `external_id` = the key right after making it, and asks Plane for that id before filing. A proposal a person renamed or rewrote (key line and all) is still the same item: the tick's next send of its key is `present`, files nothing and leaves its text alone. A proposal filed before this has no external id; the broker finds it by its key in the description (`Key: ghost/...`, or `For the system: key ghost/...`) and gives it the external id then. The result's `key_set` says `ok`, or `failed_<status>` when Plane refused the id (the key line still finds it). With policy.yml's `triage:` ([lead.md](lead.md#triage)) only the owner's proposals go to the intake: the broker gives the item its lane's label (`needs-owner`, made when missing) and him as assignee, as the shared account, and nothing else (`labels` and `assignee` in the result: `ok`, `unknown` or `failed`). Queued, the coordinator's and the lead's are ordinary items, labelled `queued`, `for:coordinator` or `for:lead`. An update may carry `lane` (`none` or `needs-owner`): with a new comment only, the item's triage label is replaced by that one or taken off, its other labels kept (`lane` in the result: `ok`, `unchanged` or `failed_<n>`); that is how the lead's decisions land. `queued`, `for:lead` or `for:coordinator` on an item still pending in the intake moves it out ([lead.md](lead.md#a-lane-checked-again)). First in place: the comment and the lane label, then the intake's own accept, read back (`intake: accepted`, `from` and `ref` the same number); only a project admin's accept is kept by Plane. When Plane doesn't take it (`in_place: not_taken`), it becomes an ordinary item under the same key, with the intake copy's name and text and the comment, plus "This was <old number> in the intake." The copy is then, by the update's `intake_copy` (from `moved_from_intake`):
- `keep` (the default): labelled `moved`, with a comment naming the new item (`intake: kept`);
- `remove`: removed by its creator (`intake: removed`), or kept when Plane refuses (`intake: kept_<status>`).

The result carries both numbers, `from` and `ref`. Plane 1.5.1 lets only a project admin make a label: with a member's account, the triage labels (`queued`, `for:lead`, `for:coordinator`, `needs-owner`, `moved`) must exist in the project beforehand. Bromigos's account is BROMI's admin and makes them itself. With `intake: true` the items document also lists, per project, `intake_refs` (the system's keys pending there, with their numbers) and `moved` (the moves of the last two days: key, from, to). The broker's items document says `triage: true`; the tick files by lane only through a broker that does. The title comparison is only the planner's duplicate check between proposals of different keys.

## business.yml

```yaml
tickets:
  plane:
    workspace: bromigos               # the workspace's slug; the broker acts in this one only
    url: https://<plane host>         # optional: Plane's web address, for links (https://host, no path); without it, the broker's `web`
    ready_label: ghost-ready          # optional; the default
    open_at_once: 4                   # optional: items from Plane ready and unstarted at once (1 to 50)
    per_tick: 2                       # optional: issues filed per tick (1 to 10)
    ghosts:                           # optional: each ghost's own account, by roster id, and `ghosts` (the shared one): its address in Plane
      ghosts: bot_ghosts_bromigos@bots.invalid
      fandroid: bot_ghost_fandroid_bromigos@bots.invalid
    proposals: items                  # optional: where a ghost's proposal goes, `items` (the default) or `intake`
    moved_from_intake: keep           # optional: a proposal triage moves out of the intake keeps its intake copy, naming the new item (`keep`), or its creator removes it (`remove`)
    projects:                         # 1 to 10, by Plane's identifier
      BROMIGOS:
        default_repo: ""              # optional: where an item without a `repo:` label goes ("" = nowhere)
        states:                       # optional, per event: a state's name, group:<group>, or "" (no change)
          working: group:started
          review: ""
          done: group:completed       # no longer sent for a merge (below, "Shipping"); kept so that a file naming it reads
          needs: ""
          closed: ""
          shipping: ""                # merged, not live yet: "" keeps the item where its pull request put it; never a completed state
          live: group:completed       # live, and its Done when holds (or cannot be checked): Done, or `Live`
```

`ghosts` is checked when business.yml is read: every id must be a ghost of ghosts/public-index.json, and no address may be two ghosts'. Without it only the ready label hands work over. Without `tickets` nothing about Plane happens anywhere: no step asks the broker, the planner neither files nor follows anything, and no label or ledger is touched. It needs `accounts.source: broker` (the token is with the broker); with `github-secrets` the block is read by nothing. Unknown keys are errors.

## The path of one item

```
founder labels the item ghost-ready in Plane
tick (every 10 min):  Fetch the ready tracker items ──POST /v1/plane/items (identity token)──► broker ──X-Api-Key──► Plane API
                      Plan: each item is filed, refused, or waits (below)
                      Act:  1. the issue, as the bot, agent-filed + agent-plane, no start label
                            2. the line in this month's Plane ledger here
                            3. agent-ready
                      Tell the trackers what the ghosts did ──POST /v1/plane/updates──► broker ──► Plane: comment, link, state
next tick:            the bot's agent-ready counts (the Plane line says so) ──► work.yml, as for any start
later ticks:          where the issue stands (pull request, merge, needs a person, closed) ──► one comment each on the item
```

### Fetch

`scripts/tickets_tick.py fetch` (step "Fetch the ready tracker items"), before any GitHub token is minted, asks the broker for the ready items of the projects in business.yml: those that carry the ready label or are assigned to a ghost account that may start work (the shared one and each ghost that writes code), and are not done or cancelled, at most 200 per tick (every ready item; 25 until 2026-12-02), an unchanged one from the broker's memory: the ones not started yet (Backlog, Todo, Triage) first, then the rest, each oldest first. The tick moves an item it filed to In Progress, so without that order the 25 oldest places went to items already filed and every newer ready item waited behind them (2 Dec 2026: 134 ready, the 25 oldest all filed, nothing taken for seven hours). Of the items assigned to the shared ghosts account without the label, the 25 most recently changed are checked for who assigned them; the rest are counted in `unchecked`, never as ready ones: the shared account is a project's default assignee, so most new items carry it without anyone's hand-over (the tick once said "34 more ready item(s)" for these while none was ready). With `proposals: intake` it also asks for the names of the projects' pending intake items. With policy.yml `groom` on it also asks for the backlog (`backlog: true`): every other open item's state, labels, assignees and priority (up to 1500 a project, `MAX_PLANE_BACKLOG`; 400 until 2 Dec 2026, when the newest half of BROMI's open items was never looked at); the text and writers of 20 items that wait for nobody (or are marked as builders' work) (urgent and high first, the rest in turn, from an `offset` that moves on each tick); and, for items In Progress and quiet for three days, when the system last asked about them and whether a person answered. It also lists, from the same listing, the lead's parts that are finished or cancelled (`parts_closed`: each item the system made whose key starts with `parts/`, with its parent's number, its key, `completed` or `cancelled` and when it changed, newest first, at most 200 a project), so the tick can close an item the lead split once every part it filed is Done. The lead's grooming decides from it ([lead.md](lead.md#grooming-the-backlog)); an update may then carry `repo`, the `repo:<name>` label added to an item that has none. With policy.yml `keep` on it also asks for the owner's cards (`keep: true`): his open items (`needs-owner`, in no other lane) and pending intake proposals, the text of 8 of them a tick in turn, and the items finished or cancelled in the last 30 days; the card keeper decides from it ([lead.md](lead.md#keeping-the-cards-true)). A broker from before `keep` refuses the request (400), and the tick asks again with the projects and the ready label only: the broker's image goes out first. The step holds no GitHub token and never sees the Plane token. A broker without Plane (older image, or no token for the business) is one warning per tick and nothing else.

### Plan

`agentlib/planner.py` `handle_tickets` decides each item (the same code decides Linear's issues):

- **Its issue is open**: left alone. A ghost has it; it is followed back (below).
- **Its issue was closed**: left alone, unless the label was put on again after the issue closed; then it is filed afresh.
- **Who made it ready cannot be told yet** (Plane writes its activity log from a queue, a moment later): waits for the next tick. Nothing is said.
- **Refused**, with a comment on the item and nothing filed (each refusal is said once per version of the item: its name, description and labels):
  - `ready-by-guest`: the label was put on by a guest, or by someone who is not a workspace member;
  - `assigned-by-guest`: it was assigned to a ghost by a guest, or by someone who is not a workspace member;
  - `repo-missing`, `repo-ambiguous`, `repo-unknown`, `repo-excluded`: no repository, more than one `repo:` label, no such repository, or one agents do not work on (`exclude_repos`, archived, ...). An item in the backlog whose only hold is several `repo:` labels is split by the lead into one sub-item per repository, each with one `repo:` label, the item's other labels and its priority, and the item waits on them ([lead.md](lead.md#grooming-the-backlog));
  - `repo-public`: a public repository. An item's text is the company's own words and is never filed where anyone can read it (rule M1, [lead.md](lead.md#the-issue-the-system-files));
  - `too-long`: a description over 20000 characters of text (or one the broker had to cut);
  - `not-plain`: text a reader of the GitHub issue would not see (the hidden-text rules every bot-filed ticket is held to, [security.md](security.md));
  - `earlier-issue`: an issue filed for it earlier is still open but no longer matches the item: close it, and the next tick files a fresh one;
  - `cannot-file` (in Act): GitHub would not file an issue in that repository.
- **The limits**: with `open_at_once` items from Plane waiting as ready issues no ghost has started, it waits and the item is told so (once); past `per_tick` this tick, it waits silently.
- **Otherwise** it is filed.

The issue is written by the system: the item's name with its reference (`Fix the parser (BROMIGOS-12)`), the description as text (the HTML taken off: paragraphs, lists, code blocks, a link's address after its text; no image, no markup that hides anything), made plain (no mentions, no closing keywords; `agent-may-edit:` lines taken apart unless they count, below), and a footer:

```
---
Filed for a ghost from Plane.
Plane item: [BROMIGOS-12](https://<plane host>/bromigos/browse/BROMIGOS-12/) (<the item's id>)
The task is the item's title and description as they were when this issue was filed: ...
```

### Act: the order, and why it is crash-safe

`act.py` `file_ticket` (the action `file_plane_ticket`), the lead's order for the lead's reasons ([lead.md](lead.md#the-order-issue-ledger-line-label-and-why-it-is-crash-safe)): the Plane ledger's issue is found or made first; then the issue, as the bot, with `agent-filed` and `agent-plane` and without `agent-ready`; then its line in this month's `Plane` issue here; then `agent-ready`. Wherever a tick dies:

- before the issue: nothing happened; the item is still ready and the next tick decides it again;
- between the issue and the line: the next tick finds the issue (opened by the bot, `agent-plane`, body exactly the one the system writes for the item now) and carries on; if the body differs, the item is refused with `earlier-issue` instead of filing a second one;
- between the line and the label: the next tick puts the label on if the line is less than an hour old, the issue is not blocked, and nobody put `agent-ready` on or took it off since;
- after the label: the work starts on the next tick.

One item has at most one open issue.

### The ledger

One issue per month, `Plane <year>-<month>` (label `agent-state`), one comment per filed item, read six months back:

```
<!-- agent-plane-ticket repo=app issue=12 item=<uuid> project=<uuid> ref=BROMIGOS-12 run=<tick run id> by=<uuid> ghost=fandroid ghostby=pin -->
app#12: mirrored from Plane BROMIGOS-12 for a ghost
```

`by` is the Plane user who handed the item over (the item goes back to them when it needs a person), `ghost` and `ghostby` the ghost the tick put on it and how (`pin`: a person named it; else the wheel's step). Lines from before them have neither, and read as they always did.

The planner accepts the bot's `agent-ready` on an issue the bot opened only with such a line for exactly that repository and issue, written by `github-actions[bot]`, never edited, from a `tick.yml` run on the default branch that was alive when the line was written: the check every ledger line is held to. Nothing in the line is text anyone wrote.

### What a Plane ticket is, once it starts

An owner's ticket: the usual limits (`max_changed_lines` and the rest), every deterministic check, the gate reviewer, the second reviewer on high-risk paths, green checks, the merge rules, the receipt. No `lead_scope` narrows it (that is for tickets the lead started from chat). **`agent-may-edit:` lines in the item count when members wrote it.** The bot opened the issue, so a line in its body counts only when Plane's own records say who wrote the item's description and every one of them is a member or an admin of the workspace (and a member made it ready): the broker sends `written_by`, the member who created the item and every member its activity log shows editing the description, each with their role. Then the tick keeps the lines in the issue as written, says so in the footer ("Its `agent-may-edit:` lines count"), and marks its ledger line with a second line `<!-- agent-plane-opens -->`; the planner and the work run let the body's lines count only with such a line that counts (written by a tick run on the default branch, never edited), and only while nobody but the bot or a person in `allowed_actors` has edited the body (`scripts/agentlib/task.py`, `trackers.vouched`). A guest who edited the description, an edit Plane attributes to nobody, an activity log longer than the broker reads, or a broker from before `written_by`: the lines are taken apart as before and open nothing. Write the line in the description as its own paragraph (`agent-may-edit: tests/test_parser.py`). Otherwise, a person in `allowed_actors` writes the line in a comment on the issue and then takes `agent-ready` off and puts it back on ([README.md](../README.md#files-an-agent-may-not-change-unless-you-say-so)); from then on it is that person's start.

### What flows back

Every tick, for each item filed in the last 30 days, the plan works out where its issue stands now and makes one update with a key: `picked/<repo>/<issue>`, `pr/<repo>/<pr>`, `merged/<repo>/<pr>`, `shipping/<repo>/<pr>/<step>`, `live/<repo>/<pr>` ([below](#shipping)), `closed/<repo>/<issue>`, `needs/<repo>/<issue>/<starts>`; refusals `refused/<rule>/<fingerprint>`, a wait `waiting/<fingerprint>`. `scripts/tickets_tick.py report` (step "Tell the trackers what the ghosts did"), after the status feed, sends them to the broker, which posts each key once: it remembers for a week which keys Plane has, and Plane itself refuses a comment with a key it has (409). So the same update sent every tick costs nothing, and a broker restart costs one refused call per key. The state and the link are set only together with a comment that is new.

Items no issue was filed for (a builder's work, a person's, a ghost's pull request that names another item) follow their pull requests the same way: "(ACME-12)" in a pull request's title, or "Closes ACME-12", puts the item In Review while it is open and Done when it merges; "(ACME-12, part)" puts it In Progress. That is the lead's grooming ([lead.md](lead.md#grooming-the-backlog), "Close what is done, and show what is in review"), and the coordinator's gate says it the moment it merges.

What it does not say: intermediate attempts (an attempt the reviewer turned down is retried without a word to Plane), and anything after 30 days.

### Shipping

A merged change is not a finished one. Merged, a ghost's item gets `merged/<repo>/<pr>` with the state of the event `shipping` (here In Review), and stays there until the change runs where its repository's release flow puts it and its "Done when" holds there (`scripts/agentlib/shipping.py`, the related change). Then it gets `live/<repo>/<pr>`, with the state of `live` (here `Live`; Done by default). Between the two, each step it waits for is one comment, `shipping/<repo>/<pr>/<step>` (a Done-when check that failed or still runs adds `/failed` or `/waiting`), and with a broker that takes it, the item's one label `shipping:<step>` (taken off when it is live):

| Step | It waits for | Decided from |
| --- | --- | --- |
| `pin` | the lab to pin an image with the change | projects.yml `lab_charts`: a change to the paths of a chart's image is pinned when `helm/<chart>/values.yaml` on the lab repository's default branch names a `sha-<commit>` at or after the merge commit (GitHub's compare) |
| `roll` | the roll-out | that pin landed less than 15 minutes ago (Argo CD applies the lab's default branch; the shift doctor's `argo` check says when one stays out of sync); or, for `shipped_by: deploy`, a successful run of its `deploy_workflow` on the default branch after the merge |
| `publish` | the package or release | `shipped_by: release`: a published release (not a draft) that carries the merge commit |
| `check` | its Done-when check | once it is live: below |

What is live, by repository: the lab repository (the shift doctor's `lab_repo`) at its merge (GitOps); a change to the paths of a lab image once that image is pinned and rolled; every other file by `shipped_by` (release, deploy), and with neither, at the merge: the code runs from the default branch. A change that touches both an image and the rest waits for both. That is the rule the coordinator's note.py used for this repository ("waits for the lab to roll ..."), made the engine's: note.py's `LAB_IMAGES` is `agents`' `lab_charts` in projects.yml.

The Done-when check, where the system can check it, and never by running anything from the ticket's text:

- **a test** (a test file or test it names, or a test command in backticks, `python3 -m unittest ...`, `go test ...`): the checks GitHub ran on the merge commit are all green. Red: the item stays at `check` ("failed"); still running: it waits.
- **a page** (an https address): one GET from the tick, no redirect followed, only for a public host (never a private name, an IP address, or a name that resolves to a private address). 2xx or 3xx passes.
- **anything else** (another command, or words): "Done when not checkable by the system", and liveness alone decides. The words say so on the item.

Limits: a change is followed for 30 days after its merge (`SHIPPING_DAYS`); a tick spends at most 40 reads of GitHub on it (`SHIPPING_CALLS`), and what it could not read waits for the next tick without a word. A change merged before this rule kept its Done (its `merged/` key was delivered then): it gets the step comments without a state, and `live/` when it is live.

The GitHub issue still closes at the merge (GitHub's own link from the pull request). The Plane item is the truth.

**Plane's state.** The project has no Shipping state yet: business.yml names In Review for `shipping`, and the step is the item's `shipping:<step>` label. Making a Shipping state is a project setting (infrastructure helm/plane content `states`, the coordinator's); once it exists, business.yml says `shipping: Shipping`.

### The early tick

A tick comes every ten minutes. So that an assignment or a ready label is picked up within a minute or two, Plane rings a doorbell:

1. Plane's worker POSTs each work-item and comment event to the account broker's webhook port (8086), `/v1/plane/webhook/<business>`. The lab lets in Plane's worker pods only, and registers the webhook (with its secret) from its own repository.
2. The broker takes an event only when its `X-Plane-Signature` is the HMAC-SHA256 of the body with the business's webhook secret (`<plane dir>/<business>/webhook_secret`), its event is a work item's or a comment's, its delivery id is new (a day's memory), and it names the business's workspace. Then it rings the business's bell, and nothing else: nothing in the event is read further, kept, or passed on.
3. With `early_tick: true` under `tickets.plane` in business.yml (the lab lets the heartbeat's pod, the timer pool, reach the broker's wake port, 8087, and nothing else of the broker; the repository variable `AGENT_BROKER_WAKE_URL` gives its address), the heartbeat, while it sleeps between beats, waits on the broker's bell: `POST /v1/wake {"wait": n}` on that port, with its own identity token, which the broker takes from heartbeat.yml on the default branch only, and which the broker holds until the bell rings or up to 240 seconds. The bell rings for a verified Plane event, for a start request the lead leaves with the broker, and for a person's choice on a card (the broker follows the session store's `GET /v1/changes/stream?types=choice.made` for each business, metadata only: `broker/bell.py`); and for VECTOR's desk handing over a ticket from a call or recording what came of one; and for an event on the bus whose source's rule says `tick` ([events.md](events.md)); the answer says why (`{"wake": true, "because": ["plane", "lead", "choice", "desk", "event"]}`). A business without Plane waits on the bell the same way with `events.early_tick: true` in business.yml. When it rang, the heartbeat starts the tick now, unless one is already waiting to run (a running one may have read too early, so one is started to wait behind it), at most five times a beat. The broker hands the bell out at most once every two minutes however many events arrive, so a burst of edits or answers is one early tick. A broker from before the wait answers at once, and the heartbeat then asks every 30 seconds, as before; a store from before the stream answers 404, and the broker asks it again every ten minutes. A broker it cannot ask (GitHub's identity token endpoint failing for a moment) is one warning a beat, and the heartbeat keeps asking.
4. The tick re-reads Plane with its own route and decides, as on any tick. An event never starts work, and a forged one can at most cause an early tick.

Without the webhook (an older broker or lab, a business without the secret), nothing changes: the regular beat picks everything up.

### The status feed

An item from Plane has `origin: plane` and `plane_url`, its address in Plane ([status-feed.md](status-feed.md)).

## Running it

1. **The lab** (the lab's repository, `helm/agent-broker`): the broker's Plane configuration (Plane's API address inside the lab, the workspace, and Plane's web address for links, which the broker hands the tick so that no lab host name is written here), the token mounted from the secret store at the business's secret store path `plane` (`data/vault-paths.json`), field `api_token`, and beside it the ghosts' own tokens (`ghosts/<roster id>`, derived from that entry's `ghost_token_seed` by the ExternalSecret; the lab's docs/plane.md, "Ghost accounts") (the token of `ghosts`, a bot member the lab provisions from its own repository and secret store, so the comments show as ghosts, not as a founder: see the lab's docs/plane.md, "The bot member"; before that, a founder's personal token), a network rule from the broker's pod to Plane's API, and the broker's pod in Plane's `apiCallers`. The broker image must be one built after this page was merged.
2. **Plane**: the label `ghost-ready` in each project of `tickets.plane.projects`, and `repo:<name>` labels as wanted.
3. **business.yml**: `tickets.plane`, as above.

Check, after the lab has the image: a tick's run shows "Fetch the ready tracker items" with "N ready Plane item(s)", and a Plane section in the Plan's summary when anything was decided. The broker's log has one line per call (`plane_items`, `plane_updates`), with counts and never text or the token. Its start line's `credentials` entry says `plane` with the key's expiry: a date when a `plane_token_expires` file sits beside the token, else `unknown`; and the shift doctor sees each time Plane refuses the key ([shift-doctor.md](shift-doctor.md#credentials-from-the-broker)).

To switch it off: remove `tickets.plane` from business.yml (nothing is fetched, filed or followed), or remove the token in the lab (the broker answers 404, one warning per tick).

## Test it with one item

1. In the project, make an item: title "Add a sentence to the README", description saying which sentence and that done means the README has it; label `repo:<a small private repository with checks>` and `ghost-ready`.
2. Within ten minutes: a comment "A ghost picked this up ..." with a link, the item In Progress, an issue `... (BROMIGOS-<n>)` in that repository with `agent-filed`, `agent-plane` and `agent-ready`, and a line in `Plane <year>-<month>` here.
3. The next tick starts the work (`work <repo>#<n> new a<k>` in Actions). When the pull request opens, the item gets "The ghost opened a pull request ..."; when it merges, "Done: ..." and the Done state.
4. Refusal check: an item with `ghost-ready` and no `repo:` label (in a project without `default_repo`) gets "No ghost takes this yet: it does not say which repository" once, and nothing is filed.

## Tested against a real Plane

Two checks keep the broker honest about the Plane the lab runs, both in the Broker workflow:

- **Its routes** (`broker/tests/plane_routes.py`): every path and verb Plane 1.5.1 serves, read from the backend image the lab pins (only the url modules its `urls/__init__.py` includes). Every fake Plane in the tests refuses what the real one refuses, and `test_plane_routes` checks each call in `broker.py` against the table.
- **A real Plane** (`broker/tests/plane_e2e.sh`, about five minutes): that image with Postgres, Valkey, RabbitMQ and a Celery worker (the activity log), seeded with **the lab's own Job scripts** from the lab repository's `helm/plane/content`, vendored in `broker/tests/plane_lab/` at the the lab's SHA `VENDORED.json` names. Then the broker's `PlaneDesk` does what the lab needs: the hub's mirror (a trusted author's ticket in full, a stranger's link only, the same again writes nothing, Plane's 409 for a known external id), an update as a ghost, a proposal in the intake and an item with its fields, a person handing an item to a ghost (read from the activity log), the index and the snapshot. Any answer the broker did not expect fails it.

It found that Plane 1.5.1's public API serves **no estimates** (`urls/estimate.py` is not included): a ticket's `estimate` is answered `unsupported` in Plane and the catalog lists none.

**When the lab's side moves**: the lab repository keeps the same content hash and Plane digest in `helm/plane/vendored.json`, and its check fails when `helm/plane/content` or the Plane pin changes without them. Then re-vendor here (copy the files `VENDORED.json` lists, update its `homelab_sha`, `content_sha256` and images) and, for a new Plane, regenerate `plane_routes.py` from its image.

## On every screen

The projects in `tickets.plane.projects` also reach the session store, so the Command Center, the calendar, the crew and VECTOR show what Plane holds: items with their owners and ghosts, due dates, cycles and modules with their progress, and proposals waiting in intake ([sessions.md](sessions.md#the-tracker)). The tick's session step asks the broker `POST /v1/plane/index` every tick (metadata only: never a description, a comment or anyone's address; [security.md](security.md#the-tracker-index)), and the store writes only what changed. A ghost assigned in Plane is one of the per-ghost accounts the lab provisions, so the crew shows it on that ghost's plate; an item assigned to you shows under Needs you when it is due within two days or overdue, once the store's configuration gives your Plane display name (`tracker_names`). A display, like the status feed: nothing decides from it.

## Items the system files

The tick can also create work items here, for a decision it made (an owner's "file a ticket for X", a scheduled job's vetted finding): `POST /v1/plane/create` at the broker, with the tick's identity only. Each is keyed (`external_source` `ghosts`, `external_id` = the key), so the same key is never a second item. The tick sends its items' creations again every tick: the broker remembers for a week each key it created or found Plane had, and answers `present` (`known`) with no call to Plane, so a re-sent key costs nothing (before 2 Dec 2026 each cost a refused create and a lookup, about 200 calls a tick, and with the backlog reads that outgrew Plane's per-key limit); labelled `agent-filed` (plus `meeting:<date>` or `board:todo`/`board:research` when asked), never `ghost-ready`; assigned to the member whose display name business.yml's `people:` gives, if there is one; at most 10 per request and 40 a day (the parts of an item the lead split, 150 a day of their own). The bot member needs the member role in the project to create items and labels. The rules: [tickets.md](tickets.md#creating-items).
