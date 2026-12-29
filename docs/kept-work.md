# Work merged on main stays merged

CI's `Unit tests` job (`.github/workflows/ci.yml`) starts with `scripts/kept_work.py --github`. It fails a pull request whose own diff removes, in bulk, work that main merged in the 72 hours before the pull request's merge base. The message names each of those pull requests and the files their lines are removed from.

**Why it exists.** #2525 (2026-12-10) was one commit on top of main, but its files came from an older tree. Merging it removed four pull requests (#2463, #2472, #2475 and most of #2489), and every check stayed green because their tests were removed with them. #2540 put them back. A branch overwritten by a stale copy of its files looks like this, and so does a merge of main resolved in favour of the branch's old files.

**What it reads.**
1. The diff from the pull request's merge base with main to its head (GitHub's merge commit gives both).
2. The removed lines, blamed at the merge base.
3. The pull requests merged in the window, each found by the `(#n)` at the end of its squash-merge subject.

A pull request counts as lost when at least 5 of its lines are removed and those lines are at least half of what it added. A follow-up that rewrites a few lines of a recent pull request passes.

**When removing them is the point** (a replacement, a revert, a move out of the repository), the pull request's description says so in one line per pull request: `Undoes: #1234` or `Undoes: #1234 (why)`. The check then passes and lists each one with its lines and why. Only the description counts; a mention elsewhere does not. A ghost or a builder writes that line only when the removal is the point of the change, never to get past the check ([coordination.md](coordination.md#removing-merged-work)).

**Cost and limits.** It takes a few seconds: one `git blame` per file the pull request removes lines from. The job checks out 500 commits of history, about two days of merges at the 2026-12 pace. A shallow clone's oldest commit is never counted, since every older line blames to it. A branch that forked before that history is not compared; it passes with a warning. A push to main and the merge queue have no pull request to compare and pass. Run it by hand with `python3 scripts/kept_work.py --base origin/main --head HEAD [--body-file description.md]`.

Over the 400 merges before it (2026-12-10), it flagged #2525, naming exactly those four, plus three intended removals: a schedule replaced, a workflow step moved, and `harness/` moved to its own repository. Each of those three would have passed with an `Undoes:` line for the pull request it replaced.
