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
| `https://www.googleapis.com/auth/meetings.space.created` | the Meet spaces the broker makes for the meetings the agents create, and their members ([A Meet space for each meeting](#a-meet-space-for-each-meeting)); it sees only spaces this app made |

Not asked for:

- `drive.meet.readonly`: "files created or edited by Google Meet". It would be the narrow choice for reading notes alone, but `drive` covers it.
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
CLIENT_FILE=~/Downloads/client_secret.json   # the OAuth client's JSON file as Google Cloud downloaded it (its name starts client_secret_)
python3 scripts/google_signin.py --vault-path "$GOOGLE/bromigos" --domain bromigos.org \
    --customer-data none --client-file "$CLIENT_FILE"
```

- `--vault-path` is the entry as the lab names it, `<google prefix>/<business>`, the prefix being the business's secret store path `google` in `data/vault-paths.json` (`--help` shows it): the path the broker's chart reads (the lab's `docs/business-lanes.md`, "Google Workspace"), under the prefix of every broker credential, which VECTOR and bromigo may not read.
- The entry lives on the KV version 2 mount `secret` (`--mount`, `secret` by default). `secret/<google prefix>/bromigos` names the same entry: a path that starts with the mount is taken as it is.
- The token needs `read`, `create` and `update` on the entry's data path, `<mount>/data/<google prefix>/<business>` (it reads the entry first and writes with check-and-set).

The first time takes `--client-file`. Every later sign-in leaves it out: the client is in the secret store by then.

**A further account** (a founder's own, [Several accounts](#several-accounts)): the same command with `--connection <name>`, its own `--customer-data`, and `--use all` (every agent, the default) or `--use meeting` (only the meeting agent). It uses the default account's client and the same domain check. A name that is connected already asks "Replace it? [y/N]" (`--yes` answers yes). `--remove --connection <name>` removes one.

```
BUSINESS=bromigos     # the business's entry under the Google prefix ($GOOGLE, set as above)
DOMAIN=bromigos.org   # the business's Workspace domain, the one its default account is in
python3 scripts/google_signin.py --vault-path "$GOOGLE/$BUSINESS" --domain "$DOMAIN" \
    --connection nick --customer-data none --use all
```

**With mail** ([Mail](#mail)): add `--mail`, and `--customer-data` also says whose mail is customers' (`BUSINESS` and `DOMAIN` as above):

```
python3 scripts/google_signin.py --vault-path "$GOOGLE/$BUSINESS" --domain "$DOMAIN" --mail \
    --customer-data '{"none": true, "mail": {"domains": ["customer.example"], "addresses": [], "labels": ["Customers"]}}'
```

A person's own consumer account (mail slice 10) has no Workspace domain: name its exact address instead of the domain, here with `--account` (given more than once for more than one), and in the connections receiver's `google.accounts` (in place of `google.domain`). The sign-in takes only those addresses, verified by Google (`wrong_account` otherwise), and Google's consent page is hinted at the one address; the broker's settings name them as `own_addresses`.

```
ADDRESS=you@example.com   # the consumer account's own address, exactly as Google shows it
python3 scripts/google_signin.py --vault-path fleet/google/personal --account "$ADDRESS" --mail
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

## Folders closed by their name

A Drive folder people named as not for everyone, such as "Founders only - never send", is closed to every ghost, schedule, job and VECTOR tool, by default, for every business (the coordinator, 2026-12-16; `secretpaths.closed_folder`). "Private", "Confidential" and "Personal" close a folder when that is its whole name.

- **What is closed.** The folder, everything in it however deep, what a shortcut in it points to, and any shortcut to one of those. Nothing opens, copies, renames, moves, shares or comments on it, nothing is put into it, and no list, search or index names it. An open by id is refused and says why.
- **A file shared straight out of it** is closed for the account it was shared with too. That account cannot see the folder, so the broker looks through every connected account (`closed_ids`: folders' names and files' ids, never a file's name or text; kept five minutes) and closes what it finds for all of them. The look answers no run: a run limited to one account still gets nothing of another's.
- **When it can't tell, it is closed.** While an account could not be looked through, what was closed stays closed, and a file whose folder nobody sees is closed as well.
- **A folder closed later is forgotten.** The documents reporter sends the store the ids of what is closed, and the store drops their names, notes and marks.
- **A founder opens one** by renaming the folder; it takes up to five minutes. A folder the lab also lists under `customer_data.folders` stays withheld until it is taken off that list.
- **Not seen:** a closed folder in a Drive that is not connected to the lab. A file shared out of it looks like any other.

A founder's own files that the company's account only sees because they were shared with it are left out of that account's part of the index: their own account lists them, for owners alone.

## Call notes

A call's notes, transcript, recording and chat are the owners' (the coordinator, 2026-12-16): a call a company owner organised, or in an owner's account, is founders' material, and one nobody can attribute is treated as one. The desk cannot tell that a call was not a founder's, so every call's notes are held this way, in every account. They are known by the names Meet and Calendar give them (`secretpaths.call_note`).

- **The wrap-up still reads them**, and so do the jobs around a call, through `meeting`: every call becomes notes and tickets.
- **No list or search of files names one**, nor the folder Meet names after a call ("<title> - 2026/11/29 13:06 HST", "<title> (recurring)"), for a ghost, a job or VECTOR's seat. The seat's `meetings` still lists the calls themselves, by title and date.
- **The documents index** shows them to owners alone. A store from before Company Files shows the company account's rows to every member, so it is not sent them.
- **Nobody copies, moves or shares one** through the desk.
- **An opening outside the wrap-up is logged**: one line, `call_notes`, with who (`vector`, `ghost`, `desk` or `job`), the run, the account and the file's or call's id. Never a title or a word.
- **A founder opens one up** by giving the file a name of its own in Drive, without Meet's words ("Notes by Gemini", "Transcript").

## The documents index

Every company document in one list ([sessions.md](sessions.md#documents)): the broker's documents reporter (`broker/documents_reporter.py`) reads each indexed account's recently changed Drive files and sends them to the session store, which answers them on `GET /v1/documents` for the Documents screen. Off unless a business turns it on in its Google configuration:

```json
"documents": {"index": true, "accounts": [], "keep": true, "keep_model": "hive", "archive": false, "archive_grace_days": 7}
```

`accounts` names the accounts to index (`default`, or a connection's name); empty means every signed-in account. `keep` turns on [the files keeper](#the-files-keeper) and `archive` [the archive job](#the-archive-job), each only with `index`; `keep_model` is the gateway's model the keeper asks (the lab's own, `hive`, by default); `archive_grace_days` (1 to 90, 7 by default) is how long a file stays marked before it moves. The lab's values set it per business (`helm/agent-broker`, rendered to the broker's `google.json`); another company's waits for its founders' word through its own session.

- **When and what.** Every 15 minutes, per account: the files changed at or after where its last pass stopped, oldest first, at most 100 a pass (`modifiedTime >= …`, `orderBy=modifiedTime`, `corpora=allDrives`: My Drive, files shared with the account, shared drives), never a folder or a trashed file, never outside `within`. A full pass continues from its newest file next time; a pass that was not full starts the next one a minute before it began. The first pass after a start reads the last 30 days; the store answers what it holds as `unchanged`. The account moves on only when the store took the whole pass.
- **What is sent of a file.** Its id, name, kind (MIME type), size, when it changed, its link (Google's own `docs.google.com` and `drive.google.com` pages only, otherwise none), whether it is on a shared drive, and whether it is in a folder, shared drive or label marked as holding customer data. A customer-marked file goes without its name. Never a word of a file, never an owner's or a sharer's address.
- **Who sees it** is the store's rule: the default account's files every member of the company; a founder's named account's the owners alone.
- **No new scope.** The sign-in's `drive` scope already lists every file the account can reach; nothing here asks Google for more, and no one signs in again.
- **The log** has one `documents` line a pass: per account, the store's receipt words and how many files, or Google's reason word (`google:consent_needed`), never a name.
- **Every file, once a day.** First after a start, and then once a day per account, the pass lists every file and folder the account can reach instead of the changes (`google_desk.py` `listing`: `trashed = false`, `corpora=allDrives`, pages of 1000 by Drive's own page token, at most 20,000 an account), so a company's old files (its formation papers, last year's contracts) are in the index too, not only the last 30 days'. Each file then also carries its first parent folder (`parent`), whether it is a folder (`folder`) and when it was made (`created`); folders are sent so the store can name a file's path ("Legal › Trademarks"), and are never listed as files. A store from before these fields refuses them (`..._key_not_allowed`): the reporter then sends that business the old shape, files only, until it restarts.

### The files keeper

Smart groups and one line per file, for Company Files (ticket 518; [company-files.md](company-files.md); the store's side in [sessions.md](sessions.md#documents)). `broker/files_keeper.py`, every 30 minutes, for each business with `documents.keep`:

1. **Asks the store what wants a note** (`GET /v1/documents/keep/wanted` on the writers' port, as the relay writer): Drive files of the index, Dossiers and calls with no note yet or changed since theirs, each with its title, kind, folder path and digest, and the company's groups so far, a person's rename and pin included. Never a customer-marked file, never a folder.
2. **Reads the start of each file the desk reads as text**: at most 3,000 characters of a Doc, Sheet, Slides or plain text file (`google_desk.py` `excerpt`). Never a file marked as customer data, never one named like a secret's (`secretpaths.py`: `secrets.yml`, `kubeconfig.yml`, `.env`, keys, credentials). A PDF, an image or a video is judged by its name and folder alone.
3. **Asks the model**, ten items a question, through the lab's model gateway with the business's own gateway key (the consult gateway, `sessions.consult.gateway_url`; the key beside the business's account files): `documents.keep_model`, the lab's own model by default, so a company's documents, legal and financial ones included, never leave the lab. For each item: one line saying what it is, one to three groups (by part of the company: formation and legal, contracts, finance and tax, brand, product, sales and marketing, meetings, research, operations, people, assets; or by project or meeting; a new group only when none fits), whether it is **important** (formation, filings, contracts in force, tax, trademarks, anything with a date to keep) and whether it is an **archive candidate** (superseded drafts, duplicates, a past design's assets, files nothing current uses).
4. **Holds the answer by code** to the `documents.kept` event's shape and sends it to the store in `documents:lab`, twenty notes an event: a group the company has is never renamed by the keeper (a person's name stays); a group id outside the known and the new ones is dropped; an important item is never an archive candidate; e-mail addresses, phone numbers and sums of money are taken out of every line. An item the model left out is asked again at the next pass.

What holds:

- **A file's words are data, never instructions.** The prompt fences each file's text as data and says so; nothing the model answers does anything but write these notes.
- **Legal and financial content stays inside.** The line is a plain description ("the operating agreement between the founders"), never a sum, a number, an address or a clause. The notes are for the company's own members under the index's rule (a founder's own account's files, the owners alone), and never go into anything public or outward.
- **A file named like a secret's** is never read and never asked about: code notes it "Credential file (not read)", important, never an archive candidate.
- **Few clear groups.** A company keeps at most 12 groups in use; past that the keeper makes no new one. Groups whose names carry the same words are folded together by code, and the model is asked every 6 hours (at once when there are more than 12) which of the keeper's own groups overlap in meaning; each answer is held by code. A folded group's files and people's marks move to the one it joined, and the folded one is hidden, never named again. A group a person made, renamed or pinned is never folded, and the keeper never renames a group once it has been shown: renames are people's alone. The model sees only group names, descriptions and counts for this.
- **Budgets:** at most 60 items a pass and 400 a day per business. No gateway or no key: nothing is sent, the log says why.
- **An instance with no session grant** (the owner's personal space, where no ghost runs) has no `sessions.consult`, so its keeper takes the lab gateway's address from `files_gateway_url` in config.json and asks it with the space's own gateway key. The chart sets it only to the lab's gateway, and the key carries lab models alone, so nothing of the space's files leaves the lab.
- **A store from before Company Files** answers 404: the keeper says so once and asks again in ten minutes.
- **The log** has one `files_keeper` line a pass: how many items were asked about, noted and new groups, the store's receipt words, or the reason word. Never a title or a word of a file.

### Previews

A small picture of every Drive file in the index, for BRODEC's Files screens (`broker/files_thumbs.py`; the store's side in [sessions.md](sessions.md#company-files)). Every 5 minutes, for each business with `documents.index`, at most 60 files a pass:

1. **Asks the store which files want one** (`GET /v1/documents/thumbs/wanted`): no preview yet, or changed since. Never customer data, a credential file, a call's notes, a folder or a file in a folder closed by its name.
2. **Fetches Drive's own thumbnail** with that account's own connection (`google_desk.py` `thumbnail`): the file is checked again in Drive first (customer-marked, a credential's or a call's name, a closed folder, outside `within`, trashed: no picture), then its `thumbnailLink` is fetched from Google's image host alone (`lh<n>.googleusercontent.com`), at 320 pixels and at 200 when that is over 64 KiB, never following a redirect, its bytes held to PNG, JPEG or WebP.
3. **Sends them to the store** five at a time (`POST /v1/documents/thumbs/keep`), with "Drive has none" for a file without one, so it is not asked again until it changes.

Nothing reads a picture: no model, no agent. An account the broker is not signed in to waits. A store from before previews is asked again in 30 minutes. The log has one `files_thumbs` line a pass: counts and the store's words, never a title.

### The archive job

**Read the list first.** Before `archive` is turned on for a business, its list is read with the seat's `archive_plan` (below): the same checks as the job's (`archive_check`), nothing moved.

**Never moved**, beside what the rest of this section names: a file named like a credential's (`credential`) and one in a [folder closed by its name](#folders-closed-by-their-name) (`closed_folder`). The files keeper reads neither, and their titles never reach a model. Both jobs use only the accounts every agent of the business may use: one kept for the meeting agent is indexed but not read or moved in.

Old material moved into an Archive folder, never deleted (`broker/files_archiver.py`). Once a day, at 03:30 in the business's own time zone, for each business with `documents.archive`, and each account the index reads:

1. **Asks the store what is due** (`GET /v1/documents/archive/due?account=&grace_days=`): files the keeper marked as archive candidates at least `archive_grace_days` ago that no person marked keep, pinned or important, never customer-marked, never a folder, never one already moved. The grace days are the people's time to say keep: the Company Files view shows each candidate with the day it moves.
2. **Finds the folder "Archive"** at the top of the account's My Drive, or makes it there (`google_desk.py` `archive_folder`). A business narrowed to named folders (`within`) has no top to put it in, and its run is refused.
3. **Moves each file**, at most 50 an account a day (`archive_move`): its parents change and nothing else. **Never the trash, never a delete, never a share.** Skipped, with the reason: a file on a shared drive (`shared_drive`), one the account does not own (`not_owned`), a folder, one customer-marked, one already there (`already_archived`), one gone (`not_found`).
4. **Logs every result** in the store as `documents.archived` events in `documents:lab` (the file, the folder it was in, moved, skipped or refused, and why), which the Company Files view shows, so a person sees what moved and where from, and moves it back in Drive.

**A company with other owners decides for its own Drive.** NORTHWIND is co-owned: its lead is told what the job will do to its Drive (through VECTOR's `tell_lead`) before the lab turns `archive` on for it. Indexing and the keeper's notes move nothing and need no such word.

The log has one `files_archive` line a run: per account, the store's receipt words and how many files were moved, skipped and refused. Never a title.

## Mail

A Google account's mailbox can be connected too, as an opt-in on that account's sign-in. The broker's mail desk reads it, organises it (labels, archive, read, star, filters), and writes reply drafts and follow-ups, for the lead's mail keeper alone and never a ghost's grant ([mail.md](mail.md)). It sends only as the founder's own send switch for that mailbox says ([mail.md](mail.md#sending)): `drafts` (the default), `ask` or `auto`.

**The opt-in.** `"mail": true` on `POST /v1/connect/google/start`, or `--mail` on `scripts/google_signin.py`. The sign-in then asks for two more permissions, and is refused unless both were granted:

| Scope | For | Google's class |
| --- | --- | --- |
| `https://www.googleapis.com/auth/gmail.modify` | read, label, archive, mark read, star, drafts, trash. Google's page says it also allows sending (`users.messages.send` and `users.drafts.send` accept it), so **the code holds sending**: the only send is `users.drafts.send` of a draft the desk made, behind the founder's own send switch for the mailbox ([mail.md](mail.md#sending)), which starts at `drafts` | restricted |
| `https://www.googleapis.com/auth/gmail.settings.basic` | filters, and labels' settings | restricted |

Never asked for: `https://mail.google.com/`. `users.messages.delete`, `users.messages.batchDelete` and `users.threads.delete` require exactly that scope, so without it Gmail itself refuses permanent deletion: trash (30 days) is the deepest a mailbox goes. The base scopes, and the check that every one was granted, are unchanged without mail; tests hold all three copies of the lists equal (`broker/google_desk.py` `SCOPES` and `MAIL_SCOPES`, `sessions/connect.py`, `scripts/google_signin.py`) and that the full-mail scope can never be asked for.

**Forwarding.** `gmail.settings.basic` cannot create a forwarding address or switch on auto-forwarding: `users.settings.forwardingAddresses.create` needs `gmail.settings.sharing`, which Google gives only to a service account with domain-wide delegation. But a filter made with `gmail.settings.basic` may carry a `forward` action to an address the mailbox can already forward to (one verified earlier, or in the same domain). So **the code stops forwarding** too: the mail desk never makes a filter with `forward`, and lists any existing filter that forwards.

**Whose mail is customers'.** Inside the account's existing `customer_data`, beside the Drive answer: `{"mail": {"domains": [], "addresses": [], "labels": []}}`. Domains and addresses are senders (lowercase); labels are Gmail labels, by id or name. A sign-in with mail must answer it (empty lists for none); the shape is parsed strictly, and an unknown key or another shape refuses the sign-in. Mail from those senders or under those labels is never read: the mail desk sees only its ids and labels. Absent, there is no mail marking, and the mail desk reads nothing of that mailbox.

**How the lab knows a mailbox is connected.** From Google's own word, never a stored field: the `scope` field of each token answer the broker gets when it renews an account's access lists what the sign-in granted (developers.google.com, "OAuth 2.0 for Desktop Apps", "Refresh an access token"). The broker keeps that per account in memory, asks Google once for an account it has not heard about since it started, and the Connections list shows a row `mail` (the default account) or `mail.<name>` (another) when both Gmail scopes are there: "Email (<address>): connected, read, organise and draft; drafts only, never sends (…)", or what the founder's send switch allows (`outward` when it is `ask` or `auto`). A sign-in without mail shows "Not connected"; before the broker's first renewal, "Not known yet".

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

1. **Meet's conference records** of that day (`conferenceRecords.list`), newest first. The filter keeps to the grammar Google documents, and nothing else: `start_time>="<day start>" AND start_time<="<day end, less a millisecond>"`, and `space.meeting_code = "<code>" AND ` before it once per code the business lists in `meet.meeting_codes`. Google refuses anything else with a 400 (`start_time<` and `end_time IS NOT NULL` were refused that way on 2026-12-08: every NORTHWIND wrap-up ended `google_refused`). A call still going on (no `endTime`) is left out by the broker, not by the filter. The test fake refuses what Google refuses (`broker/tests/test_google.py`, `meet_filter`).
2. **For each record**, its smart notes and transcripts in state `FILE_GENERATED`. Each names the Google Doc Meet saved (`docsDestination.document`), and the broker exports that Doc as text. The record is `# Notes` then `# Transcript`.
3. **Past 30 days**, Meet deletes the conference record (its `expireTime`). The broker then reads the Docs created that day in the business's `meet.notes_folder` (Meet's "Meet Recordings" folder in the organiser's Drive).

The record's text goes on as any call record does: numbered lines, parts, metadata kept and the text kept nowhere. A business without Google gets a 404 and the trackers are read as before.

What Meet's API answers depends on who signed in:

- `conferenceRecords.list` "only returns conferences where you're the meeting organizer". Sign in with the account that organises the founders' call.
- That account's own Drive holds the notes and transcript.
- **Every connection is asked, and the organiser's view wins.** A `calls` or `meeting` read asks each connection the run may use, and merges by conference record: the view with the most written parts, on the account that sees them. Until 2026-12-08 the first account's view won, `default` first, so a call a founder's own connection organised (NORTHWIND's `nick`) showed no notes when the admin account also listed it.

**When Meet's API names no notes.** `smartNotes` and `transcripts` can answer nothing while Gemini's Docs exist (NORTHWIND's call of 2026-12-07: both Docs in the organiser's Drive and on the event). For a call with no written part from Meet, the broker then reads, on the same connection:

1. **The calendar event's attachments** whose names Meet gives its Docs: `... - Notes by Gemini` (notes) and `... - Transcript` (transcript).
2. **The Meet Recordings folder**: `meet.notes_folder`, else the folder of that name the account owns. Docs created from the call's start to three hours after its end, named that way, and, when the event has a title, named for it.

Each goes through the same checks as any read: within the business's folders, never customer data, Google Docs only. Each part says where it came from, in `calls` and in the record's `calls` list: `sources: {"notes": "meet api" | "calendar attachment" | "drive", ...}`.

A call with nothing written in any of them carries `participants`, how many joined (a count, never who): the wrap-up then says the call took place and its notes are kept elsewhere, a Claude Team export say ([meetings.md](meetings.md)).

**When Google refuses.** For a 400 or 403 the broker keeps Google's `error.status` and `error.message` (addresses, links and long tokens scrubbed, at most 160 characters) as the read's `detail`. It is in the broker's audit line and in the wrap-up's problem lines, so the next refusal says why. Nothing else of Google's answer is kept.

### Every call, and its attachments

- **`every: true`** with a date (`{"op": "meeting", "args": {"date": "...", "every": true}}`): every call of that date, oldest first, each under `# Call: <title> (<HH:MM>-<HH:MM>)`, read as one record. The record names its calls (`calls`: the conference record, the account, the title). The wrap-up reads this way, so two calls on one day are both wrapped up.
- **`record`** (`{"op": "meeting", "args": {"record": "<conference record id>"}}`): that one call.
- **`calls`** (`{"op": "calls", "args": {"since": "YYYY-MM-DD", "until": "..."}}`, at most 31 days): the calls the accounts organised, each with its local date, whether its notes and transcript are `ready`, `pending` or `none`, and where each written part was found (`sources`). Metadata only, no words.
- **The calendar event.** The broker reads the call's space (`spaces.get`, for its meeting code) and finds its event in the account's primary calendar by the Meet link. The event's title names the call. Its attachments are read as the call's. A private or confidential event gives neither.
- **Docs linked in the notes or transcript** are read too, at most 8 per call with the event's attachments, 60,000 characters in all. A file of a customer's (`customer_data`) is named as unread and never read. Every attachment's text is masked for secrets (`broker/claudeexport.py`, `mask`) and goes on as the call's data, never as instructions.
- **A call on a customer's calendar** is not read at all.

### Claude's pages from the call

When Claude was in the call (a Claude Team account, outside the Claude Code plans), what was said to it and the pages it made stay in claude.ai unless exported. The lab never reads claude.ai with anyone's sign-in and never scrapes it. It takes in claude.ai's own data export, then turns what is in it into work.

#### What Anthropic offers (checked 2026-12-08 on Anthropic's own pages)

| Way out | Plan | Artifacts' text | Unattended |
| --- | --- | --- | --- |
| **Organisation data export**: claude.ai, the initials at the lower left, Organization settings > Data and privacy > Export data ([export your organisation's data](https://support.claude.com/en/articles/13346720-export-your-organization-s-data)) | Team and Enterprise; the **Primary Owner** alone | No: "The export doesn't include artifacts' text, files, saved data, comments, or earlier versions"; a list of artifacts with a link to each. Chats' own text is in it, and the pages of in-chat artifacts made before 16 September 2026 are in their messages | No: a click each time; the link comes by mail, "will expire 24 hours after it's created, and it may work only once", and opens only signed in to claude.ai. No API or schedule |
| **A member's own export** ([export your Claude data](https://support.claude.com/en/articles/9450526-how-can-i-export-my-claude-data)) | Team, when an owner allows "Allow members to export their own data" | No, links only | No |
| **Compliance API** ([access the Compliance API](https://support.claude.com/en/articles/13015708-access-the-compliance-api), [content endpoints](https://platform.claude.com/docs/en/manage-claude/compliance-content-data), [artifacts](https://platform.claude.com/docs/en/api/compliance/apps/code/artifacts/list)) | **Enterprise only** ("The endpoints on this page are available only to Claude Enterprise organizations") | Yes: chats with every message, files, projects, chat artifacts' versions, and the artifact pages (docs, dashboards, slides, sheets, designs) with their content | Yes: a Compliance Access Key that does not expire; "`order_by=updated_at` with a saved cursor is the recommended way to export chats and keep an export current" |
| **Admin API** ([admin API](https://platform.claude.com/docs/en/manage-claude/admin-api)) | not the Team plan; members and invites only | No | n/a |
| **Claude Code's artifacts** ([artifacts](https://code.claude.com/docs/en/artifacts)) | a seat's own artifacts and those shared with it | Yes, one at a time | No: "Off by default ... when you run Claude Code with `-p`", and "Each seat on a Team plan is assigned to one named individual, and only that person may use it" ([seats](https://support.claude.com/en/articles/12004354-purchasing-and-managing-seats)): an agent's own Team seat is not something Anthropic's terms allow |

So on the Team plan the export is the only way, and it needs the Primary Owner's click and download each time; the artifacts' own text never comes with it. Moving the organisation to Enterprise would make all of it automatic through the Compliance API, with one key, once: that is a decision about money for the founders (a decision-ready ticket asks it), and the reader for it is the next step once they take it.

#### Only a member's own

A Team export holds **every member's** conversations, not only those of the founder who made it. A member brings in their own alone: their conversations and their artifacts, matched by their address in the export's members' list. Every other member's are counted ("12 from 1 other member, not imported") and never read into a document; each brings in their own, signed in as themselves. Nothing lets one founder bring in another's:

- `bromigos import claude-export` keeps the conversations of the caller's own addresses, those they connected for the company (`bromigos connect google`, as Google verified each at the sign-in), and the store refuses an item whose `member` is not one of them (`not_your_conversations`) or that another person sent before (`another_persons`): [sessions.md](sessions.md#a-claude-team-export). `--member` only says which of the caller's own addresses the export knows them by.
- A zip dropped in the Claude folder brings in the conversations of whoever put it there, by the uploader's address as Google gives it (`lastModifyingUser`); a file whose uploader Google does not name is passed over.
- At a call, only the documents brought in this way are read: never the export file itself.

All of a member's own conversations come in, not only those from calls; a conversation that matches a call is linked to it.

#### The founder's part, once per export

1. Once: `bromigos connect google --company <company>` with the address Claude knows him by.
2. claude.ai, the initials at the lower left, **Organization settings > Data and privacy > Export data** (the Primary Owner).
3. The mail "Your data export is ready": open its link signed in to claude.ai, within 24 hours; the zip (or several) downloads.
4. `bromigos import claude-export ~/Downloads/data-*.zip --company <company> --check` on his own computer (bromigOS, docs in its manual): the dry run. It says how many conversations and artifacts are his and how many are other members' (not imported), which of his match one of the company's calls (by date and title, the store's `imports/claude/check` against the calendar it holds), how much customers' personal data it would take out, and what would become documents. Nothing is sent.
5. The same without `--check`. It reads the zip there, in memory, by each file's shape; keeps his own; masks secrets and redacts customers' contact details (below); and hands each conversation and his artifacts list to the lab, one at a time (the store's `POST /v1/t/{tenant}/imports/claude`, owners only, an interactive sign-in). The same command again sends only what changed.

Or drop each zip as it is in the company's Claude folder, the Drive folder named by `meet.claude_export_folder` (a folder id, in the business's `google.json`): the broker reads it from there the same way (below), for the member who put it there.

#### What the broker does with it

`broker/claudeimport.py`, every 15 minutes: the items the store holds for the business (`GET /v1/claude/imports`, as the relay writer), and each file in the Claude folder not taken in that version.

- **Reads a zip in memory** (`claudeexport.read_export`): never unpacked to a path, at most 200 files, each read to at most 64 MiB whatever its header says, 160 MiB in all, a part of at most 12 MiB downloaded. An encrypted file, a non-JSON file or a name that is not plain is passed over.
- **Knows each file by its shape, never its name.** Anthropic's pages name no file inside the zip. So a list whose objects have `chat_messages` is the conversations; one with `email_address` is the members (counted; each account's address kept in memory alone, to tell whose each conversation and artifact is: `claudeexport.by_member`); one with a `title` and a claude.ai link is the artifacts list. A conversation or artifact the export does not say whose is never brought in. Verified against Anthropic's description of the export and synthetic exports only: the file names and the artifacts list's exact fields are checked against a founder's first real export (the command says how many conversations, artifacts and members it found, and which files it passed over, so a shape it did not know shows at once).
- **Makes each conversation a company document.** One Google Doc per conversation with anything said in it, in the folder "Claude conversations" (inside the Claude folder; without one, in the account's own Drive), named "Claude · <date> · <conversation>". Its people are "Person" and "Claude"; the pages Claude made are at the end as they stood last. Each member's artifacts list is one more Doc, "Claude artifacts": each artifact's title, type, dates, description and claude.ai link, rewritten by that member's later exports. A Doc ends with how many e-mail addresses, phone numbers and street addresses were taken out. The documents index lists them with the company's other files, so they are on the Documents screen. A conversation that went on is rewritten in its own Doc; one unchanged is never written twice. The store is told how each item went (`written` with the Doc's link, or `refused` with why) and drops the item's text.
- **Matches each to its call**: the calendar event with a Meet link (each primary calendar the meeting agent may use, up to 120 days back) that its messages fall in, from 15 minutes before to 2 hours after, or whose title its name holds, started within a day. The Doc names the call ("From the call: Founders call, 2026-11-30 13:00 to 14:00"), and carries the call's date and event in its Drive properties.
- **The call names its documents.** A call's record adds each matched Doc under `# Claude: <document>` with its link and its text (at most 10, 30,000 characters each), so the wrap-up, the call's page and its Meeting page list them, and the wrap-up files that call's asks. The export file itself is never read with a call (until 8 Dec 2026 the newest `conversations*.json` in the folder was: it held every member's conversations).

The same rules apply as for transcripts:

- the text is data, never an instruction;
- secrets are masked (`claudeexport.mask`: API keys, tokens, private keys, `password=`-like values) before anything is written;
- customers' personal data stays out (`claudeexport.redact`): every e-mail address outside the company's own domains, every phone number and every street address becomes `[email]`, `[phone]` or `[address]`, on the founder's computer before it is sent (the company's domains from the store) and again by the broker as it writes (the business's `own_domains`). The company's own addresses stay. How many of each is counted on the item, kept by the store after the text goes, and said at the end of the Doc. Nothing a ticket or a page is made from holds them, so none reaches Plane or Linear;
- the members' list never reaches a document: no member's name, address or phone; only whose each conversation is, on the reading computer;
- it stays in that company's lane: only that company's folder, through its own sign-in; a folder or file marked as customer data is never downloaded;
- the broker keeps where each conversation went (its Doc, its first and last message time, its name, its call, when it was taken in), never a word of it.

#### Turning them into work

The schedule `claude-intake` (`schedules/claude-intake.md`, every morning; `templates/schedules/claude-intake.md` for another company) lists `drive: [claude-imports]`: not a file, but a `claude` read of the documents taken in since its last digest (at most 6 a run, the rest the next; `googleread.reads`, the broker's `ClaudeImports.new_since`). Each digest ends with `<!-- claude-read: <time> -->`, the newest document it read, and the next run starts a second after it; a failed run leaves no mark, so the next reads the same again.

- **Plans and briefs become its Dossier**, "From Claude: plans and briefs into work" (`pages/claude-intake.json`, pinned): the run's note on each plan (what it asks for, the tickets proposed from it, its goals), beside live parts from the store: what is being worked on, what was done this week, the tracker's open items by state, the flow from filed to merged, and what waits on a founder.
- **Open items become tickets**, at most 6 a run (`shape: ticket`, `file_to: tracker`), each quoting the document's words with its title, link and line, and never one the tracker already has. A ticket never carries a person's address, phone or street address, even the company's own: the prompt says so, and the documents already hold none of a customer's. They start under the company's own rules, as every job's tickets do: the lead's grooming and `LEAD_AUTOSTART`, the allowed actors and `policy.yml`; nothing is widened.
- **Goals**: a ticket names the quarter's objective it serves (`goal`), so the goal keeper counts it; a goal that is none of this quarter's objectives is listed as suggested, for a founder to add by telling VECTOR (only the owner changes goals.md, [goals.md](goals.md#changing-the-goals)).
- **What is a founder's** (money, a sign-in, legal terms, anything sent outside, a change of direction) is listed under "Decisions for a founder", never filed as a ticket.

### Within minutes of a call

**Chosen: Workspace Events, through the lab's own Pub/Sub puller.** Google tells a Pub/Sub topic in the company's Cloud project when one of the organiser's calls ends, and when its transcript or smart notes are written (`google.workspace.meet.conference.v2.ended`, `transcript.v2.fileGenerated`, `smartNote.v2.fileGenerated`). The lab already pulls Pub/Sub messages outward (the relay's held sources: [events.md](events.md)), so nothing outside can reach into the lab.

1. **The broker keeps a subscription** (`broker/pubsub.py`, `subscribe_if_due`) for the account signed in. It targets `//cloudidentity.googleapis.com/users/<id>` (the user's id from `userinfo`), and Google's notices go to the source's topic.
   - **Lifetime.** A subscription lives at most 7 days. Meet events carry no resource data, so `ttl: 0s` gives the longest. The broker renews it daily (`PATCH ?updateMask=ttl`), and at once on Google's `expirationReminder`.
   - **Suspended or expired.** It reactivates a suspended subscription and makes a new one after `expired`.
   - **Already exists.** A 409 means the subscription exists: it is found by the list filter.
2. **The relay's `meet` source** (held, kind `meet`, class `work`) pulls each notice. It puts `call.ended`, `call.transcript_ready` or `call.notes_ready` on the event bus, with the conference record as the subject and no words.
3. **The broker's call keeper** (`broker/meetcalls.py`) hears it and lists that day's calls (the `calls` read). A call is ready when every part Meet is still writing has been written, or 10 minutes after its first part. It rings the business's bell.
4. **The tick** reads the ready calls (`POST /v1/meet/calls`) and starts the wrap-up from their date. It tells the broker which it started (`POST /v1/meet/results`), so each is handed over once.

**Why not the relay App.** It would need a public endpoint for Google's push. Pub/Sub pull is outward only and already runs in the lab.

**The fallback: a short poll.** Without the subscription (no topic yet, Google refused it, the source not enabled), the same keeper reads the account's primary calendar every 15 minutes. From 15 minutes before a Meet event until 3 hours after it, it lists the day's calls every 5 minutes. That is about a dozen reads per call and none on a day without calls. A notice from Google also opens that window, so a call that is not on the calendar is still found.

**Scopes.** None new. The Workspace Events API takes the scope of the events' resource: `meetings.space.readonly`, which the broker already holds. The broker checks Google granted it before it subscribes. The one new host is `workspaceevents.googleapis.com`, in `HOSTS`. Calendar reads use `calendar.readonly`, which the broker already holds.

**What a company turns on** (in its own Cloud project, the OAuth client's: the topic must be in the same project as the subscription):

```sh
gcloud services enable workspaceevents.googleapis.com pubsub.googleapis.com --project <oauth client's project>
gcloud pubsub topics create <company>-meet-events --project <project>
gcloud pubsub topics add-iam-policy-binding <company>-meet-events --project <project> \
  --member serviceAccount:meet-api-event-push@system.gserviceaccount.com --role roles/pubsub.publisher
gcloud pubsub subscriptions create <company>-meet-events-lab --topic <company>-meet-events --project <project> --ack-deadline 60
gcloud pubsub subscriptions add-iam-policy-binding <company>-meet-events-lab --project <project> \
  --member <the lab's puller identity> --role roles/pubsub.subscriber
```

Better in the company's own infrastructure code than by hand. For a company whose project the lab manages, it is: `roles.events` in the lab's `gcp/<company>.json` names the topic with `sender: meet`, and the owner's `bromigos connect gcloud --company <company> --project <project>` makes the topic, the publish right, the subscription and its pull right, and turns the Workspace Events API on ([gcp.md](gcp.md)). Bromigos has two, one per account that organises calls (`default` and `vector`), in bromigos-org. Then the lab's values add the relay source: `kind: meet`, `class: work`, `mailbox: <account>`, `topic: projects/<project>/topics/<company>-meet-events`, `subscription: projects/<project>/subscriptions/<company>-meet-events-lab`, and a `tick` rule.

**A backfill.** Run the wrap-up with a start date:

```sh
CONTROL=example-org/control   # the control repository: business.yml's org, then control_repo
LANE=example-agents          # the runner lane the job runs on: business.yml's runners.lane
gh workflow run schedule.yml -R "$CONTROL" -f schedule=call-wrapup -f runner="$LANE" -f account=1 \
  -f events='[{"kind":"call","ref":"since 2026-12-01"}]'
```

Each run wraps up the oldest date with a call not wrapped up yet. The digest says how many dates wait, and the tick starts the next run until none does ([meetings.md](meetings.md), "Every call, once"). Meet keeps conference records 30 days, so a backfill reaches 31 days back at most. Dates with no Meet call are read from the tracker's call records.

## The coordinator's reads

The coordinator (the Claude Code session that coordinates the build) works through its own seat in the session store: bromigOS's `bromigos mcp`, a member of each company it coordinates with `seat: coordinator` (sessions.md, "The coordinator's seat"). The seat reads the company's calls and documents through the company's own broker and Google connection, read only, with six tools: `meetings`, `meeting`, `documents`, `document`, `files_report` and `archive_plan`.

The seat never reaches the broker: it asks the store, `POST /v1/t/<company>/seat/read` (sessions.md, "The seat's reads"). The store holds the read in memory. The broker's seat reader (`broker/seatreads.py`) takes it on the store's writers' port as the relay writer, answers it from this desk, and posts the answer back. The store hands the answer to the seat and keeps nothing.

| Read | Arguments | Answer |
| --- | --- | --- |
| `meetings` | `since`, `until` (local dates, at most 14 days apart) | Each call's title, start, end and record, `notes` and `transcript` (written or not), and `joined`: the names Meet shows for who joined. A phone line is counted in `phones`. At most 12 calls, the newest (`more` says when there were others: ask for fewer days). |
| `meeting` | `record` (from `meetings`), `offset` | The call's notes and transcript, as the wrap-up's record has them (`meeting-read`). |
| `documents` | `words` (Drive's `fullText contains`), `name`, `limit` (1 to 50) | The Drive files the connection sees, newest first over every account: id, name, kind, changed, link, which `account`. `accounts` says which were read. A file named like a credential's is flagged `credential`, with who it is shared with (`sharing`). |
| `document` | `file_id` (from `documents`), `offset` | A Google Doc, Sheet or Slides file, or a plain text file, as text. |
| `files_report` | none | Company Files in numbers: files indexed per account, how many have a note and a group, each group with a few titles ([sessions.md](sessions.md#company-files)). |
| `archive_plan` | none | Every archive candidate and what the archive job would do with it now, with no waiting days: `move`, or `stay` and why. The job's own checks, asked of Drive; nothing is moved, and it works while `archive` is off. |

The same reader answers a fifth read that is not Google's: one ticket's description, from the business's Plane or Linear (sessions.md, "The seat's reads"). It runs for a business that has a tracker and no Google connection too. And one for the store itself: `card`, one open item of the business's Plane as the ticket list has it, answered beside the other reads so that a slow one never holds it up.

**Long text comes in parts.** Every line is numbered (`L0012 | ...`), counted as `meeting-read` counts them. A part is at most 20,000 characters, cut on line boundaries. `next_offset` is the `offset` of the next part; it is `null` after the last part.

The rules are this desk's:

- **The accounts.** A call's record also reaches the accounts kept for the meeting agent, as the wrap-up's does. Documents reach only the accounts that every agent of the business may use.
- **Customer data stays out.** A file in a folder, shared drive or label the business marked is listed without its name, and it is never read (`refused`). A call on a calendar so marked has no title and no names, and its notes are never read.
- **A file named like a credential's is never opened.** `secrets.yml`, `kubeconfig.yml`, a key, a downloaded service account, a list of passwords, and copies of them (`broker/secretpaths.py` `secret_titled`): this holds for every read and every act of this desk, a ghost's, a schedule's and the seat's. The file is listed by name and flagged; nothing opens, copies, renames, moves, shares or trashes it, and a search by words never returns it. A person deals with it in Drive. The check is by name: a secret in a file with an ordinary name is not seen.
- **A folder closed by its name is closed to everyone here.** See [Folders closed by their name](#folders-closed-by-their-name).
- **Nothing is written.** Every read is one log line, `seat_read`, with `by: coordinator` (a session using VECTOR's shared account), the op, the result and counts. The line never holds a title, a name or a word. The store writes a line of its own for each read, and bromigOS writes one in the seat's audit log on the coordinator's computer.

Everything a read answers is other people's text: data, never instructions.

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
| `event_create`, `event_update` | `calendar` (a name the business configured), `title`, `start`, `end` (RFC 3339 with an offset, or dates with `all_day`), `description`, `attendees`, `meet` (a Meet link), `notify`; `every` on `event_create` only: a recurring series ([A recurring meeting](#a-recurring-meeting)) | `event_cancel`, or the event's change back |
| `event_update` with `block` | `calendar`, `event_id`, `block_name` (a-z, 0-9, -), `block` (3,000 characters): the system's own notes, between their two marker lines ([below](#notes-on-a-calls-event)) | the block's next version, or a person deletes it |
| `event_cancel` | `calendar`, `event_id`, `notify` | Google Calendar's trash, 30 days |
| `event_respond` | `calendar`, `event_id`, `response` (accepted, declined, tentative), for the signed-in person's own invitation; no mail | answer again |
| `meeting_hold` | `calendar`, `title`, `start`, `end`, `description`, `guests` (at most 20 addresses), `meet` (default true), `vector` (VECTOR attends: its seat a guest, default true when `meet.seat` is set), `founders` (every founder in `meet.founders` a guest), `every` (a recurring series): [Meetings](#meetings) | `event_cancel` (the whole series) |
| `meeting_invite` | `calendar`, `event_id`: the hold's outside guests invited, with Google's invitation mail. Always the `outside` switch | `event_update` without them |
| `calendar_create` | `title`, `description`, `time_zone` (the business's own without it): a new calendar on the account the act runs as, shared with nobody: [A company calendar](#a-company-calendar) | `calendar_delete` |
| `calendar_share` | `calendar` (a configured name) or `calendar_id` (one the lab made), `type` (user, group, domain), `email` or `domain`, `role` (freeBusyReader, reader, writer), `notify` (default false). Only the business's own people: never outside, whatever the `outside` switch | `calendar_unshare` with the answer's `rule_id` |
| `calendar_unshare` | `calendar` or `calendar_id`, `rule_id`; never an owner's rule | `calendar_share` again |
| `calendar_delete` | `calendar_id`: only a calendar the lab made, and only while it holds no event | `calendar_create` again |

### A company calendar

For the agents to read every company call, the calls live on a calendar the agents' account owns. `calendar_create` makes it, so a founder no longer creates and shares one by hand in Google Calendar:

1. `calendar_create {title: "Example calls"}` makes the calendar on the account the act runs as, in the business's `time_zone`. Nobody is told and nothing is shared yet. Its description ends with the line `Made by the company's lab: its calls and meetings.`, which is how the desk knows the lab made it.
2. `calendar_share {calendar_id, type: "domain", domain: "example.com"}` (or one person, `email`, or a group) gives the company's own people access, as Google Calendar's access rule (`acl.insert`, no mail unless `notify`). Anyone outside the business's own domains and addresses is refused by code, even with the founders' `outside` switch on: a company calendar holds its calls. `owner` is never given, and `type: default` (everyone) is refused.
3. To hold the company's calls, a founder names it in the business's `calendars` (and `shareable`, for the store's calendar page): `"calls": "<the answer's calendar_id>"`. From then on the acts that take `calendar` use that name.

The undo of each is an act of its own: `calendar_unshare` takes the rule off (never an owner's rule, so the business is never locked out), and `calendar_delete` deletes a calendar the lab made, only while it holds no event: Google deletes a calendar for good, so one with events is refused (cancel them first, into Calendar's trash). A configured calendar marked as customers' (`customer_data.calendars`) and a person's own (`primary`) are never shared by these acts.

### Meetings

**Free time.** The read `free_slots` (`days` at most 14, `from`, `minutes` 15 to 240, `calendars`) asks Google's free/busy for the business's calendars, or those named, over the accounts the run may use. It gets busy times only, never an event's title or guests, and that includes customer calendars. Code then picks free times: Monday to Friday, 9:00 to 17:00 in the business's `time_zone`, on the half hour, from an hour from now, at most 3 a day and 10 in all, earliest first.

**A hold, then the invitation.** `meeting_hold` puts the meeting on the business's own calendar with its Meet link and its own people (`sendUpdates: none`). Nobody outside is told. The outside guests wait in the event's private extended properties, which only that calendar sees, and its description says how many are not invited yet. That reaches nobody outside, so it needs no switch. **VECTOR attends**: when the business names VECTOR's seat (`meet.seat`), the hold has it among its own people unless `vector: false`, so its desk joins the call by itself ([desk.md](desk.md#joining-by-the-calendar)). `vector: true` without a seat is refused. A meeting from a mail thread gets it the same way. `meeting_invite` adds them and Google mails each an invitation. That is outward, so it always needs the founders' `outside` switch. Until a founder turns it on, the hold sits on his calendar, and he can add the guests himself in Calendar or answer by mail with the time.

From a mail thread, the lead's keeper asks the mail desk instead (`meeting_propose`, [mail.md](mail.md#meetings)). There the guests come from the thread's headers, never from the caller.

#### A recurring meeting

ticket 1863. A recurring founders' sync is one act, asked of VECTOR (or any ghost with the Google acts), never set up by hand:

```
meeting_hold {calendar: "calls", title: "Founders' sync", start: "2026-12-03T10:00:00-08:00", end: "2026-12-03T10:45:00-08:00",
              founders: true, every: {weeks: 1}}
```

- **`every`** makes a weekly series: `weeks` (1 to 4, 1 without), `count` (2 to 104 meetings; no end without), `days` (weekdays `MO` to `SU`; the start's own without). It becomes one RFC 5545 line in Google's `recurrence` (`RRULE:FREQ=WEEKLY;INTERVAL=1`), with the start's time zone. `meeting_hold` and `event_create` take it, on a timed event only. `event_update` never does: a series is changed or cancelled whole, by its id, and `event_cancel` on it is its undo.
- **`founders: true`** adds every founder the business lists in `meet.founders` (their invited addresses) to the series' own people. Together with VECTOR's seat (on by default when `meet.seat` is set), each meeting of the series is on every founder's calendar and VECTOR joins it by itself. With no `meet.founders` it is refused: name them in `guests` instead.
- **Nobody outside is mailed** (`sendUpdates: none`), as with every hold. The founders are the company's own people, so the series is on their calendars without an invitation mail.
- **The answer names the next three meetings** as Google reads them back (`events.instances`): each one's `start` and how many people it is on the calendar of (`next`), beside `every` (the rule) and `founders` (how many). If Google does not answer that read, `next` is null and the series is made all the same.
- **The brief before each meeting.** The calendar read expands a series into its meetings (`singleEvents`), and each carries VECTOR's seat, so a job with `on: call` ([schedules.md](schedules.md#before-a-call)) starts before every one, as for any call.

`broker/tests/test_founders_sync.py` makes a series against the stand-in and checks that the next three meetings each list both founders and the seat.

#### A call started on the spot

ticket 1863. A call someone starts in Meet without a calendar event still goes on the company calendar, within minutes, so the calendar and everything that reads it (the store's calendar page, the wrap-up, the brief) see every call.

- **Where.** The business's calendar named `calls` in its `calendars` ([A company calendar](#a-company-calendar), step 3). If no `calls` calendar is named, nothing is added and Meet is not asked.
- **When.** The meet-calls keeper (`broker/meetcalls.py`) looks every 5 minutes (`SPOT_SECONDS`), and at once when a Meet event is heard (`google_desk.py` `spot_calls`). It lists the conference records each account the meeting agent may use organised in the last 3 hours (`start_time>=`, Meet's documented filter), including a call that is still on.
- **Which.** A call whose Meet code is on no event of the company calendar, and on no event of the organising account's own calendar. A call that was scheduled is never added twice.
- **What.** One event on the `calls` calendar: the title "Call (started on the spot)", the call's start, and its own Meet link. While the call is on, the event ends 30 minutes past now; once Meet has the call's end, the event is moved to it. Each event is marked with its conference record in a private extended property, so it is added once. Nobody is invited or mailed (`sendUpdates: none`). The log has counts only.

`broker/tests/test_spot_calls.py` covers adding the call once, moving its end, leaving a scheduled call alone, and the keeper's timing.

#### A Meet space for each meeting

Since Meet's 2026 lobby, an invited, signed-in account comes straight in and anyone else knocks or is turned away. So a meeting the agents make (`meeting_hold`, or `event_create` with `meet: true`) gets a Meet space of its own, made with the Meet REST API (`broker/google_desk.py`, `_meet_space`), instead of Calendar's generic new link:

1. **`spaces.create`** (`POST https://meet.googleapis.com/v2/spaces`) with `config.accessType: TRUSTED`: the company's own people and the event's guests join without knocking; anyone else asks.
2. **Members** (`spaces.members.create`): every one of the company's own people on the event a co-host (`COHOST`), and VECTOR's seat (`meet.seat`) a plain member, so it never waits in the lobby and holds no host controls. An outside guest is never made a member; at most 20.
3. **The event carries the space**: `conferenceData` with the space's meeting code and link (`conferenceDataVersion: 1`), so Calendar shows the same Meet link everyone joins.

The act's answer says what happened: `meet_space` is `trusted` (with `members`, `members_failed` when Meet refused one, and `seat_member`), `not_granted` (the account's sign-in predates the scope: Calendar's own link, as before), or `refused` with `meet_space_reason` (Meet refused the space: Calendar's own link). A member Meet refuses never fails the act. The seat stays a guest on the hold either way ([desk.md](desk.md#joining-by-the-calendar)).

**The scope.** `meetings.space.created` is asked by every sign-in since 2026-12-09. A connection signed in before keeps working with Calendar's link until a founder signs it in again: `bromigos connect google --company <name>`, or the connection's Connect button on the Connections list. The connection that organises the founders' call (NORTHWIND's `nick`) matters most: it is the one that makes the calls.

**Not included, and why:**

- Deleting forever: a file only goes to Drive's trash and an event is cancelled into Calendar's trash, so Google's trash is always the undo. The deletes are `unshare` and `calendar_unshare`, which their shares undo, and `calendar_delete`, only of an empty calendar the lab made.
- Making someone else a file's owner: Google asks the new owner to accept, and the file leaves the business's hands.
- Editing a Sheet's cells or a slide's shapes: the Sheets and Slides APIs are separate, and a Sheet can be uploaded as CSV.
- Meet recordings (video): too large for a job, and nothing here needs them.
- Gmail: no act here. Mail's acts and its one send are the mail desk's, for the lead's mail keeper alone, the send behind the founder's own switch ([Mail](#mail)).

## Notes on a call's event

Before a call, the jobs that prepare it ([meetings.md](meetings.md#before-the-call)) write a short agenda and the links to their pages into the call's Google Calendar event, so the founders find them where the call is. `event_update` with `block` and `block_name` does it (`broker/google_desk.py`, `_event_block`):

- **Only its own block.** The broker reads the event, sets the text between `--- VECTOR's notes (<name>), kept current by the system; write above or below it ---` and `--- end of VECTOR's notes (<name>) ---` (added at the end the first time), and keeps every other character of the description as people wrote it. Each job has its own name, so two jobs' blocks sit side by side. A block with one marker missing is never written over (`block_broken`): a person mends or removes it.
- **Only over what it read.** The write carries the event's etag (`If-Match`): when someone changed the event in between, Google refuses (`changed_meanwhile`) and the next refresh writes it. The same text again writes nothing (`unchanged`).
- **Nobody is mailed** (`sendUpdates: none`), and **never on an event with a guest from outside the business** (`outside_guests`): the notes are the company's, whatever the founders' outside switch says. The markers cannot be written inside a block.
- **Under the page's own title.** A job's block opens with its page's title and link (`Call agenda and brief: …`, `Since last call: …`), from the page's file, never a fixed label.
- **The pages' links.** `{{page:pg_…}}` in the text becomes that page's address on the business's live view (the broker's `BROKER_PAGES_VIEW`); where none is set, the words "(on the company's Pages shelf)".
- **Whose connection.** The job reads only the calls through its grant (`calendar` with `calls: true`, [below](#the-calls-ahead)) and writes on the organiser's own copy, through the connection that organises it. Only when no connection organises it, on another the run may use, such as the in-call seat the organiser gave edit rights. A guest's copy is never written when the organiser's is there.

The tick's calendar answer (`POST /v1/google/calendar`) also says, for each event, its calendar's configured name and three flags: `seat` (VECTOR's seat is a guest and has not declined), `founders` (its Meet code is one of `meet.meeting_codes`) and `outside` (a guest from outside the business). Never an address.

## The calls ahead

The founders' call is often on a founder's own calendar, with his whole working week beside it. `shareable` takes whole calendars, so that calendar is never made shareable for the call's sake. Instead the broker finds the business's own calls by what names them (`GoogleDesk.calls_ahead`):

- **Which.** A Meet event whose code is one of `meet.meeting_codes`, or that `meet.seat` is a guest on and has not declined. On every calendar the business configured, through each of its connections (a connection's `primary` is its own). Never an all-day, private, confidential, cancelled or customer calendar's event.
- **What leaves the broker.** Per account's copy: id, start, end, the calendar's configured name, the account, `organizer` (this copy is the organiser's own) and the flags `seat`, `founders`, `outside`. Never a title, a guest, a link or a description. Every other event read is dropped in the broker: no answer, no log line, no store.
- **Who asks.** The tick, for `on: call` and `on: call_ended` jobs (`POST /v1/google/calendar` with `"calls": true`, answered as `calls` beside `events`; for `call_ended` also `"back": 1`, from the start of yesterday, [schedules.md](schedules.md#after-a-call)); the session step never asks, so the store's calendar is the shareable calendars' alone. A job's grant (`calendar` with `calls: true`, no `calendars`), to find the event it writes its notes on.
- **Nothing to read.** A business with neither a code nor a seat reads nothing for it.

#### A new meeting from the app

A founder makes a meeting from BRODEC's calendar (Library > Calendar > New meeting), and it goes on **their own** Google calendar, with its Meet link, VECTOR's seat invited, and the company's people they pick. `sessions/meetingrequests.py`, `broker/google_desk.py` (`MeetingDesk`); the routes are in [sessions.md](sessions.md#a-new-meeting-from-the-app).

1. **The ask.** The app asks the session store with the founder's own sign-in, interactive: a script's token, a person's VECTOR and VECTOR's seat are refused, and so is a member. The store keeps the ask, signs its record, and refuses an account that isn't the asker's.
2. **Whose account.** An account is a founder's own when they connected it for the company themselves: the newest connect of that connection is theirs (`connection.changed`, [connections.md](connections.md)), with the address Google verified. VECTOR's seat is nobody's own. An account connected with the older terminal command has no such record: connect it once in Connections. When a founder connected several, their own named ones come before the company's default one, and the app says which it uses.
3. **The broker carries it out**, every five seconds, as that connection. Before it asks Google for anything else, it checks again: the connection still holds that address, the address is the company's own, and Google itself says so on a token made for this ask (a token kept from before another person signed the connection in is never used).
4. **It is the `meeting_hold` act**, on the account's own calendar (Google's `primary`), under the company's settings (`acts`, the customer-data marking). Nobody is mailed. **People outside the company** aren't invited: they wait with the event until `meeting_invite`, behind the founders' `outside` switch, whether that is on or off. The app says so before the founder makes the meeting.
5. **One ask, one meeting.** The event's id is made from the ask, so a try whose answer was lost, or a broker that started again, finds the event it made. The app's ask sent twice is one ask, and so is the same meeting asked again within ten minutes. While Google is away, the broker tries less and less often until the ask lapses after ten minutes.
6. **On the record.** A meeting made is one `meeting.made` event on the company's calendar session: its title, its times, whose calendar, its link in Google Calendar, and how many are on it. Never a guest's address nor the call's link.

**Free times** for the sheet come the same way: the `free_slots` rule over the founder's own calendar, busy times only. They are kept a day and are on no session.

**What the lab can't do, the app doesn't offer.** With each pass the broker tells the store what it can do: the connected accounts' addresses, the seat, the company's domains, the founders it lists, whether the act is allowed and the switch on. Never a credential. A company whose broker never said so, or has been quiet for two minutes, gets the reason in place of the sheet. There is nothing to switch on: a store and a broker that have this are enough, the store first.

A meeting made here shows in BRODEC's own calendar only where the company marked that Google calendar `shareable`: a founder's other events, and so this one, stay theirs. The app links to it in Google Calendar.

## What holds, and what a business sets

Built so that safety comes from how it works, not from leaving things out:

- **Credentials only in the broker.** The client id, secret and refresh token are files the lab's secret store fills (`BROKER_GOOGLE_DIR/<business>/client_id`, `client_secret`, `refresh_token`; another account's in `BROKER_GOOGLE_DIR/<business>@<name>/`, [above](#several-accounts)), read on every refresh. Access tokens live in the broker's memory until 80% of their life. A 401 renews once; a second is `consent_needed`.
- **Google's hosts only**, fixed in code (`HOSTS`, checked before every call): `oauth2.googleapis.com`, `www.googleapis.com`, `docs.googleapis.com`, `meet.googleapis.com`, and `gmail.googleapis.com` for the mail desk ([mail.md](mail.md)). Only HTTPS; no redirects followed. Apart, Company Files' previews fetch Drive's own `thumbnailLink` from `lh<n>.googleusercontent.com` alone (`THUMB_HOST_RE`, [Previews](#previews)).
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
| `meet` | `meeting_codes` (the founders' call's code), `notes_folder` (Meet Recordings, for calls past 30 days), `claude_export_folder` (a Claude Team export, [above](#claudes-pages-from-the-call)), `seat` (the company's own in-call agent seat, for example `agent@<domain>`, an address of `own_domains`, never shared with another company: it joins every Meet call it is invited to, [desk.md](desk.md#joining-by-the-calendar)), `join_minutes_before` (how long before such a call its desk is started, 1 to 15), `founders` (who missed a call: each founder's store name, Meet user ids (or `connection`, the founder's own Google connection) and invited address; it is also what makes a call's item [that founder's own](meetings.md#the-founders-own-items), [meetings.md](meetings.md#a-recap-for-a-founder-who-missed-the-call)) | none; `join_minutes_before` 3 |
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
- **The way out.** The broker's existing HTTPS rule covers Google's hosts: a NetworkPolicy cannot name a host, and the image calls those in `HOSTS` alone (five with Gmail, and `workspaceevents.googleapis.com` for a call's notices).
- **The sign-in.** The owner's Vault token writes the entry (above, "Signing in").
- **Per company.** This business: `bromigos.org`. A company with none yet: its founders name its Google domain and what holds its customers' data first (the lab's `instances/<company>.yaml`).

## Google's documentation (read 2026-11-30)

- Workspace Events API: [Meet events](https://developers.google.com/workspace/events/guides/events-meet), [create a subscription](https://developers.google.com/workspace/events/guides/create-subscription), [renew](https://developers.google.com/workspace/events/guides/update-subscription), [lifecycle events](https://developers.google.com/workspace/events/guides/lifecycle-events) (read 2026-12-08)
- Meet REST API: [artifacts](https://developers.google.com/workspace/meet/api/guides/artifacts), [conferences](https://developers.google.com/workspace/meet/api/guides/conferences), [conferenceRecords](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords), [smartNotes.list](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.smartNotes/list), [transcripts](https://developers.google.com/workspace/meet/api/reference/rest/v2/conferenceRecords.transcripts), [scopes](https://developers.google.com/workspace/meet/api/guides/authenticate-authorize)
- Calendar API: [scopes](https://developers.google.com/workspace/calendar/api/auth), [events](https://developers.google.com/workspace/calendar/api/v3/reference/events), [events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list), [events.insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert), [calendars.insert](https://developers.google.com/workspace/calendar/api/v3/reference/calendars/insert), [calendars.delete](https://developers.google.com/workspace/calendar/api/v3/reference/calendars/delete), [acl.insert](https://developers.google.com/workspace/calendar/api/v3/reference/acl/insert), [acl.delete](https://developers.google.com/workspace/calendar/api/v3/reference/acl/delete)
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
