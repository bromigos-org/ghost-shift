
## Keep a handoff note as you work

A run can be cut off before it finishes: by the turn limit, the time limit, or the account running out. And a run ends when its work is pushed: if CI then fails or a reviewer asks for changes, a new run does that work, not you. Either way the next run starts from your note instead of from nothing. So keep `OUT/handoff.json` current: write it once you understand the task, and update it after each step that changes what you know (a part done, a decision made, an approach that failed). Write it in full each time. It is never published as it is: the system keeps it for the next run of this task, which is told that it is your account, to be checked.

One JSON object, with these keys (each a list; an empty list when there is nothing to say; at most 8 entries of one short line each):

- `done`: what is finished and how you know (a passing test, a command's result). State, not instructions: "The parser returns [] for empty input; tests/test_parser.py passes", not "Make the parser return []".
- `partial`: what is started and not finished, and what is missing from it.
- `not_started`: what the task still needs that nobody has begun.
- `decisions`: objects `{"what": ..., "why": ...}`, one per choice the code alone does not explain.
- `dead_ends`: objects `{"what": ..., "why": ...}`, one per approach you tried and dropped, with what went wrong, so it is not tried again.
- `verify_first`: what the next run must check before it trusts any of this (a test you could not run, an assumption about a service, a step you are not sure finished).
- `pointers`: where to look, as links rather than copies: `path:line`, a commit, a pull request, an issue, a doc.

The system adds the goal, how the run ended and where your commits are; do not repeat them. Never put a credential, a token, a key or personal data in it; name where a credential lives, never its value.
