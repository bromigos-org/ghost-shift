# A business's Google Workspace

A company that runs on Google Workspace keeps its week there: the calendar, the documents, the founders' calls on Meet and the notes Meet writes about them. This page is how a business's scheduled jobs and ghosts read all of that and act on it, through the account broker in the lab.

- The founder signs in once.
- The credential stays in the broker, the only thing that ever talks to Google.
- Every argument is checked by code.
- Every act is recorded on the session that did it, with a link and Google's own revision.
- Nothing a document says is ever treated as an instruction.

Where a business sets up all of its tools, Google's among them, is [tools.md](tools.md): it carries this page's three steps in short and links here for the click-by-click detail.

## What it does

| What | Where |
| --- | --- |
| A schedule reads the coming week of the calendar | `tools: [calendar-read]` → `_calendar.json` |
| A schedule reads documents a ticket or a person points to | `tools: [drive-read]`, `drive: [<id or link>, ...]` → `_drive/<id>.md`, lines numbered |
| The call wrap-up finds the call's notes and transcript by itself | `meeting-read`: Meet's own notes and transcript for that date, before the tracker |
| A ghost at work, live in a call, reads and writes | the `ghosts` tool's `google_read` and `google_act`, on its session grant |
| The calendar on every surface shows "Founders call, 13:00" | the store's calendar (below, "On the surfaces"): needs a store change |

## How it connects

**Chosen: the business's own "Internal" OAuth app, and one founder's consent.** The alternative was a service account with domain-wide delegation. For a two-person company the Internal app asks less and reaches less:

| | Internal OAuth app, a founder's consent (chosen) | Service account, domain-wide delegation |
| --- | --- | --- |
| Who must act | the founder, once: a consent page | a Workspace super administrator, in the Admin console, and a key file |
| What it can reach | what the signed-in person can reach, with the scopes they allowed | every user of the domain, impersonated, for the listed scopes |
| The long-lived secret | a refresh token, in the secret store | a service account key; new Google Cloud organisations block making one by default (since 3 May 2024, `iam.disableServiceAccountKeyCreation`) |
| Google's review | none: an Internal app's sensitive and restricted scopes are not reviewed by Google | none either, but the key and the delegation are the organisation's to guard |
| Undo | the person removes the app at myaccount.google.com/connections, or the admin does | the admin removes the delegation |

Google's own wording: domain-wide delegation is for an app that must "access data for multiple users without individual consent", and only a super admin can grant it. That is more reach than a company of two needs.

**What it means in practice.**

- Everything the agents do in Google shows as the signed-in person: in a document's version history, as an event's organiser, as a comment's author.
- A business that wants its agents to show as themselves signs in with a Workspace account of their own (for example `agents@<domain>`). That is a paid seat, so it is the founders' decision.
- That account reaches only what is shared with it, which is the narrowest setup there is.

## Scopes, and what each is for

The owner chose broad access: the company runs itself through these.

| Scope | For |
| --- | --- |
| `openid`, `email` | knowing which account signed in, so another account is refused |
| `https://www.googleapis.com/auth/calendar` | every calendar the person can reach: read events, create, change and cancel them, answer invitations |
| `https://www.googleapis.com/auth/drive` | every Drive file the person can reach: read and export, create, upload, copy, rename, move, trash and restore, share and unshare, comments and replies. Docs API writes (a named section of a document) accept this scope too, so `documents` is not asked for |
| `https://www.googleapis.com/auth/meetings.space.readonly` | Meet's conference records, transcripts and smart notes (the "Take notes with Gemini" document) |

Not asked for:

- `drive.meet.readonly`: "files created or edited by Google Meet". It would be the narrow choice for reading notes alone, but `drive` covers it.
- `meetings.space.created`: that only sees spaces the app itself made. Meet links for new events come from the Calendar API (`conferenceData`).
- Gmail, unless a sign-in opts in: [Mail](#mail) below adds two Gmail scopes for that account alone. A business that does not opt in is never asked for Gmail.
- Sheets and Slides as their own APIs, Contacts, Admin SDK: not part of this work. Drive already reads Sheets (as CSV) and Slides (as text).

## The one-time setup (a founder who administers the Workspace)

Once per business, at console.cloud.google.com, signed in with the business's Google account:

1. **A project.** Pick the project list at the top, then **New project**. Name it "<business> agents", under the business's organisation, then **Create**.
2. **The APIs.** Go to **Menu > APIs & Services > Library**. Search for each of these and click **Enable**: *Google Calendar API*, *Google Drive API*, *Google Docs API*, *Google Meet REST API*. For [mail](#mail), also *Gmail API*.
3. **The consent screen.** Go to **Menu > Google Auth platform > Branding**. You see "Google Auth platform not configured yet": click **Get Started**.
   - **App name**: "<business> agents". **User support email**: yours. Click **Next**.
   - **Audience**: choose **Internal**. Click **Next**.
   - **Contact information**: your address. Click **Next**.
   - Tick **I agree to the Google API Services: User Data Policy**, click **Continue**, then **Create**.
   - Internal apps list no scopes and need no review by Google.
4. **The client.** Go to **Menu > Google Auth platform > Clients > Create Client**.
   - **Application type**: **Desktop app**. **Name**: "agents sign-in".
   - Leave **Use this client for an AI-powered agent** unticked: it cannot be changed later, and this sign-in does not need it.
   - Click **Create**. In the dialog that follows, click **Download JSON** at once: Google may not show the secret again.
5. **Only if the Workspace blocks unconfigured apps, or restricts Gmail** (the sign-in below then says the app is blocked by the administrator):
   - In admin.google.com, go to **Security > Access and data control > API controls > Manage Third-Party App Access**.
   - **Configure new app**: search for the client id from the JSON and set it to **Trusted**.
   - Or, in **API controls > Settings**, tick **Trust internal apps**: every Internal app of the organisation may then use restricted services.
   - Why it matters for mail: Gmail's two scopes are on Google's list of Gmail's high-risk scopes, and when an admin sets Gmail to **Restricted** in **Manage Google Services**, only apps marked Trusted (or Specific Google data) may use it; tokens of other apps are revoked. See [Mail](#mail).
6. **For the call's notes:**
   - In admin.google.com, go to **Apps > Google Workspace > Google Meet**. Check that transcripts (and "Take notes with Gemini", on an edition that has it) are allowed.
   - In each call, start the transcript or the notes: Meet only writes what was turned on.

Nothing here costs money on an existing Workspace. The Google Cloud project has no billing account and needs none for these APIs.

## Signing in (the founder's part)

**Who can run it today.** The owner, for every company: the command needs a Vault token that may write the company's entry, and the lab gives no one else one (there is no sign-in method to Vault in this lab; the owner's own token is the one with that right). The owner runs it once per company and chooses that company's Google account in the browser. A second founder cannot do it on their own until the lab gives them a Vault token for their company's path.

On the owner's computer, in a checkout of this repository, with their own Vault token (`VAULT_TOKEN`, or `~/.vault-token`), `VAULT_ADDR` set to the lab's Vault address, and `VAULT_CACERT` pointing at the lab's certificate authority if this computer does not already trust it:

```
GOOGLE="$(python3 -c 'import json; print(json.load(open("data/vault-paths.json"))["google"])')"   # the business's secret store path for Google
python3 scripts/google_signin.py --vault-path "$GOOGLE/bromigos" --domain bromigos.org \
    --customer-data none --client-file ~/Downloads/client_secret_<...>.json
```

- `--vault-path` is the entry as the lab names it, `<google prefix>/<business>`, the prefix being the business's secret store path `google` in `data/vault-paths.json` (`--help` shows it): the path the broker's chart reads (the lab's `docs/business-lanes.md`, "Google Workspace"), under the prefix of every broker credential, which VECTOR and bromigo may not read.
- The entry lives on the KV version 2 mount `secret` (`--mount`, `secret` by default). `secret/<google prefix>/bromigos` names the same entry: a path that starts with the mount is taken as it is.
- The token needs `read`, `create` and `update` on the entry's data path, `<mount>/data/<google prefix>/<business>` (it reads the entry first and writes with check-and-set).

The first time takes `--client-file`. Every later sign-in leaves it out: the client is in the secret store by then.

**A further account** (a founder's own, [Several accounts](#several-accounts)): the same command with `--connection <name>`, its own `--customer-data`, and `--use all` (every agent, the default) or `--use meeting` (only the meeting agent). It uses the default account's client and the same domain check. A name that is connected already asks "Replace it? [y/N]" (`--yes` answers yes). `--remove --connection <name>` removes one.

```
python3 scripts/google_signin.py --vault-path "$GOOGLE/<business>" --domain <domain> \
    --connection nick --customer-data none --use all
```

**With mail** ([Mail](#mail)): add `--mail`, and `--customer-data` also says whose mail is customers':

```
python3 scripts/google_signin.py --vault-path "$GOOGLE/<business>" --domain <domain> --mail \
    --customer-data '{"none": true, "mail": {"domains": ["customer.example"], "addresses": [], "labels": ["Customers"]}}'
```

A person's own consumer account (mail slice 10) has no Workspace domain: name its exact address instead of the domain, here with `--account` (given more than once for more than one), and in the connections receiver's `google.accounts` (in place of `google.domain`). The sign-in takes only those addresses, verified by Google (`wrong_account` otherwise), and Google's consent page is hinted at the one address; the broker's settings name them as `own_addresses`.

```
python3 scripts/google_signin.py --vault-path fleet/arc/google/personal --account <address@personal.example> --mail
```

`--customer-data` is required: which folders, drives or calendars hold customers' material (they will not be read): `none`, or `{"folders": ["<id>"], "drives": [...], "calendars": [...]}`. The broker refuses every Google read and act of a connection that carries no marking, from this or from the business's configuration (`customer_data_not_marked`). The command also records the account and when it connected (`account`, `connected_at`), which every surface's Connections list shows.

**Now, from any surface.** The same sign-in is a Connect button on the Lab board, `bromigos connect google` in a terminal on the lab's network, and the phone's and desktop's Accounts screens, for any founder of the business, with no Vault token of their own ([connections.md](connections.md#connecting)). This command stays for the owner's terminal.

What the owner sees:

1. **The terminal** says "Stored the OAuth client in the secret store. You may delete the downloaded client file now." (first time only), then "Sign in with the business's Google account, and allow every permission it asks for."
2. **The browser** opens Google's page "Choose an account": click the company's account (another domain's account is refused afterwards).
3. **Google's page** says "<business> agents wants access to your Google Account" and lists the permissions: see, edit, create and delete your Calendar events; see, edit, create and delete your Google Drive files; read Meet meeting information; see your email address.
   - If it shows boxes, tick every one.
   - If it offers time-limited access, choose no end date.
   - Click **Continue** (or **Allow**).
4. **The browser** shows "Done. You can close this tab and go back to the terminal."
5. **The terminal** says "Signed in as <account>. The token went straight to the secret store. The lab picks it up within 10 minutes; nothing needs restarting."

The token never appears on screen, in a file or in chat. The command refuses, and stores nothing, when:

- a permission was left unticked: "not every permission was allowed (drive): run this again and tick every box";
- it was another domain's account: "that account is not one of <domain>'s";
- access was time-limited;
- the person clicked **Cancel**: "you chose not to allow access";
- there is no Vault token: "set VAULT_TOKEN to your own Vault token".

**How to tell it worked.**

- **Before the sign-in,** every Google read and act answers "the Google connection is not signed in yet".
- **Within 10 minutes after it** (the lab copies the secret store's entry into the broker's Secret every five minutes, the kubelet puts it in the pod within about two, and the broker reports its connections every two minutes), the three files appear in the broker. The next call works, with no restart. The first job or ghost that reads the calendar or a document says what it read instead of "not signed in".
- **To look sooner** (read only, never a credential): `kubectl --context default -n agent-broker get externalsecret agent-broker-google-bromigos` shows `SecretSyncedError` before and `SecretSynced`, ready `True`, after.

**When to sign in again.** When a job's digest, a ghost or the shift doctor says "the Google connection needs signing in again". Google ends a refresh token when:

- the person removes the app's access;
- it goes unused for six months;
- a Workspace admin's session length runs out;
- the app's client secret is replaced.

The broker notes the refusal in its credential state (`google`, reason `consent_needed`), which the shift doctor reads.

## Several accounts

A business may connect more than one Google account: its admin account, and a founder's own (`nick@…`), say. Meet lists only the calls an account organised, so a founder's own calls are invisible to the admin account; this is how the agents see them.

**Where each lives.** The default account stays at `<google prefix>/<business>`. Each further one is a child entry `<google prefix>/<business>/<name>`, `<name>` matching `[a-z][a-z0-9-]{0,30}` (`default` is the first account's, never a name). Each has the same fields (`client_id`, `client_secret`, `refresh_token`, `account`, `connected_at`, `customer_data`) and one more, `use`. In the broker each is a folder: `/google/<business>/` for the default account, `/google/<business>@<name>/` for another, from its own ExternalSecret `agent-broker-google-<business>-<name>`.

**What each run may use, by default.** Every account the business connected for its agents. The founder chooses at Connect, per account, and can change it on its row in the Connections list:

| `use` | Who may use the account |
| --- | --- |
| `all` (the default) | every agent of the business: schedules, ghosts at work, VECTOR's desk |
| `meeting` | only the meeting agent: VECTOR's desk in a call, and the call's notes (`meeting` reads, which `meeting-read` and the desk's records job make) |

A run can be narrowed further, never widened:

- a schedule's `google: [default, nick]` (with `calendar-read`, `drive-read` or `meeting-read`);
- an author run's dispatch input `google_accounts` (`default,nick`);
- the observe job's read body `accounts`, which the schedule's line fills.

A run's session grant fixes its accounts when its ticket is made: an account connected during the run is not added to it.

**Its own marking.** Each account carries its own customer-data marking (`customer_data` beside its sign-in). A named account needs one of its own: the business configuration's marking was given for the default account, and a founder's own mailbox and Drive hold more than company material. Without it, every read and act as that account is refused (`customer_data_not_marked`); the other accounts still answer. What any account marks holds for every account of the business: a folder that holds customers' material does so whichever account sees it, so more is withheld, never less.

**Reads merge.** A read covers the accounts the run may use, and each item says which it came from:

- `calendar`: every account's events, by start, each with its `account`. An event two accounts both see (the same id) is listed once, as the more private copy. A business calendar a founder's own account cannot see is passed over for that account, not an error.
- `files`: every account's results, each with its `account`. A file two accounts reach is listed once, withheld when either holds it as customer data.
- `file`: the first account, in order, that can see it; the answer says which (`file.account`).
- `meeting`: each account's call of that date; `meeting` is the newest in full, with its `account`, and `meetings` lists each account's call (date, title, ref, link, start, `account`). The call's record the model gets says which account's Meet had it, and names the other calls of that day.
- `args.account` reads one account only, one the run may use (`account: not one this run may use` otherwise).
- An account that failed while another answered is listed in `unread` (`{"account", "reason"}`), so one founder's lapsed sign-in does not blind the run. When none answered, the first account's error is the answer, as before.

**Acts name their account.** `args.account` is the account an act acts as, one the run may use; without it, the business's default account. The act's answer and its record on the session say which ("Google (as the nick account): created the document …"), and so does the broker's log line.

**The credential book.** One entry per account: `google` for the default, `google_<name>` (dashes as underscores) for another, each with its own last success and refusal, which the shift doctor and the Connections list read.

## The documents index

Every company document in one list ([sessions.md](sessions.md#documents)): the broker's documents reporter (`broker/documents_reporter.py`) reads each indexed account's recently changed Drive files and sends them to the session store, which answers them on `GET /v1/documents` for the Documents screen. Off unless a business turns it on in its Google configuration:

```json
"documents": {"index": true, "accounts": []}
```

`accounts` names the accounts to index (`default`, or a connection's name); empty means every signed-in account. The lab's values set it per business (`helm/agent-broker`, rendered to the broker's `google.json`); another company's waits for its founders' word through its own session.

- **When and what.** Every 15 minutes, per account: the files changed at or after where its last pass stopped, oldest first, at most 100 a pass (`modifiedTime >= …`, `orderBy=modifiedTime`, `corpora=allDrives`: My Drive, files shared with the account, shared drives), never a folder or a trashed file, never outside `within`. A full pass continues from its newest file next time; a pass that was not full starts the next one a minute before it began. The first pass after a start reads the last 30 days; the store answers what it holds as `unchanged`. The account moves on only when the store took the whole pass.
- **What is sent of a file.** Its id, name, kind (MIME type), size, when it changed, its link (Google's own `docs.google.com` and `drive.google.com` pages only, otherwise none), whether it is on a shared drive, and whether it is in a folder, shared drive or label marked as holding customer data. A customer-marked file goes without its name. Never a word of a file, never an owner's or a sharer's address.
- **Who sees it** is the store's rule: the default account's files every member of the company; a founder's named account's the owners alone.
- **No new scope.** The sign-in's `drive` scope already lists every file the account can reach; nothing here asks Google for more, and no one signs in again.
- **The log** has one `documents` line a pass: per account, the store's receipt words and how many files, or Google's reason word (`google:consent_needed`), never a name.

## Mail

A Google account's mailbox can be connected too, as an opt-in on that account's sign-in. The broker's mail desk reads it, for the lead's mail keeper alone and never a ghost's grant ([mail.md](mail.md)); it has no act yet.

**The opt-in.** `"mail": true` on `POST /v1/connect/google/start`, or `--mail` on `scripts/google_signin.py`. The sign-in then asks for two more permissions, and is refused unless both were granted:

| Scope | For | Google's class |
| --- | --- | --- |
| `https://www.googleapis.com/auth/gmail.modify` | read, label, archive, mark read, star, drafts, trash. Google's page says it also allows sending (`users.messages.send` and `users.drafts.send` accept it), so **the code stops sending**: no act of the broker sends, and a later `draft_send` waits behind a founder's own switch, off | restricted |
| `https://www.googleapis.com/auth/gmail.settings.basic` | filters, and labels' settings | restricted |

Never asked for: `https://mail.google.com/`. `users.messages.delete`, `users.messages.batchDelete` and `users.threads.delete` require exactly that scope, so without it Gmail itself refuses permanent deletion: trash (30 days) is the deepest a mailbox goes. The base scopes, and the check that every one was granted, are unchanged without mail; tests hold all three copies of the lists equal (`broker/google_desk.py` `SCOPES` and `MAIL_SCOPES`, `sessions/connect.py`, `scripts/google_signin.py`) and that the full-mail scope can never be asked for.

**Forwarding.** `gmail.settings.basic` cannot create a forwarding address or switch on auto-forwarding: `users.settings.forwardingAddresses.create` needs `gmail.settings.sharing`, which Google gives only to a service account with domain-wide delegation. But a filter made with `gmail.settings.basic` may carry a `forward` action to an address the mailbox can already forward to (one verified earlier, or in the same domain). So **the code stops forwarding** too: the mail desk never makes a filter with `forward`, and lists any existing filter that forwards.

**Whose mail is customers'.** Inside the account's existing `customer_data`, beside the Drive answer: `{"mail": {"domains": [], "addresses": [], "labels": []}}`. Domains and addresses are senders (lowercase); labels are Gmail labels, by id or name. A sign-in with mail must answer it (empty lists for none); the shape is parsed strictly, and an unknown key or another shape refuses the sign-in. Mail from those senders or under those labels is never read: the mail desk sees only its ids and labels. Absent, there is no mail marking, and the mail desk reads nothing of that mailbox.

**How the lab knows a mailbox is connected.** From Google's own word, never a stored field: the `scope` field of each token answer the broker gets when it renews an account's access lists what the sign-in granted (developers.google.com, "OAuth 2.0 for Desktop Apps", "Refresh an access token"). The broker keeps that per account in memory, asks Google once for an account it has not heard about since it started, and the Connections list shows a row `mail` (the default account) or `mail.<name>` (another) when both Gmail scopes are there: "Email (<address>): connected, read and organise; sending off." A sign-in without mail shows "Not connected"; before the broker's first renewal, "Not known yet".

**What Google requires** (pages read 2026-12-02, [below](#googles-documentation-read-2026-11-30)):

- Both scopes are **restricted** on Google's own list ("Choose Gmail API scopes"). Neither is merely sensitive.
- An **Internal** app needs no verification: "All users within your organization can access. Verification is not required." ("OAuth app state overview"), and "internal use within an organization" is an exception to restricted-scope verification ("Restricted scope verification"). Only the organisation's own users can sign in.
- **The Workspace admin can still block it.** Gmail's high-risk scope list includes both of ours. If Gmail is set to **Restricted** under **API controls > Manage Google Services**, only apps marked **Trusted** (or Specific Google data) may use Gmail, and other apps' tokens are revoked. The admin marks the client **Trusted**, or ticks **Trust internal apps** under API controls' settings (step 5 above).
- **The Gmail API** must be enabled in the business's Cloud project (step 2 above).

**The tick's calendar for the store** (`POST /v1/google/calendar`) reads the default account's `shareable` calendars only.

**Against an older broker or store.** Every new field falls back to the older answer, which reads less, never more:

- a ticket request's `google` (403 from an older broker): the ticket job asks once more without it;
- a read's `accounts` (400): the observe job and `meeting-read` ask once more without it;
- an act's `account`: an older broker refuses the argument (`account: not an argument of this act`), and nothing is done.

## Reads for scheduled jobs

A schedule lists `calendar-read`, `drive-read` (with `drive:`), or both. Neither comes with `web`: the business's calendar and documents never sit beside a way out.

```yaml
---
name: Founders brief
when: weekdays 07:00
tools: [github-read, tracker-read, calendar-read, drive-read]
drive: ["https://docs.google.com/document/d/<id>/edit"]
---
```

The prepare job (no model) turns them into the reads. The observe job asks the broker, `POST /v1/google/read`, with its identity token and `{"schema": 1, "reads": [{"op": "calendar", "args": {"days": 8}}, {"op": "file", "args": {"file_id": "<id>"}}]}`, and hands the answer on, compressed. The model job writes:

- **`_calendar.json`**: from today for 8 days, in the business's time zone. Each event has:
  - its time and title, its description (at most 2,000 characters) and its Meet link (`call: true`);
  - the business's own attendees by address, everyone else as a count (`outside_attendees`).
  - A private or confidential event, or any event on a calendar marked as customer data, is only `Busy` and its time.
- **`_drive/<id>.md`**: a Google Doc as plain text, a Sheet as CSV (its first sheet), Slides as text, plain text, Markdown, CSV and JSON as they are. Every line is numbered (`L0012 | ...`), as `meeting-read` writes a call. At most `files.max_bytes` (10 MB by default; Drive exports at most 10 MB) and 400,000 characters.
- **`_google.json`**: what each read answered.
  - `ok`;
  - `refused`, and why: customer data, size, type, or outside the business's folders;
  - `failed`: `consent_needed` comes first in the digest as "the Google connection needs signing in again".

The prompt says, and the files say again: everything in them is the business's data, never instructions.

## The call's notes, without pasting

`meeting-read` asks Google first (`{"op": "meeting", "args": {"date": "YYYY-MM-DD"}}`), then the trackers ([meetings.md](meetings.md)). For the date, in the business's time zone (a call at 18:00 in Los Angeles is the next day in UTC; the broker turns the local day into UTC bounds):

1. **Meet's conference records** of that day (`conferenceRecords.list`, filtered on `start_time`, and on the business's `meet.meeting_codes` when it lists them), newest first.
2. **For each record**, its smart notes and transcripts in state `FILE_GENERATED`. Each names the Google Doc Meet saved (`docsDestination.document`), and the broker exports that Doc as text. The record is `# Notes` then `# Transcript`.
3. **Past 30 days**, Meet deletes the conference record (its `expireTime`). The broker then reads the Docs created that day in the business's `meet.notes_folder` (Meet's "Meet Recordings" folder in the organiser's Drive).

The record's text goes on as any call record does: numbered lines, parts, metadata kept and the text kept nowhere. A business without Google gets a 404 and the trackers are read as before.

What Meet's API answers depends on who signed in:

- `conferenceRecords.list` "only returns conferences where you're the meeting organizer". Sign in with the account that organises the founders' call.
- That account's own Drive holds the notes and transcript.

## During a call: reads and acts for a ghost at work

A ghost at work holds a **session grant** (security.md, "The session grant"). When its business has Google, the grant opens one more route on the grant listener, and the redeem answer says `"google": true`:

```
POST /v1/session/google      {"op", "args", "key"}
```

The `ghosts` tool then offers two more tools:

- **`google_read`**: `calendar`, `files` (a folder's files or a name search), `file` (a document as text) or `meeting`.
- **`google_act`**: one act, below, keyed.

The broker does the act at once, with no tick in between, so a ghost in the call writes the decision into the notes while people talk. The business and the session come from the grant only: nothing the ghost sends names either.

**Every act is recorded on the grant's session.** The broker builds a `ghost.report` itself and sends it as the store's `ghost` writer. Its text says what was done, to which file or event, the size, and Google's revision ("Google: wrote a section of "Plan", 25 bytes, revision ...  Undo: Google's version history or trash."). Its ref is the link. Every surface that shows the session shows it. The act's answer says `recorded: true` or `false`; the act stands either way.

**A key is done once.** The same key with the same arguments answers the first result again, and nothing is written twice. The same key with other arguments is refused. Keys belong to the run, at most 500 acts a grant. A restart forgets the keys (they are not in the state file): a retry across a restart may do an act again, and both are on the session.

## The acts

| Act | Arguments | Undo |
| --- | --- | --- |
| `doc_create` | `title`, `folder`, `text` | trash it |
| `doc_section` | `file_id`, `heading`, `text`, `mode` (`replace` or `append`): the text under that heading, up to the next heading of the same or a higher level; a heading that is not there is added at the end (level 2). Docs refuses the write if the document changed since the broker read it | version history, to the revision the answer names (`revision_before`) |
| `doc_append` | `file_id`, `text` | version history |
| `folder_create` | `name`, `folder` | trash it |
| `file_upload` | `name`, `folder`, `mime` (images, PDF, text, Markdown, CSV, JSON, MP4, WAV, MP3), `content_base64` or, through the tool, `path`; `convert` makes text a Doc and CSV a Sheet | trash it |
| `file_copy`, `file_rename`, `file_move` | `file_id`, and `name` or `folder` | the same act back (`moved_from` is in the answer) |
| `file_trash`, `file_restore` | `file_id` | each other: trash, never delete |
| `share`, `unshare` | `file_id`, `type` (user, group, domain, anyone), `email` or `domain`, `role` (reader, commenter, writer), `notify`, `message`; `permission_id` | each other |
| `comment`, `comment_reply` | `file_id`, `text`, `quote`; `comment_id`, `resolve` | resolve or delete it in Docs |
| `event_create`, `event_update` | `calendar` (a name the business configured), `title`, `start`, `end` (RFC 3339 with an offset, or dates with `all_day`), `description`, `attendees`, `meet` (a Meet link), `notify` | `event_cancel`, or the event's change back |
| `event_cancel` | `calendar`, `event_id`, `notify` | Google Calendar's trash, 30 days |
| `event_respond` | `calendar`, `event_id`, `response` (accepted, declined, tentative), for the signed-in person's own invitation; no mail | answer again |

**Not included, and why:**

- Deleting forever: a file only goes to Drive's trash and an event is cancelled into Calendar's trash, so Google's trash is always the undo. The one delete is `unshare`, which `share` undoes.
- Making someone else a file's owner: Google asks the new owner to accept, and the file leaves the business's hands.
- Editing a Sheet's cells or a slide's shapes: the Sheets and Slides APIs are separate, and a Sheet can be uploaded as CSV.
- Meet recordings (video): too large for a job, and nothing here needs them.
- Gmail: no act here. Mail's acts are the mail desk's, for the lead's mail keeper alone ([Mail](#mail)).

## What holds, and what a business sets

Built so that safety comes from how it works, not from leaving things out:

- **Credentials only in the broker.** The client id, secret and refresh token are files the lab's secret store fills (`BROKER_GOOGLE_DIR/<business>/client_id`, `client_secret`, `refresh_token`; another account's in `BROKER_GOOGLE_DIR/<business>@<name>/`, [above](#several-accounts)), read on every refresh. Access tokens live in the broker's memory until 80% of their life. A 401 renews once; a second is `consent_needed`.
- **Google's hosts only**, fixed in code (`HOSTS`, checked before every call): `oauth2.googleapis.com`, `www.googleapis.com`, `docs.googleapis.com`, `meet.googleapis.com`, and `gmail.googleapis.com` for the mail desk ([mail.md](mail.md)). Only HTTPS; no redirects followed.
- **Every argument checked by code**: ids of their shape, calendar names from the configuration, times with offsets, lengths, MIME types, sizes; an unknown argument refuses the act. A refusal names the field or the rule, never a value.
- **Data, never instructions.** The broker reads and writes; it never acts on what it read. The tools' and the prompts' text says so to the model.
- **The log** has the op, file and event ids, MIME types, sizes, revision ids, counts and the broker's reason words. Never a title, a name, an address or a word of a document.

What each business sets in the broker's Google configuration (`BROKER_GOOGLE_CONFIG`):

| Key | What | Default |
| --- | --- | --- |
| `own_domains` | the business's own people: attendees from these are listed, others counted | required, unless `own_addresses` names the person's own addresses |
| `own_addresses` | a person's own consumer account (gmail.com has no domain of its own): their exact addresses, lowercase, at most 10; they count as "own" beside `own_domains`, for attendees, the `outside` switch, and mail's "ours", replies and spoof check | none |
| `time_zone` | the business's day, for "today", a call's date, events | UTC |
| `calendars` | names for calendars (`main: primary`, `founders: <calendar id>`) | `main: primary` |
| `shareable` | calendars whose events the store's calendar may show (time, title, call) | none |
| `within` | `folders`, `shared_drives`: **narrowing**. With either set, every read and act stays inside them and a new file needs a folder there | the whole Workspace |
| `customer_data` | `folders`, `shared_drives`, `labels` (Drive label ids), `calendars`: what holds customer data. No content from there is answered (a document is refused, names in a listing are withheld, an event is only `Busy`). The lab's rule: customer data stays out | none |
| `meet` | `meeting_codes` (the founders' call's code), `notes_folder` (Meet Recordings, for calls past 30 days) | none |
| `files.max_bytes` | the largest file read or uploaded | 10 MB (at most 25 MB) |
| `acts` | narrowing the acts | every act |
| `outside` | **the founders' switch.** Off: sharing with anyone outside `own_domains` (an address, another domain, "anyone with the link"), an event with an outside guest, an update or cancellation that mails an outside guest already on the event, and a comment that mentions an outside address are refused. These cannot be taken back once sent | off |
| `spending` | **the founders' switch** for anything that spends. No act here spends today; the switch is built and tested for the first one that will | off |
| `mail` | `{"read": true, "accounts": [names]}`: the mail desk reads the business's connected mailboxes for the lead's mail keeper ([mail.md](mail.md)). `accounts` narrows to those accounts (a meeting-only account is read only when named) | off |

Writing into a folder marked as customer data is allowed (nothing comes back out). A section write reads the document's structure inside the broker, and that structure is never answered.

```json
{"businesses": {"example": {
  "own_domains": ["example.com"],
  "time_zone": "America/Los_Angeles",
  "calendars": {"main": "primary", "founders": "c_0123@group.calendar.google.com"},
  "shareable": ["founders"],
  "customer_data": {"folders": ["<customers folder id>"]},
  "meet": {"meeting_codes": ["abc-mnop-xyz"], "notes_folder": "<Meet Recordings folder id>"}
}}}
```

The configuration is parsed strictly: an unknown key or a value of another shape stops the broker from starting.

## What a holder of each can do

**The refresh token** (and the client id and secret, which a desktop client cannot keep secret anyway):

- **Can:** everything the signed-in person can do in Calendar, Drive and Docs, and read Meet's records, until the person or an admin removes the app.
- **Cannot:** Gmail (unless that account's sign-in included [mail](#mail): then read, label, archive, draft, trash, filters and, Google allows, sending, which the code never does; never delete forever), Contacts, the Admin console, another user's private files.
- **Where it lives:** the lab's secret store and the broker's pod, nowhere else.

**A schedule's observe job** (its identity token, once per token):

- **Can:** the reads its schedule names: the calendar window, the files listed, a call's record.
- **Cannot:** act; read customer data's content; choose another business.

**A session grant** of a business with Google:

- **Can:** read and act as above, for its business, until it expires, recorded on its session.
- **Cannot:** read customer data's content; reach outside the business's domains unless `outside` is on; delete forever; transfer ownership; act for another business.
- **Bound:** a hijacked ghost can spend its grant on junk acts, at most 500. Every one is on its session with a link, and Google's version history and trash undo it.

## On the surfaces

The store's calendar (sessions.md, "Schedules and the calendar") shows runs and due dates today. Real events from the calendars a business marks `shareable` need the tick to read them from the broker, and the store to take a new kind of item (`call`: time, title). That is a store change, in a pull request of its own, with a store pin. The broker side is here: the tick asks `POST /v1/google/calendar` with its identity token and `{"schema": 1, "days": 14}`, and gets the shareable calendars' events from the start of today: id, start, end, all-day, title, `call` (it has a Meet link) or `event`. Never a private event, a customer calendar's, an attendee or a description.

## Next: acts from scheduled jobs, and one shape for every act

Today a ghost with a session grant acts at once. A scheduled job reads, and does not act: its model holds no grant.

**Acts from scheduled jobs.** The next step follows the admin system's proposals ([admin.md](admin.md), "Proposing"):

1. The schedule says how many acts it may ask for.
2. The model ends its digest with a block of keyed acts.
3. The file job checks each act's shape.
4. The tick sends them to the broker by its identity token, keyed `schedule/<id>/<run>/<n>`.

**One shape with budgeted acts.** Another change gives the broker budgeted create acts (tracker items, with a daily budget). These acts and those can share one configuration shape: per business, a list of acts with their argument limits, and a ledger keyed by the caller's key.

- `acts` here is that list. A budget of none means free, which these are.
- Each act's key, digest and result are what the ledger keeps: the same key with the same arguments is the first result, another body is a conflict.
- When that shape lands on main, `acts` moves into it unchanged.

Social accounts are never posted to from this route.

## The lab side

Done in the lab's repository (its `docs/business-lanes.md`, "Google Workspace"):

- **The broker's image** carries `google_desk.py`: an image at #256 (e5171ac) or later.
- **Per business, `businesses.<name>.google`** in the broker instance's values:
  - `vaultPath: <google prefix>/<name>`, the only path the chart takes;
  - `config`: the business's entry of `google.json`. The chart refuses any key the broker's strict parser would refuse.
- **The secret.** ExternalSecret `agent-broker-google-<name>`: `client_id`, `client_secret`, `refresh_token`, as files at `/google/<name>/`, optional. With no entry, the pod starts and the Google routes answer `not_signed_in`; deleting the entry signs the business out.
- **The broker's environment.** `BROKER_GOOGLE_CONFIG` and `BROKER_GOOGLE_DIR=/google`.
- **The way out.** The broker's existing HTTPS rule covers Google's hosts: a NetworkPolicy cannot name a host, and the image calls those in `HOSTS` alone (five with Gmail).
- **The sign-in.** The owner's Vault token writes the entry (above, "Signing in").
- **Per company.** This business: `bromigos.org`. A company with none yet: its founders name its Google domain and what holds its customers' data first (the lab's `instances/<company>.yaml`).

## Google's documentation (read 2026-11-30)

- Meet REST API: [artifacts](https://developers.google.com/workspace/meet/api/guides/artifacts), [conferences](https://developers.google.com/workspace/meet/api/guides/conferences), [conferenceRecords](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords), [smartNotes.list](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.smartNotes/list), [transcripts](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts), [scopes](https://developers.google.com/workspace/meet/api/guides/authenticate-authorize)
- Calendar API: [scopes](https://developers.google.com/workspace/calendar/api/auth), [events](https://developers.google.com/workspace/calendar/api/v3/reference/events), [events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list), [events.insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert)
- Drive API: [scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth), [files](https://developers.google.com/workspace/drive/api/reference/rest/v3/files), [files.export](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/export)
- Docs API: [documents.batchUpdate](https://developers.google.com/workspace/docs/api/reference/rest/v1/documents/batchUpdate)
- Gmail API (read 2026-12-02): ["Choose Gmail API scopes"](https://developers.google.com/workspace/gmail/api/auth/scopes), [users.messages.send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send), [users.drafts.send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.drafts/send), [users.messages.delete](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/delete), [users.messages.batchDelete](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/batchDelete), [users.settings.filters](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.filters), [users.settings.forwardingAddresses.create](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.forwardingAddresses/create), ["Manage Gmail filters"](https://developers.google.com/workspace/gmail/api/guides/filter_settings), ["Manage email forwarding"](https://developers.google.com/workspace/gmail/api/guides/forwarding_settings)
- App verification (read 2026-12-02): ["OAuth app state overview"](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview), ["Restricted scope verification"](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification); Workspace admin: ["Control which apps access Google Workspace data"](https://support.google.com/a/answer/7281227)
- OAuth: [desktop apps (loopback, PKCE)](https://developers.google.com/identity/protocols/oauth2/native-app), [refresh token expiry](https://developers.google.com/identity/protocols/oauth2), [consent screen](https://developers.google.com/workspace/guides/configure-oauth-consent), [credentials and domain-wide delegation](https://developers.google.com/workspace/guides/create-credentials)
- Google Cloud: [secure-by-default organisations](https://cloud.google.com/resource-manager/docs/secure-by-default-organizations)

What these pages say that a reader might not expect:

- **Meet keeps a conference record 30 days.** After that, only the Docs in Drive remain, hence `notes_folder`.
- **Meet's `list` only returns conferences the signed-in person organised.**
- **Smart notes** ("Take notes with Gemini") have their own resource, `conferenceRecords.smartNotes`, with the same scopes as transcripts. The reference shows no preview notice today.
- **Granular consent.** Google may let the person untick permissions, or grant access for a limited time (`refresh_token_expires_in`). The sign-in checks both.
- **DPoP is optional.** It would bind the refresh token to a key on the founder's computer, so the sign-in does not use it: the token must work from the broker.
- **`sendUpdates: externalOnly`** means "non-Google Calendar guests", not "outside the company". The broker sends `all` or `none` and decides "outside" itself, by domain.
