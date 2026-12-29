# Linear: hand an issue to a ghost

For a company that tracks its work in Linear. A workspace member hands a Linear issue to the ghosts by putting the label `ghost-ready` on it; within a tick a ghost picks it up, and the Linear issue hears back what happened. The Linear issue stays in Linear: the ghosts work on a GitHub issue the system files for it, and nothing about the item moves out of Linear except its title and description, into a private repository.

Linear is a ticket source like Plane, with the same code and the same guarantees ([tickets.md](tickets.md)): a ready label, `repo:` routing, refusals said on the issue, report-back on the pull request, the merge and anything that needs a person, and the Linear credentials held by the account broker in the lab, never at GitHub or on a model's machine. This page is what differs from [plane.md](plane.md), and how to switch it on.

## In Linear

1. Write the issue so that someone with no context could do it and tell when it is done.
2. Say where it goes: a label `repo:<name>` (one). In Linear that is either a label named `repo:app`, or (tidier) a label group named `repo` with one label per repository (`app`, `site`, ...): a label in a group reaches the ghosts as `<group>:<name>`, so `repo` › `app` is `repo:app`. Or set `default_repo` for the team in business.yml.
3. Put the label `ghost-ready` on it (a workspace label, or a label of the issue's team), or delegate the issue to the ghosts' app ([below](#delegating-an-issue-to-the-ghosts)). Only a member or an admin can hand work over: a guest's label or delegation is refused, and so is one Linear attributes to no user (an integration, an automation).

What you will see on the issue, each as a comment from the workspace's OAuth app (or, without one, from the account whose personal key the lab holds), so nobody's name is on the ghosts' comments:

| When | Comment | State |
| --- | --- | --- |
| The tick filed it | "A ghost picked this up: it works on it as acme/app#12 on GitHub ...", with an attachment linking the GitHub issue | the team's first *started* state (In Progress) |
| A pull request is open | "The ghost opened a pull request ...", what it delivered, and a link | unchanged (or the state named for `review`) |
| It merged | "Done: the ghost's pull request ... was merged ...", what it delivered, and a link | the first *completed* state (Done) |
| The ghost stopped, or the system gave up | "The ghost stopped on ..., and it needs a person: <the reason>" | unchanged |
| The issue was closed on GitHub without a merge | "... was closed on GitHub without a merge ..." | unchanged |
| It was refused | "No ghost takes this: <why>" | unchanged |

A state you change by hand stays. The comments are plain text: only what would be markup is escaped (`[`, `]`, `<`, a backquote, `*`, `~`, `_` outside a word, `@` that starts a word, and the backslash), so nothing in them is a link with a hidden address, an image, a mention or formatting except the links the tick adds as a list. Ordinary punctuation (`(`, `-`, `:`, `.`) and an address in the text stay as written: Linear shows a backslash before any other character as it is. A call Linear refuses for its rate limit (429, or `RATELIMITED`) waits and is made again while the request's time allows.

## Synced through Plane

For a company whose ghosts take their work from the lab's Plane while its people stay in Linear (NORTHWIND), the broker reads Linear into Plane (`broker/linearsync.py`). At each pass it reads every open issue of the configured teams, with all their labels, and every Plane item linked to one (`external_source` `linear`, the tracker hub's own key, so the two never make two items). Each item is then made to say what its issue says now. Nothing is remembered between passes, so a restart, a lost pass or a failed write is mended by the next one.

- **How often.** As often as Linear's own limits allow: an OAuth app has 2,000,000 points an hour and no query may cost over 10,000 ([Linear's page](https://linear.app/developers/rate-limiting), read 2026-12-22). The tick uses the same sign-in, so the sync keeps to a quarter of the hour. A small backlog is read every 30 seconds, 930 open issues about every 9 minutes.
- **A pass only reads Linear.** It sends no mutation there: NORTHWIND's own session asked for that.
- **What Linear hears.** With the sync on, what the ghosts say on a linked Plane item is said on its Linear issue too, by the workspace's app: picked up, pull request, needs a person, merged, live, closed without a merge, and refused with the reason. The words, links and comment ids are the ones the issue would have had with Linear as the source, so nothing said before the move is said twice. The state goes to the first state of Linear's own group, whatever the company calls its Plane states: started when picked up, completed when live (or closed on GitHub as completed), cancelled when closed there as not planned, backlog when it goes back to the lead. The app is the delegate while a ghost has it (an `assignable` app only); when it needs a person it goes back to whoever handed it over in Linear. The other notes (lab, shipping steps, the lead's) stay in Plane. If Linear doesn't take one, the broker answers `failed` for it (`linear_<why>`; the log line counts `linear_failed`), and the tick sends it again for as long as it's still so: Plane then keeps the comment it has, and Linear refuses a second one with the same id. If the work has moved on by then, Linear hears the newer moment instead, as with Linear as the source.
- **Labels.** The carried labels are the ready label, the stop labels, the configured `labels` and every `repo:` label. On a Plane item they are exactly the issue's. Every other label on the item (the ghosts', the hub's `mirror` and `link-only`) stays, and the hub mirror now keeps labels that aren't its own too.
- **Readiness.** The ready label (`agent-ready`) is on the Plane item only when the issue has it, none of the stop labels (for NORTHWIND: `needs-founder`, `blocked`, `on-hold: R&D freeze`, written either flat or as a label group), and its labels were read whole. Any stop label overrides it, even a ready label someone put on in Plane. An item whose issue is closed, moved out of the teams or deleted is never ready. Taking the stop label off in Linear makes it ready again within a pass.
- **Any doubt takes readiness away.** Plane is read first: the project, its labels and every item linked to an issue. Then Linear: the team by its key, every open issue, each with all its labels. If anything in that read isn't whole or in shape (the Linear sign-in failing, an issue it can't read or that isn't open, one twice, an issue whose labels didn't all come, a label group without its name, a page cursor that doesn't move, more open issues than the sync reads at once, or a Plane item list that didn't come whole), the pass takes the ready label off every linked item that has it, changes nothing else, and says why (`fail_closed`). Taking readiness away gets its own time, so a slow read never leaves it unsent, and one refused write doesn't stop the others. Only a whole, checked pass gives readiness: it takes readiness away first, and if any of that was refused it gives none that pass (`gives_held`). An item whose labels Plane didn't say is never written over. Plane labels are only found, never made: a carried label the project lacks is counted (`plane_no_label`), and readiness is withheld all the same.
- **When Plane itself can't be read.** If the project or its labels can't be read (`plane_unreadable`, `plane_unknown_project`), or the project has no ready label (`plane_no_ready_label`), the sync can't name the label to take off, so items keep the readiness they had until Plane answers again. Each pass logs the reason; this is a fault to fix, not the one-pass window below.
- **New items.** An open issue without an item gets one, in its state group. After that the item's state is the ghosts'.
- **Text, only as the company allows (`text`).** `none`, the default: a neutral title and a link, no words. `handed_over`: the title and description of the issues that would be ready now (the ready label, no stop label). `all`: every open issue's. The words follow Linear, so an edit made in Plane is written over. An item gets its text in the same write as its ready label, never after it. What was copied stays in Plane when it's no longer allowed: take it out by hand. A description too long for a ghost is refused in words on the item, never cut short.
- **Who may start work (`may_start`).** A list of Linear user ids, empty by default: nobody. The ready label counts as a member's hand-over only when Linear's history says who put it on last, that person is on the list and an active member (not a guest), and the item carries the issue's text. When nothing in the whole history adds or removes the label, the issue was made with it: it counts as its creator's, under the same conditions. A label that a bot, an app or an integration put on hands nothing over, whoever made the issue: a listed person takes it off and puts it on again. Up to 500 entries are read. If they don't say who put the label on and there are more, nothing is handed over and the log line counts it (`history_too_long`): a listed person puts the label on again, which is then the newest entry. An issue that changed in the last two minutes waits for the next pass, since Linear writes its history a moment later. After a restart nothing is handed over until the first whole pass.
- **Copied words vouch for nothing.** Whoever wrote the issue in Linear isn't known to Plane, so an `agent-may-edit:` line in it never counts.
- **One source, never both.** While the sync copies a team into a Plane project and business.yml takes work from both (`tickets.linear` with that team, `tickets.plane` with that project), each issue would be filed twice. The tick then takes nothing new from either and says which setting to turn off. Work already taken goes on. An issue a ghost took from Linear before the move isn't taken again from Plane.
- **What it doesn't do.** Readiness in Plane is the ghosts' cue to start. A stop label put on in Linear takes it off within one pass (the wait above and the pass itself), and so does the next pass after the tracker hub and the sync write one item at the same moment; until then a ghost may still see the item ready. It doesn't stop work a ghost already started.

Its configuration is `BROKER_LINEAR_SYNC_CONFIG` (default `/config/linear-sync.json`):

```json
{"businesses": {"northwind": {"teams": ["NOL"], "project": "GHOST", "ready": "agent-ready",
                           "stop": ["needs-founder", "blocked", "on-hold: R&D freeze"],
                           "text": "none", "may_start": []}}}
```

The log line (`event: linear_sync`) has counts and reason codes only, never a title, a label's text or a credential. It uses the business's one Linear credential as the broker already holds and renews it.

## A ready issue whose GitHub issue closed

Linear keeps an issue ready for as long as it has the ready label and is open. When the GitHub issue filed for it closes and nobody hands it over again (the label taken off and put back, or delegated again, after the close), Linear has no grooming that would notice, so the tick settles it itself, a day after the close, in code (`agentlib/lineargroom.py`), with one comment that says why:

| What closed the GitHub issue | On the Linear issue |
| --- | --- |
| Its pull request merged | the follow-back says shipping, then live, and moves it to Done; past the follow-back's 30 days, it is closed as done naming the pull request |
| A person, as completed | closed as done: "Closed as done: nick closed issue #12 on GitHub as completed" |
| A person, as not planned or a duplicate | the team's first *cancelled* state, with who closed it and how |
| The owner's drop ("Dropped by the owner") | cancelled, with that reason |
| The system, without a merge, the first time (a run the lead dropped, a split, an alert that cleared) | handed to a ghost again: the lead files a fresh GitHub issue through the same checks and limits, with the system's own closing words as the reason |
| The system, without a merge, a second time | cancelled, assigned back to whoever handed it over: a person decides |

Within the day the issue waits as before ("closed and not handed over again"), so a person who closed it on purpose can say so first. Each comment is keyed by the closed issue, so it is said once. The system's closing words are read from the GitHub issue's comments, at most three issues a tick. The tick's line on ready items counts each step. To hand a cancelled or closed issue to a ghost again: reopen it, take the ready label off and put it back on.

## Delegating an issue to the ghosts

Linear has one identity for the ghosts: the workspace's OAuth app. With `assignable` in the broker's Linear configuration (below), the app asks Linear for `app:assignable` as well, so it appears where a member delegates an issue to an agent. Delegating an issue to it counts like the label, when a member or admin does it (Linear's history says who: `toDelegate`), and the wheel picks the ghost (there are no per-ghost accounts in Linear). A guest's delegation is refused with a comment; an integration's or an automation's never counts.

The tick sends `start` and an `assignee` only to a broker that answers `assignment` (one from before is asked again with the label only), and sets the app as delegate only where the broker says `delegation` (the app can be one there).

When a ghost picks it up, the comment names that ghost ("FANDROID picked this up ...") and the app is set as the issue's delegate. When it needs a person, or the issue is closed without a merge, the issue is assigned back to whoever handed it over and the app stops being its delegate. A merge keeps the delegate and moves the issue to Done. The broker never mints a token outside its own renewal: Linear keeps one live token per app, so a token minted elsewhere signs the broker out.

## business.yml

```yaml
tickets:
  linear:
    workspace: acme                   # the workspace's URL key (linear.app/<this>); the broker checks its key belongs to it
    url: https://linear.app           # optional: Linear's web address, for links; without it, the broker's `web`, else linear.app
    ready_label: ghost-ready          # optional; the default
    documents: Founders meetings      # optional: the project whose documents a `tracker-read` snapshot lists (docs/schedules.md)
    open_at_once: 4                   # optional: items from Linear ready and unstarted at once (1 to 50, or `slots`: twice max_parallel_work)
    per_tick: 2                       # optional: issues filed per tick (1 to 10)
    teams:                            # 1 to 10, by the team's key (the ENG of ENG-123)
      ENG:
        default_repo: ""              # optional: where an issue without a `repo:` label goes ("" = nowhere)
        pipeline: false               # optional: worked in order, the lowest-numbered open issue first (docs/lead.md, "A project worked in order")
        states:                       # optional, per event: a state's name, group:<group>, or "" (no change)
          working: group:started
          review: ""
          done: group:completed
          needs: ""
          closed: ""
```

The groups are Linear's state types: `backlog` (Linear's triage counts as backlog), `unstarted`, `started`, `completed`, `cancelled` (Linear's `canceled`). Without `tickets.linear` nothing about Linear happens anywhere. It needs `accounts.source: broker`. A business may have `tickets.plane` too; each source keeps its own ledger, label (`agent-linear`), limits and updates.

## Grooming

Nothing grooms Linear itself: the account broker's Linear answer does not list a team's backlog (it would say `groom`, as Plane's does), and it will not: the owner decided on 2026-12-12 that Plane runs the tickets and Linear is an outside mirror. A Linear company's backlog is groomed once it is [synced through Plane](#synced-through-plane), as Plane's is ([lead.md](lead.md#grooming-the-backlog)). Until then a person hands over each issue: each tick's log says "Grooming did not run this tick: the account broker's Linear answer does not list the backlog yet (`groom`)", and the line on ready items counts one that only a bot labelled as "made ready by a bot (a person hands it over: nothing grooms Linear here)".

## What differs from Plane

- **The description is Markdown.** It reaches the GitHub issue as written, made plain the same way (no mentions, no closing keywords, no HTML; `agent-may-edit:` lines taken apart unless they count, below), and held to the same hidden-text rules (a link reference definition, a `<details>` block, a diagram fence: refused). An image becomes `[image]`: Linear's uploads open only when signed in to Linear.
- **Who made it ready** is the user of the issue's newest history entry that added the ready label; when no entry did and the issue has been quiet for two minutes, its creator. Their role: admin, member, or guest (refused); a deactivated user or an app is no member.
- **`agent-may-edit:` lines count when members wrote the description.** As in Plane ([plane.md](plane.md)): the broker sends `written_by`, the issue's creator and every user its history shows changing the description, each with their role; when every one is a member or an admin, the tick keeps the lines in the GitHub issue and marks its ledger line `<!-- agent-linear-opens -->`, and they count. A guest, an app, a deactivated user, or a history longer than one page (100 entries): taken apart, as before.
- **Each comment has an id of its own**, derived from the issue and the update's key. Linear refuses a second comment with an id it has, so a comment is said once even after a broker restart (Plane does the same with its `external_id`).
- **The link** is an attachment (Linear keeps one per address), not a link list.
- **The ledger** is the `Linear <year>-<month>` issue here, one line per filed issue:

  ```
  <!-- agent-linear-ticket repo=app issue=12 item=<the Linear issue's id> project=<the team's id> ref=ENG-7 run=<tick run id> -->
  app#12: mirrored from Linear ENG-7 for a ghost
  ```

- **The status feed** marks such an entry `origin: linear`, with `linear_url` ([status-feed.md](status-feed.md)).

## Running it

1. **Linear**: the label `ghost-ready` (and `repo` labels as wanted), and the credentials the ghosts act with. Two ways:
   - **An OAuth app (recommended).** In the workspace's settings, API, a new OAuth application (say "Bromigos ghosts"), with client credentials enabled. The ghosts then act as the app: no person's name on their comments, no seat, nothing tied to someone's account. Its client id and client secret go into the lab. The broker mints an access token with the client-credentials grant (`POST https://api.linear.app/oauth/token`, the id and secret as HTTP Basic, `grant_type=client_credentials`, `scope=read,write,issues:create,comments:create`), keeps it in memory, sends it as a bearer token, and mints a new one at 80% of its life (Linear's last 30 days), when Linear refuses it, or when the secret changes. It never logs the id, the secret or the token.
   - **A personal API key (fallback).** For an account the ghosts comment as: preferably a member of its own (invite a user, say "ghosts", as a member; a guest cannot comment on every team), then in its settings, Security & access, a personal API key. Used only when the app's two files are not both there.

   Either needs to read the teams' issues and labels and to comment, attach links and change states.
2. **The lab** (the lab's own repository, the broker's chart): the business's Linear in the broker's Linear configuration (`BROKER_LINEAR_CONFIG`, default `/config/linear.json`; `broker/linear.example.json` here):

   ```json
   {"businesses": {"<business>": {"workspace": "<url key>", "assignable": false}}}
   ```

   `assignable` (optional, false): the app also asks for `app:assignable`, so issues can be delegated to it. The OAuth app must allow that scope (Linear's app settings) before it is switched on: the next token the broker mints asks for it, and Linear refuses a scope the app does not allow.

   the credentials from the secret store as files under `<BROKER_LINEAR_DIR>/<business>/` (default `/linear`): `client_id` and `client_secret` for the app, or `linear_token` for a personal key. With both app files present the app is used, and a refusal of the app's token is the answer (502, `oauth_token_<status>` in the log), never a quiet fall back to a personal key. And a network rule letting the broker's pod reach `api.linear.app` on 443 (Linear is not in the lab). The broker image must be one built after this page was merged (the app path: after client credentials were merged).
3. **business.yml**: `tickets.linear`, as above.

Check, after the lab has the image: the broker's start line says which credential each business would use, `"linear_credentials": {"<business>": "app"}` (or `key`, or `none`), never a value, and its `credentials` entry gives the expiry the broker knows (`auto` for the app, which renews itself; a personal key's date from a `linear_token_expires` file beside it, else `unknown`). The shift doctor sees each refusal (the observe answer's `credentials` block, [shift-doctor.md](shift-doctor.md#credentials-from-the-broker)). A tick's run shows "Fetch the ready tracker items and the ledgers from the lab" with "N ready Linear item(s)". The broker's log has one line per call (`linear_items`, `linear_updates`), with counts and never text, the key or a token. Credentials of another workspace are refused before anything is read (`other_workspace`, 502).

To switch it off: remove `tickets.linear` from business.yml, or the credentials in the lab (the broker answers 404, one warning per tick).

## Test it with one issue

1. In a team of `tickets.linear.teams`, make an issue: title "Add a sentence to the README", description saying which sentence and that done means the README has it; labels `repo` › `<a small private repository with checks>` and `ghost-ready`.
2. Within ten minutes: a comment "A ghost picked this up ...", an attachment to the GitHub issue, the issue In Progress; on GitHub an issue `... (ENG-<n>)` with `agent-filed`, `agent-linear` and `agent-ready`; a line in `Linear <year>-<month>` here.
3. The next tick starts the work. The pull request and the merge are said on the Linear issue, and the merge moves it to Done.
4. Refusal check: an issue with `ghost-ready` and no `repo` label (in a team without `default_repo`) gets "No ghost takes this yet: it does not say which repository" once, and nothing is filed.

## Issues the system files

The tick can also create issues here, for a decision it made: `POST /v1/linear/create` at the broker, with the tick's identity only and the app's `issues:create` scope (already in `OAUTH_SCOPES`). Each issue's id is derived from the workspace and the item's key, so the same key is never a second issue; labelled `agent-filed` (plus `meeting:<date>` or `board:todo`/`board:research` when asked, made as team labels when missing), never `ghost-ready`; assigned to the active member whose display name business.yml's `people:` gives, if there is one; at most 10 per request and 500 a day. The rules: [tickets.md](tickets.md#creating-items).

## Questions for the founders

When an issue waits on a founder, the lead asks one question about it in Needs you, the way Claude Code asks: the question in plain words, two to four choices with what each leads to (the recommended one first), several at once when they are not exclusive, and always "Other" for your own words ([lead.md](lead.md#questions-for-the-founders)). Your answer comes back to the issue by itself, as the app:

| You chose | On the issue |
| --- | --- |
| a choice that says go | one comment, "Nick chose: …" (with your own words, if any); the ready label (`agent-ready` at NORTHWIND) and `repo:<name>` (or `repo` › `<name>`) added and `needs-founder` taken off, in one change, so no other label is touched: a ghost picks it up, as handed over by you. When the issue names no repository, the question asks which one. |
| decline | the comment; the team's first *cancelled* state |
| not now | the comment; the team's first *backlog* state |
| Other | the comment with your words, for the ghost to read; nothing else changes |

Each is keyed by the question, so it is said once. Money, secrets, legal terms and anything sent outside stay yours to do: such a question has no "go" a ghost would act on.

**What the issue's question reads.** With `waiting`, each issue also carries its newest comments people wrote (`comments`: up to 5, newest first, 600 characters each, never an app's, so never the system's own), so a figure its title quoted can be said as a later comment has it ([lead.md](lead.md#figures-in-a-question)).

### A comment edited in place

The question itself goes on the issue as one comment from the app ("Question for the founders (Q-43): ..."). When it changes, or is [asked again](lead.md#asking-again), the tick's update carries `replace: asked`. The broker then lists the issue's comments, takes the newest one the app wrote whose words start "Question for the founders (", and edits it (`commentUpdate`) to the new words. It makes a new comment only when there is none. A person's comment is never edited, however it starts. `replace` is refused on any other key than `asked/...`. A broker from before it refuses that batch alone (a 400), and the tick sends it again once the broker takes it.

The same update may carry `unlabel` (label names, at most 5): when a founder put `reask` on the issue to have the question [asked again](lead.md#asking-again), sent only with the post of the question asked again. Once the comment is on the issue (posted, edited or already there), the broker finds those labels by name (the workspace's or the team's) and takes them off in one `issueUpdate` (`removedLabelIds`), every other label kept. The result says `unlabel`: `ok`, `unchanged` or `failed`.

**Which labels** (business.yml `tickets.linear`, each a list of label names; NORTHWIND's signals, 2026-12-08):

| Setting | Default | The question |
| --- | --- | --- |
| `founder_labels` | `[needs-founder]` | a decision; "go" hands it to a ghost and takes the label off |
| `money_labels` | `[money-alert]` | yours alone: no choice that spends, nothing a ghost acts on |
| `activation_labels` | `[activation-gated]` | merged and waiting on a switch in production: "Switch it on?", yes or no. The answer is only written on the issue; nothing is switched by the system. |

Only these labels make a question: never the issue's wording, and never its state (such issues sit in Backlog, Todo or In Review). `blocked` is not among them by default, because a third party may be what blocks; a company that wants it adds it to `founder_labels`.

**Which issues.** The tick asks the broker for the teams' open issues that are not handed over (`POST /v1/linear/items` with `"waiting"` as the business's founders' label names, up to 30; `true` from a tick before them): first every open issue that carries one of those labels, however long ago it changed, then the others changed in the last 45 days, not completed or cancelled, without the ready label and not delegated to the app, the most recently changed first, at most 60, each with its description (cut at 4,000 characters), labels, state, assignee and who made it. Before 2026-12-09 the labelled ones were only among the 60 changed lately, and NORTHWIND's ticket 7, ticket 2414 and ticket 2418 fell out of that window once new issues were filed. A broker from before the label names answers 400, and the tick asks again with `true`. The broker decides nothing about them; the tick picks by code the ones with one of the labels above ([lead.md](lead.md#questions-for-the-founders)).

**What the broker adds.** An update's `ready` (the business's ready label, by name) and `repo` put the labels on the issue after a new comment only, each found and never made: the workspace's label or the team's, and the repository's as a label `repo:<name>` or `<name>` in the group `repo`. Its `drop` (up to 5 label names, only with `ready`) takes those labels off in the same `issueUpdate` (`addedLabelIds`, `removedLabelIds`). A missing ready label adds nothing (`no_label` in the result). The lead's request that carries a founder's answer is of kind `question`: the item's key (`linear/<id>` or `plane/<id>`), what the answer means (`go`, `decline`, `later`, `other`), the comment as its body, and the session store's signed resolution, by an owner or a member and never by the lead; the tick checks it again by code before anything is written.

**In Plane, the same.** The questions there are about a person's items labelled `needs-owner` that have not started (the system's own proposals keep their own card). The broker reads their texts with the backlog the grooming asks for, at most 30 a tick on a budget of their own, and reads each again only once it changed. A founder's "go" puts the ready label and `repo:<name>` on the item, and clears the `needs-owner` lane.
