# Live-call checklist: from a spoken ask to the board

The procedure for the first acceptance of "Heard in the call" ([desk.md](desk.md#heard-in-the-call)) in a real founders' call: a person says an ask, VECTOR's desk shows it on its board, hands it to the tracker while the call is still on, and the wrap-up reconciles it after the call ([meetings.md](meetings.md), "What was heard live"). The workflow is on main; what it has not had is a live call to measure (ticket 1282, narrowed as ticket 2469).

**Not measured yet.** Every result field below is empty until someone runs this in a real call. Offline tests (`tests/test_desk*.py`, the stand-in broker and store) show the code does what it says; they are not live evidence and never fill a field here. `tests/test_live_call_done_when.py` plays a simulated call through the whole chain (an ask on the board within one pass interval, filed within it while the call carries on or within the hold when it is the last thing said, and reconciled by the wrap-up) as the offline stand-in for this run. A field that could not be measured says why, never a guess.

## 1. Access and services

Two lists. The first is a gate: everything on it can be checked before the timed ask is said. The second is what can only be seen once the call is on or over: none of it stops the run, and a line that does not hold is written into the record as the result (it says where the chain broke), never a reason to throw the run away.

### Before the timed ask

Tick each one on the day of the call, before anyone says the ask. Any line not ticked means the run is not an acceptance run: say which, and stop.

| # | Needed | How to see it is there |
| --- | --- | --- |
| P1 | A person in the desk workflow's `allowed_actors` to start it (a workflow's own token cannot) | `gh workflow run desk.yml -f date=<YYYY-MM-DD>` starts a run ([desk.md](desk.md#a-call-from-start-to-end)) |
| P2 | The lane's desk pool and the lab's `desk` purpose on the broker (media and session grants) | Repository variables `AGENT_DESK`, `AGENT_LANE`, `AGENT_DESK_VIEW` set; the run's desk job is up and its screen paints in the live view |
| P3 | VECTOR's Workspace seat signed in on the desk, and invited on the call's calendar event | The desk doctor's `seat` and `meet` lines are green (`bromigos desk doctor --company <name>`, [desk.md](desk.md#the-desk-doctor)) |
| P4 | The speaker of the timed ask on `desk.yml`'s `people` list, by the name Meet shows | The name is in `desk.yml` |
| P5 | The lab's model gateway for the rolling pass (business.yml `review.gateway_url`, `schedule_local.model`) and the gateway key in the desk's redeem | The desk job's log, once the desk has started and before it joins the call, has `desk: live: on; what is said is turned into items on the lab's own model while the call is on`. If it says `live: the transcript is kept, nothing is extracted (` and names what is missing (`no gateway key`, `no gateway`, `no local model`), this line is not ticked. Read from the log alone: nothing has to be said in the call or shown anywhere for it. Whether a pass then reaches the model is O7, not this line |
| P6 | Meet's captions on in the call (the speaker is named only through captions or a line typed in the live view's chat; voice alone names nobody) | Captions are turned on in Meet once VECTOR has joined, before the ask |
| P7 | The wrap-up schedule on for the call (`schedules/call-wrapup.md`: `on: call_ended`, tools `meeting-read` and `tracker-read`) | The file on main has those lines |
| P8 | A signed-in member watching the live view (`AGENT_DESK_VIEW`) on a device with a clock, to time the board | The view shows the desk's screen |

### Seen during and after the call

Write each one down with when it was seen: yes or no, or the value its row asks for. A "no" is part of the result.

| # | What is observed | Where it is seen |
| --- | --- | --- |
| O1 | The board shows the ask's caption line with its speaker | The desk's board, during the call |
| O2 | The ask's card is not marked "speaker not matched" (the speaker matched `people`) | The card, during the call |
| O3 | Nobody outside the company in the call (else nothing is heard or filed, by design) | The board is not on its "Paused" holding card |
| O4 | The company's tracker (Plane or Linear) took the desk's `ticket` hand-over, at most three a call | The filed card names a tracker ref |
| O5 | The account broker and the session store took the items (`POST /v1/session/call-item`, the call's session `call:<date>`) | After the call, read the store's record of the call, `GET /v1/t/{tenant}/calls/<date>`: its `said` list has the ask's identity from `live.json` (`live/<run>.<attempt>/<n>`) with the same `state` and `ref`. Yes, no, or "not verified" when that read was not made. `desk.json`'s `live.store` never shows this: it reads `sent` when the desk had no session grant and when every retry to the broker failed, and only an older broker or store changes it |
| O6 | Meet's notes written and the wrap-up ran for the call | The call's wrap-up digest exists after the call (within the hour's `grace`) |
| O7 | The rolling pass reached the model through the gateway and came back | After the call, from `live.json`: `passes.count` (passes that came back) and `passes.failed` (passes that did not), both written down, and one of: **all came back** (count above 0, failed 0), **mixed** (both above 0: write `passes.errors` too), **none came back** (count 0: write `passes.errors`; the chain broke at the gateway). During the call, the desk job's log says `live: a pass failed` on the first failure and every tenth |

## 2. Recording the spoken ask and its first appearance

One observer keeps a clock showing seconds (the same clock for every time below) and the live view open on the desk's board.

1. **Say the ask so it can be filed at once.** One of the company's people, with captions on, says one action outright and names its owner, for example: "Action for Nick: add a dark mode toggle to the settings page." Owner, outright and a matched speaker are the three conditions for filing without a yes ([desk.md](desk.md#heard-in-the-call), step 6). Nothing reserved (money, a purchase, a secret, legal terms, sending in the company's name, a sign-in): that is never filed from a call.
2. **Note the time the last word is said** (`spoken at`), and the exact words.
3. **Note the time its card first shows on the board** under "Heard in the call" (`on the board at`). The measured delay is the difference.
4. **Note when the card says filed** and its tracker ref, and open the link on the tracker while the call is still on (`in-call ticket link`). If it waits for a yes ("no owner named", "speaker not matched", "not said outright"), write which, say "VECTOR, file <n>", and note the time of that too.
5. **After the call, read the desk's own measure** in the desk run's private result artifact `live.json` (kept one day): the item whose `quote` is the ask, its `line`, `state`, `ref`, and `seconds.said_to_screen`, `seconds.screen_to_filed`, `seconds.filed_to_started`. `said_to_screen` runs from the transcript line's time to the card shown, so it can differ from the stopwatch by the captions' own delay: write both, never one for the other. Copy no words of the call outside the private record (the fields below take times, refs and the reconciliation's outcome, not quotes).
6. **After the wrap-up**, open the call's wrap-up digest and find the ask: it should be marked "heard live in the call; handed over then: <ref>" and not proposed again. If it is under "Heard in the call, not in the record", or a second ticket was filed for the same ask, the reconciliation failed: write which. To see a second ticket, list the tracker's items labelled `meeting:<date>` (what the wrap-up files for the call carries that label; the store's record of the call lists them as `items` too): one for this ask besides the in-call ticket means it was filed twice. If the digest proposes the ask again (under "Asked for in the call, not captured anywhere") but the tracker has only the in-call ticket for it, write **proposed again**: the reconciliation missed the hand-over, yet nothing was filed twice. The offline tests show only that an ask the wrap-up does not see as handed over is proposed again under that label, never a second ticket on a real tracker.

## 3. The record

Copy this block into the call's page (the issue "Call YYYY-MM-DD: VECTOR's desk") or the ticket, and fill it in. Leave nothing blank: write "not measured: <why>" for what could not be.

```text
Live-call acceptance
call date:                     <not measured yet>
desk run:                      <not measured yet>
before the ask P1-P8 ticked:   <not measured yet>
seen O1-O7 (as each row says): <not measured yet>
spoken at:                     <not measured yet>
on the board at:               <not measured yet>
measured delay (seconds):      <not measured yet>
live.json said_to_screen:      <not measured yet>
live.json screen_to_filed:     <not measured yet>
live.json filed_to_started:    <not measured yet>
in-call ticket link:           <not measured yet>
wrap-up digest:                <not measured yet>
wrap-up reconciliation result: <not measured yet>
measured by:                   <not measured yet>
```

The reconciliation result is one of: **matched** (the digest names the in-call ticket and files nothing new for it), **proposed again** (the digest lists the ask under "Asked for in the call, not captured anywhere", but the tracker has only the in-call ticket for it), **filed twice** (a second ticket for the same ask), **not in the record** (listed under "Heard in the call, not in the record"), or **missing** (the ask is not in the digest at all).
