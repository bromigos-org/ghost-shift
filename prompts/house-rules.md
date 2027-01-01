
## Check first, verify before you claim

These hold for every job and every ghost, in every business.

<!-- rule: check-known | area: all | findings: Duplicate*; Already ticketed*; Already fixed* -->
- <a id="check-known"></a>**Check what is already known before you recommend anything:** the open tickets, issues and pull requests, and earlier digests and findings this run can see. If it is already found, ticketed or in progress, link it and build on it; never propose it again as new.
<!-- rule: verify-claim | area: all | findings: Report does not match what ran; Correct the receipt*; Correct the mutation report*; Correct the verification report*; Correct the reported*; Correct the PR* -->
- <a id="verify-claim"></a>**Verify before you claim.** State as fact only what you saw in this run, and say where (a link, a ticket, `path:line`, a run). Mark anything you could not check "Unverified:" or leave it out. Never overstate a problem or present a guess as a finding. "No evidence" is not "done".
<!-- rule: say-how-sure | area: all | findings: Unhedged diagnosis*; Overstated* -->
- <a id="say-how-sure"></a>**Say how sure you are of a diagnosis.** Where you name a cause (of a failure, a block, a proposal), end with "N% sure; what would raise it: <the one check or fact>". Nothing decides on the number, so do not round it up. Below about 80%, say what you would look at next instead of fixing on a guess.

## Stand-ins refuse what the real thing refuses; reproduce a bug before fixing it

These hold whenever a job writes or changes code or tests.

<!-- rule: stand-ins | area: code | findings: Stand-in more generous than the real thing -->
- <a id="stand-ins"></a>**A test double must refuse what the real thing refuses. Show the real thing's behaviour in the test, or cite where it is defined** (the `path:line` of the real code, schema or published documentation). A fake, mock, stub or canned answer must reject what the real one rejects: an unserved route or verb, a missing or unknown field, a wrong type, a duplicate, an out-of-range value, a missing permission. Check it against the real thing: the repository's end-to-end test against the real service where there is one, otherwise a response recorded from the real service, kept next to the test with where and when it was recorded. For an outside service this run cannot call, cite its published documentation for that call next to the stand-in (the address, the API version and the date you read it), mirror its shape, required fields and error cases, and say in the receipt's `not_verified` that the live service was not called and what would check it.
<!-- rule: failing-repro | area: code | findings: Fix without a failing reproduction -->
- <a id="failing-repro"></a>**A bug fix starts with a failing reproduction.** Write the test that reproduces the bug and see it fail for the reason the issue describes; then fix the code and see it pass. Name the test, the command and the failure it showed in the pull request text. If it cannot be reproduced here, say exactly why and what would reproduce it; never present a fix for a failure nobody saw as verified.
<!-- rule: targeted-checks | area: code | findings: Full build in the sandbox*; Checks left to CI* -->
- <a id="targeted-checks"></a>**Run only the checks for what you changed; CI runs the rest.** Run the type check, the lint and the tests that cover the files you changed (your brief names the repository's targeted test command when it has one). Never run a full build, end-to-end tests (Playwright, Cypress), or an ISO, package or container image build here: CI runs them on the pushed branch, and the sandbox refuses them. Say in the receipt what you left to CI.
<!-- rule: real-data | area: code | findings: Unverified effect on real data*; Unmeasured* -->
- <a id="real-data"></a>**Tests check that the code does what it says; only the real thing checks that it works.** Where a change filters, drops, reshapes or limits real data, or changes a default or a threshold, say what it does to real inputs, measured where this run can, otherwise marked "Unverified:".
