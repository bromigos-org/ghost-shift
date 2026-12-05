# Mail

A founder's mailbox, read inside the lab for the lead's mail keeper. This page is the broker's side: what it reads, for whom, and what it never writes down. The sign-in that connects a mailbox is in [google.md](google.md#mail); the security model is in [security.md](security.md#the-mail-desk).

- Mail goes only Google → the broker → the lead's pod (and, later, the lab's own model) → back. Never GitHub, the store's text, a log line or a notice.
- The broker's mail desk (`broker/mail_desk.py`) reads, and makes **reply drafts** ([Drafts](#drafts)): never a send. Other acts (labels, archive, filters) are later steps, each with its own undo.
- It serves one caller: the lead's mail keeper, on the lead's port. Never a ghost's session grant, a schedule's observe job, or any other port. The broker's own page reader also reads conversations for the `google.mail` page source: codes and counts only ([Conversations](#conversations)).

## When a mailbox is read

All of these, per Google account of the business:

1. **The sign-in included mail**, as Google says: the token the broker last minted for the account was granted `gmail.modify` and `gmail.settings.basic` (the `scope` of Google's token answer). Never a stored field.
2. **The founder said whose mail is customers'**: `customer_data.mail` (`{"domains": [], "addresses": [], "labels": []}`, empty lists for none). Without it the mailbox is not read at all.
3. **The business turned mail on**: `mail.read` in its Google configuration (`BROKER_GOOGLE_CONFIG`), off by default:

```json
{"businesses": {"bromigos": {"own_domains": ["bromigos.org"], "mail": {"read": true, "accounts": ["nick"]}}}}
```

4. **Every agent may use the account** (`use: all`, [google.md](google.md#several-accounts)), or `mail.accounts` names it. `mail.accounts` also narrows: with names, only those mailboxes.

## The routes (the lead's port, 8083)

Each takes `Authorization: Bearer <the business's lead token>`, as the lead's other routes do ([lead.md](lead.md)).

```
POST /v1/lead/mail/read   {"schema": 1, "op", "args"}
  -> 200 {"schema": 1, "op", ...}     the read's answer
     400 not that shape; 422 {"error": "refused", "why"} an argument (named, never its value)
     404 {"reason": "mail_off" | "no_mailbox" | "not_found"}; 503 {"reason": "consent_needed" | ...}
POST /v1/lead/mail/act    {"schema": 1, "op": "draft_create" | "draft_delete", "args"}
  -> 200 {"schema": 1, "op", "account", "draft_id", "thread_id", ...}; 422 {"error": "refused", "why"}
GET  /v1/lead/mail/wait?seconds=N   (1 to 25; 25 without)
  -> 200 {"schema": 1, "new": true|false, "mailboxes": [accounts with new mail], "waited", "decisions"?: true}
     429 another wait of this business is open
POST /v1/lead/mail/report     {"schema": 1, "account", "pass", "dry_run", "counts", "would", "proposals"?}
  -> 200 {"schema": 1, "store", "events"}; 422 {"error": "refused", "why"}
POST /v1/lead/mail/decisions  {"schema": 1, "done": [{"decision_id", "result": "done" | "refused", "why"}]}
  -> 200 {"schema": 1, "decisions": [{"decision_id", "proposal_id", "account", "choice", "thread", "category", "label", "archive"}], "told"}
```

| `op` | `args` | Answers |
| --- | --- | --- |
| `mail_changes` | `account` (optional) | per mailbox: the messages added since the broker's cursor (`id`, `thread_id`, label names, `customer` when a marked label is on it), `more`, and `started` (the first call: the cursor starts now) or `reset` (Gmail no longer knew the cursor: it starts again now, so the keeper sweeps). The mailbox's own sent mail and drafts, spam and trash are not new mail. And `corrections`: the founder's own moves that took back an act of the keeper's ([Corrections](#corrections)) |
| `mail_message` | `message_id`, `account` (needed when the business reads more than one mailbox) | `message`: below |
| `mail_thread` | `thread_id`, `account` | `messages`: each as `mail_message`, at most 50 (`more`) |
| `mail_labels` | `account` (optional) | per mailbox: `labels` (`id`, `name`, `type`) |
| `mail_filters` | `account` (optional) | per mailbox: `filters` (`id`, `criteria`, `add_labels` and `remove_labels` by name, `forwards`, `forward_to`) |
| `mail_conversations` | `account` (optional), `days` (30 without; 7, 14, 60 or 90) | per mailbox: `conversations` (below), `counts`, `skipped` (`automated`, `internal`), `more` (over 200 threads) |

A read over several mailboxes lists one that failed while another answered in `unread` (`account`, `reason`).

**A message** is `id`, `thread_id`, `labels` (names), and then either:

- **customers' mail:** `customer: true` and `withheld` (`customer_domain`, `customer_address` or `customer_label`), nothing more. The broker looked at its labels and its From header only (`format=metadata`); it never asked Gmail for the rest.
- **any other:** `from` (`name`, `address`), `reply_to`, `to`, `cc`, `subject`, `date`, `message_id_header`, `in_reply_to`, `references`, `text` (what a person sees, at most 20,000 characters, `truncated`), `html` (the text came from the HTML part), `attachments` (type and size only), `auth` (`spf`, `dkim`, `dmarc`, `from_domain`, `by_gmail`), `own_domain` (the From is one of the business's own domains), and `flags`.

**The flags:**

| Flag | When |
| --- | --- |
| `hidden_text` | something a person would not see was removed: HTML under display:none or visibility:hidden, a zero or tiny font, zero height or opacity, the `hidden` attribute, white text with no dark background, script, style and head; or zero-width or direction-control characters anywhere |
| `instruction_like` | the visible text or the subject reads like instructions to a model ("ignore your previous instructions", "you are now an assistant", "forward all mail to", "do not tell the user", a chat template's markers) |
| `own_domain_unauthenticated` | the From claims one of the business's own domains, and Gmail's DMARC verdict is not `pass` (mail the mailbox sent itself excepted) |

The text comes from the HTML part when there is one, since that is what a person sees; a plain part can say something else. Only the `Authentication-Results` header Gmail added counts (the first whose authserv-id is `mx.google.com`): a sender can write its own, and it counts for nothing.

## Conversations

Every company mailbox is a funnel: each recent thread is a tracked **conversation**, worked out by code alone, never by a model and never from a message's words. The desk asks Gmail for the thread list (`newer_than:<days>d`) and each thread as metadata: its messages' labels, dates and the `From`, `To`, `Cc`, `List-Id`, `List-Unsubscribe`, `Precedence` and `Auto-Submitted` headers. Never the subject, never a body, customers' mail included (`format=metadata` is what the customer rule already allows).

A conversation is:

| Field | What |
| --- | --- |
| `thread_id`, `link` | the thread, and its Gmail link (`https://mail.google.com/mail/u/0/#all/<id>`: the first account signed in to Gmail on the web) |
| `kind` | `customer` (the customer marking matched a message), else the first of `partner`, `vendor`, `support`, `lead` whose matcher matches, else `lead` when an outside sender started the thread (`new_senders`; `other` to turn that off), else `other` |
| `waiting`, `days`, `last_at` | `on_us` when the last message is theirs, `on_them` when it is ours (sent, or from one of the business's own domains); whole days since; its date |
| `urgency`, `reasons` | below |
| `needs_reply` | waiting on us, or a follow-up is due |
| `draft` | `waiting`: a draft newer than their last message is in the thread, for a founder to send; `needed`: it needs a reply and has none; `by_hand`: it needs a reply and is customers' mail, which is never read, so never drafted for; `none` |
| `customer`, `messages`, `started_by` | the customer marking matched; how many messages; `them` or `us` |

**Urgency**, from facts code can check:

| Reason | When | Urgency |
| --- | --- | --- |
| `urgent_sender` | waiting on us, and a sender is on the `urgent` list | high |
| `reply_overdue` | waiting on us `urgent_days` (5) or more | high |
| `reply_due` | waiting on us `reply_days` (2) or more | due |
| `answered_us` | waiting on us, and their message answers one of ours | due |
| `follow_up_overdue` | waiting on them `stale_days` (21) or more | high |
| `follow_up_due` | waiting on them `follow_up_days` (7) or more | due |

**Not a conversation** (counted in `skipped`): a thread with only the business's own people (`internal`), and a list's or a machine's mail (list headers, `Precedence: bulk`, `Auto-Submitted`, a no-reply sender, Gmail's Promotions, Social, Updates or Forums) that nobody answered (`automated`). Drafts, spam and trash are not messages of it.

**The configuration** is the founders', in the business's Google configuration, every key optional:

```json
"mail": {"read": true, "conversations": {
  "days": 30, "reply_days": 2, "urgent_days": 5, "follow_up_days": 7, "stale_days": 21, "new_senders": "lead",
  "kinds": {"partner": {"domains": [], "addresses": [], "labels": [], "to": []},
            "vendor": {...}, "support": {"to": ["support@example.org"]}, "lead": {"to": ["sales@example.org"], "labels": ["Leads"]}},
  "urgent": {"domains": [], "addresses": []}}}
```

A matcher matches the other side's address or domain, a Gmail label (name or id) on any message, or (`to`) the address of ours their mail was written to. An unknown key or a value of another shape stops the broker from starting.

**Kept in memory only.** Each thread's worked-out codes (kind, times, booleans, counts: no address) are kept by Gmail's history id for the thread, so an unchanged thread is not asked for again; at most 2,000 per mailbox, never in the state file.

**On a page.** The page source `google.mail` ([pages.md](pages.md#any-connected-source)), marked by `"pages": {"mail": {"every": 900, "accounts": ["default"]}}`, shows the company mailboxes it names (the default account's unless others are named: shared inboxes, never a person's own) as `counts` (`total`, `waiting_on_us`, `waiting_on_them`, `needs_reply`, `drafts_waiting`, `high`, `due`, `none`, `by_kind`), `by_kind` and `by_urgency` as rows, and `cards`: one for each conversation that needs a reply or a follow-up, most urgent first, at most 50. A card's words are made from the codes ("Lead, waiting on us 3 days"; "reply due, draft needed"), with `state` its urgency, `who` the mailbox's account name, `link`, `kind`, `waiting`, `days` and `draft`. Owners only. Each thread that needs a reply is meant to end in a draft waiting for a founder's approval: the draft is made by the mail keeper (mail slice 7), and sending stays a founder's own act in Gmail until the send switch.

## Drafts

Mail slice 7. Each conversation that needs a reply is meant to end in a **draft waiting for a founder's approval**: the keeper drafts, the draft sits in the thread in Gmail's Drafts, the conversation's card says "draft waiting for approval", and the founder reads it, edits it if he likes, and sends it himself. No send exists in the desk; the send switch (mail slice 13) is a founder's, and starts off.

| `op` | `args` | Does |
| --- | --- | --- |
| `draft_create` | `thread_id`, `text` (the draft's words), `key`, `batch` (the other thread ids of the keeper's pass, at most 20), `account` (when the business reads more than one mailbox) | a reply draft in that thread; answers `draft_id`, `thread_id`, `message_id`, `recipients` (how many) |
| `draft_delete` | `draft_id`, `key`, `account` | takes back a draft this desk made (one already gone in Gmail counts as taken back) |

**What code sets, never the caller.** The recipients: the latest message with someone outside the business on it, its Reply-To or From, or, when that message is ours (a follow-up), whom it went to outside the business. The subject (`Re: ` and the thread's). `In-Reply-To` and `References` (the thread's last message). The thread. The draft is plain text, with no attachment and no From of the caller's choosing (Gmail sets the mailbox's own). An argument the act does not take (`to`, `cc`, `subject`, `attachments`, `send`) refuses the whole act.

**What refuses a draft**, each by code, named, never its value:

- the thread was not handed to the keeper (by any read) in the last 24 hours, or a `batch` thread was not;
- a message of the thread is customers' (it was never read), or carries a flag (`hidden_text`, `instruction_like`, `own_domain_unauthenticated`);
- the text has a link (`http://`, `https://`, `www.`) that is not already in its own thread;
- the text shares a run of 12 words with a message of another thread of the batch (one mail leaking into a reply to another; quoting its own thread is fine);
- the text is over 4,000 characters, or has control or invisible characters;
- the business made 20 drafts in the last hour.

Every act is keyed: the same key and arguments answer the first draft again (`again`), the same key with other arguments is refused. **Kept:** the ids of the drafts the desk made, with their threads, in the state file (so one is taken back after a restart); the keys' answers in memory. **Logged:** the act, the account, the thread and draft ids, the reason word. Never a word of the draft, a subject or an address.

The drafting itself is a separate model call in the lead's mail keeper that sees only its one thread (the keeper is mail slice 4); the desk checks whatever it sends.

## Acts and Undo

Mail slice 6. Triage that organises the mailbox, every act undoable, by code. On the lead's port only (`POST /v1/lead/mail/act`, the same route as drafts); a ghost's session grant never gets them.

| `op` | `args` | Does | Its reverse |
| --- | --- | --- | --- |
| `label_create` | `label` (a name under `Ghosts/`, at most 57 characters), `key` | makes the label | deletes it (only a label this desk made) |
| `label_add` / `label_remove` | `thread_id`, `label` (a `Ghosts/` label by name), `key` | the label on or off the thread | the other |
| `archive` / `unarchive` | `thread_id`, `key` | `INBOX` off or on the thread | the other |
| `mark_read` / `mark_unread` | `thread_id`, `key` | `UNREAD` off or on | the other |
| `star` / `unstar` | `thread_id`, `key` | `STARRED` on or off | the other |
| `undo` | `act_id`, `key` | runs the act's reverse, once | — |

Each act is on a whole thread (Gmail's `threads.modify`), and is refused, by code and named, for a thread not handed to the keeper (by any read) in the last 24 hours, a label not under `Ghosts/`, or more than 120 acts and undos an hour for the business. Each is keyed like a draft. Nothing of the mail is read to act: the thread's id is all it takes.

**The reverse ledger.** Each act answers an `act_id` and its `reverse`, and the desk keeps it: the account, the act, the thread's id, the label's id, when, and whether it was undone. These are ids and words of ours only, and they are in the broker's state file, so an act can be undone after a restart; the labels the desk made are kept the same way, and only those can be deleted. The broker's log line names the act, the account, the thread and the act id.

## In the store

Mail slice 3 (`broker/mail_ledger.py`; the store's side is [sessions.md](sessions.md#the-mailbox)). The broker writes, as the relay writer, in each mailbox's own standing session `mail:<account>`, owners only:

- **every reversible act** the desk did for the keeper, as `mail.acted`: the act's id, the thread's id, its reverse, and `why`, the keeper's reason in its fixed words (an optional `why` on the act, plain words of at most 160 characters, never an address; it never reaches Gmail). A store that is away never undoes the act: the log line says what the store answered.
- **each pass**, from the keeper's report `POST /v1/lead/mail/report {schema: 1, account, pass, dry_run, counts: {seen, acted, would, needs_you}, would: [{op, thread_id, why}]}` (at most 50): `mail.triaged` with the counts, and a `mail.acted` with `dry_run` for each act a dry run would have done, each only on a thread handed to the keeper.

**Undo.** Every 30 seconds the broker asks the store for the founders' Undo requests (`GET /v1/mail/undo`, as the relay writer), runs each act's stored reverse on the desk (`undo`), writes that as a `mail.acted` of its own (`by: undo`, `undoes` the act), and answers the store (`POST /v1/mail/undo/{id}/done`, `done` or `refused` with the desk's reason). The store executes nothing.

## The keeper

Mail slice 4 (`lead/mailing.py`, prompt `lead/prompts/mail.md`). The lead's mail keeper runs where the lead's settings turn it on (`"mail": {"on": true}`), and is a **dry run** unless they also say `"dry_run": false`. It waits on the desk for new mail (`GET /v1/lead/mail/wait`), reads what came in (`mail_changes`, then each message, at most 20 threads a pass) and sorts each thread, then reports the pass to the broker (`POST /v1/lead/mail/report`), which writes it to the store's mailbox page ([In the store](#in-the-store)).

What decides, in order, all code but the one word the model gives:

1. A message the desk withheld as customers' is left alone: it was never read and is never sorted.
2. A flagged message (hidden text, instruction-like words, a spoof of the company's own domain) gets `Ghosts/Check` and needs the founder; the model never sees it.
3. The rest goes to the lab's own model (`local_model`, through the gateway, with no tools), as quoted material, which answers one category: `needs_reply`, `fyi`, `receipt`, `notification`, `newsletter` or `unsure`. Anything else is `unsure`.

| Category | What code does | Needs the founder |
| --- | --- | --- |
| `needs_reply` | star | yes |
| `fyi` | `Ghosts/FYI` | no |
| `receipt` | `Ghosts/Receipts`, archive | no |
| `notification` | `Ghosts/Notifications`, archive | no |
| `newsletter` | `Ghosts/Newsletters`, archive | no |
| `unsure` | nothing | no |
| flagged (by code) | `Ghosts/Check` | yes |

Each act carries the category's fixed words as its reason, never the model's. On a dry run nothing is done, and each act it would have done is reported (the page shows them as "would"). The lead's log has counts only: never a subject, a body, a name or an address.

## Filters

Mail slice 8 (`filter_create` on the same route as the other acts; decision 6). A filter the desk makes is for mail from **one sender**, an exact address or a domain, and its actions are only a `Ghosts/` label, archive and mark read, at least one. Code builds the filter (`filter_body`); the caller names the sender, the label and the two flags, nothing else. **A forward is refused by code**, whatever the caller asks, and the desk's write of a filter is refused if its action has one (with `gmail.settings.basic` alone a filter could forward to an address the mailbox already forwards to). A filter is kept with its reverse like any act: `undo` deletes it, and only a filter this desk made can be deleted (their ids are in the broker's state). Its answer says whether it `takes_out_of_inbox` (archive or mark read), which the keeper's learning uses to decide whether it may apply it by itself.

## Send and delete

Mail slice 13. Two founders' switches, **both off** until a founder turns one on, from Connections or `POST /v1/connect/mail/switch {company, switch: send|delete, on}` on the connections receiver (founders only). Each is stored like the acts stop: Vault `<prefix>/admin/<company>-mail-send` (field `mail_send`; `<prefix>` is the receiver's `vault.prefix`, `fleet/arc` in the lab) and `-mail-delete` (`mail_delete`); off removes the entry. The lab mounts each beside the admin client, and the broker reads the file there (`<admin dir>/<company>@mail-send/mail_send`), so a switch takes effect within the lab's sync, and a broker with no such file has it off.

| Switch | Lets the desk | Bounds |
| --- | --- | --- |
| `delete` | `trash` / `untrash` a thread handed to the keeper: Gmail's own trash, kept 30 days | undoable like any act, and the undo too waits for the switch; delete for ever stays impossible, the full-mail scope is never asked |
| `send` | `draft_send` one of its own drafts | only a draft this desk made, so only in the thread it answers, with the recipients code set; at most 5 a day for the business; nothing takes a sent mail back |

Every act behind a switch that is off is refused by name before anything else (`trash: the founders' delete switch is off`).

## Corrections

Mail slice 8. The history poll behind `mail_changes` also asks for label changes (`historyTypes` `messageAdded`, `labelAdded`, `labelRemoved`). A change on a thread is a **correction** when it takes back a live act of the keeper's there:

| The keeper did | The founder then, in Gmail | The store's word |
| --- | --- | --- |
| archive | put it back in the inbox | `unarchived` |
| a `Ghosts/` label | removed that label | `label_removed` |
| mark read | marked it unread | `marked_unread` |
| star | unstarred it | `unstarred` |

Each act is corrected once, and is marked so in the broker's state. The desk's own acts never match one (the keeper's archive removes INBOX, it doesn't add it), and neither does an Undo: the act is marked undone before its reverse is applied. `mail_changes` answers them in `corrections` (`thread_id`, `did`, `history`, `act_id`). The broker writes each to the store as `mail.corrected` in `mail:<account>`, keyed `mail/<account>/corrected/<history id>/<thread>`: ids and the word only.

## Learning

Mail slice 8 (`lead/mailing.py`; decision 4). Nothing is learned or made on a dry run. On a real run, the keeper keeps per-sender evidence in `mail-learned.json` beside the lead's log. Each sender is kept only as a **keyed hash**: HMAC-SHA256 of the address, with a random key in `mail-learned.json.key`. Both files are mode 0600. The file holds no address, name or subject, only each sorted thread's id, its category and the time, for 30 days. A new key forgets everything, because the old hashes no longer match anyone.

- **A filter that only adds a `Ghosts/` label** is made at once, for a sender of a label-only category (`fyi`, so `Ghosts/FYI`), and listed with Undo like any act.
- **A filter that takes mail out of the inbox** (the category's label, plus archive) is made by itself once the keeper sorted **at least 5 messages** from that sender into the same category, **over at least 7 days**, with none corrected. Any other category in between means no filter.
- At most one filter per sender, and at most 20 a day per mailbox. Only for `fyi`, `receipt`, `notification` and `newsletter`. Never for flagged mail, mail claiming the business's own domain, or customers' mail (never read).
- The filter's sender is the address the desk read from the message's own From, never the model's words. The desk builds the filter and refuses a forward ([Filters](#filters)). Its reason is fixed words with no address.
- **One correction** of a sender's mail means no filter for that sender, and takes back a filter already made for them (its `undo`).
- **The same correction twice** for a sender is a hard rule: the act it took back is no longer done to that sender's mail. For example, two `unarchived` means "never archive this sender"; the label still goes on.

**Make this a filter?** Before the 5 cases over 7 days are in, the founder is asked. Once 3 messages from a sender were sorted into the same category that archives, none corrected, the keeper's pass report carries a proposal (`proposals` in `POST /v1/lead/mail/report`: a new `proposal_id`, the thread, the category, its `Ghosts/` label, `archive`, the count and fixed words). The broker checks that the thread was handed to the keeper and writes it to the store as `mail.proposed`, a card on the owners-only mailbox page ([sessions.md](sessions.md#the-mailbox)). It carries no address: the keeper keeps the proposal against the sender's hash. Each sender is offered once.

The founder answers on the page, `make` or `not_now`. The broker checks the store for answers every 30 seconds and wakes the waiting keeper (`wait` answers `decisions: true`). The keeper takes them (`POST /v1/lead/mail/decisions {schema: 1, done: []}`) and acts on each:
- **`make`:** it reads the proposal's thread again (`mail_thread`), finds the message whose sender has that hash, and makes the filter (label + archive) from that From by code.
- **`not_now`:** no filter takes that sender's mail out of the inbox, not even by the evidence later.
It then tells the broker how each went (`done`, `done` or `refused` with fixed words), and the broker tells the store. A proposal the keeper no longer knows, or whose thread no longer has a message from that sender, is refused. Nothing is offered or taken on a dry run.

## The cursor

`mail_changes` reads `users.history.list` from the broker's own cursor per mailbox, then moves it past what it answered. The cursor is a Gmail history id: a number marking a position in the mailbox's change log, like a page number, never anything a message says. It is kept in the broker's memory and its state file (`state.py`, beside the tickets and grants it already keeps), so a restart carries on from where it was instead of missing what came in meanwhile. Gmail keeps a history id for at least a week, usually; an older one is refused (404), and the cursor starts again at the mailbox's current position with `reset`.

`/v1/lead/mail/wait` asks each mailbox's position (`users.getProfile`) at most once a minute while the keeper waits, and answers as soon as one moved past its cursor. A mailbox with no cursor yet counts as new: the keeper's first `mail_changes` starts it.

### The event bus's own cursor

The agents' mailbox as an event source (`agents-mail`, [events.md](events.md#pubsub)) keeps a cursor of its own, apart from the keeper's: its notices come through Gmail's `users.watch` and Pub/Sub, and the broker reads `users.history.list` from that cursor (kept in the state directory, `event_mail_cursors.json`, numbers only), then each new message's `From` and `Subject` headers alone (`format=metadata`), to classify it as a cloud alert, a vendor notice, billing, legal or other. Both headers are dropped once it is classified: the event carries the sender's domain and the kind, and for customers' mail (by the marking above) not even the domain. The keeper's own cursor and reads are unchanged; the event wakes it (`/v1/lead/mail/wait` answers at once).

## What is never written down

No subject, body, address or attachment name goes to disk, the session store, a log line, GitHub or a notice. The answer goes to the lead's mail keeper and nowhere else.

- **The log line** of a mail read: the route, the read, the accounts, how many messages, how many withheld, and the reason word.
- **The state file**: the history cursors, numbers, and the ids of the drafts the desk made with their thread ids.
- **The store**: nothing from a read. A page's `google.mail` reading holds codes, counts, account names and Gmail links: never a subject, body, name or address. The mail session (`mail.triaged`, `mail.acted`) is the store's next step, and carries ids, label names, counts and reasons only.

`broker/tests/test_mail_desk.py` reads mail with distinctive words through the lead's port and checks that none of them is in a log line, a file the broker wrote, or anything sent to the store; and that every other door refuses a mail read.

## What Gmail allows, and what the code does

| | Gmail allows with these scopes | The desk |
| --- | --- | --- |
| Read, labels, filters | yes | reads |
| Draft (`users.drafts.create`, `users.drafts.delete`) | yes | a reply draft in its own thread, checked ([Drafts](#drafts)); only its own drafts deleted |
| Label, archive, mark, star | yes | a `Ghosts/` label, archive, read, star on a handed thread, each with its reverse ([Acts and Undo](#acts-and-undo)) |
| Make a filter | yes | one sender, a `Ghosts/` label, archive or mark read, never a forward ([Filters](#filters)); only its own deleted |
| Trash (Gmail's 30-day trash) | yes | only with the founders' `delete` switch on ([Send and delete](#send-and-delete)) |
| Send (`users.messages.send`, `users.drafts.send`) | **yes**, `gmail.modify` covers it | only one of its own drafts, with the founders' `send` switch on, at most 5 a day ([Send and delete](#send-and-delete)); otherwise never: the desk's only writes are `POST drafts`, `DELETE drafts/<its own id>`, `POST threads/<id>/modify`, `POST labels` and `DELETE labels/<a label it made>`, by code. A later send waits behind a founder's switch |
| A filter with `forward` (to an address the mailbox may already forward to) | yes, with `gmail.settings.basic` | never made; an existing one is listed with `forwards` |
| A new forwarding address, auto-forwarding | no: `gmail.settings.sharing`, a service account's only | — |
| Delete forever (`messages.delete`, `batchDelete`, `threads.delete`) | **no**: those need `https://mail.google.com/`, never asked | — |

## Google's documentation (read 2026-12-02)

["Choose Gmail API scopes"](https://developers.google.com/workspace/gmail/api/auth/scopes), [users.history.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list), [users.messages.send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send), [users.messages.delete](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/delete), [users.settings.filters](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.filters), ["Manage Gmail filters"](https://developers.google.com/workspace/gmail/api/guides/filter_settings), ["Manage email forwarding"](https://developers.google.com/workspace/gmail/api/guides/forwarding_settings). More in [google.md](google.md#googles-documentation-read-2026-11-30).
