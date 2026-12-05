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

A state you change by hand stays. The comments are plain text: every punctuation mark is escaped, so nothing in them is a link, a mention or formatting except the links the tick adds as a list.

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
    open_at_once: 4                   # optional: items from Linear ready and unstarted at once (1 to 50)
    per_tick: 2                       # optional: issues filed per tick (1 to 10)
    teams:                            # 1 to 10, by the team's key (the ENG of ENG-123)
      ENG:
        default_repo: ""              # optional: where an issue without a `repo:` label goes ("" = nowhere)
        states:                       # optional, per event: a state's name, group:<group>, or "" (no change)
          working: group:started
          review: ""
          done: group:completed
          needs: ""
          closed: ""
```

The groups are Linear's state types: `backlog` (Linear's triage counts as backlog), `unstarted`, `started`, `completed`, `cancelled` (Linear's `canceled`). Without `tickets.linear` nothing about Linear happens anywhere. It needs `accounts.source: broker`. A business may have `tickets.plane` too; each source keeps its own ledger, label (`agent-linear`), limits and updates.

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

Check, after the lab has the image: the broker's start line says which credential each business would use, `"linear_credentials": {"<business>": "app"}` (or `key`, or `none`), never a value, and its `credentials` entry gives the expiry the broker knows (`auto` for the app, which renews itself; a personal key's date from a `linear_token_expires` file beside it, else `unknown`). The shift doctor sees each refusal (the observe answer's `credentials` block, [shift-doctor.md](shift-doctor.md#credentials-from-the-broker)). A tick's run shows "Fetch the ready tracker items" with "N ready Linear item(s)". The broker's log has one line per call (`linear_items`, `linear_updates`), with counts and never text, the key or a token. Credentials of another workspace are refused before anything is read (`other_workspace`, 502).

To switch it off: remove `tickets.linear` from business.yml, or the credentials in the lab (the broker answers 404, one warning per tick).

## Test it with one issue

1. In a team of `tickets.linear.teams`, make an issue: title "Add a sentence to the README", description saying which sentence and that done means the README has it; labels `repo` › `<a small private repository with checks>` and `ghost-ready`.
2. Within ten minutes: a comment "A ghost picked this up ...", an attachment to the GitHub issue, the issue In Progress; on GitHub an issue `... (ENG-<n>)` with `agent-filed`, `agent-linear` and `agent-ready`; a line in `Linear <year>-<month>` here.
3. The next tick starts the work. The pull request and the merge are said on the Linear issue, and the merge moves it to Done.
4. Refusal check: an issue with `ghost-ready` and no `repo` label (in a team without `default_repo`) gets "No ghost takes this yet: it does not say which repository" once, and nothing is filed.

## Issues the system files

The tick can also create issues here, for a decision it made: `POST /v1/linear/create` at the broker, with the tick's identity only and the app's `issues:create` scope (already in `OAUTH_SCOPES`). Each issue's id is derived from the workspace and the item's key, so the same key is never a second issue; labelled `agent-filed` (plus `meeting:<date>` or `board:todo`/`board:research` when asked, made as team labels when missing), never `ghost-ready`; assigned to the active member whose display name business.yml's `people:` gives, if there is one; at most 10 per request and 40 a day. The rules: [tickets.md](tickets.md#creating-items).
