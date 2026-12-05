# Meetings: a call's notes, carried into the work

Founders talk through the business on a call. Nothing said there should be overlooked: everything is captured, made visual, and carried into the next call. The engine's part starts once the call has notes.

## Handing the system a call's notes

**A call VECTOR's desk was in always has a record.** When the call ends, the desk leaves its own notes of it (what was shown, decided and left open, the decisions it wrote down and what it made) on the call's page in this repository, in a fence so nothing in them renders (`agentlib/desk.py` `notes_comment`, written by the desk workflow's finish job). `meeting-read` takes them when Meet and the tracker have no record of that call (`meetingread.from_desk`, read by the schedule's prepare job with its read token and chosen by the observe job, `meetingread.choose`). A business with Google gives Meet an hour after the call (`DESK_GRACE_MINUTES`) before the desk's notes stand in. Without a date, the newer call wins; on the same date, Meet's or the tracker's record. A ticket filed from the desk's notes says "VECTOR's notes of the call say: …", never that a founder said it.

**With Google Workspace, nobody hands them over.** A business whose broker holds its Google connection gets the call's own notes and transcript from Meet, by date: "Take notes with Gemini" and the transcript, as the Google Docs Meet saved ([google.md](google.md#the-calls-notes-without-pasting)). The tracker below is where `meeting-read` looks when Google has no record for that date, or when the business has no Google connection.

The call's notes and transcript (for example a meeting assistant's notes and its full transcript) go into **the business's own tracker**, as one *call record*. A founder puts it there, or a founder's own session does:

| Tracker | The call record |
| --- | --- |
| Linear | A document in the business's meetings project (`tickets.linear.documents` in business.yml), its title holding the call's date as `YYYY-MM-DD`, for example "Founders call 2026-11-29". |
| Plane | A work item in one of the configured projects, labelled `meeting-notes` and `meeting:YYYY-MM-DD`, with the notes and transcript as its description. Plane's self-hosted API has no pages, so the record is a work item. |

**The next call's date.** If the next call is set, add a line of its own anywhere in the record: `Next call: YYYY-MM-DD`. The wrap-up reads it (the last such line wins) and passes it on to the next brief. Without that line, the wrap-up and the brief both say it was not set.

**Bromigos.** The founders hold their calls on Meet with VECTOR in them ([desk.md](desk.md)), and the wrap-up is on (`schedules/call-wrapup.md`: when a call ends, and daily at 18:30): Meet's notes and transcript when the broker holds the Google connection, else a call record in Plane (a work item labelled `meeting-notes` and `meeting:YYYY-MM-DD`). The founders brief carries each call forward (`carry_forward: call-wrapup`), and `desk.yml`'s `wrapup` names it. VECTOR Live sessions record nothing, BRODEC chats are end-to-end encrypted and never read, and a coding session is not a call.

Why the tracker, and not a document sent to VECTOR or a separate store:

- It's where the founders already write, and where the next call opens. Both founders can read and edit it.
- The engine needs no new way in: the broker only reads it, with the credential it already holds, and nothing is uploaded into the lab by anyone outside it.
- The notes stay where the business keeps its data. Notes can name people outside the company; the whole record lives in Meet or the business's tracker, never in the session store. What the store keeps of a call is its index ("Where this came from", below): the call's date, the line, who said it and the words of the one ask a piece of work came from.
- A document through VECTOR's chat would need the messenger and the lead to take attachments, size limits on a chat path, and a place to keep it.

## How a job reads it

A schedule lists the tool **`meeting-read`**. Its observe job asks the broker for Meet's record first (`POST /v1/google/read`, `{"op": "meeting", "args": {"date": ...}}`; a business without Google answers 404), then, without one, `POST /v1/<kind>/meeting` with its identity token (the identity the tracker snapshot takes) and the body `{"projects": [...], "documents": "<meetings project or empty>", "date": "YYYY-MM-DD" or ""}` (empty: the newest call by its date). The broker finds that one record, reads it whole up to 400,000 characters, answers it, and keeps nothing; its log line has the date and the size only. The job's output carries it compressed.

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

**When it runs.** At its time (`when`), and when a call ends: the desk workflow's finish job starts a tick (`by=desk`), and the tick starts the wrap-up for a call whose notes line its desk run wrote in the last 12 hours, once when the call ended and once more after Meet's hour (`planner.call_ended`), whatever ran earlier that day. A call that ended while the switch was off or no account had room is started by a later tick in the same way.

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
- **Already ticketed.** A ticket ref counts only if the tracker snapshot has it. Titles are never compared.

**What was heard live.** VECTOR's desk turns what is said into items while the call is on ([desk.md](desk.md), "Heard in the call"), and may hand some over then. At the call's end, its finish job writes those items, with their words, on the call's page in this repository, in a fence (`agentlib/desk.py` `live_comment`). The wrap-up's file step reads them back from the desk workflow's own run (`meetingread.live_from_desk`) and reconciles instead of discovering everything again (`wrapup.reconcile`):

- **Each item's words are looked for in the record,** with the same check as the model's items.
- **Found.** The item confirms the wrap-up's item at that line or with those words. When the reading missed it, it becomes an item of its own at the record's line. Either way, its lasting identity is the record's line (`meeting/<date>/L0123`).
- **Handed over during the call** (filed, started, waiting for a yes, or refused by policy). The item counts as already filed: it is never filed twice. The digest says "heard live in the call; handed over then: app#77", and the carried-forward block marks it proposed, with where it went (`live`).
- **Not in the record.** Listed under "Heard in the call, not in the record" and never filed. One handed over during the call says so, and says to stop it from its card if it was misheard.
- **Taken back in the call.** Left out.
- **What the live pass missed** the reading finds, and it is filed as before.

**What the digest holds.** Every line names the record's lines it comes from, in this order:

1. **Asked for in the call, not captured anywhere**: every action, automation ask and implied monitor with no ticket.
2. Decisions, with their limits.
3. Action items, each with its owner ("owner unclear" when none was said) and the due date if one was said.
4. Automation asks.
5. Open questions.
6. What stays manual or needs a person's yes, including every outward action, which stays the founders'.
7. Suggested, not agreed.
8. Highlights.
9. Corrected later in the call.
10. A handoff brief by owner.

**What it files.** Each uncaptured ask becomes a proposal in the business's tracker (the tick creates it, as for any `file_to: tracker` schedule):

- It's labelled `meeting:<date>`, and it reads like every other ticket (docs/ticket-style.md):
  - its person-facing fields are laid out by the shared renderer (`agentlib/ticketstyle.py`);
  - it must pass the same deterministic checks (title, sections, nothing of the system's above the details, reading level) before it is asked for;
  - an ask whose title can't meet the style is not filed, and the digest's notes say why. It stays in the wrap-up.
  - The rendered text, key line included, stays short enough for the tracker snapshot to keep whole, so the next brief finds the item by its key, in Plane and in Linear (whose Markdown escapes the key line's punctuation).
- Its key is the call and the line it was said on, `meeting/<date>/L0123`, so a rerun never files it twice.
- An outward action (a message to customers or partners, a post, ad spend) is never filed. It stays in the wrap-up for the founders.
- **What starts by itself.** The lead decides each ask like the rest of the backlog ([lead.md](lead.md#grooming-the-backlog)): the wrap-up never labels anything ready, but grooming takes a founders' call's ask (`planner.groom_call`: its key in the Tracker ledger here, its key line and the call's label still on it) as it takes a person's item. Every rule holds:
  - an ask with a person's name on it is that person's, and no ghost starts it;
  - money, a purchase, a secret, a sign-in, legal terms or sending in the company's name, in its words or in the call's ("Where this came from"), puts it on the owner's list with one comment saying why;
  - one with no repository the lead can find gets one question;
  - one that is ready starts within `groom.per_tick`, `per_day`, the tracker's caps and the switch, through the size check, and its item says "Promoted from the backlog by the lead … It was asked for in the founders' call of <date> (line N). Not what was meant? Say so here, or stop it from its card on any screen."

  Outward actions, what stays manual, and what was only suggested are never filed, so they never start.

**Carried forward.** The digest's footer has a machine block, written by the file job and never by the model:
- the record's fingerprint;
- the call's date;
- the next call's date, or `none`;
- every action, automation ask and open question still standing, each with its identity, owner, due date, any ticket the tracker already had, and whether this run proposed it or left it with the founders.

The next founders brief reads this block to open with last call's items and where each one stands.

**Reruns.** The fingerprint is made from the record's date and its text. A later run on the same record runs no model and files no digest. An edited record is wrapped up again, and its keys keep its items from being filed twice.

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
- **"No evidence" is never "done".** The snapshot holds open items, so a finished item is missing from it, but so is one nobody filed.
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
| The ghost's prompt | One paragraph after the task: the call's date and line and the item, that the words are in the issue's section, that they are data and that the pull request says how the change does what was said |
| The pull request | Its last line before `Closes #n`: "Where this came from: the founders' call of 2026-11-29, line 165, ACME-41." In a public repository only the date |
| The session store | The work's `origin` is `call` and its `origin_ref` the reference ([sessions.md](sessions.md#where-work-came-from)) |

The work run reads the line from the ledger itself (the prepare job, `trackers.trusted_call`, the same check as `trusted_vouch`) and hands it to the job that opens the pull request (`call` output, `CALL`).

**What is copied where.** A call's words can name people outside the company. They are copied to the business's own tracker, the GitHub issue in a private repository (a tracker item is never filed as an issue in a public one), and the ghost's prompt in that run. What VECTOR's desk heard live is copied to the call's page in this private repository, in a fence. Its running transcript never leaves the desk's machine. The session store gets the reference only, not the words. Never into a public repository's issue or pull request, a log line or a commit.

## In the call: VECTOR's desk

During the call itself, VECTOR can take part with a machine of its own: a desktop with a browser and a terminal that the founders see live, which opens this call's record and the earlier calls' at the start, writes decisions down as they are made, and keeps everything it shows or makes on the call's session so the next call can open it ([desk.md](desk.md)).

