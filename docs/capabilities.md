# A company's capability card

Every ghost, scheduled job and VECTOR is told what its company has: each connection and how it stands, each named read with a plain sentence on what it reads, each act with what it changes and what it costs. One list, built by the account broker from the lab's configuration (`broker/capabilities.py`). Nothing of it is written in a prompt file, so a read or an act the lab adds is on the next run's card without any prompt being edited.

## What is on it

| Kind | Where it comes from | What it says |
| --- | --- | --- |
| `connection` | the Connections catalogue ([connections.md](connections.md)), the same rows the Connections screen shows | its name, its state (connected, needs signing in again, …), what it may do (read, write, act), and its sentence; the admin row and each product tool's row now name their reads and acts instead of counting them |
| `read` | each query of the business's admin system ([admin.md](admin.md)) and each Google Workspace read ([google.md](google.md)) | its name, `about` (below) or a sentence made from its shape, the fields it reads, who gets it (`any_job`, `named`, `owners`), and its cost (free: no budget) |
| `act` | each act of the business ([tools.md](tools.md)) | its name, what it makes, through which connection, whether it goes outward, the fields a run may set, its cost (a call's price, its connection's budget and what is left this period) and whether it can run now |

Never a host, a tool's real name, a fixed argument or a value.

**A sentence for a read.** A query in the lab's `BROKER_ADMIN_CONFIG` may say what it reads in `about`, one plain line of at most 200 characters:

```json
{"name": "signups", "tool": "signups", "arguments": {"days": 7}, "about": "Sign-ups per day for the last 7 days, by plan.", "shape": {...}}
```

Without it, the card says "Reads `signups` from the business's admin system: aggregates only (date, signups)."

## Given, and not given

The card lists everything the company has; each run's prompt marks what that run was given:

- **A scheduled job** (its observe job reads the card with its identity, `POST /v1/capabilities`, body `{"schema": 1}`, and hands it on sealed as `card`; the model job's prompt carries it): its admin reads are those it names in `admin_reads`, or those marked `any_job` when it names none (owners-only reads only for an owners-only job); its Google reads are those its `tools` list; every act when it may ask for acts (`may_create`). A job without any read tool has no observe job, and so no card yet.
- **A ghost's run** (`GET /v1/session/capabilities` with the run's session grant, before the model starts): every act when its ticket allowed acts. A ghost reads no admin numbers.

The prompt's block has three parts: given to this run, exists but not given, and the connections. The words tell the model to use only what it was given, and to name what it needs (by its name on the card) rather than work around it, so a person can give it to the job or the ticket.

## The routes

| Route | Who | Answer |
| --- | --- | --- |
| `POST /v1/capabilities` (main port) | a schedule's observe job, by its identity token, once per token | `{"schema": 1, "business", "entries": [...]}` |
| `GET /v1/session/capabilities` (the session grant's port) | a ghost's run, VECTOR's desk, any session grant | the same, with `this_run`: the grant's acts, its Google accounts, its purpose and kind |

Each answer is one log line: the route, the business and how many entries, never their words.

## Still to come

- VECTOR's own prompt (the lead, `lead/`, and the desk, `desk/`) reading the session route; the route is there.
- A `bromigos` command showing the card by name: the command line lives in the platform repository. The Connections screen already shows the reads and acts by name in each row.
- The sandbox manifest for the reviewer's prompt (services, browser, reachable hosts in the shell), so it asks only for evidence the shell can produce.
