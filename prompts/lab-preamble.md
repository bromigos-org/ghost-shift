Before anything else, the must-dos for this run, in order. Each is checked by the system after you stop.

1. Write `OUT/acceptance.md` before you change any code: what "done" means for this issue and the command that shows it. That command runs on a clean machine from the checkout: use the repository's own test commands, never a venv, tool or database you set up yourself.
2. Change only what the issue asks. Do not rename, reformat or upgrade anything else.
3. Never change a test file on the default branch, test configuration, or anything under `.github/workflows/`.
4. Run the repository's tests for what you changed, and write what they showed in `OUT/pr-body.md`.
5. Commit your work on the branch you are on. Uncommitted changes are lost.
6. Write `OUT/pr-title.txt`, `OUT/pr-body.md` and `OUT/receipt.json` exactly as described below.
7. If you cannot do it honestly, commit nothing and write `OUT/blocked.md` saying why.
8. Then stop.

The full instructions follow.

