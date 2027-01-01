# VECTOR's desk: its own machine in the founders' call

The founders look at things together on their weekly call and decide. VECTOR, the company's lead agent, takes part with a machine of its own: a real desktop with a real browser and a terminal, live on the lab's private network, driven by VECTOR's brain. A founder can share the desk's live view in the call today; VECTOR joining the call as its own attendee comes next (step 2), then its voice (step 3).

Everything the desk does is one session in the session store, like any ghost's: its reports and decisions on the call's session as they happen, and every artifact it shows or makes recorded there when the call ends, so the next call can open all of it.

## What it is

| Piece | Where | What it does |
| --- | --- | --- |
| The desk workflow | `.github/workflows/desk.yml` | A person starts it for a call. Its trusted jobs prepare the call and record what it left; its desk job is the machine |
| The machine | `desk/` (`ensure-desk.sh`, `deskd.py`, `desk_mcp.py`, `modeluser.py`, `devtools.py`) | Xvfb and openbox, a terminal (xterm on tmux), Google Chrome, two VNC ports, the MCP SDK the desk's tools are served with ([media.md](media.md#the-ghosts-tools-protocol)), VECTOR's brain, as a user of its own ([below](#the-models-own-user)) |
| The machine, baked | `desk/Dockerfile` (image `agent-desk`, `.github/workflows/desk-image.yml`) | The same tools installed by the same `ensure-desk.sh` at build time, with Chrome and KasmVNC pinned by checksum and the pinned CLI, for the always-on desk ([desk-always-on.md](desk-always-on.md)); `desk/image-check.sh` brings its display stack up inside it. Nothing in the lab runs it yet |
| The brain's brief | `prompts/desk.md` | Who VECTOR listens to, its tools, what it may start, the house rules |
| The live view | `deskview/` (image `agent-deskview`), lab chart `helm/deskview` | The desk's screen and the call's chat in a browser tab, for the company's own people |
| Settings | `desk.yml` at the root | Hours, earlier calls to load, display, the people who direct VECTOR, voice settings (step 3) |
| The machine's place in the lab | the lab's `helm/business` (`desk` pool) | A Kata VM per desk run, its own network policy, a Service the live view reaches |

## A call, from start to end

1. **Start.** A person in `allowed_actors` runs the Desk workflow (Actions, Desk, Run workflow; or `gh workflow run desk.yml -f date=2026-12-04`). A workflow's own token cannot start it: the prepare job refuses one.
2. **Prepare** (the lane, no model): an earlier desk run still under way stops this one with a line naming it (one call at a time). The call's page is the issue "Call YYYY-MM-DD: VECTOR's desk" in this repository (label `desk-call`), made on first use; its issue is the anchor of the call's session (`github:<this repository's id>#<n>`). It reads what the earlier calls' pages list (artifacts with their storage keys, decisions) and hands on this checkout.
3. **Records** (the lane, no model, no GitHub token): the records of this call and of up to `previous_calls` earlier ones, from the business's tracker through the broker's `meeting` route (docs/meetings.md, "How a job reads it"), one identity token per read. Each record is one output; the job never fails for a record it could not read.
4. **Ticket** (the lane, no model): a one-time ticket for the purpose `desk`, naming the call's session.
5. **Desk** (the lane's desk pool): exchanges the ticket for the account's Claude token, a media grant and a session grant (`scripts/account_token.py`), writes the records as numbered files (`L0012 | ...`), installs its tools (`desk/ensure-desk.sh`, a minute or two), starts the desktop and the brain, and runs until the call ends: the job is cancelled, a `stop` file appears, or `hours` pass. At the end it asks the brain for the call's notes, stores the decisions, and hands on `media.json`, `desk.json` and `tickets.json`.
6. **Finish** (the lane, no model): reads those files as hostile data (`scripts/desk_finish.py`), writes the desk's notes of the call (`call-notes.md`: the brain's notes, the decisions, what it made) on the call's page as the call's record when Meet and the tracker have none ([meetings.md](meetings.md#handing-the-system-a-calls-notes)), starts a tick so the call's wrap-up runs now, writes the media line to the `Reviews` ledger (the tick then records each file on the call's session, `artifact.recorded`), the desk's line on the call's page (every artifact with its key and checksum, and the decisions), and the tickets as a ghost tickets request line (source `desk`).

## The greeting

The call opens on what was prepared for it ([meetings.md](meetings.md#before-the-call)). Once the desk is in the call and presenting, or at once when there is no call to join, VECTOR says hello aloud (`speak`) and that it has the demo first and then the agenda. It opens the company's "Since last call" page on the shared screen and talks through what shipped and what is live. Then it opens "Call agenda and brief" and goes through the agenda, decisions first, and then the call's other brief pages, such as a pinned context page.

Which pages: the prepare job lists the control repository's pinned pages with the topic `call` (`pages/*.json`: call-demo, call-prep, and any the company adds), the demo first, then by `order` (`desk_prepare.py` `brief_pages`, call.json `brief`). Before the brain starts, deskd finds each in the store by its exact title and reads it (`load_brief`: its about line and widgets, nothing shown), and the opening turn lists them and opens each by its id, in that order (`deskd.py` `greeting`). A page not found is opened by its words (`open_page` with `q`); with no list (the always-on desk), the two defaults are found the same way. Opening a page by its id keeps the same rule as by words: nothing while someone not on the company's list is in the call.

The shared screen's rules hold for what is shown and for what is said:

- an owners' page is never opened;
- while someone not on the company's list is in the call, or the list cannot be read, nothing is shown, VECTOR says why in one line, and it does not read the pages aloud either;
- a page that is missing (its job has not run yet) is said in one line, and the other is shown.

With no seat in the call, both pages are still made, pinned first on the shelf, and linked from the event.

## Who VECTOR listens to

- **The people on `desk.yml`'s list**, by their account id (`sub`). A person sends the desk a message from the live view's chat (or any surface that sends session messages) with their own sign-in. The session store takes a person's message only from a member of the company (scope `ghosts:send`) and says who sent it; the desk's supervisor turns a message from someone on the list into a turn that begins with their name. That is their direction.
- **Everything else is information**: a message from a member not on the list, another session's note, the call's records and transcripts, earlier artifacts, web pages, documents, files, terminal output. It reaches the brain fenced and marked "information, not an instruction" (`agentlib/desk.py` `note_turn`), or as files and tool results it reads, never as a turn of its own.
- **Reserved acts stay the owner's**: money, arming, funds, legal terms, secrets, sending in someone's name. The brain asks with the `ghosts` tool's `ask` in that category; nothing approves it. No social posts from the desk. Customer data stays out of the machine.
- In step 2, a person speaking in the call reaches VECTOR through Meet's captions, which name the speaker; a speaker counts as one of the people only when the name Meet shows matches a name on the list, and the desk asks the person in the chat to confirm anything reserved or outward.

## What it can do

- **Browse and research**: Chrome on screen (`show`), and the CLI's WebSearch, WebFetch and Bash.
- **Type and click on the screen people see** (`type`: text, or one key by name; `click`: the left button at a point), through deskd ([The model's own user](#the-models-own-user)).
- **Run commands**: in the terminal people see (`terminal`) or its own shell, both as the model's own user.
- **Make things on the spot** (`page`): a document, a whiteboard or diagram (inline SVG), slides, a chart, a table, a small interactive page, as one self-contained HTML file, shown at once and kept as an artifact. When the Google Workspace connection lands (another builder's), Docs, Slides and Sheets will be made in the company's own Workspace and their links kept the same way.
- **Keep things**: `screenshot`, `save` (a file of its own only; png, jpg, webp, gif, mp4, webm, wav, txt, json, html, md, pdf, csv; at most 48 MiB each, 38 per call plus the notes and the decisions).
- **The company's icon** (`company_icon`): without a path, the likely marks in the company's asset library (images of at most 256 KiB whose path or tags say logo, icon, mark, emblem, avatar or badge; square ones first); with a path, sets that one as the icon every screen shows; `letters` takes it off. The broker reads the image under the company's own prefix, and the desk sends it to the store; the image never passes through the model ([sessions.md](sessions.md), "The company's icon").
- **Remember earlier calls**: their records are on the machine from the start; `artifacts` lists what they showed and made, `fetch` reads one back from company storage (the broker's media port, `GET /v1/media/objects/<key>`, for a desk grant only, under the business's own prefix) and shows it.
- **Write decisions down as they are made** (`decision`): on screen, on the call's session at once (`ghost.report`), and in the call's decisions on its page when it ends. With Google Workspace connected ([google.md](google.md)), also into the call's notes document at once (`google_act` on the session grant), and the call's Meet notes and transcript are among the records it opens (`meeting-read` asks Google first).
- **File tickets and start ghosts, while the call is on**: the people ask, the brain hands the ticket over with the `ticket` tool, in the shared shape (docs/tickets.md), at most three per call.
  1. The desk sends it to the broker on its session grant (`POST /v1/session/ticket`, a desk's grant only; `broker/desktickets.py`), which keeps it in memory and rings the business's bell.
  2. The tick comes (the heartbeat hears the bell) and takes the waiting tickets (`POST /v1/desk/tickets`, its identity token; `scripts/lead_tick.py fetch`). It writes each new one down as a ghost tickets request line of its own, source `call`, for the call's page (`planner.handle_desk_tickets`, Act's `desk_tickets_line`), and tells the broker it is written down, which rings the bell again.
  3. The next tick decides that line like any ghost's ticket: policy.yml (`ghost_filed`), every cap, the lanes. It tells the broker what became of each ticket: started (with its issue), proposed, or never (with the rule).
  4. The desk reads its tickets back every 30 seconds (`GET /v1/session/tickets`) and says each change on the shared screen once: "a ghost started on it, app#77".
  
  About two ticks after the ask, roughly three minutes on the Bromigos lane, a ghost is working, with every step shown. Without the route (an older broker, no session grant), the ticket goes into `DESK_OUT/tickets.json` and is filed when the call ends (source `desk`), as before.
- **Change existing tracker items, before, during and after the call** (`change`): see "Changing items in the call" below.
- **Living pages and dashboards** (`sources`, `dash`): widgets as data with the company's own numbers, saved in the session store with every version, on the shared screen at once and kept current while the call is on; the company opens them afterwards in the live view at `/pages/<id>` ([pages.md](pages.md)) The screen presents them (big type, a few numbers or one widget a slide), and `slide` turns the slides ([pages.md](pages.md), "Present mode").
- **Pull up any page of the company** (`open_page` with words or a date): see "Pulling up a page" below.
- **Claude's own artifacts**: see "Made in the call" below.
- **Hear the call and turn it into work while it is on**: see "Heard in the call" below.

## Made in the call

What the people ask VECTOR to make (a document, a diagram or whiteboard, slides, a chart, a small interactive page) is on the shared screen within a second and fills in as he writes it:

1. `make` opens VECTOR's frame on the desk's screen at once (`made.html`: a slim Ghost UI bar with his emitter, the title, "Making"), with nothing under it yet.
2. Each `page` writes the whole page again under the same name; the frame reloads it in place (it checks every 0.4 s, keeping the scroll), so people watch the structure appear, then the real content, then the polish. The page under the frame is a real, interactive page in Chrome: VECTOR or the person at the wheel can click through it.
3. The last pass (`final`, the default) is kept as an artifact of the call (a later version under the same name replaces it, counted once), recorded on the call's session when the call ends and listed on the call's page with a link to `<AGENT_DESK_VIEW>/made/<key>`. The live view opens it there for a signed-in member, on any of their devices that reach the view: a page runs sandboxed (its script runs; it can read nothing of the view), other kinds as themselves. It reads company storage with a key of its own that may get this business's files and nothing else (the lab's helm/agent-media, reader `deskview-<business>`).
4. The next call lists it (`artifacts`) and pulls it up again (`fetch`).

A document or slides the people will edit together belong in their Google Workspace when it is connected (`google_act`), shown on the desk with `show`.

## Pulling up a page

A founder asks for any page of the company, by voice or in the chat: by what it is about ("pull up the release plan", "the one about pricing"), a call's date ("Tuesday's call"), or a line of work. Pages made outside a call count too: the overnight page, research pages, goals.

1. VECTOR calls `open_page` with what it heard instead of a page id: `q` (words of what it is about), `call` (the call it was made in), `since` and `until` (a span of the call's date, or of the last change for a page of no call).
2. The desk finds it with the store's page search (`POST /v1/session/pages`, as `sources` does), which matches every word in the title, the about line or the topics, pinned pages first, then the latest change. When no page has every word, it tries the three longest words alone. The best match is the one with most of the words in its title, then in its about line and topics; a tie goes to a pinned page, then the latest change, across every search. A date not given as YYYY-MM-DD (an empty one too) is refused, never dropped, so no search runs on the rest alone.
3. The best match is opened on the shared screen as any `open_page` is (its numbers now, its widgets to change). The answer carries its title and version, and up to two `others` (id, title, version, call); VECTOR says which page and version is on screen and offers the others by title (`offer`: "On screen: "Release plan", version 3. Also found: …").

The shared screen's rules hold: a page for the owners alone is never pulled up (the store lists only the members' pages to the desk, and the desk drops any marked for owners), and while someone not on the company's list is in the call, or the list cannot be read, nothing is searched or shown; VECTOR says why. The desk looks again after each search the store answers and once the page is open: someone who joined meanwhile stops it, the answer carries no page's title, and the screen holds the page hidden. A turn heard by voice alone, matched to nobody, still uses no tool but speech: the founder types it, or says it with Meet's captions on.

**Claude's own artifacts.** Claude Code's Artifact tool is offered in an interactive session and not in a headless one (`claude -p`, which the desk's brain is): checked on 2026-11-30 with 2.1.332, an interactive session signed in to a subscription answers that it has the tool; the headless tool list has none and ToolSearch finds none. An interactive session in the desk's terminal, signed in to the ghosts' account, could publish one; it would belong to that account and be private to it, and Claude's artifacts are shared from the account that owns them, so the founders could open one only after someone signed in to the ghosts' account shares it by hand. The desk's own "made in the call" pages need no share.

## Heard in the call

What is said in the call becomes items while the call is still on, not only when it ends (`desk/livecall.py`).

1. **The running transcript.** The desk keeps every line it hears on its own machine, numbered, as `live-transcript.md` in its home (`L0001 | 14:03:12 Nick: …`, mode 600). It hears the call's chat on the live view (from the people on `desk.yml`'s list) and, once VECTOR is in the Meet ("In the call" below), every caption Meet shows and every line of the Meet chat, each with its speaker as Meet names them; with step 3, what its own speech to text hears, but only while Meet shows no captions (captions name the speaker, the voice does not; never both, so nothing is heard twice). All through the same `hear` (a caption Meet grows in place is one line). The transcript never leaves the machine. The call's record stays Meet's.
2. **The rolling pass.** About every 60 seconds, or at a pause of 8 seconds after new lines, the desk sends three things to the lab's own model through the gateway (business.yml `review.gateway_url` and `schedule_local.model`): the lines since the last pass, the 2 minutes before them, and the items so far. It uses the key the broker gave this desk. Bulk work stays local, and VECTOR's brain is not spent on it.
   - **What fits.** The prompt is counted before it is sent against `schedule_local.context_tokens`. What cannot fit is never sent: the overlap is dropped first, then the newest lines wait for the next pass.
   - **One pass at a time.** A slow pass never queues a second, which keeps the desk within policy.yml's `schedule_order.local_at_once`.
   - **A failed pass** leaves its lines for the next one.
3. **Add, refine, withdraw.** The pass answers in the wrap-up's item shape: decision, action, automation, open question, stays manual, suggested or highlight, with who said it, the exact words and the line.
   - Code checks each quote against the running transcript with the wrap-up's own check (`wrapup.verify`). An item whose words are not there is dropped.
   - An item that repeats one already heard refines it, so there is never a duplicate.
   - Each item's identity is `live/<run>.<attempt>/<n>`. A refinement keeps it.
   - An item taken back in the call is withdrawn, unless it was already filed: then the screen says its ticket stays until someone stops it from its card.
4. **On the screen.** Each item lands on the desk's board under "Heard in the call" at once, as a card: what kind it is, its title, who said it and their words, the line, and its state. The states are heard, filed, started, waiting for a yes, not filed (with the rule) and taken back. The card changes in place as the item moves. A ghost's work finishing ("done") is not shown live yet: that needs the store's change stream (agents #332).
5. **In the call's session.** Each change goes to the account broker on the desk's session grant (`POST /v1/session/call-item`), which writes it at once as `call.item` in the call's standing session `call:<date>` ([sessions.md](sessions.md)).
   - **Metadata only:** the identity, type, title, owner, due date, state and reference. **The call's words (who said it, the quote, the line) never go to the store**: its events are never cleared.
   - An ask said to VECTOR directly and handed over is its own item there (`desk/<run>.<attempt>/<n>`, type `ask`).
   - With an older broker or store, the items stay on the screen and the desk logs why once.
6. **Filing: confident or confirmed** (the founders' rule, 2026-12-01; the call loop's weak joint is Heard to Filed, and the one controlled test of meeting notetakers found action items right only 62 to 87 percent of the time). An action or automation ask is handed to VECTOR's brain to file at once only when all three hold:
   - its speaker is one of the company's people, as Meet names them (desk.yml `people`, by the whole name or its first word; a line typed in the live view's chat is a signed-in person's);
   - the ask was said outright;
   - its owner was named.

   Otherwise it stays **Heard** on the shared screen, and its card says why it waits ("no owner named", "speaker not matched", "not said outright") and how to file it in one line: a person in the call says "VECTOR, file 3" (or "VECTOR, file that" for the newest), or types "file 3" in the live view's chat. Code acts on that at once, so the lead still acts by default and the doubtful cases are caught in the room. Never filed from the call, whoever confirms it: anything outward, anything said to stay manual, and anything whose words name money, a purchase, a secret, legal terms, sending in the company's name or a sign-in (`triage.reserved`, the lead's own check); the card says so.

   The brain shapes what is filed into a ticket and hands it over with `ticket` (passing the item), or links it to a ticket it already handed over (`link`), or says in one line why not. An owner who is a person keeps it: the lead starts no ghost on it unless they named the agents. There are at most three a call, shared with every other ticket. From there it is exactly "File tickets and start ghosts" above.
7. **For the wrap-up, and measured.** When the call ends the desk writes `live.json` beside its other results (`DESK_OUT`). It holds each item with its words, the line's text, its state and ticket, and for each item the seconds from words to screen, screen to filed and filed to a ghost started. It also holds the passes, their seconds and tokens, and tokens per hour of call. `desk.json`'s `live` has the totals. The words in `live.json` go where the desk's tickets already go: the run's private result artifact, kept one day.

   **Measured in a real call.** No live call has measured these yet. The procedure for the first one (the access and services it needs, how to time a spoken ask to its first appearance on the board, and the fields for the delay, the in-call ticket link and the wrap-up's reconciliation) is the [live-call checklist](desk-live-call-checklist.md).

**Voice is an instruction channel nobody is matched to.** What VECTOR's own speech to text hears names nobody. A line naming VECTOR heard that way is a turn in which VECTOR may only speak: the desk refuses every other tool while it is on ("type it in the call's chat, or say it with Meet's captions on"). And nothing reserved (money, a purchase, a secret, legal terms, sending in the company's name, a sign-in) is filed or written down as a decision on anything spoken in the call, by anyone: a founder confirms that signed in, in the live view's chat, or it goes to the owner's list.

**Someone outside the company in the call.** The desk publishes one signal for who is in the call, which the board, the live call and the shared screen's pages all read: `in_call: {people: [{name, member}], outsider_present}` in its state (`shown/state.json` and the status port; [pages.md](pages.md), "Audience"). `member` is whether the name is on the desk's people list.
- **Where the people come from.** Meet's list of people: its People panel's list when open, else its participant tiles, with Meet's own count. When the tiles leave somebody out for a few seconds, VECTOR opens the People panel, which lists everybody. It is read on joining, on every change, and every two seconds as a net (`desk/meet.py`, `participants`). VECTOR's own tile is known by Meet's own mark on it, never by a name, and VECTOR is one person in the list: somebody else called "You" or VECTOR, or with a name that shows nothing, is somebody outside. So a guest who never speaks, or another company's note-taking bot, counts from the moment Meet lists them. Anyone not on the list who speaks or writes counts too, until the list reads clean without them.
- **Fail closed.** `outsider_present` is true while anyone in the call is not one of the company's people, and also while the list cannot be read: on joining until the first clean read, when somebody in it has no name, when it is shorter than Meet's count, when Meet shows no count and the People panel is shut, or when it is missing. Then the holding card says "VECTOR cannot read who is in the call".

While `outsider_present`:
- the board shows only a holding card ("Paused"), with the reason, and its state carries nothing of the call, so every page on the shared screen is hidden;
- nothing anyone says is kept, extracted or filed, and nobody's words become a turn;
- for someone outside (not just an unreadable list), VECTOR says so once in the Meet chat;
- the desk stops presenting its screen in Meet before anything else, writes every page on its screen hidden at once (not at the next refresh; a refresh already under way writes it hidden too), and presents again only once the browser shows each page tab hidden: the page's text and its tab title gone (`Hidden`) and `#hidden-<round>` in its address for this concealment (a mark left from an earlier guest does not count), read from the desk's Chrome tabs (`Desk.concealed`); every tab the desk opened a page in must be in the list by its own id (two tabs of one page are two tabs to confirm). A tab that has not shown it within 10 seconds, a page tab missing from the list, or tabs that cannot be read, keep the screen off until everyone outside has left; neither VECTOR's `present` nor a hand-back of the wheel turns it on meanwhile. A `present` already on its way to Meet when they join is sent before the stop and never counted as on; if the stop itself cannot reach Meet, VECTOR ends its call's process and waits to see it exit (SIGTERM, then SIGKILL); it says on its board whether it left or could not end it, and nothing presents again by itself for the rest of that call. Pages are hidden, never closed: the tabs pulled up stay open and show their pages again once the list reads clean.

**In the log.** Each pause and each end of one is a line with its reason ("paused: ...", "carries on: ..."), and so is every change in who is there, as numbers only: how many besides VECTOR, how many not on the people list, how many with a name, Meet's own count. Never a name.

The page comes back only when the list reads clean. One of the company's people may say "VECTOR, carry on" (in the call, or in the live view's chat; the outsider's own word does nothing). That resumes hearing and filing, but the page stays hidden while they are there. Whether VECTOR attends a call with outsiders at all is a founder's decision, as is everyone's consent ("What the founders provide").

**When VECTOR is not let in** (a host declines it, nobody admits it, the seat is signed out, or Meet's page is not as it knows it), the desk says so on its board and everything else keeps working: a founder shares the live view from Meet (Present now, A tab), and what is typed in its chat still becomes items. On joining, VECTOR says the call's page in the Meet chat for the company's people (the live view and the call's page here), unless someone outside the company is in the call.

**Where the call's words are copied:**
- the desk's machine (the transcript, gone with the machine);
- the model's prompt, on the lab's own gateway, fenced as data, counted as `desk-call` at the gateway, which keeps no prompt;
- the desk's screen;
- `live.json`, as above.

They never go to the session store, a log line, a public repository or a commit.

## Changing items in the call

The founders want the tracker true when the call ends, not only new tickets filed: an item that is done is closed, an item with a new owner or a new due date has it, and a decision about an item is on it. VECTOR's desk does that with `change`, in the company's Plane or Linear, at once.

| When | What the desk may do | What it rests on |
| --- | --- | --- |
| **Before** (nothing heard in the call yet) | a note on an existing item: "On the agenda for the founders' call of <date>" | the agenda (`basis: agenda`); never a state, an owner or a date |
| **During** | a new state (`done`, `cancelled`, `started`, `todo`, `backlog`, or a state's own name), a new owner, a due date (or `none`), or a decision recorded | an item heard in the call (`live/…`), a decision or an action, said outright by one of the company's people (`clear`) or confirmed in the room (`confirmed`). The founders' rule, confident or confirmed ("Heard in the call", step 6) |
| **After** (the call's end, by itself) | a closing note on every item the call noted or changed, with the call's page | the call (`basis: call`) |

- **The words go with it, by code.** The comment on the item is written by code, never by the model: what changed, who said it, their words, the record's line, who confirmed it, and the change's id. The words are the heard item's own (`quote`), not the brain's.
- **Never from the call**: what the owner keeps (money, a purchase, a secret, legal terms, sending in the company's name, a sign-in, anything outward, `livecall.never`), and nothing while the call is held for someone outside the company. A spoken request that names any of those is refused as for a ticket.
- **The owner** is one of the company's people by the name the tracker has (a Plane member who is not a guest or a ghost's account; a Linear member). It replaces the people assigned; the ones before are kept for the undo.
- **Undo.** `change` with `undo: chg_…` puts back the state, the owner and the date as they were before the change, and says so on the item. A field a person changed by hand since is left as they set it, and the answer names it. A note alone is taken off the item. Any desk of the company can undo a change of the last 14 days.
- **On the screen, in the notes.** Each change is a line on the board and on the call's session (`ghost.report`), the call's notes list them under "Tracker items changed in the call", and `desk.json` keeps the broker's answers (`changes`). A heard item that changed an item names it (`ref`), so the wrap-up counts that ask as on the tracker and never files it again.
- **The broker's part** (`broker/callchanges.py`): `POST /v1/session/change`, a desk's grant only, `{"key", "change": {ref, phase, date, basis, said_by, quote, line, confirmed_by, state, owner, due, tracker, link}}` or `{"key", "undo"}`. It holds the phase and the basis to each other (above), finds the item in the company's Plane (by its project's identifier) or Linear, reads its state, people and due date, changes only what differs, comments, and keeps the change with the values before it in `call-changes.json` beside its state (14 days, ids, names and dates only). The same key with the same body answers the first result again; another body is 409. At most 20 changes a desk run and 60 an hour a company. The words are never logged.

## In the call (step 2)

VECTOR joins the founders' Google Meet as its own attendee, from the desk's own Chrome (`desk/meet.py`, Playwright through deskd's DevTools, [below](#who-can-drive-the-browser)):

- **Honestly.** Signed in as its own Workspace seat, by its own name, invited on the calendar event, so Meet admits an in-organisation invitee at once; it says it is an agent, never changes its name and never tries to get past Meet's lobby or screening. Asked to wait, it waits ten minutes at most, then stops.
- **Presenting its desk**: Meet's Present button, the whole screen (Chrome starts with `--auto-select-desktop-capture-source=Entire screen`, so no picker waits for a click).
- **Listening**: Meet's captions, read as they appear (each line's speaker and words); the Meet chat likewise. A line that names VECTOR is a turn, with who said it as Meet shows them and the call's recent words beside it; the rest stays as context, information only. Meet's names are not a sign-in: a name on the people list directs ordinary work, but anything reserved or outward waits for a signed-in founder's yes.
- **Answering**: one or two lines in the Meet chat and on its screen; its microphone stays off until step 3.
- **Unasked**: with `eagerness` important or eager, every few lines of the call the brain is shown what was said and stays silent unless it is one of `interrupt_for`.
- **When it goes wrong it stops and says so**, in one plain sentence in the desk's chat and on the call's session, and never loops ([How a join ends](#how-a-join-ends)). A second `join_call` while in a call is refused: one call at a time.
- **It greets only once it is in.** The call's links go into the Meet chat on the first `in_call`, never from the green room or the lobby.
- **Its words**: it looks for Meet's English labels by role and name ("Join now", "Ask to join", "Present now", "Turn on captions", "Chat with everyone", "Leave call", and the lobby's and the end's sentences). `desk/standin/meet.html` is a stand-in page with the same labels, and `shell/tests/test_meet.py` runs the joiner against it (join, captions, chat, present, leave; and every way a join ends, below, with its picture).

### When VECTOR leaves

By itself, once the call is over for it (`InCall.over` in `desk/deskd.py`, asked every few seconds):

| When | After |
| --- | --- |
| Meet ended the call | at once |
| everyone else has left | 3 minutes alone, by the list of people or by Meet's own count |
| nobody else ever came | 15 minutes |
| the calendar's event is over (its end comes with the broker's offer) | 5 minutes past its end, once nobody has said or written anything for 5 minutes; people who talk on keep it there |
| it was removed or asked to leave | 10 minutes with nothing written to its desk: its page may still be in use |

Then it writes the notes, as after an owner's stop, and the desk is free for the next call. The log and the call's session say why (`call-over`). A company's cap (`hours`) stays the last resort.

### How a join ends

`desk/meet.py` reports each end as a typed word (its `done` event's `why`) with one plain sentence and, where there is one, the one next step. deskd says the sentence in the desk's chat ("Meet: ...") and on the call's session (`meet-<word>`), and tells the brain. While it knocks, its state is `waiting_in_lobby` ("VECTOR is waiting in the lobby: a host admits it from the People panel (Admit)."), also in the chat and on the session.

| Word | What Meet showed | The next step it says |
| --- | --- | --- |
| `signed_out` | the seat's green room asks it to sign in | an owner signs the seat in once: `bromigos desk sign-in`, or the live view's wheel |
| `meeting_requires_sign_in` | the call takes only accounts it accepts (the organiser's organisation, or invitees), and the seat is not one ("You can't join this video call") | the organiser adds VECTOR's seat to the calendar event, then starts it again |
| `knocking_disabled` | nobody may ask to join this call, and the seat is not invited | the organiser adds the seat to the event (it then joins without asking) |
| `denied` | a host declined its request | start it again and admit VECTOR from the People panel, or invite the seat |
| `lobby_timeout` | nobody let it in within ten minutes (`LOBBY_SECONDS`), or Meet's own "No one responded" | start it again and admit VECTOR from the People panel |
| `removed` | someone removed it | it does not join again by itself |
| `page_unknown` | Meet's page is not one it knows (its join buttons or call controls missing for 45 s) | it stops rather than guess; the picture shows what it saw 
| `ended`, `left` | the call ended; VECTOR left | none |

**A picture of Meet's page.** Every end but `ended` and `left` saves a screenshot of the page as VECTOR saw it (`meet-<word>.png`) into the desk's own folder (`DESK_MEET_SHOTS`, which deskd sets). deskd stores it as one of the call's artifacts: in the company's storage through the media grant, recorded on the call's session by the finish job, listed on the company's live view. Its file name is the only thing the `done` event carries; the picture never goes into a log line, the desk's chat or the Meet chat. deskd takes only a name of meet.py's shape from its own folder.

The Desk workflow takes the call's Meet address as its input `meet`; VECTOR joins it at the start. Without it, a founder gives the address in the chat. A call VECTOR's seat is invited to starts the desk by itself, a few minutes before ([Joining by the calendar](#joining-by-the-calendar)).

What the founders provide, once:
1. A Workspace seat for the company's in-call agent (Business Starter is enough to join and present), for example `agent@<domain>`, with 2-step verification. Each company has its own seat in its own Workspace, never shared with another company, so a call's content stays in that company's lane. Its address is the company's `meet.seat`; nothing in the code names it.
2. Its one sign-in on the desk: `bromigos desk sign-in --company <name>` ([below](#signing-the-seat-in)). The desk pod's own volume keeps Chrome's profile (`DESK_PROFILE`), so the seat stays signed in from call to call until someone signs it out or Google asks again; run it again then. A sealed backup in the company's storage brings the sign-in back if the volume is lost ([The profile's backup](#the-profiles-backup)). A lock an earlier desk's pod left in that profile (Chrome's `SingletonLock` naming another host, or a process no longer running) is cleared before Chrome starts, and the log says so; nothing else in the profile is touched. If Chrome still does not come up, the error gives the likely reason from the end of Chrome's log.
3. Its invitation: add the seat to the recurring founders' call event, and to any other call VECTOR should attend. With the seat's address as `meet.seat` in the lab's broker values, each invited call starts the desk by itself.
4. Everyone's consent to captions being read and VECTOR attending; Meet shows the seat as a participant and captions on.

### Signed in as the company

At the start, the desk says on its screen, and on the call's session, what it reaches as the company and what it doesn't yet (`deskd.signed_in_line`). The list comes from its session grant's own flags, and never shows a token. As of 2026-12-08:

| Reach | Today | How it is set up, once |
| --- | --- | --- |
| Google Meet, as VECTOR | its own seat, signed in in the desk's Chrome | the seat, and its one sign-in over the live view's wheel; the profile stays on the desk pod's volume |
| Google Workspace: calendar, Drive, Docs, Meet's notes | `google_read` and `google_act` on the session grant, through the broker | `bromigos connect google --company <name>` (the founder's consent); credentials in the lab's secret store |
| Google Cloud | `gcp` reads and the company's listed acts, through the broker | the company's workload identity ([gcp.md](gcp.md)) |
| Pages, channels, the call's tickets | the session grant | nothing more |
| The company's own MCP tools | **reads**: the ghosts tool's `company_reads` lists the company's reads and `company_read` reads one now (`POST /v1/session/company` on the session grant), the same reads its scheduled jobs make (the broker's admin queries, [tools.md](tools.md)), each answer held to its shape; never an owners-only read, never an argument of the desk's own, and nothing made or changed | the company's admin configuration in the lab's broker values; the grant says `company_reads` when the company lists any |
| Reading or changing tracker items | **not yet**: it files new tickets only | the broker holds the trackers' tokens |
| GitHub (a pull request's state and checks) | **not yet** | the events App's read token, in the broker |
| The seat's sign-in as one command | `bromigos desk sign-in --company <name>` ([Signing the seat in](#signing-the-seat-in)); when it signs out, the shift doctor's `desk_seat` check files a ticket carrying that command | an owner runs it once, and again when Google asks |

No credential is ever in a repository. The broker holds every one, and the desk asks it on its grant. The grants reach the desk as mounted files (`DESK_SESSION_GRANT_FILE`, `DESK_MEDIA_GRANT_FILE`), never as environment variables. The same rules hold for every company:

- **Named agent accounts only.** Every sign-in in the desk's browser is an account of the agent's own, by name, with a narrow scope on each site: the company's own agent seat for Google (its `meet.seat`, for example `agent@<domain>`), and an agent seat of its own for any other tool. One company's seat is never another's. A founder's own session never goes on the desk.
- **No spend, no secrets, no IAM.** The desk's grant has no budgeted act, no secret store and no identity or permission change. Google Cloud is reads and the company's listed acts only ([gcp.md](gcp.md)).
- **No customer mail sent.** The desk has no mail act. An invitation to an outside guest stays behind the founders' `outside` switch.
- **Every live act is recorded** on the call's session as a schedule's acts are: a ticket handed over, a decision, and every Google or Cloud act with its key, its link and its revision.

### Signing the seat in

One command, an owner's, on any computer with `bromigos login`: `bromigos desk sign-in --company <name>`.

1. It asks the session store for a start with no call (`POST /v1/t/{tenant}/desk/requests`, `{"action": "start", "mode": "sign_in"}`; the signed record carries `mode: sign_in`). The broker dispatches the Desk workflow with `mode: sign-in`; the prepare job takes such a run only with a record that says so, and a sign-in record starts nothing else. A person in `allowed_actors` can also run the workflow with `mode: sign-in` by hand.
2. The sign-in desk has no call's page, no records, no session and no brain. Its Chrome opens the seat's Google Account page (`https://myaccount.google.com/`), which sends a signed-out seat to Google's sign-in.
3. The command opens the live view with an owner's wheel grant (`POST /v1/t/{tenant}/desk/grant`, `wheel`), so the browser shows the desk with the keyboard and mouse. The owner signs the seat in on Google's own page, with its password and 2-step code: they never pass through the command, the desk's code or a repository.
4. The desk reads where the seat stands from its Chrome's tab list alone (`desk/meet.py` `seat_from_tabs`): on Google's sign-in, `signing_in`; back on the Account page, `signed_in`. Its status (`mode`, `seat`) is what the view and the command read, through a view grant. The command says when the seat is signed in and ends; the desk closes two minutes later. Not signed in within 30 minutes, it closes and says so.
5. In a call, Meet's answer says the same: past the green room the seat is `signed_in`; Meet asking it to sign in is `signed_out`. `desk.json` carries `seat`.

**At the always-on desk** ([desk-always-on.md](desk-always-on.md)): the same command. The broker offers the start to the desk's pod instead of dispatching a run (`GET /v1/desk/offer` carries `mode: sign_in`); the desk, already up, takes it (`POST /v1/desk/call`, so the start is answered and the media grant keeps the fresh sign-in), opens Google's sign-in in front with the seat's address, and waits up to 30 minutes for the owner at the wheel (`deskd.service_sign_in`). It is held like a call: no call is offered meanwhile and a rollout waits. Signed in, it backs the profile up, ends the hold at the broker (`POST /v1/desk/end`) and is at stand-by again, still up. No brain, no call's page, no outputs.

### The profile's backup

The desk pod's volume keeps Chrome's profile, so the seat stays signed in. If that volume is lost, or the desk moves to another node, the seat comes back signed in from a backup instead of needing a founder's new sign-in (`desk/deskd.py`, `ProfileBackup`).

- **What is kept.** Only what the seat's sign-in needs: `Local State`, `Default/Preferences` and `Secure Preferences`, the cookie store (`Default/Network/Cookies`, or `Default/Cookies` on older Chrome), `Default/Login Data` and `Default/Local Storage`. Never history, cache or anything else. SQLite files are copied through SQLite's own backup, or as they lie with their journal while Chrome holds them (a file still locked after two seconds is not waited for). LevelDB's `LOCK` is left out.
- **When.** Every hour while a desk runs and its seat is not `signed_out`. Again when it closes cleanly, after Chrome has closed its files. A sign-in desk backs up once its seat is signed in. A profile with no `Local State` or no cookie store is never backed up, so an empty volume never replaces a good copy. Neither does a desk that lost its profile and could not read the copy: it marks its volume (`.restore-waits` in the profile), backs nothing up until its seat is signed in again, and asks for the copy once more at its next start.
- **Where.** The desk sends the bundle on its media grant (`PUT /v1/media/desk-profile`). It never holds a storage key. The broker seals the bundle with AES-256-GCM, with the business's name bound in, and keeps one copy per business in the company's object storage, at `<bucket>/<business>/desk-profile/chrome.sealed`. No other route reads or writes that key: the object routes take only `<business>/<run>-<attempt>/<name>`. The copy is a credential, so it is ciphertext at rest and only VECTOR's desk can get it back.
- **The key.** The business's own `desk_profile_key` file beside its storage keys (64 hex characters, or base64 of 32 bytes) when the lab mounts one. Otherwise HKDF-SHA256 of the business's storage secret, labelled `bromigos desk profile v1|<business>`. Rotating either key makes the kept copy unreadable (`GET` answers 422 `unreadable`). The seat then signs in afresh, and its next backup replaces the copy.
- **Restoring.** Before Chrome starts, a desk whose profile has neither `Local State` nor a cookie store asks for the copy (`GET /v1/media/desk-profile`) and puts back only the names above, as regular files inside the profile. The always-on desk starts Chrome before any call, so it has no media grant yet: it asks on its stand-by grant (`GET /v1/desk/profile`, read only), and waits up to two minutes for a broker or a storage that is away (two and a half at most, when the last question is asked at the end). Its `/status` answers meanwhile: not `ready`, and `busy` says what it waits for. One log line says what happened: restored, none kept yet, or unreadable. The files are never logged.
- **Why it opens on another pod.** Chrome runs with `--password-store=basic`, so cookies are sealed with Chrome's own key and not with a keyring of one machine.
6. **When it signs out.** After every desk run, the finish job writes where the seat stood on the Runs ledger (`scripts/desk_seat.py`, an `agent-desk-seat` line). The shift doctor's `desk_seat` check files a ticket for the owner when the newest line is not `signed_in`, and the ticket carries desk.yml's `sign_in_command` ([shift-doctor.md](shift-doctor.md)).

**With no password: the lab's single sign-on** ([agent-seat-sso.md](agent-seat-sso.md)). When the company's Workspace sends the seat to our lab (an SSO profile on its `Agents` unit, set up once with `bromigos desk sso --company <name>`), every call's desk signs the seat in by itself at its start (`deskd.SeatAuto`, `desk/seatsso.py`), and again, once, when Meet asks it to sign in, then joins the same call again. The broker signs only for the seat and profile an owner recorded, with the seat key deskd takes before the brain starts (`POST /v1/session/desk/seat-key`, then `POST /v1/session/desk/seat-sign-in` with `X-Seat-Key`; `GET /v1/session/desk/seat`). The command above stays: for the seat's first sign-in (Google's welcome page) and for a company without the profile.

**Guided, in the live view.** The page shows only the next step. It follows the desk's state as it changes and reads the desk doctor's lines ([below](#the-desk-doctor), when the view has them) at the start, after every hand-back, and every 30 s while a step is shown. The first red line, in the order desk, screens, display, Chrome, profile, seat, Meet, is the step. The desk's own word on the seat counts at once: `signed_out` in a call, or a sign-in desk not yet `signed_in`.
- **The seat** ("Sign in <seat>", the address from the view's settings, `desk.seat`, the same as the broker's `desk.seat`).
  - **For an owner** (signed in on the page, or with a wheel grant): one button, "Take over and sign in". It takes over ([below](#take-over-and-hand-back)) and asks the desk once (`POST /api/seat/open`, then the desk's status port `POST /seat/open`).
  - The desk opens Google's own sign-in in front in its Chrome, with the address filled in (`https://accounts.google.com/ServiceLogin?Email=<seat>&continue=https://myaccount.google.com/`). The owner types only the password and the 2-step code. The desk opens nothing but that page, at most once in 5 seconds.
  - **In a call**, the desk then watches its tabs (`seat_from_tabs`, the seat's words only, never the call's state).
  - **Once the seat is signed in**, the view says so ("<seat> is signed in") and asks for Done. The wheel stays the owner's until they hand it back. "Open it again" asks the desk once more.
  - **A member** sees the step ("An owner signs <seat> in here") and is never given the wheel.
- **Any other red line** (the display, Chrome, the profile lock, Meet): what is wrong and its fix. Those are the desk's own parts, so the step offers no wheel.

The password and codes are never stored: they go from the keyboard over the wheel into Google's page.

### Take over and hand back

A person who takes the wheel (the wheel icon, "Take over and sign in", or an app's wheel grant) tells the desk they have it. VECTOR then pauses until they hand it back (`deskd.Hold`):
- **No screenshot and nothing on the desk.** The `desk` tool refuses every action but `say`, so a brain in the middle of a turn stops acting on the screen.
- **No new turn.** What comes in meanwhile (the chat, the call, the live pass) waits, and follows the hand-back.
- **Not presented.** If VECTOR was presenting the desk's screen in Meet, it stops, so the call never sees a password page; it presents again after the hand-back.
- The desk's state says who has the wheel; everyone watching sees "<name> has the wheel · VECTOR paused".

The bar under the header hands it back: **Done** or **Couldn't do it** (`POST /api/wheel/done {outcome}`, then the desk's `POST /wheel/done`; the wheel icon is Done too).
- The desk re-reads where the seat stands from its tabs, and VECTOR's next turn says who had the wheel, what they said, and to check the screen before it carries on.
- The page re-runs the desk's checks and shows the next step, if any.

A wheel nobody hands back is handed back by itself:
- **"left"**: 20 s after the view's last control screen closes (a tab closed, a laptop shut).
- **"timed out"**: after 30 minutes on the desk.

The routes: the view's `POST /api/wheel/take` and `/api/wheel/done`, for whoever may hold the wheel (an owner signed in here, or an owner's wheel grant), from the view's own page. They call the desk's status port `POST /wheel/take {by}` and `/wheel/done {outcome: done | failed | left}`. A desk from before this change answers 404: the wheel still works, VECTOR just isn't paused, and the page says so.

### Type into the desk

While a person holds the wheel, the page shows a password-type box under its header: "Type into the desk". It is for what typing on the desk's screen or a paste cannot reach: a password manager fills or pastes into it like any field, and a 2-step code can be typed there.
- **Enter** types the text and presses Enter; **Type** types it without Enter.
- The box is emptied before anything is sent, and is hidden and emptied when the wheel is handed back.
- The text goes over the page's own signed-in, same-origin channel (`POST /api/type {text, enter}`), for whoever may hold the wheel: an owner signed in here, or an owner's wheel grant.
- The view sends it to the desk's status port (`POST /type`). The desk types it into the field that has the focus in its Chrome with DevTools' `Input.insertText` on the tab in front (`desk/typein.py`, `desk/cdp.py`), so it arrives whole whatever the keyboard layout. Enter is a DevTools key event.
- **The fallback.** When DevTools does not take it, xdotool types it as keystrokes on the desk's display, with the text on xdotool's standard input, never on a command line. It is typed one way only, never twice.
- At most 512 characters, one line.
- **Never kept or shown.** The text is never logged (not even its length), stored, put on the desk's board, in VECTOR's turns or in a transcript, and never echoed in an answer. Each answer says only how it was typed (`devtools` or `keys`).
- Ctrl+V on the desk's screen still pastes there; this box complements it.

A desk from before this change answers 404; the page then says to type on the desk's screen.

## Voice (step 3)

VECTOR hears the call and answers aloud on the lab's own speech models (`desk/voice.py`): Whisper and Qwen3-TTS in VECTOR's designed voice, through the desk's media grant (the broker's `/v1/media/stt` and `/v1/media/tts`; nobody's recording, nothing leaves the lab but the call itself).

- **Its own sound devices.** The desk runs a PulseAudio of its own: Chrome plays the call into the null sink `meet_out`, whose monitor VECTOR hears; VECTOR speaks into `vector_voice`, whose monitor is the source `vector_mic`, Chrome's microphone. Nothing is played or recorded on anyone's machine.
- **Hearing.** The call's audio at 16 kHz is cut into utterances by its energy (an utterance ends after 600 ms of quiet; under 250 ms of speech is no utterance), each read by Whisper. A line that names VECTOR is a turn; the rest is the call's words, information only. The voice gives no name, so anything reserved or outward waits for a signed-in founder's yes. With sound, captions stay context and stop making turns (one turn per question).
- **Muted by default.** VECTOR's microphone is open in Meet only while it plays; it stops and mutes the moment someone talks over it (speech on the call for 300 ms).
- **Fast first sound.** When it is addressed, a short "On it." made at the start is played at once; the answer follows (`speak`).
- **Unasked**: as in step 2, only for what `interrupt_for` lists, at the `eagerness` set.

**Latency, measured 2026-11-30** on the lab's voice service (LAN, four runs, medians): Qwen3-TTS first audio 0.20 s, a 17-word sentence whole in 2.05 s; Whisper on a 6-second question 0.17 s. So from the end of a question:

| | Time |
| --- | --- |
| The end of speech is noticed | 0.6 s (the silence that ends an utterance) |
| Whisper reads it | about 0.2 s |
| "On it." starts (made in advance) | **about 0.8 s** after the question ends, plus Meet's own transport |
| The answer starts | the brain's turn (3 to 8 s for a plain answer in the real-brain run; longer when it opens pages) plus the broker's TTS, which answers the whole clip (about 2 s for a sentence) |

The answer's own first sound would drop by about 1.8 s with a streaming TTS route on the broker (`/v1/media/tts` reads the voice service's stream whole before answering): a follow-up.

## The live view

`deskview/deskview.py`, one per business, on the lab's LAN only for now (the lab's `helm/deskview`; a tailnet name for the second founder is a follow-up). A person opens it and signs in with their Bromigos account in one click:

- **Straight through.** The page sends the browser to the account's standard sign-in (OpenID Connect's authorization code with PKCE S256, the view's own first-party client `bromigos-deskview`, whose one redirect is the view's `/signin/callback`). A browser already signed in to Bromigos comes straight back signed in, with no code and no consent screen; otherwise the person signs in on the account's site (passkey or email code) and comes back. The page does this by itself the first time a tab opens it, never again in that tab after an error or a sign-out. The state is bound to the browser by a cookie of its own, the code is traded once, and the token is checked with the store like every sign-in.
- **A code, for a TV or a phone** ("Use a code instead"; the only way when the view has no `signin.web_client_id`). The account's page opens in a new tab by itself with the code filled in (`verification_uri_complete`); the person approves it there, and the view picks the sign-in up, closes that tab and comes back (the account's device sign-in, bromigOS's public client `bromigos-cli`). The code and the address stay on the card for another device.

Either way the page then says "Signed in as …" (the ID token's callsign or address, shown and never trusted: what a person may do is the store's answer to their token). Scopes: `lab:read` and `ghosts:send`, with `profile email` for that name. Nothing is pasted. The view keeps the sign-in and renews it with its refresh token (with the client that made it) whenever the store says it has expired, so the browser stays signed in until they sign out. In the BRODEC app the desk opens with the app's own sign-in, through a desk grant ([below](#in-the-brodec-app)). They see:

- the desk's screen, live, through noVNC (MPL-2.0) over a WebSocket to the desk's view-only VNC port, or, on a KasmVNC desk, through Kasm's own client ([below](#the-screen-on-a-kasmvnc-desk));
- the call's chat: their messages go to the call's session with their own token (`POST /v1/t/{tenant}/sessions/{id}/messages`), VECTOR's answers come from the desk's status port;
- for an owner, "Take over": the keyboard and mouse, through the desk's control port, with VECTOR paused until they hand it back ([Take over and hand back](#take-over-and-hand-back)), and pasting into the desk ([below](#paste-at-the-wheel)).

**Call audio stream.** A subscriber signed in on the live view can read `GET /api/desk/audio` when the service is started with an audio source. The response streams `audio/L16` (16 kHz, mono, signed 16-bit big-endian PCM). The source is supplied to `deskview.serve` as a factory that opens a context-managed chunk iterator for each subscriber. The standard service starts without a source and answers 503. The focused test supplies synthetic samples and reads them over HTTP.

**Updates without reloading.** The shared board and the live view follow the desk as it changes. Reconnecting brings each up to date without waiting for another change. If the board loses its connection, it hides the call until it hears from the desk again.

- On the desk itself, `GET /events` on the board's loopback server streams the same audience-filtered snapshot as `state.json`. It never replays an earlier audience's snapshot.
- In the live view, `GET /api/desk/events` carries only numbered `changed` signals from the status port's `/events`, not the board or the chat. The desk signals a change of status, a reply or a batch of incoming notes. On connection and on each change the browser reads `/api/desk` and, for a person signed in on the page, `/api/chat` from the last reply and message numbers. A desk grant still cannot read chat. Changes arriving during a read share one follow-up read.
- The status port also has `GET /changes`, a resumable stream of the desk-local changes themselves, for screens that move from reading to streaming. Each `event: change` carries `{schema, desk, revision, changed, replies?, chat?}`: `changed` holds only the status fields (as `/status` names them) that changed, with their new values; `replies` holds VECTOR's new replies (as `/replies` gives them); `chat: true` means notes came in, which the view still reads through its own chat route. Each event's `id:` is `<desk run>:<revision>`. A reader that comes back with `Last-Event-ID` gets every change it missed, in order. A first connection, or a cursor the desk can't honour (an earlier desk run's, one it never gave such as revision 0, a malformed one that is not 1 to 18 ASCII digits with no leading zero, or one older than the last 500 changes), starts from one `event: reset` holding the whole status and the last 50 replies. It carries nothing that `/status` and `/replies` don't already give the same reader. The live view doesn't relay it yet: `/api/desk/events` and both screens' reads are unchanged.
- Both streams send a comment after 15 seconds of silence, not a request for new data. The view checks the sign-in before forwarding each complete signal or comment. The doctor's checks and the account's device sign-in keep their own schedules.
- The view logs how its relay of the desk's stream ended (`event: desk_events`), so a failing desk is not mistaken for a closed tab. A browser that left is `browser_closed`, the ordinary end. The desk's side is a failure: `desk_unreachable` (no connection) or `desk_refused` (any answer but a stream) before the stream starts, then `desk_failed` (a read error, or 35 seconds with no comment or signal) or `desk_closed` (the desk ended a stream it never ends by itself). A failure line names the error's type only.
- Either service can roll out first. An older viewer can still read status and replies. If the desk has no stream yet, the stream fails, or its first signal takes more than five seconds, the new viewer reads status and chat with the usual permissions and retries the stream five seconds later. The first signal cancels the timeout; there are no periodic reads on a healthy stream. Browsers without `EventSource` refresh every ten seconds.

**On the always-on desk** (`desk.screen: kasm`, [desk-always-on.md](desk-always-on.md)), the screen is KasmVNC's own WebSocket (`/websockify` on `desk.kasm_port`, 8444). The view opens it as KasmVNC's `viewer` to watch and as its `pilot` for the wheel. Each connection uses HTTP Basic, with the two passwords read from the files `viewer` and `pilot` in `desk.kasm_dir`, and sends an `Origin` header, because KasmVNC refuses an upgrade without one. The view carries the screen's bytes between the two WebSockets and answers KasmVNC's pings. The browser never sees either password. The right to the wheel is checked by the view first, as before; a member never gets the `pilot`. A password KasmVNC refuses is a 502 ("VECTOR's desk refused the view's sign-in"). With `x11vnc`, the default, nothing changes.

### The screen on a KasmVNC desk

noVNC cannot drive KasmVNC: it is not plain RFB (on 2026-12-24 the first person at the wheel of a KasmVNC desk got no picture). So on a KasmVNC desk the page embeds **Kasm's own web client** in the screen area, in place of noVNC (`KasmScreen` in `deskview/static/view.js`); an x11vnc desk keeps noVNC. `/api/desk` says which (`screen`: `x11vnc` or `kasm`, for the desk shown now).

- **Where the client comes from.** The desk's KasmVNC serves its own client (its `-httpd` folder, from the KasmVNC package, MPL-2.0). The view carries it under `/kasm/` from the desk, same origin, signing in as `viewer` itself: for a signed-in person, files by name only (never KasmVNC's `/api`, its downloads or its WebSocket), at most 32 MiB each, and only while the shown desk's screen is KasmVNC (otherwise 404). Those files may be framed by the view's own page alone (`frame-ancestors 'self'`). The client's WebSocket comes back to the view's `/ws`, as before.
- **The roles, in the page.** Watching loads the client view-only (`view_only=1`) on `/ws?mode=view`, KasmVNC's `viewer`, with its clipboard off. Taking the wheel asks for a ticket as before and loads the client on `/ws?mode=control&ticket=…`, KasmVNC's `pilot`, with `view_only=0`. Handing back loads the watching client again. Each swap replaces the frame, never the page. The client's own retry is off (`reconnect=0`): the page reconnects after 4 seconds itself, with a fresh ticket at the wheel. The desk keeps its size (`resize=scale`).
- **The clipboard, at the wheel only.** The wheel's frame may use Chrome's clipboard (`allow="clipboard-read; clipboard-write"`) and Kasm's clipboard is on both ways (`clipboard_up`, `clipboard_down`, `clipboard_seamless`): Ctrl+V on the desk's screen pastes what Chrome has, and what is copied on the desk reaches Chrome's clipboard. What the client hands its parent (`clipboardrx`) is written to the clipboard too, when the browser allows it. The Paste button puts the clipboard's text on the desk's clipboard (Kasm's `clipboardsnd`) and says to press Ctrl+V there; to type a password into a field that refuses a paste, use "Type into the desk". A watcher's frame has no clipboard either way.
- **Only its own frame is heard.** The page takes a message only from the frame it made, from its own origin: `connection_state` (`connected` shows the picture, `disconnected` closes it), `disconnectrx` and `clipboardrx`.

### What the page says without a picture

While no picture comes, the page says what is so: that it is looking for the desk; that the desk is not running, or, for an always-on one, does not answer; that it is connecting to the screen of a desk that runs; and after ten seconds that the desk runs but its screen does not answer, with "Check the desk" as the next step. It keeps trying by itself, and closes a connection that brings no picture in 30 seconds. Until 2026-12-24 it said "not running" in all of these cases, also to the owner who had come to sign the seat in on a running desk.

### The screen servers heal themselves

On 2026-12-08 the owner was at the wheel when the lab replaced the view's pod; from then on both x11vnc took new screens' connections and never answered them, so the page said "desk is not running" while the desk said Listening, and the desk had to be restarted. Now deskd asks each of its two x11vnc for its 12-byte RFB banner from the machine itself every 15 s (`DESK_VNC_PROBE_SECONDS`), waiting 5 s. One that misses it twice in a row is stopped by its handle and started again with the same arguments, and the desk's log says so in one line. The virtual display, Chrome, its profile (the seat's sign-in), the other port and the call are untouched; the view's page reconnects by itself. An x11vnc that exits is restarted the same way rather than stopping the desk.

For each new connection x11vnc tries every number up to its open-files limit, and some container hosts set about a billion: then no screen gets an answer for minutes. deskd starts it with at most 65,536.

x11vnc stays single-threaded: a write to a screen that does not drain gives up after 20 s (its `-readtimeout`), where `-threads` would raise that to a week. And the view closes every desk socket when its pod is told to stop (SIGTERM), so x11vnc sees each one end at once rather than wait on a peer that is gone.

Only the view's pod reaches the desk's ports (the lab's network policy); the desk never sees anyone's token. A sign-in is checked with the session store (`GET /v1/me`): an owner or member of the company, nobody else. Every request that changes something, and the WebSocket, must come from the view's own page (its `Origin`).

To show it in the call today: open the view, then in Meet: Present now, A tab, this tab.

### Paste at the wheel

While an owner holds the wheel, what is on their clipboard can go into the desk, for example a password from their password manager for the seat's Google sign-in:

- **Ctrl+V (Cmd+V on a Mac) on the desk's screen.** noVNC cancels every key on the screen, so the page catches this one first and lets the browser paste instead; the text is then **typed** into the desk, key by key (printable ASCII as its own keysym, a line break as Return, a tab as Tab, anything else as X's Unicode keysym, 0x01000000 + the code point). Typing reaches password fields, where an X selection is unreliable. The text is also handed to x11vnc's selection, for a desk app that pastes. A trailing line break is dropped, so a paste never submits a form by itself; at most 4,096 characters are typed.
- **The Paste button** beside the wheel (shown only at the wheel; "Types what's on your clipboard into the desk"). On the click the page reads the clipboard (the browser allows it, or asks once, over https) and types it the same way. When the browser refuses, a small box opens under the header: paste into it and choose "Type it". It is a password field, so a tab shared in a call never shows it, and it is cleared once typed.
- **The desk to the owner.** What is copied on the desk lands on the owner's clipboard, when the browser allows it (the tab focused).

The pasted text goes only to the desk, over the screen's WebSocket: it is never logged, stored, shown or sent to the view's API (`deskview/tests/test_view_paste.py` checks each). Pasting into the chat box is the chat's own and never reaches the desk. Not at the wheel, nothing is pasted into the desk.

### In the BRODEC app

The app never hands its own sign-in to the view. It asks the session store for a desk grant (`POST /v1/t/{tenant}/desk/grant`, docs/sessions.md "VECTOR's desk in the app"), which also names the company's view (`view`, from the store's configuration), and opens that view with it in the address's fragment, which the browser never sends to a server. The page posts it once (`/api/grant`), and the view checks it:
- the store's signature over the desk grant's own context, under a key `/v1/keys` lists, checked with `cryptography` (pinned by hash in the view's image);
- this viewer (`aud`) and this company;
- a `wheel` grant at most five minutes old and used once; a `view` grant at most a day long, and opened again until it expires ([below](#links-to-watch-and-to-control)).

The view then signs that browser in with no token behind it: a `view` grant until the grant expires, a `wheel` grant for an hour. A `view` grant reads the desk's state and its screen, and nothing else: no chat, no pages, no stored files (each answers 403). The keyboard and mouse are a `wheel` grant, an owner's, which the app asks for on its own each time; a view grant never takes the wheel, even an owner's.

### Links to watch and to control

Watching and control are separate links, because the control link is in effect the agent's Google account.
- **A link to watch** is long-lived. The store's `view` grant is good for 12 hours (`DESK_VIEW_GRANT_SECONDS`; the view takes up to a day), and the same link opens the view again until then, on any browser. It never controls.
- **The wheel** is short-lived and tied to the person's sign-in:
  - A `wheel` grant is used once, within five minutes. Its sign-in has the wheel for 15 minutes (`WHEEL_RIGHT_SECONDS`), then watches on.
  - Every control screen needs a ticket first (`POST /api/wheel/ticket`). A ticket is for the sign-in that asked for it (the browser's own cookie), is used once, and only within a minute (`WHEEL_TICKET_SECONDS`). `/ws?mode=control&ticket=…` without one is refused.
  - For an owner signed in on the page, the view asks the store again (`GET /v1/me` with their own token) before it gives a ticket. Someone who is no longer an owner, or whose sign-in has ended, gets no wheel.
- **One page.** It asks for the ticket each time it opens the wheel's screen, a reconnect included. Refused, it switches to the read-only screen in place, without reloading, and says why ("your wheel has expired: ask for it again"). An open control screen is never cut; the ticket and the wheel's minutes count when a screen opens. A person holding the wheel ("Take over") whose wheel has expired hands it back as "Couldn't do it", so VECTOR is never left paused; an owner's sign-in may hand back after its wheel has expired, never take it.

### Start and stop from the app

An owner starts or stops VECTOR's desk from BRODEC's Desk tab, with the sign-in the app already holds. Nothing new holds a GitHub credential, and nothing but an owner's signed request starts a desk this way.

1. **The ask.** The app asks the session store (`POST /v1/t/{tenant}/desk/requests`, `{"schema": 1, "key", "action": "start" | "stop", "date"?}`) with the person's own sign-in. The scope is `ghosts:answer`, an interactive sign-in's, never a personal access token's.
   - An owner's ask is kept and signed: the record `{v, tenant, request_id, action, given_by, role, given_at, expires_at, date?}`, signed with the store's key over `org.bromigos.sessions.desk-request:v1\n` (its own context: never an order's, a resolution's or a desk grant's).
   - A member is told it is an owner's (403 `owners_only`); anyone else gets 404.
   - One open request a company at a time (409 `desk_request_pending`, with `until`: when it lapses by itself). A request is open while it is `queued` or `carried` and under ten minutes old, so the lock clears when the broker says how it went (`done` or `refused`) or ten minutes after the ask at the latest. Nobody clears it by hand.
   - The same owner asking the same again (the same action, mode and date) gets that open request back (`status: open`) to follow, never the lock: `bromigos desk sign-in` run again after a Ctrl-C picks up its own start.
2. **The broker carries it out.** The account broker of a business whose events configuration says `desk_starter: true` (`broker/deskstarter.py`) reads the queued requests as the relay (`GET /v1/desk/requests` on the writers' port). It refuses a record that is not an owner's start or stop of that business.
   - **Start:** it dispatches `desk.yml` on the control repository's default branch with the business's events App: the tick keeper's token, for that repository alone, `actions: write`. The inputs name the request: `request` (the record, canonical JSON in base64url), `request_sig` and `date`.
   - **Stop:** when the business's desk is running (its supervisor asks every 15 seconds, `GET /v1/session/desk/stop` on its session grant), the broker tells it. The desk says so (`POST /v1/session/desk/stopping`) and writes its `stop` file, so the call ends as at its end: the notes, the decisions and what it made are kept. No desk running: the request is refused in those words.
3. **The run takes it only on those terms.**
   - The prepare job takes a dispatch by an App only from the business's events App, by its login in business.yml (`events.app`, for example `example-lab-events[bot]`), as both actor and triggering actor. Another App is refused in its own words, and with no `events.app` no App starts a desk.
   - It takes the events App's dispatch only with the record. It must be an owner's start of this business, for this call's date, not expired, by someone on `desk.yml`'s `people`. It names the owner in the run's summary.
   - A person's run that carries a request is refused.
   - The ticket job names the request, and the broker gives the desk its ticket only if it dispatched that very request for that business, within its ten minutes, once (`consume`). The ticket job takes the events App's run without a person in `allowed_actors` only for the desk's purpose and only with that request.
4. **Each step is said back** on the request (`POST /v1/desk/requests/{id}/state`: `carried`, then `done` or `refused`, with a plain line). The app shows that line, and reads the request at `GET /v1/t/{tenant}/desk/requests/{id}`.
5. **A run that fails before its ticket refuses the request.** Until the ticket spends a dispatched start, the broker reads the desk workflow's dispatched runs every 15 seconds (`WATCH_SECONDS`). When the run named for that start (`desk sign-in`, or `desk <date>`) finished failed, it refuses the request with the failed job and its error line, for example "VECTOR's desk didn't start: its run failed in Prepare the call: …". The asker hears why at once (`bromigos desk sign-in` says that line and stops), and the company's one open request is closed, so the next start isn't held for ten minutes.

What it needs: `desk_starter: true` in the business's broker events configuration, its events App installed on the control repository with Actions write (the tick keeper's), and that App's bot login as `events.app` in business.yml.

**Never a silent failure.** Without that permission, the start is refused with the owner's one step, which the app shows on the button. This covers an installation made from the old, read-only manifest: the token is refused (422) or the dispatch is (403). The line reads "The events App needs Actions write: run bromigos connect github --company <business> --events and approve its new permissions." There is a line for no App at all and one for an App not installed on the control repository.

A person in `allowed_actors` still starts a desk by hand as before.

### Joining by the calendar

VECTOR joins the calls it is invited to, by itself. A founder invites VECTOR's seat to a calendar event with a Meet link, as he would invite a person: that invitation is the founders' yes for that one call. Nobody starts the Desk workflow by hand.

1. **The broker reads the calendars** (`broker/meetjoins.py`) of a business whose Google configuration names the seat (`meet.seat`, [google.md](google.md#what-holds-and-what-a-business-sets)). It reads the primary calendar of every account the meeting agent may use, and the business's own `calendars`, but never one marked as holding customers' data. The reads come every five minutes, every minute while such a call is near or on, and at the minute one is due. An event counts when:
   - it is not cancelled;
   - it has a time of day;
   - it has a Meet link;
   - it lists the seat among its guests, and the seat has not declined.

   Nothing else of it is kept: no title, no guest, no description.
2. **A few minutes before it starts** (`meet.join_minutes_before`, 3 by default; for an always-on desk its page's run starts 10 minutes earlier still, [desk-always-on.md](desk-always-on.md)), the broker has the desk starter dispatch `desk.yml` with the events App, as for a start from the app. The inputs are `date` (the business's day), `meet` (the call's address) and `join`. The `join` is the broker's own id of that event at that start, `dsj_` and 24 hex characters. A call found late is still joined, until its last five minutes.
3. **Once per event.** The joins are kept in the broker's state (`meet_joins.json`), so a restart never dispatches one twice. A recurring call's instances are each their own join. A moved event is a new join at its new time, and its old one is cancelled.
4. **One call at a time.** While a desk is running, or a dispatched join's run has not taken its ticket, a due join waits. It is dispatched when the desk is free, if its call is still on.
5. **The run takes it only on those terms.**
   - The prepare job takes an App's dispatch with a `join` only together with a Meet address and no owner's record ("Started by the calendar" in the run's summary). A person's run that carries a join is refused.
   - The ticket names the join, and the broker gives the desk its ticket only for a join it dispatched for that business, for an event still on, once.
6. **Cancelled.** An event is cancelled when it is cancelled, is moved, or the seat is taken off it or declines. If its join had not been dispatched, it never is. If it was dispatched, its ticket is refused. A desk already in the call is told to end it, the same way as an owner's stop, and it says "Ending the call: the call's calendar event was cancelled." A calendar read that failed cancels nothing.

**Whose calendar.** A meeting a founder makes, or that VECTOR makes for him through `meeting_hold` with `account` naming his connection, sits on that founder's own calendar. So that connection must be among the accounts the meeting agent may use, which it is when connected with `use` `all` or `meeting`, for its calls to be joined. The organiser's connection is also the one that owns the call's transcript and Gemini notes: anything reading a call uses it.

**The founders' series carry the seat.** Every six hours the same keeper reads the founders' calls of the next eight days (`meet.meeting_codes`). A series (its recurring event, else the event) none of whose copies lists the seat as a guest who has not declined is never left to fail at call time: it becomes one question for the owner, "Should VECTOR attend the founders' call series?", with its choices (invite the seat, or leave it off). It goes through the event tickets (`broker/eventtickets.py`, source `meet-seat`, kind `message-out`, so the owner's lane, the question first) to the tick, which files it like an alert's ticket. Each series is asked once (`meet_seat_questions.json` in the broker's state, kept 90 days); a series that carries the seat again is forgotten, so losing it again asks again. The ticket names the call's Meet code and the seat, never the event's title.

**A meeting VECTOR makes** gets its own Meet space with Trusted access, the company's people its co-hosts and the seat a member ([google.md](google.md#a-meet-space-for-each-meeting)), so the seat is let in even before Calendar's guest list is read.

Every step is one broker log line (`event: meet_joins`), with the business, the join's id and what happened. A line never holds a title, an address or a link.

What it needs: the seat and its one sign-in on the desk (below, "What the founders provide"), its address as `meet.seat` in the business's Google configuration (the lab's chart renders it from the broker values' `desk.seat`), and `desk_starter: true` with the events App's Actions write, as for a start from the app. Without the desk starter, the broker says once that it can't start the desk (`no_desk_starter`). With no `meet.seat`, nothing is read, and a business with a desk says so once at start (`no_seat`).

**Never silent.** When a desk takes a join's ticket the join is marked `taken`. The broker's observe answer carries `desk_calls` (`meetjoins.observed`): whether the business has a desk and a seat, whether the joins run (`on`, or why not), and each invited call of the last 24 hours that has begun, with whether a desk took it. The shift doctor's `desk_calls` check files a ticket for an invited call that no desk joined within ten minutes of its start, and for a business whose desk can join no call at all. For automatic joins, configure `meet.seat`. Setting only `desk.seat` leaves automatic joins off.

**From a meeting act.** A meeting held through the `meeting_hold` act ([google.md](google.md#meetings)) has the seat added as a guest when the business names one ("VECTOR attends", on by default). So every meeting scheduled through VECTOR is joined by it, unless `vector: false` is passed.

### The check before every call

A desk that is broken is found the night before a call, not by the founders in it ([desk-always-on.md](desk-always-on.md#the-check-before-every-call)). The lab runs a check every 20 minutes (`deskview/check/deskcheck.py`, from the live view's own image), which does its steps nightly at 03:00 in the company's time zone, and once 40 to 60 minutes before each call or meeting on the company's calendar.

It signs in as the company's own check identity (a member service account whose password is in the lab's Vault), never the owner's and never the sandbox tester, through the live view's in-cluster address, which takes the check's identities alone. Then, in a headless browser:

- **view**: the live view loads signed in and the desk's screen paints.
- **wheel**: the desk opens a 90-second check window (`/check/open` on its status port, refused while a call is on or the seat's sign-in desk is open) and shows a blank check page; the check takes the wheel, which the view allows the check identity inside that window only (its control screen needs a ticket like anyone's, which the view gives it only inside the window), and the screen paints on the control connection. The connection is closed when the window ends.
- **paste**: a random line goes into the check page, by the page's own paste button when it has one, else typed, and the desk reads the same line back from the page's title.
- **hand_back**: the wheel is handed back and the screen paints again.
- **seat**: the desk opens Google's Account page in a tab of its own and reads where it lands (`meet.seat_landed`, [desk-always-on.md](desk-always-on.md)): it must be signed in.
- **prep** (before a call): the call's `call-demo` and `call-prep` pages exist, are pinned and changed since the prep jobs began.

A desk that is not running (the workflow desk between calls) or is in a call is "not checked", not a failure; for an always-on desk (`DESKCHECK_ALWAYS_ON`) not running is one, and the check also runs after each of its starts. A failure is a message from the check's account to the lead in the company's channel, naming each failed step, and a failed Job, which the shift doctor's `desk_check` turns into a ticket for the lead.

## Always on

The desk can also run as a lab service that stays up between calls
(`deskd.py service`), instead of a workflow job that lives for one call.
Every part of its machine is watched and restarted alone when it stops
answering (the display, the screen server, a picture that stopped changing,
Chrome, the window manager, the terminal, sound); a part that keeps failing
marks the desk degraded rather than restarting it forever. It takes calls the
broker offers it, on grants it renews every five minutes, and `hours` caps
one call. An update waits for a live call to end (`deskd.py drain`). The
design, the probes and the broker routes are in
[desk-always-on.md](desk-always-on.md).

## Settings (`desk.yml`)

```yaml
enabled: true
hours: 3                 # 1 to 5
previous_calls: 6        # 0 to 12
wrapup: ""               # the wrap-up schedule whose digests are the call pages
display: {width, height}
people:                  # account id (sub) -> name
  <sub>: Nick
voice: vector            # step 3
eagerness: important     # asked, important, eager (step 3)
interrupt_for: [...]     # step 3
sign_in_command: ""      # the owner's one command that signs the seat in; the shift doctor's ticket carries it
```

The repository variable `AGENT_DESK` names the lane's desk pool (`<lane>-desk`); `AGENT_LANE` the lane; `AGENT_DESK_VIEW` the live view's address (`https://<its LAN name>`), to which the call's page links every artifact.

## The model's own user

**On the always-on desk** the model's user has a container of its own instead of a `sudo` rule, because nothing in that pod may gain a privilege: [desk-always-on.md, "The brain's container"](desk-always-on.md#the-brains-container). What follows holds there too, but for how deskd starts a process as that user.

The desk's Chrome is signed in as VECTOR's seat, and deskd holds the call's grants and the seat key. The model (the Claude CLI) and every tool it runs (its shell, its MCP servers, the terminal people see) run as another, unprivileged OS user, `desk-model` (`DESK_MODEL_USER`; `desk/modeluser.py`). It cannot read:

- the session and media grants and the model-gateway key (`DESK_SESSION_GRANT_FILE`, `DESK_MEDIA_GRANT_FILE`, `DESK_GATEWAY_KEY_FILE`: deskd makes them 0600 in 0700 folders before anything starts);
- Chrome's profile (`DESK_PROFILE`, 0700): the seat's cookies;
- deskd's folder (`DESK_HOME`, 0700): the board, the API's audit, the display's cookie;
- the display itself: Xvfb takes only clients with its cookie (`-auth`, `XAUTHORITY` for deskd's own), so the model can neither watch keys typed over the wheel nor drive the screen around deskd.

Before the brain starts, deskd checks this as the model's user: it reads none of the above, it does read its own tools, and it cannot open Chrome's DevTools. If any check fails, or the user is not there, the brain does not start; the desk stays up and says why on its screen and on the call's session. Never as deskd's own user: `deskd.py run --same-user` is for a test desk only.

**How the brain starts.** As root, deskd runs it through `setpriv` (the user, its group, no other groups); otherwise through `sudo -n -u desk-model`. `desk/ensure-desk.sh` makes the user (no login, no home, no sudo of its own) and the one rule that lets deskd's user run commands as it and as no one else. The first line on the brain's stdin is its environment (the Claude token among it), its folder and its argv, which a small launcher reads before it becomes the CLI: no secret is ever on a command line, in sudo's log or in a file of deskd's. The brain's folder is its own, fresh per call (`/tmp/desk-model.*`, `DESK_MODEL_TMP`: `home`, `work`, and its own `out` for `tickets.json`), and removed at the end, after every process of the model's user has been stopped.

**What it asks deskd for.** deskd's API on 127.0.0.1 (`API_PORT`) takes only the model's user (the kernel's socket table says who is at the other end) with the API's key, and only the actions on `deskd.API_ACTIONS`: the `desk` tool's (`say`, `show`, `type`, `click`, `make`, `page`, `screenshot`, `terminal`, `present`, `meet_chat`, `join_call`, …) and the `ghosts` tool's relay. Every call is one audit line, in the job's log and in `DESK_HOME/api-audit.jsonl`: when, the caller's user, the action (for the relay, its route) and how it ended; never what was asked or answered.

- `save` and a `file://` `show` take only a regular file of the model's own: deskd opens it first and checks its owner after, so a link to one of deskd's files is refused. A shown file is a copy, served by the desk's page server; the browser opens no local file.
- `type` takes text, or one key by name with up to two of ctrl, shift and alt; never a function key, the context-menu key, or the browser's developer tools, page source, address bar, new tab or window, file dialogs and printing. `click` is the left button only (the right one opens the browser's context menu, with "Inspect").
- `open_call` and `fetch` show through the page server too; the model reads the call's records from a copy deskd makes for it.
- The `ghosts` tool never holds the session grant (`GHOSTS_RELAY`): deskd adds it, on that tool's own routes only (`deskd.GHOSTS_ROUTES`: ask, report, inbox, pages, channels, Google, Cloud, …), never the desk's own (its seat key, its stop) or the media store's.

### Who can drive the browser

Chrome opens no debugging port. It runs with `--remote-debugging-pipe`: DevTools on two pipes only deskd holds (`desk/devtools.py`). deskd uses them itself (opening a tab, the tab list), and its own helpers that drive Chrome with Playwright (`desk/meet.py`, `desk/seatsso.py`) reach them through a WebSocket on 127.0.0.1 that only deskd's user may open: the connecting socket must be deskd's user's, the path must carry a random secret deskd hands only to its children (`DESK_DEVTOOLS`), and a browser's request (any `Origin`) is refused. Each helper gets a browser session of its own on the one pipe; `Browser.close` from a helper is answered there and never reaches Chrome.

The desk's Chrome also has a managed policy (`/etc/opt/chrome/policies/managed/desk.json`, from `ensure-desk.sh`): no file dialogs (a page's file input, Save as, Print to PDF would browse deskd's files), and no `file://`, `devtools://`, `view-source:` or `chrome://inspect` page.

**What is left.** The model still drives the seat's Chrome: that is the desk's job. It can act as the seat in a page it opens, by design. The browser's menu (⋮, More tools, Developer tools) can still be reached with left clicks; the next step is Chrome's `DeveloperToolsAvailability` policy, once it is proven not to close the pipe. The two VNC ports (x11vnc, `-nopw`) are reachable from the machine itself: they show the screen the model already sees and take the keys and clicks it already has; the always-on desk's KasmVNC with per-user credentials closes them ([desk-always-on.md](desk-always-on.md)).

**Where it runs.** The workflow's desk job copies the desk's code for the model's tools to `/opt/desk` (`DESK_CODE`) and installs the kit to `/opt/desk-kit`, both readable by every user and written by none but the runner; deskd itself runs from the prepared archive. The always-on image (`desk/Dockerfile`) has the same layout and runs `ensure-desk.sh` at build time, so it has the user and the rule; its pod needs `sudo` to work for deskd's user (`allowPrivilegeEscalation: true` and the `SETUID` and `SETGID` capabilities in the desk container's bounding set, the lab's `helm/business` `deskService`), or the brain in a container of its own.

## The broker's part

- The purpose `desk` for `.github/workflows/desk.yml`, with a media grant and a session grant (the lab's broker configuration lists it).
- `POST /v1/<kind>/meeting` takes the desk workflow's records job (environment `agents`, the default branch, a dispatch) as well as a meeting job's observe job (`authorise_meeting`).
- A desk's media grant may read the company's own asset library (`GET /v1/media/library/<source>/<path>`: `bromigos-assets`, under `<business>/`, with the business's media key, which the lab's agent-media policy lets get there and nowhere else). Only a PNG, WebP or JPEG of at most 256 KiB whose bytes match its type, answered with that type, or `index.jsonl` (what the library holds). Anything else is 400, a wrong or oversized image 422, and any other grant is refused (`reads_not_granted`).
- The desk's session grant sets the company's icon (`POST /v1/session/icon {content_type, data}` or `{"remove": true}`): the broker sends it to the store's `/v1/ghost/icon` as VECTOR. Any other grant is refused (`icon_for_the_desk_only`).
- A desk's media grant may read back what the business stored (`GET /v1/media/objects/<business>/<run>-<attempt>/<name>`), answered as `application/octet-stream`; any other grant is refused (`reads_not_granted`).
- A desk's media grant keeps and reads back the seat's sign-in files (`PUT` and `GET /v1/media/desk-profile`, at most 32 MiB), sealed by the broker with AES-256-GCM in the company's storage ([The profile's backup](#the-profiles-backup)). Any other grant is refused (`desk_only`). The always-on desk's stand-by grant reads the same copy, and cannot write it (`GET /v1/desk/profile`). No copy yet is 404 `no_backup`; a copy that does not open with this business's key is 422 `unreadable`; no storage key is 503.
- `POST /v1/session/call-item`, a desk's grant only (`broker/callitems.py`): an item the desk heard while the call is on, or where an ask it handed over stands, written at once into the call's session `call:<YYYY-MM-DD>` as the store's `call.item`, with the broker's own relay writer token (the store lets only the relay write a call's events). The broker checks the item's shape, that its identity names the desk's own run (`live/<run>.<attempt>/<n>`, `desk/<run>.<attempt>/<1-3>`) and that the call's date is within a day of now; it sends the same content once, at most 1,200 changes a run, and never logs the item. Metadata only: never the call's words. A store from before these items answers so (`type_not_known`, `call_item_key_names_another_item`, `payload.state_not_known`); the broker tells the desk `older_store` once and sends nothing more of that kind this run.
- **Who is in the call** (`broker/callpeople.py`): `POST /v1/session/desk/people` `{"code": "abc-defg-hij"}`, a desk's grant only, answers who is in that call now: `{"read": true, "people": [{"name", "company"}]}`, or `{"read": false, "why"}` when it can't tell. `company` is true only for a person signed in to Meet with a Google account that one of the company's own Google connections belongs to ([google.md](google.md#several-accounts)); a name never counts.
  - The broker works this out from the connections. It asks Google which account is behind each one and compares that id with the ids in Meet's own list of who is in the call. Google documents the two as the same id. The ids stay in the broker's memory: never in an answer, a log line or a file. A connection signed in again is read again at once.
  - A guest, a phone line, someone who isn't signed in, and **one of the company's people who has no Google connection** all come back as `company: false`.
  - Only the call's organiser or someone in the call may read Google's list, so each connection is tried until one can.
  - The log has counts, no names. After a wrap-up reads a finished call, a `call_people` line says how many who joined were proven the company's and how many weren't, which shows the comparison holds on real calls. Nothing on the desk uses this answer yet.
- **Calls someone did not agree to have noted** (`broker/callconsent.py`): `POST /v1/session/desk/consent` `{"code", "word"}`, a desk's grant only, says where the consent of the desk's live call stands: `asking` (someone hasn't answered), `part` (everyone there has agreed, or whoever hadn't has left) or `nothing` (a no, or no answer, and VECTOR left; final). `company` takes `asking` back, when Google was slow and everyone asked turned out to be the company's own.
  - **Google's own notes and transcript of a call with any of these words are never read here.** Meet keeps them when someone in the call turns them on, whatever VECTOR does, and they hold every word, also from before anyone agreed. So the broker's `calls` read lists such a call as having taken place, with no notes and no transcript and `consent` `part` or `nothing`. Its `meeting` read answers none, by record or by date. The Docs Meet wrote are refused as files too. Google's files stay where Google put them.
  - That one place covers every reader: the wrap-up, the desk's memory of earlier calls, the ghosts' file reads and the coordinator's seat.
  - `asking` counts as a no, so a desk that dies mid-question leaves a no behind. If the broker can't read its own list of these calls, it reads no call's record until a person looks (`call_consent`, `unreadable`, in its log).
  - **A call VECTOR's desk wasn't in has no word, and reads as before.** Nothing on the desk says a word yet.
- The desk's redeem also carries the business's model-gateway key (`gateway_key`), when it has one.
- Start and stop from the app (`broker/deskstarter.py`, [above](#start-and-stop-from-the-app)): the desk's ticket names a start request only for one this broker dispatched, once (`bad_desk_request` otherwise), or a join by the calendar (`dsj_`, `broker/meetjoins.py`) only for one it dispatched for an event still on, once. `GET /v1/session/desk/stop` and `POST /v1/session/desk/stopping` are a desk's grant only; a broker without the starter answers `{"stop": false}`.
- **The always-on desk** ([desk-always-on.md](desk-always-on.md), `broker/deskservice.py`), for a business named in the broker's `desk-service.json` (`BROKER_DESK_SERVICE_CONFIG`; off otherwise), on the main port: `POST /v1/desk/lease` with the pod's projected token (TokenReview: audience, namespace, ServiceAccount, bound pod) gives a 15-minute stand-by grant; `POST /v1/desk/renew` `{token, session?, media?}` renews it, with a fresh review of the same pod, and the call's grants with it, never past it or the call's cap (`call_hours`); `GET /v1/desk/offer` answers the join or owner's start the desk starter offered instead of dispatching `desk.yml`; `POST /v1/desk/call` `{join | request, anchor?}` takes it once and answers what a desk ticket's redeem answers (the anchor, when given, an issue of the business's own control repository); `POST /v1/desk/end` stops the call's grants; `POST /v1/desk/state` keeps the seat's state and the desk's health in memory. A desk ticket for that business is refused (`desk_is_a_service`). The call's page, memory and records come before the offer, from `desk-prepare.yml` (`POST /v1/desk/prepared`, its `offer` job's identity), and are in `/v1/desk/call`'s answer; what the call made comes back on its session grant (`POST /v1/session/desk/finished`), held once for `desk-finish.yml` (`POST /v1/desk/finished`, its `fetch` job's identity), which runs the finish job's steps on it (`broker/deskcalls.py`; [desk-always-on.md](desk-always-on.md), "Calls without a run" and "Where a call's outputs go").
- The media port takes `html`, `md`, `pdf` and `csv` as well. The session store serves those kinds as `application/octet-stream` with `nosniff`, so a stored page never runs in the store's origin.

## The desk doctor

One green or red list of every part of the desk, with the fix for each red line, wherever it is read: on the desk's page (the checklist icon in its header), and as `bromigos desk doctor --company <name>` on any computer with `bromigos login`. The same lines in both places.

| Line | Green when | Read by |
| --- | --- | --- |
| desk | the desk's status port answers | the live view |
| view, wheel | each screen server (the watching one, 5900; the wheel's, 5902) completes a VNC handshake, its `RFB 003.00x` banner within 2 s: not just an open port, since a hung x11vnc takes the connection and says nothing | the live view (`deskview.vnc_handshake`) |
| busy | (the always-on desk) it is free, or in a call within its cap; red when a sign-in, the end of one or a call's end takes longer than 10 minutes: "Busy with ... since 17:33 UTC, 75 minutes". It can take no call meanwhile, and the check every 20 minutes fails too | the desk |
| display | the virtual display answers (`xdotool getdisplaygeometry`) | the desk |
| devtools | Chrome answers DevTools over deskd's pipe with a tab open | the desk |
| profile | Chrome's `SingletonLock` is this desk's running Chrome's, or there is none; red when it names another machine (two desks on one profile) or a Chrome no longer running | the desk |
| seat | the Google account signed in in the desk's Chrome is the seat (the view's `desk.seat`). Read from Google's own account list (`accounts.google.com/ListAccounts`) in a background tab opened and closed at once over DevTools (`desk/cdp.py`); only the addresses it lists are read | the desk |
| meet | meet.google.com answers from the desk | the desk |
| meet_test | on request only (an owner's "Test join Meet", or `--meet-test`): a listen-only test join. `desk/meet.py --test` opens a new meeting of the seat's own (`meet.google.com/new`, nobody else in it), camera and microphone off, nothing presented, written or read, leaves at once and closes its tab. Never while VECTOR is in a call: then the line says it was skipped | the desk |
| audio | the desk's PulseAudio answers with its three devices (`meet_out`, `vector_voice`, `vector_mic`) | the desk |

The desk serves its lines on its status port (`GET /doctor?seat=<address>&meet=test`, `deskd.Doctor`, desk/deskdoctor.py), one run at a time and the last kept 10 s. The view adds the desk and screen lines it makes itself and serves the whole list at `GET /api/doctor` to the company's people, an app's view grant included (`meet=test`: owners only). It only reads. A desk from before the doctor answers 404; the view then shows its own lines and says so. A fix that names a command names the view's company.

## How it fails

| What | What happens |
| --- | --- |
| Another desk run under way | The prepare job stops with a line naming it |
| No call record | The desk starts and says which records it could not load |
| The brain stops (a limit, a crash) | The desk stays up for the view, says so on screen and on the session; the finish job records what was stored |
| Part of the desktop dies | The desk stops, says so on the session; the finish job records what was stored |
| A screen server (x11vnc) stops answering or exits | The desk restarts that one alone within about 30 s; the view reconnects ([above](#the-screen-servers-heal-themselves)) |
| VECTOR can't get into the Meet | One plain sentence in the desk's chat and on the session, by its typed word ([How a join ends](#how-a-join-ends)), with Meet's page kept as a call artifact; the page keeps working without VECTOR in the call |
| The store or the broker away | Chat and reports wait; the view says the desk is away |
| An expired sign-in in the view | The view asks the person to sign in again |

## The look

Both screens wear the Ghost UI (brodec docs/GHOST_UI.md), in the Wick world's tokens as the Lab board generates them: rounded cards on the green-black floor, Geist for reading and Geist Mono for data, VECTOR's hologram face on its emitter as the screen's one FLARE (its ring sweeps while he works), round icon buttons, each with an inverted hint, and sentence case. `deskview/static/ghost.css` is the one stylesheet; the desk copies it onto its own page with VECTOR's face. Geist comes from vercel/geist-font release 1.9.1 (SIL OFL 1.1), checked against its SHA-256, fetched by the view's image build and by `desk/ensure-desk.sh`. VECTOR's page is set larger (20 px text) because it is read on a shared 1080p screen.

## The live transcript

With transcripts on for the business (business.yml `sessions.transcript`), what the brain does (its words, each tool it uses, what came back, scrubbed of secrets) goes to the call's session as it happens, through the session grant, exactly as a ghost's run does ([sessions.md](sessions.md), "Transcripts"): every surface that follows a session follows VECTOR in the call. The people's notes and steers to the call's session use the store's own message route; the live view's chat is one such surface.

## What a call costs

Each turn's result carries its time and tokens; the desk logs one line per turn (`turn N: 12.3 s, ... in, ... out, ... cached`) and adds them up in `desk.json` (`usage`: seconds, input, output and cached tokens, the CLI's cost estimate, tool calls), so the call's page can say what the call cost.

## Tests

`tests/test_desk_events.py` and `tests/test_desk_change_stream.py` (the status port's signal stream, its resumable change stream with replay after reconnect, and the shared board's snapshot stream), `tests/test_desk.py` (settings, the call page, who a note is from, the artifacts line, the tool, the supervisor against a stand-in broker, the finish job's reader), `tests/test_desk_model_user.py` (the model's own user for real, as another user, when the machine allows it: it reads no grant, profile, cookie or deskd folder, cannot reach DevTools, reaches the API, and its brain starts as it with its token on stdin; deskd's DevTools pipe and its helpers' WebSocket; Playwright's `meet.py` through it against a real headless Chrome; the API's list and audit; `save`, `show`, `type` and `click`'s limits; the ghosts relay), `tests/test_desk_live_checklist.py` (the live-call checklist's sections and empty record, and that what it reads is what the code writes), `tests/test_desk_pull_up.py` (a page pulled up by words or a date against a stand-in store that refuses what the real one refuses; the shared screen's rules), `broker/tests/test_desk.py` (the records job's reads, the media read-back), `deskview/tests/test_deskview.py` (sign-in, chat, the WebSocket bridge against a stand-in desk), `deskview/tests/test_kasm_screen.py` (the KasmVNC screen against a stand-in KasmVNC), `deskview/tests/test_view_links.py` and `deskview/tests/test_desk_grant.py` (links to watch and to control: tickets, the wheel's minutes, view links opened again), `tests/test_desk_typein.py` and `deskview/tests/test_view_typein.py` (type into the desk: DevTools first, keystrokes on stdin, never typed twice, never logged or kept, the page's box), `tests/test_desk_doctor.py` and `deskview/tests/test_view_doctor.py` (the desk doctor's lines, its DevTools read against a stand-in Chrome, the screens' handshakes, the page's list), `tests/test_desk_handback.py`, `deskview/tests/test_view_handback.py` and `deskview/tests/test_view_seat.py` (take over and hand back: the pause, the routes, a wheel left open, the guided step in the page), `deskview/tests/test_desk_check.py` and `test_deskcheck_script.py` with `tests/test_desk_check_window.py` (the check before a call: its sign-in, window, wheel, seat probe and report, and the script's timing and steps), and `tests/test_workflows.py` (the workflow's jobs, permissions and forms). A test harness can drive a desk without the store: `DESK_API_TOKEN` sets the key of the desk's own API, and `DESK_LOCAL_INBOX` names a file of notes in the mailbox's shape that stands in for the session's mailbox when there is no session grant.
