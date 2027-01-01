# Who reads last month's ledgers

The tick and the workflows write their logs as monthly issues labelled
`agent-state` in this repository (`Runs 2026-11`, `Runs 2026-12`, ...). This
page lists the code that reads a month's log after the next month's is open,
what it reads, and whether it looks at the issue's state (open or closed).
It was written for control#4269, whose stop condition was "if
anything reads last month's log, report it instead of closing the logs", and
refreshed for control#4404, whose narrowed "Done when" is this
report: every reader, with its file and line, what it reads and whether it
filters by issue state, with no code changed and no log closed.

Line numbers are as of `3ac71d598a91057006fb29523b686247b0ba25d3` (main
when control#4404 last refreshed this page; this page's own commit changes no
script, so they hold there too). They drift as the code changes: the page is a
report taken at that commit, and tests/test_ledger_readers_doc.py holds it to
that commit's files, not to the working tree. The full list below was taken by
searching `scripts/` for every call of the shared readers
(`runtime.ledger_comments`, `ledgerread.comments`, `ledgerread.matching`,
`ledgerread.stored`, `ledgerread.one_comment`, the session store run's
`Reader.comments` and `comments_since`, review.py's `lines_with`, the shift
doctor's `ledger`, and the planner's `load_ledgers`), then checked by hand.

To refresh it at a later commit: put that commit's id above, run the test,
and move each row it names (`every_ledger_read_has_a_row`,
`each_row_points_at_a_ledger_read`, `each_named_reference_names_its_line`).

## The short answer

- **Yes, last month's logs are read.** Most readers take this month and the
  month before (`runtime.ledger_months`, two months by default); some read
  three, four, six or twelve months back, and the Security accepted ledger
  120 (a "no" does not expire). Only seven reads take this month alone
  (`months=1`); they are marked below.
- **No reader filters by issue state.** Every path lists the `agent-state`
  issues open and closed alike (`state="all"`, or GraphQL
  `states:[OPEN,CLOSED]`), then picks them by exact title; the session
  store's copy is kept by month, not by state. Closing a past month's issue
  changes no read; reopening one changes none either.
- Already said in docs/how-it-works.md ("readers look at this month's and
  last month's ... open or closed (closing one changes nothing)").
- A read with a window (`since`) still lists last month's issue, and asks
  for its comments with the window's start as `since`. GitHub's `since` on
  an issue's comments is by update time ("written or edited since then",
  `runtime.ledger_comments`; the store-first read says the same,
  `ledgerread.read`). So a windowed read returns lines from last month's
  issue while the window reaches back into last month (the Accounts reads,
  for example, during a month's first 8 days), and also, at any time, a
  comment on last month's issue that was edited inside the window.

## The shared read path (every reader goes through it)

| Where | What it reads | State filter |
|---|---|---|
| `scripts/agentlib/runtime.py:177` `ledger_months` | The months a reader takes: this month and the ones before (`count`, 2 by default). | n/a |
| `scripts/agentlib/runtime.py:241` `state_issues` (list at `:253` `state="all"`) | Every `agent-state` issue, through `state_list` or `gh.issues(..., state="all")`; then a GraphQL fallback at `:269` `labelled_issues_graphql` when a title is missing or a shard is full. | None: open and closed |
| `scripts/agentlib/github.py:1770` `state_list` (`:1774` `state="all"`) | The REST list behind `state_issues`. | None: open and closed |
| `scripts/agentlib/github.py:1607` `labelled_issues_graphql` (`:1618` `states:[OPEN,CLOSED]`) | The lag fallback. | None: open and closed |
| `scripts/agentlib/runtime.py:380` `ledger_comments` | The comments of each month's issue picked by title (`:400` `ledger_months`), from `state_issues` (`:402` `state_issues`); store-first through `:389` `ledgerread.comments` when the process has the store's lines. | None |
| `scripts/agentlib/ledgerread.py:901` `comments`, `:950` `_direct` (list at `:957` `state_issues`) | Store-first read: the session store's lines for the months, GitHub's tail after them, or GitHub's whole read through `runtime.ledger_comments` / `state_issues`. | None |
| `scripts/agentlib/ledgerread.py:981` `state_issues` (`:990` `runtime.state_issues`) | ledgerread's own list, `runtime.state_issues` kept once a step. | None: open and closed |
| `scripts/agentlib/ledgerread.py:585` `matching` (list at `:622` `runtime.state_issues`) | A strict reader's lines of a ledger holding a token: the store's copy says which comments, each read again from GitHub by its id; without a copy, GitHub's whole strict read (`runtime.ledger_comments(..., direct=True, strict=True)`). | None |
| `scripts/agentlib/ledgerread.py:853` `stored` | One ledger's lines from the store's copy in the run's `ledgers` file only; nothing asked of GitHub. | n/a (store, by month) |
| `scripts/agentlib/ledgerread.py:572` `one_comment` | One comment of the control repository by its id, wherever it is (`issues/comments/<id>`). | None |
| `scripts/agentlib/ledgerread.py:239` `read` (`:265` `months_back`) | The store copy is used only when it holds every month asked for. | n/a (by month) |
| `scripts/agentlib/ledgerread.py:782` `_born_in_ledger` | A ledger issue's history, to tell whether it was renamed or relabelled; it looks at `renamed`, `labeled` and `unlabeled` events, not at closing. | None |
| `scripts/agentlib/ledgerstore.py:59` `REGISTRY`, `:304` `months_of`, `:311` `months_back` | How many months back each ledger's readers read: 2 for most; Lead, Plane, Linear, Unstick, Ghost tickets 6; Experiments 3; Planted defects 4; Quick trial 12; Security accepted 120. | n/a (by month) |
| `scripts/ledgers_fetch.py:279` `fetch_ledger` | The `ledgers` job copies each ledger's months from the store for the run's readers. | n/a (store, by month) |
| `scripts/session_tick.py:264` `Reader.comments`, `:331` `comments_since` (list at `:344` `runtime.state_issues`) | Store-first, else `runtime.ledger_comments`. | None |
| `scripts/session_tick.py:1707` `copy_ledger` | The session store's mirror of each ledger, over its `months_of` months (`:1736` `months_of`); the issue list at `:1782` `runtime.state_issues`. | None |
| `scripts/agentlib/planner.py:4983` `load_ledgers` (list at `:4992` `runtime.state_issues`) | The planner's ledgers, by title from `state_issues`; each read store-first (`:5206` `store_comments`), GitHub's whole read its fallback. Its docstring says "open or closed". | None |
| `scripts/doctor.py:505` `ledger_issues` (list at `:512` `"state": "all"`) | The doctor's own list of `agent-state` issues. | None: open and closed |
| `scripts/doctor.py:532` `ledger` (store path at `:552` `runtime.ledger_comments`) | A ledger's comments over `months` months by title. | None |
| `scripts/doctor.py:3728` `github_cost` (list at `:3757` `"state": "all"`) | The weekly cost check's list of `agent-state` issues; a ledger the store holds is read through `ledger` instead (`:3779` `self.ledger`). | None: open and closed |

## Every reader, by file

Columns: the line of the read; the function it is in; the ledger (the
issue title without its month); how many months back it reads; its window
(`whole`, or the `since` it passes); whether it reads last month's issue;
and its state filter. A line number is where the call starts.

### `scripts/act.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 1633 | `kept_verdict` | Reviews | 2 | `runtime.now() - timedelta(days=3)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1683 | `waits_line` | Waits | 1 | `runtime.now() - timedelta(hours=2)` | No (this month only) | None |

### `scripts/agentlib/effectivescope.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 85 | `_decisions` | Unstick (`ledgerread.matching`, lines with `card=<repo>#<n> `) | 6 | whole | Yes | None |
| 200 | `published` | Reviews (`ledgerread.matching`, lines with `repo=<r> issue=<n> `) | 2 | whole | Yes | None |
| 254 | `held` | Reviews (`ledgerread.matching`, lines with `repo=<r> issue=<n> `) | 2 | whole | Yes | None |

### `scripts/agentlib/feed.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 1234 | `load` | Runs | 2 | whole | Yes | None |
| 1235 | `load` | Reviews | 2 | whole | Yes | None |

### `scripts/agentlib/ghosttickets.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 467 | `trusted_start` | Ghost tickets | 6 | whole | Yes | None |

### `scripts/agentlib/grantcheck.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 104 | `record` | Grants (the store's copy only) | 2 | whole | Yes | None |
| 114 | `record` | Grants: one comment by its id (`ledgerread.one_comment`) | n/a (by id) | one comment | When that comment is in it | None |

### `scripts/agentlib/grants.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 157 | `never_edited` | Grants: one comment by its id (`ledgerread.one_comment`) | n/a (by id) | one comment | When that comment is in it | None |
| 380 | `trusted` | Grants | 2 | whole | Yes | None |
| 386 | `trusted` | Unstick | 2 | whole | Yes | None |

### `scripts/agentlib/leadtickets.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 199 | `trusted_start` | Lead | 6 | whole | Yes | None |

### `scripts/agentlib/planner.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 5008 | `load_ledgers` | Runs | 2 | whole | Yes | None |
| 5017 | `load_ledgers` | Reviews | 2 | whole | Yes | None |
| 5020 | `load_ledgers` | Quick trial (only with `work_local_quick_first`) | 12 | whole | Yes | None |
| 5027 | `load_ledgers` | Ghost tickets | 6 | whole | Yes | None |
| 5029 | `load_ledgers` | Messages | 2 | whole | Yes | None |
| 5034 | `load_ledgers` | Lead | 6 | whole | Yes | None |
| 5038 | `load_ledgers` | Plane, Linear | 6 | whole | Yes | None |
| 5046 | `load_ledgers` | Tracker | 2 | whole | Yes | None |
| 5051 | `load_ledgers` | Findings | 2 | whole | Yes | None |
| 5055 | `load_ledgers` | Security accepted | 120 | whole | Yes | None |
| 5057 | `load_ledgers` | Admin proposals | 2 | whole | Yes | None |
| 5059 | `load_ledgers` | Acts | 2 | whole | Yes | None |
| 5062 | `load_ledgers` | Experiments | 3 | whole | Yes | None |
| 5064 | `load_ledgers` | Trials (only with `ghost_trials`) | 2 | whole | Yes | None |
| 5067 | `load_ledgers` | Schedule events | 2 | whole | Yes | None |
| 5071 | `load_ledgers` | Choices | 2 | whole | Yes | None |
| 5074 | `load_ledgers` | Triage | 2 | whole | Yes | None |
| 5078 | `load_ledgers` | Lanes | 2 | whole | Yes | None |
| 5080 | `load_ledgers` | Split | 2 | whole | Yes | None |
| 5084 | `load_ledgers` | Keeper | 2 | whole | Yes | None |
| 5090 | `load_ledgers` | Unstick | 6 | whole | Yes | None |
| 5096 | `load_ledgers` | Stalls | 2 | whole | Yes | None |
| 5098 | `load_ledgers` | Grants | 2 | whole | Yes | None |
| 5102 | `load_ledgers` | Accounts | 2 | `markers.iso(self.now - timedelta(days=ACCOUNTS_DAYS))` (8 days) | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/agentlib/reviewguard.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 71 | `verdict_lines` | Reviews (`ledgerread.matching`, lines with `sha=<head>`) | 2 | whole | Yes | None |

### `scripts/agentlib/scopeanchor.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 120 | `verify` | Reviews (`ledgerread.matching`, lines with the anchor's text) | 2 | whole | Yes | None |
| 156 | `discover` | Reviews (`ledgerread.matching`, lines with the anchor's token) | 2 | whole | Yes | None |

### `scripts/agentlib/starts.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 370 | `check` | Runs | 2 | whole | Yes | None |
| 430 | `record_hand` | Runs | 2 | whole | Yes | None |

### `scripts/agentlib/trackers.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 456 | `trusted_line` | Plane, Linear | 6 | whole | Yes | None |

### `scripts/asks_first.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 75 | `decide` | Tracker (store-first from the run's `ledgers.json`) | 2 | whole | Yes | None |

### `scripts/bench.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 154 | `freeze` | Reviews | 2 | whole | Yes | None |

### `scripts/canaries.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 39 | `ledger` | Canaries | 3 | whole | Yes | None |

### `scripts/defects.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 55 | `main` | Planted defects | 3 | whole | Yes | None |

### `scripts/doctor.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 494 | `stopped_cards` | Tracker | 2 | `self.now - timedelta(days=8)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 552 | `ledger` | any ledger a doctor check names (store-first path) | the caller's | whole | Yes | None |
| 1221 | `skill_use` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1223 | `skill_use` | Reviews | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1247 | `house_rules` | Reviews | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1651 | `failed_work_runs` | Runs | 2 | `self.now - timedelta(days=2)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1673 | `yield_day` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1675 | `yield_day` | Reviews | 2 | whole | Yes | None |
| 1778 | `starts_refused` | Plan cost | 2 | `self.now - timedelta(days=2)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2285 | `gated_waiting` | Stalls | 2 | whole | Yes | None |
| 2888 | `mcp_cache_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2900 | `repo_cache_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2911 | `act_unknown_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2928 | `desk_seat_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2940 | `sandbox_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2954 | `loop_guard` | Accounts | 3 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2955 | `loop_guard` | Runs | 3 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2971 | `routing_evidence` | Runs | 2 | whole | Yes | None |
| 2972 | `routing_evidence` | Runs | 2 | whole | Yes | None |
| 2973 | `routing_evidence` | Reviews | 2 | whole | Yes | None |
| 2986 | `routing_evidence` | Planted defects | 2 | `self.now - timedelta(days=modeltrial.DAYS)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2988 | `routing_evidence` | Planted defects | 4 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2989 | `routing_evidence` | Split | 4 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2991 | `routing_evidence` | Runs | 4 | the earliest planned ticket's time (`min(p["at"] for p in plans)`) | When the window reaches back into it, or a comment there was edited inside the window | None |
| 2996 | `routing_evidence` | Accounts | 2 | `self.now - timedelta(days=21)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3018 | `ghosts_tool_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3034 | `lost_starts` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3072 | `carried_on` | Reviews | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3085 | `nameless_ghost_lines` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3106 | `broker_restarts` | Runs | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3129 | `infra_holds` | Runs | 2 | `self.now - timedelta(days=7)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3158 | `signed_out_lines` | Accounts | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3195 | `account_spent` | Accounts | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3207 | `plan_weeks` | Accounts | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3233 | `accounts_answered` | Accounts | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3249 | `watch_ticks` | Plan cost | 1 | `since` | No (this month only) | None |
| 3324 | `incremental_ticks` | Plan cost | 1 | `since` | No (this month only) | None |
| 3341 | `plane_direct_ticks` | Plan cost | 1 | `since` | No (this month only) | None |
| 3353 | `plan_outcomes` | Plan cost | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3366 | `ledger_fetches` | Plan cost | 2 | `self.now - timedelta(hours=doctor.LEDGER_FETCH_HOURS)` (4 hours) | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3536 | `review_rules` | Reviews | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3552 | `friction` | Reviews | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3553 | `friction` | Unstick | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3572 | `same_family` | Runs | 2 | whole | Yes | None |
| 3573 | `same_family` | Reviews | 2 | whole | Yes | None |
| 3721 | `github_spend` | GitHub spend | 2 | `since` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 3779 | `lines` | Plan cost, Runs, Waits (each `base` its caller in `github_cost` names), store-first | 2 | `after`: the cost week's start (`ghcost.week_of`), or the first span's start for Waits | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/plan.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 678 | `ledgers_inputs` | each ledger of the `ledgers` file: a line the store refused, read alone by its id (`ledgerread.one_comment`) | n/a (by id) | one comment | When that comment is in it | None |
| 1279 | `plan_cost_comments` | Plan cost | 2 | `pace_mod.since(now)` | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/plan_cost.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 130 | `summary` | Plan cost | 2 | whole | Yes | None |

### `scripts/replay.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 53 | `read_cases` | Runs | 2 | whole | Yes | None |
| 54 | `read_cases` | Reviews | 2 | whole | Yes | None |
| 162 | `measure_inputs` | Reviews | 2 | whole | Yes | None |
| 298 | `plan_inputs` | Split | 2 | whole | Yes | None |
| 299 | `plan_inputs` | Planted defects | 3 | whole | Yes | None |

### `scripts/repo_cache_rebuild.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 61 | `rebuild` | Runs | 2 | `now - ONCE_IN` | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/review.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 554 | `stored_contract` | Reviews (`lines_with` when `by_id`, else `runtime.ledger_comments`) | 2 | whole | Yes | None |
| 680 | `in_run_approval` | Reviews (`lines_with`: `ledgerread.matching`, lines with `sha=<sha>`) | 2 | whole | Yes | None |
| 697 | `claude_wait_over` | Reviews (`lines_with`: `ledgerread.matching`, lines with `sha=<sha>`) | 2 | whole | Yes | None |
| 1056 | `judged_at` | Reviews (`lines_with`: `ledgerread.matching`, lines with `sha=<sha>`) | 2 | whole | Yes | None |
| 1608 | `wrote_for` | Runs (the store's copy in the run's `ledgers.json` only, `ledgerread.stored`; nothing asked of GitHub) | 2 | whole | Yes | None |
| 2622 | `first_reader` | Reviews (`lines_with`: `ledgerread.matching`, lines with `sha=<sha>`) | 2 | whole | Yes | None |

### `scripts/sandbox_lookup.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 117 | `rebuild` | Runs | 2 | `now - ONCE_IN` | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/schedule.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 450 | `snapshot_control` | Reviews | 2 | whole | Yes | None |
| 456 | `snapshot_control` | Accounts | 2 | whole | Yes | None |
| 569 | `retro_numbers` | Runs | 2 | whole | Yes | None |
| 571 | `retro_numbers` | Reviews | 2 | whole | Yes | None |
| 576 | `retro_numbers` | Ghost tickets | 2 | whole | Yes | None |
| 578 | `retro_numbers` | Triage | 2 | whole | Yes | None |
| 581 | `retro_numbers` | Split | 2 | whole | Yes | None |
| 582 | `retro_numbers` | Ghost tickets | 2 | whole | Yes | None |
| 590 | `retro_numbers` | Waits | 2 | `now - timedelta(days=retro.DAYS + 1)` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 605 | `canary_numbers` | Canaries | 2 | whole | Yes | None |
| 627 | `trace_scores` | Runs | 3 | whole | Yes | None |
| 628 | `trace_scores` | Reviews | 3 | whole | Yes | None |
| 670 | `ghost_prs_of` | Runs | 2 | whole | Yes | None |
| 1816 | `experiment_inputs` | Experiments | 2 | whole | Yes | None |
| 1825 | `trusted_trials` | Trials | 2 | whole | Yes | None |
| 1965 | `standards_file` | Tracker | 2 | whole | Yes | None |
| 1998 | `measure_inputs` | Experiments | 2 | whole | Yes | None |
| 2009 | `defect_inputs` | Planted defects | 2 | whole | Yes | None |
| 2206 | `prepare` | Reviews | 2 | whole | Yes | None |
| 2767 | `accepted_fingerprints` | Security accepted | 120 | whole | Yes | None |
| 2937 | `filed_keys` | Tracker | 2 | whole | Yes | None |
| 3375 | `comparison_data` | Runs | 2 | whole | Yes | None |
| 3376 | `comparison_data` | Model trials | 2 | whole | Yes | None |
| 4865 | `chain_of` | Tracker | 1 | whole | No (this month only) | None |
| 4866 | `chain_of` | Findings | 1 | whole | No (this month only) | None |
| 4871 | `chain_of` | Plane, Linear | 1 | whole | No (this month only) | None |
| 5322 | `filed_titles` | Tracker | 2 | whole | Yes | None |

### `scripts/session_tick.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 519 | `read_ledgers` | Lead | 6 | whole | Yes | None |
| 520 | `read_ledgers` | Plane, Linear | 6 | whole | Yes | None |
| 521 | `read_ledgers` | Ghost tickets | 6 | whole | Yes | None |
| 522 | `read_ledgers` | Runs | 2 | whole | Yes | None |
| 523 | `read_ledgers` | Reviews | 2 | whole | Yes | None |
| 1426 | `read_ledger` | Acts | 2 | whole | Yes | None |
| 1429 | `refresh_ledger` | Acts | 2 | whole | Yes | None |
| 1693 | `take_back_edited` | each ledger the mirror copies: a line whose comment may be deleted, read by its id (`ledgerread.one_comment`) | n/a (by id) | one comment | When that comment is in it | None |
| 1759 | `copy_ledger` | each edit-sensitive ledger (`ledgerstore.EDIT_SENSITIVE`) once its lines left GitHub: every comment with its edit time | `months_of` (2-120) | `start`: the oldest kept month's first day, or the last complete copy less `WINDOW_SKEW` once every month is known | When the window reaches back into it, or a comment there was edited inside the window | None |
| 1762 | `copy_ledger` | each ledger read whole (`ledgerstore.READ_WHOLE`) that moved to the store: the day's whole comparison | `months_of` (2-6) | the oldest kept month's first day | Yes | None |
| 1764 | `copy_ledger` | each ledger read whole (`ledgerstore.READ_WHOLE`: Runs, Reviews, Lead, Plane, Linear, Ghost tickets) | `months_of` (2-6) | whole | Yes | None |
| 1778 | `copy_ledger` | each other ledger in `ledgerstore.REGISTRY` | `months_of` (2-120) | `start`: the later of the oldest kept month's first day, the last 8 days for Accounts (`WINDOWED`), and the last complete copy less `WINDOW_SKEW` | When the window reaches back into it, or a comment there was edited inside the window | None |

### `scripts/work.py`

| Line | In | Ledger | Months | Window | Reads last month? | State filter |
|---|---|---|---|---|---|---|
| 850 | `earlier_runs` | Runs | 2 | whole | Yes | None |
| 1352 | `last_rejection` | Reviews | 2 | whole | Yes | None |
| 1583 | `written_again_context` | Unstick | 2 | whole | Yes | None |
| 1591 | `written_again_context` | Reviews | 2 | whole | Yes | None |
| 1630 | `ticket_before` | Reviews | 2 | whole | Yes | None |
| 1666 | `stored_handoff` | Reviews | 2 | whole | Yes | None |
| 1800 | `narrowed_words` | Choices | 2 | whole | Yes | None |
| 1824 | `look_stands` | Choices | 2 | whole | Yes | None |
| 1845 | `file_opened` | Grants | 2 | whole | Yes | None |
| 1855 | `unstuck_words` | Unstick | 2 | whole | Yes | None |
| 1896 | `decision_note_words` | Split | 2 | whole | Yes | None |
| 1913 | `repeated_words` | Reviews | 2 | whole | Yes | None |
| 1974 | `ghost_job_words` | Runs | 2 | whole | Yes | None |
| 2316 | `pending_review` | Reviews | 2 | whole | Yes | None |
| 2335 | `publish_pending` | Reviews | 2 | whole | Yes | None |
| 2354 | `carried_approval` | Reviews | 2 | whole | Yes | None |
| 2389 | `earlier_review` | Reviews | 2 | whole | Yes | None |
| 2429 | `unanswered_out_of_tries` | Reviews | 2 | whole | Yes | None |
| 2442 | `same_head_findings` | Reviews | 2 | whole | Yes | None |
| 2503 | `unchanged_sendback_of` | Reviews | 2 | whole | Yes | None |
| 2514 | `round_findings` | Reviews | 2 | whole | Yes | None |
| 2530 | `gate_unseen` | Reviews | 2 | whole | Yes | None |
| 2542 | `round_addressed` | Reviews | 2 | whole | Yes | None |
| 2556 | `parked_line_of` | Runs | 2 | whole | Yes | None |
| 7707 | `large_stop` | Reviews | 2 | whole | Yes | None |
| 7915 | `approval_words` | Reviews | 2 | whole | Yes | None |
| 8456 | `gpt_pause` | Accounts | 2 | `now - markers.GPT_REFUSAL_HORIZON` | When the window reaches back into it, or a comment there was edited inside the window | None |
| 8467 | `accounts_off` | Accounts | 2 | `now - timedelta(days=planner.ACCOUNTS_DAYS)` (8 days) | When the window reaches back into it, or a comment there was edited inside the window | None |
| 8505 | `started_before` | Runs | 2 | whole | Yes | None |
| 8544 | `next_account` | Runs | 2 | whole | Yes | None |
| 8572 | `review_counts` | Reviews | 2 | whole | Yes | None |
| 8577 | `review_counts` | Unstick | 2 | whole | Yes | None |
| 8676 | `start_round` | Runs | 2 | whole | Yes | None |
| 8823 | `memory_bumped` | Runs | 2 | whole | Yes | None |
| 8834 | `infra_retries` | Runs | 2 | whole | Yes | None |
| 8942 | `round_history` | Reviews | 2 | whole | Yes | None |
| 8978 | `run_credit` | Accounts | 2 | whole | Yes | None |
| 8979 | `run_credit` | Reviews | 2 | whole | Yes | None |
| 8996 | `shift_ghost` | Runs | 2 | whole | Yes | None |
| 10568 | `ask_trial` | Trials | 2 | whole | Yes | None |
| 10584 | `trial_brief` | Trials | 2 | whole | Yes | None |
| 10599 | `trial_teller` | Trials | 2 | whole | Yes | None |
| 10608 | `trial_result` | Trials | 2 | whole | Yes | None |
| 10673 | `keep_record` | Reviews | 2 | whole | Yes | None |

## Code that touches these issues but does not read last month's

- `scripts/agentlib/ledgerwrite.py:186` `issue`: the writer picks this month's
  shard by exact title through `state_issues`; it never opens or closes a
  past month's issue.
- `scripts/agentlib/runtime.py:351` `close_issue`: `titled_issue` closes a
  second open issue with the same title as the one it keeps (a duplicate made
  while GitHub's list lagged), after saying so on it. The title is the month
  being written, so this never closes last month's log, and the duplicate's
  lines are still read with the one kept.
- `scripts/agentlib/pile.py:47` `_HELD`: the triage pile holds every
  `agent-state` issue out of its moves, so the pile never closes a log.
- `scripts/session_tick.py:863` `missing_issue_why`: a diagnostic that lists
  `agent-state` issues with `state="all"`.
- `scripts/doctor.py:4113` `find_issue`: finds a doctor's or a job's own
  issue by title among the `agent-state` issues, `"all"` states; not a
  monthly log.

## What follows for closing old logs

No reader would lose a line if a past month's issue were closed, since none
filters by state. The ticket's own stop condition ("if something reads last
month's log, stop and report") still applied, and the lead narrowed it to this
report: no log is closed and no code is changed here. Keeping last month's
logs off the stale-triage list is separate work: the triage job's snapshot
(`scripts/schedule.py:327` `snapshot_repo`, `:360` `open_issues`) lists them among
`open_issues` today, and changing that needs `scripts/schedule.py`, which
this ticket does not open.
