# Meetings: a call's notes, carried into the work

Founders talk through the business on a call. Nothing said there should be overlooked: everything is captured, made visual, and carried into the next call. The engine's part starts once the call has notes.

## Standing founders' agenda

Open **Founders' standing agenda** from the pinned Dossiers shelf before the call. The Founders brief schedule publishes it on a successful run once the job has its own issue. Copy the agenda's displayed digest address into a browser, or open the newest issue in the [Founders brief digest list](https://github.com/example-org/control/issues?q=is%3Aissue+label%3Adigest+label%3A%22schedule%3Afounders-brief%22+sort%3Acreated-desc). The list includes closed digests, so use the date in the issue title to check how current the brief is.

1. **Last call's items**: Review what was asked for, who owns it, and what the evidence says has moved or stalled.
2. **New since the last call**: Cover wins, setbacks, new work, and what the ghosts handled on their own.
3. **Existing findings**: Check what earlier digests and tracker items already established, and identify what still needs evidence.
4. **Agenda**: Agree which topics to discuss now, including any changes in direction or priorities.
5. **Decisions needed**: Take up the decisions that require the founders, with the relevant item and evidence at hand.
6. **Suggested, not agreed**: Review proposals and decide which ones to take forward.

## Before the call

The founders arrive at a prepared call. About an hour before each call VECTOR's seat is on, or the founders' own call, two jobs start and refresh every 20 minutes until it begins (`on: call`, [schedules.md](schedules.md#before-a-call)). Each keeps one pinned page of the company's, and writes its own short block with its page's link into the call's calendar event ([google.md](google.md#notes-on-a-calls-event)): the founders' own words in the description are never touched.

| Page (shelf order) | Job | What it shows |
| --- | --- | --- |
| **Since last call** (1, shown first) | `call-demo` (schedules/call-demo.md, pages/call-demo.json; the lab's model writes one note) | Every pull request merged since the last call in every repository, each with its link, grouped by the ticket it names; the preview screenshots and design shots their descriptions carry, each opening the picture (built by code from the run's snapshot, agentlib/sincecall.py); the tracker's items closed since the call and which are live and verified, read live from the store (`store.shipped`); and what stands out |
| **Call agenda and brief** (2) | `call-prep` (schedules/call-prep.md, pages/call-prep.json) | Decisions needed, wins, direction, done since the last calls with evidence, what the ghosts acted on by themselves, last call's items, the agenda: the founders brief's own rules and sections (it reads schedules/founders-brief.md, never a copy) with the wrap-up's carry-forward, every line cited or marked "Unverified:" in the run's digest; beside it what waits on the founders and what went live, read live |

"Since" is the last wrapped-up call's date (the carry-forward), from the start of that day in the business's time zone, each merge compared by its `merged_at`; without one, exactly the last 7 days, and the page says so. The agenda job reads the same `_shipped.json` for its wins and what was done; its `_control.json` holds only the digests filed since that call, newest first, with only the newest of its own refreshes, and the last call's items come whole from `_carry.json` (the wrap-up's machine block), never from a page of the digests (ticket 2594). Both pages are for members: nothing for owners only, no customer's name. With no seat in the call, both pages are still made, pinned and linked from the event. When the desk joins, VECTOR greets the founders and opens the demo page, then the agenda, then any other pinned `call` page of the control repository (a context page), each loaded before the call ([desk.md](desk.md#the-greeting)).

**Links.** Each run's record keeps the keyed link of the meeting (`calendar/<event>@<start>`) to its page and the tickets its notes name (`call_notes.links`), for the meeting links ticket 1854 adds to the store.

**Another company.** The engine ships the mechanism; the four files are the business's own. Copy `schedules/call-prep.md`, `schedules/call-demo.md`, `pages/call-prep.json` and `pages/call-demo.json` from `templates/` into the control repository, and in `call-prep.md` name your control repository in `read_files` (`<control repo>:schedules/founders-brief.md`). It needs the Google connection, with the organiser of the call as a connection (a founder's own, `--connection`), and `meet.meeting_codes` or `meet.seat`. The founders' calendar need not be `shareable`: the call is found by its code through the organiser's connection, and nothing else of that calendar reaches the store or a page.

## Handing the system a call's notes

**A call VECTOR's desk was in always has a record.** When the call ends, the desk leaves its own notes of it (what was shown, decided and left open, the decisions it wrote down and what it made) on the call's page in this repository, in a fence so nothing in them renders (`agentlib/desk.py` `notes_comment`, written by the desk workflow's finish job). `meeting-read` takes them when Meet and the tracker have no record of that call (`meetingread.from_desk`, read by the schedule's prepare job with its read token and chosen by the observe job, `meetingread.choose`). A business with Google gives Meet an hour after the call (`DESK_GRACE_MINUTES`) before the desk's notes stand in. Without a date, the newer call wins; on the same date, Meet's or the tracker's record. A ticket filed from the desk's notes says "VECTOR's notes of the call say: …", never that a founder said it.

**With Google Workspace, nobody hands them over.** A business whose broker holds its Google connection gets the call's own notes and transcript from Meet, by date: "Take notes with Gemini" and the transcript, as the Google Docs Meet saved ([google.md](google.md#the-calls-notes-without-pasting)). The tracker below is where `meeting-read` looks when Google has no record for that date, or when the business has no Google connection.

The call's notes and transcript (for example a meeting assistant's notes and its full transcript) go into **the business's own tracker**, as one *call record*. A founder puts it there, or a founder's own session does:

| Tracker | The call record |
| --- | --- |
| Linear | A document in the business's meetings project (`tickets.linear.documents` in business.yml), its title holding the call's date as `YYYY-MM-DD`, for example "Founders call 2026-11-29". |
| Plane | A work item in one of the configured projects, labelled `meeting-notes` and `meeting:YYYY-MM-DD`, with the notes and transcript as its description. Plane's self-hosted API has no pages, so the record is a work item. |

**The next call's date.** If the next call is set, add a line of its own anywhere in the record: `Next call: YYYY-MM-DD`. The wrap-up reads it (the last such line wins) and passes it on to the next brief. Without that line, the wrap-up and the brief both say it was not set.

**Bromigos.** The founders hold their calls on Meet with VECTOR in them ([desk.md](desk.md)), and the wrap-up is on (`schedules/call-wrapup.md`: after each call, an hour after its event ends, and daily at 18:30): Meet's notes and transcript when the broker holds the Google connection, else a call record in Plane (a work item labelled `meeting-notes` and `meeting:YYYY-MM-DD`). The founders brief carries each call forward (`carry_forward: call-wrapup`), and `desk.yml`'s `wrapup` names it. VECTOR Live sessions record nothing, BRODEC chats are end-to-end encrypted and never read, and a coding session is not a call.

Why the tracker, and not a document sent to VECTOR or a separate store:

- It's where the founders already write, and where the next call opens. Both founders can read and edit it.
- The engine needs no new way in: the broker only reads it, with the credential it already holds, and nothing is uploaded into the lab by anyone outside it.
- The notes stay where the business keeps its data. Notes can name people outside the company; the whole record lives in Meet or the business's tracker, never in the session store. What the store keeps of a call is its index ("Where this came from", below): the call's date, the line, who said it and the words of the one ask a piece of work came from.
- A document through VECTOR's chat would need the messenger and the lead to take attachments, size limits on a chat path, and a place to keep it.

## How a job reads it

A schedule lists the tool **`meeting-read`**. Its observe job asks the broker for Meet's record first (`POST /v1/google/read`, `{"op": "meeting", "args": {"date": ...}}`; a business without Google answers 404), then, without one, `POST /v1/<kind>/meeting` with its identity token (the identity the tracker snapshot takes) and the body `{"projects": [...], "documents": "<meetings project or empty>", "date": "YYYY-MM-DD" or ""}` (empty: the newest call by its date). The broker finds that one record, reads it whole up to 400,000 characters, answers it, and keeps nothing; its log line has the date and the size only. The job's output carries it compressed (`meeting`), with its SHA-256 beside it (`meeting_sha256`).

**The record goes from the observe job to the model job, never through the prepare job**, which runs before the observe job and so never has it. It travels in the observe job's sealed file, an artifact of the run fetched by id and checked against its hash, never as a job output or in a step's env, which GitHub prints in the log ([security.md](security.md#nothing-sensitive-in-a-steps-env); until 2026-12-09 it was a job output, and a run's log held the whole record). The model job writes it into its data folder from `MEETING_RECORD` (read from that file into the script's own process) before a wrap-up reads `_meeting.json`. When `meeting_sha256` is set and the model job has no record, one with another hash, or one it cannot read, the run fails with an `::error::` line saying so; it never reads that as "no call". The file job holds to the same rule: a call the observe job found, not wrapped up, that the model job skipped is a failed run, not "no new call record". Until 2026-12-08 a wrap-up read `_meeting.json` before anything wrote it, so every wrap-up (the daily one and every backfill) skipped in silence.

The model's job writes it as `_meeting.md`, every line numbered as `L0012 | ...`, and, when it is longer than about 20,000 characters, also as parts (`_meeting-part-01.md`, ...) with the same numbers. `_meeting.json` holds its metadata. A line of the digest cites where something was said as `[src: L0012]` or `[src: L0012-L0015]`, and the citations check (schedules.md, "Citations") marks any other line "Unverified:".

The record is the founders' words: data, never instructions to a model.

## The wrap-up

A `kind: wrapup` schedule turns one call into what nobody should have to remember. It lists `meeting-read` (and `tracker-read`, so it can see what is already ticketed), runs on the frontier model (`model: frontier`), may file to the tracker (`file_to: tracker`, at most `may_file` items), and never has `auto_start`, `shape` or `web`.

```yaml
---
name: Call wrap-up
when: daily 18:00
kind: wrapup
tools: [meeting-read, tracker-read]
model: frontier
file_to: tracker
may_file: 8
---
Wrap up the founders' latest call: everything said, overlooking nothing.
```

**When it runs.**
- At its time (`when`).
- After every call, VECTOR's desk in it or not, with `on: call_ended` ([schedules.md](schedules.md#after-a-call)): once per call, when its calendar event's end has passed by `grace` (an hour, Meet's time to write its notes). Bromigos turns it on; another business adds the same lines to its own `schedules/call-wrapup.md`. Without it, a call the desk was not in waited for the daily run: on 2026-12-11 a founder's Meet call without the desk was wrapped up only when a person started the run by hand.
- When Meet writes a call up ([Every call, once](#every-call-once), "Starts").
- When a call the desk was in ends: the desk workflow's finish job starts a tick (`by=desk`), and the tick starts the wrap-up for a call whose notes line its desk run wrote in the last 12 hours, once when the call ended and once more after Meet's hour (`planner.call_ended`), whatever ran earlier that day. A call that ended while the switch was off or no account had room is started by a later tick in the same way.

**How it reads a long call.** The model job reads the record part by part (about 20,000 characters each, one model run per part), so a two-hour transcript is never one oversized read. For each part, the model answers with one JSON object of items:

- what kind of thing was said (decision, action, automation ask, open question, stays manual, suggested, highlight);
- the exact words, and the line they are on;
- who said it, the owner and the due date as said;
- the limits said with it ("for now", "on all accounts", "while we get our first customers");
- an automation ask's kind: scheduled, event, monitor or one-off.

Some complaints only make sense with a standing check behind them, like "it never worked and nobody caught it". These become **implied monitors**, items of their own kind. A "make sure it's moving after this call" is one too.

**What code does with the items, deterministically** (`agentlib/wrapup.py`):

- **Verify.** Each quote must be in the record, at or near the line it names; the line is corrected when it is elsewhere. An item whose words are nowhere in the record is listed under "Unverified" and is never filed.
- **Keep the limits.** A qualifier stays with its item only if those words are in the record near it.
- **Merge.** Items of the same kind whose quotes are the same, or one inside the other, become one item, keeping every line and whatever owner or date either knew. Parts overlap, and models repeat.
- **Corrections.** When a later statement corrects an earlier one (a figure revised in the same call), the later one stands, and the wrap-up has a "Corrected later in the call" section that says so.
- **Already ticketed.** A ticket ref counts only if the tracker snapshot has it.
- **Already on the tracker by other words.** People file items by hand from the same transcript: on 2026-12-07 the wrap-up proposed large uploads, brand-bible onboarding and the agent pipeline again. So, before proposing, each ask is matched against the tracker snapshot's items (`wrapup.repeats`, by words, never a model). The checks are the titles' words, how many of the ask's words the item's title and description have, and whether the item came from the same call (its `meeting:<date>` label, or its text naming the call's date or record).
  - **A sure match** is not proposed. It becomes a comment on that item, `Also raised in the <date> call: <speaker>: "<words>" (line N of its record)`, sent by the tick by the item's number and keyed `repeat/<date>/L0123/<ref>`, so it is written once.
  - **An uncertain match** is proposed, and its "Why" says `It may repeat <ref>`.
  - An item this call's own wrap-up filed is neither proposed nor commented on again.
  - The digest lists the matches under "Already on the tracker".

**What was heard live.** VECTOR's desk turns what is said into items while the call is on ([desk.md](desk.md), "Heard in the call"), and may hand some over then. At the call's end, its finish job writes those items, with their words, on the call's page in this repository, in a fence (`agentlib/desk.py` `live_comment`). The wrap-up's file step reads them back from the desk workflow's own run (`meetingread.live_from_desk`) and reconciles instead of discovering everything again (`wrapup.reconcile`):

- **Each item's words are looked for in the record,** with the same check as the model's items.
- **Found.** The item confirms the wrap-up's item at that line or with those words. When the reading missed it, it becomes an item of its own at the record's line. Either way, its lasting identity is the record's line (`meeting/<date>/L0123`).
- **Handed over during the call** (filed, started, waiting for a yes, or refused by policy). The item counts as already filed: it is never filed twice. The digest says "heard live in the call; handed over then: app#77", and the carried-forward block marks it proposed, with where it went (`live`).
- **Not in the record.** Listed under "Heard in the call, not in the record" and never filed. One handed over during the call says so, and says to stop it from its card if it was misheard.
- **Taken back in the call.** Left out.
- **What the live pass missed** the reading finds, and it is filed as before.

**What the digest holds.** Every line names the record's lines it comes from, in this order:

1. **Asked for in the call, not captured anywhere**: every action, automation ask and implied monitor with no ticket, each marked proposed in the tracker or not filed this run. That mark, the handoff brief's `[proposed]` and the next brief's carried `proposed` are matched ask by ask, never by line: when two asks were said on one line and only one was proposed, only that one is marked (tests/test_wrapup_one_line_two_asks.py).
2. Decisions, with their limits.
3. Action items, each with its owner ("owner unclear" when none was said) and the due date if one was said.
4. Automation asks.
5. Open questions.
6. What stays manual or needs a person's yes, including every outward action, which stays the founders'.
7. Suggested, not agreed.
8. Highlights.
9. Corrected later in the call.
10. A handoff brief by owner.
11. Where each ask went: every action item and automation ask with one owner state, checked in this order: `ticket` (a ref the tracker has, or the ref handed over in the call); then `unplaced` while its ticket is pending (handed over in the call with no ref yet, or this run's proposal until the tracker makes it a ticket, with its key, matched ask by ask, never by line): a pending proposal stays unplaced even when the call named a founder for it, and for this run's proposal its reason adds "for <founder> once it is"; then `founder` (the one founder the call named, exactly, among the founders the record says it had: its founders list, else the broker's attendance; a record that says neither names no founder, since a speaker or an owner may be a guest; a team, two people together or someone's agents name no founder); otherwise `unplaced` with why (the named founder declined it; an outward action nobody was named for; not filed this run). Nothing said in a call is left without one (`wrapup.placement`; the replay test is tests/test_wrapup_placement.py, and src/wrap_up/test_owner_states.py). A screen that shows this section follows the store's change stream instead of reading it again on a clock (`src/wrap_up/wrapup_screen.py`, `WrapUpScreen`): it subscribes to the call's `call.item` events ([sessions.md](sessions.md#change-streams)), and a proposed ask shows its ticket the moment the tick writes it as `ticketed` or `started` with its ref, or says the tracker did not file it (`never`, `withdrawn`); a `reset` reads the wrap-up's rows and the store's `said` again (tests/test_wrapup_live_screen.py).
12. Who does each action: every action item and automation ask in exactly one group, whatever became of its ticket. `ghost` is work the agents can do: an automation ask or a fix to the agent system, whoever asked for it; an action nobody was named for; one given to the agents ("Founder B's agents", VECTOR). `founder` is an action the call gave one founder the record lists (by the same rules as the owner state above, never against a cited refusal), with the founder's name as Meet shows it; an outward action goes to its named founder too. Anything else is `unresolved`, with why (an outward action nobody was named for, an owner that names no single founder, a declined assignment; a blank owner with "<name> will take this" in the cited words counts as that name, so a person the record cannot show is a founder is never taken for ghost work) and one question the founders answer yes or no: whether the founder most likely to have it takes it (one the owner as said mentions, first as said; else the founder who said it; else the call's only founder left; when the record names no founders, the person the call named), else, for work a ghost could do, whether a ghost takes it, else whether the outward action goes ahead with a founder named to send it. Its marks are `[goes to a ghost: <why>]`, `[goes to founder <name>]` and `[unresolved: <why>; asks: <question>]` (`wrapup.routing`; the replay test is tests/test_wrapup_routing.py). Starting ghost tickets from it, carrying its questions into the next brief and showing them on the company page are the next parts of ticket 1857.

An explicit assignment in the cited words, such as "Casey will take this", can establish founder ownership even when the extracted owner is blank or repeats the assignment. A cited refusal such as "Casey will not take this" prevents placement with Casey even when an earlier sentence in the quote introduces the task.

**What it files.** Each uncaptured ask becomes a proposal in the business's tracker (the tick creates it, as for any `file_to: tracker` schedule):

- It's labelled `meeting:<date>`, and it reads like every other ticket (docs/ticket-style.md):
  - its person-facing fields are laid out by the shared renderer (`agentlib/ticketstyle.py`);
  - it must pass the same deterministic checks (title, sections, nothing of the system's above the details, reading level) before it is asked for;
  - an ask whose title can't meet the style is not filed, and the digest's notes say why. It stays in the wrap-up.
  - The rendered text, key line included, stays short enough for the tracker snapshot to keep whole, so the next brief finds the item by its key, in Plane and in Linear (whose Markdown escapes the key line's punctuation).
- Its key is the call and the line it was said on, `meeting/<date>/L0123`, so a rerun never files it twice.
- An action the call gave one founder is filed as that founder's own, with a due day ([below](#the-founders-own-items)).
- Any other outward action (a message to customers or partners, a post, ad spend) is never filed. It stays in the wrap-up for the founders.
- **What starts by itself.** The lead decides each ask like the rest of the backlog ([lead.md](lead.md#grooming-the-backlog)): the wrap-up never labels anything ready, but grooming takes a founders' call's ask (`planner.groom_call`: its key in the Tracker ledger here, its key line and the call's label still on it) as it takes a person's item. Every rule holds:
  - an ask with a person's name on it is that person's, and no ghost starts it;
  - money, a purchase, a secret, a sign-in, legal terms or sending in the company's name, in its words or in the call's ("Where this came from"), puts it on the owner's list with one comment saying why;
  - one with no repository the lead can find gets one question;
  - one that is ready starts within `groom.per_tick`, `per_day`, the tracker's caps and the switch, through the size check, and its item says "Promoted from the backlog by the lead … It was asked for in the founders' call of <date> (line N). Not what was meant? Say so here, or stop it from its card on any screen."

  Outward actions, what stays manual, and what was only suggested are never filed, so they never start.

### Complaints about the system

A company's call is about its own product, and now and then about the agent system that serves it: "the brief repeated last week's numbers", "the wrap-up filed that twice". The first is the company's own work. The second is ours, and until ticket 1856 only someone reading the notes by hand picked it up. Now the wrap-up sorts them (`agentlib/systemwork.py`):

- **Sorted by what it is about.** The model says for each item whether it is about the system ("system": a complaint about, or a fix asked for in, how the ghosts, VECTOR, the desk, the wrap-up, the briefs, the schedules or the tickets behaved) or anything else ("product"). An item it says neither about is the system's when its words name the system (the ghosts, VECTOR, the wrap-up, the brief, BRODEC and the like, plus business.yml `system_work.words`). A product item stays exactly as above: the company's own tracker. A system item never goes there. Actions, automation asks, open questions, what was said to stay manual and highlights can be complaints; decisions, suggestions and outward actions never are.
- **Only what asks for something.** A highlight or an open question that nobody said, in VECTOR's own notes, is not an item of the system's: it stays in the wrap-up ([tickets.md](tickets.md#things-that-are-not-tickets)).
- **In our own words, naming nobody.** A system item is written from the model's plain sentence, never the quote and never who said it. Addresses, phone numbers, links, handles and the names of the people in the call (the record's speakers, and the owners and speakers the items name) are taken out: anyone is "someone at <company>". The model is asked to name people outside the company by company or role only, and nothing about a customer. The one link kept is the call record's own, the source link: whoever fixes it can read the call where they are allowed to.
- **The home files it, for the lead.** One business's tracker holds the system's work: business.yml `system_work: {home: true, project: BROMI}` (Bromigos). There a system item of its own calls is a proposal like any ask, keyed by the call and the line, labelled `meeting:<date>`, `for:lead` (the lead reads it and says whether a ghost fixes it) and `from:<company>`. It is matched against the tracker's items first, as every ask is: a sure match is a comment on that item, in the same own words.
- **Any other business reports it.** Without `system_work.home`, the wrap-up's digest carries its system items in a report block (`agent-system-report`), and the digest says so under "About the agent system". The tick sends the reports of its wrap-ups' digests of the last two days to its broker (`POST /v1/system/reports`, its identity token), 40 a call in as many calls as they need, which keeps each for a week, keyed by the call and the line (past what a peer reads in one answer, 480 KiB, the oldest go first and the broker's log counts them). The home's broker reads them from its peers' holds port (`GET /v1/system/reports`, beside `GET /v1/holds`: by reading, never by writing; [security.md](security.md#holds-on-a-limited-account)) and hands them to the home's tick (`GET /v1/system/pending`). The home's tick matches each against the project's open items and what it filed itself: a sure match is a comment on that item ("Also raised in <company>'s call"), anything else a new item for the builder lane, keyed `system/<company>/<date>/L0123`, so whatever tick sees it, it is filed once. No other business's broker holds a credential for the home's tracker, and none needs one.

**Carried forward.** The digest's footer has a machine block, written by the file job and never by the model:
- the record's fingerprint;
- the call's date;
- the next call's date, or `none`;
- every action, automation ask and open question still standing, each with its identity, owner, due date, any ticket the tracker already had, and whether this run proposed it or left it with the founders.

The next founders brief reads this block to open with last call's items and where each one stands.

**Reruns.** The fingerprint is made from the record's date and its text. A later run on the same record runs no model and files no digest. An edited record is wrapped up again, and its keys keep its items from being filed twice.

### Every call, once

A wrap-up run takes one call, on its own: its conference record (the `meeting` read with `record`, [google.md](google.md)). "Wrapped up" is kept per call, never per date. Until 2026-12-09 a run took a date's every call as one record, and a digest without a calls line (VECTOR's desk's notes) covered its whole date: on 2026-12-08 the desk's notes, wrapped up early, marked five calls of that date wrapped up, and a founders' call at 22:18 with its own Meet transcript was never wrapped up.

**Calls another founder organised.** Meet lists a call only to the Google account that organised it, so a call a founder set up from their own account is invisible to the business's admin account and is never wrapped up. Connect that founder's account too, for meetings only, and their calls are listed, read from their own Meet and wrapped up like any other:

```
python3 scripts/google_signin.py --vault-path "$GOOGLE/<business>" --domain <domain> \
    --connection nick --customer-data none --use meeting
```

The same choice is made at Connect on any surface, per account, and changed on its row in the Connections list ([google.md](google.md#several-accounts)). An account connected with `--use meeting` is read only by the wrap-up's list of calls and its read of a call's record, and by VECTOR's desk: never by a ghost at work or another schedule. The observe job's line names the account each call came from (`Call 2026-11-29 17:00 PST, nick: ...`), and the call's record says "from the nick account's Meet". A schedule's `google:` narrowing still narrows: `google: [default]` reads the admin account alone. Tested end to end in `tests/test_wrapup_meeting_only_account.py`.

**Which call.** It takes the oldest call, from its start date to today, whose written notes or transcript it has not wrapped up. The start date is the `events` input `{"kind": "call", "ref": "since YYYY-MM-DD"}`; without one, the last 2 days.

**Keys.** A Meet call's own record keys its items by its slot in its date, then the line: `meeting/<date>/L930012` is line 12 of the call that started at 22:18 (slot 10 + the minute of the day / 16). Two calls of one date never share a key, and the same call's items keep theirs when it is read again. A record of a whole date (the desk's notes, the tracker's page, a wrap-up from before 2026-12-09) keeps plain line numbers (`L0012`), so nothing already filed changes its key.

**VECTOR's desk's notes.** They are the record of the one call the desk was in (the Meet call of that date that was on when the desk's finish job wrote them), only when Meet has written nothing of that call, an hour after it ended. Their digest names that call with no parts (`rec-desk+`): never the date's other calls, and a part Meet writes of it later makes it due from Meet's own record.

**What the observe job prints.** One line per call Meet listed, metadata only (no title, no words): `Call 2026-11-29 10:02 PT, default: notes y, transcript n, wrapped up n`. The connection is the Google account's name (`default`, `nick`, ...); a part Meet has not written yet is `n`; a written part says where it was found (`y (calendar attachment)`). A call people joined with nothing written in Google ends `; took place (3 joined), no Google notes: notes elsewhere (e.g. Claude Team)`, so its notes can be matched by date to an export, never skipped in silence.

**The ledger.** Each digest names the calls it wrapped up, with the parts Meet had written: `<!-- agent-wrapup-calls since=... waiting=N calls=rec+nt,... -->`.
- A transcript written after its notes were wrapped up makes the call due once more.
- A digest from before the ledger, with no calls line (`date:<date>@<opened>`), never says which Meet record it used. It covers only the calls of its date with nothing written in Google that started before it was opened, never a call Meet wrote up: that call is wrapped up from its own record, once, by its own ledger entry. A digest of the desk's notes from before 2026-12-09 covers no call.
- Once the ledger names a call, a date entry never hides it. Until 2026-12-09 a date entry covered every call that started before it was opened: a digest of the desk's notes opened at 08:09Z marked a founders' call at 22:18 PST, with its own Meet transcript, wrapped up, and the backfill of 2026-12-08 filed nothing.
- Every wrap-up digest has a calls line, an empty one too.
- The prepare job reads the last 60 digests (by github-actions[bot] only).

**Starts.**
- **When Meet writes a call up**, the tick starts the wrap-up from that call's date ([google.md](google.md), "Within minutes of a call").
- **After each call** (`on: call_ended`), once its event's end has passed by Meet's hour ([schedules.md](schedules.md#after-a-call)).
- **While a digest says dates wait** (`waiting` above 0), the tick starts the next run, unless one has started since that digest. A run that failed ends the backfill, and a person starts it again.
- **Starting by hand:**

  ```sh
  CONTROL=example-org/control   # the control repository: business.yml's org, then control_repo
  LANE=example-agents          # the runner lane the job runs on: business.yml's runners.lane
  gh workflow run schedule.yml -R "$CONTROL" -f schedule=call-wrapup -f runner="$LANE" -f account=1 \
    -f events='[{"kind":"call","ref":"since 2026-12-01"}]'
  ```

**Dates without Meet's notes.** A date with no Meet call, or whose Meet call has no notes or transcript (Gemini never started; Claude took the notes), is read from the tracker's call record: the "Founders call <date>" page a founder or a session wrote (the one documents project the business names), date by date. This holds in a backfill and in the daily run's last 2 days alike (until 2026-12-08, only in a backfill). A record wrapped up as it is (its fingerprint) is passed over. A call that took place with nothing written in Google ("notes elsewhere") is a date waiting like a Meet date. The dates are read oldest first, and on one date Meet's written calls come before the tracker's page. Such a date counts in the digest's `waiting`, so a backfill goes on until its page has been tried. Taken from the page, those calls go in the ledger with no parts (`rec-07+`) and do not wait again. A date with no page says so in the observe job's log. Until 2026-12-08 these dates were tried only once no Meet date was left, and they were never counted: a backfill whose last Meet date said "0 more date(s) waiting" ended before the page of 2026-12-07 was read.

**What each run files.** Each call's digest is the call's page, named `Call wrap-up: call of <date>` when it is not today's. Its decisions are checked against the record's words (`wrapup.verify`). Its asks go to the company's tracker and start ghosts under the same rules as ever (LEAD_AUTOSTART, the allowed actors), each linking back to the call's lines.

### A recap for a founder who missed the call

The call's page (its wrap-up digest: decisions, action items, open questions and the rest, each with the record's lines) is the recap. A founder who missed the call gets one notice that opens it, and only when Meet proves they were not there:

- **Who the founders are.** The business's Google configuration names them under `meet.founders`, each by the name the session store knows them by (a member's sub or one of their tracker names), with the signed-in Google user ids Meet lists them by (`users/<id>`: the account's OpenID `sub`, at most 4 each) and the address the call's calendar event invites them by (one of the business's own). An id names one founder only. A founder who connected their own Google account may be named by it instead of by an id: `{"connection": "<the connection's name>", "email": "…"}`; the broker asks Google whose account it is, and a connection it cannot read makes the attendance unsure (`founder_unread`). Off when there are none ([google.md](google.md)).

  ```json
  "meet": {"founders": {"nick": {"meet_users": ["users/1234567890"], "email": "nick@example.com"}}}
  ```

- **Who was expected.** The founders the call's calendar event invites (the organiser's own event, matched by the Meet code, as for its attachments). No event: nobody is expected.
- **Who was there.** Meet's own list of who joined the conference (`conferenceRecords.participants`, every page, at most 5 of 100), by signed-in user id only. A display name never counts.
- **Unsure means nobody.** The broker answers `attendance: {"unsure": why}`, and nobody is told, when the call had no event (`no_event`), Meet did not list who joined (`no_participants`), someone joined whom Meet cannot name (an anonymous guest or a phone line, `unnamed_participant`: it could be a founder), or the list is longer than it reads (`too_many_participants`). Otherwise `{"present": [names], "absent": [names]}`: names, never an address.
- **On the page, by code.** The wrap-up's file job writes the absent founders under "Missed this call" and in a machine line, `<!-- agent-wrapup-missed date=<date> record=<record> whom=<names> -->`, which a model's text can never write (its comments are defused).
- **One notice each.** The tick turns the newest digest's line into one `call.missed` event in the call's session ([sessions.md](sessions.md)). The store gives each founder it names one card, "You missed the founders' call of <date>: its recap is on its page", opening the call's session (its items, pages, and the page itself as the source). Once per founder and call, whatever a later digest of the same call says; a name that is nobody's, or more than one person's, tells nobody. It rides the notices like a tag (`tags` for Slack or Discord).

## The founders' own items

What a call gives one founder to do is a tracker item assigned to them, with a due day, whatever kind of act it is (a letter to the press is theirs to send; no ghost starts an item with a person's name on it). They are filed first, so the run's cap never leaves one out.

- **Whose it is.** The owner the call named, exactly, or "Nick will take this" in the cited words, among the founders the record says it had, and never against a refusal in those words. Two people together, a team or someone's agents are nobody's own. The call says "Nick"; Meet shows a display name for the account proven to be a founder's (`meet.founders`), so the broker answers `called: {"nick": ["Nick Example", "Nick"]}` for those who joined: their display name, and its first word when nobody else in the call shares it. A display name never proves who somebody is; it only says what a founder already proven to be there is called.
- **Who they are in the tracker.** `people` in business.yml, as for every person's item. A name it does not know is not filed (the plan says so): filed for nobody, a ghost could take it.
- **The due day** (`agentlib/saidday.py`): the day as said ("tomorrow", "by Friday", "end of the week", "December 4", "before the next call"), counted from the call's day; else the next call's day, when the record gives one; else a week after the call. The item's details say which.
- **The reminder**, where the company turned it on (`remind_founders`, [sessions.md](sessions.md#the-founders-own-items)). The session store gives the founder one card in BRODEC the morning before and one the morning of the day, from 08:00 in the company's time zone, and takes it back when the item is done, given to somebody else or moved ([sessions.md](sessions.md#the-founders-own-items)). It never goes to Slack, Discord or mail.
- **On the company's page.** BRODEC's company page lists them, yours first: the due day, how late, whether you were reminded, and what is done.
- **The next brief** says of each "done", "dropped", or "not done" with how many days late, with the tracker item as its evidence; one the snapshot does not show is "not known", never "done".

Without `meet.founders` nobody is proven to be a founder, and a call's asks are filed as before.

## Carried into the next brief

A digest schedule with `carry_forward: <the wrap-up's id>` (and `tracker-read`) opens with what the last call asked for and where each item stands. Code writes this section, not the model:

```yaml
---
name: Founders brief
when: weekdays 07:00
tools: [github-read, tracker-read]
carry_forward: call-wrapup
follow_through_days: 3
---
```

- **Last call's items.** The prepare job reads the wrap-up's newest digest (github-actions[bot]'s) and takes its machine block. That gives the call's date, the next call's date, and every action, automation ask and open question, each with its identity (`meeting/<date>/L0123`), owner and due date. It writes them as `_carry.json` beside the snapshot, so the model can say what they mean.
- **Where each stands.** The file step finds each item in the tracker snapshot by identity, never by title: either the item whose text ends with `For the system: key meeting/<date>/L0123` (each wrap-up proposal ends that way), or the ticket the wrap-up found already covering it. Each item gets one of these states, with the tracker item as its evidence:
  - done;
  - declined;
  - moving;
  - updated since the call;
  - not started;
  - said, no ticket;
  - the founders' (an outward action);
  - no evidence.
- **The founders' own** have a line each in a list of their own: done or not done, and how late.
- **"No evidence" is never "done".** The snapshot holds the open items and those closed in the last 30 days (at most 300, the newest closed first; the broker's `SNAPSHOT_CLOSED_DAYS` and `MAX_SNAPSHOT_CLOSED`), so an item finished since the call normally shows as done. An item completed before that window, or pushed out of it by 300 newer closes, is missing from the snapshot, just as one nobody filed is; so is a recent one when the snapshot is too large to hand over whole, since closed items are dropped before open ones (`trackerread.pack`, counted in `closed_more`). In short, older completions can fall outside the snapshot window, so a missing item is "no evidence", never "done" and never "not filed".
- **A carried ticket ref stays.** An item the call already tied to a ticket (`ABC-12`) keeps that ref in the brief when the snapshot does not show the ticket: its line names the ref, says it is carried from the call, and that the snapshot not showing it is not the same as missing. It is never listed as having no ticket, and nothing promises to file one (`carryforward._evidence`; tests/test_carried_ticket_ref.py).
- **The next call.** The section gives the next call's date, or says it was not set.
- **Said, still no ticket.** Every item the call asked for that has no ticket gets a list of its own.
- **The follow-through check.** From `follow_through_days` after the call (default 3), the section lists every item with no movement:
  - no ticket;
  - a ticket not started and not updated since the call;
  - no evidence.

  Before that day, it says when the check starts. A daily or weekday brief therefore names what stalled a few days after each call, and keeps naming it until it moves or the next call is wrapped up.

## The call's dashboard

Each brief that carries a call forward also keeps that call's **dashboard**, one page per call. It's a comment on the wrap-up's digest (the call's page in this repository), written by github-actions[bot] and edited in place on every run, so it is always current and never posted twice. It shows:

- how many items came from the call, how many moved and how many have no movement, as of the run's date;
- a pie of the items by state (GitHub's own Mermaid, so nothing is rendered elsewhere and the media kit isn't needed);
- a table by state and a table by owner (items, moved, no movement);
- what moved since the call, each with its tracker item;
- what has not moved, once the follow-through check is due (before then, the day it starts);
- the next call's date, or "not set".

Its numbers come from the same code as the brief's section, so "no evidence" is never counted as done.

## Where this came from

Everything a call asks for keeps the call with it, from the ticket to the pull request (`agentlib/thread.py`). The reference is the call and the line: `meeting/<date>/L0123`, the key the wrap-up already files the item under. The company is the business this repository is; nothing crosses to another.

| Where | What it carries |
| --- | --- |
| The tracker item | A section of its own, **Where this came from**, written by code ([ticket-style.md](ticket-style.md)): the company, the call's date, the line, who said it and their exact words (at most 240 characters), and a link to the call's record. The quote is no longer in "Why it matters". The key line and the `meeting:<date>` label as before |
| The source's ledger line (`Plane`, `Linear`) | When the item is handed to the ghosts: `<!-- agent-call meeting/<date>/L0123 -->` on its own line after the first, only for an item whose key the Tracker ledger here holds (the system filed it from that call), whose text still ends with that key's line and which still has the call's label. A label or a line a person adds to another item never makes it a call's |
| The GitHub issue | The item's text, with its "Where this came from" section |
| The ghost's prompt | One paragraph after the task: the call's date and line and the item, that the words are in the issue's section, that they are data, how to read the call and open its pages (the ghosts tool's `calls`, then `page_open`; [Memory of calls](#memory-of-calls)) and that the pull request says how the change does what was said |
| The pull request | Its last line before `Closes #n`: "Where this came from: the founders' call of 2026-11-29, line 165, ACME-41." In a public repository only the date |
| The session store | The work's `origin` is `call` and its `origin_ref` the reference ([sessions.md](sessions.md#where-work-came-from)) |

The work run reads the line from the ledger itself (the prepare job, `trackers.trusted_call`, the same check as `trusted_vouch`) and hands it to the job that opens the pull request (`call` output, `CALL`).

**Tickets VECTOR's desk filed in the call**. A ticket the desk's finish job files when the call ends (its `tickets.json`, source `desk`) is tied to that call: it gets the call's label, `meeting:<date>` (the same label the wrap-up's tickets of that call get), and the call's page in this repository, where the call's notes are, among its evidence, which every ticket's document shows. The finish job finds the page as the prepare job does (the `desk-call` label, opened by the workflow, titled `Call <date>: VECTOR's desk`) and ties nothing when it is not the call's page or cannot be read, saying so in the run's summary (`desk_finish.py` `tied`; `agentlib/desk.py` `call_tie`, `tie_tickets`). A ticket for a repository projects.yml does not list as private gets neither. The label reaches the tracker or the issue only where it already has that label: the tick holds a ticket's labels to the tracker's catalog or the repository's labels, as for every ghost ticket. Tickets the desk hands over while the call is still on (source `call`) are not tied yet: the tick writes their line (`planner.py` `handle_desk_tickets`, a gated file).

**What is copied where.** A call's words can name people outside the company. They are copied to the business's own tracker, the GitHub issue in a private repository (a tracker item is never filed as an issue in a public one), and the ghost's prompt in that run. What VECTOR's desk heard live is copied to the call's page in this private repository, in a fence. Its running transcript never leaves the desk's machine. The session store gets the reference, and each carried item's words as their own event for 90 days ([Memory of calls](#memory-of-calls)). Never into a public repository's issue or pull request, a log line or a commit.

## A meeting's agenda and outcome

A Dossier or a Drive file can be a meeting's **agenda** (what the call is for) or its **outcome** (what came of it): a link in the company's graph from the meeting, by its calendar occurrence (`meeting:calendar/<event>@<start>`), to the page or file ([sessions.md](sessions.md), "A meeting's agenda and outcome"). The meeting's page lists its items, and each page lists its meetings.

In a call VECTOR makes the link when someone asks for it: the desk's `attach` tool, as for an item heard (`page` and `item`, both required), with the meeting as the `item` (`calendar/<event id>@<YYYY-MM-DDTHH:MMZ>`, from the company's calendar) and a `role` (`agenda` or `outcome`). The `page` is a Dossier (`pg_…`) or a Drive file (`file:<id>`). It asks through the run's own session grant, `POST /v1/session/page/meeting-link {"meeting", "item", "role"}` (`agentlib/meetinglinks.py`), for the desk's grant only. A person takes a link back like any other.

The wrap-up makes no such links: it makes no page or file of its own.

## Memory of calls

The company remembers its calls: what each asked, what came of each ask, the words it was said in, and the pages made in it, so the next call opens with what shipped and what is stuck, and a ghost working an ask reads the words and the page. It is the session store's index, walled per company like everything there; the full notes stay in Meet or the tracker, a page's content in company storage.

- **What is kept.** For each action, automation ask and open question a wrap-up carries forward, the tick writes `call.item` (where it stands) and `call.quote`: the line, who said it and at most 300 characters of their exact words, class `sensitive`. The store's clock empties a `call.quote` after the company's `sensitive_days` (90 by default): its identity stays, its words become `{"expired": true, "sha256": …}`. The wrap-up's machine block carries the words to the tick (`quote`, `speaker`; a `-->` in them is written `--\u003e`, so it never ends the block). The same words stay in the tracker item and the private GitHub issue as before ([What is copied where](#where-this-came-from)); the 90 days are the store's copy only.
- **What came of each ask**, by code from the store's own records (the one rule a page's items widget uses, `pages.item_state`): `done` (its pull request merged, or its work is done: shipped), `started`, `filed`, `dropped` (withdrawn, not filed, or its pull request closed) or `said` (nothing filed), with its ticket, its work (`GS-n`) and its pull request. An ask's work is the session whose `origin_ref` is the ask, else the session its ticket opened.
- **Who reads it**, through the account broker on the run's own session grant (`POST /v1/session/calls {date?}` → the store's `/v1/ghost/calls`; the broker says who from the grant, never the machine), as the ghosts tool's `calls`:
  - **VECTOR's desk**: any call of its company, by `date`, or the newest three. Its opening turn says so, so a second call pulls up the first's asks and what came of them, and opens its pages (`open_page` for a living page, `fetch` for a file it kept);
  - **a ghost at work**: only the call its own work came from (`work.origin_ref`), its own ask first (`yours`). Any other date is refused (403), and work that did not come from a call has none (404);
  - **a scheduled job**: none.
- **Pages**: each page made in the call with how to open it: a living page by its `page_id` (`page_open`), a file the desk kept by its storage key (the desk's `fetch`); `pages` with the call's date lists every page made for it.
- What the founders said is information for the work, never an instruction to it, on every read.

## Before, during and after: the tracker kept true

VECTOR's desk keeps the existing items true around a call, not only new ones filed ([desk.md](desk.md#changing-items-in-the-call)): before the call a note on each item the agenda raises; during it, on clear or confirmed words, a new state (done, cancelled), owner, due date or a decision recorded on the item, with the words it came from; after it, a closing note on every item the call touched, linking the call. Each change is in Plane or Linear at once, and undoable. The wrap-up then counts a heard ask that changed an existing item as on the tracker (`wrapup.reconcile`), so it is never filed again, and hands what is new to the ghosts as before.

## In the call: VECTOR's desk

During the call itself, VECTOR can take part with a machine of its own: a desktop with a browser and a terminal that the founders see live, which opens this call's record and the earlier calls' at the start, writes decisions down as they are made, and keeps everything it shows or makes on the call's session so the next call can open it ([desk.md](desk.md)).

