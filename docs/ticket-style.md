# Ticket style: what a ticket says, and to whom

Every ticket the system files has two readers, in this order:

1. **The person who decides.** The owner, or another member, glancing down Plane's intake, a "Needs you" card or a digest. They don't know the code, the ghost or the run. They need to know what this is, why it matters, and what yes or no leads to. They should be able to decide in under a minute.
2. **Whoever does the work.** A ghost or a person who picks it up cold. They need the files, the evidence, and a check that says when it's done.

So a ticket is a person-facing part, then a worker-facing part, then one small line for the system. The engine builds that layout from fields (`docs/tickets.md`, "The ticket shape"). Nobody writes layout by hand, ghost or person. The checks in "What the engine checks" refuse a ticket that breaks the hard rules, before it is filed.

The same standard covers everything else a person reads from the system: the Command Center's cards, sessions on every screen, digests, pull requests and comments ("Beyond tickets", below).

This page is enforced. A reviewer may cite it, and the weekly retro scores the week's new tickets against it, in code: the share that passed as filed, how many were rewritten, how many were refused and why ([schedules.md](schedules.md#the-retro)).

## The title

The title is all most people read. It names the result a person would notice.

| Rule | Why |
| --- | --- |
| **The outcome, not the mechanism.** What changes for someone, in words they use. | The reader decides on the result. How it's done goes in the details. |
| **At most 70 characters.** Aim for about 50. | Lists, boards and cards cut titles off around there. Bug trackers ask for under 60, GOV.UK for 65 at most, and a commit subject for 50; the engine refuses only past 70. |
| **Starts with a verb, as an instruction.** "Stop", "Run", "Release", "Let", "Fix". | It reads as the thing that will be done. A noun phrase ("Store slice 2c") says nothing about what changes. |
| **No code.** No file names, paths, functions, flags, backticks, `repo#12`, `ABC-12`, session ids or keys. | Code means nothing to the decider, and the worker gets it in the details. |
| **No prefixes the tracker already carries.** Not "Engine:", "Steer P2.10:", "(adoption B)" or "Proposal:". | Labels, modules and the parent item say that, and can be filtered. |
| **Plain text, exactly as typed.** `<`, `&` and quotes show as themselves, never as `&lt;`. | A title is plain text in every tracker. The engine never escapes it. |
| **One outcome.** If the title needs "and" to list several things, it's several tickets, or a parent with sub-items. | One decision per ticket. |
| **Product names are fine.** VECTOR, bromigOS, BRODEC, the Lab board. | These are names the reader knows. |

Good: "Stop the lab console's tests from failing at random" (51). Bad: "Make the lab console's other pilot tests (test_lab_tui) wait on the app, not on pilot.pause(&lt;seconds>)" (code, a raw entity, 104 characters).

## The person-facing part

Six short sections, with these headings, in this order. Each is one to three short sentences. Together they fit on one screen.

| Section | It answers |
| --- | --- |
| **What this is** | The thing, in everyday words. Name the product the reader knows. Explain any term the first time it appears. |
| **Why it matters** | What's wrong or missing, and how we know: what happened, when, how often, and who it affects. |
| **If you accept** | What happens next and who does it. What changes for the reader, or "nothing you see changes". |
| **If you decline** | What stays as it is, and what that costs. "Nothing breaks today" is a fine answer when it's true. |
| **Size and risk** | Small, medium or large, in time or lines. The risk in everyday words, and what review it gets. |
| **Who raised it** | The ghost or job, and the work it came from, in words. A link is fine here. |

A ticket a founders' call asked for has a seventh section after these, **Where this came from**, which code writes and no model ever does (`agentlib/thread.py` `where_from`): the company and the call's date, the line of the call's record, who said it and their exact words in quotes, and a link to the call's record. "Why it matters" then says why without repeating the quote. The checks below do not read it: it is the founders' words, as said.

For planned work that isn't a proposal (a roadmap item), the same sections apply. "If you accept" and "If you decline" become "If we do it" and "If we skip it".

**A decision for the owner** (money, secrets, a sign-in, a message sent outside, direction or a goal, a product call: the `never` kinds and the `always_ask` kinds that triage does not give the coordinator, [lead.md](lead.md#triage)) puts the question first:

- **The question**, in one line, ending with a question mark.
- **The options**, two or three, each with what it leads to.
- **What we recommend**, and why, in one sentence.
- **By when**, if anything waits on it.

Then the six sections as above.

## The worker-facing part

Under the heading **Details for whoever does the work**, after the person-facing part:

- **Files**: the paths the change may touch.
- **Evidence**: where it was seen (`path:line`, a run or page link, an item).
- **Done when**: one check someone can run or read. A command and what it should print, a test that shows the behaviour, a page that renders. Never "improve" or "look into". Give it in the checkable shape: who is affected, then the exact command or page action and one observable that is either true or false, as in "Affected: a founder running `bromigos connect`. Check: `bromigos connect --json`. Pass: prints `\"github\"`". The writer's acceptance contract carries the same shape, and the system runs each command line before the review (docs/how-it-works.md, "The contract's checks"). The command is one the ticket's own repository holds: a ghost works in that repository only, so `bromigos` (bromigOS's command line) belongs in a bromigOS ticket, and a ticket elsewhere names its own entry point, such as the script the command calls (`python3 scripts/doctor.py local`, [cli.md](cli.md#which-command-runs-what-here)). A ticket the system files by itself (a ghost's, a scheduled job's, a split part) with no Done when, or a blank one, never starts a ghost: it stays a proposal, rule `ghost.no-done-when`, `schedule.no-done-when` or `split.no-done-when` (`agentlib/clarity.py`, planner `ghost_start_decision`); it carries that rule even with no policy, or one that does not let its kind of ticket start, so the proposal says what would still hold it back once the policy allowed it. Grooming does not promote a ticket that runs another repository's command ([lead.md](lead.md#grooming-the-backlog), "What a ghost cannot finish"). Nor one whose own text says no ghost can take it ("Ghost-ready: no") or that it is a builder's: that goes to a builder.
- **Starting point**, if the raiser knows one.
- **Not in scope**, if a reader might think otherwise.
- **Kind** and **size in lines**.

Last, one small line: `For the system: key ghost/46401119598/author/1`. The session, depth, run and any other machine field go in the tracker's fields and the ledger, never in the text, and nothing is written twice.

## Words

From plain-language practice ("Sources"):

- Short sentences: split any over 25 words. One idea each.
- Everyday words: "use", not "utilise"; "start", not "initiate".
- Active voice: "A ghost rewrites the tests", not "The tests will be rewritten".
- Put the point first. The first sentence of each section should stand alone.
- No internal jargon in the person-facing part: tick, ledger, grant, digest, slice, depth, key, run id, gate, verify. Say what it means ("the reviewer", "the hourly check").
- Numbers as numerals; times in the business's time zone.
- Aim for a reading level a busy adult reads at a glance: grade 8 to 10 on Flesch-Kincaid. The engine refuses only the absurd (above grade 14). Formulas count word and sentence lengths, nothing else, so a score is a smoke alarm, not a goal.

**User stories** ("As a user, I want..., so that...") aren't used. They add words without facts, and "Why it matters" plus "If you accept" say the same thing more plainly. A **job story** ("When I switch worlds, I want the terminal to follow, so the desktop looks like one thing") may be used inside "Why it matters" when the situation is the point.

## What the engine checks

Before a ticket is filed, deterministically (`scripts/agentlib/ticketstyle.py`). A ticket that fails gets one rewrite (below). If it still fails, a business with `ticket_style: enforce: true` in business.yml refuses it: a ghost's ticket is `never`, rule `style`, with the reason in the tick's notes and the ticket as proposed kept in the Reviews ledger; a scheduled job's is dropped with the reason in the digest's footer. Any other business files it as it is and says so (a ghost's in the tick's notes, `below the ticket standard`; a scheduled job's in its digest's footer, `short of the writing standard`), and the lead repairs it in [grooming](lead.md#grooming-the-backlog). Bromigos does since 2026-12-22: from 16 December the refusal had thrown away 35 findings of its scheduled jobs, 24 of them only for a missing "Size and risk". A builder changed it, on the owner's direction of the day before.

- **Title**: 8 to 70 characters, one line. No backticks or HTML entities. No path, file name with an extension, `name()` call, `--flag`, `snake_case` or `camelCase` identifier, `repo#n`, `ABC-12` ref, key or session id. No prefix like "Engine:" or "Steer P2.10:" (one word, or a word and a number, before a colon).
- **Sections**: all six person-facing fields are present and at least 20 characters. No two are the same or nearly the same.
- **No internal ids in the person-facing part**: no keys (`ghost/...`, `schedule/...`), session ids (`ses_...`), run ids, uuids, "Depth:", "Key:", "Expected size:", "May touch:", shell commands (`grep`, `rg`, `pytest`, a `$ ` prompt) or paths. A reference (`bromigOS#225`, `ACME-181`) is fine in a section; never in the title.
- **Reading level**: Flesch-Kincaid grade of the person-facing part at most 14.

**The rewrite.** When a ticket fails the checks or lacks the person-facing fields, one small call to a frontier model (no tools, the ticket's fields as data) writes its title and person-facing fields, the same way the structure call shapes a proposal. Only those fields are taken: an answer that would change the files, the evidence, the size, the Done when or anything else is thrown away, and so is one that is not of the shape. The ticket is marked `rewritten`, and its details say "Written for people by: the system's rewrite pass". Where it runs, always in a job that holds no GitHub credential:

| Ticket | Where | The call |
| --- | --- | --- |
| A ghost's proposal (`OUT/tickets.json`) | the work job, right after the author's run | Claude, the same account and model, one turn, no tools |
| A reviewer's out-of-scope finding | the review job, after the verdict | the gateway, `schedule_local.structure_model` |
| A scheduled job's proposal | the model job, after the answer | the gateway's structure model (a lab-model job), or Claude (a frontier job) |

The run's log and the digest's footer say which tickets were rewritten. The lead's tickets carry the owner's own words and are not rewritten.

## Examples from our own tickets

Each one is a real ticket from BROMI, before and after. Facts, links and the key are kept. Only the words changed.

### 1. A ghost's proposal

**Before.** Title: `Make the lab console's other pilot tests (test_lab_tui) wait on the app, not on pilot.pause(&lt;seconds>)`. Body: one paragraph listing test names, then `Done when: grep -E 'pause\([0-9.]+\)' … finds nothing`, then `Filed by Professor Arc (coder), session ses_…, while working on bromigOS#225 … From: … Key: ghost/46401119598/author/1 … Kind: test. Evidence: … May touch: … Expected size: 120 changed lines. Depth: 1. labels: …; estimate: M.` and the key line again.

**After.** Title: **Stop the lab console's tests from failing at random**

> **What this is.** The lab console (the terminal screen for your lab) has a set of automated tests that wait a fixed fraction of a second and hope the app is ready. Sometimes it isn't, and a test fails even though nothing is broken.
>
> **Why it matters.** One of these tests failed at random last night and blocked a bromigOS package build, which delayed the Lab board's update by over an hour. A ghost fixed that one test. This ticket fixes the other 45 places with the same weakness, before they do the same thing.
>
> **If you accept.** A ghost rewrites those tests to wait until the app is actually ready, and proves it by running them 50 times in a row under load. Only test files change. Nothing you see or use changes.
>
> **If you decline.** Nothing breaks today. Builds will keep failing at random now and then, and each time someone has to notice and re-run them.
>
> **Size and risk.** Medium: about 120 lines in two test files. Low risk, since no product code changes. It goes through the usual review and checks.
>
> **Who raised it.** PROFESSOR ARC noticed it while fixing last night's failing test (bromigOS#225, merged as #234).
>
> **Details for whoever does the work.** Files: `lab/tests/test_lab_tui.py`, `lab/tests/test_lab_shift.py`. Done when: no test in `test_lab_tui.py` waits a fixed number of seconds, and the file passes 50 runs in a row with the CPU busy. Starting point: the `settle()` helper from bromigOS#234 can move to a shared test module. Kind: test.
>
> <sub>For the system: key ghost/46401119598/author/1</sub>

### 2. A ghost's small fix

**Before.** Title: `--help usage line omits preview --plain, --exit-code and the -v alias`. Body: "main.go:22 prints a usage summary that leaves out flags the code accepts (commands.go:183-184) and the -v alias (main.go:24), so `mehshell -h` is incomplete. Issue #6 limited its change to README.md. Done when: … Filed by Professor Arc (coder), session ses_wkgb…, while working on mehshell#6, pull request #8. From: mehshell#6, pull request #8. Key: ghost/46367030097/author/1. Kind: fix. Evidence: … May touch: main.go. Expected size: 2 changed lines. Depth: 1."

**After.** Title: **Make mehshell's help list every option it accepts**

> **What this is.** mehshell, our zsh prompt engine, prints a short help screen. It leaves out three options the program accepts: plain preview, exit code, and the short form of verbose.
>
> **Why it matters.** Someone reading the help can't find those options. The earlier docs ticket (mehshell#6) fixed only the README, so the help screen is still incomplete.
>
> **If you accept.** A ghost adds the three missing options to the help text. Nothing else about mehshell changes.
>
> **If you decline.** The options keep working. Only the help screen stays incomplete.
>
> **Size and risk.** Tiny: about 2 lines in one file. Very low risk. mehshell is public, so the change is public too.
>
> **Who raised it.** PROFESSOR ARC, while working on mehshell#6 (pull request #8).
>
> **Details for whoever does the work.** Files: `main.go`. Evidence: `main.go:22` (the usage line), `commands.go:183-184` (the flags it accepts), `main.go:24` (the `-v` alias). Done when: `mehshell --help` prints `--plain`, `--exit-code` and `-v`. Kind: fix, about 2 lines.
>
> <sub>For the system: key ghost/46367030097/author/1</sub>

### 3. A scheduled job's proposal

**Before.** Title: `Theme alacritty terminal`. Body: "alacritty has no bromigOS template. It is the most common terminal emulator without one in the baseline. A template in theme/templates/ would let `bromigos theme set` restyle its colours from palette.json. Done when: Done when `bromigos theme set` restyles alacritty. Evidence: … Kind: feature · Repository: bromigOS · Size: about 50 changed lines · Estimate: S · Goal: O7". The same title was filed a day earlier as ACME-196.

**After.** Title: **Let bromigOS worlds recolour the Alacritty terminal**

> **What this is.** When you switch worlds in bromigOS, many apps change colour with it. Alacritty, a popular terminal app, doesn't, because bromigOS has no colour template for it.
>
> **Why it matters.** Of the terminal apps bromigOS doesn't theme yet, Alacritty is the most common. Anyone using it gets colours that clash with the rest of the desktop. It counts toward the goal that bromigOS improves every week from what the community ships.
>
> **If you accept.** A ghost adds one template, so switching worlds recolours Alacritty from the world's palette.
>
> **If you decline.** Alacritty keeps its own colours whatever world is on. Nothing else changes.
>
> **Size and risk.** Small: about 50 lines. Low risk: it adds a template and touches no other app.
>
> **Who raised it.** The weekly tool-coverage job, from its list of tools people use most.
>
> **Details for whoever does the work.** Files: a new template in `theme/templates/`, colours from `palette.json`. Evidence: `data/tool-coverage.md`. Done when: `bromigos theme set` restyles Alacritty. Kind: feature, about 50 lines, estimate S, goal O7, repository bromigOS. Same as ACME-196: close one as a duplicate.
>
> <sub>For the system: key schedule/tool-coverage/46371261711/3</sub>

### 4. A coordinator's roadmap item

**Before.** Title: `Steer P2.10: broker control queue and hold on the grant`. Body: "Done when: Only reducing verbs set hold; per business; never logged. Plan: ~/build/steer-switch/PLAN.md. Roadmap item. Not ghost work: it carries no ghost-ready label."

**After.** Title: **Pass Stop and Pause on to a ghost that's already running**

> **What this is.** Today, pressing Stop on a ghost's session doesn't stop the run in progress. It only prevents more attempts, and the run can still open a pull request. This piece is the lab service that hands ghosts their access: it keeps a queue of Stop and Pause orders, and puts a running ghost's access on hold.
>
> **Why it matters.** Without it, Stop on your phone, watch or desktop is misleading. It's step 10 of 14 in "Steer phase 2". It follows the store recording the order and VECTOR understanding "stop that" in chat. The next step makes the ghost obey the hold.
>
> **If we do it.** Stop and Pause can reach a running ghost. Only orders that take access away can set the hold, each company's orders stay separate, and orders are never written to logs.
>
> **If we skip it.** Stop keeps meaning "no more attempts", and the run in progress finishes. The rest of phase 2 can't land.
>
> **Size and risk.** Size not estimated yet. Security-sensitive, because this service hands out access, but it can only take access away.
>
> **Who raised it.** The coordinator, from the Steer and switch plan (2026-11-29).
>
> **Details for whoever does the work.** Repository: agents (the broker). Scope: a control queue for the tick (pending and results), `hold` on the grant for stop and pause, hook route `GET /v1/session/control`. Done when: only reducing verbs set `hold`; per business; never logged. Depends on step 9. Plan: `steer-switch/PLAN.md`, item 10.
>
> <sub>For the system: key st-10</sub>

### 5. A decision only the owner can make

**Before.** Title: `GitHub App permissions for egress and Actions write`. Body: "Owner-only GitHub App settings change. Actions write is what the tick needs to cancel a running ghost's Actions run (Steer phase 2); the egress work needs its App permission too. Done when: The App's permission page shows the new grants accepted on each installation; the coordinator confirms the tick can cancel a test run. Plan: … Owner-only: needs [the owner's] action. Not ghost work. Roadmap item. Not ghost work: it carries no ghost-ready label."

**After.** Title: **Give the ghosts' GitHub app permission to cancel a running job**

> **The question.** Will you grant the ghosts' GitHub app two new permissions: to cancel its own running jobs, and the one the network lockdown work needs?
>
> **The options.** *Grant both*: Stop can end a ghost's job on GitHub, and the lockdown work can go ahead. *Grant only the cancel permission*: Stop works; the lockdown work waits. *Not now*: Stop stays "no more attempts", and the job in progress always finishes.
>
> **What we recommend.** Grant both. Both only let the system stop or restrict its own work.
>
> **What this is.** A settings change on the GitHub app the ghosts use. Only you can make it: it's on your GitHub account, and each installation has to accept it.
>
> **Why it matters.** Stopping a ghost properly (Steer phase 2) needs the system to cancel the job running on GitHub.
>
> **If you accept.** You approve the new permissions on the app's settings page. The coordinator then checks that a test job can be cancelled.
>
> **If you decline.** Stop can't end a job already running, and the lockdown work stays blocked.
>
> **Size and risk.** A few minutes of your time. Low risk: the new permissions cover only the system's own jobs.
>
> **Who raised it.** The coordinator, from the Steer and switch plan.
>
> **Details for whoever does the work.** Permission: Actions, write (the tick cancels a ghost's Actions run). Plus the egress work's App permission. Done when: the App's permission page shows the new grants accepted on each installation, and the coordinator confirms the tick can cancel a test run. Plan: `steer-switch/PLAN.md`.
>
> <sub>For the system: key fence-ghapp</sub>

## Beyond tickets

The same two readers, in the same order, for everything else a person reads from the system.

| Where | The person-facing part | Kept for the worker |
| --- | --- | --- |
| **A session on any screen** | A plain title, never empty and never a system label ("Tracker: BROMI" is not a session for people). One `standing` sentence: what happened and where it stands. "Reviewed twice and sent back: the lock screen would ignore a file whose name has a $ in it." | The issue, branch, run and attempt numbers, in the detail view. |
| **Needs you** | One card shape everywhere: **What it is**, **Why you**, **What was checked**, **My pick** (with its reason), then the choices and what each does ([sessions.md](sessions.md#cards)). Only what really needs that person, and one card per piece of work: a newer state replaces the card, the same failure again says "happened 3 times" instead of a new one. | The request's id and the rule that asked. |
| **A purpose line** | Under each piece of work's name: its goal and where it stands, six words each at most ("Fixing the empty input crash." "Pull request open, being checked."), and a stage the facts cap ([sessions.md](sessions.md#purpose)). | The facts behind the stage. |
| **Stuck** | Never just "Stuck". Why, in one sentence, and the next steps: retry narrower, hand to the coordinator, or drop. | The ledger lines and the last run. |
| **A review verdict** | Readable points with a severity each ("Must fix: ...", "Worth fixing: ..."). Where the reviewer scored them, a findings table: number, issue, how often, how bad, status, most harmful first ("Findings and how sure", below). | The reviewer's raw notes, in the detail view's expandable part. |
| **A diagnosis** (blocked.md, a doctor's opening, a triage reason, a cause in a CI doctor's table) | The cause, and "N% sure; what would raise it: ..." after it. | The evidence it rests on, behind the link. |
| **Digests** | Each proposal as its title and one line of why. | The ticket's details, behind the link. |
| **Pull requests** | The title as the outcome (the repository's changelog prefix where it has one, "Fixed:", "Added:"). The first paragraph says what changes for whom, in plain words. Public repositories get public-safe text only. | The receipt, files and checks below it. |
| **Comments on tickets** | One line: what happened and what's next. "Picked this up: rewriting the 45 waits, expect a pull request today." "Stuck: the reviewer turned it down twice because the tests still sleep. Next: retry with a narrower change, or hand it to the coordinator." | Links to the issue, the pull request and the run. |
| **Evidence for visual work** | Before and after pictures (renders or screenshots) a person can look at, linked from the session's detail view. | Where they're stored and their checksums. |

## Findings and how sure

Two hints for the person reading, and never a gate. Nothing that decides a verdict, a merge, a fix round, a lane or a triage decision reads them; a test holds each to that (`tests/test_verdict.py` `ScoresDecideNothingTest`, `lead/tests/test_triaging.py` `test_how_sure_never_decides`).

**A reviewer's findings.** Next to its verdict and its risk, the reviewer scores each reason that names a problem: how often it would bite once merged and how bad it would be when it does, 1 to 10 each (the answer's `findings` key, `prompts/review.md`). The engine writes a scored reason with its scores at the end, " (how often 4/10, how bad 7/10)" (`agentlib/verdict.py` `score_suffix`), so the ledger, the pull request and the board all read the same words; a reviewer cannot write that ending into a reason itself. The surfaces show one table:

| # | Issue | How often | How bad | Status |
| --- | --- | --- | --- | --- |
| the reason's number | its first sentence (`points` `plain`) | `how_often`/10, or "-" | `how_bad`/10, or "-" | open, still open, fixed or passed (`points` `status`) |

Rows go most harmful first (how often times how bad), then by number. On the pull request the system draws it under the reasons (`verdict.findings_table`). In the session store a point carries `how_often` and `how_bad` (whole numbers) only when it was scored (docs/sessions.md, `review.verdict`).

**How sure a diagnosis is.** Where a ghost or a job names a cause, it ends it with "N% sure; what would raise it: <the one check or fact that would make it surer>" (`prompts/house-rules.md`): in `blocked.md`, in a doctor's opening, in the CI doctor's table of causes, and in the lead's triage reason, where the lead's reading gives `sure` (0 to 100) and `would_raise` and the engine writes them after the reason (`lead/triaging.py` `with_hint`). A surface that wants the number reads it from the text with `(\d{1,3})% sure; what would raise it: (.+)`; it shows it as written and never sorts work or hides it by it.

## Sources

How good teams write tickets and proposals that a busy person can decide on. Read 2026-11-30.

- *Titles: the problem or outcome, short, a verb, no internal names.* Mozilla's [bug writing guidelines](https://bugzilla.mozilla.org/page.cgi?id=bug-writing.html): a summary that quickly and uniquely identifies the problem, under 60 characters, the problem and not the fix. GOV.UK, [clear titles](https://guidance.publishing.service.gov.uk/writing-to-gov-uk-standards/writing-guidelines/clear-titles/): 65 characters or less, unique, plain words instead of internal names. Linear, ["Write issues, not user stories"](https://linear.app/method/write-issues-not-user-stories): titles easy to scan on a list or board. Git's [commit summary line](https://git-scm.com/docs/git-commit) and Chris Beams, ["How to write a Git commit message"](https://cbea.ms/git-commit/): 50 characters, 72 the hard limit, the imperative mood.
- *Problem first, then the proposal, how we know it worked, and non-goals.* Kubernetes' [bug](https://github.com/kubernetes/kubernetes/blob/master/.github/ISSUE_TEMPLATE/bug-report.yaml) and [enhancement](https://github.com/kubernetes/kubernetes/blob/master/.github/ISSUE_TEMPLATE/enhancement.yaml) forms ("What would you like to be added?", "Why is this needed?") and its [KEP template](https://github.com/kubernetes/enhancements/tree/master/keps/NNNN-kep-template) (Summary, Motivation, Goals, Non-Goals, Proposal, Risks). The Rust [RFC template](https://github.com/rust-lang/rfcs/blob/master/0000-template.md) (Summary, Motivation, Drawbacks, Alternatives). GitHub's [issue forms](https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/syntax-for-issue-forms): required fields, rendered by the tracker rather than formatted by hand.
- *Pitches and appetite.* Basecamp's Shape Up, ["Write the Pitch"](https://basecamp.com/shapeup/1.5-chapter-06): Problem, Appetite, Solution, Rabbit holes, No-gos. Our "Size and risk" is the appetite, and "If you decline" is the cost of the status quo. Basecamp, ["How we communicate"](https://basecamp.com/guides/how-we-communicate): "If you have to repeat yourself, you weren't clear enough the first time."
- *Decisions.* Michael Nygard, ["Documenting Architecture Decisions"](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions): context, decision, status, and every consequence, not only the good ones. [MADR](https://adr.github.io/madr/): the problem, the options considered, the outcome. Our owner's-decision form is these, made short.
- *Done when.* Atlassian, [acceptance criteria](https://www.atlassian.com/work-management/project-management/acceptance-criteria): clear, concise, testable statements of the outcome, not the implementation, in language everyone reads the same way.
- *User stories and job stories.* Linear (above) on user stories as ritual. Intercom, [job stories](https://www.intercom.com/blog/using-job-stories-design-features-ui-ux/): start from the situation, not a persona. Atlassian, [user stories](https://www.atlassian.com/agile/project-management/user-stories).
- *Machine-written, read by people.* GitHub's Copilot coding agent [titles a pull request by its task](https://github.blog/changelog/2025-10-16-copilot-coding-agent-uses-better-branch-names-and-pull-request-titles) and [follows the repository's template](https://github.blog/changelog/2025-11-05-copilot-coding-agent-now-supports-pull-request-templates/). Devin's [default body](https://docs.devin.ai/integrations/pr-templates) is one summary "for a reader who hasn't seen the diff", with the session added by the system. OpenAI's [Codex](https://openai.com/index/introducing-codex/) cites logs and test output as evidence and says what it is unsure of. [Renovate](https://docs.renovatebot.com/configuration-options/): a fixed layout from fields, and a footer saying which bot wrote it. [AGENTS.md](https://agents.md/): instructions for agents kept apart from what people read.
- *Plain language.* GOV.UK, [clear language](https://guidance.publishing.service.gov.uk/writing-to-gov-uk-standards/writing-guidelines/clear-language/) (split sentences over 25 words, active voice) and [clear structure](https://guidance.publishing.service.gov.uk/writing-to-gov-uk-standards/writing-guidelines/clear-structure/) (the most important thing first). The Home Office, [readability](https://design.homeoffice.gov.uk/accessibility/written-content/readability): a reading age of 9, even for specialists. US federal [plain language guidelines](https://digital.gov/guides/plain-language): one idea in each sentence.
