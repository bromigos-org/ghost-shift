# Goals

Each business keeps its goals in `goals.md` at the root of its control repository: what the business is for, what this quarter is about and how to tell, what it deliberately does not do, and the rules that hold whatever the objectives are. The jobs read it (the roadmap planner ties every ticket it proposes to one of these) and cite it. Nothing a job, a ghost or the lead writes changes it: only the owner does, on a draft he says yes to.

## The file

```markdown
---
status: draft            # draft | approved: the owner's yes makes it approved
owner: <GitHub login>    # whose yes counts; one of allowed_actors
quarter: 2026-Q4         # the quarter the objectives are for
reviewed: "2026-11-29"   # the day the owner last said yes
---
# Goals

## North star
- G1: <what the business is for, one line>

## Objectives
- O1 (G1): <this quarter's objective>. Check: <how anyone can tell it is met>

## Non-goals
- N1: <what we deliberately do not do>

## Standing priorities
- P1: <a rule that holds whatever the objectives are>
```

`scripts/agentlib/goals.py` parses it strictly; anything else is an error, never mended:

| Rule | Holds |
| --- | --- |
| Front matter | exactly `status`, `owner`, `quarter`, `reviewed` (the comments above are for this page; the file carries none) |
| Body | the title `# Goals`, then the four sections, each once and in this order; nothing but blank lines between |
| Items | one line each, `- <id>: <text>`, the id's letter the section's (G, O, N, P), unique; at most 300 characters, no HTML comment |
| Objectives | `- O<n> (G<n>): <objective> Check: <check>`: a north star that is there, and exactly one ` Check: ` |
| Counts | 1 to 5 north stars, 1 to 12 objectives, up to 12 non-goals and 12 priorities |

A check is something anyone can verify from the records: a count, a run, a ledger line, a screen showing it. "Better", "faster" or "more" without a number is not a check.

## Changing the goals

Only the owner changes goals.md, and a change goes the way a drafted job goes ([lead.md](lead.md), "Jobs: the schedule kind"):

1. His words (his private chat, or the Command Center's direction bar) become a start request of kind `goal-change` for the control repository's `goals.md`, whose body is an edit (`scripts/agentlib/goalsdraft.py`): `add` an item to a section (the next free id), `change` an item's text, check or north star, `remove` one (a north star an objective still names cannot go), `quarter` to set the quarter, or `approve` the file as it is.
2. `policy.yml` decides it (`goal-change` stays in `always_ask`): the owner's own words draft it (`propose`, rule `goals.draft`); his answer to the card merges it (`start`, `goals.merge`); a member's answer merges nothing (`goals.member`); anything else is `never`. Any other `goal-change` (not the control repository's goals.md) is proposed as before.
3. The tick makes the new file from the edit and the file on the default branch, holds it to the parser, and opens a pull request on the branch `goals-draft/<request>` with this workflow's own token. The Lead ledger's line names the pull request, the file's SHA-256 and the branch.
4. The owner's yes merges exactly that file: the pull request still open, from that branch, opened by this workflow, changing goals.md alone, its text hashing to the line's SHA-256. Squashed, pinned to its head.

**Through VECTOR.** The owner says it in plain words: "add an objective: a weekly retro, done when a retro digest lands every Friday", "drop N3", "move the quarter to 2027-Q1", "the goals look right". Both of the lead's readings must say it is a `goal-change`; then both read the change against the goals the status feed carries (`goals` in [status-feed.md](status-feed.md)) and must agree on the action, the section or the item's id, the north star and the quarter, or nothing is drafted and VECTOR asks him to say it once more (the wording may differ: the frontier reading's is used). An id that is not in the file, an objective without a check or a north star, or a field the action does not take is no reading at all (`lead/goaling.py`, prompt `lead/prompts/goals.md`). When the tick reports the draft (`goals.draft`), the lead opens one card for the owner, "Goals: <the change>?", with *Yes, change the goals* and *Not now*; only owners can answer it, and it lapses after 7 days.

A merged change is the owner's yes, so the file it makes says `status: approved` and `reviewed:` that day. A goals.md that someone committed by hand with `status: draft` is the business's first draft: jobs read it and say it is a draft until the owner approves it.

The roadmap planner may suggest a change to the goals in its digest ("Suggested, not agreed"); it never drafts one.

## The goal keeper

Each business's `goal-keeper` job works toward these objectives every day, on the lab's model ([schedules.md](schedules.md#the-goal-keeper)). It never changes goals.md. A check is written in words for people; the job's `goal_checks` gives code a way to count it, one measure line per objective (`O9: digests docs-keeper in 7d at least all`). Each day code counts every objective that has one, finds what is in flight for it (tracker items, issues and pull requests that name it), picks the objective with the biggest gap, and decides how many tickets it may have (at most 3, fewer the more is in flight; a narrower part of an item in flight when 3 are). The model writes those tickets' words; code drops any that aim elsewhere and writes the objective and its number into each. An objective without a measure shows "no number" in the job's digest until someone writes one.

Bromigos counts O7, O9 and O12 by their jobs' digests and O11 by every repository's default branch being green; the other objectives have no number yet. Another company takes the job from `templates/schedules/goal-keeper.md` into its own `schedules/` and writes its own `goal_checks`.

## A copy for another business

goals.md is the business's own, like `business.yml`, `policy.yml` and `schedules/` ([new-business.md](new-business.md)). A copy writes its own, or has none: without goals.md the jobs that read goals say so and go on.
