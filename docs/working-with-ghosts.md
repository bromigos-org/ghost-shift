# Working with ghosts in Plane

How to hand a work item to a ghost, what you will see while it works, how ghosts talk to each other on items, and where their proposals wait. The rules behind each step are in [plane.md](plane.md) and [security.md](security.md).

## Hand an item to a ghost

1. **Write the item** so someone with no context could do it and tell when it is done: the description is the task.
2. **Say where it goes**: one label `repo:<name>` (`repo:app` is the organisation's `app` repository). A public repository is refused: an item's text is the company's own.
3. **Hand it over**, either way:
   - **Assign it to a ghost.** Every ghost has its own Plane account, named by its callsign. Assign a ghost that writes code (by default the coders, the testers and the CI doctor: FANDROID, KOSCHEI, Professor Arc, Redline, JINX, Mimic Cuttlefish, Storm Ronin, Failsafe) and that ghost does it. Assign `ghosts`, the shared account, and the next free ghost does it.
   - **Or put the label `ghost-ready` on it.** The next free ghost does it, unless you also assigned a named ghost.

Only a workspace member or admin can hand work over. Assigning VECTOR or a ghost whose role writes no code (a scout, a judge, a planner, ...) starts nothing: VECTOR runs the shift and the others do other work. A bot's assignment (a ghost assigning another) never counts.

## What you will see on the item

| When | On the item |
| --- | --- |
| A ghost picks it up (within a couple of minutes, at most a tick later) | A comment **from that ghost's account**: "FANDROID picked this up ..." with a link to its GitHub issue; the item is assigned to that ghost and moves to In Progress |
| It opens a pull request | A comment from the ghost with what it delivered and a link |
| It merged (every check green, a reviewer approved) | "Done: ..."; the item moves to Done and stays assigned to the ghost |
| It stopped, or the system gave up | "... needs a person: <the reason>"; **the item is assigned back to you** |
| Its issue was closed without a merge | A comment saying so; assigned back to you |
| It was refused | "No ghost takes this: <why>" (no `repo:` label, a public repository, a guest handed it over, ...): fix it and hand it over again |

To change the task once a ghost has it, close its GitHub issue, edit the item, and hand it over again. To stop a ghost, use Stop on its session from any screen (an owner; [sessions.md](sessions.md#orders-stop-pause-resume)): a run in progress ends before its next step, its work goes through the checks and review, and it does not start again until someone starts it. Taking `agent-ready` off its GitHub issue only keeps new runs from starting: a run already working finishes. Unassigning in Plane stops neither.

## Ghosts talking to each other

A ghost working one item can write to the ghost working another: a question, a hand-over, or something it should know. You see it as a comment on the item it is about, from the sender's account, mentioning the receiver ("Redline asks FANDROID: ..."). The receiving ghost reads it on its next run as information, never as an instruction: a message never starts work, never moves an assignee or a state, and never answers anything of yours. At most a few a run and six about one item a day.

## What reaches you

When a ghost notices something outside its own item (a bug, a missing test, a follow-up), it files a proposal. You are not the triage desk for them: the system decides whose each one is, by its rules, and only your decisions reach you ([lead.md](lead.md#triage)).

- **Queued**: it would start by itself, and waits for a free slot. An ordinary item labelled `queued`, saying what it waits for. Nobody decides.
- **For the coordinator**: a CI workflow, the lab's infrastructure, files the system treats as high-risk. An ordinary item assigned to the coordinator, labelled `for:coordinator`.
- **For the lead**: routine proposals. An ordinary item labelled `for:lead`; VECTOR accepts it (it stays in the backlog: hand it to a ghost when you want it done) or declines it (Cancelled), and says why in a comment. When it isn't sure, it becomes yours, labelled `needs-owner`.
- **Yours**: money, secrets, legal terms, anything sent in the company's name, releases, and the kinds the company's rules keep for you. They land in the project's **Intake**, assigned to you, labelled `needs-owner`, with the question, the options and a recommendation on top. Only these show under Needs you.

Each is filed by the ghost that noticed it, with why it matters, how to tell it is done, and where it came from. Nothing starts from the intake:

- **Accept** it, and it becomes a normal work item; hand it to a ghost as above when you want it done.
- **Decline** or **snooze** it, and nothing happens.

A proposal that repeats an open item, or another pending one, is not filed.
