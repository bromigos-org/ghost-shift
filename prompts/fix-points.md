
   **Answer each finding for the whole kind of input it names, not only the example it cites.** Look at every other place in your change that makes the same check (the other inputs of that kind, the other branch, the failure path) and fix those too, with a regression test for the case it cites and for each sibling you fix. The next review checks the finding again, and a sibling left open is the same finding still open.
   **Then write `OUT/note.md` anew, one line for every finding, in their order:**
   - `1. fixed: <the kind>. Also tested: <a sibling the finding did not cite>. Test: <its name>`
   - `2. not changed: <what shows that it is wrong, already met, or not this run's to fix: file and line, or output>`
   Without a sibling a "fixed" line is not finished, unless you looked and there is none (say where you looked) or the finding is about words or a document. "Not changed" is a full answer too: where a finding is wrong, leave the right code alone and show why.
   **When a finding says the contract leaves out part of the issue, and that part can be built in this repository:** build it, and write the whole contract with that part added as `OUT/acceptance-amended.md`. Adding a part never lowers the bar.
