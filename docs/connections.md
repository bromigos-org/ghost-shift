# Connections: what each business has connected for its agents

**Where do I look?** On every surface, under Connections: the Lab board's Connections page, `bromigos connect` in a terminal, and the phone's and the desktop's Accounts screen. They all show one list per business, from one place: the account broker in the lab, which holds every credential the agents use and knows how each one stands. They read it from the session store with the sign-in they already have (`GET /v1/connections`), so every surface says the same thing.

**Where do I connect?** On the same rows. The Connect button for each row is being built in this order: Google Workspace first, then tokens, budgets and switches, then Disconnect ([Connecting](#connecting), below). Until a row has its own button, its row says what it takes.

## What is listed

One row for everything a business's agents can be connected to, whether or not it is connected. A gap is a row too, never a missing line.

| Group | Rows |
| --- | --- |
| Workspace | Google Workspace: Calendar, Drive, Docs and Meet's notes ([google.md](google.md)). One row per account: `google` for the business's default account (`default: true`), `google.<name>` for a further one (a founder's own), each with its own state, as whom, since, last use, customer-data marking and `use` (who may use it: `all` or `meeting`, [google.md](google.md#several-accounts)) |
| Mail | Email ([google.md](google.md#mail)): one row per Google account whose sign-in included mail, `mail` for the business's default account and `mail.<name>` for another: "Email (<address>): connected, read, organise and draft", and what the founder's send switch for it allows ([mail.md](mail.md#sending): drafts only, ask, or auto under his rules; `outward` when it can send), with the account's state, as whom, since and whether its mail marking was given. Whether a mailbox is connected is Google's own word, the scopes of the newest token the broker minted for that account, never a stored field. With no mailbox connected, one `mail` row: "Not connected" with what it takes (a sign-in with mail), or "Not known yet" until the broker's first renewal after it starts. The rows have exactly the keys of every other row |
| Tracker | Plane (the business's key, and the ghosts' own accounts), Linear |
| Code | GitHub: the fleet runs in GitHub Actions with each run's own token; the egress App lets a ghost read the business's private repositories from its shell. **The fleet** itself (`fleet`): `on` while it is switched on and a tick was heard in the last half hour, else `off` with why; its `fleet` object says `enabled`, `heard_at` (the tick's last report here), `driver` (heartbeat, schedule or event), `timer` (a timer pool runs its clock), `egress` (its shells' egress mode, observe or enforce) `engine` (the engine commit its control repository carries, from the status feed) and, only while there are any, `review_waits` (each review waiting for its reviewers' plan to reset: `repo`, `issue`, `until`; the feed's own). `timer` and `egress` are the lab's facts (`BROKER_CONNECTIONS_CONFIG`); the rest is the tick's own feed |
| Models | Each Claude account (with its usage, and "benched until …" when it rests), and the lab's model gateway (the local models, and the ChatGPT subscription through the lab's gateway). A business that uses another's accounts says "Borrowed from …" |
| Cloud | The company's own Google Cloud identity ([gcp.md](gcp.md)): a service account of its project, reached from the lab with no stored key and no sign-in. Not a row yet: its state is in the broker's credential state as `gcp` (kind `workload_identity`), which the shift doctor reads, and the founder sets it up with `bromigos connect gcloud --company NAME --project ID` (see and change it: the same command with `--show`, or after changing the company's file in the lab's repository) |
| Tools | The business's own admin system (its reads and its proposing tool), and every named connection to its product, over MCP or the API its command-line tool calls, with how many acts each allows ([tools.md](tools.md)) |
| Budgets | Making things: the acts switch, the outward switch and the stop; then one row per budget: amount, period, spent so far, the per-act and per-run caps |
| Social | Social and publishing accounts: none yet; a business adds one as a product connection whose acts are marked outward |

Each row says:

- **its state**, in one word a screen turns into plain words: `connected`, `not_connected` ("not connected"), `needs_signin` ("needs signing in again": the service refused it since its last good use, for a reason that means a person must sign in), `refused` (refused for another reason), `expiring` (within 14 days), `benched` (a Claude account resting until its window resets; the store adds this from the account's latest usage), `not_available` (nothing to connect yet), and for the switches `on`, `off`, `stopped`;
- **as whom** (Google: the address that signed in, when the lab recorded it) and **since when**;
- **what it may do**: `read`, `write`, `act`, and whether it goes **outward** (outside the business);
- its **last successful use** (to the hour) and its **last refusal** with the service's reason;
- **what it takes** (`needs`) when it is not connected, and **how it is connected** (`connect`): `oauth` (a sign-in), `token` (a value pasted once), `settings` (a founder's setting), `lab` (made by the lab), `later` (not built yet).

**Never a value.** The broker reads no token to build the list: a credential's presence is what its desk already reports (the same book the shift doctor reads), and the few facts read beside a credential (the Google account's address, when it was connected) count only when they are exactly an address or a time. Every line is cleaned and credential-shaped strings are redacted when the store takes it, like every event's.

## How it gets to every surface

1. **The broker builds it** (`broker/connections.py`, `catalogue`), per business, from its desks: the credential book, the Google, Plane, Linear and admin desks, the egress App's files, the acts' totals and switches. The lab tells it the facts its files can't show, in `BROKER_CONNECTIONS_CONFIG` (`{"businesses": {"<business>": {"accounts_from": "<other business>", "egress": "observe"|"enforce", "timer": true}}}`): that a business's Claude accounts are another's, its shells' egress mode, and whether a timer pool runs its clock.
   Every time in it (`since`, `last_ok`, `last_refused`, `expires_at`, a budget's `period_end`, the fleet's `heard_at` and each `review_waits[].until`) is UTC ending in `Z`, the only form the store takes: a budget's period ends at local midnight in the business's time zone and is converted, and a time with no offset is left out (null). Any other form refuses the whole report.
2. **The broker sends it** every two minutes (`Reporter`), as one `connections.synced` event per business in the business's standing session `connections:lab` (kind `connections`, adapter `connections`), with its own relay writer token. Not the tick: a business's tick lives in its own control repository, and the broker is the source. The store writes a list only when it changed (`unchanged` otherwise), and each batch tells it the source is alive.
3. **The store keeps the latest list** (`connection_feed`, migration 016; sessions/connection_feed.py) and answers it:

```
GET /v1/connections?companies=      (port 8092: lab:read, a member's token)
GET /v1/svc/connections?companies=  (port 8094: the Lab board's and the bridge's service readers)
```

```json
{"schema": 1,
 "companies": [{"slug": "bromigos", "name": "Bromigos", "role": "owner", "color": 0}],
 "connections": [{
   "company": "bromigos", "role": "owner", "can_change": true, "session_id": "ses_…",
   "synced_at": "2026-11-30T18:02:00Z", "heard_at": "2026-11-30T18:10:00Z", "stale": false, "says": null,
   "entries": [
     {"id": "google", "group": "workspace", "name": "Google Workspace", "provider": "google", "state": "not_connected",
      "as_whom": null, "since": null, "may": ["read", "write", "act"], "outward": false, "last_ok": null, "last_refused": null,
      "refused_reason": null, "expires_at": null, "detail": "…", "needs": "…", "connect": "oauth", "host": null, "account": null,
      "borrowed_from": null, "customer_data": "not_marked", "budget": null, "switches": null, "acts": null, "queries": null, "usage": null},
     {"id": "claude_1", "group": "models", "state": "benched", "account": "1",
      "usage": {"state": "resting", "used_pct": 104, "window": "seven_day", "resets_at": "…", "until": "…", "as_of": "…"}, "…": "…"}
   ]}],
 "generated_at": "2026-11-30T18:10:04Z"}
```

- `can_change` is true for an owner of the company (a founder): the one who may connect, change or disconnect. On the service port there is no person, so it is false and `role` is null; the board decides by its own sign-in.
- `stale` is true when the broker has not been heard from in 30 minutes; `says` is the sentence to show when there is no list yet.
- Entries come in the groups' order above. A company the caller is not a member of is simply absent.

## Connecting

**The receiver** (`sessions/connect.py`, the store's image, its own Deployment and its own Vault identity) is the one thing that takes a founder's credential and puts it in Vault, where the broker already reads it. It never reads a secret back, and never answers, logs or shows one: an answer says what was stored, by whom and when, and at most a client's last four characters.

**The Claude pool** (`bromigos connect claude`; [accounts.md](accounts.md#the-claude-pool-adding-rotating-or-labelling-an-account)): `POST /v1/connect/claude/store {number, token, rotate, label, issued}`, or `{number, label}` for a label alone, by a founder of the business whose entry holds the pool (the receiver's setting `claude_pool: {business, shared_with}`). The token's shape is checked again; it is written by a JSON merge patch of that account's three fields alone (`claude_<n>`, `claude_<n>_issued`, `claude_<n>_label`), never read back, logged or answered (the answer has its last four characters and which companies share it). The broker reports each account once per company, with its label as `as_whom`, the day its token was made as `since`, and when it expires.

**Who may:** a founder (an `owner` of that company in the store's configuration), by one of two doors:

| Door | Who comes in | How it proves who |
| --- | --- | --- |
| The lab's network | a browser (the Lab board) or `bromigos connect` on a device on the lab's private network | the person's own Bromigos access token, with the owners' acts scope `ghosts:answer` |
| Inside the cluster | the BRODEC bridge, for the phone's and the desktop's Connect, wherever they are | the bridge's token, and `who` from the bridge's own checks: an owner's cross-signed device, its signed message, and the store's word that the account owns that company (the phone's contract) |

A co-founder needs no Vault token: the receiver's identity writes.

**What it may do in Vault** (lab-infra, ansible role `vault`, policy `connections-receiver`, bound to its service account, 15-minute tokens). Per business it serves:

**Where.** Every path below is under the receiver's prefix, its configuration's `vault.prefix` (one to three lower-case segments; without it the lab's own, `fleet`). The receiver writes and checks nothing outside it: a path that is not below the prefix is refused before Vault is asked (`Vault.below`), whatever the policy would allow. A company that keeps its entries elsewhere sets the prefix and renders the receiver's policy for the same paths.

| Path | It may |
| --- | --- |
| `fleet/google/<b>` | create, update, delete |
| `fleet/google/<b>/+` | create, update, delete, patch: a further Google account, one name below (`+` is one path segment, so never `google/<b>-x` or another business's) |
| `fleet/connect/<b>/*` | create, update, delete |
| `fleet/accounts/<b>` | patch: one field at a time |
| `fleet/admin/<b>`, `fleet/admin/<b>-*`, `fleet/linear/<b>` | create, update, delete |

It never reads, lists or touches metadata. `sessions/tests/test_connect.py` proves it against a real Vault with the same policy.

### Google Workspace

One state machine for both doors: Start makes the PKCE verifier and a one-use state (10 minutes) bound to the founder, the company and, from the bridge, the device. Only the consent address leaves. Finish redeems Google's one-time code with the verifier and the business's client, checks what Google granted, and writes `fleet/google/<b>`: `client_id`, `client_secret`, `refresh_token`, `account`, `connected_at`, `customer_data`.

```
POST /v1/connect/google/start    {"company", "customer_data", "redirect": "web"|"loopback", "surface", "connection", "use", "replace", "mail"} (+ "who" from the bridge)
  -> {"flow", "state", "auth_url", "redirect_port", "expires_at", "expires_at_ms", "connection"}
GET  /v1/connect/google/callback?state=&code=      the web door: Google sends the browser here; a page says "Connected as ..."
POST /v1/connect/google/finish   {"state", "code"} (+ "who")      the loopback door: the device caught the code
  -> {"status": "connected", "account", "connection", "synced_within_s": 600}
POST /v1/connect/google/remove   {"company", "connection"}           -> {"status": "removed", "connection"}
POST /v1/connect/google/use      {"company", "connection", "use"}    -> {"status": "changed", "connection", "use"}
GET  /v1/connect/flows/{flow}    -> {"state": pending|done|refused, "error", "words", "as_whom"}
GET  /v1/connect/google/ready?company=X  -> {"company", "web": bool, "desktop": bool, "words"}
POST /v1/connect/google/clients  {"company", "web": {"client_id", "client_secret"}, "desktop": {...}}
  -> {"stored": [{"client", "ends_in": "••••x9Qa"}]}
```

- **The web door** uses the business's "Web application" client. Its one redirect is the receiver on the lab's private network, `https://sessions.ts.example.com/v1/connect/google/callback`: a public name with a real certificate that resolves only on the tailnet. So it works from any device on the lab's private network, at home or away, and from nothing else. It can't also return to the LAN name, as GitHub's redirects do ([The egress App](#the-egress-app)): Google takes a web client's redirect only on a host whose top-level domain is on the public suffix list (developers.google.com/identity/protocols/oauth2/web-server, "Redirect URI validation rules", read 2026-12-02), and `.local` isn't. So the Lab board's web sign-in works only from a device that resolves the private network's name. `bromigos connect google` isn't held to that: when its computer can't look the web redirect's host up, it starts again with the loopback door.
- **The loopback door** uses the business's app client, a per-business setting (`app_client`): `desktop` today, because Google documents the loopback redirect for desktop clients; `android` later, an Android app's server code for the web client. The device listens on `127.0.0.1:<redirect_port>` (picked here) for Google's redirect.
- **Why not Google's device flow:** it allows only `openid`, `email`, `profile`, `drive.file`, `drive.appdata` and YouTube scopes, with no Calendar, full Drive or Meet (developers.google.com/identity/protocols/oauth2/limited-input-device, read 2026-11-30).
- **The customer-data question comes first:** "Which folders, drives or calendars hold customers' material? They will not be read." With no answer (`{"none": true}` or the ids), Start refuses with `customer_data_needed`. The broker refuses every Google read and act of a connection with no marking, in the configuration or from its Connect (`customer_data_not_marked`).
- **Mail is an opt-in** ([google.md](google.md#mail)). Start's `"mail": true` asks Google for two more permissions, `gmail.modify` and `gmail.settings.basic`, and Finish refuses (`scopes_missing`) unless both were granted. Never `https://mail.google.com/`. Without `mail` (or `false`), the consent address and the "every permission" check are exactly as before. With it, `customer_data` must also say whose mail is customers', `{"mail": {"domains": [], "addresses": [], "labels": []}}` (empty lists for none), beside the Drive answer (`{"none": true, "mail": {...}}` or the ids with `mail`); without it Start refuses with `customer_mail_needed`. Nothing new is written to Vault: the marking rides in the existing `customer_data` field, and whether the mailbox is connected is read from Google's token answers, not stored.
- **Refusals** are the terminal sign-in's, in a founder's words, each with a fixed code:
  - `scopes_missing`, `wrong_domain` (a Workspace business: not an account of its domain), `wrong_account` (a personal account: not one of the exact addresses its `google.accounts` names, or not verified by Google), `time_limited`, `no_refresh_token`;
  - `exchange_failed` (Google refused the code: used, expired, another client or redirect);
  - `state_unknown`, `state_used`, `state_expired`;
  - `no_client` (the business's client isn't in the lab yet), `customer_data_needed`, `customer_mail_needed`, `not_company_owner`, `unknown_company`, `vault_refused`.
- **Ready, before anything is asked.** `GET /v1/connect/google/ready?company=X` (a founder, as for Start) says whether the business's web and desktop clients are in the lab: two booleans and the words to show, never an id, a secret or how one ends. Start checks the client only after the customer-data answer, so `bromigos connect google` asks Ready first and stops before the customer questions when the client it needs is missing; a receiver from before Ready answers `not_found` (404), and the command goes on as before.
- **No check-and-set.** It would need read on the entry, which the policy denies on purpose. Each Finish writes a new version; the one-use state is what stops one sign-in landing twice.
- **Several accounts** ([google.md](google.md#several-accounts)). Start's `connection` names an account beside the business's default one (`[a-z][a-z0-9-]{0,30}`), written to `fleet/google/<b>/<name>` with one more field, `use`: `all` (every agent of the company, the default) or `meeting` (only the meeting agent). Its answer says `connection` (`google.<name>`) and, in `words`, the plain line: "A personal account's mailbox and Drive hold more than company material: answer the customer-material question again for this account, and choose who may use it". The customer-material question is required again for it.
  - **Replacing** an account of a name already connected: the receiver can't read whether one is there, so the surface asks first (its row in `/v1/connections` is connected) and sends `replace: true`; the record then says `replaced`.
  - `POST /v1/connect/google/remove {"company", "connection"}` removes one (its entry's latest version is deleted; the default account is disconnected, not removed).
  - `POST /v1/connect/google/use {"company", "connection", "use"}` changes who may use one, as a JSON merge patch of that one field: the sign-in is not read or rewritten. Vault can't limit a patch to one field, so the receiver's code does: it patches `use` and nothing else, on a further account's entry only. The customer-material marking and the account itself change only with a fresh sign-in (a whole new version). Every patch is first put on the company's record (`connection.changed`, who and from which surface); a change that can't be recorded is not made (`not_recorded`), and one that then fails is recorded as not having happened.
- **The clients** are handed once with `clients`, written to `fleet/connect/<b>/google-clients`. The lab's secret store copies that entry to the receiver as files, so the receiver never reads Vault.

**Every connect is on the record:** `connection.changed` in the business's `connections:lab` session ("Nick connected Google Workspace as agents@…"), from the store's `connect` writer. Every surface shows it under the business's changes, and the row says "connected, the lab picks it up within a few minutes" (`pending`) until the broker reports it.

### The mail switches

`bromigos mail switch` (and Connections' mailbox row), a founder's alone, on both doors:

```
POST /v1/connect/mail/switch  {"company", "switch": "send", "connection"?: name, "mode": "drafts" | "ask" | "auto", "auto"?: ["follow_ups", "known_contacts"], "per_day"?: 1..200}
                              {"company", "switch": "read", "connection"?: name, "scope": "all" | "labels" | "off", "labels"?: [1..50 label names or ids]}
                              {"company", "switch": "delete", "on": true | false}
  -> {"status": "drafts" | "ask" | "auto" | "read_all" | "read_labels" | "read_off" | "on" | "off", "switch", "row": "mail" | "mail.<name>" | "switches",
      "synced_within_s", "words"}
```

The read scope is per mailbox too ([mail.md](mail.md#read-scope)), the Accounts tab's answer to what the agents may read: `<prefix>/admin/<b>-mail-read[-<name>]`, field `mail_read` (`{"scope", "labels", "at"}`); every answer is kept, `off` too, since no entry means no choice recorded.

The send switch is per mailbox ([mail.md](mail.md#sending)): `<prefix>/admin/<b>-mail-send` (the default account) or `<prefix>/admin/<b>-mail-send-<name>`, field `mail_send` (the setting as JSON); `drafts` deletes it. `delete` is `<prefix>/admin/<b>-mail-delete`. Both are under `admin/<b>-*`, which the receiver's policy already writes. Each change is on the record (`connection.changed`). No ghost, ticket or lead reaches this route: it takes a founder's own sign-in (`ghosts:answer`) or the bridge's checked device.

### Tokens and the stop

The business's own tools, on the same receiver and both doors, for a founder only (`bromigos connect admin|studio`, `bromigos ghosts acts stop|start`):

```
POST /v1/connect/tools/store  {"company", "connection": "" | name, "client_id", "client_secret"}       an admin system's or a named connection's client
                              {"company", "connection": name, "token", "project_id"?}                  a named connection's token (and the project its drafts go to)
  -> {"stored": [{"field", "ends_in"}], "row": "admin" | "tool.<name>" | "notify.<name>", "synced_within_s": 600, "words"}
POST /v1/connect/acts/stop    {"company", "stopped": true | false, "check"?: true}
  -> {"status": "stored" | "lifted", "row": "switches", "synced_within_s": 600, "words"}
  -> {"check": true, "status": "would_stop" | "would_lift", "row": "switches", "bell": true | false, "words"}   (check)
```

A connection no broker reports, because its reader is elsewhere (the model gateway reads a pasted API key) or switched off, gets a line in the settings saying what reads it: `tools.uses: {<name>: "<what reads it>"}`. Storing one answers `"wait": false` and `"uses"`, so `bromigos connect token` stops waiting at once and says what will use it. The receiver records it `stored`, and the store lists it in `/v1/connections` as a row with state `stored` ("stored, not in use yet": `sessions/connection_feed.py` `stored_rows`). The store also lists a `connected` value the broker's reports still leave out 10 minutes later the same way, so a value is never missing from the list just because nothing reports it.

- **A check** (`"check": true`, `bromigos ghosts acts stop|start --check`) meets every refusal a real stop meets (the body, the founder's sign-in and owner check, the business's `tools.stop`) and says whether the broker would be rung at once (`bell`: the business has a stop bell). Nothing is written to Vault, rung or put on the record; the receiver can't read the entry (its policy), so whether the stop is down now comes from the `switches` row.

- **Only what the lab's settings name.** Per business, `tools`: `admin` (its admin system's client may be stored here), `connections` (each name, and whether it takes a `client` or a `token`), `stop`. Anything else is `unknown_connection`; a business without `tools` is `unknown_company` (409).
- **One path each**, the broker chart's: `fleet/admin/<b>` (the admin system: `client_id`, `client_secret`), `fleet/admin/<b>-<name>` (a connection: `client_id` and `client_secret`, or `token` and `project_id`), `fleet/admin/<b>-stop` (field `acts_stop`, the time it was set; Lift deletes the entry). The chart mounts the stop's entry beside the admin client as `<admin dir>/<b>@stop/acts_stop`, and the broker refuses every act while that file (or `<admin dir>/<b>/acts_stop`) is there.
- **The right kind of credential:** a client is refused a token and the other way round; every value is one line with no spaces, a secret at least 8 characters, `project_id` a plain id.
- **What comes back** is the field names and how each value ends, the row to watch (`row`) and how long the lab takes (`synced_within_s`: the secret store's five-minute copy, the kubelet, the broker's two-minute report). The commands then wait on that row in `GET /v1/connections` until the lab itself reports it. The row is the one the broker reports for that connection: `admin` for the admin system, `notify.<name>` for a notice channel (a name of the broker's rule, `notify_slack`, `notify_discord`, `notify_slack_<name>`: `outbound.CHANNEL_RE`, shared by the store and the receiver), `tool.<name>` for any other named connection, `switches` for the stop, and `google` or `google.<name>` for a Google account. The receiver's settings say only whether a connection takes a client or a token, not whether it is a notice channel, so the name decides, by the broker's own rule. Until 2 December 2026 a notice channel answered `tool.<name>`, a row the broker never reports, and the command waited until it timed out; `tests/test_connect.py` (`RowsTheBrokerReports`) now builds the broker's report from the same settings and finds every row the receiver names.
- **On the record:** `connection.changed` with the row and `connected` (a store) or `changed` (the stop), never a value.
- **The stop in seconds.** After it changes the stop's entry, the receiver rings the business's broker at once. The request is `POST /v1/stop {"business", "stopped"}` on the broker's stop port (`BROKER_STOP_PORT`, 8088), with the stop bell's token (`BROKER_STOP_TOKEN_FILE` on the broker, `stop_bell.token_file` on the receiver). The lab's network policy lets only the receiver's pod reach that port.
  - **What the broker does:** it holds the word ahead of the mounted file for `acts.BELL_HOLD_SECONDS` (15 minutes), keeps it in its state file at once so a restart in between still holds it, and answers what the next act meets.
  - **After the hold** the file is the truth again; by then the lab's secret store (its 5-minute refresh) and the kubelet have caught up.
  - **The receiver's answer** is `in_effect: true` with `in_effect_s`, the seconds from the founder's request to the broker holding it, and "… refused now (in effect in 0.4 s)."
  - **When the broker can't be told** (unreachable, no bell token, another answer), the stop still lands by the file as before. The answer is `in_effect: false` with `why`, and its words say "within about 10 minutes" and that the broker couldn't be told at once.
  - **The bell token rings only.** Its holder may stop and lift a business's acts here early, never anything else of the broker. A lift it rings stands only for the hold; after that the entry in Vault decides.

### Notices to Slack or Discord

The founders' notices can also go to the company's Slack or Discord (the store's side: [sessions.md](sessions.md#out-to-slack-or-discord)). Out only: the lab posts, nothing calls in, and no reply there starts work or answers a card; each message links to the thing in BRODEC or on the board.

- **Connect** (a founder, once per channel): make an incoming webhook (Slack: an app's **Incoming Webhooks**, **Add New Webhook to Workspace**, pick the channel; Discord: the channel's **Integrations**, **Webhooks**, **New Webhook**, **Copy Webhook URL**), then `bromigos connect token --company <b> --name notify_slack` (or `notify_discord`, or `notify_slack_<name>` for a founder's own direct notices) and paste the address when asked. It is stored like any token (`fleet/admin/<b>-<name>`) and lands in the broker with the secret store's copy and the broker's next report: about seven minutes today.
- **Which channel** is the lab's setting (`BROKER_NOTIFY_CONFIG`, `broker/notify.py`): the company's `channel` (one name, or a list: every connected one gets each message, so a company may use Slack, Discord or both), and `people` (a founder's sub to their own connection). A `notify_slack…` address must be `hooks.slack.com`'s, a `notify_discord…` one `discord.com`'s; anything else is not used, and a message to that channel fails with `not_a_webhook` (`no_address` when nothing is stored).
- **On the list**: each channel is a row under Tools, "Notices to Slack" or "Notices to Discord": connected, not connected (with the step above), or **not delivering** (`refused`, `not_delivering`) after three failures in a row, until a message gets through. A failed message is offered again by the store after 1, 2, 5, 15 and 60 minutes.
- **The company's must-see notices** (money, stuck work, lab alerts: [sessions.md](sessions.md#the-companys-must-see-notices)) come from the store with no founder (`sub` null) and go to every company channel whose address the broker holds. They are on by default as soon as one is connected. With every take the broker tells the store which channels are the company's and which of them it holds (`GET /v1/notify/out?wait=25&company=notify_slack,notify_discord&held=notify_slack`), and the store queues a must-see only while one is held. A store from before that refuses the words (400): the broker asks again without them, from then on. What will and will not be sent: [sessions.md](sessions.md#what-will-be-sent), `GET /v1/t/{tenant}/notify/outside`.

### A test message

A founder proves a channel works end to end: one fixed message, "Test from your lab: notices for ACME reach this channel.", through the store's outbox, the broker and the stored webhook, on the same receiver and doors, with the same sign-in and owner check as the tools above.

```
POST /v1/connect/notify/test         {"company", "channel": "notify_slack", "surface"?}
POST /v1/connect/notify/test/result  {"company", "test_id"}
  -> {"schema": 1, "company", "channel", "test_id", "state": "queued" | "taken" | "sent" | "failed", "took": true | false | null,
      "why": null | "http_404" | "http_403" | "rate_limited" | "unreachable" | "no_webhook_stored" | "not_a_webhook" | "not_yet_in_broker" | "not_configured"
             | "broker_not_taking" | <another broker reason>,
      "channel_state": "delivering" | "not_delivering" | "unknown", "failures", "words",
      "poll"?: {"path": "/v1/connect/notify/test/result", "body": {"company", "test_id"}}}
```

- **Who:** only a signed-in owner of that company (a member 403, another company's 404, a reading token 403). **Which channel:** one the lab's settings name for the business's tools (`tools.connections`) and that is a notice channel by name (`notify_slack`, `notify_discord`, `notify_slack_<name>`); any other is `unknown_connection` (404) or `bad_request` (400), and nothing reaches the store.
- **The path:** the receiver asks the store (`POST /v1/notify/test {"channel", "by"}` on the writers' port, with its `connect` token); the store queues a test that names its channel; the broker takes it with its next take and posts it to that channel alone (`not_configured` when the broker's settings do not name it for the business); the store keeps what the broker said. A test is tried once.
- **Waiting:** the receiver asks the store about every second for about ten seconds (`TEST_WAIT_SECONDS`), inside its request limit. Still `queued` or `taken` then, the answer carries `poll`: ask `POST /v1/connect/notify/test/result` with that body until `state` is `sent` or `failed`. Asking for a test while one waits on the same channel answers that one.
- **Why not**, each with its `words`: `http_404` and the other refusals Slack or Discord gave ("Slack refused the webhook (http_404): it was deleted or its address is wrong. Make a new one and store it again."); `no_webhook_stored` (the broker holds no address, and the receiver stored none in the last 10 minutes: "No webhook is stored for notify_slack: bromigos connect token --company acme --name notify_slack"); `not_a_webhook` (something is stored, but it is not that channel's webhook address: "What is stored for notify_slack is not a webhook address: make an incoming webhook in Slack, then store its address: bromigos connect token --company acme --name notify_slack"; never the value, a part of it or its length); `not_yet_in_broker` (stored less than 10 minutes ago: the lab's secret store copies it within about seven); `not_configured`; `broker_not_taking` (still queued a minute after it was asked: the broker is not running, or older than this). `channel_state` `not_delivering` (three or more failures in a row) adds "The channel is marked not delivering: its last N messages failed."
- **A store or broker from before this:** the store answers 404 to the test (`store_too_old`, 502); an older broker posts a test to the company's channels rather than the named one. A broker from before `not_a_webhook` says `no_address` for both, so the answer is `no_webhook_stored`; a store from before it passes the broker's `not_a_webhook` on as it is, and a receiver from before it says "It didn't get there (not_a_webhook)."

### Company setup

The secrets a company needs that nobody has to choose (a signing key, a webhook's shared secret) are made by the lab's own code, on a founder's word. No script runs, and no token of the owner's goes on a command line: `bromigos company setup <company> [--check]` asks the receiver, on the same doors and with the same sign-in and owner check as the tools above.

```
POST /v1/connect/company/setup  {"company", "check": true | false}
  -> {"schema": 1, "company", "check", "secrets": [{"name", "state": "made" | "already" | "failed" | "would_make", "why"?}],
      "remains": ["the gateway key: made by the lab's key play (`ansible-playbook playbooks/services/litellm-keys.yml`)"], "words"}
```

- **Who:** only a signed-in owner of that company. A member is refused (403), someone of another company too (404), and a reading token as well.
- **What to make** comes from the receiver's own settings, the lab's chart's `connect.json`: per business, `generated`, a list of `{name, kind}`. Two kinds: `hex32`, 32 random bytes as hex, made with Python's `secrets` inside the receiver; and `saml-key`, an RSA-2048 key (field `value`) with its self-signed certificate (field `certificate`) in the one entry, the agent seat's single sign-on key ([agent-seat-sso.md](agent-seat-sso.md)). `POST /v1/connect/seat-sso {"company"}` hands an owner that certificate, from the copy the lab's secret store puts in the receiver's pod (`seat_sso.dir`, the certificate alone, never the key), with the sign-in page and entity ID Google Admin asks for; 409 `not_set_up` or `no_certificate` otherwise. `POST /v1/connect/seat-sso/profile {"company", "seat", "sp_entity_id", "acs"}` records the profile Google made and the one seat on the company's own domain, create-only, to `generated/<company>/seat-sso-profile`. The broker signs nothing without it. `remains` lists, one line each, what the receiver cannot make and what does. Today that is the gateway key, made by the lab's key play.
- **Where:** each secret goes to its own Vault entry, `fleet/generated/<company>/<name>`, field `value`, written with KV version 2's check-and-set 0. Only that shape is written: exactly two segments below `generated/`.
- **Create only.** The receiver's Vault policy on that family is `secret/data/fleet/generated/+/+` with `["create"]`: no read, update, patch, list or delete. `+` is one segment, so a deeper path is refused. So a secret is written once and never changed, and the receiver never reads one back. No value is ever in an answer, a log line or the record.
- **How "already there" is told apart** (proved against the real Vault in `sessions/tests/test_connect.py` `WithVault`):
  - A write to a new entry succeeds (200): `made`.
  - A write to an entry that is there is refused by Vault itself with `403 permission denied`, because writing to it would need `update`. It is not the check-and-set's 400: Vault checks the policy first.
  - That 403 is the same answer the policy would give if it did not allow the path at all, or if the token were revoked. So a 403 reads as `already` only when the receiver's own capabilities on that exact path (`sys/capabilities-self`) include `create`: Vault allows creating it, so what it refused was an update, of an entry that exists. Any other 403 is `failed`, with the reason. So is every other answer.
  - A 400 for the check-and-set (a token that has `update`) is `already` too.
  - An entry that was soft-deleted still counts as there (Vault keeps its metadata): `already`. A person destroys it to have it made again.
- **At start, with no one's command:** the receiver does the same pass by itself when it starts, for every company its settings name (`make_generated`): each name made where missing, never read back, nothing recorded, names and states alone in the log (`generated_at_start`). So a name the lab's settings add (a new chart's key) is made when the receiver next starts, and nobody runs `company setup` for it. A pass that could not finish (Vault away, the policy not applied yet) is tried again every 5 minutes until it does. The command stays, to check, or to make at once.
- **`check: true`** writes nothing. The receiver may not read, so it cannot tell made from missing: each name is `would_make` when the policy allows making it (`failed` when it does not). That is all `check` can say.
- **On the record:** `connection.changed` with the row `setup` and `stored`, when something was made, with how many, never a value or a path.
- **The lab's side:** the chart renders `generated` and `remains` into `connect.json`, and the receiver's Vault policy (the lab's infrastructure repository's ansible role `vault`, kept equal to `sessions/tests/connections-receiver.hcl`) grants `create` on `generated/+/+`, and `update` on `sys/capabilities-self`. The default policy grants that last one too; this policy names it for a token without the default policy.

### The egress App

The company's **egress App** is a GitHub App the lab uses to read the company's private repositories, and nothing else. The broker mints its tokens: a ghost's shell gets a read-only token for its one repository through the lane's egress proxy ([security.md](security.md#the-egress-grant)), and the lead reads named files for its answers ([lead.md](lead.md)). Without it the broker says `no_app` for both. `bromigos connect github --company <company> [--check]` makes it with GitHub's App-manifest flow, on the same doors, sign-in and owner check as company setup. Nothing is copied by hand, and the private key never passes through a person's hands or disk.

```
POST /v1/connect/github/start   {"company", "check": true | false, "base"?}
  -> {"status": "started", "flow", "org", "post_url", "manifest", "permissions", "expires_at", "words"}
  -> {"status": "already", "entries": [{"name", "state": "already"}], "reads": {...}, "words"}      the broker holds an App already
  -> {"check": true, "entries": [{"name", "state": "would_make" | "failed", "why"?}], "returns_to", "words"}   --check: nothing written, no state
  -> 400 unknown_base                                                                                a base the lab doesn't serve the receiver at
GET  /v1/connect/github/created?code=&state=          GitHub sends the browser here after Create: id and key stored, on to Install
GET  /v1/connect/github/installed?installation_id=&state=    and here after Install: the installation stored, "installed"
GET  /v1/connect/github/flows/{flow}   -> {"state": pending | installing | done | refused, "error", "app": {"name", "slug"}, "entries", "words"}
POST /v1/connect/github/reads   {"company"}
  -> {"listed": true, "repositories": [names], "missing": [names], "compared", "permissions"}  |  {"listed": false, "why", "words"}
```

**The two clicks.**
1. The command opens a page on the person's own computer that posts the manifest to `https://github.com/organizations/<org>/settings/apps/new?state=<state>` (a browser form post, as GitHub requires). The owner presses **Create GitHub App**.
2. GitHub sends the browser to the receiver's `created` with a one-time `code`. The receiver converts it (`POST https://api.github.com/app-manifests/{code}/conversions`, no token: the code is the credential and works for an hour), writes the App's id and then its private key, and sends the browser to the App's install page with a second state.
3. The owner chooses **Only select repositories**, ticks the company's work repositories (its project list: the status feed's `repos`; the control repository only when it is on that list, as it is for a company whose ghosts work in it) and presses **Install**. GitHub sends the browser to `installed` with the installation id, which the receiver writes.
4. The command waits on `flows`, then asks `reads` and prints the repositories the App can read, with a warning for each repository of the company's list it cannot.

GitHub documents no way to preselect repositories, so the person picks them, and the last step shows at once what is missing or extra. The redirects are the browser's: nothing of the lab is reachable from outside.

**The return address is one the person's own computer can reach.** The receiver is served at more than one name: the lab's private network (`public_base`) and the LAN (`public_bases`, which lists every name, `public_base` first). A computer on the LAN may not resolve the private network's name at all, so Start takes `base`, the `https://host` the command reached the lab on (its own store address), and the manifest's `redirect_url` and `setup_url` are built from it. A `base` not on the list is refused (`400 unknown_base`, naming the lab's addresses), and nothing is issued. A Start without `base` (a command from before this) gets `public_base`, as before. Both callbacks answer on every listed name (the chart routes `/v1/connect/` to the receiver on each). If a browser still can't open the page after GitHub (an App made by an older receiver, or a lab whose settings list only one name), changing the address's host to the store's and loading it again works: the code and the state in it are good for an hour.

The setup address is used once, at the install: the manifest sets no `setup_on_update`, so GitHub doesn't send the browser there when the installation's repositories change later.

**The manifest**, exactly (the App is read-only by construction):
- `default_permissions`: `contents: read` and `metadata: read`, **and nothing else**. Neither can write: Contents read is the repository's files, commits and branches; Metadata read is its name, description and topics. These are what the broker mints with (`egress.json` `github_permissions`).
- `default_events: []`, and `hook_attributes: {url: <site>, active: false}`: no webhook is ever sent.
- `public: false`: installable only on the organisation that owns it.
- `url`: the company's site; `name`: the App's name as GitHub's page first shows it (the owner may change it there).
- `redirect_url` and `setup_url`: the receiver's `created` and `installed`, at the address the command reached it on (above).

The receiver checks GitHub's answer before it keeps anything. An App owned by another account, or whose permissions are not exactly those two, is not stored, and the page says to delete it.

**The state.** Each callback is accepted only with a `state` this receiver issued and has not used: 256 random bits, one per callback (`created`, then `installed`), single use, for one hour, bound to the owner's account and the company. The GET callbacks carry no sign-in, so the state is the whole binding. A stale tab, a used link or a link from an older try gets a plain page: "This link was already used, or is from an older try. Run `bromigos connect github --company <company>` again." The flows live in the receiver's memory, one replica: a restart between the two clicks loses the install link (the id and key are already stored; see below).

**What is stored**, create-only, under the company setup policy (`fleet/generated/+/+`, `create` only; [Company setup](#company-setup)), each field `value`, check-and-set 0, each the moment it is known:

| Entry | Written when | Holds |
| --- | --- | --- |
| `fleet/generated/<company>/github-app-id` | the conversion | the App's id |
| `fleet/generated/<company>/github-app-key` | right after the id | the App's private key (the pem) |
| `fleet/generated/<company>/github-app-installation` | the install callback | the installation id |

- **Why each at once:** the installation id exists only after the second click. Holding the key until then would risk losing it to a restart, and a code works once.
- **The key** is held only for the instant of its write, then dropped. It is never in an answer, a page, a log line or the record. The conversion's `client_secret` and `webhook_secret` are never stored.
- **A second run** answers `already` for each entry, without starting anything, when the company's broker already holds an App and its installation. While this receiver stored a new App in the last half hour and the broker doesn't hold it yet (it holds nothing, or the App it replaced), Start answers `409 picking_up` with how many minutes to wait: it never retires the new App and never offers Create. If Vault still holds an id the broker can't see (a receiver restarted in that window), the new App's id is refused by Vault (`already`): its key is not written, and the page names the one command, run again in ten minutes.
- **Replacing an App GitHub says is gone** (the retire). When the broker holds an App's id and key and GitHub's own answer to its correctly signed JWT on `GET /app` is 404 or 401 (the App was deleted, or its key is no longer the App's), and only then, Start destroys the three entries (`DELETE secret/metadata/fleet/generated/<company>/github-app-*`: every version and the metadata, never read, so a create-only write with check-and-set 0 makes each again), records it (`connection.changed`, `retired`: who, which App, why), and goes on to Create in the same run (`retired` in the answer). Nothing else ever retires. The receiver checks this itself: a `gone` other than `github_404` or `github_401` is refused (`503 retire_unproven`, logged `github_retire` `refused` `not_githubs_answer`). When the lab's copy of the id or key can't be read (a number that isn't one, a key that can't sign: a half-synced or cut file), the broker doesn't ask GitHub and answers `checked: false` with the reason; Start retires nothing and starts nothing (`503 app_unreadable`, logged), and the words say the lab's operator looks at the copy. A timeout, a network error, a 5xx or a rate limit (403, 429) is "couldn't check with GitHub" (`503 github_unchecked`, try again), and nothing is retired or started. If the new App's Create is abandoned (the tab closed, the hour ran out), nothing is held, and the next run goes straight to Create. The receiver's policy gives it this one metadata path and this one delete (lab-infra ansible role `vault`, policy `connections-receiver`), which the owner applies with the connections play; without it Start answers `503 retire_refused` and starts nothing.
- **Resuming an App made before.** When the broker holds the App's id and key but not its installation (an install that came back with no state of ours, a lost tab, a restart between the clicks), Start never offers Create again. It asks the broker (`POST /v1/github/held {"business", "org"}` on the stop port, the stop bell's token). The broker signs the App's JWT with its key and asks GitHub `GET /app` and `GET /app/installations` (two calls, counted on the business's cost line, as its other GitHub calls are), and answers the App's slug and name and its installation on the company's organisation (not a suspended one). Then:
  - **installed**: the receiver writes `github-app-installation` create-only and answers `status: resumed` (the flow is `done`); the command goes on to the listing;
  - **not installed**: `status: install`, with the existing App's install page and an `installed` state (`install_url`), and the command opens it and waits as after Create;
  - **the broker can't tell** (unreachable, GitHub refused): Start goes on as before, and the log says why (`github_held`, `unknown`).
- **Every refused return is logged** (`github_callback`, with its `step`, `reason`: `state_unknown`, `state_used`, `state_expired`, and whether a state was given at all). GitHub sends its setup address `installation_id` (and `setup_action`), and a `state` only when the install was started from a link that carried one: an install started from the App's own GitHub page comes back with none, and is refused (`state_unknown`). Its page says to run the command again, which finds the installation through the broker.
- **The installation id** from `setup_url` can be spoofed, GitHub warns. Here it is taken only inside the same state-bound flow, and it can't grant anything: a token is minted only with this App's own key, and a private App installs only on its own organisation. A wrong id fails closed at the first mint (404).
- **`--check`** writes nothing and issues no state: each entry is `would_make` when the receiver's policy allows creating it, `failed` when not. As with setup, the receiver cannot read, so it cannot tell made from missing.
- **On the record:** `connection.changed`, row `github`, `connected`: "<who> made the GitHub App <name> for the lab's reads".
- **The lab's side:** the broker chart reads the three entries as the files the broker always read (`github_app_id`, `github_app_private_key`, `github_app_installation_id`). The lab's secret store copies them within about ten minutes.

**What the App can read: the listing.** `reads` asks the company's broker on its stop port (`POST /v1/github/app {"business"}`, the stop bell's token), after the receiver checked the owner's sign-in. The broker answers from GitHub's own answers ([security.md](security.md#what-the-egress-app-can-read)): the repository names the installation can read, the App's permissions, and the names its status feed's `repos` (the lead's scope) lists that the App cannot read. Never a token. Until the lab's copy reaches the broker, the answer is `listed: false` with `why: no_app`, and the command waits. The answer also carries what the owners' warnings need:
- `selection`: GitHub's `repository_selection`, `all` or `selected`. **All repositories** covers every repository of the organisation, including future ones and ones the company doesn't work in, and the command warns loudly, with the list to tick instead (`to_tick`, the project list) and the fix on GitHub: Configure, then **Only select repositories**;
- `control`, `control_work` and `control_readable`: the control repository's name, whether the project list includes it (a work repository too), and whether the App can read it. When it isn't a work repository and the App can read it, the command warns. **The broker never mints a shell's token for a control repository that isn't a work repository**, whatever the installation covers (`control_repository` in the egress log). Every token is already for its ticket's one repository and read-only, and a company whose ghosts work in their control repository keeps that. Without a status feed nothing is known, and nothing is held back. The lead's file reads (`POST /v1/lead/basis`) are bound the same way: one repository, named in the request, refused unless it is in the feed's `repos`. The receiver reaches only the brokers its settings list (`stop_bell.brokers`): a company whose broker is not listed gets `why: no_broker`.

**Settings** (the lab's chart's `connect.json`): per business, `github: {org, site, app_name?}`. `org` is the company's GitHub organisation, `site` its https site, and `app_name` defaults to "<company> lab reader" (GitHub allows 34 characters). `account: user` (default `organization`) says `org` is a person's own account, not an organisation: the personal space's control repository lives on its owner's account. GitHub's App pages are then the account's own (`https://github.com/settings/apps/new?state=…`, `/settings/apps/<slug>/permissions`, `/settings/installations/<id>`), and the events answers carry `"account": "user"` so the command checks those addresses instead. The lab's pin bot is never on a person's account (refused).

**Outbound reach** is the receiver's existing rules, unchanged: the conversion goes out by its HTTPS rule (443 outside the private ranges), the listing by the broker's stop port.

### The events App

A second App per company, whose only job is to send GitHub's events to the lab's relay ([events.md](events.md#the-events-app)): `bromigos connect github --company <company> --events [--check]`, the same two clicks (Create, then Install on the same repositories as the egress App). Start takes `"events": true`; the rest of the flow is the egress App's, with these differences:

- **The manifest:** Checks, Contents, Issues, Metadata and Pull requests read (GitHub sends an App only the events its permissions cover). It also has **Actions: write** and **Variables: read** (since ticket 1209), for the broker's tick keeper, which starts the heartbeat again on the control repository when the tick has stopped ([events.md](events.md#the-tick-keeper)). The manifest also lists the events `check_suite`, `issues`, `pull_request` and `release` (not `check_run` or `workflow_run` since 2026-12-03: one delivery per CI job and step, more than the relay's free plan answers; [events.md](events.md#the-events-app)), and its webhook **active** at the company's relay address, `github.events_hook` in the receiver's settings (`https://<relay>/in/<company>/github`). A company with no `events_hook` is refused (`409 no_events_hook`) before anything is issued. An App whose owner or permissions differ is not kept, as for the egress App.
- **The entries**, each `value`, create-only, under `fleet/generated/<company>/`: `github-events-app-id`, `github-events-app-key`, `github-events-webhook-secret` (GitHub's own secret from the conversion; when GitHub gives none, the receiver makes one and sets it on the App with `PATCH /app/hook/config` and the App's own JWT), `github-events-app-installation`, and the company's relay key `event-relay-key` (32 random bytes as hex) if there is none. None is ever said, logged or kept in the flow. A company that holds an events App already is told so, and the new App is not kept.
- **Where to install it:** the same repositories as the egress App, and the company's control repository too. The keeper mints its token for the control repository alone.
- **An App made before** (the company's broker holds its id and key, and GitHub knows it: `POST /v1/github/held` with `"kind": "events"` answers the App's permissions and its installation's). Nothing is made. Start answers one of three:
  - `update`, with `update_url`, the App's permissions page on GitHub, and `adds`, what it lacks (Actions write, Variables read). The owner sets the two there and saves. GitHub then asks once to approve the change on the installation: Review request, then Accept new permissions. When the App still sends `check_run` or `workflow_run` (the broker reads its `events` from GitHub's `GET /app`), the answer also has `drops`, and the owner unticks them on the same page; with nothing to add, `adds` is empty and no approval follows.
  - `review`, with `review_url`, the installation's page: the App has the permissions, but its installation hasn't accepted them yet.
  - `already`: it has everything, or it isn't installed, and the words say so.

  A broker from before `kind` refuses it, and then Start offers Create as before. An App made from the old manifest isn't kept as a new one: its permissions aren't the manifest's.
- **On the record:** "<who> made the GitHub App <name> for the lab's events".
- **The lab's side:** the relay's deploy job uploads the relay key and the webhook secret to the Worker; the broker reads the relay key (its pull token is derived from it) and the App's id and key (for GitHub's hourly replay of deliveries the relay did not take).

### The scheduled jobs' App

A fourth App per company, whose only job is to give the control repository's scheduled jobs a GitHub allowance of their own, apart from the fleet's App that the tick and the work runs spend ([schedules.md](schedules.md#the-scheduled-jobs-own-budget)): `bromigos connect github --company <company> --schedule [--check]`, the same two clicks (Create, then Install on the fleet's repositories: the start's `to_tick` lists them when the egress App's listing gives them). Start takes `"schedule": true` (at most one of `events`, `lab_pins` and `schedule`). Its permissions are exactly Actions, Issues and Pull requests: write and Checks, Commit statuses, Contents and Metadata: read; no webhook; private. Its entries, each `value`, create-only, under `fleet/generated/<company>/`: `github-schedule-app-id`, `github-schedule-app-key`, `github-schedule-app-installation`. An App the broker holds already (`POST /v1/github/held` with `"kind": "schedule"`) is never made again: installed, `already`; not installed, `install` with its install page; held but not usable, `409 schedule_app_unusable`. On the record: "<who> made the GitHub App <name> for the lab's scheduled jobs". The lab's side: the broker's chart reads the three entries as the files `BROKER_SCHEDULE_APP_DIR/<company>/` holds.

### The merge queue's App

A fifth App per company, for the merge queue that runs in the lab (lab-infra helm/merge-queue; [merge-queue.md](merge-queue.md)), so it pushes, merges and comments under an identity of its own instead of a person's sign-in: `bromigos connect github --company <company> --merge-queue [--check]`. It is the scheduled jobs' flow above with other names and permissions: both are rows of `APP_KINDS` in sessions/connect.py, so a third such App is one more row.
- **Start:** takes `"merge_queue": true` (at most one of `events`, `lab_pins`, `schedule` and `merge_queue`).
- **Permissions:** exactly Actions, Contents, Issues and Pull requests: write, and Checks, Commit statuses and Metadata: read. No Administration, no Workflows, no webhook; private.
- **Install it on:** the repositories the queue serves (its chart's `repos`).
- **Entries:** each `value`, create-only, under `fleet/generated/<company>/`: `github-merge-queue-app-id`, `-key` and `-installation`, which the queue's chart reads.
- **An App made before:** `POST /v1/github/held` with `"kind": "merge-queue"` answers from the files in `BROKER_MERGE_QUEUE_APP_DIR`. With none mounted, the answer is "not held", and a second App would then be refused at its first create-only write.
- **On the record:** "<who> made the GitHub App <name> for the lab's merge queue".

### Before a call: a reconnect card

Before a call the meeting agent needs its sign-ins working, and a revoked one should be named, with the command that fixes it, before the call starts rather than found broken in it. `scripts/agentlib/precall.py` (`handle`) is that failure handler, on its own: it takes the rows the broker already builds for this list (`connections.catalogue`) and calls `post` with one reconnect card for each revoked connection it can name a fix for. With every connection valid it posts nothing. It refreshes nothing, calls no service and is not the shift doctor.

- **Revoked** is the broker's own `needs_signin`: the service refused the credential since its last good use with a reason that means a person must sign in again (`consent_needed`, `invalid_grant`, `token_refused`, ...). `refused` for another reason, `expiring` and `not_connected` post nothing here.
- **Supported** are the connections with one command that fixes them: `google` (`bromigos connect google --company <b>`), `google.<name>` (the same with `--connection <name>`) and `claude_<n>` (`bromigos connect claude --rotate <n>`). Any other row posts nothing.
- **The card**: `{"kind": "reconnect", "business", "connection", "name", "reason", "command", "opening"}`, its `opening` the line VECTOR opens with, naming the connection: "Before we start: Google Workspace needs signing in again (consent_needed). Run `bromigos connect google --company example`." Names, a reason code and a command; never a value.
- **The tool**: the commands are given in the business's own command-line tool, whose name the caller passes as `cli` (here `bromigos`); the engine names no business's tool. A `cli` that is not one plain word gives no command, so no card.
- `needed` (optional) limits it to the connections the call needs; a row seen twice posts once; an error from `post` reaches the caller.

Not yet: renewing an expired sign-in by itself before the call, the route that runs this before each call, and the shift doctor's matching check are follow-ups of this ticket.

### Next

A Claude setup token, budgets and the other switches, and Disconnect, on the same receiver and both doors.
