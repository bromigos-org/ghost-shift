# Contributing

Keep company configuration and credentials out of engine changes. Use synthetic fixtures and example domains in tests. Preserve isolation, permission checks, independent review, and explicit activation boundaries.

Run the tests for the changed component and record the command, result, and relevant behavior. Python tests use the standard library unittest runner; component tests may require their documented database or diagram engines. Never describe skipped integration checks as passing.

For UI changes, capture the real surface in an isolated browser or test display. Include readable narrow and wide layouts. Contributions must be compatible with the project's MIT OR Apache-2.0 licensing.
