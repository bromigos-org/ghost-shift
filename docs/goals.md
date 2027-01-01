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
| Front matter | exactly `status`, `owner`, `quarter`, `reviewed`, and optionally `order` and `decision` (the owner's words that made the file so, one line with its day; a change drafted through VECTOR clears it, being a new yes) (the comments above are for this page; the file carries none) |
| Body | the title `# Goals`, then the four sections, each once and in this order; nothing but blank lines between |
| Items | one line each, `- <id>: <text>`, the id's letter the section's (G, O, N, P), unique; at most 300 characters, no HTML comment |
| Objectives | `- O<n> (G<n>): <objective> Check: <check>`: a north star that is there, and exactly one ` Check: ` |
| Counts | 1 to 5 north stars, 1 to 24 objectives, up to 12 non-goals and 12 priorities |

A check is something anyone can verify from the records: a count, a run, a ledger line, a screen showing it. "Better", "faster" or "more" without a number is not a check.

## The order

`order` in the front matter puts the goals in the owner's order, first one first: `order: [O4, O2]`. It is optional, and each id is an objective or a north star of this file, once. It is the whole of what a ticket's goal weighs ([lead.md](lead.md#worth)): the first goal 4, the second 3, the third 2, every other goal and upkeep 1. Changing the list changes the weights, with no code. Each company's goals.md is its own founders', so is its order.

Until a company has an `order`, the order of worth decides nothing there, whatever business.yml says.

He says it in plain words, like any change here: "paying customers first, then keeping them". Both of the lead's readings must name the same goals in the same order, and it merges on his yes.

## Changing the goals

Only the owner changes goals.md, and a change goes the way a drafted job goes ([lead.md](lead.md), "Jobs: the schedule kind"):

1. His words (his private chat, or the Command Center's direction bar) become a start request of kind `goal-change` for the control repository's `goals.md`, whose body is an edit (`scripts/agentlib/goalsdraft.py`): `add` an item to a section (the next free id), `change` an item's text, check or north star, `remove` one (a north star an objective still names cannot go), `quarter` to set the quarter, `order` to put the goals in order, or `approve` the file as it is.
2. `policy.yml` decides it (`goal-change` stays in `always_ask`): the owner's own words draft it (`propose`, rule `goals.draft`); his answer to the card merges it (`start`, `goals.merge`); a member's answer merges nothing (`goals.member`); anything else is `never`. Any other `goal-change` (not the control repository's goals.md) is proposed as before.
3. The tick makes the new file from the edit and the file on the default branch, holds it to the parser, and opens a pull request on the branch `goals-draft/<request>` with this workflow's own token. The Lead ledger's line names the pull request, the file's SHA-256 and the branch.
4. The owner's yes merges exactly that file: the pull request still open, from that branch, opened by this workflow, changing goals.md alone, its text hashing to the line's SHA-256. Squashed, pinned to its head.

**Through VECTOR.** The owner says it in plain words: "add an objective: a weekly retro, done when a retro digest lands every Friday", "drop N3", "move the quarter to 2027-Q1", "the goals look right". Both of the lead's readings must say it is a `goal-change`; then both read the change against the goals the status feed carries (`goals` in [status-feed.md](status-feed.md)) and must agree on the action, the section or the item's id, the north star and the quarter, or nothing is drafted and VECTOR asks him to say it once more (the wording may differ: the frontier reading's is used). An id that is not in the file, an objective without a check or a north star, or a field the action does not take is no reading at all (`lead/goaling.py`, prompt `lead/prompts/goals.md`). When the tick reports the draft (`goals.draft`), the lead opens one card for the owner, "Goals: <the change>?", with *Yes, change the goals* and *Not now*; only owners can answer it, and it lapses after 7 days.

A merged change is the owner's yes, so the file it makes says `status: approved` and `reviewed:` that day. A goals.md that someone committed by hand with `status: draft` is the business's first draft: jobs read it and say it is a draft until the owner approves it.

The roadmap planner may suggest a change to the goals in its digest ("Suggested, not agreed"); it never drafts one.

## The goal keeper

Each business's `goal-keeper` job works toward these objectives every day, on the lab's model ([schedules.md](schedules.md#the-goal-keeper)). It never changes goals.md. A check is written in words for people; the job's `goal_checks` gives code a way to count it, one measure line per objective (`O9: digests docs-keeper in 7d at least all`). Each day code counts every objective that has one, finds what is in flight for it (tracker items, issues and pull requests that name it), picks the objective with the biggest gap, and decides how many tickets it may have (at most the job's `may_file`, 10 at Bromigos, and never more in flight than there are work slots; then only a narrower part of an item in flight). The model writes those tickets' words; code drops any that aim elsewhere and writes the objective and its number into each. An objective without a measure shows "no number" in the job's digest until someone writes one.

Bromigos counts O7, O9 and O12 by their jobs' digests, O11 by every repository's default branch being green, and O16 by the platform's daily count of outside users (`outside-users`, once the platform's count and the company's `outside_users` cloud read are on), and O18 by the platform's daily count of paying customers from live Stripe (`paying-customers`; "no number: Stripe billing isn't live yet" until billing and the company's `paying_customers` cloud read are on); the other objectives have no number yet. Another company takes the job from `templates/schedules/goal-keeper.md` into its own `schedules/` and writes its own `goal_checks`.

## The Goals page

Bromigos keeps a pinned Dossier "Goals": each objective of this quarter with its check as goals.md writes it, and "Not measured" beside each. It is a draft: it shows no live numbers, reads no tracker and no other job's digests, and nothing on it is measured yet. The daily job `goals-page` ([A job's own page](pages.md#a-jobs-own-page)) writes it from `pages/goals-page.json`, whose note and table are fixed; the job reads only goals.md and its own earlier digests, and its model writes nothing on the page. The table is copied from goals.md by hand, and `tests/test_goals_page.py` holds it to goals.md: when the owner changes an objective, the page file is changed to match.

### What the Goals page may read under the page-job guard

ticket 1187 asked which tracker and weekly digest inputs the page could read for weekly numbers. The lead narrowed it on 2026-12-15: list what the guard permits today, and leave the guard as it is. The guard is `tests/test_page_jobs.py:55-64`: a page job on the lab's model (`page: true`, `model: local`) that has `tracker-read` must name its tickets in its prompt, and `control_digests` must be its own digests only. `goals-page` is such a job (`schedules/goals-page.md:7`, `tools: [goals-read]`). It does not read the tracker, so today the guard does not apply to it. `tests/test_goals_page_inputs.py` runs the guard's own test on each case below.

| Input | Permitted? | Rule |
| --- | --- | --- |
| Weekly recap's earlier digests, `control_digests: [own, weekly-recap]`, with no `tracker-read` | **Yes.** The guard does not apply, because the job reads no tracker. Each digest comes from the last 15 days (`goals-read`) and is cut to 6,000 characters. The recap's code puts a cycle line under the summary, but the guard says nothing about whether that line survives the cut, and no test here shows it reaching the Goals job. | `scripts/agentlib/schedules.py:732`; `scripts/schedule.py:419`, `scripts/schedule.py:1894`; the cycle line `scripts/schedule.py:4646`, `scripts/agentlib/week.py:109` |
| `tracker-read`, with the prompt naming its tickets and `control_digests: [own]` | **Yes.** The job reads only the named tickets: their items, open or closed. | `tests/test_page_jobs.py:63-64`; `scripts/schedule.py:4029` |
| This week's tracker cycle (done of total) through `tracker-read` | **No.** For a lab-model page job, the read is cut to the named items. The cut drops each project's catalog, so `week.cycles` finds no current cycle. The cycle-only cut (`catalog_only`) is for a `window_days` digest, and the page branch comes before it. | `scripts/agentlib/trackerread.py:354`; `scripts/schedule.py:4029-4035` |
| `tracker-read` that names no ticket | **No.** The read would be the whole tracker. | `tests/test_page_jobs.py:63` |
| `tracker-read` together with the weekly recap's earlier digests | **No.** With the tracker, the job reads only its own digests. | `tests/test_page_jobs.py:64` |
| Today's weekly recap in full, `digests_from: [weekly-recap]` | Only with `github-read`, which also brings the repositories' snapshot. With `tracker-read`, named tickets and `control_digests: [own]`, the guard passes. But the recap runs Monday and Thursday at 16:10 and the Goals job runs daily at 06:30, so the job would find no recap of the same day. | `scripts/agentlib/schedules.py:727`; `schedules/weekly-recap.md:6`, `schedules/goals-page.md:5` |

So the guard already permits one weekly input without any change: the weekly recap's earlier digests, on a Goals job that keeps reading no tracker. The recap puts this week's cycle line under its summary, but each digest is cut to 6,000 characters, so the line may be cut off. Unverified: whether it reaches the Goals job. No permitted way exists for the Goals job, on the lab's model, to read the tracker's cycle counts directly. The job names none of these inputs yet. Adding one would change `schedules/goals-page.md` and the page's fixed note. It would also change `tests/test_goals_page.py:44-47`, which holds the job to goals.md and its own digests. None of that is done here.

## A copy for another business

goals.md is the business's own, like `business.yml`, `policy.yml` and `schedules/` ([new-business.md](new-business.md)). A copy writes its own, or has none: without goals.md the jobs that read goals say so and go on.
