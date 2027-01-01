# The proposal backlog after control#6953: a reading on 2026-12-27

control#7103 asks whether the backlog of proposals waiting for a ready label is still over the Shift doctor's ceiling. The ticket was narrowed by VECTOR on 2026-12-27T18:49:01Z: check control#6953 and the fixes after it, record the live count with its time from the doctor's existing check, and trace the ten oldest proposals only if the count is over 150. This page changes nothing in the engine, and no limit moved.

## What control#6953 was, and what came after it

- **control#6953**, filed by the Shift doctor on 2026-12-26 (`finding/b0f98a672a43e0ee/20261226`): "151 proposals wait for a ready label; the ceiling is 150". Its numbers line was `backlog proposed 151, for_lead 210, waiting 244, needs_person 58, ...`.
- **f43d902, #7050** (merged 2026-12-27 14:37 UTC, for issue #6953) changed two things:
  - The doctor's count (`work_flowing`, its `proposals()`) now takes the feed's own lane count. Before, it counted every entry in the feed's proposal list, and that list includes split parents (`not_yet`), which wait on their parts and never get a ready label (tests/test_doctor_proposals_split_parents.py).
  - The keeper (`KeepCards.proposal_timed_out`) now hands a GitHub proposal on the coordinator's lane to VECTOR's reading once it has waited past the `issue:proposal` timeout (14 days, counted from its filing). Before, nothing read such an issue (tests/test_keeper_coordinator_proposals.py).
- `FLOW_PROPOSED_MAX` is still 150 (scripts/agentlib/doctor.py:6723). Nothing has changed it since ticket 5138 raised it from 100 on 2026-12-23.

## The live count

**81 proposals at 2026-12-27T19:49:17Z.** That is 69 under the ceiling of 150.

- **Where it was read:** the headline of the Status issue (control#11), "Nothing needs you · 57 with VECTOR · 81 proposed · 31 working · 190 waiting". The issue was written by tick run 52157964895, and its last line is `<!-- agent-status generated_at=2026-12-27T19:49:17Z ... -->`.
- **Why that is the doctor's number:** the tick builds the headline and the feed's lanes from the same `sizes["proposed"]` (scripts/agentlib/feed.py:2879, used at :2900 and :2935). That value counts the `proposed` list without its `not_yet` split parents. The doctor's `work_flowing` returns `lanes[proposed].count` from the newest tick's feed as `backlog.proposed` (scripts/agentlib/doctor.py:6747). `check_work_flowing` files `work_flowing:proposed` only above FLOW_PROPOSED_MAX (scripts/agentlib/doctor.py:6813).
- **What the doctor itself said:** its state, kept in the `Shift doctor` issue (control#48), was written by run 52154849111 with `updated_at` 2026-12-27T18:53:14Z. That state has two `work_flowing` findings open, `work_flowing:starts` ("One merge costs 12.7 starts, over 8") and `work_flowing:needs_person` ("52 tickets are stuck or blocked"), and none for `work_flowing:proposed`. The doctor's run before the reading above therefore found the backlog within its line.
- **What could not be read here:** the tick's feed itself, which is kept as the run's artifact `sessions-input` and in the lab's mirror; the run that took this reading had no token for the one and no route to the other. The digests (for example control#7161) cut about 100,000 characters from their receipt before the `work_flowing` lines, so the doctor's numbers line is not in them either.

## The oldest ten

Not traced. The narrowed ticket asks for the trace only when the count is over 150, and 81 is not. No failure in VECTOR's triage or in expiry was looked for, so none is claimed either way.

## Checked by

tests/test_proposal_backlog_record.py reads the count and the time from this page. It builds a feed with the real planner and feed code, with the recorded count as its lane count, and runs the doctor's existing `work_flowing` and `check_work_flowing` on it. It checks three things against the code. The recorded count, at the recorded time, files nothing, while one proposal over the ceiling at that time does file. The ceiling stated here is where the check starts filing. control#6953's 151 still files. It also checks that every identifier written here in backticks (a name such as `check_work_flowing` or `KeepCards.proposal_timed_out`) is defined in scripts/.
