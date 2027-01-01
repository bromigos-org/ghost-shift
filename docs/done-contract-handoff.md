# Done contract: the agents-side prompt handoff

This page hands the agents-side prompt wiring of the done contract to an
authorized builder (CR-74, CR-84). It changes no prompt itself: the files that
instruct agents are closed to ghosts, so a builder makes the edit.

## Links

Plane items are named by their key. Each one's page is
`<Plane's address>/bromigos/browse/<key>/`, the form the engine's own links use
(`item_url` in `scripts/agentlib/config.py`). Plane's address comes from the
account broker in the lab, and lab host names stay out of this repository
(`business.yml`, `tickets.plane`).

- The decision: Plane item ticket 1558
  (`bromigos/browse/ticket 1558/`), "A done contract before planning, checked
  at each milestone". The business's Harness architecture Dossier lists it
  as one of the harness improvements (a business page, so not linked here: a
  copy made for another business has no such page), and
  [control#1709](https://github.com/example-org/control/issues/1709) is where
  it was narrowed. This page does not restate or replace it.
- The ghost runtime ticket: Plane item ticket 1646
  (`bromigos/browse/ticket 1646/`), "Enforce done contracts before planning and
  block milestone progression". The runtime lives in the
  [ghost](https://github.com/bromigos-org/ghost) repository, and agents uses it
  at the commit [`ghost.lock.json`](../ghost.lock.json) pins. This PR adds the
  milestone gate to the agents harness. ticket 1646 tracks calling the gate
  during milestone execution in Ghost.
- This handoff's own ticket: Plane item ticket 1701
  (`bromigos/browse/ticket 1701/`,
  [control#4118](https://github.com/example-org/control/issues/4118)).

## The contract

1. Before planning, the Lead records a done contract: each criterion of the
   ticket, with one check for it (a command and its observable, or a page
   action and what is seen).
2. The reviewer judges the change against that same contract, criterion by
   criterion, not a contract of its own.
3. A failed milestone blocks the next one until its checks pass.

## What the harness does now

The Lead's planning code holds the contract (`lead/sizing.py`,
`lead/tests/test_done_contract.py`):

- With the Lead's `done_contract` setting on, a big ticket's plan is handed on
  only with a `contract`: 1 to 10 criteria, each with its `check` and `pass`
  line, and 1 to 6 milestones in order, each naming its criteria, every
  criterion in exactly one. Without it the plan request is `unknown`, and the
  tick keeps the ticket held for its plan, as for any plan out of shape.
- The plan reviewer reads that same contract in the plan it is given; the
  Lead's log keeps its digest, and the plan's text carries it to the ticket's
  plan receipt.
- `milestone_gate` and `may_start` open a milestone only when every check of
  every milestone before it has passed; a failed one blocks the next.
  Results are keyed by integer criterion IDs. If the result map contains
  an invalid ID, the gate treats its checks as unchecked.

The setting is off by default, because today's plan prompt does not ask for a
contract and every big ticket would wait. It is turned on in the Lead's
settings once the prompt change below has landed.

## What the builder wires here

- The Lead's plan prompt (`lead/prompts/plan.md`) asks for the `contract`
  key in the shape above, one check per criterion, before any plan.
- The reviewer's prompts read that recorded contract and report each criterion
  as met or not met by its check.
- The gate's rule is `milestone_gate` above; calling it where milestones run is
  the runtime's. The prompts only state it, so the Lead does not
  plan past a milestone whose checks failed.
- Then `done_contract: true` in the Lead's settings makes the contract
  required.

Done when: a run's brief carries the recorded contract, and the reviewer's
verdict names each of its criteria with its check's result.
