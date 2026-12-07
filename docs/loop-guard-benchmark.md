# Loop guard benchmark protocol

Measure whether stopping at the first confirmed loop saves tokens and whether any cases that pass under the current guard would fail with the earlier stop.

## Run the comparison

Run all three arms on the same 30 b1 cases with a 60-step budget per run. Start each arm from a clean checkout and fresh session for each case. Use the same case inputs, model, runtime versions, other limits, and pass checks across arms.

| Arm | Behavior |
| --- | --- |
| Baseline | Disable the loop guard. |
| Redirect-first guard | Redirect at the first confirmed loop and stop if the loop recurs. |
| Stop at first confirmed loop | Use the same detector and confirmation criteria as the redirect-first guard. End the run at the first confirmed loop without sending a redirect. |

## Report the comparison

- Record the case ID, pass or fail under the case's existing checks, stop reason, and token use for every run. Score the checkout even when the guard stops the run. Flag missing measurements instead of counting them as zero.
- Report each arm's pass count out of 30 and total tokens using the same token accounting for all arms. Report the token difference between the new arm and each existing arm.
- For each existing arm, list the case IDs that passed in that arm and failed in the new arm. Report none explicitly if there are no lost passes.

The runner was removed from this repository. Implement the third arm and collect results separately in the repository that owns the runner. [Ghost source pin](../ghost.lock.json)
