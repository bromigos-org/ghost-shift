# Decision records

One decision per file, in the decider's words, so that a ghost, the reviewer and a person read the same judgement before changing the area it covers. The code says what the system does. A record says what someone decided it should do, and that cannot be rebuilt from the code.

## The format

```markdown
# 20261129-000000 — Ghosts write code with the best model

Status: accepted (the owner, 2026-11-29)

The decision in one or two plain sentences, in the decider's own words where we have them ("quoted").

Where it lives: the file or setting that carries it out.

Should flag: <owner>/<repo>#<PR number>

Should pass: <owner>/<repo>#<PR number>
```

For each new company decision, including one that supersedes an existing record, replace the two placeholders with references to distinct past merged pull requests. Choose one the proposed decision should flag and one it should pass. The [Experiments job](../schedules.md#the-experiments) must use both examples to replay the reviewer with and without the proposed decision before it takes effect.

- **One decision per file.** The file is `<id>-<slug>.md`, and its first line is `# <id> — <the decision>`.
- **The title is the decision itself, not the topic.** "Public repositories are in scope", not "Public repositories".
- **The id is a timestamp, `YYYYMMDD-HHMMSS`, in UTC,** when the record was written. Numbers like `0073` clash when two branches add a record at once, and timestamps do not. The records seeded from older docs carry the day the docs give and a time of `00000N`, because the hour was never written down.
- **Status says who decided it and when:** `accepted (<who>, YYYY-MM-DD)`, or `superseded by <id> (<who>, YYYY-MM-DD)`. "Who" is a role (the owner, the coordinator, the lead), never a private name.
- **A few lines of why, at most, and only what was said or written.** No guessed reasons, no list of alternatives, no filler. If the why was never written, leave it out: a record with no why is better than one with an invented why.
- **Never rewritten.** A changed decision gets a new record with a line `Supersedes: <old id>`. In the old record, only the status line changes, to `superseded by <new id> (<who>, YYYY-MM-DD)`. Newer decisions win: the decider has more context now. Fix a typo or a broken link if you need to, but never the meaning.

- **Routing (optional).** On lines of their own after the status: `Applies to: repos agents, brodec; paths scripts/agentlib/**, docs/*.md; kinds fix, docs` names the runs the record is for (each facet it names must match: a repository by name, a changed path by one of its patterns, `**` any depth and `*` within one folder, a ticket kind), and `Depends on: <id>, <id>` the records it builds on. A record with no `Applies to:` applies to every run. A run loads the records that apply to it and the ones they depend on, one level (`decisions.route`), never a deeper tree. The gate reviewer of a work run is shown only those, for the change's repository and the paths it changes (`work.py`, the verify job; the ticket's kind is not known there yet, so a `kinds` facet matches every review), and its line in the `Reviews` ledger says how many it was shown (`records=<n>`) and which, by id ("Decision records shown: ..."), for the tokens-per-review report. A writer (`work.py` `writer_decisions`, the prepare job) is given the records that apply to its repository and to the paths its ticket may change (the lead's scope, when it set one, matched glob to glob by their stems; else every path), whole in at most 16 KB, the company's from the control repository's default branch and the repository's own from its default branch (never the agent's branch), and every other record in force listed by id, title and what it applies to (at most 8 KB), so a record the routing left out is still known by name.

- **Citations (optional).** `Cites: scripts/agentlib/ladder.py:40-80, docs/lead.md` on a line of its own after the status names the code the record is about: paths from the repository's root, each with an optional line or range, at most ten. A record about code is checked against that code: the linter refuses a cited file that is gone or a cited line past its end, and the shift doctor's `decision_records` check files a ticket on VECTOR's lane for each record in force whose cited code changed after the record was written (GitHub's day of the path's last commit against the record's date), to be read again and re-cited or superseded.

`tests/test_decisions.py` holds every file here to this shape and lints the set (`decisions.lint`): the name, the heading, the status line, the routing and citation lines' shape, unique ids, every `superseded by` and `Depends on` naming a record that exists, no dependency cycle, no record over 4,000 characters, every cited file and line present in this repository, and no orphan: a record for this repository alone (no `repos`, or only this one) whose `paths` match no file here, so no run would load it. The shift doctor runs the same lint on the default branch every day (`decision_records`).

## Clauses

Each clause of a record has a stable id (control#1298, GS-473): the record's id, a dot and the clause's number in its body, `20261202-210000.3`. A clause is a numbered or bulleted item with the lines that continue it, or a paragraph; a heading, a `Supersedes:` line and a blank line are not clauses (`decisions.clauses`). Because a record is never rewritten, a clause's number never moves.

- **Shown to every run.** The DECISION RECORDS blocks the writer and the gate read start each clause with its number, `[c3]`.
- **Marked by the gate.** When a clause settled a point of a change, or led its author wrong, the gate writes `[<clause id> helped]` or `[<clause id> misled]` in the reason about that point (`prompts/review-decisions.md`). A mark never changes a verdict.
- **Counted.** `decisions.tally` counts the marks in the Reviews ledger, one per verdict. The corrections job gets the week's counts in `_corrections.json` (`clauses`, the most misled first), so its proposed edit to a record names one clause.
- **Changed one clause at a time.** `python3 scripts/decision_records.py delta <clause id> --text-file <new words> --id <new id> --who <who decided> --date <day>` writes the record that supersedes the old one with that clause alone changed and every other line as it was, and turns the old record's status line to `superseded by`. Code makes the edit; no one rewrites a whole record to change one clause.
- **Seen with their counters.** `python3 scripts/decision_records.py page --counts _corrections.json --out records.html` writes the records in force as a page: each clause an element whose `id` is the clause's id, with how often the gate said it helped and misled beside it.

## Who reads them

- **Ghosts.** The work prompt tells every ghost to read the records for the area it changes, in the repository it works on, before it changes anything (`prompts/work-new.md` and `prompts/work-fix.md`, step 1). If the task contradicts a record, the ghost writes `blocked.md` naming the record's id, and a person decides.
- **The reviewer.** The verify job gives the gate reviewer the data block DECISION RECORDS (`prompts/review-decisions.md`, `agentlib/decisions.py` `sources_block`) from two sources:
  - **the company's own records**, in this control repository's `docs/decisions/`, for the review of a change in **every** repository of the company. They are read from the job's checkout of this repository, and only when the run is on this repository's default branch (the ref it runs on against the default branch its event names; `work.company_decisions`): a run dispatched on any other branch gets none. They never leave the private side: the reviewer is told not to quote them, and in a public repository the comment on a contradicted record names it by id only.
  - **the repository's own records**, from its default branch as the verify job fetched it (`refs/remote/default` of its bare repository; `work.base_decisions`): the folder its projects.yml entry names (`decisions:`), else `docs/decisions/`, else `.agents/decisions/` (the first that holds a record). `.agents/decisions/` is for a repository whose `docs/` is published as a documentation site, where internal records must not go.

  Neither source can be added to by a change under review: the agent's commits arrive in a bundle fetched into a ref of their own, which no record is ever read from, and the control repository is never a ghost's to change. When they do not all fit in the block's size (48 KB), the company's records are kept first, newest first, then the repository's newest; each record whole or not at all, and the ones left out are listed by id and title (a record not shown in full cannot be contradicted). A repository record with the same id as a company record is left out. A change that goes against a record that is still in force gets the finding "contradicts decision <id>" (the answer's `contradicts` key). That finding is not an ordinary request for changes: no fix round follows. The issue gets a comment and the `blocked` label, which puts it in Needs you as a card: either a new record supersedes the old one, or the ticket is changed.
- **People** read them here, and on any screen that links them.

## Adding one

- **A person:** write the file in a pull request: the id is the time now (`date -u +%Y%m%d-%H%M%S`), and the title is the decision. Quote the decider. If it replaces a record, change that record's status line to `superseded by <new id>` in the same pull request.
- **The lead**, when the owner states a decision in chat: it files a ticket for this repository whose body quotes the owner's words exactly. The ticket's kind is `docs`, and its path is `docs/decisions/<id>-<slug>.md`. A ghost writes the record from that quote and nothing else, and the gate reviews it like any change. The reviewer turns down a why that is not in the quoted words.
- **A ghost** never records a decision of its own. Its judgement calls go in its receipt's `decisions` (what it chose, why, how to undo it), and a person may turn one into a record.

## Not here

Decisions about a product's own code belong in that product's repository, in its own `docs/decisions/` (or the folder its projects.yml entry names, or `.agents/decisions/`). A public repository's records are public: never a private decision, an internal ticket id, a lab host name or a person's name there. A ruling that holds for the whole company, or one that must stay private, goes here in the control repository: it reaches the reviewer of every repository's changes, public ones included, without being published.
