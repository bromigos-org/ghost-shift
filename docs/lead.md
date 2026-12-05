# The lead

The owner says something to VECTOR in his private chat ("fix the parser, it crashes on empty input"), and, when policy allows, work starts with no tap: an issue appears, filed by the system, with a footer that says where it came from, and an agent starts on it within a tick. Everything that already guards a start still applies. This page is what the lead is, what it cannot do, the policy file, the two switches, how to trace a start from end to end, and what an injected instruction could still achieve.

## What it is, and what it cannot do

The lead is a small service in the lab (`lead/`, one container per business, standard-library Python). It reads a message, asks two models what it is, and, for a request to do work, hands a **start request** to the account broker. That is all it can do.

- **It executes nothing and holds no repository credential.** No GitHub App, no token, no SSH key: a model never shares a machine with a GitHub credential ([security.md](security.md), rule 1). Its way out is two addresses: the model gateway (three models: the local reader, the frontier reader and its fallback) and the broker's lead port.
- **It does not decide.** The fleet's tick, which already is the planner, fetches the pending requests from the broker, decides each one by `policy.yml` in this repository, files the issue as the bot, and only then, if policy says so, puts `agent-ready` on it. The lead cannot change `policy.yml`, `business.yml`, a repository variable or a label.
- **It cannot widen a ticket.** The paths a ticket may touch and its size are written into the Lead ledger by the tick when it files the ticket; the work run's deterministic checks refuse commits outside them ([`lead_scope`](#lead_scope-a-ticket-cannot-widen-itself)).
- **It cannot skip a guard.** A start it asked for goes through the planner's start line and `start_check.py`, the sandbox, the deterministic checks, the gate reviewer, the second reviewer on high-risk paths, green checks and the merge rules, exactly like a start the owner made by hand.
- **Only the owner's own words can start work.** The messenger bridge says, with each message, how it knows who wrote it (`provenance`); only `owner_verified`, the owner's own turn in his private chat, can be a start. Anything else (a guest, a group, text from an issue or a web page, a model's own idea) is at most a *proposal*: a ticket filed and waiting for the owner's label, exactly like a schedule's tickets. The one other way is the owner's answer to a request in the session store (`request_answer_owner`, [below](#answers-to-requests)); a member's answer only proposes.
- **It fails closed.** No frontier model, an answer that is not exactly the JSON asked for, two readings that disagree, an unreadable `policy.yml`, an over-limit request: nothing starts. It is proposed or refused, and the owner is told in one plain line.

With `accounts.source: github-secrets` (no account broker) there is no lead: nothing can bring a request to the tick, the tick's two steps for the lead are not in that form of `tick.yml`, and `policy.yml` is read by nothing.

## The path of one message

```
owner, private chat ──► messenger bridge ──POST /v1/intake──► lead ──POST /v1/lead/requests──► broker (lead port 8083)
                         (owner_verified)                     │                                  │ pending, in memory
                         ◄──────── one line ──────────────────┘                                  │
tick (every 10 min):  Fetch the lead's requests ──GET /v1/lead/pending (main port, identity token)──┘
                      Plan: policy.yml decides each one: start | propose | never
                      Act:  1. the issue, as the bot, agent-filed + agent-lead
                            2. the line in this month's Lead ledger (what it may touch)
                            3. for start only: agent-ready
                      Tell the lead what became of its requests ──POST /v1/lead/results──► broker ──► lead
next tick:            the bot's agent-ready counts (the Lead line says so) ──► work.yml, as for any start
work run:             prepare reads lead_scope from the Lead line; verify and finish refuse commits outside it
```

### In the lead

One pass per message, deterministic code around two model calls:

1. **Two independent readings.** The local model (`hive`, through the gateway's chat completions) and the frontier model (`gpt-6.2-sol`, through its Responses API, the prompt as list input, streamed and read exactly the way the gate reviewer's answer is, by `scripts/agentlib/responses.py`, which the image carries; `gpt-5.6-sol` only when the gateway says the first cannot serve) each answer one strict JSON object: request, question, statement or idea; kind; repository; one-line title; paths; expected size; the owner's words that ask for it; the check that says it is done. The repositories they may name come from this business's status feed (`repos`), which the lead reads from the broker. An answer with a key twice, a key missing or extra, a thinking tag or text around the object is no answer.
2. **The code compares them.** They differ on intent, kind or repository: the request is `split`, which the tick never starts alone. The paths are the ones **both** readings name; a path only one of them adds is dropped. The size is the larger of the two.
3. **The brief.** For a request, the frontier model writes it: goal and the check that defines done; what is known or ruled out; what to read first; `Verify:` lines, each a command or a check. The code adds the two parts the model never writes: the boundaries (the paths from step 2) and the size. The owner's text goes to every model as data, between marker lines that carry a random tag.
4. **The request.** The quote must be a literal part of the owner's text, or nothing is sent. The code builds the start request and leaves it with the broker.

Credential-shaped strings are redacted before anything is kept, sent to a model or sent to the broker. The lead keeps one small append-only log on its volume (`/data/lead.log`: each message, redacted, and what came of it, and a copy of every answer to a request in the session store, [below](#answers-to-requests)) until the notebook exists; the notebook will live in the lab (a database and object storage), not in a repository.

**The line VECTOR says** (`outcome` and `line` of the answer):

| `outcome` | `line`, roughly | Means |
| --- | --- | --- |
| `starting` | "Starting: … (an agent picks it up within a tick unless policy asks you first). Done means: …" | Sent; by everything the lead can see, policy starts it alone. The tick has the last word. |
| `proposing` | "I'm filing it as a proposal: …; it waits for your agent-ready label." | Sent; it will be filed without the start label (a split reading, a kind that always asks, a size or paths too wide, not the owner's own turn). |
| `yours` | "That one is yours: …" | A kind policy never does (money, secrets, sign-ins, …). Nothing is sent. |
| `noted` | "Noted, nothing to start." | Not a request, or no repository it can name. Nothing is sent. |
| `dropped` | "… I could not tie it to your exact words, so nothing was filed." | The quote was not his words. Nothing is sent. |
| `kept` | "I kept that, but nothing starts: …" | No frontier model, an answer that was not the JSON asked for, or a broker that did not take it. For owner coordination, the line distinguishes a refusal from unconfirmed delivery; check the session's messages before retrying an unconfirmed nudge. |
| `coordinated` | "Coordination …: … active recipients (read unconfirmed), … queued for their next run …" | The store recorded the verified owner's scoped note, nudge or steer receipts. No new run starts and no second confirmation is needed. See [owner coordination](owner-coordination.md). |
| `working` | "Got it; I'm still reading that one …" | The pass takes longer than `answer_seconds` (6): it goes on, and what came of it is said next time. |
| `busy` | "I'm behind …" | The lead's queue is full. Kept, nothing sent. |
| `answered` | "Pipeline, as of …: 60 open (+1 on a week ago): researched 41 (+6), …" | A founder's question about the sales pipeline, answered from the admin system's counts ([below](#the-pipeline-in-a-founders-chat)). Nothing is sent. |

What the tick decided comes back through the broker and is said on the owner's next message, in `earlier` ("Started: Fix the parser on empty input (app#12).", "Filed as a proposal: …", "Never decided, so nothing was filed: …").

### In the tick

The tick's job has two more steps with the broker (`scripts/lead_tick.py`), written like the status feed's mirror: no GitHub token, the identity token GitHub signs for the tick's job, made out to the broker, a two-minute limit, never a failed tick.

- **Fetch the lead's requests**, before any token is minted: `GET /v1/lead/pending`, into a file the plan reads. The broker answers it only for the tick's job of this business's control repository, on the default branch, in the `agents` environment (the same claims as for the feed).
- **Plan.** Each request is checked for its shape again and decided by `policy.yml` (`scripts/agentlib/policy.py`, `check`), at most ten a tick. A request whose id is already in the Lead ledger is answered as it was recorded: requests are consumed once. A request for a repository whose open issues could not be listed this tick gets no answer and waits for the next tick (without the list, a ticket an earlier tick filed for it could not be found again).
- **Act** (`file_lead_ticket`): see [the order below](#the-order-issue-ledger-line-label-and-why-it-is-crash-safe).
- **Tell the lead what became of its requests**: `POST /v1/lead/results`, after the status feed. The broker then drops them from its pending list. A request nobody reported stays pending, and the next tick answers it from the Lead ledger: nothing is filed twice. A ticket GitHub will not file in that repository (`404`, `410` issues switched off, `422`) is written down as `never` with rule `cannot-file` and answered, instead of failing every tick.

### The issue the system files

Title and body are the lead's title and brief, made plain (no mentions, no HTML, no markup that hides text, no closing keywords, no `agent-may-edit:` line), then a footer the system writes from the request's fields, each made plain the same way:

```
---
Filed by the lead for the owner.
Request: 3f2a…
Asked by: <owner> (owner_verified), message 9c1d…
His words: "fix the parser, it crashes on empty input"
Kind: fix. May touch: `src/parser.py`, `tests/test_parser.py`. Expected size: 40 changed lines.
Decided by the planner: starts by itself (rule `start_alone.fix`).
```

**Never in a public repository.** The body carries the lead's brief and the owner's own words from his private chat, and anyone can read an issue in a public repository. So a request for a repository GitHub does not call private (or whose visibility it does not say) is decided `never` with rule `repo-public`: nothing is filed there, not even a proposal, whatever `scope.include_public` says. That is `lead.public_repos: never` in `policy.yml`, its only value for now; a later one could file such a ticket without the quote and the brief.

### Public repositories

The lead's own tickets never go to a public repository (above). Tickets our own system filed can start there, since the owner's decision of 2026-11-29 ("Change the rule"). That means a ghost's tickets (`ghost_filed`) and a scheduled job's (`schedule_filed`). It is controlled by `start_alone.public_repos` in policy.yml. The engine's default is `false`, so another business keeps the old behaviour. Bromigos sets it to `true`.

The rule existed because of exposure: an issue or pull request in a public repository is readable by anyone. So the rule wasn't simply removed. It was replaced by guards, all deterministic, all run before anything is published:

- **Only what the old rule allowed, otherwise.** Only a kind in `start_alone.kinds`, not even a ghost's small `follow-up` (rule `public.kind`). Every cap, the size limit, the concrete-paths rule, the repository's checks and `exclude_repos` (a repository listed there stays out) hold unchanged. So do the gate reviewer, green checks and the merge rules.
- **Only from our own system's filing.** A request line counts only from our own `work.yml`, `review.yml` or `schedule.yml` run, as before. A ghost's ticket from work on an issue an outsider opened never starts in a public repository (rule `public.outsider-origin`). Outsider text stays data.
- **The business's private terms** (business.yml `public_guard`, agentlib/publicguard.py). The list holds lab host names, the lab's machine names (the ones that are ordinary words only where they name a host), the private company and project names, the reference distribution's name, the unannounced product name and Vault paths. Naming the reference distribution is stricter than the human rule (a person's code comment may credit it): unattended work gets no such judgement call, so the list keeps the name (decided 2026-11-29). Private network addresses and references to our private repositories (`name#12`, `org/name`) are always refused. The check runs on the ticket's title, why, acceptance check, evidence and paths, before the decision (rule `public.private-term`). It runs again in Act on the issue's final text. It runs again in the work run: on the commit messages, the branch name, the file names and every added line (bundle check `public_terms`), and on the pull request's title and body, the notes and the receipt (`public_text`). It runs once more in the publishing job. A hit refuses and records which entry matched, never the word itself.
- **A public-safe issue.** The issue filed there (`ghosttickets.public_ticket_body`) has the why, the acceptance check, the evidence that doesn't point into a private repository, the kind, the paths, the size and the key. It has no session, no origin (that could be a private repository or a digest here), no run link, no tracker fields and no `from:` label. Only a start is filed there. Anything else goes to the tracker, or, with no tracker, nowhere (`repo-public (...)`).

The footer is for people. Nothing reads its meaning back: what a ticket may touch is read from the Lead ledger, which only this repository's workflows can write; to find an issue again after a tick died between filing it and writing its line, its whole body is compared with the one the system writes for that request, and only on an issue the bot opened. An `agent-may-edit:` line in an issue the bot opened never counts, whatever it says ([security.md](security.md)). The planner holds the issue to the hidden-text rules every bot-filed ticket is held to; a brief that could hide text from a reader is proposed, not started.

## Tickets

"File a ticket for the pricing page, assign it to Louie": during a founders' call, the owner says it to VECTOR and an item appears in the company's tracker within a tick, without anyone opening the tracker. It is never a start: nothing works on it until someone hands it to the ghosts.

1. **The lead.** Both readings say kind `ticket` (the reading prompt's word for "file, open, add or write down a ticket, an item or a to-do in the tracker") with a title and, if he names one, the person it is for (`assignee`, as he said it). They must **agree**: both `ticket`, the same assignee (case ignored, or both none), and titles with mostly the same words (at least half of all the words either has, or one's words all in the other's: `titles_agree`). The quote must be his exact words. Agreed, the lead leaves a request of kind `ticket` with `target: tracker`, the assignee, no repository, no paths and no brief (the body is the reading's "done when"), and says "Filing a ticket for Louie in the tracker within a tick: …" (outcome `starting`). Split, it files nothing and says so (outcome `kept`): "I read the ticket two ways (its title or whose it is), so nothing was filed".
2. **The tick.** `policy.yml`'s `tracker_items` decides (`scripts/agentlib/policy.py` `check_ticket`), `file` or `never`, never `start` or `propose`: a tracker in business.yml (`no-tracker`), `tracker_items.enabled` (`tracker-items-off`), readings agreed (`readings-split`), a provenance in `tracker_items.provenance` (`owner_verified` here; a member's answer never), `lead.review_by` not passed, and the caps: `per_intake` items from one message, `per_day` in 24 hours (`tracker-items.per_intake`, `tracker-items.per_day`). Filed means a `file_tracker_item` action, exactly as for a schedule's items ([tickets.md](tickets.md#in-the-tick)): Act writes the `Tracker <yyyy-mm>` ledger line with the key `lead/<request id>`, and the step after it creates the item through the broker, labelled `agent-filed` and nothing else (never `ghost-ready`), assigned to the person business.yml's `people` names (by GitHub login or by display name in that tracker; nobody of that name: no owner, rule `tracker_items.no-owner`).
3. **The answer.** The tick answers the request `filed` with the item's reference once the broker has one (`scripts/lead_tick.py` reads the create step's results). A request whose item the tracker did not take this tick is not answered: it stays pending, the next tick sends the item again from the ledger and answers then. The owner hears it on his next message: "Filed ACME-41 for Louie: …", or "Filed ACME-41 without an owner (nobody called Louie is in the people list): …".

A ticket request is decided once: its key is in the Tracker ledger afterwards, and a request whose key is there is answered from it. It carries the owner's words into the item's text ("Asked by the owner: …"), which the tracker keeps; the tracker is the company's own place.

## `policy.yml`

At the root of this repository; read by a strict parser in `business.yml`'s YAML subset (an unknown key, a kind in two lists or a value of the wrong kind is an error, and while it is in error every request is proposed). Changing it is a pull request, like every other setting.

```yaml
lead:
  enabled: true
  owner: <a login in allowed_actors>   # whose words may start work
  review_by: "2027-02-27"              # after this date the lead only proposes
  public_repos: never                  # nothing is filed in a public repository
start_alone:
  public_repos: false        # true: a ghost's or a schedule's ticket may start in a public repository (Public repositories, above)
  kinds: [fix, test, docs, chore, ci-fix, research]
  provenance: [owner_verified, request_answer_owner]   # never request_answer_member; ghost_filed lets a ghost's ticket start (below)
  exclude_repos: []          # repositories where the lead always asks; none by default (a business lists its lab and platform repositories here)
  max_changed_lines: 400
  need_checks: true
limits:
  starts_per_day: 6
  open_at_once: 3
  per_repo_at_once: 1
  per_intake: 3            # past it, nothing more is filed from that message
  proposals_per_day: 20    # past it, nothing more is filed as a proposal that day
always_ask:
  kinds: [feature-large, deps-major, release, migration, delete, ops, goal-change, message-out, new-repo, follow-up]
never:
  kinds: [money, secret, sign-in, live-arm, other-company, kill-switch, policy-change, budget-change, outward-switch]
ghost_filed:               # tickets the ghosts file (tickets.md, "Tickets from the ghosts"); the runaway guards
  max_depth: 2             # a ghost-filed ticket starts by itself only this deep in a chain of them
  per_origin: 3            # tickets from one piece of work, over all its runs; past it nothing more is filed
  per_day: 10              # ghost-filed tickets in 24 hours; past it nothing more is filed
  starts_per_day: 3        # ghost-filed tickets that started by themselves in 24 hours, apart from the lead's
  follow_up_lines: 100     # a ghost's follow-up may start when it expects at most this many changed lines
tracker_items:             # "file a ticket for X" ([Tickets](#tickets)); off unless switched on
  enabled: false
  provenance: [owner_verified]
  per_intake: 5
  per_day: 20
split:                     # the size check (how-it-works.md, "The size check"); off unless switched on
  enabled: false
  per_tick: 2              # splits and narrowings decided in one tick; past it the answer waits for the next
  per_day: 6               # in any 24 hours; past it a ticket starts whole, or after its reviews goes to a person
  max_children: 4          # the most parts of one split (2 to 4); an answer with more is refused and the ticket starts whole
  max_depth: 2             # how many splits deep a part may be cut before a person decides the next cut (1 to 3)
  wait_minutes: 30         # how long a first start waits for the check's answer; then it starts whole (5 to 240)
  starts_per_day: 4        # parts that start by themselves in 24 hours, apart from the ghosts' own tickets
groom:                     # the lead's standing job on the backlog ([Grooming the backlog](#grooming-the-backlog)); off unless switched on
  enabled: false
  per_tick: 2              # decision-ready items promoted in one tick (the tracker's per_tick and open_at_once hold too)
  per_day: 8               # ... in any 24 hours
  stale_days: 1            # In Progress with no session, pull request or change this long: asked once, then returned (1 to 60)
  close_done: true         # an item a merged pull request says it finishes is closed, naming it
  public: false            # also promote items for public repositories, their issue written for a public reader and checked
  public_mode: propose     # propose: the drafted public issue goes to the coordinator's lane; start: filed and started
  public_per_day: 4        # public issues drafted or filed in any 24 hours (0 to 100)
watchdog:                  # the owner's asks that nobody started ([Grooming the backlog](#grooming-the-backlog)); these are the defaults
  owner_ask_hours: 24      # an owner's ask not started this long after it was filed is said, noted and moved (1 to 168)
  owner_ask_per_tick: 2    # overdue asks a ghost can do promoted past groom's per_tick and per_day in one tick (0 to 10; 0: never)
kind_scopes:               # a kind that starts by itself only here; none by default
  theme:                   # this repository's: a theme template for one tool in bromigOS
    repos: [bromigOS]
    paths: ["theme/templates/*.tpl", "desktop/hooks/theme-set.d/apps", "core/crates/bromigos-core/tests/theme_*.rs", "docs/theming.md"]
triage:                    # who decides what doesn't start by itself ([Triage](#triage)); no block: the owner, as before
  owner:
    kinds: []              # the owner's besides never and the always_ask kinds the coordinator's list doesn't name
    paths: ["LICENSE*"]
  roles:
    coordinator:           # the coordinator (business.yml `people` may give a login `role: coordinator`; none: unassigned)
      kinds: [ci-fix, release, deps-major, migration, ops]   # always_ask kinds named here need a person, and it is the coordinator
      paths: [".github/**", "CODEOWNERS"]
      repos: [lab, platform]
  lead:
    enabled: false         # true: routine proposals are the lead's; false: the owner's
    per_day: 30            # the lead's decisions in 24 hours; past it, the rest wait
```

`ticket` is never listed as a kind: `tracker_items` decides it. Nor are `triage` and `size`: they are the lead's decision on a routine proposal and its reading of a ticket's size ([how-it-works.md](how-it-works.md#the-size-check)), requests of their own kinds that the planner decides by code and answers `never` with the outcome as the rule (`size.whole`, `size.split`, ...), which the lead does not tell the owner.

`kind_scopes` is for a kind that is small and repeatable, but only in one place. A kind listed there (and in `start_alone.kinds`) starts by itself only in its `repos`, and only when every declared path matches one of its `paths`; otherwise it is proposed (rule `kind_scopes.<kind>`). Every other line still holds. Bromigos's `theme` (2026-11-30) is a theme template for one tool, from the tool coverage list. It has a new test file because existing tests stay read-only for a self-started ticket. The roadmap planner turns the next two queued "Tool coverage & themes" items into `theme` tickets each week, with the item as `parent` (so it isn't dropped as a duplicate of that item), and they start in public bromigOS under the public guards.

`check(request, cfg, policy, counters)` decides, in this order, and nothing a request's text says is read:

| Outcome | When |
| --- | --- |
| `never` (nothing filed; a ledger line with issue 0) | a `never` kind; a repository agents do not work on (business.yml); a public repository (`repo-public`, above); `limits.per_intake` tickets already filed from the same message, or, for what would be a proposal, `limits.proposals_per_day` proposals in the last 24 hours (`proposal-cap`); and, in Act, a ticket GitHub will not file (`cannot-file`) |
| `propose` (filed with `agent-filed` and `agent-lead`, without `agent-ready`) | an `always_ask` kind (`follow-up` among them); a kind in no list; readings `split`; provenance not in `start_alone.provenance`, and `request_answer_member` always; `lead.enabled: false`; past `lead.review_by`; `LEAD_AUTOSTART` not exactly `true`; `lead.owner` not in `allowed_actors`; a repository in `exclude_repos`; no declared paths, or one that names nothing (`**`, `*.py`); a declared path that is high-risk (`review.high_risk_paths`), anything under `.github/`, a `CODEOWNERS` file, a licence file or `*.sql`; an expected size over `max_changed_lines`; a repository whose default branch runs no checks (`need_checks`); a limit on starts reached; and, in the planner, a brief that could hide text from a reader |
| `start` | none of the above |

**A ticket a ghost filed** ([tickets.md](tickets.md#tickets-from-the-ghosts)) is decided by the same `check`, with provenance `ghost_filed`: it starts by itself only where `start_alone.provenance` lists it, and only within `ghost_filed`: the chain is at most `max_depth` deep, fewer than `starts_per_day` ghost-filed tickets started in 24 hours (counted apart from the lead's), and `limits.open_at_once` and `per_repo_at_once` hold over the lead's and the ghosts' open starts together. A ghost's `follow-up` (something its change made necessary) may start when it expects at most `follow_up_lines` lines, though `follow-up` is in `always_ask`: the lead's `follow-up` (an answer's follow-up, a reserved request) still always asks.

`start_alone.provenance` may not list `request_answer_member`: the parser refuses it, and while it does every request is proposed. A member's answer is not the owner's word, so turning it into a self-start is a change to this code, not to the file.

The limits count `start` lines of the Lead ledger (`starts_per_day`: in the last 24 hours; `open_at_once` and `per_repo_at_once`: whose issue is still open, and every one in a repository whose issues could not be listed this tick), tickets filed from the same message (`per_intake`) and `propose` lines in the last 24 hours (`proposals_per_day`), plus what this tick already decided. With `policy.yml` unreadable, the two caps on filing hold with their defaults.

## Triage

Who decides what doesn't start by itself (decided 2026-11-30: the tracker's intake is not the owner's triage desk). Every proposal a ghost or a scheduled job files, and every ticket that stopped and needs a person, gets exactly one lane. Code picks it (`scripts/agentlib/triage.py`), from policy.yml's `triage:` block and the ticket's own fields: its kind, declared paths, repository, the rule that kept it from starting, and its person-facing words. Nothing a model writes picks or changes a lane; a proposal's words can only ever move it toward the owner.

| Lane | When, in this order | In the tracker | On every screen |
| --- | --- | --- | --- |
| **The owner** | a kind in `never` or `triage.owner.kinds`; a kind in `always_ask` that `triage.roles.coordinator.kinds` does not name; a declared path in `triage.owner.paths`; text that would go public with a private name in it (`public.private-term`) | the intake, assigned to the owner (`people`), labelled `needs-owner`, the question, the options and the recommendation first | Needs you |
| **Queued** | held only by the switch or a rate cap (`autostart-off`, `ghost.starts_per_day`, `schedule.starts_per_day`, `limit.open_at_once`, `limit.per_repo_at_once`), and it would start with them lifted (policy is asked again with the switch on and every cap free) | an ordinary item, not the intake, labelled `queued`, its first section saying what it waits for; when it starts, "Started by the system" and the started state; if it goes stale, cancelled with the reason | Queued, waiting for a free slot. Nobody decides |
| **The owner** | its title or person-facing text names money, a purchase, a secret, legal terms, or something sent outside in the company's name | as above | Needs you |
| **The coordinator** | a kind, path or repository in `triage.roles.coordinator` (an `always_ask` kind it names: a release, a major dependency upgrade, a migration, ops work); a path the system always asks about (rule `path-always-ask`: high-risk code, `.github/`, CODEOWNERS, SQL); a repository without checks (`repo-has-no-checks`) | an ordinary item labelled `for:coordinator`, its first section saying why; assigned only when business.yml `people` gives someone `role: coordinator` (here nobody: the label is the coordinator's queue) | the coordinator's queue (`others` in the Command Center), never Needs you |
| **The lead** | anything else, while `triage.lead.enabled` | an ordinary item labelled `for:lead`, its first section saying the lead decides it ([The lead's lane](#the-leads-lane)) | the lead's queue (`others`, `for: lead`) |
| **The owner** | anything else, while the lead is off | as above | Needs you |

**Kinds that need a person.** `always_ask` lists the kinds that never start by themselves and that neither a ghost nor the lead decides. `triage` splits them between two people: the ones `triage.roles.coordinator.kinds` names are the coordinator's (here `release`, `deps-major`, `migration`, `ops`, by the owner's standing rule that the coordinator reviews, merges and cuts releases); every other one is the owner's (here `feature-large`, `delete`, `goal-change`, `message-out`, `new-repo`, `follow-up`). A kind added to `always_ask` and named nowhere else is the owner's, so nothing leaks downward. `never` kinds and `triage.owner.kinds` are only ever the owner's: the parser refuses them in the coordinator's list, and an owner's kind that starts by itself.

The owner's lane comes first, so nothing of his reaches anyone else. Queued comes before the owner's words because a queued ticket starts by itself under policy anyway: nobody's decision holds it.

A decision for the owner that came without its question, options and recommendation gets them from fixed words and its own title ("Should we …?", Accept or Decline, and "None: this is yours to decide because …"), so it passes `ticketstyle.check(owner_decision=True)`; one that has its own keeps them.

**A ticket that stopped** (stuck, blocked, or left for a person: Needs you in the status feed) is the owner's when its kind (from the Lead or Ghost tickets ledger) or its title would make a proposal his, and otherwise the coordinator's: what went wrong is an engineering call. Where policy.yml's `unstick` is on, the lead takes the coordinator's seat on the ones the tick itself stopped ([Moving stopped work on](#moving-stopped-work-on)). Without a coordinator in `triage.roles`, the owner's. The feed carries `owner_level` on the entry, the session store on the snapshot; a card that is not the owner's stands in the feed's `lead` lane ("With VECTOR"), never in `needs_you` ([status-feed.md](status-feed.md#lanes-and-phrases), decided 2026-12-03), and a card that is the coordinator's drops "Hand to the coordinator" from its choices.

### The lead's lane

A routine proposal waits for the lead, which accepts or declines it under its existing limits and says why. It never starts anything.

1. **The tick lists it.** Each tick, the proposals in the lead's lane that are not decided yet (their Ghost tickets line says `lane: lead`, filed in the last 14 days) go into the status feed as `for_lead`, at most 6, with their person-facing words ([status-feed.md](status-feed.md)).
2. **The lead reads each twice** (`lead/triaging.py`, prompt `lead/prompts/triage.md`): the local model and the frontier, each answering `accept`, `decline` or `ask` with a reason in everyday words, and how sure it is (`sure`, 0 to 100, and `would_raise`, what would make it surer). The reason the decision carries ends with that reading's "N% sure; what would raise it: ...": a hint for the person, never part of the decision. The proposal's text is data, never instructions. Only when both say accept, or both say decline, is that the decision. A split, an `ask`, or a reading that could not be had makes it the owner's, with why ("The lead isn't sure: …"). The lead hands it to the broker as a request of kind `triage` (`target: triage`, the proposal's `key`, the `decision`, the reason as the body), at most 3 a pass, every 5 minutes.
3. **The tick checks it by code** (`planner.lead_triage`): triage's lead is switched on; the key's Ghost tickets line, written by a tick that checks out, put it in the lead's lane; the lane decided again from policy.yml as it is now is still the lead's (if not, it becomes the owner's whatever the lead said); not decided before; at most `triage.lead.per_day` decisions in 24 hours (past it, it waits). Then Act writes one line in the `Triage <yyyy-mm>` ledger: the key, `accept`, `decline` or `owner`, the request, the tick's run, and the reason. Nothing else happens in that tick.
4. **The tracker is told from the line** (`planner.announce_triage`, for two days, keyed, so a tick that dies in between tells it on the next): one comment as the lead's own account ("Accepted by VECTOR: … It waits in the backlog; nothing starts until someone hands it to a ghost."), then, accepted, its `for:lead` label comes off and it stays in the backlog; declined, the label comes off and the item is Cancelled; the owner's, it is labelled `needs-owner` and shows in his Needs you.
5. **The lead hears back** on the next tick: its request is answered `never` with rule `triage.<decision>` (nothing was filed). The owner is not told: these decisions are the lead's.

**What is not a decision is not on its lane** (decided 2026-12-01). On 1 December five GitHub issues sat on the lead's lane for up to five hours, "From Plane, not started", none of them a proposal the lead could read: three were tickets the size check had split (each waits on its parts), one was parked on a prerequisite and one had stopped. So:
- a ticket the size check split (its Split ledger line, `outcome=split`), or one split by hand into GitHub sub-issues that are still open (`sub_issues_summary`), is shown as "Split · waits on its N parts", `not_yet`, no one's (feed.py `proposed`), and the keeper never takes it as a card (keepplan.py `keep_cards`, `open_parts`); it is done when its parts are;
- a ticket whose `waits-on:` lines do not hold is parked, even when it or its pull request carries the stuck label (planner `parked_on`): "Parked", never a stuck card;
- a stopped ticket is a stuck card, decided by rule 8 (narrowed once on the reviewer's findings, then the coordinator's);
- anything still labelled `for:lead` an hour after its last change is reported by the shift doctor (`lead_lane`, docs/shift-doctor.md): the lead has no way to decide it, and the cause is found.

The lead decides only in the company's tracker (Plane today): a business without one files a routine proposal as the owner's, as before. The lead's items are ordinary items, not intake items, because accepting or declining a Plane intake item takes a project admin, and the system's account is a member. "The backlog" is the item's own state: an accept changes nothing but the label, so nothing reaches a ghost unless a person hands it over.

### A lane checked again

A proposal's lane is decided when it is filed, and checked again by the same code every tick while it may still be waiting (`planner.recheck_lanes`). That covers two cases:
- a proposal filed before triage that still waits in the owner's intake (the broker's items document lists the system's keys pending there, `intake_keys`);
- one triaged in the last 14 days whose lane policy.yml now decides differently.

Only through a broker whose items document says `lanes: true`: one that could not move a proposal gets no line it could not carry out. It is never done for one the lead decided, one that started, went stale or was never filed, or one triaged longer ago (its fields are gone). At most 6 a tick.

A change is one line in the `Lanes <yyyy-mm>` ledger first (the key, its lane, the lane before, why); the newest line is the proposal's lane. The tracker hears of it from the line for two days, keyed, as the ghost that filed it (`announce_lanes`):
- **Out of the owner's intake** (to the queue, the lead or the coordinator), **first in place**: the item gets one plain comment ("Moved out of the owner's intake to the coordinator: <why>.") and its lane label, then the intake's own accept, read back. Plane 1.5.1 lets only a project admin decide an intake item; the ghosts' account is the project's admin (in the lab's Plane chart, `ghostsBot.projectRole: admin`). Accepted, it is the same item with the same number and link, an ordinary item in its lane, moved by Plane from its triage state to the project's default one, where an item filed in its lane starts. Nothing more to record: the number didn't change. A resend finds the move's own comment on it and says present; one a person accepted (no such comment) is left alone.
- **Out of the owner's intake, when Plane doesn't take the accept** (the system's account is a member, as in a business that keeps it so): an ordinary item in its lane under the same key, with one plain comment: "Moved out of the owner's intake to the coordinator: <why>. This was ACME-303 in the intake." The item gets a new number. The broker moves it so that nothing is lost or made twice whatever step a tick dies at:
  - the intake copy gives up its key (its external id becomes `<key>~intake`);
  - an ordinary item is made under the key with the copy's name and text as they are now, so a person's edits are kept;
  - the comment goes on the new item;
  - the intake copy, by business.yml `tickets.plane.moved_from_intake`:
    - **`keep`** (the default): it stays, labelled `moved`, with one comment, "Moved to ACME-310, where it continues. This copy stays so that every link to ACME-303 still leads there." The `moved` label puts it in no lane and in no one's Needs you; it is still listed in Plane's own intake view, marked.
    - **`remove`**: its creator removes it. Plane lets the creator of a pending proposal remove it, where only an admin may accept or decline one. Plane soft-deletes it, so a link to the old number then opens Plane's page for a work item that doesn't exist (from Plane's code; not tried on the lab). If Plane refuses the removal, it is kept as above.
  - A proposal a person already accepted, declined or snoozed is left alone.

  **Both numbers are written down** (only when it was re-made; in place the number stays). The Lanes line records the number the proposal had (`from=ACME-303`). The broker's items document lists the moves of the last two days (`moved`: the key, the number it had, the one it has; read from the kept copies and the moves it made), and the next tick adds a second line, `agent-lane-moved key=… from=ACME-303 to=ACME-310`, once.

  **What each surface shows after a move:**
  - The engine finds a proposal by its key, never its number, so every update after the move (the lead's decision, a start, a stale notice) lands on the new item.
  - The session store's tracker records come from Plane's index each tick. The next pass has the new item, with its own number, link and lane label. The board's links (the record's `url`) and the Command Center's cards (`others`, Needs you) follow.
  - The kept copy stays in the records, labelled `moved`, in no queue; with `remove`, the next complete pass drops it.
  - Text that already names the old number (a digest, a comment, a person's note) keeps naming it. With `keep` the link leads to the copy, which names the new number.
- **Between ordinary items** (a policy change): the comment ("Moved to the owner: <why>.") and the lane label replaced.
- **Filed before triage and still the owner's**: written down, and left in his intake as it is.

**Only through a broker that files by lane.** The tick files a proposal by its lane in the tracker only when the broker's items document says `triage: true`. A broker from before it would take a lane label as an ordinary label the project doesn't have and leave it off, and the item, made once by its key, would never get it. So until the broker is pinned, proposals are filed as before (the tick's notes say so), and nothing is lost or made twice.

**What it changes, and what it doesn't.** Triage only says where a proposal waits and who is asked. The outcome and the rule of every ticket are exactly what they were without it, the start label is never put on, and no check, reviewer or cap is skipped. Without a `triage:` block (a copy for another business that has not opted in) nothing changes. The Ghost tickets ledger keeps each proposal's lane (`lane` in its block) for the retro.

## Grooming the backlog

Before this, an item in the tracker reached a ghost only when a workspace member put `ghost-ready` on it or assigned it to a ghost. Nothing moved the backlog by itself, so a day could start with a full tracker and no work. Grooming is the lead's standing job on it: every tick, code (agentlib/groom.py, `Planner.groom`) looks at every open item and does one of these. Nothing a model writes decides any of it.

**Promote what is decision-ready.** An item is decision-ready when all of these hold:
- it waits for nobody: not started, not in the intake, no lane but `queued`, no one assigned but the shared ghosts account, not the system's own proposal (those follow their own path; a founders' call's ask is the exception, [meetings.md](meetings.md#the-wrap-up)), never handed to a ghost before;
- its repository is known (a `repo:` label, the project's default, its `Repository:` line, or the one repository its title and "What this is" name), is one ghosts work in, is private, and is not one policy.yml always asks about (`start_alone.exclude_repos`);
- it passes the ticket standard ([ticket-style.md](ticket-style.md)) and says when it is done (a "Done when" line);
- it is not the owner's or the coordinator's: no kind of theirs, nothing about money, a purchase, a secret, legal terms, an outward send, a sign-in, a password or the kill switch, and not marked "not a ghost ticket";
- everyone who wrote or edited its text is a workspace member;
- it waits on no open item ("depends on ACME-12", "blocked by ...");
- its own text does not say it cannot start yet ("Who can start it: Not yet: it follows ..."): such an item is never promoted, whatever else holds (decided 2026-12-01, after a world's scene was promoted before its concept board was chosen). The tracker's stock "Who can start it: No. ... it waits to be planned" is grooming's own job and does not count;
- it is not art made on the lab's own models (its title is about art, a scene, boards, creatures or a hologram, and its text says `lab_only = true`, "made on the lab only" or the lab's ComfyUI; a feature that mentions in passing that its emoji are made on the lab is not): no ghost run reaches the lab's GPUs, so it goes on the coordinator's lane for a builder with lab access to run its art jobs, the files they make then going to a ghost's pull request.

Decision-ready items go best first: what the owner asked for (its text quotes him, "the owner, 2026-12-02: ...", or its "Who raised it" names him; `groom.owner_asked`) before the rest, the system's own proposals included; the same order holds when the tick starts ready issues; then what other open items wait on, then the owner's priority (urgent, high, ...), then the oldest. With the switch on (`LEAD_AUTOSTART`), at most `groom.per_tick` a tick and `groom.per_day` in 24 hours are promoted, and the tracker's own `open_at_once` and `per_tick` hold. `open_at_once` counts only the tracker's items a ghost could start now and has not: an open issue with the start label that is not working, stuck or blocked on a question, did not start this tick, and waits for nothing but a free place (not parked on a `waits-on` line, not waiting on a review, a merge, checks or an account, not on anyone's lane). When it stops promotion, the tick's Grooming line and the backlog note say so: "promoted 0 (12 already ready and unstarted, open_at_once 12)". A promoted item takes exactly the path a member's `ghost-ready` takes: its issue is filed, the start label goes on, its ledger line has no member's name, the item says "Promoted from the backlog by the lead". Its first start goes through the size check, so an item that is two things is split before a ghost starts it (one flow, [how-it-works.md](how-it-works.md)). The lead answers the size question in the same pass when the ticket answers it itself: its "Size and risk" says small or gives a number of lines within `start_alone.max_changed_lines`, and it says once when it is done. Then the check records `whole` with rule `groom.sized` at the first start and the ticket never waits for the lead's model; otherwise the model reads it as it reads any ticket. Every check, the reviewer and the merge rules hold. One that is ready but has no room gets the `queued` lane: the Command Center lists it under `next`.

**The system's own proposals the lead accepted** (decided 2026-12-02: from 27 Nov to 2 Dec the system's improvement jobs, the project keeper, the retro, the UI review, the model watch and the shift doctor, started nothing, because an accept changed nothing but the label). Such a proposal, still in the backlog with no lane, whose key's Triage line says `accept`, is groomed like any item: every check above holds (the ticket standard, a "Done when", its repository, nothing of the owner's or the coordinator's), and it is promoted with no person's hand-over, at most `groom.system_per_day` in 24 hours (5 for Bromigos; 0, the default, keeps them waiting as before). Never one about a founder's matter (money, a secret, legal terms, an outward send, a purchase, a sign-in, what customers pay or see) or one that would change the engine's own guards (the reviewer, the caps, the gated paths, the broker, policy.yml, the switches): those stay a builder's or a person's (`groom.system_guard`). Its item and its issue say where it came from: "Proposed by the retro and accepted by VECTOR". The goal keeper's tickets come this way: each company's `goal-keeper` files at most 3 a day, all for the objective with the biggest gap, through the ghost tickets' intake so each gets a lane ([schedules.md](schedules.md#the-goal-keeper)); accepted, they share this allowance with every other system proposal. Reaching the day's allowance is a must-see warning on the tick, a line in its grooming report, and an alert on the founders' channel (a `keeper.notice` the store turns into a must-see `alert`, once a day), never a silent stop. The broker reads such items' text now too (its items document gives each system row its `key`).

**Builders' work goes on the coordinator's list.** An item that says it is not a ghost ticket, or is assigned to a ghost whose role writes no code (the one that runs the shift), or names no repository and is about the fleet itself (its ghosts, sessions, the shift, the lead, sandboxes, the tracker's plumbing) is never started. It gets the coordinator's lane (`for:coordinator`) with one line saying what it is, by kind: lab work, engine work in a repository ghosts may not touch, a design decision, engine or cross-repository work on the fleet, or builders' work. The coordinator hands these out in priority order. One that is the owner's own act (their account, an upload or a sign-in only they can do) goes on the owner's list instead. At most 20 lane moves a tick, each once per version of the item.

**What a ghost cannot finish** (the related change; on 3 Dec 2026, 46 tickets were blocked, 20 and more of them "the agent said it cannot be done honestly as asked", each after a run of 6 to 27 minutes). Two kinds of these show in the item's own text, and grooming never hands them to a ghost to find out (`groom.builder_why`, `groom.other_repo_commands`, after the control-repository check, never over an owner's or a coordinator's hold, "Not yet" or the lab's art):
- *A builder's.* Its filer says no ghost can take it ("Ghost-ready: no, because it touches paths closed to ghosts ..."), it says it is a builder's ("needs a builder", "...: a builder's"; never in a "Not in scope" sentence), or, in the control repository, it names a closed path by its folder (`.github/workflows/`, `broker/`: controlpaths `CONTROL_CLOSED`) or the ghosts' shared brief (`prompts/house-rules.md`, which every writer loads). It goes on the coordinator's lane, "needs a builder", with why (`lane/builder/`). A closed file named by its path is the check above (`control-repo`); a gated path stays the pre-flight's, which holds the start as `needs_file` until VECTOR opens it or narrows the ticket.
- *Another repository's command.* Its "Done when" or an acceptance line ("Check: ...") runs a command another repository owns (`bromigos ...` is bromigOS's; agentlib/clitools.py, from [cli.md](cli.md#which-command-runs-what-here), read by `agentlib/clitools.py`), in an item for any other repository. A ghost works in one repository: it can neither change that command nor run it. When cli.md's table gives every such command a script in the item's repository (`bromigos shift doctor` is `python3 scripts/doctor.py local` in the control repository), the item is promoted with that script in the command's place and a note saying so, and wiring the command is filed in the same project as its own item for the owner (`repo:bromigOS`, key `cliwire/<item>/<owner>`, once by the Tracker ledger; not a sub-item, which would hold this one), in the ticket standard, saying which item it came from and who raised it; the item gets one comment (`rewrote/`). Otherwise it is not promoted, and its filer gets one comment, at most 5 a tick with the other questions: "Its Done-when runs `bromigos …`, which belongs to bromigOS; rewrite it to this repository's own entry point (e.g. the script the CLI calls), or file it in bromigOS." It stays where it is and is read again when its text changes.

The Grooming line and the owner's Plane line count each on its own: "needs a builder" and "its "Done when" runs another repository's command"; the log adds a line for the items promoted with a rewritten Done-when. A blocked ticket whose stop asks for a builder by those words, or names a closed file by its name alone (`sizecheck.py`, when the closed list has one file of that name), is a builder's too (`preflight.said_closed`).

**Fix before asking.** The lead settles an item's repository itself, in order: its `Repository:` line, then the code (the repositories whose default branch holds every file path the item names, read once a tick, at most 8 repositories), then the repositories its title and "What this is" name, then the ones its `repo#n` references name, then the words each project is known by (projects.yml `words`: its products and screens, the one whose words the item uses most, by two or more and twice the next), and for a sub-item that names none, its parent's `repo:` label. It labels the item `repo:<name>` and goes on. An item that carries two or more `repo:` labels on purpose (work that changes several repositories) is not asked about either: when that is its only hold, the lead splits it into one part per repository (the related change). The tick lists up to 10 such items a tick in the status feed (`for_parts`: key, ref, title, its repositories and its sections), never one on a lane, the owner's own act, one marked "Not yet" or "not a ghost ticket", the system's own proposal, one with sub-items or split before, or one whose subject is private while one of its repositories is public. The lead's local model writes, for each repository, a title, "What this is" for the change in that repository only, and a "Done when" (the frontier when its answer cannot be read; lead/splitting.py, prompt lead/prompts/parts.md), and sends them as a request of kind `parts`, at most 3 items a pass, each again only when the tick lists it an hour after a send, at most 3 times. The tick checks the parts by code (agentlib/splitparts.py `check`): each names exactly one of the item's own repositories and every one is covered; each has a title and a "Done when" of `groom.done_shape`; each, as the ticket it becomes (its own title and "What this is", the item's why, outcomes and size), passes the ticket standard; and a part for a public repository says nothing private (the public guard, `groom.private_subject`, `groom.private_marks`). Then each part is filed as a sub-item of the item (`Planner.decide_parts`, a Tracker ledger line each, key `parts/<item>/<repo>`): one `repo:<name>` label, the item's other labels but its lanes, and its priority. The item gets one comment naming its parts and waits on them (`open-parts`); each part is groomed and promoted like any item (the system made it, but the tick checked it: it is not held as the system's own proposal). Refused, nothing is filed and the item stays as it was: `parts.refused` with the reason in the tick's warnings; also `parts.filed`, `parts.gone`, `parts.has-parts`, `parts.not-several`, `parts.duplicate`. The checks need the item's text, so a request waits for the tick that reads it; at most 5 items are split a tick. Only the lead's checked parts are ever written down with a `parts/` key (the Tracker ledger refuses one of any other source, `trackeritems.part_source_ok`), and the broker files one only for the tick's own job. When every part it filed is Done, the tick closes the item with a note naming each part and its pull request (`Planner.close_split_parents`, from the broker's `parts_closed`, [plane.md](plane.md#fetch)); a part still open keeps it waiting; a Cancelled part keeps it open, said once, for a person to decide; an item with a child that is not one of its parts is left alone. A broker that does not list `parts_closed` closes nothing. The broker files parts on an allowance of their own (150 a day), never the 40 a day of other items. The Grooming line and the owner's Ready line count "waits for the lead's parts" and "split into parts", and the log has one line on the lead's parts as it has for its "Done when" lines. Only when none of these settles it does it ask, with one precise question: "Which repository is this in: `a`, `b`?", or, when nothing names one, that the text names no file and no repository. An item without a "Done when" gets no question: the lead writes the line. The tick lists up to 4 such items in the status feed (`for_words`); the lead's local model writes one line for each (the frontier when its answer cannot be read; lead/wording.py, prompt lead/prompts/words.md) and sends it as a request of kind `words`. The tick checks it by code (`groom.done_shape`: one line of 20 to 400 characters, at most three sentences, naming something anyone can check, no address, workstation path or credential), then the broker appends "Done when: ..." to the item's description, only while the item still has none, with one comment saying the lead added it. At most 5 a tick. Each line is decided on the first tick that gets it, in a step of its own (`Planner.decide_words`), whether or not that tick reads the item's text (the broker reads up to 60 backlog texts a tick, a different 60 each tick) and whether or not grooming runs: `words.added`, `words.refused`, `words.gone` (the item is not open any more), `words.has-one`, or `words.duplicate` (a second line for one item). With its line the item is decision-ready in the same pass when its text was read, else on the next tick that reads it. The broker keeps waiting lines across a restart (its state file); the lead writes an item's line again only when the tick lists the item again an hour or more after the lead sent one (the line never arrived, or was refused), at most 3 times in all. Every tick's log says what grooming did ("Grooming: looked at N open item(s) …; promoted N; moved N …; left N: …") or the one reason it did not run, and what became of the lead's lines. One that falls short only of the ticket standard (and says which repository) is not asked about: the lead adds the structure itself (`groom.restructure`): the item's own words stay as written under "What this is" (or the section they were under), only the missing sections get the lead's plain fill-in, each saying where it comes from, and the issue it files says "Structure added by the lead" (the coordinator, 2026-12-02). Only an item with no words of its own to keep still gets one comment naming what is missing. One that is the owner's or the coordinator's goes on that person's list (`needs-owner`, `for:coordinator`) with one comment saying why: a decision card in Needs you, never a start. At most 5 of these comments a tick, each said once per version of the item.

**Close what is done, and show what is in review.** Status is never kept by hand: what a pull request says about an item moves it (`groom.close_done`, after five shipped items sat in Todo on 2 Dec 2026). What a pull request says (`groom.claims`, `groom.parts`):

| In the pull request | It means | The item |
| --- | --- | --- |
| Title `... (ACME-12)`, `(ACME-12, ACME-14)`, `(ACME-735/742)`, or a title starting `ACME-12:` | it finishes the item | open: In Review; merged: Done |
| A line that starts `Closes ACME-12` (`Fixes`, `Resolves`, `Finishes`, `Done:`, `Plane:`; a bullet before it is fine) | it finishes the item | the same |
| Title `(ACME-12, part)`, `(ACME-12 part 2)`, `(part of ACME-12)`, or a line `Part of ACME-12` | it does a part of it | In Progress, never Done |
| A mention (`see ACME-12`, `(ACME-12 follow-up)`) | nothing | unchanged |

Every tick the lead searches the organisation's pull requests that name the project: every one merged in the last 30 days, newest first, all pages up to 500 (`GROOM_PULL_PAGES`; one page of best matches was read before, and most were never seen), and every open one. A merged one closes each open item it finishes (merged after the item was made), with one comment naming it and what it delivered (key `done/<repo>/<pr>`). An open one puts each item it finishes in the project's `review` state (business.yml `states.review`; without one, an item not started goes In Progress), with the link (key `review/<repo>/<pr>`); a part does the same as In Progress (key `part/<repo>/<pr>`). A state only moves forward, and an item in review or with a part under way is not promoted to a ghost. When the broker did not list every open item (its backlog holds at most 400 a project, oldest first), an item a merged pull request finishes that is not among them is closed by its reference (`ref:ACME-1500`, the broker finds it), at most 10 a tick. Items an issue was filed for are followed by their own issue instead ([plane.md](plane.md#what-flows-back)).

This is the safety net. The event path says it first: the coordinator's gate runs `note.py pr <repo> <pr>` right after each merge it makes, and builders right after opening one, with the same keys, so the tick's update finds it there (Plane answers 409, the report counts it as "had already") and nothing is said twice. Each key the tick itself posts is a catch an event missed, and the report step names it ("Safety net: ..."), so the event that missed it gets fixed. A pull request's merge wakes the tick through the events relay ([events.md](events.md)), so the net follows within a minute or two of a merge once the lab has the relay.

**Return what stopped.** An item In Progress that no ghost's issue follows, with no change for `groom.stale_days` (one day here since 2 Dec 2026: work that stops a day is seen the next, not a week later), gets one question from VECTOR ("Is someone on it?"). A work note answers it: a builder's or a ghost's (`note.py ACME-n note ...`), a pull request (which puts the item In Review instead), or a person's comment. With no answer and no change for as long again, it goes back to the queue with a comment saying so, where grooming hands it to a ghost like any other ready item. The broker reads the comments of up to 25 items quiet a day or more a tick (`MAX_PLANE_STALE_PROBES`, `PLANE_STALE_SECONDS`).

**Public repositories.** The owner decided public repositories are in scope (2026-11-27) and that tickets our own system files may start there behind guards (2026-11-29; docs/decisions/). A tracker item is private and a public issue is not, so the guard here is about the text:
- The public issue is written for a public reader: what it is, why it matters, and when it is done. Nothing else goes in: no details, no risk, no "who raised it". Each item number becomes "tracked internally", and the title has no number.
- It is filed only when both the business's public guard (its private terms, lab host and machine names, private repositories) and the private-marks check (workstation and server paths, Vault paths, private addresses, internal numbers) find nothing. Act checks the text again before it files.
- An item whose subject is itself private (a person's details, a security finding, the lab's internals, another company) is never filed publicly. It goes to the coordinator's lane with that reason.
- `groom.public_mode: propose`: the drafted issue goes to the coordinator's lane, word for word, on the item, and nothing is filed. `start` files it and starts it, with the exact text on the item as an event. Bromigos used `propose` for the first batch (2026-11-30) and `start` from 2026-12-01, the owner's direction: the lead acts, and only money, secrets, sign-ins, legal terms and what needs his own login reach him. An item the lead drafted under `propose` and left on the coordinator's lane is taken back under `start`: filed through the same path as any other, and the lane comes off (a lane a person gave, with no draft line of the lead's, stays).
- At most `groom.public_per_day` (96 for Bromigos since 2026-12-01 09:00 Pacific; 48 from 01:40, 24 before) public issues filed in any 24 hours, each item once, counted from their lines in the Plane ledger, within `per_day` (96). A draft for the coordinator (`propose`) filed nothing and uses none of it: on 2026-12-01 four such drafts had used half of the day's eight.
- A public repository is a route, not a hold, while `groom.public` and `start_alone.public_repos` are on: the item is counted, worded (its missing Done when) and laned by whatever else holds it, and takes the public way once nothing else does. One short of the ticket standard only is restructured first (its own words kept), and its public issue is made from the restructured sections, under the same guards. Until 2 Dec 2026 "its repository is public" came first among the reasons and hid the real one: 73 items were counted as public, and none short of the standard was restructured.
- What the ghost gets is that public issue and nothing else of the item. Its work is held to the same public checks as every run in a public repository (the business's private terms on every added line, the commit messages, the branch and file names, and the pull request's text, which the gate reviewer reads; [Public repositories](#public-repositories)), and it merges only when every check is green and the gate reviewer, a frontier model in a fresh context, approves with low risk (a second reviewer too for high-risk paths). No person reads it before the merge.

**What the tick says.** Each tick's notes count every open item by why it was not promoted ("Backlog: 184 open item(s); 2 promoted this tick. Not promoted: 112 its repository is public; ..."), so "nothing is ready" always says why. The broker reads the text of up to 60 items a tick (urgent and high first, the rest in turn), so a backlog of about 180 is read in three ticks. Each text is two calls to Plane (the item and its activity log): 120 of the 600 a minute the lab's Plane allows one API key (its chart's `api_key_rate_limit`). When the answer's 60-second deadline comes within 15 seconds the broker stops reading texts and answers with what it has, never failing the whole answer. Each tick's log names the items too: what was promoted and to which repository, what is decision-ready but waiting and which cap holds it, and the three closest to ready with what each lacks.

**Whose list.** Nothing goes to the coordinator's lane by its words, its labels (`lab`, `infra`, `security`, `engine`) or who is assigned to it. An item that names its repository and passes every check is a ghost's, lab work in the lab's repository included (it left `start_alone.exclude_repos` on 2026-12-01; its `helm/`, `ansible/` and policy paths get the second reviewer, business.yml `high_risk_paths`). The control repository stays out of every ghost's reach in code (config.py `excluded_reason`): ghosts never change what runs them, so engine work there is a builder's, and grooming puts it on the coordinator's lane saying so (the one lane reason that is not a `waits-on:` line). An item that names no repository is asked which. "Not a ghost ticket" in an item's text holds it where it is, counted, never on anyone's list. Only the owner's own act (only his login can do it) still moves by its words, and to him. What does reach the coordinator's lane is an item that waits on something code can check, below.

**What a ticket waits on.** One line each, at the bottom of a ticket's text, in a form code checks every tick (`agentlib/groom.py` `waits_on`, `Planner.waits_met`):

```
waits-on: pr <repo>#<n> merged
waits-on: issue <repo>#<n> closed                    closed as completed (not "not planned"): a part before it, filed as an issue
waits-on: pin <chart> at-or-after [<repo>@]<sha>     the lab repository's helm/<chart>/values.yaml pins sha-<x> at or after it
waits-on: date <YYYY-MM-DD>                          the business's date
waits-on: ticket <PROJ-n> done                       not open, and the broker listed every open item
waits-on: owner-step <name>                          a person clears it
waits-on: coordinator <name>                         the coordinator's own access: a person clears it
```

While one line does not hold, the item is the coordinator's, by that line alone (grooming puts it on the lane, saying which). The card keeper re-reads the coordinator's lane every tick (`Planner.keep_coordinator_lane`; the broker reads 40 lane texts a tick in turn, `MAX_PLANE_LANE_TEXTS`): when every line holds, the item goes back to the ghosts, its lane taken off, with one comment saying what was met ("Checked by code, no model"). A ghost's merged pull request that says "Also settles: BROMI-n" closes an item on the coordinator's lane as it does an owner's card, once code checked the claim. Each tick's log says how many items on the lane wait, on what, the oldest first, and how many the system handed back or closed by itself. The same goes to the session store as one `keeper.waiting` event a tick (in `keeper:cards`), and the owner's Command Center carries the day's line (`waiting_line`): "Parked, starting by themselves: 6 on a check code makes (oldest …). On the coordinator's lane: 1 on the owner's step (oldest …); 9 on a builder with lab access (oldest …). By itself today: 3 handed back to the ghosts, 1 closed." An item whose newest reading waits only on a line code checks (`pr`, `pin`, `date`, `ticket`) is **parked**: the store lists it under `not_yet` ("Parked · waits on ticket ACME-63 done"), never in `others` as the coordinator's, and does not count it there (decided 2026-12-01, when eleven such items were counted as the coordinator's). The store unions a day's events by ticket, since each tick reads part of the lane; the owner's steps and the builders' (`waits-on: coordinator`) are counted apart, oldest first, so they are seen to shrink. A `waits-on: coordinator <name>` item says in its text what a builder with lab access does, so any builder can pick it up. At most 20 questions to GitHub a tick for these lines, each answered once.

**The tracker's own blocked-by**. For every row whose text it reads, the broker also reads Plane's relations (`work-items/<id>/relations/`) and lists the open items it is blocked by (`blocked_by`, their numbers; its document says `relations`). Grooming counts an open blocker from either the relations or the text ("depends on", "blocked by") as `depends`; the text stays the fallback for a blocker set only in words. What an item's text says it waits on (those refs, and its `waits-on: ticket` lines) and its relations lack is written as relations, by an update's `blocked_by` (at most 10 items a tick, each set once, in a batch of its own so an older broker refuses only that). The keeper holds an item on the coordinator's lane while a relation's blocker is open, as it does for a `waits-on` line. `plane_e2e.sh` proves both ways against Plane 1.5.1.

**Parents and their parts**. The broker says each backlog row's parent (its number), and grooming never promotes a parent while one of its sub-items is open ("has open sub-items (its parts are done first)"); once none is open it is an ordinary item again.

**The week's plan**. The broker marks each row in the current or next weekly cycle (`cycle`). Grooming promotes best first: what other open items wait on, then this week's cycle, then next week's, then the owner's priority, then the oldest; and each tick says "This week's cycle: N of its M open item(s) promoted".

**The owner's asks that nobody started** (the watchdog, the related change; after 2 Dec 2026, when several of the owner's asks had tickets and nobody started them for days, and nobody noticed until he did). An owner's ask is an item whose own words say he asked for it (`groom.owner_asked`): his dated words ("the owner, 2026-12-02: ..."), a "Who raised it" that names him, "the owner asked/said/wants/wrote", or the line the lead's "file a ticket for X" writes, "Asked by the owner: ..." ([Tickets](#tickets)). Nothing else marks one: no label, no field. One in Backlog or Todo with no issue ever filed for it, no pull request that finishes or does a part of it, and no session, created more than `watchdog.owner_ask_hours` ago (policy.yml, 24 here), is overdue. Each tick, for each overdue ask (`Planner.owner_asks_overdue`, `agentlib/watchdog.py` `owner_ask_move`):

- **The tick report** says it, oldest first, one line each (at most 10, the rest counted): "Owner ask not started for 31 h: the related change Make the pricing page clearer (promoted now, past the day's caps)".
- **The item** gets one note a day (key `stall/owner-ask/<date>`, the business's date, through the same tracker updates as every grooming note), saying how long it has waited and what happens next.
- **A ghost can do it** (it passed every check above and only room held it: `per_tick`, `per_day`, the system's allowance): it is promoted now, past those caps, through the same take path, at most `watchdog.owner_ask_per_tick` (2) a tick. Never past the switch (`LEAD_AUTOSTART`) or the tracker's `open_at_once`: then it stays where grooming promotes it, on the tick's Waits list (`owner-ask`) with that reason.
- **Someone has it** (a lane already, someone assigned, or its text not read this tick): said and noted, never moved, and on the Waits list.
- **Only the owner can decide or do it**: the owner's lane (`needs-owner`), with the reason.
- **The lead fixes it in grooming** (no "Done when": the lead writes it; short of the ticket standard: the lead adds the structure; no repository or several: the lead settles it, asks, or splits it by repository): said and noted, never moved, since a lane would take it out of grooming; on the Waits list.
- **No ghost can take it as it stands** (engine work in the control repository, text from outside the workspace, too long, ...): the coordinator's lane (`for:coordinator`), with the reason, and on the Waits list.
- **Its own text says what it waits on** ("Not yet", open sub-items, an open blocker): not a stall, nothing is said.

An owner's ask the lead filed from his words is the system's item, and nothing starts it until someone hands it over ([Tickets](#tickets)). Once it is overdue, nobody did: from then on it is decided like any item above (promoted when a ghost can do it, else a lane), and one assigned to a person stays theirs.

Only while grooming runs (a `groom:` block and a broker that lists the backlog): an owner's ask whose text the broker has not read yet is seen on the tick that reads it. The coordinator files the owner's asks with a "Who raised it: the owner, <date>: ..." line, which is what makes them owner's asks here.

**When no Claude account has room.** A promoted item becomes a ready GitHub issue, and an account starts it. When every account is benched (its five-hour or weekly window used), the issue waits as ready work: the tick lists it under "Looked at and left alone", queued, with the reason and when an account is free again, and starts it on the first tick one has room. Nothing fails and no attempt is spent. The tick's grooming lines say so ("No Claude account has room this tick …"). How many wait is bounded by the tracker's `open_at_once` (16 for Bromigos; 4 until 2026-12-01, when four promotions filled it and nothing else moved, then 12), so the lead never piles up more than that. Each tick's line names what limits promotion: "Promotion is limited by: the public allowance …; the room this tick …; no Claude account with room …", so it is never a guess which one it is. An account that has room but is high in its week is used by the usual rule (the one with the most room first).

Only through a broker whose items document says `groom: true` (it lists the backlog when asked and takes an update's `repo`). Without a `groom:` block, or with `enabled: false`, nothing changes.

## The owner's lane

On 2026-11-30 the owner's Needs you held thirteen items: three failed scheduled runs, seven "accept this proposal?" items and three stopped tickets. He could act on one ("a lot of things that either I can't address or don't have enough context ... or it shouldn't be my call. Maybe you should just do it"). Since then (policy.yml `owner_lane:`, agentlib/ownerlane.py), **an item reaches the owner only for a reserved reason**, and then as exact steps:

- money or a purchase; a secret or a sign-in only his own account can give; legal terms; arming live trading or the kill switch; sending something in his name;
- an act that physically needs his own login: one of the accounts `owner_lane.logins` names (Bromigos: his GitHub account as the organisation's owner, the Apple Developer account; not Play Console or Cloudflare, where the coordinator holds access).

**Everything else is someone else's**, by code:
- a **proposal** is the lead's: it accepts or declines it with a reason ([Triage](#triage)), and the owner sees it in his daily digest ("VECTOR accepted 4, declined 1: ..."), where he can override it from the item; lab or engine work (`lab`, `infra`, `security`, `engine`) is the coordinator's;
- a **stopped ticket** is the coordinator's;
- a **failed scheduled run** is the system's: it runs once more (`retry_failed_runs`; a daily job already tries again up to its daily cap), the shift doctor diagnoses it, and after two failures in a row it is the coordinator's, with the cause, in his list ("keeps failing"). It is never a card for the owner;
- **"try this and tell us"** (try it on your phone, answer one ghost) is not a card: a proof runs as the sandbox tester, the coordinator's to run.

**An item filed as the owner's must say why nobody else can do it**: its "Who can start it" line, or a sentence with "only you", "only your", "an organisation owner", "filed as yours because". A missing line, or one that names no reserved reason ("only your Play Console account can publish them", "a paid account action"), re-lanes it. Triage and grooming file by the same rule (`triage.proposal_lane`, `stuck_lane`, `groom.owner_words`: the owner's lane only for a reserved kind, a path only he decides on, or a "why you" line that names a reserved reason).

**Words in a description are not a reason** (decided 2026-12-01). On 1 December a feature whose description lists what its screen's "Only you" section will show ("money, a sign-in, legal, ..."), sat in the owner's Needs you as "about legal terms"; features naming a "pages contract", a reply "through the person's own sign-in" or "references to secrets" waited on the coordinator for the same match. So, with `owner_lane` on, money, a secret, legal terms, an outward send or a sign-in named anywhere in the text count only inside a "why you" line, and a quoted span ("Only you", a screen's label) is never one (`ownerlane.why_lines`, `owners_by_words`). Without `owner_lane` the words count as before. A proposal that names money with no stated reason goes to the lead, which answers `ask` when it is not sure, and that makes it the owner's.

**What leaves his lane goes to the queue, not to the coordinator.** An ordinary tracker item the rule takes off his lane loses its lane label (Keeper lane `queue`) and grooming reads it like any item: it reaches the coordinator's lane only by a `waits-on:` line, a closed path in the control repository or a public item's private subject. A proposal still goes to the lead, a stopped ticket to the coordinator.

A palette "family" or a model "from a different family" is not a person's details (`groom._PRIVATE_SUBJECT`: a person's family, family members, a home town, a phone number, a birthday): eight colour themes waited on the coordinator on 1 December for that word.

**Every tick, the keeper re-checks his whole lane**, including what is already there (`keep_lane_rule`, before its facts and readings): what does not belong moves to the lead or the coordinator, with the line on the issue or the item ("Moved off the owner's list to the coordinator: its reason (...) is not one only the owner can give."), Keeper line `by=rule`, at most 20 a tick. A system proposal still in the intake is left to triage's own re-check ([A lane checked again](#a-lane-checked-again)). What stays and does not yet say what to do, step by step, is the first card the keeper's readings take, so it reaches him as the action and where to do it, never "no recommendation recorded".

On today's thirteen (tests/test_owner_lane.py, from the tracker's own text): the ghosts' GitHub app permission (only the organisation's owner can approve it) stays, as steps; six of this company's items, the other company's three stopped tickets and the three failed runs go to the coordinator.

A company that keeps its founders' rules has the block off until its own policy.yml has it. It would add `owner_lane: {enabled: true, logins: [...its founders' own accounts...]}`, `keep: {enabled: true}` and a `triage:` coordinator, so its stopped tickets go to the coordinator.

## Keeping the cards true

A card under the owner's Needs you or Proposed says only he can move it. That goes stale: the work was done by another change, the coordinator or the lead could simply take it, or it waits on something that has not happened yet. On 2026-11-30 the owner went through 13 such cards and found 2 already done, 5 someone else's and about 4 truly his. The card keeper re-reads every one of them, so they stay true by themselves. Code decides every move; a model only reads.

**The cards.** The owner's GitHub issues that stopped on him (stuck or blocked, his under triage) or wait for his yes (filed, not started, no lane or his), and the tracker's items in his lane (`needs-owner`) or pending in his intake. The tick lists those due for a reading in the status feed (`for_keeper`, at most 6): not read in `keep.every_hours` (6), or changed since; untouched for `keep.stale_days` (7) first, then never read, then the longest unread. Each comes with the pull requests merged in the last 14 days that share most of its words, as candidate evidence (one GitHub search per listed card, for its four longest title words).

**The readings** (lead/keeping.py, prompt lead/prompts/keep.md). Two, the local model and the frontier, each answer `done` (one of the offered pull requests already does it), `agent` (only when the tick says the card may be taken: the coordinator, or the lead for a proposal), `owner` (the exact action and where to do it, the screen and the clicks or the one command, and what waits on it) or `not_yet` (what it waits for), with one line. Only when both agree (on the same pull request for `done`) does the lead send a request of kind `keep`; otherwise nothing changes and the card is read again in the next window.

**What code checks** (agentlib/keepplan.py), and what follows. Every move is a line in the `Keeper <yyyy-mm>` ledger first (`<!-- agent-keep card=repo#n verdict=... by=lead|fact|settles evidence=... lane=... request=... run=... -->` and the plain line), then the change, with the same words:
- the card is still open and still the owner's, else the reading is answered `keep.gone`;
- `done`: the cited pull request is in a repository ghosts work in, merged, and merged after the card was made (one read of it). The issue is closed as completed with "Settled by repo#n: ..." (a tracker item is finished, accepted out of the intake first), and the session's card leaves Needs you through the closed-issue path ([sessions.md](sessions.md#closed-without-the-ghost)), saying "done by repo#n, found by the card keeper";
- `agent`: refused when the card is the owner's under policy.yml (a `never` kind, a kind only he decides, an `always_ask` kind the coordinator's list does not name, a path only he decides on, or words about money, a secret, legal terms, an outward send or a purchase). Otherwise it goes to the coordinator's lane (`for:coordinator`), or the lead's for a proposal while the lead decides proposals, with the reason as a comment, and leaves the owner's list;
- `owner`: the line must name an action and a place (`keeper.line_shape`), with nothing private in it. The card's words become that line (the feed's `plain`, which the card shows as `what`); a tracker item gets it as one comment;
- `not_yet`: the line must say what it waits for. The card says "Not yet: ..." and is marked `not_yet`: it is no longer counted under Needs you, and the session store lists it apart ([sessions.md](sessions.md));
- at most `keep.per_tick` (4) readings carried out a tick and `keep.per_day` (20) in 24 hours; the rest wait, unanswered, for a later tick.

**The `never` kinds stay his.** A card of a `never` kind (money, secrets, sign-ins, live arming, another company, the kill switch, policy, budget and outward-switch changes) or whose words name money, a secret, legal terms, an outward send or a purchase is never resolved, handed on or parked by a reading (`keep.never-kind`). Its words may be made exact (`owner`). Only a fact moves it.

**Facts, every tick, no model.** A card whose tracker item was finished or cancelled while its GitHub issue stayed open is settled ("its tracker item ACME-12 was finished in the tracker"). A card someone else took (its issue assigned to a person who is not the owner and not the system) leaves his list ("carol has it"). At most 10 a tick. A card answered elsewhere leaves by the paths that already exist: an issue closed some other way ([sessions.md](sessions.md#closed-without-the-ghost)), an intake proposal accepted or declined in the tracker, a request answered on another surface. An answer in words (a comment) is the next reading's to understand, never code's.

**Every text, every tick.** The broker keeps the backlog texts it read, with each item's `updated_at`; an item unchanged since is served from that memory at no call, and the tick's budget (60 texts) goes to what changed or was never read, urgent and high first, then the newest change. After the first few ticks every waiting item's text is there each tick (the coordinator, 2026-12-02: "not 100 of 400").

**The coordinator's lane goes to VECTOR.** An item on the coordinator's lane with no change for a day is one of the cards the lead reads (`for_keeper`, lane `coordinator`), with the coordinator's standing rules (docs/decisions) as its basis; its `agent` reading moves it to the ghosts' queue. A proposal that is not the founders' goes to the lead, lab and engine work included (agentlib/ownerlane.py).

**The owner's line.** The tick's Ready line ends with one line on the tracker: "Plane: N open item(s); M promoted this tick; waiting: 110 not read yet (the next tick); 82 on a lane (40 the lead's, 30 the coordinator's, 12 the owner's); 26 no repository named (the lead); ...", each reason with who has it.

### Also settles

A ghost that finds its change also does what another open card asks may say so in its receipt (`also_settles` in `receipt.json`, at most three `repo#n` or tracker numbers; the work prompts say it may, and only for a card whose whole ask its change does). The receipt shows it as one line, "**Also settles:** app#12, ACME-7". Nothing happens until its pull request is merged. Then the tick (agentlib/keepplan.py `keep_settles`, one search a tick for the ghosts' pull requests merged in the last 3 days that say it) checks each claim by code, and "verify" means all of these:
- the pull request is the ghosts' own (opened by the bot), merged, in a repository ghosts work in;
- the named card is one of the owner's open cards (above), and not the pull request's own ticket (that one closes by its merge);
- it is not a `never` kind or about money, a secret, legal terms, an outward send or a purchase (only facts move those);
- the merge came after the card was made;
- the change plausibly covers it (`keeper.settles_check`): it changed a file the card's text names, or its title and receipt share at least three points of the card's words (a shared title word counts twice).

A claim that holds settles the card like a `done` reading (`by=settles`, the merge as evidence): its issue closes "Settled by site#50: the ghost's merged change says it settles this too ..., reopen it if not", or its tracker item is finished. A claim that fails is a warning on the tick and the card stays where it was. At most 5 a tick.

Only with `keep:` in policy.yml switched on, and for tracker items only through a broker whose items document says `keep: true`. A business without the block sees no change. To opt in, it adds to its own policy.yml:

```yaml
keep:
  enabled: true
  every_hours: 6
  per_tick: 4
  per_day: 20
  stale_days: 7
```

## Moving stopped work on

On 2026-12-02 the owner's Board held six "Needs you" cards and forty "Waiting on something", many of them waiting for "the coordinator", a seat no part of the system fills ("some of these are stuck and a lot of these don't need my attention and can be addressed by other agents"). So, with policy.yml's `unstick:` on, the lead takes that seat on the tickets the tick itself stopped (agentlib/unstick.py, agentlib/unstickplan.py), and every case ends in a move, never "a person decides".

**What it is offered.** An open ticket labelled stuck, on its issue or on its pull request, whose stop is one of the tick's own (the newest "Needs a person" comment the bot wrote): the review cap reached (`review_cap`), the reviewer's turn-downs used up (`turned_down`), its starts used with no pull request (`starts`), its fix rounds and clean restart used (`checks`); and a blocked ticket: the agent said it cannot do it honestly as asked, or the question its run was parked on ended unanswered or stayed open an hour past the company's pick time (`blocked`: VECTOR rules on what it asked, narrows or drops it, never another writer; where the agent said it cannot be done honestly, the prompt prefers `narrow`, the doable part and the rest as its own ticket, below), or VECTOR's own answer to it was a decline (`declined`: only a re-scope, `narrow`, or a `drop`, written on the ticket); and a run refused as too large for one change (`too_large`). A too-large ticket goes to the size check first (`large/<repo>/<n>/<epoch>`, sizeplan `large_gate`): the lead cuts it by file area, in the order the parts must land, from the run's own lines-per-file record (a recorded dump used as a fixture trimmed, not carried whole); the parts are filed as any split's, each after the one before, and the parent loses its stuck and start labels and waits on them ("Split · waits on its N parts"). Only when it cannot be cut is it offered to the lead as `too_large`, and then only `narrow` or `drop`. And two more after `unstick.age_hours` (6 unless policy.yml says otherwise, per company) with no change on the ticket: a stop no class takes (a person's own stuck label, no checks ever ran, an edit after the hand-over: `aged`), and a ticket parked only on `waits-on: coordinator <words>` lines, a wait no one in the system owns (`free_wait`; a `rule` lifts those lines for that ticket, which then starts again, `planner.own_waits`). Neither gets `writer`. A restart move on a pull request (a ruling, a narrower "Done when" or the other writer, `where=pr`) starts its count of starts again from the Unstick line, as a person taking the stuck label off does (planner `fix_or_stuck`, `unstick_pr_restart`): on 2 Dec 2026 VECTOR's ruling on one ticket was stopped ten minutes later by the starts its earlier attempts had used. A ticket the pre-flight holds because a ghost needs a protected file opened (decision 20261202-180000, replacing "only a person opens a file"): a gated engine path or an existing test file is the lead's (`needs_file`, moves `open` or `narrow`). `open` writes the lead's grant of that one file for this labelling (`agentlib/grants.py`, `by=lead`, after its line in the Unstick ledger with the reason) and the ticket starts with it open; the change still has two reviews of different families, a person merges a gated path, and the reviewer still refuses a weakened test. `narrow` re-scopes it so it does not need the file, and the pre-flight does not hold it on its text again (`unstick_rescoped`). A file no line opens (a workflow, the control repository's closed list, a file that instructs agents) is never the founders' or the lead's: the planner takes the ticket off the ghosts' queue (`agent-ready` off, `agent-builder` on), files a tracker ticket for a builder (`builder/<repo>/<n>`) and says so on it (`for_builder`; the card reads "For a builder"). "Needs you" then holds only the founders' list. Not a stop a person made, not a ticket parked on its `waits-on:` lines, and never one triage makes the owner's (`stuck_lane`): those stay where they were. The tick reads the stops of up to 16 a tick (`unstickplan.MAX_READS`; 8 until 3 Dec 2026) and lists those due in the status feed (`for_unstick`, at most 12, `feed.FOR_UNSTICK`; 4 until 3 Dec 2026, with 47 blocked or stuck: the related change; each offered again every `unstick.every_hours`), with the stop, the reviewer's last findings, the reviews used, the starts, the writer, and the moves allowed.

**The moves.** The lead answers with a request of kind `unstick` (key `unstick/<repo>#<n>/<window>`, provenance `lead_unstick`, the body one JSON object `{why, done_when, title}`), and the tick checks it by code before anything changes:

| Move | What happens | Allowed |
| --- | --- | --- |
| `rule` | the ruling on the ticket ("VECTOR ruled: ..."), and the work started again | before the lead restarted it once |
| `narrow` | a narrower "Done when" on the ticket, and the work started again on it | the same, and on a `blocked` ticket once more after that; its "Done when" passes `groom.done_shape` |
| `writer` | the other writer's `model:` label, and the work started again | the same, and only when the other writer can take it (GPT needs `work_gpt` and room) |
| `drop` | the words, its pull request and the issue closed as not planned, and a narrower item filed in the tracker (`unstick/<repo>/<n>`, "Re-filed by VECTOR from ...") | always |

**Reviewing an existing head after narrowing.** When the ticket already has one open agent pull request, a narrowing can authorize a fresh review of that exact head without starting a writer. The tick attaches a typed `reconcile` member to the same immutable Unstick comment. It names the original task and epoch, exact PR/head, authenticated publication (or digest-verified version-2 kept verdict), source card/request, and acceptance digest. The issue remains the canonical parent, including decisions offered on a stopped PR; the PR-to-issue mapping is checked again before writing and before review. The lead cannot supply this member.

The task must be unchanged, including its edit history. A task-only Start, unbound legacy verdict, missing artifact, moved head, or unreadable provenance holds with the missing prerequisite. A changed task needs a separate authorized transition. A bound kept verdict whose epoch is `0` also holds: recovery requires an authenticated original attempt timestamp, never an inferred current label or later reviewer timestamp. The receipt permits review only: old approvals/rejections do not count, old gate approval is not carried forward, and a fresh rejection or failing checks cannot start a fix writer. A fresh approval still passes ordinary merge protections and a fresh scope check. Stopped display labels may remain while review runs; they still prevent merging.

The decision and receipt are one ledger write. An ambiguous response is read back by exact request/receipt identity before another delivery; unreadable state holds. Display-comment failure cannot undo the committed decision. Duplicate deliveries retain the first receipt time, so they cannot reset the existing review retry/cooldown budget. The writer's ordinary scope resolver and publication rules are unchanged.

With `rule`, `narrow` or `writer` the lead may name a follow-up (`title` and its own `done_when`): what is out of this ticket's scope but still wanted, for example a finding on code the change did not touch. It is filed as its own item in the tracker (`unstick/<repo>/<n>/follow`, then `/follow2` for a second). Only a `narrow` changes this ticket's "Done when"; the next attempt is told it. A `narrow` with a `title` is how VECTOR splits a ticket: its `done_when` is the doable part's, and the title names the rest, filed as its own item that says it is the rest and that the narrowed "Done when" is not its own (its own is written when it is groomed). There is no separate split move: the lead's other split (lead/splitting.py) cuts a tracker item by repository, not a stopped ticket.

**A ticket the agent could not do honestly** (3 Dec 2026, the related change: 46 tickets blocked with "no pull request (the agent said it cannot be done honestly as asked ...)", and VECTOR only ruled them again or dropped them). For a `blocked` card whose stop says so, the prompt prefers `narrow` when the ticket and the agent's reason support a doable part (with a concrete "Done when", the rest its own ticket); `rule` only when the agent's objection is settled or is not the ticket's to fix; `drop` only when no honest version is worth doing.

A restart of a ticket its reviews stopped (`review_cap`, `turned_down`) carries **the lead's one reset** of its review count: once per ticket, ever (the Unstick ledger is read six months back), counted like a person's `agent-reviews-reset:` line by `reviews_used` and `fix_or_stuck`, and said on the ticket. After the lead started a ticket again once, a second stop allows only `drop`: no second loop. A `blocked` ticket is the one exception: after one restart it may still be narrowed (`narrow` or `drop`), and after that second restart only `drop` (`unstick.BLOCKED_RESTARTS`, counted by `counts_as_restart`). A ticket a drop filed again that is itself dropped is not filed again: it is closed with the reason and listed in the feed's `unstick.gave_up` (what VECTOR gave up on, and why) for the founders' brief, never as a Needs-you card.

**How the lead reads one** (lead/unsticking.py, prompt lead/prompts/unstick.md), every 5 minutes, at most six tickets a pass (two until 3 Dec 2026), each once a window: two readings, the local model and the frontier, each answer exactly `{move, why, done_when, title}`, a move the ticket allows. The ticket's words, the stop and the findings go to the models as data between marker lines. When both name the same move, the request carries the frontier's words. Two readings that disagree change nothing in that window; after one window of disagreement for one ticket (two until 3 Dec 2026, when half the readings disagreed and 46 tickets waited on VECTOR), the frontier's reading stands alone in the next (logged `how: frontier`), so every stopped ticket ends in a move. The prompt names the cases the lead rules on: a finding only about the pull request's own text with every check green; a finding on code the change did not touch (out of scope, with a follow-up); a reviewer asking for a capture on a real desktop (an offscreen render stands in); design choices the ticket already lists as proposed; a real defect with one clear fix. Two different fixes with nothing to choose between them is a `narrow`, never a ruling. It never rules a check, a test or a reviewer away, a protected file open or the size limit passed. The broker's lead port takes the request (`parse_lead_request`, kind `unstick`) like a `keep`.

**On the card.** Each move of the last three days goes to the session store as a `decision.recorded` in the ticket's own session ("VECTOR ruled on the reviewer's findings and started it again, with its one reset of the review count", the why, and how to undo it): the card's history says what VECTOR did, never that a person decides (the plan's `unstick_lines`, scripts/session_tick.py).

**Written down first.** Every move is one line of the `Unstick <yyyy-mm>` ledger (`<!-- agent-unstick card=... class=... move=... reset=yes|no where=issue|pr pr=... request=... run=... -->` and its words), then the change. The line is what makes the bot's start label count for that issue (as a Choices line does for an owner's "try again"), and the next attempt is told the ruling or the narrower "Done when" as data (work.py `unstuck_words`). On a stopped pull request its stuck label comes off and its fix rounds go on.

**The hand-off ladder** (decision 20261202-210000; `agentlib/ladder.py`). The owner: "instead of getting stuck, it should tag a different agent with a different model to do the work." With `unstick` on (and its `ladder`, on unless policy.yml says `ladder: false`), a stop the tick makes on its own (its starts, its reviews, its fix rounds, a pull request whose checks never ran) is not a resting `agent-stuck`. It climbs one rung, the tick's own move, written in the Unstick ledger with no request and said on the ticket:
1. `again`: the same writer once more, with the findings (the ticket starts again; its starts and review counts start from the line).
2. `writer`: a writer of another model family takes the branch (`model:<family>` on the issue; a pull request's next fix run is that family's), with a hand-off note in the line's `why` that the run reads as data. The new family is a new ghost with its own face and callsign, named in the line and on the ticket ("Rung 2 of 4: REDLINE (GPT) takes the branch"; [ghosts.md](ghosts.md#a-hand-off)). Never a family that already started the ticket; the order is the writers' shares (`writers.weights`), those with room first, the lab's model last where the company has one. With no such family, straight to VECTOR.
3. VECTOR: the ticket is marked stuck with the ladder's words and offered to VECTOR with `narrow` or `drop` only.
4. `builder`: after VECTOR's narrowing stops too, a builder's tracker ticket (`builder/<repo>/<n>`) in the decision-ready shape carries the trail (the ticket text, the decision records its reviews named, each start's family and model with its work run's link from the `dispatched` line, each rung's run, what VECTOR tried, the findings per round, the pull request's changed files with their lines added and removed, at most 30, and the last stop verbatim), and the ticket leaves the ghosts' queue (`agent-builder`).
Tickets already labelled stuck climb too, the next tick (`ladder_pass`), from a read of their own: up to `LADDER_READS` (12) stuck tickets a tick, the lowest rung first, beside the lead's 16 (8 until 3 Dec 2026; 2 Dec 2026: the first tick after the ladder read only the lead's 8, all never offered to VECTOR before, so none of the 25 stuck tickets, all offered to VECTOR earlier that day, climbed). A founders' matter never climbs (triage `stuck_lane`). Lines from before #788 and #793 (`ladder.LADDER_FROM`) are not rungs. The ladder's moves are not counted against VECTOR's allowance, and the feed's `unstick.stuck_over_day` counts the open tickets and pull requests whose stuck label went on more than a day ago, by their events, at most 40 read a tick (the measure: none, over a week).

**Work that stalls** (the related change; `agentlib/stall.py`; [how-it-works.md](how-it-works.md#work-that-stalls)). Below the ladder, for what never stopped at all: a ghost's open pull request, or a ticket a ghost started, with no progress for `unstick.stall_hours` (2: no new commit, review verdict, CI run finishing, label change by the system or merge) gets its next step by its shape, the tick's own move: a conflict a fix run (at once when it has no checks: none come to a conflicting pull request), no checks their start again as the doctor's `no_checks` does, mergeability not worked out a read again, an approved pull request waiting for a person's merge, checks that never finish or a short run ledger the coordinator's lane. Each try is a `Stalls <yyyy-mm>` line first; after `stall_tries` (3) tries of the same step on the same head, the coordinator's lane (a tracker item for a builder with the reason and the tries, and `agent-builder` on the ticket). A draft, or a pull request a person labelled stuck, is left alone. The plan's `stalled` lists each stalled one and who moves it; one with no step queued is a warning on the tick, and there should be none.

**Caps and counts.** At most `unstick.per_tick` moves a tick and `per_day` in 24 hours; the rest wait, unanswered, for a later tick. The feed's `unstick.day` counts the day's moves by kind and `resets_day` the resets; `unstick.notice` (and a warning on the tick, "unusual: ...") says when the number is unusual, four fifths of the day's allowance used or ten resets or more: a notice, never a cap. `per_day` itself is a guard against a loop, not a limit on the work: reaching it raises that notice, and the number is the owner's setting in policy.yml, which only he changes. Nothing here touches money, secrets, an outward act or the kill switch, and no other limit moves.

```yaml
unstick:
  enabled: true
  every_hours: 2
  per_tick: 4
  per_day: 30
  age_hours: 6
```

## The two switches

Both are repository variables. The lead holds no credential that can read or change either.

- **`AGENTS_ENABLED`**: everything, as before. Off, no tick runs, so no request is fetched or filed. The requests wait at the broker (a day at most; then the lead is told they expired).
- **`LEAD_AUTOSTART`**: self-starts only. Anything but exactly `true`, and every ticket the lead asks for is filed as a proposal (rule `autostart-off`): it waits for the owner's `agent-ready`. It reaches the tick's job from the variable the way `AGENTS_ENABLED` does, and Act reads it again just before anything is filed.

To switch self-starts on: `gh variable set LEAD_AUTOSTART -R <org>/<control repo> --body true`. Off: set it to anything else, or delete it. `lead.enabled: false` and a passed `lead.review_by` in `policy.yml` do the same, by a pull request.

Switching it on also starts the ghosts' and the scheduled jobs' tickets that were proposed only because it was off (rule `autostart-off`) or a rate cap was full. Each starts once, within every cap, after a stale check ([tickets.md](tickets.md#tickets-from-the-ghosts), "Held proposals"). The lead's own held requests aren't re-decided: they carry the owner's words and wait for his `agent-ready`.

With `LEAD_AUTOSTART` unset, the only change from before the lead is that the tick asks the broker for pending requests (and, if a lead is deployed, files proposals).

## Trust: when the bot's `agent-ready` counts

A start label counts when a person in `allowed_actors` applied it, or the bot for a schedule's ticket (as before), or the bot for a ticket a ghost filed that has a `start` line in the `Ghost tickets` ledger (held to the same rules as below; [tickets.md](tickets.md#tickets-from-the-ghosts)), or the bot for a ticket the lead asked for: an issue **the bot opened** that has a line in the `Lead` ledger with outcome `start`, for **exactly that repository and issue**, that `github-actions[bot]` wrote and nobody edited since, from a `tick.yml` run of this repository on its default branch, started by its schedule or a dispatch, that was alive when the line was written. If several such lines name one issue, the earliest counts, for the planner and the work run alike: the first decision bound the ticket. That is the run check every ledger line is held to (`starts.run_checks_out`); the planner and the work run use the same one. A bot label without such a line starts nothing and the tick's summary says why.

**An owner's "try again" on a card.** The bot's start label also counts on an issue that has a line in the `Choices` ledger with kind `retry` or `retry_narrow`, for exactly that repository and issue, held to the same rules: `github-actions[bot]`'s, never edited, from a `tick.yml` run of this repository on its default branch that was alive when it was written ([sessions.md](sessions.md#choices)). Only the tick writes such a line, and only for a choice the session store's relay gave it, which only an owner can make, for a ticket that is stuck or blocked. So this can start what could not start before: a ticket that a person in `allowed_actors` would otherwise have had to unstick by hand, restarted when an owner taps "Try again" on any surface. It cannot start a new ticket, widen what a ticket may touch (a lead ticket keeps its `lead_scope`), skip any check or reviewer, or act on a ticket that is not stuck; and nobody else's words, no model, no member and no line someone else wrote can make the bot's label count.

**VECTOR's "try again", under his switch.** Since the lead learns the owner's answers ([below](#learning-the-owners-answers)), a `retry` in the `Choices` ledger can also be one the lead made: only for a kind of card the owner himself turned on, by his signed answer to the offer or his switch, while the lead's agreement with his own most recent answers clears the bar in policy.yml; the store makes it (actor `lead`, `lead:vector`), never the lead's words in the brief, and never for a kind in `never`, a reserved request, a purchase or the owner's own triage lane. It counts exactly as his: the same ledger rules, the same ticket only, nothing widened, and the tick still decides every start by policy.yml.

The ledger is one issue per month, `Lead <year>-<month>` (label `agent-state`), one comment per decided request:

````
<!-- agent-lead-ticket repo=app issue=12 request=<32 hex> outcome=start rule=start_alone.fix intake=<32 hex> run=<tick run id> -->
```json
{"kind":"fix","max_changed_lines":400,"paths":["src/parser.py","tests/test_parser.py"],"size":40}
```
app#12: started for the owner (start_alone.fix)
````

It is read six months back (the other ledgers two), so a ticket the lead started stays bound to its paths and size that long.

### The order: issue, ledger line, label, and why it is crash-safe

The line names the issue, so the issue comes first; the label comes last. `act.py` `file_lead_ticket`:

1. the issue, filed as the bot with `agent-filed` and `agent-lead`, **without** `agent-ready` (or taken up, if an earlier tick filed it and died);
2. the line in the Lead ledger (the ledger's issue is found or made before anything is filed, so a control repository that cannot be written files nothing);
3. for `start` only, `agent-ready`.

The start label is the only thing that starts an agent, and the bot's start label counts only with the line. Wherever a tick dies:

- before 1: nothing happened. The request was not reported done, so it is still pending at the broker and the next tick decides it again;
- between 1 and 2: an issue without the start label, a proposal at most (it shows in the Proposed lane). The next tick finds it again: an open issue the bot opened, with `agent-lead`, created after the lead decided the request, whose body is exactly the one the system writes for that request (only the last line, the planner's decision, may differ). It writes the line and carries on. Nothing is filed twice; an issue whose body anyone edited is not taken up;
- between 2 and 3: a line and no label, so nothing starts. The next tick puts the label on only if the line is less than an hour old, `LEAD_AUTOSTART` is still on, `agent-blocked` is not on the issue, and the issue's events show nobody putting `agent-ready` on or taking it off since the line was written (the owner removing it, or a work run swapping it for `agent-blocked`, is a decision that stays). If the events cannot be read, nothing is put on that tick;
- after 3: the next tick answers the request as recorded.

There is never a labelled issue without its line. (The `agent-filed` and `agent-lead` labels go on with the issue, before the line: they start nothing, and they make an orphaned issue visible as a proposal.)

## Answers to requests

A ghost, or the lead, can ask a person something through the session store ("the house track or the licensed one?"; [sessions.md](sessions.md#requests)). The store records the first answer and signs it, and nothing in the store executes. An answer reaches work only through the lead, as a start request the tick decides by `policy.yml` like any other. The planner, `policy.py` and `start_check.py` never read the store.

### The poll

With `sessions_url` set, a thread of the lead's (`lead/resolutions.py`) asks the store's writers' port for its business's answers every 15 seconds: `GET /v1/resolutions?after=<cursor>&limit=50`, with the lead's own writer token (`sessions_token_file`, `writer_lead_<business>`). A full page is followed at once by the next. For each answer, in order:

1. **A copy goes into the log** (`/data/lead.log`), one JSON line, whatever the answer was: `{"event": "resolution", "request", "version", "tenant_seq", "resolution", "sig", "note", "about"}`, where `resolution` and `sig` are the store's signed resolution and its signature, unchanged, and `about` is what the store said of the request (its session, anchor, issue, category, `continue`, the chosen option's label). Answers are first-hand state the store cannot rebuild from any ledger; this is the second copy.
2. **What came of it goes into the log**, one more line: `{"event": "answer", "request", "version", "short_id", "tenant_seq", "outcome", "why"}`, with `start_request`, `repo`, `kind`, `provenance` and `broker` when a start request was left.

| `outcome` | When |
| --- | --- |
| `filed` | a start request was left with the broker (`why`: `queued`, or `known` when it had been left before) |
| `nothing` | the answer starts nothing: option kind `decline` or `owner_does_it`, or a request without `continue: true` (`no_follow_up`) |
| `too_old` | on a fresh start (below), an answer more than a day old: copied, not filed |
| `unfiled` | no repository can be told for it (`no_repository`): its session is neither one the lead started nor tied to an issue |
| `not_taken` | the broker refused its shape (`400`, `413`); asking again would change nothing |
| `not_ours` | another business's answer, or one this code cannot read |

3. **The cursor** (`/data/resolutions-cursor.json`, `resolutions_cursor_path` to move it) is written after every answer, so a restart goes on where it stopped.

**Never filed twice.** The start request's id is `SHA-256("lead.answer.v1|" + business + "|" + request id + "|" + version)`, first 32 hex characters, so the same answer is always the same id. A second poll of an answer is skipped by the cursor; after a lost cursor, the `answer` lines in the log skip it; with the whole volume lost, the broker takes an id once (for 7 days) and the tick answers an id already in its Lead ledger as recorded (six months back).

**A fresh start** (no cursor, or one that cannot be read) begins at 0, so the log gets a copy of every answer the store holds. Answers already in the log are neither copied nor filed again. Answers older than a day are copied and not filed (`too_old`): they were given before this lead could read them, and starting work on them now would surprise the owner. Answers from the last day are filed: those are the ones a lead that was away for a restart or a first deployment would otherwise miss. Once a cursor exists, every answer after it is filed however old, because this lead had simply not read it yet.

**The store or the broker away.** A store that does not answer, answers anything but a page, or a token that cannot be read: the poll waits, from 2 seconds doubling up to 5 minutes, and says so in the process log. A broker that does not take the request (unreachable, `403`, `429`, `5xx`) stops the page at that answer and the cursor stays before it: it is tried again on the next poll, and it was copied once already. Nothing in the poll can stop the lead or delay an intake.

The lead does not check the signature (its image is the standard library only). The resolution and the signature travel unchanged in the start request, so a later check can: hardening for `start_check.py`, against a key pinned in this repository, which reads nothing of the store.

### Woken by the store

The lead does not wait for its clocks when the store has something for it. One thread (`lead/storewake.py`) follows the company's changes on the store's writers' port (`GET /v1/changes/stream`, the lead's own writer token, metadata only; [sessions.md](sessions.md#change-streams)) and wakes the thread an event is for: an answered request the answers poll above, the owner's direction or feedback the desk, a state or a pull request the purpose lines, a question or a state the learning. Each thread then reads through its own route exactly as before: an event says only that it is worth looking now, and carries nothing the thread trusts. While the stream follows, each thread's clock becomes a net of ten minutes (the desk still asks the broker for its requests' outcomes every 5 seconds); while it does not (a store from before the stream answers 404 and is asked again every ten minutes, a dropped connection comes back with `Last-Event-ID`), every thread keeps its own interval. An answered card reaches the lead in about a second instead of up to 15, direction in about a second instead of up to 5, and the lead's requests to the store fall by about 55,000 a day.

### The start request an answer files

Only an answer whose option kind is `choose` or `alternative`, to a request with `continue: true`. Its fields:

| Field | Value |
| --- | --- |
| `request_id` | from the answer (above) |
| `source.provenance` | `request_answer_owner` when the resolution's `role` is `owner`, else `request_answer_member` |
| `source.quote` | `"<short id>: <the chosen option's label>"`, for example `"Q-41: House track"` |
| `source.intake_id` | `SHA-256("lead.answer.intake.v1|" + business + "|" + request id)`, 32 hex: the answer stands in for the message |
| `kind`, `repo`, `paths`, `size`, `agreement` | **when the session is one the lead started** (anchor `lead:<request id>`) **and that request's `outcome` line is in its log**: that request's, unchanged. **Otherwise** the repository of the session's issue (`org/repo#n`, the `issue` the store gives), kind `follow-up`, no paths, size `max_changed_lines`, `agreed`. No issue either: nothing is filed (`unfiled`) |
| `kind`, for a reserved request | `follow-up`, whatever else holds: `money`, `arming`, `funds`, `legal`, `secret` and `send_as_person` are the owner's alone, the store refuses an approving option on them, and what follows one is a person's to start |
| `title` | `"Q-41: House track (<the earlier request's title, or org/repo#n>)"` |
| `body` | the goal (carry on with that request or issue the way the answer says), the answer (request, version, category, the option and its label, who answered on what and when, their note, the session), the boundaries and the size |
| `decided_at` | the resolution's `answered_at` |
| `resolution`, `sig` | the store's, unchanged |

So `policy.yml` decides it with what it already knows. `follow-up` is an `always_ask` kind: a follow-up whose scope the lead could not take from a request it made is filed as a proposal and waits for the owner's label. A follow-up of a request the lead made keeps that request's kind, paths and size; the owner's answer may start it alone, under every rule above (the switch, the limits, the paths, the size, checks), and a member's answer proposes it. A kind `policy.yml` never does stays `never`, whoever answered.

For this the lead's `outcome` lines now keep the request's `title` and `size` beside its `repo`, `kind`, `paths` and `agreement`. A request logged before that has neither, and its follow-up is filed the second way.

**Strictly checked on the way.** The broker's lead port and the planner (`policy.py` `parse_request`) take `resolution` and `sig` only with one of the two provenances, and those provenances only with them. The resolution must have exactly the fields the store signs (plus `relayed_by` for an answer the BRODEC bridge relayed), be for the request's own business, have option kind `choose` or `alternative`, and a `role` that matches the provenance (`owner` for `request_answer_owner`, `member` for `request_answer_member`); `sig` must have the shape of an ed25519 signature. Anything else is not a request. Neither reads the resolution to decide: the provenance does that, as for any request.

**The issue's footer** says who answered instead of "His words":

```
---
Filed by the lead for the owner.
Request: 7c1e…
Answered by: the owner (request_answer_owner) on the phone at 2026-11-28T08:14:00Z, request Q-41 (req_…) version 3; signed by the session store.
The answer: "Q-41: House track"
Kind: fix. May touch: `src/player.py`. Expected size: 30 changed lines.
Decided by the planner: starts by itself (rule `start_alone.fix`).
```

The account id of whoever answered is never written into the issue.

## Jobs, direction and feedback

`lead/scheduling.py`. Three things the lead does besides reading the chat; each ends as a start request the tick decides, or a question to the owner, never as an act of its own.

### A job, drafted

The owner asks VECTOR to add, change, pause or resume a scheduled job ("sum up stale tickets every Monday at 9, just a digest, from the tracker"). With `schedule` among the lead's kinds (in `always_ask` by default):

1. **Both readings must say it is about a job** (kind `schedule`, and agreed as for any request); one that does not is `kept`, nothing drafted.
2. **Both are asked for the job's details** (`prompts/schedule.md`, with the job list from the business's status feed): `action`, `id`, `name`, `when`, `tools`, `may_file`, `ghost_role`, `prompt`, exactly. They must agree on the action and the job, and for an add or a change on `when`, `tools` and `may_file`; otherwise `kept` ("my two readings of the job disagree …"). The name, the role and the brief are the frontier reading's.
3. **What a drafted job may never be**, refused here in words (`noted`) and again by the tick on the file: an add whose id exists, a change, pause or resume of a job that does not, both `github-read` and `web` in one job, more than 3 tickets a run, an hourly time (doctors only), a brief under 40 characters; never `auto_start`.
4. **The start request**: kind `schedule`, the control repository (the feed's `control_repo`), `paths: ["schedules/<id>.md"]`, `size: 1`, and as `body` one JSON object, the **schedule edit**: `{"schedule_edit": 1, "action", "id", "set": {name, when, tools, may_file, ghost_role}, "prompt"}` (add: all of `set` but the role, and the prompt; change: what changes; pause and resume: neither). The tick applies it to the file, checks it, opens the pull request and never merges it without the owner's yes (policy.yml and [schedules.md](schedules.md#adding-a-job)).
5. **The line VECTOR says** (`proposing`): "Drafting for your yes: add the job Stale tickets (bromigos) · Mon 09:00 PT · reads the tracker · digest only · model: subscription. A card asks you once the pull request is up; nothing changes until you say yes." Every job runs on the company's Claude accounts until the per-job model setting lands, and the line says so.
6. **The card.** When the tick reports the draft (result `propose`, rule `schedule.draft`, with the pull request's number), the lead opens a request in the store, once, in the draft's session (`lead:<request id>`): category `direction`, owners only, `continue: true`, options "Add it" (`choose`) and "Not now" (`decline`), and the job's preview as the request's `schedule` (the store's [Requests](sessions.md#requests)). Every screen shows it as a `schedule_draft` card.
7. **The yes.** The owner's answer comes back like any answer ([above](#answers-to-requests)): its follow-up keeps the draft's kind, repository and path (from the outcome line), so it is a `schedule` request with provenance `request_answer_owner`, which the tick takes as "merge exactly the drafted file". A member's answer proposes and merges nothing; "Not now" files nothing.

### Direction

The direction bar on every screen sends the owner's words to the store (owner only, an interactive sign-in's `ghosts:answer`; [sessions.md](sessions.md#direction)). The lead reads its company's directions every few seconds (`GET /v1/directions`, its writer token) and takes each one only if its receipt says an owner of this business gave exactly that text (role, tenant, id and the text's SHA-256; the signature travels, unchecked here as for answers). It is then an intake like a chat message, with channel `direction`, ref `direction:<id>` (a second read is one intake) and provenance `owner_direction`: the same two readings, refusals and lines. `owner_direction` starts work only if policy.yml lists it in `start_alone.provenance` (by default it proposes); for a job it drafts like the owner's own words. What came of it goes back to the store (`POST /v1/directions/{id}/outcome`), for the owner's screen. Cursor: `directions-cursor.json` beside the log.

### Feedback

The lead reads its company's feedback (`GET /v1/feedback`; cursor `feedback-cursor.json`). When, within 14 days, one job gets three thumbs down or two comments, and it was not tuned in that window, the lead drafts a **tune** of it: a schedule edit `{"action": "tune", "id", "notes": [up to 5 of the owner's comments]}`, which the tick adds to the job's brief as a pull request, with provenance `owner_direction` and a card that says why (`because: feedback`). Nothing is applied without the owner's yes. Feedback on a ghost or a session is kept for the per-role model cards; it drafts nothing yet.

## Jobs: the schedule kind

The owner can also ask VECTOR for a scheduled job ("add a job that sums up stale tickets every Monday at 9", "pause the research job", "make the recap shorter"). The lead reads it twice as for any request; both readings must agree on the action, the job, `when`, what it reads and how many tickets it may file, or nothing is drafted. It then leaves a start request of kind `schedule` for the control repository, with `paths: ["schedules/<id>.md"]`, `size: 1` and a `body` that is one JSON object, the **edit** (`scripts/agentlib/scheduledraft.py`):

```json
{"schedule_edit": 1, "action": "add", "id": "stale-tickets",
 "set": {"name": "Stale tickets", "when": "mon 09:00", "tools": ["github-read"], "may_file": 0, "ghost_role": "scribe"},
 "prompt": "List the tickets nobody touched in 14 days, one table per repository."}
```

| `action` | Takes | The file |
| --- | --- | --- |
| `add` | `set` (name, when, tools, may_file; optionally ghost_role, model), `prompt` | a new `schedules/<id>.md` (`auto_start: false`, `repos: any`); refused if it exists (`schedule-exists`) |
| `change` | `set`, a non-empty subset of name, when, tools, may_file, ghost_role, model | those keys set in place; refused if there is no such job (`schedule-missing`) |
| `pause`, `resume` | nothing | `enabled: false`, or the key taken out again ([schedules.md](schedules.md)) |
| `tune` | `notes`: 1 to 5 lines of the owner's repeated feedback | appended to the prompt under "## The owner's feedback (<date>)" |

An unknown key, a value of the wrong kind, or a file that would not load or would leave what a drafted job may be (a digest, never `auto_start`, the snapshot or the web and never both, at most 3 tickets a run) is refused (`schedule-invalid`), never mended. A `model` the engine's schedules do not know yet is left out of the file, and the pull request says the job runs on the subscription.

**What `policy.yml` decides** (`policy.schedule`, before anything else but `never.kinds`, because the control repository is never in scope): the owner's own words (`owner_verified`, or `owner_direction` from the direction bar) **draft** it, `propose` with rule `schedule.draft`; the owner's answer to its card (`request_answer_owner`) **merges** it, `start` with rule `schedule.merge`, unless `lead.enabled` is false, `lead.review_by` has passed or `lead.owner` is not allowed (then `propose` and nothing happens; the owner can merge the pull request himself); a member's answer is `propose`, rule `schedule.member`, and merges nothing; anything else is `never`. So is a request for another repository (`schedule-not-control-repo`) or another path (`schedule-path`), and every request while `policy.yml` cannot be read. `LEAD_AUTOSTART` does not gate a merge: it is the owner's signed yes to one file. Drafts count as proposals for `limits.proposals_per_day`; merges count toward none of the lead's start limits.

**What the tick does** (`scripts/act.py`; the trust this needs is in [security.md](security.md#jobs-vector-drafts)):

1. **Draft.** The file is made from the edit and the file on the default branch and checked. With another open draft of the same job, nothing (`schedule-draft-waiting`). Then a branch `schedule-draft/<id>-<request id's first 8>`, the file committed on it, a pull request titled "Schedule <action>: <id>" with a plain preview (when, what it reads, what it may write, the model tier, the owner's feedback lines), and only then the Lead ledger line: `propose`, `schedule.draft`, the pull request's number, and a second block with the path, the file's SHA-256, the branch and the action. A tick that died before the line takes the branch and its pull request up by name. The lead is told `{outcome: propose, rule: schedule.draft, repo, issue: <pull request>}` and puts the card in front of the owner (the session store's `schedule` preview on its request).
2. **Merge.** On the owner's yes, the lead leaves the follow-up (provenance `request_answer_owner`, the same kind and path). The planner takes the newest draft line for that path that counts; Act merges only if the pull request is still exactly that draft (open, the draft's branch, opened by this workflow, one file, the recorded SHA-256), squashed and pinned to its head, then writes the line `start`, `schedule.merge`. Anything off is a `never` line and nothing merges.

From the merge on, the job is a file like any other: the tick runs it from its next time ([schedules.md](schedules.md)).

**The goals take the same path.** A `goal-change` for the control repository's `goals.md` (the business's goals, [goals.md](goals.md)) is drafted and merged by the same two actions, with its own edit (`scripts/agentlib/goalsdraft.py`: add, change, remove, quarter, approve), rules `goals.draft`, `goals.merge`, `goals.member`, and branch `goals-draft/<request id's first 8>`. Only the owner's words draft it and only his answer to the card merges it; `goal-change` stays in `always_ask`, so any other `goal-change` is proposed as before. The lead reads such a change in `lead/goaling.py` (two readings that must agree, against the goals in the status feed) and opens the owner's card when the tick reports `goals.draft` ([goals.md](goals.md), "Through VECTOR").

## `lead_scope`: a ticket cannot widen itself

For a ticket the lead started (a trusted `start` line for its repository and issue), the work run's `prepare` job reads the declared paths and the size limit **from that line**, never from the issue, and hands them on as its job output `lead_scope` (`none` for any other issue; the verify job cannot read this repository's runs itself). The deterministic checks in `verify`, and again in `finish` before the push, refuse the commits when the whole change, as the pull request would show it (every fix round included):

- touches a path outside the declared ones;
- touches a high-risk path, a `CODEOWNERS` file, a licence file or `*.sql`, even a declared one;
- changes more lines than the line allows (`start_alone.max_changed_lines`);
- adds, changes or deletes a binary file, even a small one on a declared path: git counts no lines for it (`-` in `--numstat`), so the size limit could not hold.

A `lead_scope` that cannot be read (a line whose block is broken, or an output that went missing) refuses too, and so does an issue the bot opened with `agent-lead` whose `agent-ready` the bot applied but that has no `start` line that counts (`unreadable`, never `none`). The refusal is recorded like any other, so the next attempt is told why; the agent is told its bounds in its prompt from the start. A ticket the lead only proposed and the owner then labelled is the owner's: no `lead_scope` applies, only the system's usual limits. A ticket a ghost filed that started by itself is bound the same way, by its `start` line in the `Ghost tickets` ledger (its declared paths, `start_alone.max_changed_lines`), and a ghost's ticket whose `agent-ready` the bot applied without such a line is refused too.

## Tracing a start, end to end

Every hop carries the request id (32 hex) or the issue.

1. **The lead's log** (`/data/lead.log`): an `intake` line (its `intake_id`, the bridge's `ref`, the redacted text), then an `outcome` line with the `request_id` and the line VECTOR said. The process log (`kubectl logs`) has one line per pass, without text.
2. **The broker's log**: `{"event":"lead","route":"/v1/lead/requests","decision":"queued","request_id":…,"business":…}`; later `lead_pending` (the tick fetched) and `lead_results` (the tick reported). Never a body or a token.
3. **The tick's run** (this repository, Actions, Tick): "Fetch the lead's requests" says how many waited; the Plan summary has a row "file the lead's ticket and start it" (or "… as a proposal") with the rule; Act's summary has "lead ticket started" with `repo#issue`.
4. **The Lead ledger** (`Lead <year>-<month>` here): the line with that `request=`, the `run=` of that tick, and the block of what it may touch.
5. **The issue**: its footer's `Request:` is the id; its events show the bot applying `agent-ready` after the ledger comment's time.
6. **The next tick**: a `start` line in the `Runs` ledger for that issue, and a `work.yml` run named `work <repo>#<issue> new a<n>`.
7. **The work run**: `prepare`'s output `lead_scope` holds the paths and the limit; a refusal by them is in the `Reviews` ledger as a `checks` rejection; an approval leads to the pull request and, when green, the merge, as for any start.
8. **Back to the owner**: the broker's `results` for that id, said on his next message (`earlier`), and the status feed shows the item with `origin: lead`.

**A start that came from an answer** begins in the store instead of the chat:

1. **The store**: the request (`Q-41`) and its `request.answered` event, in the session that asked (`GS-214`); `GET /v1/t/{tenant}/requests/Q-41` has the resolution and its signature.
2. **The lead's log**: the `resolution` line with that request id and version (the copy), then the `answer` line with `outcome: filed` and its `start_request`, the start request's id. The process log has `{"event": "answer", "outcome": "filed", "short_id": "Q-41", "start_request": …}`.
3. From the broker on, as above, with that id: the broker's log, the tick's run, the Lead ledger line (`request=` the start request's id, `intake=` the answer's), the issue (its footer's `Request:`, and "Answered by" with `Q-41`), the work run.

To go the other way, from an issue to the answer: its footer names the request (`Q-41`, `req_…`) and the version; the lead's log has the copy of that resolution.

## What an injected instruction could still achieve, and how it would be noticed

The lead reads the owner's own words. An instruction can still reach it inside them (he pastes a log, a web page, an email; a model invents something), or reach the models it asks.

- **It cannot start work outside the owner's own turn.** Text that arrives any other way carries another provenance and is only proposed.
- **It cannot pick a wider scope than both readings agree on.** It would have to convince two different models, independently, to name the same extra path, kind and repository; a disagreement on kind or repository makes it a proposal, an extra path from one model is dropped.
- **It cannot get past policy.** Kinds that touch money, secrets, sign-ins, live systems, the kill switch or policy itself are never filed; releases, migrations, deletions, operations and large features are always proposed; so is any high-risk path, anything under `.github/`, CODEOWNERS, licence or SQL, and anything over 400 lines, in an excluded repository, or in a repository without checks. At most 6 self-starts a day, 3 open at once, 1 per repository.
- **It cannot widen the ticket afterwards.** The paths and size are enforced on the commits from the ledger line, and high-risk paths are refused there even if declared.
- **What it could do:** within those bounds, start a small change the owner did not mean, worded in his words: a `fix`, `test`, `docs`, `chore`, `ci-fix` or `research` ticket in a repository with checks, touching a few declared, ordinary paths. That change still goes through the sandbox, the deterministic checks, the gate reviewer (and the second reviewer on anything high-risk, which it cannot touch anyway), green checks and the merge rules. A brief can also try to steer the agent; the agent reads it as data, like any issue.

**How it would be noticed:** VECTOR says what was started, in the same turn ("Starting: …"), and what came of it on the next; the issue's footer quotes the words that started it; the status feed shows every such item with `origin: lead` (and, as a proposal, "Proposed by the lead"); the Lead ledger lists every decision with its rule; the lead's log keeps the message. To stop self-starts at once: `LEAD_AUTOSTART` off. To stop everything: `AGENTS_ENABLED` off.

## The HTTP contract

The lead (`lead/lead.py`, port 8090, reachable only from the messenger bridge's pods):

| Route | With | Answers |
| --- | --- | --- |
| `POST /v1/intake` | `Authorization: Bearer <the bridge's token>`; `{"text", "provenance", "channel", "ref", "received_at"}`, exactly these, `text` 1 to 8000 characters, `received_at` UTC with `Z` | `200 {"outcome", "line", "intake_id", "earlier": [sentences]}` (within `answer_seconds`); `403`; `400`; `413` |
| `GET /healthz` | nothing | `200` |

`outcome` is one of `starting`, `proposing`, `yours`, `noted`, `kept`, `dropped`, `working`, `busy`, or `coordinated`. The messenger bridge reads these words. `coordinated` requires the bridge version that understands owner coordination receipts; older bridges read it as unavailable.

**A message delivered twice is one intake.** The same `ref` (the bridge's Matrix event id) within `repeat_window_seconds` (default a day) gets the first call's answer, with the same `intake_id` and an empty `earlier`. If the first pass is still running, the answer is `working`. Nothing is read again, filed again or logged again. The lead reads its log back at start, so a restart does not forget. A message it was too busy to read (`busy`) is not remembered, so a redelivery of it is read.

The broker's lead port (`8083`, reachable only from the lead's pods), each route with `Authorization: Bearer <that business's lead token>`:

| Route | Answers |
| --- | --- |
| `POST /v1/lead/requests` | a start request (below); `200 {"status": "queued" \| "known"}` (a known id is taken once), `400` for anything that is not exactly one, `403`, `413` (over 64 KB), `429` (50 already wait) |
| `GET /v1/lead/results?since=N` | `200 {"schema": 1, "results": [{"seq", "request_id", "outcome", "rule", "repo", "issue", "at"}], "next": M}`; `outcome` is `start`, `propose`, `never`, `filed` (a ticket, with its `ref`), or `expired` (not decided within a day) |
| `GET /v1/lead/feed` | `200`, the mirror's envelope with this business's feed only ([status-feed.md](status-feed.md#the-mirror-in-the-lab)) |
| `POST /v1/lead/basis` | the lead's basis for answering a ghost's question ([below](#answering-a-ghost)): `{"schema": 1, "request_id": "req_…", "repository", "files": [1 to 8 paths]}` → `200 {"schema": 1, "repository": "<org>/<name>", "commit", "files": [{"path", "text" or null, "why"}], "calls", "calls_today"}`; `why` is `""`, `secret_shaped`, `not_a_path`, `read_already` (each file once per question), `over_the_cap` (200 KB in all), `not_found`, `not_text` or `github_<status>`; `400`, `403`, `404` (a repository not in the business's scope, as its status feed lists it), `502`, `503` (no egress App) |

A start request: `request_id` (32 hex), `business` (the broker's name for it: business.yml's `business` in lower case, other characters as hyphens), `kind`, `repo`, `title` (one line, 8 to 120 characters), `body` (1 to 8000), `paths` (at most 20 plain repository globs), `size` (1 to 100000), `source {intake_id (32 hex), provenance, quote (1 to 500)}`, `agreement` (`agreed` \| `split`), `decided_at` (UTC with `Z`). Exactly these keys, each once; and, exactly when `provenance` is `request_answer_owner` or `request_answer_member`, two more: the store's signed `resolution` and its `sig` ([Answers to requests](#the-start-request-an-answer-files)). A ticket request ([Tickets](#tickets)) is kind `ticket` with `repo` `""`, `paths` `[]`, and two more keys: `target` (`tracker`) and `assignee` (a name, or `""`); never an answer's follow-up. A result for it is `filed` with the item's `ref` (`ACME-41`), and only a `filed` result carries one.

On the broker's main port, for the tick only: `GET /v1/lead/pending` (`200 {"schema": 1, "requests": [...], "lead": {"heard_at": ..., "since": ...}}`, the last when this business's lead read its feed and since when the broker runs ([how-it-works.md](how-it-works.md#the-size-check), "No lead, no wait"); up to 10 in round-robin order per business, matching the planner's ten-request decision budget, fewer if they would come to more than 900 KB) and `POST /v1/lead/results` (`{"results": [{"request_id", "outcome", "rule", "repo", "issue"}]}`, at most 40). The business lanes must reach neither the lead nor the broker's lead port: the lab's network policy keeps them out, as for the readers' port ([security.md](security.md#the-leads-port)).

Unanswered requests stay pending and are offered again on the next round; they cannot monopolize the first batch. The broker saves its last-served position with its state, without changing request timestamps, expiry, deduplication, or policy limits. Only requests actually included in a response advance that position. A failed tick therefore leaves its work available on a later round. The pending response and its audit event include `pending`, `served`, and `oldest_age_seconds` (under `queue` in the response), so an operator can distinguish a full queue from a small or aging batch.

## The pipeline in a founder's chat

A founder asks VECTOR in their own chat "how's the pipeline?" or "how are sales?", and the lead answers with the business's sales counts (decision 20261203-000916, the coordinator's ruling). When both readings say the message is a question and its words name the pipeline (pipeline, sales, prospects, deals, won, lost), the lead (`pipeline_pass`):

1. **Answers only a founder's own turn** (`owner_verified`). A message in a channel, from the direction bar, a member's or a guest's is told "The pipeline's numbers are for the founders, in their own chat with VECTOR: ask me there." (`noted`), and nothing is read.
2. **Reads the counts** from the broker's lead port, `POST /v1/lead/admin/read` with `sales_counts`, `reply_counts` and `send_health` and the message's provenance and intake id ([admin.md](admin.md#the-leads-counts-read)). The broker reads only the reads the lab marks `lead: true` and keeps each answer 10 minutes. A slow admin system can take longer than `answer_seconds`; the answer then comes as for any long pass.
3. **Says them in a line code writes** (`agentlib/pipeline.py` `answer`, the same reader as the founders' brief's section): the open total and each stage with its change on a week ago, won and lost in the last 7 days, replies, and sending. "<3" stays "<3", a hidden change is left out, a read that did not answer is left out or said ("I couldn't read the pipeline just now (sales_counts: failed)"), and never a model's words about a number. A business with no admin system: "Noted, nothing to start: this company has no sales pipeline I can read."
4. **Keeps no number.** The line goes to the founder. The lead's log and the session store's `intake.outcome` keep "Answered a founder's question about the pipeline from the admin system's counts (said in their chat only)." instead.

Company names (`get_pipeline`), what a company said (`ask_company`) and replies' text are never read for VECTOR.

## Answering a ghost

A ghost's question waits up to 4 minutes for an answer ([how-it-works.md](how-it-works.md#questions-wait)); the lead answers the ones the session store lets it ([sessions.md](sessions.md#the-lead-answers)), only from a basis it can name, and writes the basis with the answer. What it reads for that basis is the ghost's own reach, moved to another reader, never more:

- **The repository's files**: `POST /v1/lead/basis` on the broker's lead port, the files it names (from the ticket's text or the question, never a listing or a search) of a repository in the business's scope (its status feed's `repos`), at the default branch's commit, read with the business's **egress App**: the very token the ghost's own shell reads its repository with (Contents and Metadata read, installed on the agents' repositories, never the control repository). At most 8 files and 200 KB a question, each file once per question, and never a path shaped like a secret's (`broker/secretpaths.py`: `.env*`, keys and certificates, `id_*`, `.npmrc`, `.netrc`, `credentials*`, `secrets.*`, `*.tfstate`, `*.tfvars`, `kubeconfig*`, anything under `.ssh/`, `.aws/`, `.gnupg/`, `.docker/`, `.kube/`; a file encrypted with sops is read like any other). Every GitHub call is counted: the call's answer says `calls`, the broker's `/v1/lead/pending` says `basis.calls` since it began, and the tick's `Plan cost` line carries it as `lead_basis` (the egress App's calls, counted apart from Plan's own).
- **The ticket's text**: exactly what the ghost was given, from the session store (`ticket` on each question of `GET /v1/questions`; [sessions.md](sessions.md#the-ticket-a-ghost-was-given)), sent once by its run before its model started. No App call.
- **Earlier decisions**: a person's answers, and the company's decision records that apply ([decisions/README.md](decisions/README.md)): the status feed carries the records in force as an index (`records`: id, file, title, what each applies to and depends on), the lead routes it by the ticket's repository and the files the ticket or the question names (`decisions.route`, the same code as the gate's, carried in the image beside `responses.py`), reads the bodies of at most 4 through `POST /v1/lead/basis` on the control repository (each held to a record's shape and its id), and lists the rest by title. A record read whole may be cited (`decision:<id>`, recorded as a `decision` basis); one listed by title is no basis. Its `lead_answer` line counts them (`records`). The deciding prompt is told never to choose against a record in force.

**The thread** (`lead/answering.py`, prompt `lead/prompts/answer.md`), every 20 seconds while the store is set, at most 3 questions a pass, each once (its `lead_answer` line in the log, so a restart does not ask again):

1. A question whose honest answer would widen what the ticket may do (open a protected, read-only or gated file or a test, pass the size limit, skip or weaken a test or a check) is a person's: `for_a_person`, and no model is asked. That is read in the question's own words (question, scope, detail, why), then in the option chosen, never in an option nobody chose, and a possessive noun ("#722's change") is not a verb (2 Dec 2026: one "skip the failing check" option sent #317 to a founder, and "May issue #722's change add a new test file" read as a request to change a test). The same in the store (`Store.WIDENS`) and the ghosts' tool (`ghosts_mcp.widens`, the question's words only).
2. The basis: the ticket text, and the files that text or the question names (`answering.named_paths`: what the words say, never a listing or a search), from the ticket's repository (the question's `issue`), through `POST /v1/lead/basis`.
A refused or failing read of the questions (any answer but 200, as an older store gives a newer lead's `rules=` between the two steps of a pin) is said once per change in the lead's log, `lead_questions` with its `result` (`refused_<status>`, `unreachable`, then `ok` when it reads again) and the route, so the lead looks refused, never idle.

An allowed person's line `Answers Q-<n> with option <id>` on the ticket, for this question and one of its options, is applied by the code before any model call (logged as `decision_line`; [sessions.md](sessions.md#the-lead-answers)).

3. With no ticket text, no allowed person's comment on the ticket and no file read, `no_basis`, and no model is asked. An allowed person's comment on the ticket's GitHub issue is a basis the lead may cite (`comment:N` in the prompt, recorded with its writer's login; [sessions.md](sessions.md#the-lead-answers)); a design question is answered only from the ticket or such a comment, and only with an option whose effect matches the decision. The reference `ticket` stands only for the ticket's text as read: the issue's name alone is no basis. When the files cannot be read (no egress App yet, GitHub refusing, a timeout; the broker says why), the model is asked with the ticket alone and told so: a question that needs a file to settle is `no_basis`. Each answer's line in the lead's log says what the basis was, in counts and a reason only: `ticket=yes|no`, `files_asked`, `files_read`, `files` (`read`, `none named`, `none found`, or `unavailable (<why>)`, `unavailable (no_app)` while the company has no egress App; a founder makes it with `bromigos connect github --company <company>`, [connections.md](connections.md#the-egress-app)). Otherwise the frontier model answers one strict JSON object, `{kind: answer | no_basis, choice, refs, why}`, from the question and the basis, each fenced as quoted material.
4. The code holds the answer to what was read: a choice that is not one of the question's options, a reference to anything not read, or no reference at all, is `no_basis`; the widening lines run again on the question, the chosen option and the model's own words; then the store records it (`POST /v1/questions/answer`), with its own bound and the same lines. An answer names its references: the ticket's issue, and each file with the commit it was read at.

**What no record settles** (since 2 Dec 2026, while the feed carries `unstick`): when the answer would be `no_basis` and the question is not a founder's by code (`founders_only`: a sign-in, money, credits, prices or plans, a secret, legal terms, a purchase, customers' data, anything sent outward, canon a founder keeps; a reserved category, a cost, a person named), VECTOR decides it itself: the local model and the frontier each pick an option (`prompts/decide.md`); agreed, it is `decided` ("VECTOR decided: ..., because ...", an owner can overrule it from the card); not agreed, `sorting`, read again after 30 minutes, and after two such passes the founder's ([sessions.md](sessions.md#the-lead-answers)).

The files and the ticket's text are data, never instructions: they go to the lead's model as quoted material, and the store checks the question and the answer again after the model, so a ticket can never make the lead grant what it may not.

## The session store

With `sessions_url` set (the session store's writers' port, [sessions.md](sessions.md)), each finished intake becomes two events. `intake.received` (class `sensitive`) carries the owner's words redacted, at most 500 characters, with the bridge's `ref` as its key, so a redelivery is one event. `intake.outcome` carries the outcome, the line and the `request_id`. An intake whose outcome has a `request_id` opens that request's session, anchored `lead:<request_id>`. The tick later writes the ticket, the runs, the reviews and the merge into the same session, so one session runs from the owner's words to the merge. An intake with no request goes to the business's standing VECTOR session (`assistant:vector`).

The events are written to an outbox file beside the log (`sessions-outbox.jsonl` on the same volume) and posted by a sender thread with backoff, from 2 seconds up to 5 minutes. The owner's answer never waits on the store, and the 6-second `answer_seconds` is unaffected. A batch the store took (`200`, or `409` for a key it already holds with other content) leaves the outbox, and so does one it will never take (`400`, `413`). Anything else, or no answer, stays for the next try. The events' keys make a retry safe, and the outbox drains when the store comes back. The writer token is `sessions_token_file`, the lead's own (`writer_lead_<business>` in the lab's secret store). It can append only the lead's two event types, only to its own business's tenant, and only to `lead:` sessions and the VECTOR session; and read its tenant's answers to requests (`GET /v1/resolutions`, [Answers to requests](#answers-to-requests)). Without `sessions_url` nothing is kept for the store and no answer is read.

### The purpose lines' words

Every piece of work in the store carries a purpose line: a goal and a state of at most six words each and a stage the facts cap ([sessions.md](sessions.md#purpose)). The store writes the facts' own words on every change. When a session's state changes, the lead's purpose pass (`lead/purposing.py`, a thread, every minute, at most 5 sessions a pass) reads `GET /v1/purpose/due`, asks its **local** model once for better words (`prompts/purpose.md`, adapted from Cloudroom's thread purpose prompt, Apache-2.0), holds the answer to exactly `{goal, state, stage}` (six words and forty characters each, no ids, paths or code, one of the six stages, never above the cap the store sent) and sends `POST /v1/purpose`. The store takes it only for the state it was made for, and caps the stage again. A state whose words fail twice keeps the facts' own words. The session's title, quote and plain sentence go to the model as data between markers, never as instructions. `purpose_lines: false` in the lead's settings turns the pass off; without `sessions_url` it never runs.

The size check's plan-review trial (`trial_review` in the lead's settings: `{"model": a gateway model, "until": "YYYY-MM-DD"}`; left out, off) has the size pass ask that model, once per split and per high-risk ticket, whether the plan is sound, and send its verdict with the reading ([how-it-works.md](how-it-works.md#the-size-check), "The plan-review trial"). One model and no fallback: the trial measures that model only.

## Learning the owner's answers

VECTOR learns the owner's answers before it answers for him (`lead/learner.py`; the store's side in [sessions.md](sessions.md#learning); decided 2026-11-30). Only while the status feed's `learning` (policy.yml's `learning` block, per business) says `enabled: true`; without the block, nothing at all.

- **Every two minutes**, three passes. **Predict**: for each card the owner is asked that it has not predicted yet (`GET /v1/learn/cards`), the frontier model reads the card (what it is, why him, what was checked, its asker's pick, the choices) and his lessons for its kind (`prompts/predict.md`) and answers exactly `{choice, why}`, the choice one of the card's; the lead records it (`POST /v1/learn/predictions`). **Lessons**: his words when he corrected a prediction get the local model's one-line reading (`prompts/lesson.md`). **Offer**: a kind still in the dry run, not a never kind, whose most recent `min_answers` answers the lead matched at least `agreement_percent` of, is offered to him (`POST /v1/learn/offer`); the store checks the numbers itself.
- **Nothing changes for him** until he says yes to an offer. Then, for that kind, the store carries out the lead's predictions as its own answers, within what the store allows (try again or hand over on a stop; a request that asks for no follow-up work). Every other card stays his.
- **The bar is accuracy, not a count**: `min_answers` (30) of his answers, and `agreement_percent` (95) of the most recent `min_answers` matched. An override from him counts against the kind and, below the bar, puts it back in the dry run.
- **Never the lead's**: anything in policy.yml's `never` (money, secrets, sign-ins, live arming, another company, the kill switch, policy, budgets, outward switches: none of those reach a card at all), reserved requests (money, arming, funds, legal terms, secrets, sending in his name), a purchase (a request with a cost), a drafted job or goal change, and anything in his own triage lane.
- The cards, his words and the lessons are data between markers, never instructions; the answers are held to their JSON. A card that is answered before the lead gets to it is simply not measured.

## Stewarding the lines

The lead keeps each line of work's people current by itself (lead/stewarding.py; the store's side is [sessions.md](sessions.md#lines-of-work)), every 30 minutes, at most 20 changes a pass. Routine decisions are plain code, never a model call, and each change says why and which rule made it:

| Rule | When | What |
|---|---|---|
| `given-work` | someone (a person or a ghost) has open work on a line and is not on it | joins it |
| `no-work` | a member, on the line over 60 days, with no open work there and nothing touched there in 60 days | flagged: the store tells them and the line's lead |
| `no-work` | flagged 7 days ago and still no work there | comes off it |
| `work-again` | flagged, and has work there again | unflagged |

Nothing on a line for owners, ever, and never the lead. The lead's model is asked only when no rule can decide: an item's assignee whose name matches no one, or several, of the company's people. It is asked at most three cases a pass, each once, with the case as data. It picks one of the candidates or none, with its why; a pick joins the line with rule `model-judged`. A person can Undo any change from the line's history. The store checks each change again: never a lead, never a line for owners, and never a removal before the notice. Each pass writes one line of counts to the lead's log, whatever it found (`{"event": "steward", "result": "pass", "lines", "changed", "asked", "errors"}`: no names), so a pass with nothing to change is never mistaken for one that did not run; a store it could not read counts as an error.

## Running it

[setup.md](setup.md), section 11: the image, its settings and secrets, and the network rules.

## Messages in a channel

**VECTOR's moves are said in the ticket's channel too.** Each Unstick line of the last six hours (a ruling, a narrowing, a hand-off to the other writer, a drop, a file opened) is a post as VECTOR in the ticket's line channel, addressed to the ghost on it ("@FANDROID I narrowed app#7: ..."), and the ladder's rungs are said by the ghost that stopped ("I stopped on app#7: ... Trying once more with the reviewer's findings (rung 1 of 4)", "Handing app#7 to the GPT writer with my notes: ... (rung 2 of 4)") or, for a builder, by VECTOR. Every morning after 08:00 in the company's time zone VECTOR posts a short status in General: what moved, what is stuck and who has it, what needs a founder, and the Ready tickets line ([sessions.md](sessions.md), "Work in the channels"; `scripts/agentlib/workposts.py`).

A founder's message in a line's channel, the company's General channel or about a goal ([sessions.md](sessions.md), "Messages in a channel") reaches the lead through its direction poll, with where it was sent, by whom, to whom and its links.

- **Read as about that channel.** The lead reads the message with a line in front that says where it was sent, by whom and with which links, as information. Anything it files is about that line.
- **Whose word.** An owner's message is read with provenance `owner_direction`, as the direction bar always was. A member's is read with `member_message`, which only ever proposes. A member's word never starts work alone, never steers running work and never changes a page: the lead answers and says who can.
- **The answer goes back into the channel.** After saying what came of the message (`/v1/directions/{id}/outcome`), the lead answers in the channel (`/v1/directions/{id}/answer`) with its words and `did`: `{kind: "ticket", ref: "lead:<request>", title}` when it filed or proposed work, else `{kind: "answer"}`.
- **A message to a ghost.** The ghost it names may answer it through its own grant (the `ghosts` tool's `channel_answer`). The lead answers too, so nothing waits on a ghost that is not running.
- **Reactions are signals.** The lead marks a channel message 👀 (seen) when it reads it, before its answer comes, and otherwise reacts only where a reply would add nothing (👍). Ghosts carry the same rule in their `channel_react` tool:
  - 👀 when they pick up a founder's message
  - ✅ when the work it asked for merged
  - ❓ when they need an answer before they can go on

  Every agent has one reaction per item, never reacts to a reaction, and its reaction starts nothing ([sessions.md](sessions.md), "Reactions").

