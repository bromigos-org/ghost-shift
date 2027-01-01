# The hand-over assignee call (control#3427)

The tracker call that would move a tracked item's assignee to the ghost a ladder hand-over gives it to. This page changes nothing in the engine: wiring the call into the planner's hand-over needs the gated planner (scripts/agentlib/planner.py) to be opened on its own ticket.

- **The call to use:** `trackers.update(line["item"], line["project"], <a new key per hand-over>, <text>, assignee=self.tracker_account(source, recipient), ghost=recipient["id"])`. Here `line` is the item's ledger line, `source` the ticket source, and `recipient` the ghost record that `handoff_ghost` (scripts/agentlib/planner.py:4584) returns.
- **The key** must be new for each hand-over, for example `handover/<repo>/<n>/<run>-<time>`, or the broker answers `present` and changes nothing.
- **The broker** already takes it: `parse_plane_updates` (broker/broker.py:3025) reads the update, and `_reassign` (broker/broker.py:5528) replaces the item's bot assignees and keeps the people.

tests/test_handover_assignee_trace.py checks the call as written here: its arguments are read by an allowlist and never run, a keyword written twice is refused before binding (as Python refuses it), the call is bound to the real `trackers.update`, and the update the real broker parser takes must name the ledger line's project and item, and have the recipient as its assignee. A code name written here without backticks, a private one such as _reassign included, must be defined in scripts/ or broker/.

## Building an update from a hand-over record

`trackers.handover_update(kind, item, project, record, assignee=...)` prepares one entry for the broker's `updates` list. Pass the item's UUID and the Plane project's UUID or the Linear team's UUID or key. The comment includes the notes and work references from the validated record. Its key contains the task and hand-over sequence, so retrying that record reuses the same key.

Pass a tracker member UUID, Linear's `app` delegate, or omit the assignee to leave assignment alone. The Plane payload names a ghost recipient as the requested comment author. The builder raises `handover.Invalid` if the comment exceeds the broker's 4,000-character limit.

## A hand-over in a work run

`scripts/agentlib/handoveract.py` connects the record, the tracker and the next run:

- **Submitting.** A run finishes its task itself whenever it can; it writes `OUT/handover.json` only when it stops anyway with work left (no time left, or a part only another role can do), beside its handoff note, and the file neither ends the task nor chooses who goes on: the system picks the next run, and `to` is advice. The file is `{"to": {"kind": "ghost" or "line", "id": ...}, "done": [...], "learned": [...], "left": [...], "work": [{"kind", "ref"}]}`. The finish job (`record_handover` in `scripts/work.py`) checks it, takes the giver from the run's start line in the Runs ledger, never from the file, refuses a ghost that is not on the roster, and links this run and its pull request. It appends the record to the task's chain as one line in the `Reviews` ledger (`<!-- agent-handover task=app#12 seq=1 run=... -->`). The task is `repo#n`, with the repository name in lower case, or the tracker key of work with no issue. If the finish job runs the same hand-over again, the record is already there and no second line is written. If someone other than the task's current holder hands it over, it is refused, and the refusal is a note on the run's record.
- **The tracker.** `handoveract.tracker_updates` turns each hand-over from the last 48 hours into one `trackers.handover_update` for the task's existing item, keyed `handover/<task>/<seq>`. The broker writes it once however often it is sent, and the assignment is left as it is. The tick's planner (`handover_updates` in `scripts/agentlib/planner.py`) calls it for each tracker source, every tick, from the Reviews ledger lines the plan already loaded: no second read.
- **The next run.** Every new or fix run of the task starts with the chain's newest hand-over (`handover_context` in `scripts/work.py`): who gave it to whom, its notes, and its work links, as a tagged data block before the issue.

tests/test_handover_wiring.py runs the whole transfer and its retry: the finish job's line in the ledger, the comment through the broker's real Plane updates route, and the receiving run's brief.
