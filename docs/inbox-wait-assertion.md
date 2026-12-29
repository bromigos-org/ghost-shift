# Inbox wait assertion audit

[control#4372][audit] records where the default branch tests the inbox checks
made while `ask` waits for an answer, as VECTOR's narrowing of 2026-12-21
asks (CR-74). The assertion change itself belongs to [control#3164][count]
(ticket 2427, "Count only inbox checks made while waiting"); no test file is
changed here. Links are pinned to the inspected default-branch commit
`b46f0a225d1a5116fb5cb57b2613fb6ef1958816`.

## The named file is not on the default branch

`tests/test_steer_permission_prompt.py`, the file the narrowing names, is not
in the tree at that commit, and no commit in the history this run can read
(the last 200) ever added it. Nothing on the default branch imports or
mentions it.

## The test that covers inbox checks during the wait

The test that does cover them is
[`Tools.test_no_answer_in_four_minutes_or_an_expiry_says_to_proceed_on_an_assumption`][timeout]
in `tests/test_ghosts_mcp.py`. It calls `ghosts_mcp.wait_for_answer`
(`scripts/ghosts_mcp.py`) with a simulated clock and a broker stand-in that
records every request, checks that no answer comes and that the four-minute
note appears, then counts the recorded requests:

```python
self.assertLessEqual(len(self.broker.seen), 6, "bounded by the four minutes: under the prompt cache's lifetime")
```

That is the inbox wait assertion control#3164 changes. The count reads the
whole request log. Today that log holds only inbox polls, because each test
starts with a [fresh broker][setup] and this case enters the wait directly,
without asking first. The `self.broker.seen.clear()` on the next line clears
the log for the expiry case that follows it, not for this count. Clearing the
recorded requests before the wait, so that only inbox checks made while
waiting are counted, is control#3164's change.

## Other tests of the wait, outside that change

- [`test_with_a_lead_heard_ask_waits_for_its_own_answer`][cursor]
  (`tests/test_ghosts_mcp.py`) checks that the wait skips an answer to a
  different request and polls the inbox after the last cursor (0, then 4).
- [`ToolsEndInTime`][deadline] (`tests/test_cachelife.py`) checks elapsed
  time, not the number of requests: the wait ends within the safe wait when
  every poll holds its full wait, and time spent asking the question counts
  toward the same deadline.

[audit]: https://github.com/example-org/control/issues/4372
[count]: https://github.com/example-org/control/issues/3164
[timeout]: https://github.com/example-org/control/blob/b46f0a225d1a5116fb5cb57b2613fb6ef1958816/tests/test_ghosts_mcp.py#L258-L269
[cursor]: https://github.com/example-org/control/blob/b46f0a225d1a5116fb5cb57b2613fb6ef1958816/tests/test_ghosts_mcp.py#L247-L256
[deadline]: https://github.com/example-org/control/blob/b46f0a225d1a5116fb5cb57b2613fb6ef1958816/tests/test_cachelife.py#L75-L97
[setup]: https://github.com/example-org/control/blob/b46f0a225d1a5116fb5cb57b2613fb6ef1958816/tests/test_ghosts_mcp.py#L29-L31
