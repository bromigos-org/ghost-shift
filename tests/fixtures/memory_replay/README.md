Made-up decision records for the synthetic memory replay (scripts/memory_replay.py, tests/test_memory_replay.py). None is a real record of any business: an imaginary engine's retry rule, replaced once, with records around it that the task must or must not be shown. They are in the shape docs/decisions/README.md gives a record, so the engine's own reader (scripts/agentlib/decisions.py) reads them as it reads real ones.

- 20300110-090000: failed fetches retry after a fixed 30 seconds. Replaced by 20300320-090000, and its status line says so.
- 20300320-090000: failed fetches back off, doubling from 5 seconds up to 10 minutes. Says `Supersedes: 20300110-090000`.
- 20300105-090000: in force throughout, about the same files (the task is shown it at both points).
- 20300201-090000: in force throughout, about other files (the task is never shown it).
- 20300601-090000: written after both points (the task is never shown it).
