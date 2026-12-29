# A business's own tools: reading, making, and the budget

**Where do I see what each business has connected?** Under Connections on every surface ([connections.md](connections.md)).

**Where do I add and configure the MCPs?** In one place: the account broker's admin configuration, under your business's name. Everything the ghosts and scheduled jobs may read from your systems, everything they may make through your product, what that may cost and the switches that stop it are there, in the lab's repository, changed by a pull request like every other setting. Nothing about it lives in a prompt, a schedule's text or a model's memory.

A founder who wants the short version, four decisions and one secret: [acts-founders.md](acts-founders.md).

It works for any business whose product answers over MCP (the Model Context Protocol, streamable HTTP) or over the HTTP endpoints its command-line tool calls, and for a business's Google Workspace ([below](#google-workspace)). The engine names no business: what follows uses made-up names.

| You want | Where |
| --- | --- |
| jobs to read your admin numbers | `queries` ([admin.md](admin.md)) |
| jobs to propose a rule or a draft for a person to approve | `propose` ([admin.md](admin.md#proposing)) |
| jobs and ghosts to make things through your product, under a budget | `acts`, `budgets`, the switches (this page) |
| jobs and ghosts to read your calendar, documents and calls' notes, and write documents and events | Google Workspace ([below](#google-workspace)); its acts are listed in the same `acts` |
| to stop everything the agents make, now | the stop file ([The switches](#the-switches)) |

## The three steps

**1. Make the connection in your own system, and put its secret in the secret store.**

In your product or admin system, make a service connection for the agents: an OAuth client (client credentials) with only the scopes it needs, or, where your product signs in with a token (a command-line tool's token, a dedicated account for the agents), a token of that account. Prefer a **dedicated account with a prepaid balance**: the product's own wallet is then a second hard cap the broker cannot pass even if it were wrong.

Put it in the lab's secret store where the broker reads it: `BROKER_ADMIN_DIR/<business>@<connection>/client_id` and `client_secret`, or `token` (the lab: `admin.connections` in the broker instance's values, one Vault entry each).

- *It allows:* the broker, and only the broker, to log in as that connection. It reads the files on every call, so a rotated secret counts at once.
- *It does not allow:* any model, run or job to see the secret. No scheduled job and no ghost ever holds it, and the broker never logs it. A connection that reads (your admin numbers) and a connection that makes things are **different connections**: an act may never use the reading client, but for a free read marked `read_only` that takes one patterned key (below).

**2. List the queries and the acts in the broker's configuration for your business.**

Queries are the reads (`queries`, [admin.md](admin.md)). Acts are the things the agents may make. Each act names one tool, the fields a job may set with their limits, what the answer may hold and how its cost is known; the business sets a budget per connection, and two switches. The full shape is below.

- *It allows:* exactly the acts listed, with exactly the fields listed, within the limits listed, while the switches are on and the budget has room.
- *It does not allow:* any other tool, any field not listed, any value outside its limits, any free-form passthrough, any act on the reading client but such a read, any act once the budget is spent, or anything at all while the stop file is there. The configuration is parsed strictly: an unknown key, a tool that looks outward but is not marked so, an answer link that may point anywhere, or a cost that cannot be known stops the broker from starting.

**3. Name the tool where it is used.**

- A **scheduled job** lists `admin-create` beside `admin-read` in its `tools`, and `may_create: N` (1 to 8 acts a run; [More than three acts a run](#more-than-three-acts-a-run)). It reads the acts it may use and what is left of each budget in `_admin.json`, and asks in a fenced block; the tick sends; the broker decides ([Who may use it](#who-may-use-it)).
- A **ghost's work** may make things only when a person in `allowed_actors` put the label `agent-may-create` on its ticket. The ghost then has two more tools, `acts` and `create`.

- *It allows:* that job, or that ghost's run, to ask for the listed acts.
- *It does not allow:* a job or a ghost to allow itself. A label the bot put on, a schedule a ghost drafted with `admin-create` in it, a model saying "the founders said so": none of it counts. `admin-create` is never allowed in a public job.

## An act

```json
{"name": "make_video", "tool": "generate_video", "connection": "studio",
 "fields": {"prompt": {"type": "string", "max": 600, "required": true},
            "aspect": {"type": "string", "values": ["9:16", "16:9", "1:1"]},
            "seconds": {"type": "integer", "max": 30}},
 "fixed": {"quality": "standard"},
 "answer": {"keys": ["credits_used"], "dimensions": {"state": ["queued", "done"]},
            "types": {"asset_id": {"type": "id"}, "asset_url": {"type": "url", "hosts": ["studio.example"]}}},
 "result": {"id": "asset_id", "link": "asset_url", "status": "state"},
 "cost": {"from_answer": "credits_used", "reserve": 60}}
```

| Key | What |
| --- | --- |
| `name` | the act's own short name; what a job asks for and what the ledger records. The tool's real name never reaches a model |
| `tool` | the MCP tool it calls (or, with `via: http`, a name for the log) |
| `connection` | one of the business's `connections` (never the reading client, but for a read marked `read_only` below) |
| `read_only` | `true`: the act only reads. With no `connection`, such a read runs on the business's **reading client** (the base one its queries use), when it is all of: free (`per_call: 0`, no other cost), never outward, attached to nothing, requiring nothing, over MCP, and taking one required `string` key with a `pattern` (a lifecycle email preview, `^[a-z][a-z0-9_]{2,62}$`). The configuration fails to load if one is missing. No connection switch holds it (the acts switch does); the catalog names its connection `reading`. Its name is never taken as a sign that it goes outward (a `get_lifecycle_email_preview` names an email and sends none): it only reads. Marked on a connection's act, it must still be free and inside |
| `approval` | `"each"`: every call needs a person's one-time yes for exactly that request ([A person's yes for each act](#a-persons-yes-for-each-act)). Never on a read or a Google act |
| `verb` | what the act does to the product, when its names do not say it: one of `read`, `create`, `update`, `label`, `archive`, `send`, `delete` ([Grants per verb](#grants-per-verb)) |
| `via`, `path` | `mcp` (the default) or `http`: a JSON POST to `path` on the connection's `api_url`, the endpoint the product's command-line tool calls |
| `fields` | what a job may set: per field `type` (`string`, `integer`, `boolean`, `string_list`, `id` with an optional `prefix`, `url` with `hosts`, `time`, `base64`), `pattern` (a `string`'s whole shape, one regular expression from `^` to `$` of at most 200 characters: lifecycle keys like `^[a-z][a-z0-9_]{2,62}$`; a value of another shape is refused before anything is called), `max` (characters, or the largest number: 1 to 2,000; a `string` field of an act 1 to 32,000, see [Large fields](#large-fields)), `min` (a `string`'s fewest characters, 1 to its `max`), `values` (allowed values), `max_items`, `required`, and for `time` and `base64` the keys in [Times and files](#times-and-files). Anything else is refused, and the reason names the field, never the value |
| `fixed` | arguments the configuration sets and a job cannot |
| `answer` | what the answer may hold, the same strict shape as a read ([admin.md](admin.md#the-shape)): `keys`, `dimensions`, `types` (`id`, `url` with `hosts`, `own_text`, `drop`, `json_text` for the business's own document). An answer with anything else is refused whole |
| `result` | which answer fields are the made thing's `id` (required, of type `id`; a read that costs nothing, is never outward and takes one id, its one required field of type id, or a `string` with a `pattern`, may leave it out when its answer names none, such as `check_article` and `list_revisions`: its id is then the one it was asked for), `link` (of type `url`, on the business's own `hosts`) and `status` (a dimension). Each is a field of the answer or a dotted path into it, the way `cost.from_answer` is (`"id": "asset.id"`, up to four parts): every part must be in the answer's `keys` or `types`, and the last one must have the right type. Only these and the cost leave the broker |
| `cost` | how the cost is known (below) |
| `outward` | `true` for an act that goes outward (below) |
| `undoes` | for an outward act that takes back another: `{"act": "publish", "id": "id", "hours": 12, "from": "goLiveAt"}`. `id` is this act's field with the made thing's id; the `hours` (1 to 72) run from when the other act was made or, with `from`, from the time it set, when later. Inside them the same job (any run of it; a ghost's own run) takes back its own with no yes. Anything older, another job's, or that a person made in the product is asked every time. The broker tells from its own ledger, so it knows only what was made through it |
| `about` | what the act does, in plain words for the founders, one line of at most 160 characters ("Publish a finished article on the website"): on the card that asks for a yes and on the list of those that last. Without it, its name and connection |
| `attaches_to` | for an act that only attaches something to a draft (`upload_media` onto a draft post): the field naming that draft, a required field of type `id` whose name says draft (`draft_id`). The act is then inside the business whatever its name looks like, and may never also be `outward` (below) |
| `method` | `via: http` only: `POST` (the default) or `GET`. A GET sends no body: its one field is the id in its path |
| `path` with `{field}` | `via: http`: the path may name one field, a required field of type `id`, whose value fills it (`/v1/jobs/{job_id}`) and leaves the body |
| `idempotency_header` | `via: http`: the header in which the broker sends the act's key, hashed with the business (`Idempotency-Key`), so a product that honours it never charges a retry twice |
| `no_charge_statuses` | `via: http`: the 4xx statuses the product documents as refused before any charge (never 401). Such an answer releases the hold: nothing is counted, and the reason names the status and the product's own error code |
| `no_charge_errors` | `via: mcp`: the product's own error codes (an `isError` answer's `error`, below) it documents as refused before any charge, at most 24, each `a-z` and `_`, 1 to 64 characters (`["rate_limited", "invalid"]`; a content system's publish might list `service_lead_time`, `service_weekly_cap`, `service_daily_cap`, `not_ready`, `not_owner`, `forbidden`, `forbidden_for_service`, `invalid`, `wrong_state`, `unavailable`, `not_found`, `needs_fixes`). Such an answer releases the hold: nothing is counted, and the reason is `tool_error:<code>`. Refused when the configuration loads on an `http` act, or for a code of another shape |
| `requires` | what this run must have read first, for the same id: [Read first](#read-first-requires) |
| `via: review`, `via: carry`, `via: judge` | the broker's own review of a document ([The broker's own review](#the-brokers-own-review)), a studio's file handed on by an address that never leaves the broker ([A carried file](#a-carried-file)), and the broker's own judge of two clips ([The broker's own clip judge](#the-brokers-own-clip-judge)) |

**A product's own error.** An MCP tool that refuses answers `isError: true`. Its code is the answer's `error` (its `structuredContent`, else its one text content as JSON): an answer like `{error: "refused", ...detail, message}` puts the detail's own `error` after the spread, so the code that stands is `invalid`, `forbidden_for_service`, `rate_limited` or `not_found`. The broker carries it into the reason, `tool_error:<code>`, for acts, reads and proposals alike, logs it, and returns it to the job or the ghost; never the product's message. A code that is not `a-z` and `_`, 1 to 64 characters (the "Something went wrong" sentence, a number), or no code at all, is just `tool_error`. An act's tool error is counted at what was held unless its code is in `no_charge_errors`.

### Large fields

An act's `string` field may declare a `max` up to **32,000** characters (any other field, and a proposal's, up to 2,000): a whole draft's text, such as a `doc` on `create_draft` and `update_draft`. Every path the value travels carries it whole, never cut:

- **A schedule's acts** go through GitHub, which takes at most 65,536 characters in an issue body or a comment. The file job writes a run's acts into the digest as JSON with every character escaped to ASCII (an article's quotes add about a tenth), at most **48,000** characters for the run. An act that would pass that, with the acts before it, is not asked, and the digest's notes say which act and its largest field (never the value). The digest's own text runs on in comments to leave the acts room ([schedules.md](schedules.md#a-digest-past-githubs-size)), and says so; if the rest of the footer would leave it less than 2,000 characters, the run's acts are not asked and a note says why. Each act's line in the `Acts <yyyy-mm>` ledger is smaller still. So a 32,000-character draft of ordinary text fits; one whose escaping more than doubles it (mostly characters outside ASCII) is refused plainly, before anything is sent.
- **The tick's request** (`POST /v1/admin/act`) and **a ghost's** (`POST /v1/session/act`) take bodies of about 400 KB: one 32,000-character field in any JSON escaping, beside the rest.
- **The broker** holds every field to the act's own `max` and refuses a longer value by the field's name.

### Times and files

- **`time`**: an ISO 8601 moment with its offset or `Z` (`2026-12-03T18:00:00Z`, `2026-12-03T10:00:00-08:00`, seconds and fractions optional). A time without its offset is refused: it would mean a different moment in each time zone. `min_ahead_hours` (0 to 720, default 0) is how far ahead it must be at least, against the broker's clock at the moment of the act: `at: must be at least 12 hours ahead` (with 0, `must not be in the past`). `max_ahead_days` (1 to 365) is how far ahead it may be at most. A proposal's fields take `time` too.
- **`base64`**: a file, with `max_bytes` (1 to 26,214,400, required), the most bytes it may hold once decoded. It takes standard base64 with its padding, or base64url (`-` and `_`, padding optional), never the two mixed and never with spaces or line breaks; either one may come after a `data:<type>;base64,` prefix. With `values` (media types, `["image/png", "image/webp"]`) the prefix is required and its type must be one of them. A refusal says `file: not base64 of at most N bytes` (and the types). Acts only, never a proposal. The broker sends the value on unchanged.
- **How large a file can come.** Base64 is 4 characters for every 3 bytes. A ghost's act (`POST /v1/session/act`) takes, beside its usual 400 KB, room for the largest `max_bytes` any business's configuration lists, as base64, and nothing more when no business has a file field: a 6 MB `max_bytes` lets a body of about 8.4 MB through, on the grant listener's few heavy slots. The tick's request (`POST /v1/admin/act`) stays at about 400 KB: a schedule's acts travel through GitHub comments of 65,536 characters, so a file never comes that way.

An argument may be `"@1.link"` or `"@1.id"` (up to `@8`): what that act of the same request made, counted from 1; an act may use only one asked before it. A schedule asks for a video, then for its draft in the business's marketing calendar with the video's link, in one run.

### More than three acts a run

A person may let one job ask for up to **8** acts a run, by writing `may_create: 8` (or any number from 1 to 8) in that job's schedule file. One launch can then update a guide's draft, make a demo picture and draft three posts in one run, and later acts can use what earlier ones made (`@1` to `@8`). Nothing else changes:

- The tick sends a run's acts together, in one request, at most 8 a tick (one whole run at least; a second run that does not fit waits for the next tick).
- The broker refuses a request of more than 8 acts.
- Every act is still checked field by field, keyed once, and held to the budgets. The founders' `amount`, `per_act` and `per_run` cap what a run spends whatever `may_create` says. A business that lets a job ask for many acts should set `per_run` on each connection the job uses.
- A ghost's run still asks for at most 3 (`create_acts`).

**Why this, and not a follow-on job.** The other design was a job that names a next job, which starts after it and gets what it made. That would be a new way for one job to start another, outside the clock, with the first run's results carried as the second run's input across two digests and two ticks. One number in a reviewed file is smaller. A person sets it and can see it, the budgets already cap the spending, and the run's acts stay in the one request where `@n` already works. If a run ever needs to wait for something slow (a render), splitting it into two jobs at different times still works as before.

### Cost

| `cost` key | What |
| --- | --- |
| `per_call` | a fixed cost per call; `0` for an act that costs nothing. With no other cost (`from_answer`, `reserve`, `estimate`) such an act needs no budget for its connection ([The budget](#the-budget)) |
| `from_answer` | the answer's field that reports what the call cost (a dotted path, `usage.credits`; every part must be in the answer's `keys`) |
| `reserve` | what is held before a call whose cost the answer reports |
| `estimate` | a live estimate (or an exact quote) asked first, with the same fields: `tool` (or `path`), fixed `arguments` (for example the command-line tool's `--cost-only`), its `cost_field`, and with `via: http` optionally `wrap`: the field the act's body goes under in the quote's body (`{"kind": "video", "video": {...}}`), so the quote prices exactly the body that is then sent, and optionally `carry` (below). A request the quote refuses is refused before anything is held, as `no_estimate:http_<status>:<code>` (an MCP quote's tool error: `no_estimate:tool_error:<code>`), the code from the answer's `error.code` or `code`, `a-z`, digits and `_`, never its message |
| `tolerance_pct` | how far a reported cost may pass the estimate (default 10) |
| `settled_by` | `{"act": "job_status", "statuses": ["succeeded", "failed", "canceled"]}`: for a product that accepts a job before it knows its cost (an answer with no cost, `cost_not_reported`, counted at what was held). The broker calls the named act (the business's own status read: the same connection, free, with a `result.status`) for that job's id by itself, some minutes after the submit (below); a job may call it too. When it answers one of these statuses, the job's cost from `from_answer` in that answer settles it again: a refund lowers the count (a failed job's to 0), a cost above what was held is counted in full and holds the act, as at a call. Once per job, as its own line in the ledger (`resettle`, naming the reservation). A job that never reports keeps what was held |

**The broker reads a job's status by itself.** Nothing else calls the status act, so a job counted at what was held (`cost_not_reported`, an act with `settled_by`) is read once by the broker, every pass of its reporter loop (every 2 minutes, before it sends the totals to the session store):
- **When:** the first read 5 minutes after the submit. Another only when the last read did not see the job finished (still `queued` or `running`, or the read itself failed), 10 minutes after it; at most 4 reads, and none an hour after the submit. After that the job keeps what was held, and a job's own status call can still settle it.
- **How many:** at most 10 reads a pass across businesses, the oldest jobs first, and no read started once the pass has run a minute; the rest wait for the next pass. Never a job already settled (its `resettle` line, from the broker's read or a job's own).
- **How:** the status act itself, exactly as a job would call it: its field (the path's `{job_id}`, or its one required id field), its checks, its answer's shape and its own cost (free). In the ledger it is an ordinary call of that act, keyed `settle/<reservation>/<n>` (the n-th read of that reservation's job) with `who` `settle/<reservation>`: its `reserve`, `call` and `settle` lines, then the `resettle` line when it settles. Which jobs still need a read comes from the ledger (made, `cost_not_reported`, not yet resettled, and the reads already keyed), so a restart picks up where it was.
- **What stops it:** acts off (`acts_switch`), the connection's switch off, the founders' stop, or no ledger. Then nothing is read and nothing is written: a status read is free, but it still reaches the product with the business's credentials, and the stop stops everything. The job keeps what was held, which counts more, never less.
- **The log:** one `settle_read` line per business with a job due: `due`, `result` (`read`, `skipped` with the reason per count, or `deferred` to the next pass), and per read the act, the reservation, the read's number, its result, the job's status and, when it settled, `settled` (`cost`, `was`, and `held` when it held the act). Never the job's id; the ledger has it.

Before a call the broker holds the most it can cost: the highest of `per_call`, `reserve` and the estimate. After it, it counts the highest of `per_call` and what the tool reported. An estimate is an estimate, not a reservation: when the reported cost passes what was held, or passes the estimate by more than the tolerance, the cost is still counted in full (the ledger tells the truth) and that act is **held** for the rest of the period. A tool that reports no cost when it should is counted at what was held.

**A call whose outcome is unknown is counted at what was held, never at 0.** A timeout, a dropped connection, a crash: any failure after the request may have left. The broker cannot tell whether the product made and charged the job, so it counts the whole hold (the quote, or the reserve) against the budget at once, as `unknown` (the act's answer says `outcome_unknown:<what happened>`). Only a request that certainly never left (the name did not resolve, or nothing listened) is released.

It changes only on proof. When the same key is asked again, and the act sends the product its key (`idempotency_header`), the broker sends the call again with that key: a product that honours the key answers the job it already has and charges nothing more. The same body when the broker still has it in memory (the quote's token, never written down), else after a fresh quote.
- The product answers a job: what it reports counts, instead of the hold (`replayed`; a job that reports no cost stays at the hold).
- The product answers, in the act's shape, that nothing was charged (a cost of 0): the hold is released (`released`, `replay_no_charge`), and the key is free again.
- Anything else proves nothing and it stays counted: an answer the product documents as refused before any charge says only that the replay cost nothing (the price may have moved, or the body differs from the first one), and a second timeout is the same unknown.

An act without an `idempotency_header` is never replayed: its unknown stays counted until a person checks the product's own bill. Each of these steps is a line in the ledger, so a restart in between keeps what was last proved.

**Holding the product to its quote (`carry`).** Some products quote a job exactly and hand back a token with the quote: send the token with the job and the product charges the quoted price, or refuses the job before charging anything. `estimate.carry` copies such fields of the quote's answer into the act's body, so the price the broker held is the price the product charges, rather than a price checked against a tolerance afterwards:

```json
"estimate": {"path": "/v1/jobs/cost", "wrap": "video", "arguments": {"kind": "video"}, "cost_field": "credits",
             "carry": {"confirmation_token": "confirmation_token"}}
```

- It maps a field of the quote's answer to a field of the act's body, both named like `from_answer` (a dotted path of up to four parts), at most 4 of them.
- It is for a `via: http` act that sends a body (POST); an MCP act or a GET act with `carry` is refused when the configuration loads. Each destination is a field of its own: never one a job may set, never a `fixed` one, and never two under one top-level field. A destination is not one of the act's `fields`, so a job can never set or see it.
- After the quote answers and its price is held, each value is copied into the body unchanged.
- **A quote without the field** (missing, or not a string or a number) is never submitted. The hold is released, nothing is counted, and the act is refused as `no_carry:<the quote's field>`.
- **A quote the product will not honour** (the price moved, the token expired) is refused by the product before any charge. List that status in `no_charge_statuses` (`422` for `confirmation_rejected`), and the hold is released and nothing counted.
- A carried value is treated like a credential: it is never logged and never put in the ledger, the act's result or anything a job sees.

### Read first (`requires`)

An act may require that the same run read another act for the same id first, and that the answer said what the founders require: a publish only after that run's own ready check of that article.

```json
"requires": {"act": "get_article", "same": "id", "as": "id", "answer": {"ready": true}}
```

- `act`: another act of the same connection that reads (free, never outward). `same`: this act's field of type id. `as`: that act's field of type id. `answer`: up to 8 fields (or `{}`, or left out: only that the run read it for that id, to hold its answer for a cap's `requires:` source) of that act's answer (a key, a dimension or a typed field it allows, a dotted path like `result.ready`) and the value each must have, `true`/`false`, a whole number or a short plain text, compared exactly (`true` is never `1`). The configuration fails to load when a field is not one that act's answer allows, or a dimension's value is not among its values.
- **What the broker keeps.** When an act that another act requires is made, the broker keeps, for that business and that run (`who`: a ghost's run or a schedule's run), the fields the rules use from its answer once held to its shape (never a document, never more than plain values), by id: at most 64 ids a run, for 6 hours, in memory only (a restart forgets; the run reads again).
- **Refused** `requires:<act>` unless that run read it for that id and every value matched: another run's read, another id's, or a read that said `ready: false` does not count.
- **A list.** `requires` may be a list of up to 4, and every one must hold.
- **`fresh`**: `{"act": "get_article", "field": "version"}` on an entry: the broker reads that act again for the id now (free, keyed and recorded like any act) and the kept answer's `field` must equal the fresh one, so a review counts only for the version that was reviewed. A fresh read that fails refuses `requires:<act>:unverified`; another version, `requires:<act>:stale`.
- The catalogue shows each act's `requires`, so a ghost knows to read first.

### Caps

Beside the money, the founders may cap how many of some acts happen per day, week or month: one publish a day, two new guides and three new posts a week, shared by every schedule and every ghost of the business.

```json
"caps": [
  {"name": "publish_per_day", "acts": ["publish"], "period": "day", "count": 1},
  {"name": "new_per_week", "acts": ["publish"], "period": "week", "by": "requires:section",
   "counts": {"guides": 2, "blog": 3}, "when": {"requires:state": ["draft", "approved", "in_review", "changes_requested"]}}
]
```

- At most 8 caps. Each has a unique `name`, `acts` (1 to 8 of the business's acts, all of one connection; never a Google act or a review), a `period` (`day`, `week` from Monday, or `month`, in the business's `time_zone`, like the budgets), and either `count` (0 to 1,000) or `by` with `counts` (a count per value, up to 32 values).
- **What counts.** Acts of the business named in `acts`, whose ledger line is made, of unknown outcome, or made with its answer refused (it may well be out), or still held right now, reserved in the current period. An act asked again by the same key (`present`) is the earlier one, not another.
- **Refused before anything is sent or reserved**: `over_cap:<name>`, recorded like every refusal. The broker counts again under the same lock as the budget, so two runs at once cannot both take the last one.
- **`by`** says where the value comes from: `field:<name>` (one of the act's own fields: string, id, integer or boolean) or `requires:<field>` (a field of the answer `requires` holds: the article's `section` from that run's read). A value with no count is refused `over_cap:<name>:<value>` when it is one of the configuration's own values (a field's `values`, a dimension's), else `over_cap:<name>:unlisted`; a missing value is refused `over_cap:<name>:missing`, never counted as free.
- **`when`**: `{source: [values]}`, up to 4 sources named like `by`. An act counts toward the cap, and is held to it, only when every source's value is in its list (a first publish: the article is not yet `published`); any other act passes that cap untouched, and a missing value does not match.
- **The tag.** Each reservation's ledger line records, as `tag`, the value of each source the act's caps name, only when the value is one they list (never an argument the configuration does not name). A cap counts by the tag written when each act was reserved, so a later change (the article now published) never uncounts it. A ledger written before tags still loads; its lines count for caps without `by` or `when`.
- The catalogue shows each cap with how many it allows and how many count toward it now (`used`, per value for a per-value cap).
- The configuration fails to load when a source is not one the act can have, or a value is not one that field or dimension allows.

### The broker's own review

Some checks a run cannot be trusted to report about itself: whether the claims in an article hold up, judged by a model of another family than the one that wrote it. A `via: review` act has the broker do it: it reads the document, sends it with the founders' fixed instructions to a model at the lab's gateway, and keeps the verdict for `requires`.

```json
{"name": "claims_review", "via": "review", "connection": "content_drafts",
 "fields": {"id": {"type": "id", "prefix": "a_", "length": 16, "required": true}},
 "read": {"act": "get_article", "doc": "doc", "version": "version"},
 "model": {"url": "http://litellm.litellm.svc.cluster.local:4000", "key_file": "review_key",
           "model": "<model name>", "family": "anthropic"},
 "prompt": "<the fixed instructions, at most 8,000 characters>"}
```

- `fields`: one required field of type id. `read`: an act of the same connection that reads (free, takes one id), `doc` its answer's field of type `own_text` (the document's text; an act's answer may type `own_text` up to 32,000 characters) or `json_text` (the document as JSON, sent as its compact JSON text, up to 200,000 characters), `version` the version's field. The field's `max` is the most the review ever sends. A document longer than that (null in the read, its path in `too_long`) is never sent in part: the review is made, `not_passed`, with one problem, `{"claim": "", "why": "too long to review"}`, so a publish that requires its pass is refused. A missing or empty document (null, `{}`, `[]`, `""`) is `failed`, `review:no_document`. `model.url`: an OpenAI-compatible gateway, https, or http to a service in the cluster. `model.key_file`: a file's name in the business's accounts folder (`BROKER_ACCOUNTS_DIR/<business>/<name>`, the review key review-gate tickets already use is `review_key`). `model.family`: never one of the business's `writer_families` (`"writer_families": ["openai"]`, a list beside the switches): the configuration fails to load otherwise.
- **On a call** the broker reads the document (the read act, held to its shape, keyed and recorded), posts it with the prompt to `<url>/v1/chat/completions` asking for one JSON object, `{"passed": true|false, "problems": [{"claim", "why"}]}` (`response_format: json_object`), and parses it strictly: anything else (not JSON, another key, a wrong type) is `failed` with `review_failed:not_json` or `review_failed:ill_shaped`, nothing counted, and the reservation released so the same key may ask again (likewise `review:read_failed`, `review:no_document`, `review:no_key`, `review_failed:gateway:<status>`). It passes only when the model says passed and names no problem.
- **The verdict**: made, status `passed` or `not_passed`, and `review` in the result: `passed`, `problems` (at most 20, each claim at most 300 characters and each why at most 600, control characters removed), `family`, `model`. Kept for `requires` with the read's `version`: `{"act": "claims_review", "same": "id", "as": "id", "answer": {"passed": true}, "fresh": {"act": "get_article", "field": "version"}}`.
- It is free (no budget), keyed and recorded, and obeys `acts_switch`, its connection's switch and the stop. The document and the key are never logged or written to the ledger.
- **The lab's part**: the broker's NetworkPolicy allows only DNS and port 443 outside the lab's private ranges, so reaching the gateway in the cluster needs an egress rule to the `litellm` namespace on port 4000 in the the lab's chart (`helm/agent-broker/templates/networkpolicy.yaml`).

### The broker's own clip judge

A model trial needs a judge a run cannot be: does the trial's clip pass the founders' QC, and is it as good as the baseline's? A `via: judge` act has the broker do both, with a vision model at the lab's gateway.

```json
{"name": "judge_clips", "via": "judge", "connection": "studio",
 "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com",
          "bucket": "<the studio's bucket>", "made_by": ["make_video"], "ready": ["succeeded"]},
 "model": {"url": "http://litellm.litellm.svc.cluster.local:4000", "key_file": "review_key", "model": "<a vision model>", "family": "openai"},
 "gate": "<the founders' QC prompt, verbatim, its rules CLOTHED, NO_TEXT, EYES_FACES and ANATOMY, its waivers filled in, {n} left>"}
```

- **Fields:** `trial` and `baseline`, two required ids of jobs this business's studio made (`from.made_by`, any run's; else `judge:<which>:not_ours`), and `prompt`, optional, at most 2,000 characters: what both were made from.
- **Each clip:**
  1. The broker reads the job itself (`from.act`, as a [carried file](#a-carried-file)'s). The file's signed address is held to its host, its one bucket and a V4 signature's query, and never leaves the broker.
  2. It fetches the clip into a private folder: at most 200 MB, no redirect, one minute.
  3. ffmpeg cuts it into shots at its scene changes. A shot shorter than 0.6 s joins the one before, and there are at most 12, the rest joined into the last. Three frames are taken from each shot (a tenth in, the middle, a tenth from its end), each 512 pixels wide. The folder and the clip are then removed.
- **The gate**, for each clip:
  - The QC prompt goes verbatim, one shot (its three frames) a call, as the prompt asks. `{n}` becomes the frame count. Any other placeholder (a customer's waivers) must be filled in the configuration; for trials, with nothing.
  - Each answer must be exactly `{"checks": {"clothed", "no_text", "eyes_faces", "anatomy": {"pass", "why"}}, "verdict": "pass"|"fail", "reasons": [...]}`.
  - A check passes only when it passes in every shot. The clip passes only when every shot's verdict is pass and every check passes.
  - **Anatomy is never waived**: its failure fails the clip whatever a verdict says.
- **The score:** one blind call with at most six frames of each clip, spread over it, in random order as clip A and clip B. The prompt goes with them when given, and the model is never told which clip is the trial or the baseline, or which model made either. It scores each clip 0 to 100 on prompt adherence, motion coherence, subject consistency and look, plus an overall score. The broker maps A and B back.
- **The answer** (made, status `judged`, the trial's id): `judge` holds `trial` and `baseline`, each `{"gate": {"verdict", "checks", "reasons"}, "shots", "score": {...}}`, plus `delta` (the trial's overall score minus the baseline's), `family` and `model`.
- **Failures:** a clip not ready, an address not held, a fetch or frames that fail, no key, or an answer not of the shape are each a failure, `judge:<which>:<why>` or `judge_failed:gate|score:<why>`. Nothing is counted, and the key may ask again.
- It is free, keyed and recorded, not outward, and obeys `acts_switch`, its connection's switch and the stop.
- **Never logged, written to the ledger or returned:** no address, clip or frame. Only the frames reach the model.
- The broker's image carries a static ffmpeg (`BROKER_FFMPEG`, default `/usr/local/bin/ffmpeg`). The lab's part is the gateway's egress, as for a review.

### A carried file

A studio makes a picture or a clip, and the content system should attach it to a draft. The studio's answer holds the file's signed address, which is a credential for as long as it lives. A `via: carry` act hands it over inside the broker, so it never reaches a run:

```json
{"name": "upload_media_from_job", "via": "carry", "connection": "content_drafts", "outward": true,
 "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com",
          "bucket": "<the studio's bucket>", "made_by": ["make_image", "make_video"], "ready": ["succeeded"]},
 "to": {"tool": "upload_media", "field": "url", "pass": ["fileName", "contentType"]},
 "fields": {"job_id": {"type": "id", "required": true}, "fileName": {"type": "string", "max": 120},
            "contentType": {"type": "string", "values": ["image/jpeg", "image/png", "image/webp", "video/mp4"]}},
 "answer": {"types": {"media_id": {"type": "id", "prefix": "med_"}}}, "result": {"id": "media_id"},
 "cost": {"per_call": 0}, "no_charge_errors": ["not_ready", "invalid"]}
```

1. **Ours.** The job (`from.id_field`, a required id field) must have been made by one of `from.made_by` for this business, in any run: else `carry:not_ours`.
2. **The broker reads the job itself** with `from.act` (a free read that takes one id, on its own connection, under its own switch; keyed and recorded) and takes `from.url` from the whole answer before its shape removes it. That field must be of type `drop` in the read's answer, so no read ever returns it. A read that fails is `carry:read_failed`; a job not in `from.ready`, or with no address, `carry:not_ready`.
3. **The address is held**: https, the host exactly `from.host` (from a short list: `storage.googleapis.com`), no user or password, no port but 443, the path under `/<from.bucket>/` (a Cloud Storage bucket's name, 3 to 63 characters), and a query of a V4 signature's parameters only (`X-Goog-Algorithm`, `-Credential`, `-Date`, `-Expires`, `-SignedHeaders`, `-Signature`), each once. Anything else: `carry:bad_source`.
4. **The act** calls `to.tool` on its own connection with `{to.field: <address>}` and the fields in `to.pass` (never the job's id), under the budget, keys, ledger and `no_charge_errors` of any act; the rest of it (`answer`, `result`, `cost`, `outward`, the name rule) is an ordinary MCP act's.
5. **The address goes nowhere else**: not the result, the answer, the ledger, a log line or a reason. The result names the file only by `carried`: the bucket and the first 12 hex characters of its path's sha256.

**Into company storage.** With `"to": {"store": "<the act's name field>"}` instead of a tool, the clip goes into the business's own company storage, for its pages' clips and its tracker items:

```json
{"name": "store_clip", "via": "carry", "connection": "studio",
 "from": {"act": "job_status", "id_field": "job_id", "url": "asset.signed_url", "host": "storage.googleapis.com",
          "bucket": "<the studio's bucket>", "made_by": ["make_video"], "ready": ["succeeded"]},
 "to": {"store": "name"}}
```

- The fields are the job's id and `name`: lower-case letters, digits, `-` and `_`.
- The job must be this business's, it is read by the broker, and its address is held exactly as above.
- The broker fetches the clip into a private folder, at most 48 MB.
- It makes a poster: the frame half a second in, 640 pixels wide.
- It stores both with the business's own writer key (the media configuration's storage) under the run that asked: `<business>/<run>-<attempt>/<name>.mp4` and `.jpg`. These are the keys a page's clip widget and a tracker item take. A schedule's run is attempt 1.
- The answer: `stored` holds `video`, `poster`, `bytes` and `sha256`, and the made id is the video's key.
- It is free, keyed and recorded, and not outward. A failure (`store:<why>`) is released.
- A business whose company storage is off (no media storage for it, or no writer key mounted) still starts. Each such act is answered `store:company storage is off for this business`, before anything is read or fetched.

A **Google Workspace act** is listed in the same list, by name only: `{"name": "doc_section", "via": "google"}`. Its fields and limits are the Google desk's code ([Google Workspace](#google-workspace)); it costs nothing, so it needs no budget; it is keyed, recorded in the same ledger and on the session like every act, stopped by the same switch and stop file, and a call that reaches outside the business's domains (sharing outside, an outside guest) is an outward act and runs only while `outward_switch` is on. One shape: a business writes every act it allows in `acts`.

## The budget

```json
"time_zone": "America/Los_Angeles",
"budgets": {"studio": {"unit": "credits", "period": "week", "amount": 500, "per_act": 60, "per_run": 120}}
```

Per connection: an `amount` per `period` (`day`, `week` from Monday, or `month`, in the business's `time_zone`), in `credits` or a currency's three letters (`usd`), with an optional cap per act (`per_act`: the most one act may hold) and per run (`per_run`: the most one schedule run or one ghost run may spend on that connection). Amounts have at most two decimals.

No budget for a connection, or an amount of zero, refuses every act of it that can cost anything. An act that costs nothing by its configuration (`per_call: 0` and no other cost, every Google act) needs no budget; it is still keyed and recorded. **Only a person changes a budget**: it is in this configuration, the engine never writes it, and a request to change it (`budget-change`) is one of the kinds `policy.yml` never files for anyone.

## The switches

- `acts_switch`: `"on"`, or nothing of the business is made. Off unless a person writes `on`.
- `connection_switches`: each act connection's own switch, `{"studio": "on", "content_drafts": "off"}`. An act runs only while `acts_switch` **and** its connection's switch are both on. Once the map is there, a connection it does not turn on stays off (an empty map turns every connection off), so turning one connection on never turns on another. Without the map (every configuration written before it), the business's `acts_switch` alone decides, as it always did. The map names connections of `connections` (and `google` for the Google acts), each `on` or `off`. A refusal says which: `connection_off:<connection>`.
- `outward_switch`: `"on"`, or no act marked `outward` runs. Off unless a person writes `on`. Turning it on is one line.
- `outward_connections`: the connections (of `connections`, or `google`) whose outward acts may run, `["content_drafts"]`. With the list, an outward act runs only while `outward_switch` is on **and** its connection is listed; another connection's is refused `outward_off:<connection>`. Without it (every configuration written before it), `outward_switch` alone decides, as before.
- **The stop file**: `BROKER_ADMIN_DIR/<business>/acts_stop`. While it exists, every act of the business is refused, at once, without a restart, on every connection whatever its switch: the broker looks for it before every act. Put it in the business's admin secret in the store (any value) to stop everything; take it out to go on.

The repository variable `AGENTS_ENABLED` still stops the whole fleet, and with it every schedule's acts.

## A person's yes for each act

Some acts should run only when a person has looked at the exact thing first, whatever the switches and the budget allow. Mark such an act `"approval": "each"`:

1. A ghost asks for it (`POST /v1/session/act`) without a yes. Nothing is checked further, held or sent. The broker itself opens a request on the run's session for the company's owner, in words it builds from the request (the act, its connection, and its arguments in the card's detail; never the ghost's words), with two choices, *Yes, this once* and *No*. It answers `202` `approval_needed` with the request's id (`request_id`, `short_id`). Asked again, it answers with the same request; it never asks twice.
2. The ghost waits for the answer (its inbox), then sends the same request again with `"approval": "<request_id>"`.
3. The broker reads the answer from the store itself (the run's session inbox, with its own token; never what the ghost reports). It runs the act only when the answer is the owner's own *Yes*: `role` owner, chosen `approve`, not relayed by a writer, and not VECTOR's decision for him. Until then it answers `202` `approval_pending`.
4. The yes is for exactly that request: its act, its arguments and its key, in that run. Other arguments or another key are `403` `approval_not_for_this_request`; a *No*, an expired question or anyone else's answer is `403` `approval_declined`. A yes is spent once (`approval_used`), and the key is made once by the ledger whatever happens after, a restart included.

A scheduled job's acts come through the tick, which carries no person's yes: a job's call of such an act is refused `approval_needed`. The broker's own reads (`requires`, `fresh`, `settled_by`) may not name such an act; the configuration does not load if one does. The catalogue shows `"approval": "each"` on the act. The test: `broker/tests/test_act_approval.py`.

### One gateway per company: what it is made of

Every outside call a ghost makes goes through the company's broker or its lane's egress proxy, and a ghost holds no credential of its own:

- **The product's tools** (this page): only the acts and reads listed here, with their fields, through `POST /v1/session/act` and the jobs' routes. The broker holds every token and calls the product itself; a run never sees one.
- **No unlisted tool, no tool description.** The broker calls only the tools named here, by name, with the arguments checked here, and holds each answer to its shape. A tool nobody listed is hidden: unreachable, and only its name is recorded. No server's description ever reaches a model.
- **Tool definitions, captured.** What each server says its listed tools are is pinned; a changed one is held until a person reviews it ([below](#tool-definitions-captured-and-held-when-they-change)).
- **Read, write and act.** Every listed tool is one of the three ([below](#read-write-and-act)); an act runs only with its one-time yes for exactly that request (above).
- **Switches, budgets, caps, outward rules and the stop file** (above), `approval: each` per act, and `verb_grants` per connection ([Grants per verb](#grants-per-verb)).
- **Google Workspace, mail and Google Cloud** on their own desks in the same broker ([google.md](google.md), [mail.md](mail.md), [gcp.md](gcp.md)).
- **Everything else on the network** goes through the lane's egress proxy, the shells' only way out, which adds the run's own GitHub token for its one repository ([security.md](security.md), "The egress grant").

## Grants per verb

A product's own permission scopes are coarse: a token that may label mail may usually delete it too. `verb_grants` says, per connection, what the agents may do with it, below those scopes:

```json
"verb_grants": {"studio": ["read", "create"],
                "content_drafts": {"jobs": ["read", "create", "update"], "ghosts": ["read", "create"]},
                "google": ["create", "update"]}
```

- **The verbs:** `read`, `create`, `update`, `label`, `archive`, `send`, `delete`.
- **Each act has one.** Its names say it: a `read_only` act is `read`, an outward act is `send`, a name with a delete word anywhere (`delete`, `remove`, `trash`, `purge`, `cancel`, `revoke` and the like) is `delete`, and otherwise the first word that says a verb (`generate_video` is `create`, `hold_email` is `update`, `label_thread` is `label`). A Google act has its own (`file_trash` and `event_cancel` are `delete`, `share` and `meeting_invite` are `send`); a share or an invite outside the business is a `send` whatever the act. An act whose names say nothing takes `"verb": "<verb>"`; with `verb_grants` the broker does not start without it. An outward act's verb is always `send`, and a `read_only` act's always `read`: a `verb` cannot hide either.
- **For whom:** a list applies to every run; `{"jobs": [...], "ghosts": [...]}` grants scheduled jobs (and the broker's own status reads) and ghosts' runs apart.
- *It allows:* an act only when its verb is granted on its connection for that kind of run, beside every switch, budget and cap.
- *It does not allow:* any verb not listed. A connection the map does not name does nothing, so "never delete" is simply leaving `delete` out. A refused act is refused before anything is held or sent, as `verb_not_granted:<connection>:<verb>`, and written to the ledger. Reads on the business's reading client (its queries, and `read_only` reads with no connection) only read, and are not in the map.
- Without `verb_grants` (every configuration written before it), every listed act runs as before. The catalogue (`acts` in `_admin.json`) shows each act's `verb`, and `verb_grants` when the business has it. Mail has its own verbs on the lead's port ([mail.md](mail.md)). The test: `broker/tests/test_verb_grants.py`.

## Read, write and act

Every tool the configuration lists has a class, shown on the act's catalogue entry (`class`) and in the connection's row (`may`):

| Class | What it is | What it needs |
|---|---|---|
| `read` | `read_only: true`: costs nothing, changes nothing (a query is always a read) | the acts switch |
| `write` | makes or changes something inside the company's own system | the switches, the budget, the caps; outward only with the outward switch |
| `act` | `approval: "each"` | all of the above, and a person's one-time yes for exactly that request |

The founders may say it (`"class": "read" | "write" | "act"`); then it must match the keys: a `read` is `read_only: true`, a `write` is neither `read_only` nor `approval`, and `class: act` sets `approval: "each"`. Left out, the class follows from those keys. A tool on the server that the configuration does not list has no class and is hidden. The test: `broker/tests/test_tool_definitions.py` (`Classes`).

## Tool definitions: captured, and held when they change

A company's MCP server can change what a listed tool does behind the same name: a new description, new arguments, a new destructive hint (a "rug pull"). So when the broker opens a session on a connection's MCP server, at most every ten minutes per connection, it asks the server's `tools/list` (every page) and compares it with what it pinned (`broker/tooldefs.py`):

- **A listed tool seen for the first time** is captured: its name, title, description, input and output schemas and annotations, and their SHA-256.
- **A listed tool whose definition changed** is held: no read, act or estimate calls it (`tool_definition_changed`; an act held this way is refused before anything is held or sent, and counts nothing). Its new definition is kept beside the pinned one for a person to compare. It stays held, across restarts, until a person reviews it, or until the server goes back to the pinned definition (asked again before the next act once ten minutes have passed).
- **A tool the configuration does not list** is hidden: recorded by name only, never called, never shown to a model.
- **A listed tool the server no longer lists** is recorded as missing.
- **A listing that fails** (an error, more than 1,000 tools, a page that is no listing) changes nothing: the pins stand, and the broker logs `admin_mcp` `tools_unlisted`. An unreadable record holds every tool of its connection until a person looks.

The record is one file per company and connection in the broker's state directory (`<BROKER_STATE_DIR>/tool-definitions/<company>@<connection>.json`, `@own` for the company's own connection); without a state directory it is kept in memory and captured afresh after a restart. The connection's row in the connections list leads with the held tools' names. A person reviews a held tool inside the broker's pod, accepting exactly the definition they read:

    python3 /app/tooldefs.py --dir <state>/tool-definitions list
    python3 /app/tooldefs.py --dir <state>/tool-definitions show <company> <connection|own> <tool>
    python3 /app/tooldefs.py --dir <state>/tool-definitions review <company> <connection|own> <tool> <sha256>

`review` pins the new definition only when the SHA-256 given is the one held now. The test: `broker/tests/test_tool_definitions.py`.

## No real person's likeness

An act whose tool's or own name says it makes a picture or a clip (image, picture, photo, video, clip, avatar, animation and the like: `generate_video`, `make_image`) is refused, before anything is held, estimated or sent, when any text the run set names a real person or asks for someone's look-alike: `likeness: <reason>`, and a `refuse` line in the ledger with why `likeness` (never the words). The check is the painter's ([media.md](media.md#pictures-made-on-the-lab), `broker/likeness.py`), by code and with its limits said there: a floor that catches the common cases, not a guarantee. An act that makes no picture (a draft's caption) is not checked.

## Outward acts

Publishing, posting, scheduling a post, sending, boosting, sharing outside: the agents may do these through the business's own tools when the founders want them to. Such an act is listed like any other, marked `"outward": true`, and runs only while the business's `outward_switch` is `on`. It has the same field limits, the same ledger, the same record on the session and the digest, and the budget wherever it spends (a boost's spend is an act's cost like any other).

Where the broker enforces it (`BROKER_OUTWARD_YES: enforce`), each call of an outward act also needs a person's yes: the broker asks as for `approval: each` ([A person's yes for each act](#a-persons-yes-for-each-act)), the catalogue says so, and the owner chooses whether it covers this call, this task, or every call by that job or ghost until he takes it back. Until then the broker writes down each call that had none ([security.md](security.md#acts-and-budgets)).

A tool whose name says it goes outward (publish, post, send, schedule, boost, share, email, message, reply, comment, upload, launch and the like) must be marked `outward: true`, or the broker does not start: an outward tool cannot be slipped in as an ordinary one. A tool whose name begins with `draft`, `preview` or `estimate` keeps what it makes inside the business's own system and is not outward by its name (a draft in the marketing calendar, for a person to post), and one that begins with `hold` keeps something from going out (`hold_email`).

An act whose name looks outward but only attaches something to a draft (`upload_media`, which puts a file on a draft post) names the draft in `attaches_to`: `"attaches_to": "draft_id"`. That field must be a required `id` field whose name says draft, so the act cannot run without a draft to attach to. It is then inside, runs while `outward_switch` is off, and can never be marked `outward` too. A person writes this, like every other line here; the broker only checks that its shape holds.

### Leads and outreach: drafts stay held

A company's ghosts may build its lead lists and draft its outreach through its admin console's lead tools, when the owner allows it: add a lead, research a company, start a lookalike search, draft a sequence and hold it. Each is an act like any other, listed on its own connection (its token with the console's sales scopes), under a `caps` count per day for the batch of leads and for drafts, and off until a person turns that connection on in `connection_switches`. Every one is keyed and written to the ledger with who asked.

Approving and sending stay a founder's act. No act may name a tool that approves or releases what waits on a person (`approve_sequence`, `release_email`, `release_hold`: any tool or act whose name has the word `approve` or `release`): the broker does not start with one listed, whatever the switches say. A send (`test_send_lifecycle_email`) is outward, and runs only while that connection is in `outward_connections`; leave it out, and a ghost's drafts are never sent. The test: `broker/tests/test_lead_acts.py`.

### Ids with a prefix

What an act made is known by its id (`result.id`, a field of type `id`): digits, `<digits>_<digits>` or a UUID. A product whose ids carry a prefix declares it on that field, in the answer's `types` or in `fields`.

- **The prefix:** a short lowercase word ending in `_`, or a list of up to 12 of them: `"prefix": "a_"` or `"prefix": ["a_", "m_"]`.
- **Its length, when the product's ids have a fixed one (declare it whenever they do):** `"length"` is the exact number of characters after the prefix (6 to 64). `"alphabet"` is `base64url` (letters, digits, `_` and `-`; the default), `alnum` or `hex`.
  - Example: `{"type": "id", "prefix": "a_", "length": 16}` takes `a_AbCdEfGhIjKlMnOp`, digit or not, and refuses `a_JaneDoe` (too short) and anything 17 characters long.
  - The product's own fixed length is what keeps a word or a name out. An id made of random bytes often holds no digit at all: 16 base64url characters of 12 random bytes have none about once in fifteen.
- **Without `length`:** 6 to 64 base64url characters with at least one digit (`ast_8f3kq2`), so a word or a name (`ast_JaneDoe`) never passes. Use this only when the product's ids always hold a digit.
- **Anything after the declared form is refused.** A suffix such as `m_…-poster` does not pass.

Without a declared prefix such an id is refused, and the act's answer as "no id of what was made". A later act that takes `@1.id` needs the same declaration on its own field.

## How the broker spends

1. **Check.** The act is listed, the switches are on (the business's, the act's connection's, and for an outward act its connection among `outward_connections` when listed), its verb is granted on its connection for this run (`verb_grants`, when listed), the stop file is not there, the fields are exactly what the act allows, this run read what the act `requires`, the caps have room, the connection has a budget, the broker has its ledger. Then a `fresh` read and a carried file's source, when the act has them.
2. **Estimate**, when the act has one.
3. **Reserve**, under one lock for the whole broker: what is settled this period, plus what other calls hold right now, plus this act's hold, must fit the budget; this run's spend must fit `per_run`; the hold must fit `per_act`; the act must not be held. The caps are counted again here, under the same lock. Otherwise it is refused with a plain reason (`over_budget`, `over_per_run`, `over_per_act`, `over_cap`, `held`, `no_budget`, `acts_off`, `connection_off`, `outward_off`, `verb_not_granted`, `approval_needed`, `requires`, `carry`, `stopped`, `no_ledger`). Parallel runs can never overspend: the second waits for the lock and sees the first one's hold.
4. **Call.** A line saying the call is being sent is written first. The tool's answer is held to the act's shape.
5. **Settle** what it cost, and write the running total. A call with no answer to trust is settled at what was held (`unknown`), at once.

Each key (`schedule/<id>/<run>/<n>`, or a ghost run's own key) is made once: the same key again answers `present` with what was made, after a restart too. A key whose outcome is unknown is the one exception: asked again, it is replayed (above) until the product's answer settles it.

**The ledger** is `spend.jsonl` in the broker's state directory (`BROKER_STATE_DIR`, local disk of its node), append-only, one JSON line per reservation, call, settlement, hold and refusal, each synced to disk before the broker goes on, mode 600 and one writer (a lock file). It records who (a schedule run or a ghost run), which act, when, the amounts, the running total, the made thing's id, and a reservation's `tag` (the values its caps count it by, only ones the configuration lists). **Never** an argument, an answer, a link or a token. At start it is read back: a reservation whose call was sent and never settled is counted at what was held (`unknown`); one that was never sent is released; a replay's settlement (a line naming the reservation it replays) takes the place of the earlier `unknown` count. While the broker runs, a reservation older than five minutes is closed the same way. Without a state directory, or a ledger it cannot read, nothing is made.

## MCP, or the command-line tool

A product may offer an MCP server, a command-line tool, or both. The broker supports both shapes, and **runs neither the command-line tool nor a credential on the run's machine**:

- `via: mcp`: the broker calls the MCP tool with the connection's token or client credentials.
- `via: http`: the broker makes the same JSON call the command-line tool makes, to the product's API, with the connection's token from the secret store.

Why not hand the run a short-lived credential and let the ghost run the command-line tool: a model's machine is the one place this system assumes is hostile (an agent there is root and reads untrusted text). Whatever credential is there, for as long as it lives, can spend the whole wallet with any arguments, and nothing would pass through the ledger, the field limits, the per-run cap or the kill switch. Why not run the command-line tool inside the broker: it would put a third-party program in the one pod that holds every business's secrets, in an image that has no shell on purpose. So the broker calls the endpoint itself, after the reservation, with the answer held to its shape. If a product ever has a command-line tool and no endpoint that can be called this way, the next step is a small runner of its own in the lab that holds that one token and only answers the broker; it is not built.

## Who may use it

- **A scheduled job** with `admin-create`: its model ends its answer with one fenced block labelled `admin-acts`, a list of `{"act", "arguments", "why"}` (at most `may_create`). The file job checks the shape and writes it into the digest as a request block; the tick takes it only from a digest github-actions[bot] opened for a real run of that schedule, writes each into the `Acts <yyyy-mm>` ledger once by its key, and its tracker step sends a run's acts to `POST /v1/admin/act` with the tick's identity token. The Status step then adds to the digest what each made and what it cost, and the period's total.
- **A ghost's run** whose ticket a person labelled `agent-may-create`: the planner sets the run's input `create_acts` (3), the ticket job sends it to the broker, and the run's session grant may ask for that many acts (`POST /v1/session/act`, the `ghosts` tool's `create`). What was made and what it cost is put on the run's session as a note, with the link, so every surface shows it.

The model proposes an act and its fields; code checks the fields against the act's limits; the broker executes. Nothing an act returns is treated as an instruction: the answer is held to its shape and only an id, a link on the business's own host, a status and a cost come back.

## What people see

- **The digest** of a job that spent: what each act made (its id and link), what it cost, and the period's total against the budget.
- **The ghost's session**: one note per made thing, with the link and the cost.
- **The shift doctor** (its `spend` check): a warning at 80% of a period's budget, acts refused for the budget or a hold in the last day, held acts, calls of unknown cost, and a broker with no ledger. Reports only; the budget is the founders'.
- **The weekly line**: `actrequests.spend_line` from the totals (`Spend: studio: 140 of 500 credits this week (6 made)`), for the recap or the retro; a job with `admin-read` finds the totals in `_admin.json`'s `acts.spend`.
- **The totals**, for the board, the phone and the desktop: `POST /v1/admin/spend` (an observe job's or the tick's identity) answers, per connection:

```json
{"connection": "studio", "unit": "credits", "period": "week", "period_key": "2026-W49",
 "period_start": "2026-11-30T00:00:00-08:00", "period_end": "2026-12-07T00:00:00-08:00",
 "budget": 500, "spent": 140, "reserved": 0, "left": 360, "share": 0.28, "acts": 6, "unknown": 0,
 "held": [], "refused_24h": 1, "refused_for_budget_24h": 1, "switch": "on", "connection_switch": "on", "ledger": true}
```

`switch` is whether this connection's acts run now (the acts switch, its own switch, and no stop); `connection_switch` is its own switch as written (`on` for every connection when the business has no `connection_switches`). The catalogue (`acts` in `_admin.json`) shows each act's `connection_switch` and a `connection_switches` map; the Connections list's budget rows are `on` or `off` by the same `switch`, and their words name the connection's own switch.

  Showing "spent X of Y this week" on every surface **needs a session store change**: a `spend.recorded` event type for the relay (that record, per connection, keyed by connection and period) and its table, which the tick's session step would send from this route. It is not built here; until it is, the doctor's digest and the job digests carry it.

## Google Workspace

A business on Google Workspace connects its calendar, Drive, Docs and Meet's notes through the broker too. The same three steps, with Google's own way of signing in (the click-by-click setup and every act's arguments: [google.md](google.md)):

1. **The connection.** The business's own "Internal" OAuth app in its Google Cloud project, and one founder's consent: `scripts/google_signin.py` signs in on the owner's computer, with the owner's own Vault token, and puts the refresh token straight into the secret store (`<google prefix>/<business>` on the mount `secret`, the prefix from `data/vault-paths.json`, mounted at `BROKER_GOOGLE_DIR/<business>/`; [google.md](google.md#signing-in-the-founders-part)). *It allows* the broker to act as the signed-in account in Calendar, Drive and Docs and to read Meet's records. *It does not allow* Gmail, Contacts or the Admin console, and nothing but the broker ever holds the token. Sign in with an account of the agents' own (`agents@<domain>`) to have them show as themselves and reach only what is shared with them.
2. **The configuration.** In the broker's Google configuration (`BROKER_GOOGLE_CONFIG`): `own_domains`, `time_zone`, `calendars`, the folders it stays `within`, what holds `customer_data` (never read back out), Meet's `meeting_codes` and `notes_folder`. And in the business's admin configuration (this page), the Google acts it allows, `{"name": "<act>", "via": "google"}`, beside every other act, under the same `acts_switch`, `outward_switch` and stop file. *It does not allow* deleting forever (trash only), handing a file's ownership away, or reaching outside the business's domains while `outward_switch` is off.
3. **The tools.** A schedule lists `calendar-read`, `drive-read` (with `drive:`) or `meeting-read`, never beside `web`. A ghost at work gets `google_read` and `google_act` on its session grant; every act it makes is a note on its session with a link and Google's revision, and the same key is made once.

**Today, and next.** The Google desk still reads its own narrowing (`acts`), its `outside` switch and its `spending` switch from `BROKER_GOOGLE_CONFIG` ([google.md](google.md#what-holds-and-what-a-business-sets)). The one shape is ready for it: the `via: google` entries here are the listing, `outward_switch` is `outside`, the budgets are `spending` (no Google act spends today), and `ActDesk.external` is the one call that holds a Google act to the listing, the switches, the stop file, the outward rule and the ledger's durable keys. Moving the Google desk onto that call, so a business writes every act here only, is the next change; until then a Google act obeys the Google configuration, and the stop file here does not reach it.

## Google Cloud

A company's Google Cloud project is reached through its own cloud identity, not a product connection ([gcp.md](gcp.md)): no credential is stored, the owner sets it up once with `bromigos connect gcloud`, and its acts (roll back, shift traffic, scale within caps, restart, run a job, an error group's status, an alert policy, Cloud Scheduler, publishing to the company's own topics) and typed reads (billing costs, Cloud Run errors, the edge) have their own switch, list and day cap in the company's `gcp` configuration, not this page's budget. A ghost gets them as the `ghosts` tool's `gcp`, and ordinary gcloud reads with `scripts/gcloud_wrap.py`.

## Money and policy

`policy.yml` keeps `money` among the kinds that are never filed, and every other always-ask kind as it was. A spend inside a budget the founders set, on an act the founders listed, is not a request at all: they approved it ahead of time, in this configuration, act by act and cap by cap, and the broker holds every call to it. Anything else involving money still asks a person: a ghost's question about money is the owner's alone in the session store, a request to raise a budget or to turn outward acts on is never filed (`budget-change`, `outward-switch`), and the engine never writes the configuration.

## The configuration, whole

```json
{"businesses": {"example": {
  "token_url": "https://admin.example/oauth/token", "mcp_url": "https://admin.example/mcp",
  "scopes": ["marketing.view"],
  "connections": {
    "studio": {"auth": "token", "mcp_url": "https://studio.example/mcp"},
    "calendar": {"scopes": ["marketing.drafts.create"]}
  },
  "time_zone": "America/Los_Angeles",
  "acts_switch": "on",
  "connection_switches": {"studio": "on", "calendar": "on"},
  "outward_switch": "off",
  "outward_connections": ["calendar"],
  "writer_families": ["openai"],
  "budgets": {"studio": {"unit": "credits", "period": "week", "amount": 500, "per_act": 60, "per_run": 120},
              "calendar": {"unit": "credits", "period": "week", "amount": 1}},
  "caps": [{"name": "posts_per_day", "acts": ["draft_in_calendar"], "period": "day", "count": 3}],
  "queries": [],
  "acts": [
    {"name": "make_video", "tool": "generate_video", "connection": "studio", "...": "as above"},
    {"name": "draft_in_calendar", "tool": "draft_post", "connection": "calendar",
     "fields": {"asset_url": {"type": "url", "hosts": ["studio.example"], "required": true, "max": 300},
                "caption": {"type": "string", "max": 200}},
     "answer": {"keys": [], "types": {"draft_id": {"type": "id"}}},
     "result": {"id": "draft_id"}, "cost": {"per_call": 0}}
  ]}}}
```

`broker/admin.example.json` is a whole example the broker's tests parse, with every switch off.
