# A business's admin numbers

Where to add and configure a business's MCP servers, and what its ghosts and jobs may make through its product under a budget: [tools.md](tools.md). This page is the reading side.

Some businesses run an admin system that answers over MCP (the Model Context Protocol, streamable HTTP) behind an OAuth client-credentials login: funnel counts, comment trends, the state of their automation rules. A scheduled job can read those numbers, as aggregates only, through the account broker. The model never holds the credential, never chooses a tool or an argument, and never sees an answer that could name a person.

## How a job reads them

1. The schedule lists the tool `admin-read` (it may stand alone or beside `github-read` or `tracker-read`), and names the reads it wants in `admin_reads` (below).
2. Its **observe job** asks the broker, `POST /v1/admin/read` with its identity token (the same identity as the lab's numbers) and the body `{"schema": 1, "queries": ["funnel_health", ...]}`: the names from `admin_reads`, or `{"schema": 1}` for a job that names none. The body chooses among the configured queries only, never a tool or an argument.
3. The **broker** (`broker/admin.py`) logs in with the business's client id and secret (client credentials; it keeps the token until 80% of its life, and logs in again after a 401), opens an MCP session, and calls each query the job asked for: one tool, with the arguments the configuration fixes. It holds every answer to the query's **shape** and refuses an answer that has anything else in it, whole, never trimmed.
4. The answers leave the observe job as its output, only those the job named, whatever came back; the **model job** writes them as `_admin.json` beside the snapshot. The prompt says they are aggregates, and to say which queries were refused, failed or not listed.
5. **A read that did not answer is said by the script, not left to the model.** The job's digest starts (below the model line) with "**These admin reads did not answer this run:** funnel_health (failed: timeout)" for each named read that is not `ok`, or "**The admin numbers did not answer this run** (the broker answered 502 (initialize_timeout)): nothing in this digest comes from the admin system" when none came. The observe job hands its reason on as `admin_why`.

## Which reads a job gets

A business may list up to 24 queries. Each job gets only the ones it asks for:

- **A job that names its reads** (`admin_reads: [funnel_health, signups]` in its schedule file, at most 24) gets exactly those, in that order. The broker calls no other query and logs into no connection that none of them uses. A name the business does not list comes back `{"status": "not_listed"}`, and the rest are still read.
- **A job that names none** gets only the queries the lab's configuration marks `"any_job": true`. A query without it is read only for a job that names it. This fails closed: a new query (money, sales, anything for owners) never reaches a job that did not ask for it, even if whoever adds it forgets the mark. Mark `any_job` only on reads every `admin-read` job of the business may see.
- **The observe job keeps only what it named.** If a broker ever answered more, the extra results are dropped before the model job. A broker older than named reads refuses the `queries` body (`400`): the run then has no admin numbers, and the observe job never asks again without names, which would read every query.

**Owners-only reads.** A query marked `"audience": "owners"` (never with `any_job`) is read only for a job whose file says `audience: owners` ([schedules.md](schedules.md#owners-only)): its observe job says so (`"audience": "owners"` in the body). For any other job it is `{"status": "not_allowed"}`, never called, even if the job names it. So a cost or margin read cannot land in a digest members read, whoever writes the schedule file.

**Fingerprints for event starts.** The tick's `POST /v1/admin/fingerprint` (`{"schema": 1, "queries": [...], "audience"}`, the tick's identity) answers a SHA-256 of each named read's answer held to its shape, never the answer, so a job can start when a read changed ([schedules.md](schedules.md#starting-on-an-event)). A read marked for owners is `not_allowed` unless the job asking is owners-only. Each read is read again at most every 10 minutes, whatever the tick asks.

**Time.** The reads go four at a time. Each call has its own limit, the query's `seconds` (5 to 120; 45 when left out), and the whole read (logins, sessions and calls) ends within 150 seconds. A read not done by then is `failed`, `why: deadline`, and the others keep their answers. The observe job waits 180 seconds for the broker's answer.

**A system that does not answer.** A login (the OAuth token, the MCP session's `initialize`) gets 30 seconds and one more try after a timeout, within the read's 150: one admin system at times took more than 15 seconds to answer the first request of a read (2026-11-30 to 12-02), and answered the next one in under a second. A request with no HTTP answer at all is a reason code, never a bare exception: a query's call that times out is that query's `failed`, `why: timeout`, and the others keep their answers; a login that fails for every query is the broker's `502` with the step and the reason (`token_timeout`, `initialize_unreachable`, `token_refused`). The broker's `admin_read` line names each read the job asked for and why it failed. (Before, a timeout escaped as a `500` whose log line named no route, and every query of the read was lost with it; an older engine's observe job then retried with its spent token, which the broker refuses as `replayed_token`: the `403`s.)

**What it cannot do.** A job still cannot choose a tool or an argument: `admin_reads` picks among the queries the lab configured, nothing else. The broker does not know which schedule is asking (the identity token names the business's control repository, not the job), so it trusts the observe job's list. That list can only narrow what the job gets: a job naming nothing gets the `any_job` reads, never every read.

## The sales pipeline

A business whose admin system keeps its sales answers three counts-only reads: `sales_counts` (open prospects by stage, researched, contacting, replied, meeting, qualified, pilot and proposal, now and a week ago with the change; the open total; won and lost over the last 7 days against the 7 before), `reply_counts` (replies by kind and class over 30 days) and `send_health` (sends, bounces, complaints and replies over 7 days, and DMARC). They are unmarked, so only a job that names them gets them. Company names (`get_pipeline`) and third parties' words (`ask_company`) are not among them, and never will be.

**In the digest, by code.** A job that names `sales_counts` in its `admin_reads` (a founders brief may name all three) gets a section "**<business> pipeline**" below the model line and above everything the model wrote: a table of the open stages (now, a week ago, change) and the open total, a table of won and lost, a line for replies and one for sending and DMARC, what the admin system said was unavailable, and a link to Sales in its console. The script renders it from the observe job's own output (`agentlib/pipeline.py` `section`, called by `schedule.py` `pipeline_top`); the model is told the section is there and not to write those numbers itself ("see the pipeline section"). A count of 1 or 2 stays `<3`, exactly as the admin system wrote it, and a change it hid (null, because it would reveal such a count) shows as `–`; nothing is filled in. When `sales_counts` did not answer, the section is one line saying so, beside the digest's line naming each read that did not answer. `reply_counts` and `send_health` are drawn only when the job names them.

**For other code.** `agentlib/pipeline.py` reads the same answers for any job that has them (`_admin.json`, or the observe job's output through `pipeline.unpack`): `sales_pipeline(admin)` gives the stages, the open total, won and lost, what was unavailable, `as_of` and the console link, or None when `sales_counts` did not answer; `stage_count(pipeline, stage)` one stage's count now; `replies(admin)` and `sends(admin)` the other two. Each count is a whole number, `"<3"` or None, each change a whole number or None. `answer(admin)` writes the same counts as one line of at most 600 characters, for the lead's answer in a founder's chat. It uses the standard library only, so the goal keeper and the lead can take it as it is (the lead's image carries it).

## The lead's counts read

A founder may ask VECTOR "how's the pipeline?" in their own chat, and the lead answers from the same counts (decision 20261203-000916; [lead.md](lead.md#the-pipeline-in-a-founders-chat)). The lead reads them through the broker's lead port, `POST /v1/lead/admin/read` (`broker.py` `LeadPort.admin_read`), with its lead token and the body `{"schema": 1, "queries": ["sales_counts", "reply_counts", "send_health"], "asked": {"provenance": "owner_verified", "intake_id": "<the message's>"}}`.

- **Only reads the lab marks `"lead": true`** in the business's configuration. The broker refuses to start with `lead` on a read marked `audience: owners`, on one with a `page`, or on one whose shape types a field `own_text`, `phrase` or `json_text`: a read for the lead holds counts, never words. An unmarked read the lead names is `{"status": "not_for_the_lead"}` and never called; a name the business does not list is `not_listed`.
- **Only for a founder's own chat with VECTOR.** `asked.provenance` must be `owner_verified` (the messenger bridge's word for a founder's own turn in their private chat). A channel's message or the direction bar (`owner_direction`), a member's (`member_message`), a guest's or a group's is `403`, `not_a_founders_own_chat`, and nothing is read.
- **Kept 10 minutes.** Each read's answer, held to its shape as for a job, is kept `LEAD_ADMIN_SECONDS` (600) and served to every later question; a failed one 60 seconds. So the admin system is asked at most once per read per 10 minutes, however often anyone asks.
- **Logged, never the numbers.** Every call is one line of the broker's log (`event: lead`, `route: /v1/lead/admin/read`): the business, the asking intake and its provenance, the reads named, and per read its result code, why when it was not `ok`, and whether it was read now or served from what was kept.
- **What stays out.** `get_pipeline` (company names), `ask_company` (third parties' words) and any reply's text, for good.

**A company's step.** In the lab's `helm/agent-broker/instances/<company>.yaml`, `"lead": true` on the queries `sales_counts`, `reply_counts` and `send_health` (that company's session makes the change). Until then the lead's answer says the lab has not opened `sales_counts` to it.

## The shape

Per query, the configuration names what an answer may hold:

| Key | What |
| --- | --- |
| `keys` | the field names an answer may use (`date`, `count`, `total`, ...); any other field refuses it, unless `unnamed: drop` |
| `dimensions` | field -> its allowed values (`platform: [instagram, tiktok]`); any other value refuses it |
| `max_items` | the most list items in one answer |
| `unnamed` | `refuse` (the default): a field the shape does not name refuses the whole answer, the canary for a tool that starts answering row by row or person by person. `drop`: such a field is taken out inside the broker, and its path (never its value) is reported as the result's `dropped`, so a field the admin system adds later (a `reasonCode`, 2026-11-30) neither refuses a good answer nor reaches a job. Per query, chosen in the lab's configuration. |

Numbers, booleans and null may stand anywhere; a string only as a date or time, as one of a dimension's values, or as the value of a typed field:

| `types` entry | What passes |
| --- | --- |
| `own_text` (`max`) | the business's own words (rule names, keywords, its reply texts, its link texts): one line of at most `max` characters |
| `id` (`prefix`, `length`, `alphabet`) | digits, `<digits>_<digits>` or a UUID; with a declared `prefix` (`a_`, or a list), also that prefix and exactly `length` characters of `alphabet` (base64url by default), or without `length` 6 to 64 base64url characters with at least one digit ([tools.md](tools.md#ids-with-a-prefix)) |
| `url` (`hosts`) | an https address, on one of `hosts` when they are listed |
| `drop` | nothing: the field is removed inside the broker (captions, notes, error texts a job does not need) |
| `phrase` (`k`, `k_field`) | words customers wrote, k-anonymous upstream; see below |
| `json_text` (`max`, required, 1 to 200,000) | the business's own document at that key (a draft's body as a JSON object, a problem's `path` as a list): any JSON, kept as its compact JSON text (`{"type":"doc",...}`), nothing inside it checked. Longer than `max`, it becomes null, never cut and never a refusal, and the result names its path in `too_long`. A text holding DEL refuses the answer, like `own_text`. A query with a `json_text` field is never a page source |

**Customer phrases.** A `phrase` is what commenters wrote (one to three words or an emoji, lowercased, with mentions, links and numbers removed by the admin system, counted only where at least `k` people wrote it). The standing rule is that customer data never enters the lab, so the broker's `customer_phrases` is **off** unless the owner switches it on: each phrase is then replaced with an opaque id (`phrase-<hash>`, salted per read, so the same phrase has the same id in every query of one read and none that could be matched across reads), and the counts and which rule covers it still line up. Switched on, a phrase passes only if it is a short phrase (at most three words or one emoji, 60 characters) and, where its row has the `k_field`, at least `k` people wrote it.

Any other string is free text, which could be a person's name or words, and the answer is refused (`status: refused`, `why` the path, never the value). So a person-level row (a name, a handle, a message) can never reach a job, whatever the admin system starts returning.

## The configuration (in the lab)

The broker's `BROKER_ADMIN_CONFIG` file, per business; its credentials in `BROKER_ADMIN_DIR/<business>/client_id` and `client_secret`, which the lab's secret store fills (the lab: `admin` in the broker instance's values).

```json
{"businesses": {"acme": {
  "token_url": "https://admin.example/oauth/token",
  "mcp_url": "https://admin.example/mcp",
  "auth": "basic",
  "scopes": ["marketing.view"],
  "queries": [
    {"name": "comment_trends", "tool": "get_comment_trends", "arguments": {"days": 14}, "any_job": true,
     "shape": {"keys": ["days", "date", "comments", "replies", "total"], "dimensions": {"platform": ["instagram"]}, "max_items": 400}},
    {"name": "cost_guard", "tool": "get_cost_guard", "arguments": {"days": 1}, "seconds": 30,
     "shape": {"keys": ["spend", "usd"], "max_items": 20}}
  ]}}}
```

### More than one connection

A business may give the broker a second service client of the same admin system, with other scopes, for one tool: a funnel doctor reads `funnel_health` through a client that holds `marketing.view` and `analytics.funnel_health.view` and nothing else.

```json
"connections": {"funnel": {"scopes": ["marketing.view", "analytics.funnel_health.view"], "auth": "basic"}},
"queries": [{"name": "funnel_health", "tool": "funnel_health", "connection": "funnel", "arguments": {"window": 7}, "shape": {...}}]
```

A query without `connection` uses the business's own client. A named connection's credentials are `BROKER_ADMIN_DIR/<business>@<name>/client_id` and `client_secret` (the lab: `admin.connections` in the broker instance's values, each with its own Vault entry). Each connection logs in and opens its MCP session on its own, and one that cannot (no credentials, a refused login) fails its own queries only (`status: failed`, `why`); the read is refused only when none can log in. The job's `tools` stay `admin-read`: it gets the queries it names (or those marked `any_job`), whichever connection they use, and the broker logs into a connection only when one of those uses it.

A dimension's allowed values may include `<3`: how an admin system shows a per-segment count of 1 or 2 (k-anonymity) where a number would stand. Numbers pass anyway, so `"signUps": ["<3"]` allows a count or `<3` and nothing else.

Per query, four more keys: `seconds` (5 to 120, default 45), how long its own call may take; `any_job` (true or false, default false), whether a job that names no reads gets it ([Which reads a job gets](#which-reads-a-job-gets)); `audience` (`members`, the default, or `owners`: read only for an owners-only job); `lead` (true or false, default false), whether the business's lead may read it for a founder's own chat ([The lead's counts read](#the-leads-counts-read)). At most 24 queries a business; the broker refuses to start with more and says how many were listed.

Arguments are fixed values (numbers, booleans, short plain words). The configuration is parsed strictly: an unknown key, a non-https address, a tool name of another shape or an argument that looks like anything but a plain value stops the broker from starting.

## Page sources

A query may also feed pages ([pages.md](pages.md), "Sources"): living pages and dashboards the founders and VECTOR make. Mark it with `page`:

```json
{"name": "signups", "tool": "signups", "arguments": {"days": 7},
 "shape": {"keys": ["days", "date", "signups", "total"], "max_items": 120},
 "page": {"every": 300, "about": "Signups a day", "params": {"days": [7, 30, 90]}, "audience": "members", "min_group": 3, "counts": ["signups"]}}
```

- `every`: how often it is read for pages, 60 to 86400 seconds (300 by default); `about`: one line saying what it answers; `params`: which of the query's own arguments a page may choose, each among listed plain values that include the fixed one. `audience`: `members` or `owners`, who may see what it answers; left out, owners only. `min_group` (0 to 100) and `counts`: counts in those fields below `min_group` go out as `"<k"`; left out, the source is never read for a page (`not_allowed`). Both fail closed, so a setting written before they existed still starts the broker.
- The broker's page reader (`broker/pagereads.py`) asks the session store every 15 s which page sources pages want (opened in the last ten minutes, being made, or pinned), reads each distinct source and parameters once per interval for the whole business, and posts the readings back. Each answer is held to the query's shape exactly as above, so a person-level answer is refused whole and the page says so. At most 2,000 page reads a business a day; after that a source is `over_budget` until the next day. A read slower than 20 s is `slow`, and the page keeps its last good reading with its age.
- A query whose answer may carry customers' phrases (`phrase` in its `types`) is never a page source: the broker does not start with one marked.
- Nothing about pages lets a page or a person choose a tool or an argument outside this list: a page names `admin.<query name>` and parameters among those listed, and the broker sends nothing else.

### Another connected system, and http reads

A query on a `connection` that has its own `mcp_url` is a page source named after that connection (`studio.renders`), not `admin.`. With `"via": "http"` and a `"path"` (`/v1/counts/orders`) on a connection with an `api_url`, the broker GETs that path with the connection's token and the query's arguments as the query string, and holds the JSON answer to the same shape; `tool` then names it in the log. Scheduled jobs' reads use the same rule.

## Proposing

A business may allow one **proposing** tool (`propose` in its configuration: the tool, `per_day`, and each field's spec: `string`, `string_list`, `integer`, `boolean`, `id`, `url` with `hosts`, allowed `values`, `max`, `max_items`, `contains`, `required`). It is never one of the reading tools, and it is called by a deterministic path, never by the model:

1. A schedule with `admin-read` and `may_propose: N` (1 to 3) may end its answer with one fenced block labelled `admin-proposals`: a list of `{"arguments": {...}, "why": "one line"}`. The model calls nothing.
2. The **file job** (`agentlib/adminrequests.py`) takes the block out of the digest, checks each proposal's shape (plain values only, no comment markers) and the job's cap, lists them for people at the foot of the digest and writes them as a request block.
3. The **tick** takes a request only from a digest github-actions[bot] opened for a run of that schedule, decides each proposal once by its key (`schedule/<id>/<run>/<n>`, at most 3 a tick), and Act writes its line in the `Admin proposals <yyyy-mm>` ledger before anything is sent.
4. The tick's tracker step sends them to `POST /v1/admin/propose` with the tick's identity token. The **broker** checks every field against the tool's spec (an unknown field, a value not allowed, a link to another host, a missing required field: refused, and the result names the field, never the value), sends each key once, keeps its own `per_day`, and calls only the configured tool. A failure is a warning on the tick, never a retry loop.

The admin system keeps its own rules on top (for example: saved switched off, create-only, a limit on how many wait for a person).
