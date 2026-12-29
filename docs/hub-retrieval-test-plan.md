# Hub retrieval test plan

Use [ticket 3015](https://github.com/example-org/control/issues/3677)
as the prerequisite for choosing the widget path and first live source.
Wait for that item to record the widget repository, revision and path,
and the remaining sources with the placeholder or fixture each replaces.
Then record the selected source and widget path in the integration change
(CR-74).

## CI command

From the control repository root, the Unit tests job runs
`bash tests/run_suite.sh tests`. If ticket 3015 locates the integration
here, add the retrieval cases in a new `test_*.py` module under `tests/`
so the job discovers them. If it locates the integration in another
repository, use that repository's existing test runner for the same cases.

The current [hub summary fixture test](hub.md#summary-generator) starts
with data that has already been retrieved. It can check summary formatting
and source health, but cannot exercise the live retrieval path.

Keep the retrieval tests offline and credential-free. Exercise the
production retrieval entry point with a stand-in at the source boundary.
Base the responses and request validation on the verified service contract.
Cite its route, method, required fields and relevant error behavior next
to the stand-in using the service code or schema, versioned API docs with
the date read, or sanitized recordings with their origin and date.

## Successful retrieval

Return a valid response containing a recognizable test item distinct from
the placeholder. Trigger the same refresh that supplies the widget.
Assert that the expected request reaches the selected source and that the
widget receives the returned item with the expected field mapping and a
healthy source state. Assert that the replaced placeholder item is absent.

## Source failure

Repeat the refresh with a failure supported by the source contract, such
as a documented unavailable response. Assert that the widget's data
marks that source as failed with the corresponding safe reason and does
not count it as a successful empty source. Compare against a valid empty
response, which should produce a healthy source with zero items. If the
refresh includes other sources, assert that a healthy source's items
still reach the widget.
