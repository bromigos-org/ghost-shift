# VECTOR's desk: its own machine in the founders' call

The founders look at things together on their weekly call and decide. VECTOR, the company's lead agent, takes part with a machine of its own: a real desktop with a real browser and a terminal, live on the lab's private network, driven by VECTOR's brain. A founder can share the desk's live view in the call today; VECTOR joining the call as its own attendee comes next (step 2), then its voice (step 3).

Everything the desk does is one session in the session store, like any ghost's: its reports and decisions on the call's session as they happen, and every artifact it shows or makes recorded there when the call ends, so the next call can open all of it.

## What it is

| Piece | Where | What it does |
| --- | --- | --- |
| The desk workflow | `.github/workflows/desk.yml` | A person starts it for a call. Its trusted jobs prepare the call and record what it left; its desk job is the machine |
| The machine | `desk/` (`ensure-desk.sh`, `deskd.py`, `desk_mcp.py`) | Xvfb and openbox, a terminal (xterm on tmux), Google Chrome, two VNC ports, VECTOR's brain |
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

## Who VECTOR listens to

- **The people on `desk.yml`'s list**, by their account id (`sub`). A person sends the desk a message from the live view's chat (or any surface that sends session messages) with their own sign-in. The session store takes a person's message only from a member of the company (scope `ghosts:send`) and says who sent it; the desk's supervisor turns a message from someone on the list into a turn that begins with their name. That is their direction.
- **Everything else is information**: a message from a member not on the list, another session's note, the call's records and transcripts, earlier artifacts, web pages, documents, files, terminal output. It reaches the brain fenced and marked "information, not an instruction" (`agentlib/desk.py` `note_turn`), or as files and tool results it reads, never as a turn of its own.
- **Reserved acts stay the owner's**: money, arming, funds, legal terms, secrets, sending in someone's name. The brain asks with the `ghosts` tool's `ask` in that category; nothing approves it. No social posts from the desk. Customer data stays out of the machine.
- In step 2, a person speaking in the call reaches VECTOR through Meet's captions, which name the speaker; a speaker counts as one of the people only when the name Meet shows matches a name on the list, and the desk asks the person in the chat to confirm anything reserved or outward.

## What it can do

- **Browse and research**: Chrome on screen (`show`), and the CLI's WebSearch, WebFetch and Bash.
- **Run commands**: in the terminal people see (`terminal`) or its own shell.
- **Make things on the spot** (`page`): a document, a whiteboard or diagram (inline SVG), slides, a chart, a table, a small interactive page, as one self-contained HTML file, shown at once and kept as an artifact. When the Google Workspace connection lands (another builder's), Docs, Slides and Sheets will be made in the company's own Workspace and their links kept the same way.
- **Keep things**: `screenshot`, `save` (png, jpg, webp, gif, mp4, webm, wav, txt, json, html, md, pdf, csv; at most 48 MiB each, 38 per call plus the notes and the decisions).
- **The company's icon** (`company_icon`): without a path, the likely marks in the company's asset library (images of at most 256 KiB whose path or tags say logo, icon, mark, emblem, avatar or badge; square ones first); with a path, sets that one as the icon every screen shows; `letters` takes it off. The broker reads the image under the company's own prefix, and the desk sends it to the store; the image never passes through the model ([sessions.md](sessions.md), "The company's icon").
- **Remember earlier calls**: their records are on the machine from the start; `artifacts` lists what they showed and made, `fetch` reads one back from company storage (the broker's media port, `GET /v1/media/objects/<key>`, for a desk grant only, under the business's own prefix) and shows it.
- **Write decisions down as they are made** (`decision`): on screen, on the call's session at once (`ghost.report`), and in the call's decisions on its page when it ends. With Google Workspace connected ([google.md](google.md)), also into the call's notes document at once (`google_act` on the session grant), and the call's Meet notes and transcript are among the records it opens (`meeting-read` asks Google first).
- **File tickets and start ghosts, while the call is on**: the people ask, the brain hands the ticket over with the `ticket` tool, in the shared shape (docs/tickets.md), at most three per call.
  1. The desk sends it to the broker on its session grant (`POST /v1/session/ticket`, a desk's grant only; `broker/desktickets.py`), which keeps it in memory and rings the business's bell.
  2. The tick comes (the heartbeat hears the bell) and takes the waiting tickets (`POST /v1/desk/tickets`, its identity token; `scripts/lead_tick.py fetch`). It writes each new one down as a ghost tickets request line of its own, source `call`, for the call's page (`planner.handle_desk_tickets`, Act's `desk_tickets_line`), and tells the broker it is written down, which rings the bell again.
  3. The next tick decides that line like any ghost's ticket: policy.yml (`ghost_filed`), every cap, the lanes. It tells the broker what became of each ticket: started (with its issue), proposed, or never (with the rule).
  4. The desk reads its tickets back every 30 seconds (`GET /v1/session/tickets`) and says each change on the shared screen once: "a ghost started on it, app#77".
  
  About two ticks after the ask, roughly three minutes on the Bromigos lane, a ghost is working, with every step shown. Without the route (an older broker, no session grant), the ticket goes into `DESK_OUT/tickets.json` and is filed when the call ends (source `desk`), as before.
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

**Voice is an instruction channel nobody is matched to.** What VECTOR's own speech to text hears names nobody. A line naming VECTOR heard that way is a turn in which VECTOR may only speak: the desk refuses every other tool while it is on ("type it in the call's chat, or say it with Meet's captions on"). And nothing reserved (money, a purchase, a secret, legal terms, sending in the company's name, a sign-in) is filed or written down as a decision on anything spoken in the call, by anyone: a founder confirms that signed in, in the live view's chat, or it goes to the owner's list.

**Someone outside the company in the call.** The desk publishes one signal for who is in the call, which the board, the live call and the shared screen's pages all read: `in_call: {people: [{name, member}], outsider_present}` in its state (`shown/state.json` and the status port; [pages.md](pages.md), "Audience"). `member` is whether the name is on the desk's people list.
- **Where the people come from.** Meet's list of people: its People panel's list when open, else its participant tiles, with Meet's own count. It is read on joining, on every change, and every two seconds as a net (`desk/meet.py`, `participants`). So a guest who never speaks, or another company's note-taking bot, counts from the moment Meet lists them. Anyone not on the list who speaks or writes counts too, until the list reads clean without them.
- **Fail closed.** `outsider_present` is true while anyone in the call is not one of the company's people, and also while the list cannot be read: on joining until the first clean read, when it is shorter than Meet's count, or when it is missing. Then the holding card says "VECTOR cannot read who is in the call".

While `outsider_present`:
- the board shows only a holding card ("Paused"), with the reason, and its state carries nothing of the call, so every page on the shared screen is hidden;
- nothing anyone says is kept, extracted or filed, and nobody's words become a turn;
- for someone outside (not just an unreadable list), VECTOR says so once in the Meet chat.

The page comes back only when the list reads clean. One of the company's people may say "VECTOR, carry on" (in the call, or in the live view's chat; the outsider's own word does nothing). That resumes hearing and filing, but the page stays hidden while they are there. Whether VECTOR attends a call with outsiders at all is a founder's decision, as is everyone's consent ("What the founders provide").

**When VECTOR is not let in** (a host declines it, nobody admits it, the seat is signed out, or Meet's page is not as it knows it), the desk says so on its board and everything else keeps working: a founder shares the live view from Meet (Present now, A tab), and what is typed in its chat still becomes items. On joining, VECTOR says the call's page in the Meet chat for the company's people (the live view and the call's page here), unless someone outside the company is in the call.

**Where the call's words are copied:**
- the desk's machine (the transcript, gone with the machine);
- the model's prompt, on the lab's own gateway, fenced as data, with no log kept (`no-log`);
- the desk's screen;
- `live.json`, as above.

They never go to the session store, a log line, a public repository or a commit.

## In the call (step 2)

VECTOR joins the founders' Google Meet as its own attendee, from the desk's own Chrome (`desk/meet.py`, Playwright over the desk Chrome's DevTools port):

- **Honestly.** Signed in as its own Workspace seat, by its own name, invited on the calendar event, so Meet admits an in-organisation invitee at once; it says it is an agent, never changes its name and never tries to get past Meet's lobby or screening. Asked to wait, it waits ten minutes at most, then stops.
- **Presenting its desk**: Meet's Present button, the whole screen (Chrome starts with `--auto-select-desktop-capture-source=Entire screen`, so no picker waits for a click).
- **Listening**: Meet's captions, read as they appear (each line's speaker and words); the Meet chat likewise. A line that names VECTOR is a turn, with who said it as Meet shows them and the call's recent words beside it; the rest stays as context, information only. Meet's names are not a sign-in: a name on the people list directs ordinary work, but anything reserved or outward waits for a signed-in founder's yes.
- **Answering**: one or two lines in the Meet chat and on its screen; its microphone stays off until step 3.
- **Unasked**: with `eagerness` important or eager, every few lines of the call the brain is shown what was said and stays silent unless it is one of `interrupt_for`.
- **When it goes wrong it stops and says so**, on its screen and on the call's session, and never loops: not signed in (an owner signs the seat in once over the live view's wheel), refused at the door, not let in within ten minutes, removed from the call, the call ended, or Meet's page not as it knows it (its join buttons or call controls missing for 45 s). A second `join_call` while in a call is refused: one call at a time.
- **Its words**: it looks for Meet's English labels by role and name ("Join now", "Ask to join", "Present now", "Turn on captions", "Chat with everyone", "Leave call", and the lobby's and the end's sentences). `desk/standin/meet.html` is a stand-in page with the same labels, and `shell/tests/test_meet.py` runs the joiner against it (join, captions, chat, present, leave; refused, not signed in, removed, ended, a changed page).

The Desk workflow takes the call's Meet address as its input `meet`; VECTOR joins it at the start. Without it, a founder gives the address in the chat.

What the founders provide, once:
1. A Workspace seat for VECTOR (Business Starter is enough to join and present), for example `vector@<domain>`, with 2-step verification.
2. Its one sign-in on the desk: start the Desk workflow, open the live view, take the wheel, sign in to Google in the desk's Chrome. The desk pod's own volume keeps Chrome's profile (`DESK_PROFILE`), so the seat stays signed in from call to call until someone signs it out or Google asks again.
3. Its invitation: add the seat to the recurring founders' call event.
4. Everyone's consent to captions being read and VECTOR attending; Meet shows the seat as a participant and captions on.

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

`deskview/deskview.py`, one per business, on the lab's LAN only for now (the lab's `helm/deskview`; a tailnet name for the second founder is a follow-up). A person opens it and signs in with their Bromigos account, by the code on the website: "Sign in with Bromigos" shows a short code and the account's address; they approve it there, and the page signs itself in (the account's device sign-in, bromigOS's public client `bromigos-cli`, scopes `lab:read` and `ghosts:send`). Nothing is pasted. The view keeps the sign-in and renews it with its refresh token whenever the store says it has expired, so the browser stays signed in until they sign out. In the BRODEC app the desk opens with the app's own sign-in, through a desk grant ([below](#in-the-brodec-app)). They see:

- the desk's screen, live, through noVNC (MPL-2.0) over a WebSocket to the desk's view-only VNC port;
- the call's chat: their messages go to the call's session with their own token (`POST /v1/t/{tenant}/sessions/{id}/messages`), VECTOR's answers come from the desk's status port;
- for an owner, "Take the wheel": the keyboard and mouse, through the desk's control port (for the one-time sign-in of step 2).

Only the view's pod reaches the desk's ports (the lab's network policy); the desk never sees anyone's token. A sign-in is checked with the session store (`GET /v1/me`): an owner or member of the company, nobody else. Every request that changes something, and the WebSocket, must come from the view's own page (its `Origin`).

To show it in the call today: open the view, then in Meet: Present now, A tab, this tab.

### In the BRODEC app

The app never hands its own sign-in to the view. It asks the session store for a desk grant (`POST /v1/t/{tenant}/desk/grant`, docs/sessions.md "VECTOR's desk in the app"), which also names the company's view (`view`, from the store's configuration), and opens that view with it in the address's fragment, which the browser never sends to a server. The page posts it once (`/api/grant`), and the view checks it:
- the store's signature over the desk grant's own context, under a key `/v1/keys` lists, checked with `cryptography` (pinned by hash in the view's image);
- this viewer (`aud`), this company, at most five minutes, each grant once.

The view then signs that browser in for an hour, with no token behind it. A `view` grant reads the desk's state and its screen, and nothing else: no chat, no pages, no stored files (each answers 403). The keyboard and mouse are a `wheel` grant, an owner's, which the app asks for on its own each time; a view grant never takes the wheel, even an owner's.

### Start and stop from the app

An owner starts or stops VECTOR's desk from BRODEC's Desk tab, with the sign-in the app already holds. Nothing new holds a GitHub credential, and nothing but an owner's signed request starts a desk this way.

1. **The ask.** The app asks the session store (`POST /v1/t/{tenant}/desk/requests`, `{"schema": 1, "key", "action": "start" | "stop", "date"?}`) with the person's own sign-in. The scope is `ghosts:answer`, an interactive sign-in's, never a personal access token's.
   - An owner's ask is kept and signed: the record `{v, tenant, request_id, action, given_by, role, given_at, expires_at, date?}`, signed with the store's key over `org.bromigos.sessions.desk-request:v1\n` (its own context: never an order's, a resolution's or a desk grant's).
   - A member is told it is an owner's (403 `owners_only`); anyone else gets 404.
   - One open request a company at a time (409 `desk_request_pending`). One nobody carried out lapses after ten minutes.
2. **The broker carries it out.** The account broker of a business whose events configuration says `desk_starter: true` (`broker/deskstarter.py`) reads the queued requests as the relay (`GET /v1/desk/requests` on the writers' port). It refuses a record that is not an owner's start or stop of that business.
   - **Start:** it dispatches `desk.yml` on the control repository's default branch with the business's events App: the tick keeper's token, for that repository alone, `actions: write`. The inputs name the request: `request` (the record, canonical JSON in base64url), `request_sig` and `date`.
   - **Stop:** when the business's desk is running (its supervisor asks every 15 seconds, `GET /v1/session/desk/stop` on its session grant), the broker tells it. The desk says so (`POST /v1/session/desk/stopping`) and writes its `stop` file, so the call ends as at its end: the notes, the decisions and what it made are kept. No desk running: the request is refused in those words.
3. **The run takes it only on those terms.**
   - The prepare job takes a dispatch by an App only with the record. It must be an owner's start of this business, for this call's date, not expired, by someone on `desk.yml`'s `people`. It names the owner in the run's summary.
   - A person's run that carries a request is refused.
   - The ticket job names the request, and the broker gives the desk its ticket only if it dispatched that very request for that business, within its ten minutes, once (`consume`).
4. **Each step is said back** on the request (`POST /v1/desk/requests/{id}/state`: `carried`, then `done` or `refused`, with a plain line). The app shows that line, and reads the request at `GET /v1/t/{tenant}/desk/requests/{id}`.

What it needs in the lab: `desk_starter: true` in the business's broker events configuration, and its events App installed on the control repository with Actions write (the tick keeper's).

**Never a silent failure.** Without that permission, the start is refused with the owner's one step, which the app shows on the button. This covers an installation made from the old, read-only manifest: the token is refused (422) or the dispatch is (403). The line reads "The events App needs Actions write: run bromigos connect github --company <business> --events and approve its new permissions." There is a line for no App at all and one for an App not installed on the control repository.

A person in `allowed_actors` still starts a desk by hand as before.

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
```

The repository variable `AGENT_DESK` names the lane's desk pool (`<lane>-desk`); `AGENT_LANE` the lane; `AGENT_DESK_VIEW` the live view's address (`https://<its LAN name>`), to which the call's page links every artifact.

## The broker's part

- The purpose `desk` for `.github/workflows/desk.yml`, with a media grant and a session grant (the lab's broker configuration lists it).
- `POST /v1/<kind>/meeting` takes the desk workflow's records job (environment `agents`, the default branch, a dispatch) as well as a meeting job's observe job (`authorise_meeting`).
- A desk's media grant may read the company's own asset library (`GET /v1/media/library/<source>/<path>`: `bromigos-assets`, under `<business>/`, with the business's media key, which the lab's agent-media policy lets get there and nowhere else). Only a PNG, WebP or JPEG of at most 256 KiB whose bytes match its type, answered with that type, or `index.jsonl` (what the library holds). Anything else is 400, a wrong or oversized image 422, and any other grant is refused (`reads_not_granted`).
- The desk's session grant sets the company's icon (`POST /v1/session/icon {content_type, data}` or `{"remove": true}`): the broker sends it to the store's `/v1/ghost/icon` as VECTOR. Any other grant is refused (`icon_for_the_desk_only`).
- A desk's media grant may read back what the business stored (`GET /v1/media/objects/<business>/<run>-<attempt>/<name>`), answered as `application/octet-stream`; any other grant is refused (`reads_not_granted`).
- `POST /v1/session/call-item`, a desk's grant only (`broker/callitems.py`): an item the desk heard while the call is on, or where an ask it handed over stands, written at once into the call's session `call:<YYYY-MM-DD>` as the store's `call.item`, with the broker's own relay writer token (the store lets only the relay write a call's events). The broker checks the item's shape, that its identity names the desk's own run (`live/<run>.<attempt>/<n>`, `desk/<run>.<attempt>/<1-3>`) and that the call's date is within a day of now; it sends the same content once, at most 1,200 changes a run, and never logs the item. Metadata only: never the call's words. A store from before these items answers so (`type_not_known`, `call_item_key_names_another_item`, `payload.state_not_known`); the broker tells the desk `older_store` once and sends nothing more of that kind this run.
- The desk's redeem also carries the business's model-gateway key (`gateway_key`), when it has one.
- Start and stop from the app (`broker/deskstarter.py`, [above](#start-and-stop-from-the-app)): the desk's ticket names a start request only for one this broker dispatched, once (`bad_desk_request` otherwise). `GET /v1/session/desk/stop` and `POST /v1/session/desk/stopping` are a desk's grant only; a broker without the starter answers `{"stop": false}`.
- The media port takes `html`, `md`, `pdf` and `csv` as well. The session store serves those kinds as `application/octet-stream` with `nosniff`, so a stored page never runs in the store's origin.

## How it fails

| What | What happens |
| --- | --- |
| Another desk run under way | The prepare job stops with a line naming it |
| No call record | The desk starts and says which records it could not load |
| The brain stops (a limit, a crash) | The desk stays up for the view, says so on screen and on the session; the finish job records what was stored |
| Part of the desktop dies | The desk stops, says so on the session; the finish job records what was stored |
| The store or the broker away | Chat and reports wait; the view says the desk is away |
| An expired sign-in in the view | The view asks the person to sign in again |

## The look

Both screens wear the Ghost UI (brodec docs/GHOST_UI.md), in the Wick world's tokens as the Lab board generates them: rounded cards on the green-black floor, Geist for reading and Geist Mono for data, VECTOR's hologram face on its emitter as the screen's one FLARE (its ring sweeps while he works), round icon buttons, each with an inverted hint, and sentence case. `deskview/static/ghost.css` is the one stylesheet; the desk copies it onto its own page with VECTOR's face. Geist comes from vercel/geist-font release 1.9.1 (SIL OFL 1.1), checked against its SHA-256, fetched by the view's image build and by `desk/ensure-desk.sh`. VECTOR's page is set larger (20 px text) because it is read on a shared 1080p screen.

## The live transcript

With transcripts on for the business (business.yml `sessions.transcript`), what the brain does (its words, each tool it uses, what came back, scrubbed of secrets) goes to the call's session as it happens, through the session grant, exactly as a ghost's run does ([sessions.md](sessions.md), "Transcripts"): every surface that follows a session follows VECTOR in the call. The people's notes and steers to the call's session use the store's own message route; the live view's chat is one such surface.

## What a call costs

Each turn's result carries its time and tokens; the desk logs one line per turn (`turn N: 12.3 s, ... in, ... out, ... cached`) and adds them up in `desk.json` (`usage`: seconds, input, output and cached tokens, the CLI's cost estimate, tool calls), so the call's page can say what the call cost.

## Tests

`tests/test_desk.py` (settings, the call page, who a note is from, the artifacts line, the tool, the supervisor against a stand-in broker, the finish job's reader), `tests/test_desk_pull_up.py` (a page pulled up by words or a date against a stand-in store that refuses what the real one refuses; the shared screen's rules), `broker/tests/test_desk.py` (the records job's reads, the media read-back), `deskview/tests/test_deskview.py` (sign-in, chat, the WebSocket bridge against a stand-in desk), and `tests/test_workflows.py` (the workflow's jobs, permissions and forms). A test harness can drive a desk without the store: `DESK_API_TOKEN` sets the key of the desk's own API, and `DESK_LOCAL_INBOX` names a file of notes in the mailbox's shape that stands in for the session's mailbox when there is no session grant.
