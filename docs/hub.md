# The tracker hub: an internal ghost workspace per business

Every business on the engine has an internal ghost workspace in the lab's Plane, walled from every other business's, even when its people work in another tracker. The company's own tracker (Linear, Plane itself, GitHub issues later) stays where its people work. The internal workspace is where its ghosts are assigned, talk to each other, file proposals and keep their working state. What both hold reaches the session store as metadata, so the Command Center, the calendar, the crew and VECTOR show it ([sessions.md](sessions.md#the-tracker)).

This page covers the business.yml setting, the mirror (one source of truth per field), the privacy rule and what happens on either side. When deploying the hub, provision a separate Plane workspace and broker identity for each business.

## business.yml

```yaml
hub:
  plane:
    workspace: acme              # the internal workspace (its slug is the business's); the broker's Plane workspace
    project: GHOST               # "Ghost work"
  mirror:                        # only when the people's tracker is not this Plane
    from: linear                 # needs tickets.linear
    body: link_only              # the default: no description is copied; `full` copies trusted authors' tickets
    titles: neutral              # the default: "Linear ENG-123"; `tracker` copies the ticket's title
    trusted_authors:             # the tracker's user ids whose tickets may be copied in full
      - 00000000-0000-4000-8000-000000000001  # example only
```

Without `hub` nothing here happens. It needs `accounts.source: broker`. With `tickets.plane` too, `hub.plane.workspace` must be its workspace: the broker acts in one Plane workspace per business. Unknown keys are errors.

## The mirror: one source of truth per field

When a ghost works on a ticket of the people's tracker, the ticket gets one linked item in the internal project. The item is keyed by Plane's `external_source` (the tracker's kind) and `external_id` (the ticket's id), so the same ticket never makes two.

| Field | Owned by | How it moves |
|---|---|---|
| title, description, priority | the people's tracker | copied one way on every pass, under the privacy rule below. An edit made on the internal item is overwritten |
| state | the ghost's work | picked, a pull request or needs a person: started; merged: completed; closed without a merge: cancelled. The people's ticket is told as before ([tickets.md](tickets.md)) |
| assignee | internal only | the ghost wearing the work, as its own Plane account (the Runs ledger's start line names it). Until one is named, the shared "any ghost" account |
| ghost-to-ghost comments, working notes, attempt state | internal only | never copied out |
| outcome (pull request, merge, why it needs a person) | the fleet | said on the people's ticket as before, and as a keyed comment on the internal item, with the links back to the ticket and the GitHub issue |

**On either side:**

- *The ticket is renamed or its description edited:* the next pass copies the change.
- *The ticket is reassigned to a person:* nothing changes internally. People's assignees are not mirrored, and the GitHub issue keeps going.
- *The ticket is deleted, or out of reach:* the internal item moves to Cancelled with one comment. It is never deleted.
- *The internal item is renamed:* the next pass overwrites the name.
- *The internal item is deleted:* the next pass makes it again. The ticket is the truth.
- *The internal item is given to another ghost:* that is a marker only. Who wears the session is the store's, kept for life.

**When it runs.** The tick's report step (`scripts/tickets_tick.py report`) tells the people's tracker what the ghosts did, as before. Then, for a business with `hub.mirror.from`, it sends the same outcomes to the broker's `POST /v1/hub/mirror`, at most 20 at a time. These are only the outcomes that say where a ghost's work stands (picked, a pull request, merged, closed, needs a person), never a refusal or a wait. Each carries the ghost the planner found for that item (the plan's `<kind>_ghosts`). The broker writes the item only when a field differs, and says each outcome once, by its key. A broker without the route is one warning per tick, and the people's tracker is told regardless.

**In the one place.** The company's internal project is in its tracker index like any other project ([sessions.md](sessions.md#the-tracker)). The broker's index names, for each item Plane holds as a mirror (its `external_source` and `external_id`), the external ticket by its tracker's id and whether the item is link only (its `link-only` label). The tick names the ticket by its reference and address from its own ledger lines (the Linear ledger here), so each row says `mirror_of {tracker: linear, ref: ENG-1911, url}` and the screens show it as that ticket, with its link. A mirror no ledger line names keeps its link-only mark and no reference.

**The ticket knows its item.** Once its internal item exists, the people's ticket gets one comment naming it, "The ghosts' own item for this ticket is GHOST-5 ...", with the item's link (an attachment). It goes from the broker, after each pass's writes, keyed by the item's reference, so Linear keeps it once however often a pass asks. The link is the lab Plane's own address, which only people on the lab's network open. A Linear that does not answer is counted in the log line (`told`, `told_present`, `told_failed` with reason codes), never a failed mirror. The work's session has no web address yet (screens open it inside the apps), so the ticket is not given one.

## The privacy rule

Company data may live in the lab; customer data never. Older tickets can mention customers by name, account or address. So the default for any business whose tracker may hold customer details is **link only**. The internal item then carries:

- the reference;
- a neutral title (`Linear ENG-123`);
- its state, ghost and dates;
- the link back.

It carries no description and no comment. The tracker's own title appears only with `titles: tracker`.

A ticket is copied in full (title and description, as plain text escaped into Plane's markup) only when **both** of these hold:

- `body: full`;
- its author is trusted. That means a user listed in `trusted_authors`, matched by the tracker's user id and never by a name, or the identity the broker itself acts as (the workspace's OAuth app, for tickets the system filed).

The rule is applied in the broker (`broker.py` `mirror_fields`), not on the runner. The store never holds a description or a comment at all.

A company whose older tickets carry customer names and addresses in their titles sets the trusted authors (its founders, its own member account and its admin agent) and neutral titles.

## The broker's route

`POST /v1/hub/mirror`, the tick's identity only, one use per token:

```json
{"source": "linear", "project": "GHOST",
 "policy": {"body": "link_only", "titles": "neutral", "trusted": ["<user id>"]},
 "items": [{"item": "<ticket id>", "ghost": "deepwire", "key": "picked/app/12", "text": "...", "links": [{"title", "url"}], "state": "group:started"}]}
```

The broker:

1. reads the tickets from the business's own Linear (`GhostMirror`: id, reference, title, description, priority, address, creator, state, and the broker's own identity);
2. applies the rule;
3. upserts the internal items in its one Plane workspace: it looks the ticket's id up (`external_id`), creates the item with a POST when Plane has none (Plane 1.5.1 serves no PUT on the list), and on a 409 for an id another tick just made, writes to that item;
4. answers `{"schema": 1, "results": [{item, key, result: mirrored | failed, why, id, ref}]}`.

It answers 404 for a business without both Linear and Plane, and 502 when one of them did not answer. The log line has counts only (items, link-only, mirrored, failed), and for failed items their reason codes with counts (`failed_why`, for example `{"upsert_405": 2}`), never a title. The tick prints the same codes after its count ("Why: upsert_405 x2."). The full rules are in [security.md](security.md#the-tracker-hubs-mirror).

## Proposals (next)

A ghost's proposal lands in the internal project's intake first. Accepting it will create the people's ticket when they work elsewhere (a Linear issue labelled `agent-filed`, through `POST /v1/linear/create`, keyed by the proposal so it is made once), or keep it internal when Plane is the tracker. Pending proposals already show under Needs you ([sessions.md](sessions.md#the-tracker)).

## Summary generator

The fixture-backed summary shows the refresh time in UTC, source health, item
counts, and blocked items. Run the fixture test from the repository root with
`python3 -m unittest discover -s tests -p test_hub_summary.py`.

For integration, `scripts/agentlib/hubsummary.py` documents the input object
for `summarise`. Pass an aware `now` to flag sources last fetched more than
24 hours ago by default. Malformed timestamp fields raise `HubDataError`
with the field name. Wiring the generator to the live refresh is tracked
under ticket 2361.

## Live widgets

The hub's first widget read from a live source is one business total: the
pull requests open across the business's GitHub organisation
(`scripts/agentlib/hubtotal.py`). It is read from GitHub's search
(`GET /search/issues`, `q=org:<org> is:pr is:open`, its `total_count`) through
this repository's GitHub client, and shows the total, when it was read (UTC)
and the source link, the same search on github.com:

```
Open pull requests: 12 · read 2026-12-19 14:05 UTC · source https://github.com/search?q=org%3Aacme-org+is%3Apr+is%3Aopen&type=pullrequests
```

A read that fails is a source error with its reason, never a zero:
`github_<status>` (an error status), `github_rate_limited`,
`github_unreachable`, `bad_answer` (no whole, non-negative `total_count`, or
not JSON) or `incomplete` (GitHub says the search did not finish, so the total
may be short):

```
Open pull requests: source error (GitHub: github_503) · tried 2026-12-19 14:05 UTC · source https://github.com/search?...
```

A real `total_count` of 0 is a healthy zero. Read it now with
`GITHUB_TOKEN=... python3 scripts/hub_total.py --org <org>` (`--json` for the
widget's fields); it exits 1 when the source failed. The tests run the real
client against a local stand-in of GitHub's search:
`python3 -m unittest discover -s tests -p test_hub_total.py`.

The second widget, **Open issues**, reads the issues open across the same
organisation through the same path (`read_issues`,
`q=org:<org> is:issue is:open`), with the same source errors and
its own source link (`type=issues` on github.com):

```
Open issues: 37 · read 2026-12-19 14:05 UTC · source https://github.com/search?q=org%3Aacme-org+is%3Aissue+is%3Aopen&type=issues
```

Read it with `python3 scripts/hub_total.py --org <org> --widget issues`.

The third widget, **Merged pull requests (7 days)**, counts the pull requests
merged across the organisation in the last seven days, through the same path
(`read_merged`, `q=org:<org> is:pr is:merged merged:>=<date>`).
The date is the read's own time less seven days, in UTC, so the source link
opens the very search it counted. It has the same source errors, the same
stale (amber) line and the same healthy zero as the other two widgets:

```
Merged pull requests (7 days): 23 · read 2026-12-19 14:05 UTC · source https://github.com/search?q=org%3Aacme-org+is%3Apr+is%3Amerged+merged%3A%3E%3D2026-12-12&type=pullrequests
```

Read it with `python3 scripts/hub_total.py --org <org> --widget merged`. Its
tests: `python3 -m unittest discover -s tests -p test_hub_merged.py`.

**Stale.** A widget shown with the time now (`show(widget, now=...)`) whose
reading is older than 24 hours (`STALE_AFTER`, the same line as the summary's)
is stale: the hub colours it amber (`TONES`: green when fresh, amber when
stale, red for a source error), keeps the total it read and says when:

```
Open issues: 37 · stale (amber): read 2026-12-19 14:05 UTC · source https://github.com/search?...
```

A failed read stays a source error however old. Without `now` nothing is
stale, so the first widget shows as before. Its tests:
`python3 -m unittest discover -s tests -p test_hub_issues.py`. Scheduling
the refresh and the summary stay with their own tickets.
