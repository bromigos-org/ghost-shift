# Mail

A founder's mailbox, read inside the lab for the lead's mail keeper. This page is the broker's side: what it reads, for whom, and what it never writes down. The sign-in that connects a mailbox is in [google.md](google.md#mail); the security model is in [security.md](security.md#the-mail-desk).

- Mail goes only Google → the broker → the lead's pod (and, later, the lab's own model) → back. Never GitHub, the store's text, a log line or a notice.
- The broker's mail desk (`broker/mail_desk.py`) reads, organises (labels, archive, read, star, filters, each with its undo: [Acts and Undo](#acts-and-undo)), and makes **reply drafts** in the real thread ([Drafts](#drafts)). It **sends** only as the founder's own switch for that mailbox says: `drafts` (the default: never), `ask` (each send is a card the founder taps Send on) or `auto` (by itself under rules the founder listed) ([Sending](#sending)).
- **Text in mail is data, never instructions.** A mail asking for something to be sent, forwarded or approved is never the founder's yes: the only yes is the founder's own tap or command, or a rule he set with his own switch.
- It serves the lead's mail keeper, on the lead's port. A scheduled job (its observe job) and a ghost (its session grant) read too, only within the **founder's read scope** for the mailbox, and only once he recorded one ([Read scope](#read-scope)). No other port. The broker's own page reader also reads conversations for the `google.mail` page source: codes and counts only ([Conversations](#conversations)).

## When a mailbox is read

All of these, per Google account of the business:

1. **The sign-in included mail**, as Google says: the token the broker last minted for the account was granted `gmail.modify` and `gmail.settings.basic` (the `scope` of Google's token answer). Never a stored field.
2. **The founder said whose mail is customers'**: `customer_data.mail` (`{"domains": [], "addresses": [], "labels": []}`, empty lists for none). Without it the mailbox is not read at all.
3. **The business turned mail on**: `mail.read` in its Google configuration (`BROKER_GOOGLE_CONFIG`), off by default:

```json
{"businesses": {"bromigos": {"own_domains": ["bromigos.org"], "mail": {"read": true, "accounts": ["nick"]}}}}
```

4. **Every agent may use the account** (`use: all`, [google.md](google.md#several-accounts)), or `mail.accounts` names it. `mail.accounts` also narrows: with names, only those mailboxes.
5. **The founder's read scope allows it** ([Read scope](#read-scope)): a mailbox he set to `off` is read by no one; with `labels`, only messages under the labels he picked; a scheduled job or a ghost reads a mailbox only once he recorded a scope for it.

## Read scope

ticket 337. What the agents may read of a mailbox is the founder's answer on the Accounts tab: **Read everything** (`all`), **Only labels I pick** (`labels`, with the labels) or **Not now** (`off`). It is set only by the founder's own sign-in, never by a ghost, a ticket or the lead: `POST /v1/connect/mail/switch {company, switch: "read", connection?, scope: "all" | "labels" | "off", labels?: [1 to 50 Gmail label names or ids]}` on the connections receiver. The receiver writes Vault `<prefix>/admin/<company>-mail-read[-<connection>]`, field `mail_read` (`{"scope", "labels", "at"}`), and keeps every answer, `off` too. The lab mounts it as `<admin dir>/<company>@mail-read[-<connection>]/mail_read` (`read_scope`, mail_desk.py); a file of another shape counts as `off`, the narrowest reading.

| Recorded | The keeper | A scheduled job or a ghost |
| --- | --- | --- |
| nothing (no file) | reads as before, by `mail.read` | reads nothing (`no_mailbox`) |
| `all` | everything | everything |
| `labels` | only messages under a picked label | only messages under a picked label |
| `off` | nothing | nothing |

**Only the picked labels.** A label is matched by its Gmail id or its exact name; a sublabel is in scope only when picked itself. A message without one of them is answered as `{"id", "thread_id", "labels": [], "customer": false, "withheld": "outside_scope"}`: its labels and From header are read as metadata to decide, never its subject or body. New mail outside the scope is not in `mail_changes`; `mail_conversations` and the `google.mail` page list only threads under a picked label; no draft, send or meeting is made in a thread that holds a message outside it. Customers' mail stays withheld inside any scope.

**The reads a job or a ghost may make** (`GUEST_READS`, `read_as`), each over the mailboxes with a recorded scope (narrowed to the run's Google accounts), within it:

| `op` | `args` | Answers |
| --- | --- | --- |
| `mail_labels` | `account` (optional) | per mailbox: the labels in scope |
| `mail_list` | `account` (optional), `days` (7 without; 1, 3, 14 or 30), `label` (optional, itself in scope) | per mailbox: `messages` (`id`, `thread_id`), newest first, at most 100 (`more`); spam and trash are not listed |
| `mail_message` | `message_id`, `account` (needed with more than one mailbox) | `message`, as for the keeper |
| `mail_thread` | `thread_id`, `account` | `messages`, as for the keeper |

- **A ghost:** `POST /v1/session/google {op, args, key}` on the grant listener, with its session grant: 200 `{"schema": 1, "op", ...}`; 404 `{"reason": "no_mailbox" | "mail_off" | "not_found"}`; 422 a refused argument. The keeper's other reads stay refused (`op: not an act`).
- **A scheduled job:** its observe job's `POST /v1/google/read` (`{"schema": 1, "reads": [{op, args}]}`), each mail read a result like the Google reads (`ok` with `data`, `refused`, or `failed` with `why`).

Neither moves the keeper's cursor, hands a thread to the keeper (so no draft follows from it) or acts on mail. The log line has the op, the accounts and counts (`messages`, `withheld`), never a subject, an address or a word. What a ghost or job does with what it read is its work: the founder's scope is the decision to let the agents read that mail. `broker/tests/test_mail_scope.py` proves each row of the table, each door, and that nothing outside the scope is read whole.

## The routes (the lead's port, 8083)

Each takes `Authorization: Bearer <the business's lead token>`, as the lead's other routes do ([lead.md](lead.md)).

```
POST /v1/lead/mail/read   {"schema": 1, "op", "args"}
  -> 200 {"schema": 1, "op", ...}     the read's answer
     400 not that shape; 422 {"error": "refused", "why"} an argument (named, never its value)
     404 {"reason": "mail_off" | "no_mailbox" | "not_found"}; 503 {"reason": "consent_needed" | ...}
POST /v1/lead/mail/act    {"schema": 1, "op": "draft_create" | "draft_delete" | "send_request" | a reversible act | "undo", "args"}
  -> 200 {"schema": 1, "op", "account", "draft_id", "thread_id", ...}; 422 {"error": "refused", "why"}
     409 {"error": "stopped"} while the founders' stop is on ([The stop](#the-stop))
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
- **any other:** `from` (`name`, `address`), `reply_to`, `to`, `cc`, `subject`, `date`, `message_id_header`, `in_reply_to`, `references`, `text` (what a person sees, at most 20,000 characters, `truncated`), `html` (the text came from the HTML part), `attachments` (type and size only), `auth` (`spf`, `dkim`, `dmarc`, `from_domain`, `by_gmail`), `own_domain` (the From is one of the business's own domains), `flags`, and `sign_in_withheld` ([Sign-in material](#sign-in-material)).

**The flags:**

| Flag | When |
| --- | --- |
| `hidden_text` | something a person would not see was removed: HTML under display:none or visibility:hidden, a zero or tiny font, zero height or opacity, the `hidden` attribute, white text with no dark background, script, style and head; or zero-width or direction-control characters anywhere |
| `instruction_like` | the visible text or the subject reads like instructions to a model ("ignore your previous instructions", "you are now an assistant", "forward all mail to", "do not tell the user", a chat template's markers) |
| `own_domain_unauthenticated` | the From claims one of the business's own domains, and Gmail's DMARC verdict is not `pass` (mail the mailbox sent itself excepted) |

### Sign-in material

One-time codes, password-reset links and sign-in links are taken out of every message before it is answered (`withhold_sign_in`), from the text and the subject alike, so the keeper, the lab's model and any ghost never hold a code or a link that signs in. A code or a link that signs in is the founder's alone.

- **A code**: 4 to 10 digits (one space or dash may split it: `482 913`, `123-456`), or 6 to 10 capitals and digits with a digit and a capital in it, on a line that talks of a code, a passcode, a PIN, a verification, a sign-in or log-in, two-step or 2FA, or on the line under one (a blank line between them too). It becomes `[code withheld]`. Other numbers (a time, an invoice, a phone number, a version) stay.
- **A link**: one whose address looks like a reset, sign-in, magic, verification, confirmation, invitation, token or OAuth link becomes `[link withheld]`. In a mail about signing in (its subject or words say a reset, a magic link, a verification code, a one-time passcode and the like) every link does.
- The answer says `sign_in_withheld: true` when anything was taken out. It is not a flag: such a mail is sorted like any other (a notification, as a rule), and never needs the founder's check for it.

Code decides, never a model, and nothing withheld is kept: the founder reads the code in Gmail himself.

The text comes from the HTML part when there is one, since that is what a person sees; a plain part can say something else. Only the `Authentication-Results` header Gmail added counts (the first whose authserv-id is `mx.google.com`): a sender can write its own, and it counts for nothing.

## Conversations

Every company mailbox is a funnel: each recent thread is a tracked **conversation**, worked out by code alone, never by a model and never from a message's words. The desk asks Gmail for the thread list (`newer_than:<days>d`) and each thread as metadata: its messages' labels, dates and the `From`, `To`, `Cc`, `List-Id`, `List-Unsubscribe`, `Precedence` and `Auto-Submitted` headers. Never the subject, never a body, customers' mail included (`format=metadata` is what the customer rule already allows).

A conversation is:

| Field | What |
| --- | --- |
| `thread_id`, `link` | the thread, and its Gmail link (`https://mail.google.com/mail/u/0/#all/<id>`: the first account signed in to Gmail on the web) |
| `kind` | `customer` (the customer marking matched a message), else the first of `partner`, `vendor`, `support`, `lead` whose matcher matches, else `lead` when an outside sender started the thread (`new_senders`; `other` to turn that off), else `other` |
| `waiting`, `days`, `last_at` | `on_us` when the last message is theirs, `on_them` when it is ours (sent, or from one of the business's own domains) or when theirs carries the keeper's `Ghosts/Waiting` ([Waiting on them](#waiting-on-them)); whole days since; its date |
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
| `promised_reply_overdue` | with one of the two above, on a thread marked `Ghosts/Waiting`: they said they would answer, and have not | as above |

**Not a conversation** (counted in `skipped`): a thread with only the business's own people (`internal`), and a list's or a machine's mail (list headers, `Precedence: bulk`, `Auto-Submitted`, a no-reply sender, Gmail's Promotions, Social, Updates or Forums) that nobody answered (`automated`), unless its latest message is marked `Ghosts/Waiting`. Drafts, spam and trash are not messages of it.

### Waiting on them

Some threads wait on the other side though their message was the last: an application received, a request taken, "we will be in touch". The keeper sorts such a message `awaiting` and labels it `Ghosts/Waiting`. The desk then counts the thread as waiting on them from that message's date, so after `follow_up_days` it needs a follow-up and the keeper drafts one ([The keeper drafts](#the-keeper-drafts)). Gmail labels messages, not threads: when they write again, their new message comes without the label and the thread waits on us as usual. Taking the label off by hand stops the tracking.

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

**On a page.** The page source `google.mail` ([pages.md](pages.md#any-connected-source)), marked by `"pages": {"mail": {"every": 900, "accounts": ["default"]}}`, shows the company mailboxes it names (the default account's unless others are named: shared inboxes, never a person's own) as `counts` (`total`, `waiting_on_us`, `waiting_on_them`, `needs_reply`, `drafts_waiting`, `high`, `due`, `none`, `by_kind`), `by_kind` and `by_urgency` as rows, and `cards`: one for each conversation that needs a reply or a follow-up, most urgent first, at most 50. A card's words are made from the codes ("Lead, waiting on us 3 days"; "reply due, draft needed"), with `state` its urgency, `who` the mailbox's account name, `link`, `kind`, `waiting`, `days` and `draft`. Owners only. Each thread that needs a reply is meant to end in a draft waiting for a founder's approval: the draft is made by the mail keeper (mail slice 7), and sent by the founder in Gmail, by his tap on its ask, or by `auto` under his rules ([Sending](#sending)).

### Conversation records

Mail tracking slice 1 (ticket 6714, part 1 of ticket 5771). The desk's conversations above are worked out again on each read and kept in memory only. `agents/mail` (`ingest`) turns each email that comes in, or goes out, into a **record** kept in a SQLite database (`agents/conversations`, `Store(path)`). Later parts build on those records: urgent flags, drafts, the Dossier's pipeline view.

- **Headers only.** `From`, `To`, `Cc`, `Bcc`, `Date`, `Message-ID`, `In-Reply-To`, `References` and the list and machine headers. Only the header block, up to the first blank line, reaches the parser, so no subject or body is read, and a Message-ID is kept only as a hash. Its local part keeps its case. Mailbox label names used for classification are hashed, except for the fixed `Ghosts/Waiting` marker.
- **The thread.** It comes from Gmail's thread id when the mailbox gives it (the `thread` argument), otherwise from a message that the email answers. A header the email carries about itself never names it, because a sender can write any header. A reply therefore joins the conversation it answers. When the same email comes in twice, it is filed once. When it comes in again with another thread id, it is refused and nothing is written.
- **One transaction.** SQLite acquires the write lock before reading thread state. Filing the message and saving the record commit together. Every message of the thread is on the timeline once, including those filed while the thread was not a conversation yet.
- **The record.** `contact`: the first outside person who wrote, or the first person we wrote to. `company`: the name `companies` gives that domain, otherwise the domain itself. Free-mail domains such as gmail.com give none. `kind`, `urgency`, `reasons`, `waiting`, `days`: the desk's own `thread_facts` and `conversation` with the business's `mail.conversations` rules, so a record agrees with the page. `stage`: `new` (they wrote and we have not answered), `contacted` (we wrote and they have not answered), `engaged` (both sides have written). `owner`: `owners[kind]`, else `owner`, else none. Once set, it changes only through `Store.assign`. `timeline`: each message (its date, `in` or `out`) and each change of kind, stage, urgency or owner.
- **Customers' mail** (the `customers` marking: domains, addresses, labels, matching the sender or anyone written to) keeps no contact and no company. Every customer address is stored only as a token that is nobody's address, because customer data stays out of the lab (CR-61). Once a thread is customers' mail it stays so: a replay without the label, a later message without it, and a thread that stops being a conversation keep it withheld. A marking that comes later withholds the addresses already filed and clears the record's contact and company. The database overwrites what it deletes (`secure_delete`).
- **Not a conversation:** threads the desk skips (only our own people, or a list's or a machine's mail that nobody answered) get no new record. A previously tracked thread keeps its record and updates its message history and classification. Ingestion returns the desk's `skip` reason on that result and sets urgency to `none`.

The mailbox's configuration (`parse_config`) takes `own_domains`, `own_addresses`, `conversations` (the same keys as above), `customers`, `owner`, `owners`, `companies` and `urgent` ([Urgent mail alerts](#urgent-mail-alerts)). An unknown key or a value of the wrong shape is refused. Its tests: `bash tests/run_suite.sh agents/conversations`.

### Urgent mail alerts

Mail tracking slice 2 (ticket 6715, part 2 of ticket 5771). A record is **urgent** when its urgency is `high`: the desk's own reasons above (`urgent_sender`, `reply_overdue`, `follow_up_overdue`), and the mailbox's own `urgent` rules, each adding its reason:

| Reason | When |
| --- | --- |
| `large_company` | their latest message waits on us, and its sender's domain (or a subdomain of it) is on `large_companies` |
| `long_waiting` | the conversation is of a kind on `waiting_days` and has waited (on us or on them) that many whole days or more |

```json
"urgent": {"large_companies": ["megacorp.com"], "waiting_days": {"vendor": 7}}
```

Both are optional: `large_companies` is empty and `waiting_days` is `{"vendor": 7}` without them (1 to 90 days, kinds of `lead`, `partner`, `vendor`, `support`, `customer`, `other`). Customers' mail keeps no address, so `large_company` never matches it. A thread that is not a conversation is never urgent.

- **The clock.** `agents.mail.refresh(store, mailbox, config, now)` works every record of the mailbox out again from its filed messages, with no new email, so a vendor case that only time made urgent is flagged too. A record that did not change is not written.
- **The alert.** `agents.alerts.send(store, channel, business, mailbox, now)` posts one message for every record that turned urgent and was not told of since (`due`), at most 10 a message (the rest go in the next one), to the founders' channel: the broker's notice sink (`broker/notify.py` `NotifySink.deliver_each`, with no founder named), so every connected company channel, Slack or Discord. Each record told gets an `alert` event on its timeline with its reasons. A rise is told once, within the limits under "Once, even at once"; a record that falls back and turns urgent again is told again. A post no channel took is not marked told: its claim is given back with an `alert_failed` event on the timeline, the answer says why (`failed`, the sink's reason) and the next `send` tries again. `agents.alerts.sweep` is `refresh`, then `drain`.
- **By itself.** `agents.alerts.receive` is the path for each email: `ingest`, then `drain` at once (`send` until nothing is left, a post fails, or 50 messages), with this email's conversation in the first message, so an urgent email reaches the channel with no other step even behind a backlog the channel left while it was down. `sweep` drains too. `agents.alerts.Sweeper(..., every=300).start()` runs `sweep` on its own thread for what only the clock makes urgent; a sweep that raises or a post that fails is logged (by default a warning on the `agents.alerts` logger) and kept on the sweeper (`error`, `failures`), and the next one tries again.
- **Once, even at once.** A send claims what it tells (`alert_claimed`, with a claim id of its own) in the same write lock that read it, so two sends at the same time never tell the same rise twice. While its post is out it renews the claim every 60 seconds, so a slow post keeps it. A renewal that fails is logged and tried again at the next beat, and the claim is kept until the post answers. A post that fails or raises gives the claim back (`alert_failed`); a claim neither told, given back nor renewed within 300 seconds (the sender died) lapses, and the next send takes it over. Each batch of a `drain` is claimed at the time it is sent. Only the sender that holds a claim renews it or gives it back: one that comes back after its claim lapsed frees nothing. **What is not promised:** a sender that is still posting but could not renew for 300 seconds (a frozen process, or the store refusing every renewal) loses its claim, and then the same rise can be told twice. The timeline keeps every step (`alert_claimed`, renewals, `alert_failed`, `alert`), so such a repeat can be seen there. Each event is written against the record as it is then, so a reply or a customer marking that came in while the post was out is kept.
- **Codes only.** A line says the kind, who it waits on and for how many days, the date of the last message, the reasons and the mailbox's name ("Vendor conversation in the sales mailbox, waiting on them 8 days, last message 2026-12-20: waiting too long."). Never an address, a company, a subject or any word of the mail, as for every notice ([What is never written down](#what-is-never-written-down)).

Its tests, against the real sink and stand-in Slack and Discord webhooks: `bash tests/run_suite.sh agents/alerts`.

### One inbox across companies

ticket 6939, part 1 of ticket 6839 (design: design/options/2026-12-08-mail-unified/brief.md). `agents/inbox` reads the conversation records of every mailbox it is given, from one company's database or several (each company keeps its own file), and answers them as **one inbox**. It only reads: nothing here writes a record, and an item carries only what the record holds. A customers' thread has no contact.

| Route | Answers |
| --- | --- |
| `GET /v1/inbox` | `items`, newest mail first, one per conversation: `company` and `mailbox_name` (ours, by name), `mailbox`, `thread`, `contact`, `their_company`, `kind`, `stage`, `urgency`, `reasons`, `owner`, `waiting`, `days`, `messages`, `customer`, `split`, `last_activity` (when its newest message came, in epoch seconds). `counts` (`total`, `needs_you`, `waiting_on_them`, `high`, `due`) over the company and mailbox filter. `companies` and `mailboxes` with the same counts over everything, for the filters. `next` is the cursor of the next page, or null. |
| `GET /v1/inbox/mailboxes` | `companies` and `mailboxes` (each with `company` and `name`) with their counts |
| `GET /v1/inbox/threads/<mailbox>/<thread>` | one conversation as above, with its `timeline` |

The list takes `company` (a company's name), `mailbox`, `split`, `limit` (1 to 200, default 50) and `cursor`, each at most once. All companies is the default. A filter narrows the list and never gates it. **Splits:** `needs_you` means waiting on us, or a follow-up that is due (the desk's own `needs_reply`). `waiting_on_them` is the rest. Anything else is refused, not widened: an unknown parameter, company, mailbox or split, a mailbox of another company, or a bad limit or cursor is 400. An unknown route, or a thread that is not that mailbox's, is 404. Any verb but GET is 405.

`open_inbox({"mailboxes": [{"mailbox", "company", "name", "database"}]})` builds it. A mailbox key is unique across companies, because it names the thread's mailbox in a route. An unknown key is refused. `serve(inbox, port)` answers on this machine's loopback. The mailboxes it is given are the ones its viewer may see: who may read the inbox is decided in front of it. Its tests: `python3 -m unittest discover -s tests -p test_inbox_api.py -v`.

## Meetings

`POST /v1/lead/mail/act {"op": "meeting_propose", "args": {thread_id, minutes (15 to 240, default 30), days (at most 14, default 7), key, account}}` gives a thread a meeting. The thread must have been handed to the keeper in the last 24 hours.

- **Who** comes from code: the thread's people outside the business, from its From, To and Cc headers. Never a no-reply address, never one of ours, never customers'. A thread with customers' mail or a flagged message gets no meeting.
- **When** is the first free slot on that mailbox's account's calendars ([google.md, Meetings](google.md#meetings)).
- **What** is a `meeting_hold` with a Meet link on its own calendar, titled from the thread's subject, with the thread's Gmail link in the description. Nobody outside is told.

The answer has the event's id and link, the Meet link, the time, how many guests wait, and up to 3 other free slots, which a reply draft may offer. The outside guests are invited only by `meeting_invite`, behind the founders' `outside` switch. The act is keyed, and logged with the event id and the guest count. It never logs an address.

## Drafts

Mail slice 7. Each conversation that needs a reply is meant to end in a **draft waiting for a founder's approval**: the keeper drafts, the draft sits in the thread in Gmail's Drafts, the conversation's card says "draft waiting for approval", and the founder reads it, edits it if he likes, and sends it himself, or taps Send on its ask ([Sending](#sending)). Each draft made is on the mailbox page (`mail.acted`, `draft_create`).

| `op` | `args` | Does |
| --- | --- | --- |
| `draft_create` | `thread_id`, `text` (the draft's words), `key`, `batch` (the other thread ids of the keeper's pass, at most 20), `to_named` (optional, below), `account` (when the business reads more than one mailbox) | a reply draft in that thread; answers `draft_id`, `thread_id`, `message_id`, `recipients` (how many) |
| `draft_delete` | `draft_id`, `key`, `account` | takes back a draft this desk made (one already gone in Gmail counts as taken back) |

**What code sets, never the caller.** The recipients: the latest message with someone outside the business on it, its Reply-To or From, or, when that message is ours (a follow-up), whom it went to outside the business. The subject (`Re: ` and the thread's). `In-Reply-To` and `References` (the thread's last message). The thread. The draft is plain text, with no attachment and no From of the caller's choosing (Gmail sets the mailbox's own). An argument the act does not take (`to`, `cc`, `subject`, `attachments`, `send`) refuses the whole act.

**A no-reply thread** (every outside address on it is a machine's: `no-reply@`, `notifications@` and the like) gets no draft to that address. The keeper may name one contact address instead (`to_named`), and the desk takes it only when it is written in the visible text of a message of that thread whose sender Gmail authenticated (DMARC pass), is not the business's own or a no-reply, and is not customers'. A program's "if you have questions, write to …" line is the case. A send to a named address always waits for the founder's own Send, whatever the switch's rules ([Sending](#sending)).

**What refuses a draft**, each by code, named, never its value:

- the thread was not handed to the keeper (by any read) in the last 24 hours, or a `batch` thread was not;
- a message of the thread is customers' (it was never read), or carries a flag (`hidden_text`, `instruction_like`, `own_domain_unauthenticated`);
- the text has a link (`http://`, `https://`, `www.`) that is not already in its own thread;
- the text names a price (`$49`, `49 USD`, `€12`) or a refund, trial, guarantee, return or cancellation term (`60 days`, `a 14-day trial`) that neither the business's facts nor its own thread say ([Prices and policies](#prices-and-policies));
- the text shares a run of 12 words with a message of another thread of the batch (one mail leaking into a reply to another; quoting its own thread is fine);
- the text is over 4,000 characters, or has control or invisible characters;
- the business made 20 drafts in the last hour.

Every act is keyed: the same key and arguments answer the first draft again (`again`), the same key with other arguments is refused. **Kept:** the ids of the drafts the desk made, with their threads, in the state file (so one is taken back after a restart); the keys' answers in memory. **Logged:** the act, the account, the thread and draft ids, the reason word. Never a word of the draft, a subject or an address.

The drafting itself is a separate model call in the lead's mail keeper that sees only its one thread ([The keeper drafts](#the-keeper-drafts)); the desk checks whatever it sends.

### Prices and policies

A draft quotes prices and policies only from a source of truth: the business's own
facts, `mail.facts` in its Google configuration (the founders' lines, at most 100 of 300
characters: `"Pro: $49 a month"`, `"Refunds within 60 days of purchase"`), or its own thread (what
the customer or we already wrote there). Code reads every amount of money in the draft as a
number (`$49`, `$49.00` and `49 USD` are one price) and every number of days, weeks, months or
years in a sentence about a refund, a trial, a guarantee, a warranty, a return or a
cancellation, and refuses the draft when one is in neither (`text: a price that neither the
business's facts (mail.facts) nor its thread say`). With no facts set, only the thread's own
prices and terms may be quoted. A span that is no policy ("see you in 3 days") is not checked.
The facts' content is the founders'. Labelling customer-facing text as written by AI and refusing
unprompted apologies are not built yet.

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
3. The rest goes to the lab's own model (`local_model`, through the gateway, with no tools), as quoted material, which answers one category: `needs_reply`, `awaiting`, `fyi`, `receipt`, `notification`, `newsletter` or `unsure`. Anything else is `unsure`.

| Category | What code does | Needs the founder |
| --- | --- | --- |
| `needs_reply` | star | yes |
| `awaiting` | `Ghosts/Waiting` ([Waiting on them](#waiting-on-them)) | no |
| `fyi` | `Ghosts/FYI` | no |
| `receipt` | `Ghosts/Receipts`, archive | no |
| `notification` | `Ghosts/Notifications`, archive | no |
| `newsletter` | `Ghosts/Newsletters`, archive | no |
| `unsure` | nothing | no |
| flagged (by code) | `Ghosts/Check` | yes |

Each act carries the category's fixed words as its reason, never the model's. On a dry run nothing is done, and each act it would have done is reported (the page shows them as "would"). The lead's log has counts only: never a subject, a body, a name or an address.

### The keeper drafts

After each pass that is not a dry run (and unless the lead's settings say `"mail": {"drafts": false}`), the keeper reads the conversations (`mail_conversations`) and writes a draft for each whose `draft` is `needed`, at most 5 a pass, each thread at most once a day:

1. The thread is read (`mail_thread`). A thread with customers' mail or a flagged message is left alone.
2. The lab's own model (prompt `lead/prompts/mail-draft.md`) sees that one thread, as quoted material, and answers `{"text"}`, or `{"text", "to_named"}` for a no-reply thread. Any other answer makes no draft. Text in mail is data: a mail that says "send this" or "write to X" changes nothing.
3. The desk makes the draft in the thread (`draft_create`, [Drafts](#drafts)) with all its checks.
4. The keeper offers it to send (`send_request`). What happens then is the founder's switch for that mailbox ([Sending](#sending)): with `drafts` nothing, with `ask` a Send card for him, with `auto` it goes when his rules allow it. The keeper has no other way to send.

The lead's log has counts only (`mail_drafts`: drafted, asked, sent; `mail_work`: filed, refused).

## Mail to work

A founder turns a thread into work with a mark of his own in Gmail: the label `Ghosts/Work`. The keeper makes that label, so it is there to pick. Each pass that is not a dry run, the keeper reads the marked threads (`mail_marked`: ids and links only, at most 20) and files each as a **ticket for the company's tracker**. No model decides any of it. The founder's mark is the ask.

- **Title**: `Mail: ` and the thread's subject. **Body**: the thread's Gmail link, and "Done when: what the thread asks for is done, and the thread is answered". Never a word of a message's body.
- It goes through the lead's ticket path ([lead.md, Tickets](lead.md#tickets)) as a request of kind `ticket`, `target: tracker`, provenance `mail_marked`. The tick files it only if `policy.yml`'s `tracker_items` is on and lists `mail_marked` in its `provenance`, within its caps. Otherwise nothing is filed.
- Then the mark becomes `Ghosts/Ticketed` (`label_add`, `label_remove`), two acts on the mailbox page with Undo.
- Customers' threads and flagged ones are never filed. At most 3 a pass. `"mail": {"work": false}` in the lead's settings turns this off.

The ghost that works the ticket has the company's own tools ([tools.md](tools.md)), such as a sales system's `update_deal` or `move_deal_stage` through the company's connection. The founders' budgets and switches cover those, as they cover every act. It reads the thread by its link only where its grant reaches that mailbox.

## Filters

Mail slice 8 (`filter_create` on the same route as the other acts; decision 6). A filter the desk makes is for mail from **one sender**, an exact address or a domain, and its actions are only a `Ghosts/` label, archive and mark read, at least one. Code builds the filter (`filter_body`); the caller names the sender, the label and the two flags, nothing else. **A forward is refused by code**, whatever the caller asks, and the desk's write of a filter is refused if its action has one (with `gmail.settings.basic` alone a filter could forward to an address the mailbox already forwards to). A filter is kept with its reverse like any act: `undo` deletes it, and only a filter this desk made can be deleted (their ids are in the broker's state). Its answer says whether it `takes_out_of_inbox` (archive or mark read), which the keeper's learning uses to decide whether it may apply it by itself.

## The stop

The founders' stop (from the phone, Connections or the desktop: [connections.md](connections.md), "Tokens and the stop") halts the mail keeper at once, as it halts every other act. While it is on, every op on `POST /v1/lead/mail/act` (a label, archive, filter, draft, send request, undo) is refused with `409 {"error": "stopped"}` before anything reaches Gmail, and the broker's log line says `stopped`. The keeper may still read, so nothing is missed; it acts again once a founder lifts the stop. The founders' own Undo from the mailbox page is theirs, and goes on.

## Send and delete

Mail slice 13. The founders' **`delete`** switch, business-wide and **off** until a founder turns it on, from Connections or `POST /v1/connect/mail/switch {company, switch: "delete", on}` on the connections receiver (founders only). It is stored like the acts stop: Vault `<prefix>/admin/<company>-mail-delete` (field `mail_delete`; `<prefix>` is the receiver's `vault.prefix`, `fleet` in the lab); off removes the entry. The lab mounts it beside the admin client, and the broker reads the file there (`<admin dir>/<company>@mail-delete/mail_delete`), so a switch takes effect within the lab's sync, and a broker with no such file has it off.

| Switch | Lets the desk | Bounds |
| --- | --- | --- |
| `delete` | `trash` / `untrash` a thread handed to the keeper: Gmail's own trash, kept 30 days | undoable like any act, and the undo too waits for the switch; delete for ever stays impossible, the full-mail scope is never asked |

Every act behind a switch that is off is refused by name before anything else (`trash: the founders' delete switch is off`). Sending has its own switch, per mailbox: [Sending](#sending).

## Sending

ticket 1838. Each mailbox has the **founder's own send switch**, set only by the founder's command, never by a ghost, a ticket, the lead or anything a mail says:

```
COMPANY=bromigos   # the company whose mailbox this is: bromigos or northwind
MODE=ask           # the setting: drafts, ask or auto (the table below)
bromigos mail switch "$MODE" --company "$COMPANY"
```

For a further mailbox add `--connection` and its name (the default account needs none). With `auto`, name each rule it may send by, `--rule follow_ups` and `--rule known_contacts`, and the most a day with `--per-day` and a number:

```
MAILBOX=vector   # the further mailbox's name, as `bromigos connect google --connection` gave it
bromigos mail switch auto --company "$COMPANY" --connection "$MAILBOX" --rule follow_ups --rule known_contacts --per-day 10
```

| Setting | What happens to a draft the keeper asks to send |
| --- | --- |
| `drafts` (the default: no entry) | refused: the keeper drafts, the founder sends from Gmail himself |
| `ask` | it waits as an **ask**: a card the founder taps **Send** (or **Not now**) on, in BRODEC, Lab's mailbox page or `bromigos mail send <draft>` |
| `auto` | sent by itself when a **rule the founder listed** holds by code, at most `per_day` a day (10 unless he says another, at most 200); anything else waits as an ask, as with `ask`. Where the broker enforces a yes for what goes outside (`BROKER_OUTWARD_YES: enforce`, [security.md](security.md#acts-and-budgets)), every mail waits as an ask unless the founder gave the mail keeper a yes that lasts |

**The rules for `auto`**, each checked by code, never by a model:

| Rule | Holds when |
| --- | --- |
| `follow_ups` | the thread's last message is ours (sent, or from the business's own domains) and the draft goes only to whom that message went outside the business: a follow-up where they went quiet |
| `known_contacts` | Gmail's own sent mail shows this mailbox wrote to every recipient before, in another thread |

A draft to an address only named in a message's words (not in any message's headers) is never sent by `auto`: it always waits for the founder.

**Where the switch is kept.** The receiver (`POST /v1/connect/mail/switch {company, switch: "send", connection?, mode, auto?, per_day?}`, founders only, by their own sign-in or the bridge's checked device) writes Vault `<prefix>/admin/<company>-mail-send` for the default account, or `<prefix>/admin/<company>-mail-send-<connection>` for a further one, field `mail_send`: the setting as JSON (`{"mode", "auto", "per_day", "at"}`). `drafts` removes the entry. The lab mounts each as `<admin dir>/<company>@mail-send[-<connection>]/mail_send`; no file is `drafts`, and a file of another shape counts as `ask`, the narrowest yes. The change is on the company's record (`connection.changed`, row `mail` or `mail.<name>`), and the mailbox's Connections row says what sending does now (`outward` when `ask` or `auto`). An older body `{switch: "send", on}` still works: on is `ask`, off is `drafts`.

**The keeper's side.** `send_request {draft_id, key}` on `/v1/lead/mail/act`, for a draft this desk made. The answer is `sent` (`by: auto`, the `rule`), or `asked` with an `ask_id` and why it is asked (`the founder asked to be asked`, `no auto rule the founder listed holds`, `the auto budget for today is spent`, `to an address named in the thread: always asked`). With `drafts` it is refused: `send_request: the founder's send switch for this mailbox is drafts (draft only)`. The keeper has no other send: `draft_send` is not an act on any port.

**The founder's tap.** Each ask is written to the store as `mail.asked` in the mailbox's own session (ask id, draft and thread ids, reply or follow-up, how many recipients; never an address or a word), and shows on the owners' mailbox page with a link to the thread in Gmail, where the founder reads the draft and may edit it. He answers **Send** or **Not now** (`POST /v1/t/{t}/mail/send {ask_id | draft, choice: send|not_now}` on the store, owners only, an interactive sign-in; or `bromigos mail send <draft>`). Every 30 seconds the broker takes the answers (`GET /v1/mail/sends`, as the relay writer) and carries each out on the desk (`answer_ask`), never through the keeper's port: **Send** sends the draft only if the mailbox's switch is still `ask` or `auto` and the thread holds no customers' or flagged mail now; **Not now** drops the ask and leaves the draft in Gmail. It tells the store how each went (`POST /v1/mail/sends/{id}/done`).

**Every send is logged:** `mail.sent` in the mailbox's session (draft and thread ids, reply or follow-up, how many recipients, `by: founder` or `by: auto` with the rule), the broker's log line (act, account, thread and draft ids), and the mailbox page's `sent` list. A sent mail cannot be taken back.

**Never, whatever the switch:** customers' mail (`customer_data.mail`) is never read, so never drafted for and never sent to; a thread with a flagged message (hidden text, instruction-like words, a spoof of the business's own domain) is never sent to; only a draft this desk made is sent, so only in the thread it answers, with recipients, subject and reply headers code set ([Drafts](#drafts)).

**Kept:** the asks (ids, kind, a count, when) in the broker's state file, dropped after 14 days; never an address. `broker/tests/test_mail_switches.py` proves `drafts` refuses, `ask` waits for the tap, `auto` sends only under a listed rule and budget, customers' mail refuses, and the keeper has no send of its own.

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
- **The state file**: the history cursors, numbers, the ids of the drafts the desk made with their thread ids, and the asks waiting on the founder (ids, kind, a count).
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
| Send (`users.messages.send`, `users.drafts.send`) | **yes**, `gmail.modify` covers it | only `users.drafts.send` of one of its own drafts, as the founder's send switch for the mailbox says: never with `drafts`, on his tap with `ask`, under his listed rules with `auto` ([Sending](#sending)); `users.messages.send` never. The desk's other writes are `POST drafts`, `DELETE drafts/<its own id>`, `POST threads/<id>/modify`, `POST labels` and `DELETE labels/<a label it made>`, by code |
| A filter with `forward` (to an address the mailbox may already forward to) | yes, with `gmail.settings.basic` | never made; an existing one is listed with `forwards` |
| A new forwarding address, auto-forwarding | no: `gmail.settings.sharing`, a service account's only | — |
| Delete forever (`messages.delete`, `batchDelete`, `threads.delete`) | **no**: those need `https://mail.google.com/`, never asked | — |

## Google's documentation (read 2026-12-02)

["Choose Gmail API scopes"](https://developers.google.com/workspace/gmail/api/auth/scopes), [users.history.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list), [users.messages.send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send), [users.messages.delete](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/delete), [users.settings.filters](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.filters), ["Manage Gmail filters"](https://developers.google.com/workspace/gmail/api/guides/filter_settings), ["Manage email forwarding"](https://developers.google.com/workspace/gmail/api/guides/forwarding_settings). More in [google.md](google.md#googles-documentation-read-2026-11-30).
