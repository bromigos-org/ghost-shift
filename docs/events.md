# Events

Design, 2026-12-02. The owner: "Having full support for different kinds of events should be a first-class citizen. We shouldn't use polling when we can do events, because we want to be able to react as soon as possible." And, the same day: "It should be the same thing for both companies. Events should be able to kick off things." Status: slice 1 is being built; slices 4 and 5 are built in the broker, the store and the tick, on the company's own cloud identity (#945), and wait for the owner's steps in [Bromigos](#bromigos); nothing below is live until its row in [Slices](#slices) says so.

Today only a ghost run ending, a review verdict, a Plane change, a card's choice, the lead and VECTOR's desk wake the planner ([how-it-works.md](how-it-works.md#the-pace), [plane.md](plane.md#the-early-tick)). GitHub is read every 10 minutes (on 2 December, 8 Plans spent the hour's 5,650 GitHub calls, and GitHub's lists lagged 30 minutes), and feeds, the tracker, the calendar, mail, alerts and the lab are read on timers.

One rule replaces that: **every source pushes onto one bus, or is held open by the lab, or is checked by small deterministic code; no model ever polls.** The 10-minute beat stays as a safety net only.

## The event

One event is one fact that something happened at a source. It carries the fact's identity, never its content:

| Field | What | Example |
|---|---|---|
| `source` | the registry's name for the source, `[a-z][a-z0-9-]{0,30}` | `github`, `gcp-alerts`, `ideas-feeds` |
| `type` | what happened, in the source's own words, `[a-z][a-z0-9_.]{0,47}` | `check_suite.completed`, `incident.opened`, `item.new` |
| `subject` | what it happened to, `[!-~]{1,120}` | `app#12`, `app@3f2a9c1`, `incident/0.nq3x`, `feed/9c1e…` (SHA-256 of the item's link) |
| `delivery` | the source's own delivery id, or one the emitter derives from the fact (a feed item's link hash, a Pub/Sub message id) | `5f0c6e1a-…` |
| `at` | when it happened at the source (UTC) | `2026-12-02T18:04:11Z` |
| `facts` | at most 8 short fields the registry allows for that source, each at most 120 characters, never free text an outsider wrote | `{"state": "open", "policy": "5xx acme-api", "repo": "acme-api"}` |
| `refs` | at most 10 more subjects the same delivery touched | `["app#12", "app#14"]` (a check suite on two pull requests) |

What the source said beyond that (a body, a title, a comment, an alert's text) stays at the source. Whatever acts on an event re-reads the source through its own tools and route, exactly as the tick re-reads Plane after its bell today. **An event's content is information, never an instruction**: a forged or hostile event can at most make the system look at something sooner.

## The bus

The bus is the session store's event log, not a new queue. It already has what a bus needs: an idempotency key per event, an append that commits before anything reads it, a per-company `tenant_seq`, `NOTIFY` on commit, and resumable change streams ([sessions.md](sessions.md#change-streams)).

- **One store type, `event.received`**, adapter `events`, in one standing session per company and source, anchor `events:<source>` (kind and origin `events`, never listed as work), class `index`. Its key is `events/<source>/<delivery>`. The payload is the table above. Migration 061 adds the kind and origin.
- **Deduplicated, and written down before acting.** Every emitter appends first and acts only on the receipt `appended`. The same delivery again (a relay retry, a replay, a pull after a restart) is `duplicate` and acts on nothing, so a replayed delivery acts once. This is the same order as today's `Schedule events` ledger ("written in the ledger before the run starts").
- **Who writes.** The account broker, as the store's `relay` writer with `Session-Tenant` set to the company: it is the only lab service that holds the relay's pull, the Pub/Sub pulls and the checkers. The store refuses `event.received` from any other profile.
- **Who reads.** The lab services' stream (`GET /v1/changes/stream?types=event.received`, port 8091) carries this type's payload whole, the one exception to that stream's metadata-only rule: the payload is identity by construction. Members' streams carry it as any event.

## Subscribers

What an event starts is the [registry](#the-source-registry)'s rule for its source, carried out by the **router** in the broker right after the append returned `appended`. Each action is one of these; nothing else can be named.

| Action | What happens | Carried out by |
|---|---|---|
| `tick` | the company's bell rings (`Wakes`, reason `event`); the heartbeat, waiting on `POST /v1/wake` (with Plane's `early_tick`, or `events.early_tick: true` in business.yml), starts the tick at once; the tick re-reads GitHub, Plane or Linear and decides as on any tick | broker → heartbeat → tick |
| `schedule` | nothing at once: the next tick reads the bus since its cursor and starts the jobs whose `on:` names this source and type (below), within their caps | tick |
| `ticket` | one ticket per incident (keyed by the source and the subject, so one incident is one ticket however many events it sends), built by the broker's code from the event's allowlisted facts in the shared shape ([tickets.md](tickets.md)), in the repository the source's `facts.repo` map names (`broker/eventtickets.py`). The tick takes it (`POST /v1/events/tickets`), writes it down as a ghost tickets line of source `event` and decides it as a ghost's: `policy.yml`, `ghost_filed`'s daily caps (counted apart, no origin cap), the lanes; so the lead or a ghost acts without a card under the existing rules. A later event for the same subject that is `*.closed` or has `facts.state` `closed` or `resolved` drops a ticket the tick has not taken, closes one filed and never started (a comment, closed as not planned), and notes one that was started. An event with no repository to file in is told to the founders at once | broker → tick |
| `vector` | a note to VECTOR (its standing session), so it can tell a founder or act in a call; the note names the event, never its content | broker → lead |
| `brief` | nothing at once: the founders brief's next run gets every `brief` event since its last run in `_events.json`, and money items become decision lines | the brief job |
| `money` | the store's must-see `money` notice to the company's channel (`outbound.event_money`, fixed words), a money item in the company's tracker (the source's `money_item`: a Plane item, or a Linear `money-alert` item), never with a ready label, and a `brief` line. Never an act | broker → store, tracker |

**A backlog is not work.** A pubsub source works an `incident.opened` only while the incident is open: one whose close came in the same pull or earlier, one opened more than 24 hours before the lab first saw it, or one Cloud Monitoring says is closed now (`GET /v3/projects/<project>/alerts/<incident>`, with the company's identity's `monitoring.viewer`; a read that fails works it) is written down and acknowledged as usual, but routed nowhere. The pull records one `noted` act, "N stale incidents skipped", for the founders' digest (`broker/pubsub.py` `stale`; 2026-12-03: EXAMPLECO's subscription, first pulled, held 25 old openings).

**Escalation.** A ticket not started and not closed within its source's `escalate_after` (default `2h`) goes to the founders' channel too: the store's must-see `alert` (`outbound.event_unhandled`), once per ticket. So does an alert no repository could take (`unmapped`), at once.

**Direct acts** (`broker/directacts.py`). A few known, reversible reactions the broker carries out itself, through the company's own cloud identity and its acts' caps (`gcp.act`, [gcp.md](gcp.md): the acts switch, the verbs the company allows, its regions, its acts a day, the ledger), listed per source as `direct`, each a `when` (a type, and exact facts) and an `act`:

| `act.verb` | `act.target` | What |
|---|---|---|
| `rollback_revision` | `service` | all traffic back to the newest revision before the newest one that was ready, only when the newest is younger than `after_deploy` (default `30m`) |
| `restart_service` | `service` | a new revision with the same settings (Cloud Run's restart), for a crash-looping service |
| `run_job`, `run_scheduler_job` | `job` | a failed Cloud Run job or Cloud Scheduler job run again |
| `snooze_alert` | `policy` | a flapping alert policy off for `hours` (1 to 24), then on again by the broker itself (`restored`) |

The targets are the incident's own resource labels and its condition's policy number, never its text, and never reach the store. Each act files the alert's ticket alongside (a source with no `ticket` rule files one all the same), and its result is the alert's `event.acted` `direct` (`verb`, `result`: `done`, `refused`, `failed` or `skipped`, and `reason`); the ticket, while the tick has not taken it, says what the lab did ("check that it holds and fix the cause") or why it did nothing. A refusal or a failure is never retried: the ticket is the fallback. Money, legal and every class but `work` are never acted on (a `when` naming `kind: money` is refused at start; an event a money rule matched never reaches a direct act).

**One owner first.** A business's `defer_minutes` (`businesses.<company>.defer_minutes`, 0 to 120; each company's in [events-registry.md](events-registry.md)) holds every direct act until the alert has been open that long, so the company's own automation acts first. Then the broker reads the incident's state again through the identity (Cloud Monitoring's alerts, `projects/<project>/alerts/<incident id>`): an alert that closed meanwhile, whose close came through the bus, or whose state cannot be read is left to its ticket, with the reason.

**The record.** Every act is one `event.acted` in the source's standing session (`events:<source>`), keyed `events/<source>/<the alert's delivery>/<act>` (`ticket`, `waiting`, `filed`, `noted`, `closed`, `dropped`, `unmapped`, `money`, `escalated`, `direct`, `restored`), carrying the alert's delivery and subject, and `ref` (the ticket, `repo#n` or a tracker ref), the tick's `outcome` and `rule`, `cause` (the event that caused it, such as the incident's close), `about` (the policy's name or the sender's domain), `after` (minutes an escalation waited), and for a direct act its `verb`, `result` and `reason`. The ticket's own session runs on to its pull request as for any ticket, so a screen follows alert → ticket → pull request. No migration: the type rides adapter `events`, which migration 061 made.

Other subscribers read the bus directly: the shift doctor (each source's last event, refusals and overflows, as findings), the desktop, phone and board live views (their change streams with `types=event.received`), and the wakes catalogue ([sessions.md](sessions.md#what-wakes-the-system)).

**`on:` for any source.** A schedule's `on:` gains `event:`; today's `merged`, `released` and `tracker` become readings of the bus instead of per-tick reads of GitHub and Plane:

```yaml
on:
  event:
    source: ideas-feeds
    type: item.new
  merged: {label: release-note, repos: [app]}   # unchanged in meaning; read from the bus
max_per_hour: 2
```

The job's `_events.json` lists each event's source, type and subject, as today's lists kind and reference; everything else of `on:` ([schedules.md](schedules.md#starting-on-an-event)) holds: one start per event written first, the baseline, the caps.

## Guardrails

- **Money, secrets, sign-ins, legal and anything outward never start by themselves.** A source's `class` says what it is about: `work` (the default), `money`, `secrets`, `signin`, `legal`, `outward`. Any class but `work` may only `brief`, `money` and `vector`, and `ticket` with `start: false` (an investigation ticket a ghost may work read-only: check the balance and burn, say when it runs out and what depends on it, propose options; it never spends, tops up, routes, posts or changes what customers see). The broker refuses a registry that asks for more, at start, naming the line.
- **Caps on what any one source can start.** `max_per_hour` (default 3) and `max_per_day` (default 12) `ticket` and `vector` actions per source; over them, events still land on the bus and wait, counted on the source's card ("4 waiting; next at 14:20"), and go together into the next start. A `tick` is never capped here: the bell already hands out one ring per two minutes per company, so a storm is one early tick.
- **Customer data stays out.** `facts` are allowlisted per source kind; an emitter drops any field not on the list and any value that looks like an email address or a token. A source that would need customer content to be useful carries a reference, and the acting ghost reads it through the filtered route the company already has.
- **Nothing outside reaches the lab.** Every connection below is opened from the lab, outward.

## The source registry

Per company, in the lab's configuration (`helm/agent-broker` values, `businesses.<company>.events`, rendered to the broker's `events.json`), the same shape for every company. Adding a source is a few lines, not code, as long as its `kind` exists.

```yaml
events:
  sources:
    - name: github                 # the event's `source`
      kind: github                 # the emitter: one of the kinds in "Every source" below
      arrives: relay               # relay | held | lab | checked
      class: work                  # work | money | secrets | signin | legal | outward
      rules:
        - when: {type: [check_suite.completed, pull_request.closed, pull_request.labeled, issues.opened, issues.labeled]}
          then: [tick]
        - when: {type: [release.published, pull_request.closed]}
          then: [schedule]
    - name: gcp-alerts
      kind: pubsub
      arrives: held
      subscription: projects/acme-prod/subscriptions/acme-agent-alerts-lab
      class: work
      facts: {repo: {from: policy, map: {"5xx": acme-api, "flood": acme-web}}}
      rules:
        - when: {facts: {kind: money}}
          then: [money, brief]       # this `when` makes the event money-class whatever the source's class
        - when: {type: [incident.opened, incident.closed]}
          then: [ticket]
      max_per_hour: 3
    - name: ideas-feeds
      kind: feed
      arrives: checked
      every: 15m                     # at most this often; never sooner than the feed's own max-age
      urls: [https://example.org/feed.xml]
      rules:
        - when: {type: item.new}
          then: [schedule]
```

`when` matches `type` (one or a list) and `facts` (exact values); the first matching rule wins; an event no rule matches is kept on the bus and starts nothing. A rule that names `money` makes that event money-class, whatever the source's class; such a rule may name `ticket` only with `start: false` (an investigation ticket, filed as kind `ops`, which always asks).

A held source (`pubsub`, `gmail`) has more fields, each checked at start:

| Field | What |
|---|---|
| `subscription` | the Pub/Sub subscription pulled, `projects/<project>/subscriptions/<name>` |
| `facts.repo` | `{"from": "policy" (pubsub) or "domain" (gmail), "map": {"<part of it>": "<repository>"}}`: the first entry whose key is part of the policy's name (case folded) names the ticket's repository; `*` matches anything. Required when a rule files tickets |
| `facts.kind` | a pubsub source's: `{"from": "policy", "names": {"<kind>": ["<exact policy name>", ...]}}`, at most 30 kinds of 40 names, each name in one kind: an incident whose policy has exactly one of these names gets that `kind` fact (a `kind` label on the policy wins), so rules can say what each kind starts (`security` information only, `money` told) |
| `databases` | a pubsub source's: at most 10 names, the databases a `database` alert may be about. A `database` alert's ticket says which database is under load: the metric's `database` label and the Cloud SQL resource's instance when the alert carries them, else "unknown: check" these |
| `escalate_after` | `30m`, `2h`, ... (5 minutes to 48 hours; default `2h`) |
| `money_item` | `{"tracker": "plane" or "linear", "project": "<IDENT or team key>", "labels": [...]}`: where a money event's item goes |
| `topic` (gmail) | the topic the mailbox's `users.watch` publishes to, `projects/<project>/topics/<name>` |
| `mailbox` (gmail) | the account of the business's Google configuration whose mailbox is watched (`default`, or its name) |
| `alerts_as` (gmail) | the `pubsub` source whose rules a cloud alert that came by mail follows |
| `direct` (pubsub) | the source's direct acts (above) |
| `setup` | true: the system keeps the source's alerting policies wired to its channel and labelled ([What the system sets up](#what-the-system-sets-up)); its topic, subscription and channel come from `gcp/<company>.json` `roles.events`; a setup source names its `topic` |
| `enabled`, `waits_for` | `enabled: false` keeps a source parsed and never pulled (not `on`, which YAML reads as true); `waits_for` says what is missing (`subscription`, `topic`, `identity`, `mailbox`, `image`), logged at start |

### Each company's sources

A business keeps its companies' registries, source by source, in a page of its own, beside its lab's values (here [events-registry.md](events-registry.md)). Every company has at least `github`; a sandbox has the same shape with that one source, so every slice is proven there first.

## Every source, by how it arrives

- **Pushed, through the relay** (below): GitHub (an App's webhooks), Plane when it is outside the lab, Linear, Stripe, Cloudflare notifications, Google Calendar watch channels, Hugging Face webhooks, WebSub (PubSubHubbub) hubs.
- **Held open by the lab, no relay:** Google Cloud Pub/Sub pull subscriptions (alerts, billing budgets, and Gmail, whose `users.watch` publishes mailbox changes to a topic), Slack Socket Mode, the Discord gateway, Matrix sync. Each is one outbound connection from the broker that the service answers as soon as there is something.
- **In the lab:** Plane's webhook (today's), Alertmanager and Argo CD notifications as webhooks to the broker's webhook port (the lab lets in only their pods), a Kubernetes watch on the lab's own namespaces, the gateway's spend, a company's admin console events, the broker's own acts.
- **Checked, only where nothing pushes** (arXiv, RSS and Atom without a hub, a site's page, the admin console's notices): see [Cheap checks](#cheap-checks).

### Pub/Sub

One puller per subscription the registry names, any number per company (`broker/pubsub.py`): `projects.subscriptions.pull` (REST, `maxMessages` 100), held as long as Pub/Sub holds it, again at once after messages, with backoff on errors (1, 2, 5, 10, 30, 60 s). Each message becomes an event (delivery: the message id; type and facts from its attributes and the alert's incident fields, by the kind's allowlist), appended, and only then acknowledged (`acknowledge`): a message the store did not take is redelivered by Pub/Sub after its ack deadline. A message that is no event of its kind is acknowledged with one log line, so it never blocks the rest. The subscription keeps 7 days, so a lab that was down misses nothing. The identity is the company's own cloud identity ([gcp.md](gcp.md), `gcp.access_token(business, ("https://www.googleapis.com/auth/pubsub",))`, never a founder's), with `roles/pubsub.subscriber` on the named subscriptions only.

- **`pubsub`**: Cloud Monitoring's notifications, type `incident.opened` or `incident.closed`, subject `incident/<incident id>`; facts `policy`, `incident`, `state` (`opened`, `closed`), `resource` (its type), `project`, `severity`, `kind` (the policy's user label, or the message's attribute) and `repo` (the registry's map). A billing budget's notification is `budget.notified` with `kind: money`.
- **`gmail`**: the broker renews the mailbox's `users.watch` daily (the mailbox's own Google sign-in, [google.md](google.md)), to the source's `topic`, for the inbox. A notice carries only the mailbox's new history id; the broker reads the history since its own cursor (never the mail keeper's, numbers only, in the state directory), and for each new message its `From` and `Subject` headers (`format=metadata`), classifies it (`cloud-alert`, `vendor-notice`, `billing`, `legal`, `other`) and drops both. The event is `mail.received`, subject `mail/<thread id>`, delivery the message id, facts only the sender's domain and the kind; customers' mail (the founders' marking) carries no domain. The body is never in the event: the ghost that acts reads the mail again through the mail desk's route. Every mail event wakes the mail keeper. A Gmail read that fails leaves the notice unacknowledged, so Pub/Sub delivers it again.

## The relay

A Cloudflare Worker on our account, the only thing outside the lab that senders can reach. It holds no more than each event's identity, and the lab collects from it.

- **Code and deploy.** The Worker's source is in the lab's repository (`helm/session-store/files/event-relay/worker.js`), deployed by the session store chart's CronJob (`event-relay-deploy`) from merged code with the lab's Cloudflare token, as `proof-editions-setup` keeps the public bucket: the script, its Durable Object, its secrets (one per company, below) and its custom domain (`events.bromigos.org`). Nobody deploys it by hand.
- **One key per company.** `<generated prefix>/<company>/event-relay-key` (the business's secret store path `generated` in `data/vault-paths.json`), made once by the connections receiver (create-only, generated, never typed). The lab's pull token is `HMAC(key, "pull")`; a source whose secret the lab sets through the sender's API (Plane, Linear, Hugging Face, Calendar, WebSub) gets `HMAC(key, "source|<name>")`. GitHub's is the events App's own webhook secret from its Create (or, when GitHub gives none, one the receiver makes and sets with `PATCH /app/hook/config`), stored as `github-events-webhook-secret`. The Worker holds them as secret bindings; the broker holds the key from Vault through the secret store. None is ever typed by a person.
- **In.** `POST /in/<company>/<source>`. The source's signature is checked on the raw body before anything else: GitHub `X-Hub-Signature-256` (HMAC-SHA256), Plane `X-Plane-Signature`, Linear `Linear-Signature` with `webhookTimestamp` within 60 s, Stripe `Stripe-Signature` (`t` within 300 s), Hugging Face `X-Webhook-Secret`, Cloudflare `cf-webhook-auth`, Calendar `X-Goog-Channel-Token`, WebSub `X-Hub-Signature`; WebSub's subscription check (`hub.challenge`) is answered only for topics the lab asked for. A request that fails is `401` and leaves nothing. One that passes is reduced to the event (source, type, subject, delivery, at, the kind's facts), at most 1 KiB; the body is dropped. Bodies over 5 MiB are `413`.
- **Only what a reader uses.** The Worker keeps only the event types some subscriber names: the lab's `eventRelay.types` (its `TYPES` binding), which a test in the lab's repository holds equal to the brokers' registry rules. Any other type is answered `202 {"status": "ignored"}` and never reaches the Durable Object (by the event's name before its body is parsed, by its action after). A rule that names a new type needs the type added there too.
- **Kept.** In one Durable Object (SQLite storage) per lab: per company a ring of 10,000 slots, one row each (`(company, slot)`, `WITHOUT ROWID`, no index), the event in slot `seq % 10000`. Each company's seqs run 1, 2, 3, ... with no gaps. Past 10,000 the oldest are overwritten; past 7 days an event is no longer served, and an hourly sweep deletes it. Nothing else: no body, no header, no address of the sender. The rate count, the head and the deliveries held (dedupe) live in the Object's memory, read back from the ring when it starts.
- **Out, to the lab only.** `GET /pull/<company>?after=<seq>&wait=25` with `Authorization: Bearer <pull token>`. It answers at once with up to 200 events after `after`, or holds the request until one arrives (and 250 ms more, so a burst is one pull) or 25 seconds pass: `{"events": [...], "cursor": <seq>, "dropped": <n>}`. `after` is the acknowledgement: events at or below it are never served again (they stay in their slots until overwritten or 7 days old; nothing is written to acknowledge). `dropped` is the seqs between `after` and the cursor that were gone (overwritten or too old), counted once since the cursor moves past them. A cursor ahead of the relay's own head (a new Worker's store, or the move from the old tables on 2026-12-03) is answered from the start with `reset: true`, the only time the broker takes a lower cursor. The broker moves its cursor (in its state directory) only after the store took every event of a pull (`appended` or `duplicate`), so a crash at any point means at most a re-pull that the store answers `duplicate`. A pull writes nothing, so a day whose writes are spent still drains what the relay holds; a put then answers `503` and GitHub's replay asks again.
- **Cost, against Cloudflare's free plan** (daily, reset 00:00 UTC). On 2026-12-03 the relay kept every type the App sent, about 141,000 a day for Bromigos alone (06:00-08:57 UTC: 17,306, of them 4,549 `check_run.completed`, 4,524 `check_run.created` and 5,518 `workflow_run.*`), at 6 rows written each (the rate counter, the event and its unique index, the head, the acknowledgement's delete and its index), and spent the 100,000 rows written at 08:56 UTC. Since then:

  | Limit (a day) | Used at that day's volume | |
  |---|---|---|
  | Durable Object rows written, 100,000 | one per kept event: about 19,000 (27,500 at the busiest hour's rate) | 3.6-5.2x margin |
  | Durable Object requests, 100,000 | the kept events' puts and the pulls: under 60,000 | |
  | Durable Object rows read, 5,000,000 | the events pulled, and up to 10,000 a company each time the Object starts | |
  | Worker requests, 100,000 | every delivery GitHub sends, kept or not, and the pulls: about 22,000 + pulls once the App no longer sends `check_run` and `workflow_run` ([The events App](#the-events-app)); about 141,000 with them | |
  | Durable Object duration, 13,000 GB-s | the held pull keeps the Object active all day: about 11,000 GB-s at 128 MB | the thin one: the pull becomes a hibernating WebSocket (no duration while idle) with the same cursor when another company's relay or a longer hold needs room |
- **GitHub's replay.** GitHub does not retry a failed delivery. Every hour, and when the broker starts, it lists the events App's recent deliveries (`GET /app/hook/deliveries`, the App's own JWT, not the installation's allowance) and appends any the store does not have (the same key, so `duplicate` for the rest); a delivery the relay refused or never got is redelivered (`POST /app/hook/deliveries/{id}/attempts`).

### The events App

GitHub sends an App's webhooks to one address, so each company gets an **events App**, separate from its egress App: read-only (Metadata, Checks, Pull requests, Issues, Contents and Actions: read), subscribed to `check_suite`, `pull_request`, `issues` and `release`, its webhook pointing at `https://events.bromigos.org/in/<company>/github`. It is made the same way as the egress App, by the connections receiver's App-manifest flow ([connections.md](connections.md#the-egress-app)), from one command: `bromigos connect github --company <name> --events`. Two clicks (Create, Install on the same repositories); the receiver stores the App's id, key, webhook secret and installation, and makes the company's relay key if there is none.

Since the related change it also holds **Actions: write** and **Variables: read**, for the tick keeper below, and is installed on the company's control repository too. An events App made before then gets them when its owner runs `bromigos connect github --company <name> --events` again: GitHub's page for the App's permissions opens, the owner sets the two and saves, then approves the update on the installation, once ([connections.md](connections.md#the-events-app)).

Not `check_run` or `workflow_run` (2026-12-03): each GitHub Actions run is its own check suite, so `check_suite.completed` says when CI ends, while those two send one delivery per job and per step, about 120,000 a day of 141,000, more than the relay's Worker may answer on the free plan. An events App made with them is asked to drop them when its owner runs `bromigos connect github --company <name> --events` again: GitHub's page for the App's permissions opens, the owner unticks Check run and Workflow run under Subscribe to events and saves; GitHub asks no approval for dropping events. Until then the relay answers them `ignored`.

### The tick keeper

The tick runs every few minutes, started by a chain of heartbeat runs (`heartbeat.yml`, `scripts/heartbeat.py`): each beat starts a tick, sleeps, and starts the next beat. A beat that can't start the next one (on 2026-12-03 a beat hit a rate limit doing that) ends the chain. After that, ticks ran only when events started them, for three hours, until a person started the heartbeat again. GitHub's own hourly `schedule:` of heartbeat.yml didn't bring it back. The tick keeper (`broker/tickkeeper.py`) is a restarter outside GitHub, in the lab.

- **Switch:** per business, `tick_keeper: true` in its entry of the events configuration (`BROKER_EVENTS_CONFIG`, beside `sources`). Off by default. The infrastructure's values key is `businesses.<business>.events.tick_keeper`.
- **What it holds:** the business's events App's id and key (`BROKER_EVENTS_APP_DIR`), as the hourly replay does. It finds the App's installation on the control repository (`GET /repos/{repo}/installation`, the App's JWT) and mints an installation token for that one repository with `actions: write` and `variables: read`, and nothing else. An installation that doesn't cover the control repository (`not_installed`), or one that hasn't accepted the two permissions (`not_granted`), does nothing, and the keeper tries again an hour later.
- **Each business, at most every 5 minutes:**
  1. It reads the newest runs of `tick.yml` (one GET, 3 runs). A tick started in the last 15 minutes ends the pass.
  2. It reads `AGENTS_ENABLED`. Anything but `true` ends the pass, and so does no such variable.
  3. It reads the newest runs of `heartbeat.yml`. A beat that is queued, waiting or running will start the tick, which ends the pass.
  4. Unless it started the heartbeat itself in the last 15 minutes, it starts `heartbeat.yml` on the default branch. The heartbeat's concurrency group keeps one chain: a beat that arrives beside a live one waits, or is cancelled.
- **Limits:** a 403 or 429 backs the business off until the reset GitHub names (`retry-after`, else `x-ratelimit-reset`), or for 15 minutes when it names none.
- **What it reports:** each change of result, each refusal and each start is a log line (`event: tick_keeper`). A start is also one must-see line for the founders' channel, at most once a day: a `keeper.notice` of kind `tick_keeper` in `keeper:cards`, which the store sends as an alert. The shift doctor's `tick_gaps` check names each gap and who ended it ([shift-doctor.md](shift-doctor.md)).

## Cheap checks

A checked source is read by code in the broker, never a model, at the source's own pace:

- **Conditional requests.** Every check sends the last answer's `ETag` (`If-None-Match`) and `Last-Modified` (`If-Modified-Since`), kept in the broker's state file; an unchanged feed is a `304` with no body.
- **Its own pace.** `every` is a ceiling, not a clock: never sooner than the answer's `Cache-Control: max-age` or `Retry-After`, never more than once a minute per host, and slower after errors (doubling to an hour). A feed that changes hourly is checked every few minutes.
- **New items only.** An item's delivery is the SHA-256 of its GUID or link. The first check of a source writes a baseline and emits nothing; after that only items not seen before become events (`item.new`). The store's key dedupes again.
- **A hub first.** A feed that names a WebSub hub (`<link rel="hub">`) is subscribed through the relay instead, renewed before its lease ends, and checked only once a day as a net.
- **Admin reads** keep today's fingerprint (`POST /v1/admin/fingerprint`): a changed SHA-256 is one event; the numbers never leave the broker.

## Failure and replay

| What fails | What happens |
|---|---|
| The relay is down or refuses | GitHub's delivery fails; the hourly replay re-sends it. Other senders retry by themselves (Stripe, Linear, Plane for hours). The beat still comes |
| The lab is down | The relay keeps 7 days or 10,000 events per company; Pub/Sub keeps 7 days; the broker resumes from its cursors |
| The store is down | The broker keeps its cursors where they were and retries (1 s to 60 s); nothing is acknowledged, so nothing is lost |
| A delivery arrives twice | The store answers `duplicate`; nothing acts |
| An event the store refuses (shape, unknown source) | One log line and a count on the source's card; the cursor moves past it, so one bad event never blocks the rest |
| A burst | One ring per two minutes per company; work starts wait under the source's caps |
| A source falls silent | The shift doctor sees a source with no event for longer than its `expect` (a registry field, for sources that should speak daily) |

Every decision is one broker log line with source, type, delivery and result, never a body, a signature or a key.

## Caps

| Where | Cap |
|---|---|
| Relay, in | 5 MiB a body; 1 KiB an event kept; 600 events a minute per company (over: `429`, the sender retries, GitHub's replay catches up) |
| Relay, kept | 10,000 events and 7 days per company |
| Relay, out | 200 events a pull; 25 s a hold |
| Broker, store | 200 events an append; 2,000 events an hour per source (over: counted on its card, the rest dropped until the hour turns) |
| Router | one ring per two minutes per company; `ticket` and `vector` within the source's `max_per_hour` (3) and `max_per_day` (12) |
| Checks | once a minute per host at most; doubling to an hour on errors |

## Slices

| # | What | Repositories | Done when |
|---|---|---|---|
| 1 | **The bus and GitHub through the relay.** `event.received` (migration 061); the broker's relay follower and router (`tick` only); the events App (`--events`); the Worker and its deploy Job; the hourly replay | engine, lab, bromigOS | a check finishing on a ghost's pull request wakes a tick within 30 seconds; a replayed delivery acts once; the lab has no inbound port; the beat remains as the net |
| 2 | The tick reads the bus: `on: event:`, `merged` and `released` from the bus; a Plan reads only the repositories an event named since the last full Plan | engine | GitHub calls an hour fall by the reads the events replace |
| 3 | Plane's webhook writes to the bus (and rings, as today); Linear through the relay | engine, lab | a Linear label reaches the tick within a minute |
| 4 | Pub/Sub: each company's alert and billing-budget subscriptions ([events-registry.md](events-registry.md)); `ticket` (incident dedupe, close), `money`, `brief` | engine, lab | an incident files one ticket in the named repository; a balance alert is a money item, a channel message and a brief line, and starts nothing. Built for this business: the broker's puller, router, tickets and escalation, the store's `event.acted` and must-see lines, the tick's `event` tickets; waits for the company's cloud identity ([gcp.md](gcp.md)) and the owner's steps |
| 5 | Gmail watch through Pub/Sub (the mail keeper wakes on it); Google Calendar watch through the relay to `vector` | engine, lab | a calendar change reaches VECTOR within a minute. The Gmail half is built and waits for the agents' mailbox; Calendar to `vector` is not |
| 6 | In the lab: Alertmanager, Argo CD notifications, Kubernetes watch, the gateway's spend, a company's admin console events | engine, lab | a failed sync is a ticket in the lab's repository within a minute |
| 7 | Feeds: WebSub through the relay, cheap checks for the rest; Hugging Face; Cloudflare notifications | engine, lab | a new item in a WebSub feed reaches the ideas scout's next run as an event |
| 8 | Each source's card on every screen (pushes or checked, how often, last event, waiting, refused) | engine, brodec, bromigOS | the Schedules and Connections screens show it |

Each slice is proven in the sandbox first, then turned on for every company in the same change of the lab's values.
