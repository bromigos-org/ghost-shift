# The lead: an owner's guide

This page is for the owner and the people who run the fleet. It answers four questions about the lead, the part of VECTOR that turns what you say in chat into tickets:

1. What does it start by itself?
2. What does it always ask you about first?
3. What does it never do?
4. How do you pause or stop it, and where are the decisions it works by?

Every answer here comes from `policy.yml` at the root of the control repository. The tick reads that file and decides each request by code (`scripts/agentlib/policy.py`, `check`). The lead only asks. The lists below are Bromigos's `policy.yml` as of 2026-12-25. Another business's copy has its own `policy.yml`, and that file is what decides there. The full technical account is [lead.md](lead.md); this page is the short version.

## How a request ends

You tell VECTOR something in your private chat ("fix the parser, it crashes on empty input"). The lead reads it twice, with two models. If both readings agree it is a request for work, the lead hands a start request to the account broker. The lead holds no credential and cannot file or start anything itself ([lead.md](lead.md#what-it-is-and-what-it-cannot-do)). At the next tick the request ends as exactly one of three things (the header of `policy.yml`):

| Outcome | What happens | What you see |
| --- | --- | --- |
| **start** | the ticket is filed and an agent starts on it within a tick | an issue filed by the system, labelled `agent-lead`, with a footer quoting your words; then `agent-working` and a pull request |
| **propose** | the ticket is filed and waits for a yes | the issue under Proposed. Who says yes depends on the kind ([Who decides a proposal](#who-decides-a-proposal)) |
| **never** | nothing is filed | VECTOR tells you, in one line, that this one is yours to do |

VECTOR tells you in the same turn which of the three it was. When anything is unclear, the lead proposes; it does not start. That covers two readings that disagree, a model that is down, an unreadable `policy.yml`, or a limit that has been reached ([lead.md](lead.md#what-it-is-and-what-it-cannot-do), "It fails closed").

## Starts by itself

A request starts with no question only when **every** one of these holds (`policy.yml`, `start_alone` and `limits`):

- **The kind** is one of the kinds in the table below.
- **The words are yours.** The messenger bridge must prove that you wrote them (`owner_verified`), or they must be your signed answer to a question in the session store (`request_answer_owner`). A member's answer, a guest, a group chat, text from an issue or a web page, or a model's own idea is only ever a proposal. Two more sources may start a ticket: a ticket a ghost filed for something it noticed (`ghost_filed`), and an item a scheduled job filed (`schedule_filed`). Each has its own caps in `policy.yml`.
- **The repository** is one the agents work on, and it is not in `start_alone.exclude_repos` (today one repository, which the owner paused). Its default branch must run checks (`need_checks: true`).
- **Public repositories**: the lead's own tickets are never filed in a public repository (`lead.public_repos: never`), because the ticket would carry your private words. A ticket the system itself filed may start in a public one (`start_alone.public_repos: true`), with its text held to the public guard ([lead.md](lead.md#public-repositories)).
- **The size**: the expected change is at most 400 changed lines (`max_changed_lines`). A larger expected change is proposed. A larger actual change is refused after the agent ran.
- **The paths**: the ticket declares the paths it will touch, and none of them is high-risk. High-risk means `review.high_risk_paths` in `business.yml`, anything under `.github/`, a `CODEOWNERS` file, a licence file, or `*.sql`. The work run refuses commits outside the declared paths ([lead.md](lead.md#lead_scope-a-ticket-cannot-widen-itself)).
- **There is room.** The system's own open self-started tickets stay under the work slots (`open_at_once: slots`) times `slots_share_pct` (15%). The merge-share guard gives the system's own tickets fewer slots while too few recent starts end in a merge (`merge_share`). What you ask for yourself is held by neither. There is no daily count ([lead.md](lead.md#the-limits-on-self-starts)).
- **Both switches are on**: `AGENTS_ENABLED` and `LEAD_AUTOSTART` ([below](#pausing-and-stopping-it)). `lead.enabled` must be `true` and `lead.review_by` must not have passed. Today it is `none`, so there is no such date.

The kinds that may start by themselves (`start_alone.kinds`):

| Kind | What it is |
| --- | --- |
| `fix` | a bug fix |
| `test` | a new or better test |
| `docs` | documentation |
| `chore` | upkeep that changes no behaviour (a rename, a cleanup, a config tidy) |
| `ci-fix` | making a repository's checks pass again |
| `research` | finding something out and writing it down |
| `theme` | a theme template for one tool in bromigOS. It starts by itself only in bromigOS, and only for its theme paths (`kind_scopes.theme`) |
| `feature` | a small new feature, within the 400 lines. It has started by itself since 2026-12-21; until then it always asked |
| `feature-large` | a larger feature. It has started by itself since 2026-12-22. The 400-line limit still holds: a larger one is the lead's to decide, and the size check cuts it into parts |

Even a start that passes all of this goes through every guard a hand-made start does: the sandbox, the deterministic checks, the gate reviewer, a second reviewer on high-risk paths, green checks and the merge rules ([lead.md](lead.md#what-it-is-and-what-it-cannot-do)).

## Always asks

These kinds are filed as a proposal and never start by themselves, whatever else holds (`always_ask.kinds`):

| Kind | What it is |
| --- | --- |
| `deps-major` | a major-version dependency upgrade |
| `release` | cutting a release |
| `migration` | a database or data migration |
| `delete` | deleting something: a repository, a branch, data, a feature |
| `ops` | an operation on running systems rather than a code change |
| `goal-change` | a change to the business's goals: north star, objectives, non-goals, priorities ([goals.md](goals.md)) |
| `message-out` | sending something outside the company |
| `new-repo` | creating a new repository |
| `follow-up` | a request that follows an answer, when the lead cannot reuse a request of its own or the request was reserved (money, arming, funds, legal terms, a secret, a send as a person). A ghost's own `follow-up` may still start within its line limit ([lead.md](lead.md#policyyml)) |

A request is also only proposed, whatever its kind, in these cases:

- it declares a high-risk path, as above;
- the request is over the size limit;
- the repository runs no checks, or is in `exclude_repos`;
- the words are not yours;
- `LEAD_AUTOSTART` is off;
- the kind is in no list at all.

A scheduled job you ask for ("add a job that sums up stale tickets every Monday at 9") is drafted as a pull request. It merges only on your yes ([lead.md](lead.md#jobs-the-schedule-kind)).

### Who decides a proposal

Code picks who says yes, never the proposal's own words (`policy.yml`, `triage`; [lead.md](lead.md#triage)):

- **The lead (VECTOR)**: the routine proposals (`triage.lead.enabled: true`). It reads each one twice and accepts or declines it, with a reason. An accept puts the item in the backlog; it does not start it. When the two readings disagree, the coordinator lane gets it.
- **A yes first** (the coordinator lane, `triage.roles.coordinator`): a proposed `ci-fix` (one that something else kept from starting), `release`, `deps-major`, `migration` and `ops`, anything under `.github/`, `CODEOWNERS`, other high-risk paths, a repository without checks, and proposals for `platform`. Since 2026-12-21 no person holds this lane: the next tick moves each item on, and one of these kinds waits for the lead's yes. One the lead is not sure of is yours ([lead.md](lead.md#triage)).
- **You**: the `never` kinds, the other `always_ask` kinds (`delete`, `goal-change`, `message-out`, `new-repo`, `follow-up`), licence files (`triage.owner.paths`), and any text about money, a secret, legal terms, an outward send or a purchase. Your lane holds only what is yours by `owner_lane`: money, a secret or sign-in only your account can give, legal terms, arming or the kill switch, a send in your name, or an act that needs one of your own logins ([lead.md](lead.md#the-owners-lane)).

## Never does

Nothing is filed for these kinds, not even a proposal. VECTOR tells you the request is yours to do (`never.kinds`):

| Kind | What it is |
| --- | --- |
| `money` | spending money, or anything that moves funds |
| `secret` | creating, reading, moving or changing a secret |
| `sign-in` | signing in with a person's account, or changing who can sign in |
| `live-arm` | arming anything that trades or spends with real money |
| `other-company` | work that reaches into another company's repositories, accounts or data: the companies on the engine stay walled apart |
| `kill-switch` | touching the kill switch, or anything that switches the agents back on |
| `policy-change` | changing `policy.yml` itself: what the lead may start |
| `budget-change` | changing a budget the founders set for the broker's acts |
| `outward-switch` | turning on the acts that reach outside the company |

One thing is not a request at all, so this list does not decide it: an act the founders listed in the broker's configuration, inside the budget they set there. The broker reserves under that budget before each call and refuses at the cap. Changing that configuration is a person's change, never a ghost's (`policy.yml`, the comment above `never`; [security.md](security.md)).

The lead also cannot change `policy.yml`, `business.yml`, a repository variable or a label. It cannot widen a ticket's paths or size after it was filed ([lead.md](lead.md#what-it-is-and-what-it-cannot-do)). `policy.yml` is one of the files only a person merges (`PERSON_MERGES` in `scripts/agentlib/controlpaths.py`).

## Pausing and stopping it

Pick the gentlest step that does what you need. Each step names what it stops and what keeps running.

1. **Self-starts only.** Set the repository variable `LEAD_AUTOSTART` to anything but `true`:

   ```sh
   gh variable set LEAD_AUTOSTART -R <org>/<control repo> --body false
   ```

   From the next tick, every ticket the lead asks for is filed as a proposal (rule `autostart-off`) and waits for your `agent-ready`. Everything else runs as before. To turn self-starts back on, set it to `true`. That also starts, once each and within every cap, the ghosts' and the jobs' tickets that were held only by the switch ([lead.md](lead.md#the-two-switches)).

2. **The lead, by a pull request.** In `policy.yml`, set `lead.enabled: false`, or set `lead.review_by` to a date after which the lead only proposes. The effect is the same as step 1, but it is written down and reviewed. A person merges it.

3. **One ticket.** Remove `agent-ready` from the issue and close its pull request (README, "Hand work to an agent").

4. **One ghost's running work.** Stop, pause or resume it from any screen: BRODEC, the ghost harness, or the session store's people API. Only an owner gives the order. A member's press opens a card for an owner to answer. On `stop`, the ghost ends before its next step, and what it did so far is kept only if it passes the usual checks. On `pause`, it holds until you resume it ([sessions.md](sessions.md#orders-stop-pause-resume)).

5. **Everything.** Set the kill switch, the repository variable `AGENTS_ENABLED`, to anything but `true`:

   ```sh
   gh variable set AGENTS_ENABLED -R <org>/<control repo> --body false
   ```

   No tick runs, so no request is fetched, filed or started. The lead's requests wait at the broker for a day, and then the lead is told they expired. Runs already going keep going unless you cancel them; the README's "Stop everything" has the command. When you switch the fleet back on, start the heartbeat again ([setup.md](setup.md), section 10).

6. **Harder stops.** Disable the tick workflow, or suspend the GitHub App so that every token the agents hold stops working (README, "Stop everything"). The broker's acts have their own stop file and `acts_switch` ([security.md](security.md)).

VECTOR itself has a manual kill switch that only the owner flips. Nothing automatic turns it off, and VECTOR cannot switch itself back on (company rule CR-9 in `company-rules.yml`). It lives with VECTOR, not in this repository. The steps above stop the work the lead starts; they do not turn VECTOR off.

## The decision list

What the lead decided, and the decisions it works by:

- **Each request it decided.** The tick keeps a monthly ledger issue in the control repository, `Lead <year>-<month>` (label `agent-state`), with one comment per request. Each comment records the outcome (`start`, `propose` or `never`), the rule that decided it, and the paths and size the ticket may use ([lead.md](lead.md#trust-when-the-bots-agent-ready-counts)).
- **Decision records.** [decisions/README.md](decisions/README.md) explains the records in `docs/decisions/`. Each record is one decision, with who made it and when; the newest wins. The ones about who may approve and what a ghost may write are there.
- **Standing decisions.** `standing-decisions.yml` (`SD-<n>`) holds your answers that settle questions for good. The lead reads it before it asks you anything, so a settled question is answered for you, or is only offered to you to confirm when it is reserved ([lead.md](lead.md#standing-decisions)).
- **The company's rules.** `company-rules.yml` (`CR-<n>`) says how the system works and what the company decided, each rule with why and when. The lead, VECTOR and the ghosts load it ([company-rules.md](company-rules.md)).
- **Questions waiting on you.** These appear in Needs you, and only for what is yours: money, arming, a secret, legal terms, a send in a person's name ([lead.md](lead.md#questions-for-the-founders)).
