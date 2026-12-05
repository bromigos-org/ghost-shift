# Ghosts on the shift

Every session the fleet runs wears a **ghost**: a character of the public roster, whose portrait, talk pack and voice every screen shows instead of a plain mark. The phone, the watch, the Lab board, the desktop and the terminal all show the same ghost for the same session, because they all read it from one place: the start lines in the `Runs` ledger.

It is display data. **Nothing decides by it.** The planner computes it only to write it down; whether work starts, which account it gets, what is reviewed and what merges are all exactly what they would be without it (the tests hold a plan with ghosts and one without to the same actions). The planner reads nothing of the session store to do it (`tests/test_sessions_boundary.py`).

## The two files

| File | What it is |
|---|---|
| `ghosts/public-index.json` | The identity index: `{identity_version, ghosts: [{id, callsign, role, specialties, voice_use}]}`. Generated in the platform repository by `agents/tools/export_fleet_index.py`, which reads the public roster only, and committed here by a pull request (no repository holds another's credentials). `identity_version` is the platform commit it came from. **Only ids in this file are ever assigned.** |
| `ghosts.yml` | This business's mapping. Optional; without it the defaults below apply. Read by `scripts/agentlib/config.py` `parse_ghosts`, strictly: unknown keys are errors, and **an id that is not in the index is refused** wherever it is named. |

To refresh the index: in a checkout of the platform repository on its main branch, `python3 agents/tools/export_fleet_index.py --out <this repository>/ghosts/public-index.json`, then open a pull request with the file. A change to the index or to `ghosts.yml` affects new sessions only.

```yaml
roster: public          # the only index this repository holds
lead: vector            # runs the shift; never put on a session
pool: rotate            # rotate | pinned-only
pins:
  review:
    gate: revolver_lynx # the gate reviewer's seat always wears this ghost
    second: tsarina
  schedule:
    ci-doctor: failsafe
roles:                  # narrow a role to the ghosts listed
  coder: [fandroid, redline]
kind_roles:             # the lead's task kind -> the role (default coder)
  docs: scribe
work_roles: [coder, tester, ci_doctor]   # the roles whose ghosts write code (the default, plus kind_roles'):
                        # an item assigned in the tracker to a ghost of another role never starts a work run
exclude: [koschei]      # never on this shift
```

## Who gets which ghost

For one session or seat, in this order:

1. **A pin** for the job (`pins.review.gate`, `pins.review.second`, `pins.schedule.<id>`).
2. **The role map**: the ids `roles.<role>` lists.
3. **The registry**: the ids whose `role` in the index is the role.
4. **Rotation** over the rest of the roster.

`pool: pinned-only` stops after step 2: a seat with no pin and no listed ghost has none. Within a step the candidates are put in id order and the first is taken from the position `SHA-256("ghost.assign.v1|" + tenant + "|" + session id) mod n`, going round past any ghost already on another in-flight item (a run in progress, an open pull request of the agents, or a start this same tick). A step whose candidates are all busy gives way to the next; when no step has a free one, the first step's choice stands. `tenant` is the broker's name for the business (`bromigos`) and the session id is the store's anchored `ses_…` id ([sessions.md](sessions.md#ids)), computed by `scripts/agentlib/ghosts.py` with the documented derivation.

| Session or seat | Role or pin | Notes |
|---|---|---|
| a fleet task (new, fix, restart, hand-over) | `kind_roles[<the lead's task kind>]`, else `coder` | **Kept for life**: a fix run, a clean restart and a hand-over wear the ghost on the session's first start line, until the ladder hands it to another model family (below, "A hand-off") |
| a tracker item (Plane, Linear) | the ghost a person assigned it to (`assigned_by: pin`), else the steps above | Put on when the tick files it and written into the tracker's ledger line, so the item is told who picked it up; the first start line wears it ([plane.md](plane.md#ghosts-in-plane)) |
| review seat `gate` | `pins.review.gate`, else `reviewer` | Never the session's own ghost |
| review seat `second` | `pins.review.second`, else `reviewer` | Never the gate's ghost, never the session's own |
| review seat `checks` | none | The system's own checks never wear a face |
| a schedule | `pins.schedule.<id>`, else the schedule's `ghost_role` ([schedules.md](schedules.md)), else `ci_doctor` | Always the same face: no in-flight skip |
| VECTOR's own session | `vector` (`assigned_by: pin`) | Always the lead, never rotated |
| a machine job, an interactive session | none | The owner's own work |

A session whose first start line is older than the field gets the **hash-only** assignment (the same order, without the in-flight skip): the planner writes it into the session's later lines, and the session store's backfill computes the same, so an old session gets one stable face too.

## Where it is written

| Where | Shape |
|---|---|
| The start line of a work run (`Runs` ledger), and a hand-over's | `<!-- agent-run kind=start … run=<tick> ghost=fandroid ghostby=registry -->`, after every field the planner counts; its note ends `; FANDROID on the shift` |
| A review start line | `<!-- agent-review-start … run=<tick> ghost=<gate> ghostby=<how> second=<id> secondby=<how> -->` |
| The plan | `ghost` on each `work` and `schedule` action, `ghosts: {gate, second}` on each `review` action, and `ghosts: {"repo#issue": {id, roster, assigned_by, identity_version}}` for every issue the tick knows of |
| The status feed | `ghost: {id, assigned_by}` on each entry ([status-feed.md](status-feed.md)) |
| The receipt | its last line, `_FANDROID on the shift._`, from the index, never from anything the agent wrote |
| The session store | `session.ghost` and the `ghost.assigned` event, sent by the tick from these lines ([sessions.md](sessions.md)) |

The new keys are letters only (`ghostby`, `secondby`), so a reader from before the field reads a work start line as it always did; `agentlib/starts.py` and `start_check.py` read only the fields they know, and the digest that binds a start to its dispatch covers the run's inputs, not the line's display fields.

## Four allowlists

No character outside the public roster can appear on any surface, because four separate checks each allow only the public roster: the index generator (it reads the public folders only), the `ghosts.yml` parser here (it refuses any id not in the index, and `act.py` writes into a start line only a ghost of the index), the session store (`ghost_ids`, generated from the same index, refuses anything else with `unknown_ghost`), and every client (BRODEC, bromigOS and the board render only ids in their own bundled public roster, else a plain mark).

## In the channels

The ghosts' work reads as conversation in the company's line channels ([sessions.md](sessions.md), "Work in the channels"). After each tick the session step (`scripts/session_tick.py`, `scripts/agentlib/workposts.py`) turns the same records it sends the store into posts in each ticket's thread, as the ghost on the session (its callsign and face), from the last six hours only and never on a backfill:

| What happened | The post | As |
|---|---|---|
| a start, a start again, a fix round, a clean restart | "Starting on app#7: Fix the parser.", "Back on app#7: fixing what the review found." | the writer |
| its contract | "My plan for app#7: done means ..." | the writer |
| a review start on a new commit | "Pushed abc1234 to PR #9; the reviewers are on it." | the writer |
| its pull request | "Opened PR #9: ..." | the writer |
| a verdict | "@FANDROID 2 findings on PR #9: 1) ... 2) ...", "@FANDROID approved PR #9, low risk." | the reviewer seat's ghost, to the writer |
| merged, closed | "Merged PR #9: app#7 is done." | the writer |
| stopped for a decision | "Stuck on app#7: ... (VECTOR has it now)." | the writer, to VECTOR when it is VECTOR's |
| the run's pictures | "Before and after: ..." with the renders attached | the writer |
| the ladder, VECTOR's moves | [lead.md](lead.md#messages-in-a-channel) | the writer or VECTOR |
| a message to another ghost (the Messages ledger) | "@REDLINE (a hand-over) ..." | the sender, to the receiver |
| a consult | "Asked the design judge's model (...): ... Answer: ..." (the account broker posts it as it answers) | the asker |
| its own `report` | "Work note: ..." (the store makes it) | the writer |

**Its card's edges** ([sessions.md](sessions.md), "Card edges"): a run's `ghosts` tool has `card_edges` (what this card waits on, what waits on it, its split, where it came from) and `add_dependency` (a ticket it found this work waits on or blocks, `repo#n` or `ABC-12`, with why), and the brief tells it to read the first before it starts. Display only: an edge starts and stops nothing.

## A hand-off

Another model family is another ghost (decided 2026-12-02). When the ladder's rung 2 hands a ticket to a writer of another family ([lead.md](lead.md#moving-stopped-work-on)), the tick picks a new ghost for it: one of the role, never the one on it now, never VECTOR, never one the ladder already handed this ticket to, chosen the same way every tick (keyed by the ticket and the family). The Unstick line names both (`ghost`, `from` in its JSON), the ticket's next start lines carry the new ghost with `ghostby=handoff`, and the session store puts it on the session (`ghost.assigned` with `assigned_by: handoff` and `from`, the one change to a session's ghost besides an identity correction). The card shows whom it was handed off from (an edge `handed_off_from`, [sessions.md](sessions.md), "Card edges"), the old ghost's posts stay its own, and the channel reads as the hand-off it is: "@REDLINE, handing you app#7 (GPT takes the branch): ... (rung 2 of 4)", from the ghost that stopped.

