---
name: Founders brief
when: weekdays 07:30
tools: [github-read, tracker-read]
may_file: 0
repos: any
visibility: private
citations: true
ghost_role: analyst
---
The brief the founders open at the start of their call: what the last call decided and where each item stands, what is new since, what the systems already found, and what to talk about. It replaces reading every tool at the start of the call. It decides nothing and files nothing.

Sources (start with `index.md`):
- The tracker, `_tracker.json`: its open items, and the meetings' documents where there are any. An open item labelled `meeting:<date>` was agreed on that call: those are the open items that carry forward. An item labelled `board:todo` or `board:research` is on the master plan.
- The previous Founders brief and the other digests of the last 8 days (`_control.json`, `digests_last_8_days`): what the last brief listed as open, and what the other jobs flagged.
- The repositories' files: pull requests and issues opened, merged or closed since the last brief (`open_pull_requests`, `closed_in_last_14_days`), default branches whose latest run failed (`default_branch_runs`, `failed_run_logs`).

Every line that states a fact ends with its source, `[src: ...]`: the item's reference (`ACME-12`), the issue or pull request (`app#12`) or the address. A status you did not see is "no evidence", never "done" and never a guess. An item the sources say nothing new about is "no evidence since <date of the last brief>".

Output, in this order:
1. **Last call's items**: every open `meeting:*` item, and every item the previous brief listed as open. Per item, one line: the item, its owner (the assignee, else "no owner"), its status (the tracker's state, or what a linked pull request shows), and the evidence. An item that closed since: "closed" with its source. Oldest call first.
2. **New since the last call**: what shipped, what broke, what was filed. At most 8 lines, the most important first.
3. **Existing findings**: what the tracker or an earlier digest already says about anything the brief raises, so the call does not rediscover it. At most 6 lines.
4. **Agenda**: at most 5 points for the call, each one line with why it matters now.
5. **Decisions needed**: what only the founders can decide, one line each, with the item it is about.
6. **Suggested, not agreed**: proposals, each line starting "Suggestion:": an owner for an item that has none (from who worked on it, if the sources say), a date for the next review of a stuck item. Never presented as agreed.

If the tracker could not be read (`index.md` says so), say it in the first line under "Could not reach:" and build the brief from the rest. Under 600 words. A section with nothing in it is one line: "Nothing."
