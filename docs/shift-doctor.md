# The shift doctor

A scheduled ghost that looks for what slows down or blocks delivery, says so
with evidence, and unblocks what it safely can. It runs every hour at :20 as
the schedule `shift-doctor` (`schedules/shift-doctor.md`, `kind: doctor`),
worn by the `ci_doctor` ghost (FAILSAFE on the public roster). The daily
`ci-doctor` schedules stay as they are: they read red default branches and
file code fixes; this one looks at the delivery pipeline around the code.

It exists because on 2026-11-29 a person found five kinds of problem by hand
that the system should have found itself: a CI lane that queued jobs for an
hour while its machine idled, pull requests merged into a branch that had
already landed (so their work never reached `main`), infrastructure flakes
that needed one rerun each, images built but never pinned in the lab, and
jobs stuck in a queue. On 2026-11-30 two more joined them: a break in
bromigOS reached its main branch because its build ran only after a merge,
never on the pull request (`ci_gap`), and a talk on long-running agent
loops showed one dead for 42 hours while it ticked every hour, because its
gate script exited 0 on failure and every run looked green
(`silent_schedules`). The owner's rule: every fix made by hand becomes a
check here.

## What it checks

`scripts/agentlib/doctor.py` holds the checks. They are plain functions of
the data the run collected: no network, no clock of their own, no model.
`tests/test_doctor.py` runs each one over recorded fixtures.

| Check | Finds | Evidence |
| --- | --- | --- |
| `lanes` | a lab runner lane, or a business's runner pool, whose jobs waited (median at least 5 minutes, or 90th percentile at least 20, over at least 10 jobs) | per lane: jobs, median, p90 and longest wait from GitHub's job records (`created_at` to `started_at`); its `maxRunners` from the lab's `helm/arc-runners/values.yaml`, or for a business pool from `helm/business/businesses/<name>.yaml` (the `runners` pool, and `timer` and `shell` when enabled; the chart's default when the file names none); its node's CPU (average and p95), `MemAvailable` (24-hour and 7-day minimum) and memory requested over allocatable; its pods' peak working set, most running at once and minutes with a pod the scheduler could not place, from Prometheus. A business pool is read by namespace and pool together (a business's three pools share one namespace), and its memory at the pod level (a Kata sandbox has only that series: the whole VM). A CI lane's line also says how many of its jobs wait for a runner now and for how many minutes in 24 h one waited (`ci_jobs_waiting_now`, `ci_jobs_waiting_minutes_24h`, when the lab answers them). A CI pool that had a job waiting at every minute of the last 15 (`ci_jobs_queued_15m`, the lab's `CIJobsQueued` alarm) is its own ticket, `lanes:<pool>:queued`: the waiting count, its node's memory requested over allocatable and 24-hour `MemAvailable` minimum, and what to change: lower requests when the node's requests are full (95%) but its memory is free ("requests above use"), the owner's hardware when free memory fell under the 10 GiB floor, otherwise more slots by the growing rules. Each pool's size it read is also kept in its issue's state by label (`runner_sizes`, with when it was read; the last run's when the lab repository did not read), which the session step sends with the tick's runs on each set for the store's fleet row ([sessions.md](sessions.md#the-fleet)) |
| `failed_runners` | a business pool holding Failed runners (ARC never retries an EphemeralRunner refused at admission and counts it as a replica for good), when the lab answers `lane_failed_runners` | the pool, its namespace, how many. A ticket for a person: roll the pool's runner set the GitOps way (the lab's `docs/business-lanes.md`, "A Failed runner") |
| `listeners` | a runner pool (any business's lane, timer or shell pool, or a CI pool) whose ARC listener was made at least 5 times in ten minutes (once when healthy), when the lab answers `lane_listener_remade_10m`: it names a runner set that was replaced, fails at once, and no runner of the pool ever starts (2026-11-30: the sandbox's timer pool, 143 times in ten minutes, until a person deleted the listener) ; or whose listener exists but has had no ready pod for at least 5 of the last ten minutes, when the lab answers `lane_listener_unready_minutes_10m` (its pod gone, Pending or failing: a node restart, no room). One finding per pool; a looping listener is reported as looping. The lab's own alarms `RunnerListenerLooping` and `RunnerListenerNotReady` say the same in minutes; this check is hourly | the pool and the count. A ticket for a person, with the two commands that compare the listener's runner set with the one that exists, and the fix: delete the listener object (never the runner set); ARC's controller makes it again against the live set |
| `paid_runners` | jobs that ran on paid runners in the window (labels starting `blacksmith-`, `PAID_RUNNER_PREFIXES`), a lane a repository variable names when the lab cannot keep up | one line a day while it lasts: "paid runners on for: <repository (label)>…, since …, about N minutes a day", with each repository and label's jobs and minutes (rounded up per job, as they bill). In the control repository's issue; nothing is filed (2026-11-30: brodec's CI_RUNNER and five more on Blacksmith "for now") |
| `sandbox` | the run ledger's `agent-sandbox` lines of the last 7 days: runs killed for memory, or at 80% or more of their sandbox | one ticket per repository per week in the control repository: its `sandbox:` size in projects.yml may be too small (docs/how-it-works.md, "Sandbox sizes") |
| `broker_restarts` | the run ledger's restart refund lines of the last 7 days (a job that held a run's grants failed while the account broker restarted: `restart=` names the broker's start, `cause=` how the broker before it stopped), against the week's starts | one ticket per week in the control repository when restarts voided more than 3% of the week's starts (over at least 20) or any restart was a crash: the restarts per day, each with its cause and the starts it voided ("Broker restarts" below) |
| `same_family` | pull requests merged in the last 14 days from work the run ledger names a writer for: the writer's model family, and the passing verdicts the Reviews ledger holds for the merged commit (Claude for the second review; the gate's model's family when its line names it, else counted as the writer's) | a ticket in the control repository for each one merged with no review by another family, or with no passing review of its commit (docs/how-it-works.md, "Which model writes") |
| `lead_lane` | the organisation's open issues labelled `for:lead` (one search) | each one unchanged for more than an hour, reported once in the digest: the lead decides only the proposals in its triage feed, so one still on its lane has no way to be decided (on 1 Dec 2026 five sat there up to five hours: three split parents, one parked, one stopped; docs/lead.md, "The lead's lane") |
| `unpublished` | a merge to a default branch whose package, image, deploy or release did not go out: a publishing workflow (by its name or file: deploy, publish, package, image, release) whose newest finished run from a push there failed, was cancelled or timed out, with no newer run of it under way, for 20 minutes | the run, its commit, the last commit that did go out. A ticket for a person (2026-11-30: brodec's desktop package for #444 was cut off with its lab runner and the fix never reached the owner's machine). And the number: for each publishing workflow, the time from the newest published commit's merge to its run's end; over 20 minutes it is a `slow` line, `publish-time:<repo>:<workflow>`, with the minutes |
| `stuck` | jobs queued now for longer than 30 minutes and three times their lane's p90 | the jobs, their age, the lane's normal wait |
| `flakes` | a failed run whose every failed job ends on a known infrastructure signature (`FLAKE_SIGNATURES`: Gradle's transform of nativeruntime-dist-compat, "Self-suppression not permitted", apt mirror timeouts, the runner losing contact, registry and git fetch timeouts, and a job's process crashing with exit 139, a segmentation fault) | the matching log line, the job, the run |
| `preempted` (part of `flakes`) | a job whose **lab runner was stopped** under it: it ran on a runner of one of the lab's CI lanes (an ARC pod, `<lane>-<5>-runner-<5>`), and the runner's own `##[error]` line in its log, or an annotation, says "The runner has received a shutdown signal" or "lost communication with the server" (the business lanes preempt CI runners when the node is full; an eviction or a node going down says the same). GitHub writes those only when the runner process was stopped, never for a test or build failure | the job, its runner, the line. Exactly that job is re-run, once (its own first attempt), with one plain note on the pull request; one job per pass, since GitHub reruns one part of a run at a time and its dependents re-run with it. A job that failed for any other reason is never re-run. GitHub calls such a job **cancelled**, and a run with no failed job ends cancelled too: the doctor reads a cancelled run unless a newer run of its workflow and branch superseded it, and keeps a cancelled job only when it ran on an ARC runner and the runner's own line says it was stopped (since 2026-12-03, the related change: brodec's Wear OS job). The product repositories' own `rerun-stopped.yml` does the same within a minute; the doctor is the backstop, and the only one for the engine's own repository, whose workflows may not trigger on `workflow_run`. `preempted:lab` reports the lab's `ci_runners_preempted_24h` against the doctor's re-runs in 24 h (kept in its issue's state) and any run a stopped runner left red that nothing will re-run |
| `stranded` | a merged pull request whose base was not the default branch, merged after that base's own pull request had landed, whose added lines are not on the default branch | the two pull requests, both merge times, how many of its added lines the default branch has |
| `pins` | an image of ours pinned in the lab's repository (a chart not switched off with a top-level `enabled: false`) by `sha-<commit>` whose source repository published a newer build on its default branch more than two hours ago | the pinned commit, the newer build's run, commits between, the digest from that run's log |
| `argo` | an Argo CD application OutOfSync or not Healthy for 45 minutes | `argocd_app_info` samples |
| `outages` | a Deployment that wants replicas with none available, or pods waiting in ImagePullBackOff, ErrImagePull, CrashLoopBackOff or a container config error, for more than 10 of the last 15 minutes, whatever Argo says (an app can stay Synced while its pods never start) | `kube_deployment_status_replicas_available`, `kube_pod_container_status_waiting_reason` |
| `tags` | a release tag whose latest workflow run failed, with no later success for that tag | the run |
| `channel` | a release candidate newer than the stable release, older than three days, all of its tag's runs green | the two releases |
| `workflows` | a workflow file on a default branch that GitHub refuses to read (a duplicate env key, an unknown expression): its pushes make runs named after the file that fail with no jobs, and the workflow never runs; resolved once a later push makes no such run | the newest refused run, its commit, how many since when |
| `mirrors` | a scheduled job whose brief restates a section of another file (`mirrors` in its schedule file, for example the lab's model list in `model-watch`, which reads the web and so never reads the private page itself): the section's fingerprint now differs from the one taken when the copy was made, or its heading is gone. One ticket in this repository (with `arch`, the only findings that file here): bring the copy in step and set the new fingerprint | the section's address, the fingerprint the brief carries and the one it has now |
| `arch` | while the repository variable `AGENT_LANE_AMD64` is set: a work or review run of the last 24 hours whose own jobs asked for the wide lane (`runners.lane`, which may land on arm64) for a repository that is `arch: amd64` in projects.yml (or not listed there). Runs started before the first run that used the amd64 lane are left out (they started before the variable was set). One ticket per repository in this repository, for a person: flip the repository to `arch: any` if it works on arm64, or find why the engine chose the wrong lane ([how-it-works.md](how-it-works.md#lanes-and-architectures)). Unset, it reads and reports nothing | the runs, the jobs that asked for the wide lane and the runner that took them, in a sentence such as "2 work run(s) of `app` asked for `acme-agents`, the lane that may run on arm64, but `app` is `arch: amd64` in projects.yml: they belong on `acme-agents-amd64` (amd64 machines only)." |
| `egress` | a lane's egress proxy refused (or, observing, would have refused) a real run's traffic in the last hour for something not refused by design: a host a run may need, a client going around the proxy, or an attempt to get out | per lane, host and reason: how many times, refused or would-be, and who asked (`run`: a run's own traffic with its grant; `anonymous`: the runner or a step outside the model), from the proxy's `egress_refusals_total` (the broker's query leaves out self-checks, the enforce preview and the lab's `expected` list) |
| `failed_workloads` | per namespace: Failed pods older than an hour, and CronJobs whose latest run failed (a failed run that a later one made good is history) | each CronJob's failed latest job, when it started and the CronJob's last success; each Failed pod's age, owner and reason, from kube-state-metrics |
| `credentials` | a credential the account broker holds (a Claude setup token, the Plane key, the Linear app or key) that expires within 7 days or has expired, or that a service refused in the last 24 hours. A credential the broker renews itself (the Linear app's access token) never warns for its expiry. Action `ticket` only: rotating a credential is the owner's job. The same problem is filed once: its fingerprint is the credential, the problem and the date or reason, not the counts | the broker's `credentials` block in the observe answer: name, service, expiry date and where it came from, refusal reason, count and time, whether it worked since. Never a value |
| `gcp` | a company's own Google Cloud identity ([gcp.md](gcp.md)): the key the lab now signs its service-account tokens with is not one the company's workload identity provider was given (a k3s key rotation: every exchange is refused until the provider has the new public keys), and a certificate of the company's edge that ends within 21 days (7 or fewer: blocking). And a secret of the project with no new version for its stale age and no rotation schedule (`secret_ages`, metadata only): a rotate step on the founders' lane (`owner`), never a value. Action `ticket` in the lab's repository: for a company the lab set up, re-run `bromigos connect gcloud`; for one that keeps its own Terraform (`managed: external`), send it the lab's new public JWKS for its own pull request. Once per key and per certificate and date | the broker's `gcp` block in the observe answer: the provider's key ids (`gcp.<business>.jwks_kids`), the key id in the broker's own projected token, the certificates near their end from an edge read at most every 6 hours. Key ids and dates, never a token |
| `copilot` | the owner's Copilot plan through the gateway ([copilot.md](copilot.md#counting)): the month's credits past half or four fifths of `copilot.plan_credits`, or the engine's own keys past the owner's optional `copilot.engine_monthly_credits`. Once per month and threshold, a ticket for a person in this repository. It stops nothing: a budget and the switch are the owner's | the lab's optional `copilot_credits_month` (LiteLLM's spend at GitHub's published per-token prices, summed since 00:00 UTC on the first, times 100), by route and key: the total, the engine's share and the routes that used most. An estimate, not GitHub's meter, and without the owner's editor use. The month's total is also kept in the doctor's state (`plans.copilot`) for the store's plans |
| `watchdog` | the fleet's own work stalling, from what each tick saw and did (its `Plan cost` line: ready tickets and starts, backlog and promotions, tickets stuck for more than a day, and its reasons as codes): ready work and no start for 3 ticks in a row (`starts`), items the owner asked for waiting in the backlog and no promotion for 6 ticks (`grooming`), or more tickets stuck for more than a day than at the start of the last 3 hours (`stuck`). One engine ticket per condition per day in this repository, on VECTOR's lane, with the counts, the tick's reasons and the top reason to act on; the tick itself says it in the founders' channel ("The watchdog" below) | each tick's numbers and reasons, newest first |
| `decision_records` | the company's decision records (`agentlib/decisions.py`, docs/decisions/README.md): what the linter finds on the default branch (a cited file gone or a line past its end, a record whose paths match no file so no run loads it), and the records in force whose cited code changed after they were written (GitHub's day of each cited path's last commit, at most 20 paths a run). One ticket for each set on VECTOR's lane, filed again only when the set changes | the records' ids and cited paths, and those paths' last commit days |
| `review_rules` | the learned review rules (`agentlib/reviewrules.py`, `review-rules.yml`): over 14 days of the Reviews ledger, each rule's record by its heading; a candidate with 3 catches or more and at most a third as many false holds is proposed for promotion, an active rule with 3 false holds or more and no catch for retirement, and a finding given 3 times or more and caught at least once that nothing covers as a new candidate (at most two a run). One decision-ready ticket per rule and proposal on VECTOR's lane; the change is a pull request to the stricter-path file, merged by a person | the verdicts' headings and the rules' ids, headings and states |
| `friction` | the friction pass (`agentlib/friction.py`): over the last 48 hours of the Reviews and Unstick ledgers, the same finding (its heading) on 3 tickets or more, or 3 tickets or more stopped for the same reason (the Unstick class: their starts, their reviews, checks that never ran ...). One decision-ready engine ticket per pattern per day in this repository, on VECTOR's lane, with the tickets and counts, never a finding's text | the verdicts' headings and the Unstick lines' classes of those hours |
| `skill_use` | skills that earn their place (`agentlib/skilluse.py`): each work run notes which skill and knowledge files its writer read with its Read tool, and the finish job writes them on the Runs ledger (`agent-skills` lines). Over the last 30 days, each skill on the default branches has its reads and how many of those runs passed their first review; once the skills lines go back the whole 30 days, the files no writer read are proposed for deletion, one ticket for the set on VECTOR's lane, filed again only when the set changes. A file read through a shell command is not seen | the files' repositories and paths, and the counts |
| `house_rules` | the house rules, one at a time (decision 20261203-015424, `agentlib/houserules.py`): each rule in prompts/house-rules.md has a stable id (an anchor on its bullet) and a comment line naming its area (`all` jobs or `code`) and the finding headings it covers (`*`: any heading that starts so). Over the last 30 days of the Reviews ledger: how many findings cite each rule (a heading it covers, or `house rule <id>` in the finding) and on how many tickets, and how many first reviews passed. One ticket on VECTOR's lane for the rules no finding cited (trim or merge), one for the rules cited 10 times or more (strengthen, or turn into a check); each filed again only when its set changes. The ids and comments never reach a prompt | the rules' ids and titles, and the counts |
| `skill_blocks` | ghost-written skills spreading a bad block : every skill or knowledge file on each repository's default branch (a `SKILL.md` anywhere, or a file under a `skills/`, `.skills/` or `knowledge/` folder; at most 40 a repository) is cut into blocks, paragraphs and fenced code, with whitespace made single so a re-wrapped copy is the same block. A block that pipes a download into a shell, decodes base64 to run it, reads SSH, cloud or token files, sends data out with curl or wget, reads the environment's secrets to send them, or tells the reader to ignore its instructions is suspicious (`agentlib/skillscan.py`, code only). The same suspicious block in two or more files is a planted skill's mark: one ticket per block in this repository, in the coordinator's lane (a security matter, never a ghost's to start alone), filed again only when it spreads to more files. One call per repository while its default branch has not moved; then its tree, and only the files whose content changed, at most 20 a run (kept in the doctor's state) | the block's first 100 characters with marks removed, what it does, and every file that carries it |
| `no_checks` | an open pull request whose head commit has no workflow run, no check and no status 10 minutes or more after it was pushed (up to 48 hours), in a repository whose pull requests got a workflow run in the last 14 days: GitHub missed the push (three pull requests sat for hours in the Actions outage of 2026-12-02). Action `rerun`: the pull request is closed and reopened at once, which GitHub's `reopened` event starts its workflows on, with one note on it; at most 3 a pass, once per commit (kept in the doctor's state). Never a pull request from a fork, one with auto-merge on (closing would turn it off), or while GitHub's status page reports an outage ([how-it-works.md](how-it-works.md#when-github-itself-is-down)); a commit still without checks after its one re-start is reported for a person | the pull request, its head commit and how many minutes ago it was pushed |
| `lane_needs` | the agents' reasons for stopping without a pull request in the last 48 hours (GitHub's search, at most 20 issues) that name their machine ([how-it-works.md](how-it-works.md#what-a-ticket-needs-of-its-lane)): network refused (GitHub's release downloads apart), a missing tool, a GPU or a device. One ticket per need in the lab's repository, with the stopped tickets and the agents' own words as evidence, and what to change; the planner holds those tickets off the shell meanwhile. Out of memory is not here: the next start goes one sandbox size up, and `sandbox` reports memory | the stop comments only; nothing of the lab |
| `github_cost` | what GitHub cost us this ISO week (UTC, Monday 00:00 to now), four figures, each with its source ("What GitHub costs us" below): hours GitHub's Actions, API or Issues were down or degraded while our work waited, runs repeated or lost to list lag, Plans yielded for the API allowance, and starts delayed by polling | one report-only line a week (`github_cost:<week>`, its summary rewritten every run in this repository's issue), each figure's source in its evidence; past 4 hours in the week, one ticket in this repository for the coordinator (`github_cost:<week>:over`, once a week) |
| `spend` | a business's acts against its founders' budgets ([tools.md](tools.md)): a connection at 80% or more of its budget for the period, acts refused for the budget (or a hold) in the last 24 hours, an act held because the cost the product reported passed what was reserved or estimated, a call sent with no answer to trust (counted at what was reserved), and a broker with no spend ledger. Reports only (action `none`): a budget is the founders' to change, never a check's. Each once per period and problem | the broker's `spend` block in the observe answer (for a business with acts): per connection the period, budget, spent, share, counts and held acts. Never what was made or with what words |
| `ci_gap` | a repository whose workflow runs on a push to its default branch but not on a pull request into it (`pull_request`, `pull_request_target` or `merge_group`): a change can merge while that check would have failed, and the break is found on the default branch. Read from each repository's `.github/workflows/*.yml` on its default branch (`on:` in every form GitHub takes, branch and tag filters with `!` patterns; a push filtered to tags only, or to other branches, is not one). A workflow whose every job only publishes or deploys (`PUBLISH_WORDS` in its id or name, and no word that builds or tests: "Build, sign and publish" builds) is listed but alone makes no finding. One decision-ready ticket per repository ([ticket-style.md](ticket-style.md)), kind `ci-fix`, in the coordinator's lane (triage decides it from the kind, like any proposal: `for:coordinator`). Its fingerprint is the set of workflow files, so it is filed once, and again only when that set changes; declined, it stays declined | per workflow file: its link, "runs on a push to `main` (filtered by paths), not on pull requests", and each job's id and name, `[publishes]` on those that only publish. The files are read again only when a repository's `.github/workflows` tree changed (its hash is kept in the doctor's state): one call per repository an hour |
| `silent_schedules` | a scheduled job that stopped without saying so. From `schedules/` and this repository's runs of `schedule.yml` (15 days) and digests: an enabled schedule with no run for more than twice its longest interval (`schedules.interval_hours`: 1 h hourly, 24 h daily, 72 h weekdays, 168 h weekly), or no digest for as long (a doctor: twice a day, see "Where findings go"; a wrap-up files only for a new call and is not asked); its newest run concluded `success` but filed no digest, or filed a "(failed)" one (the workflow green while its job failed: the 42-hour loop's shape), unless the newest digest names that run as "checked, nothing new" (a `skip_unchanged` job, [schedules.md](schedules.md#free-when-nothing-moved)), whose no-digest limit is also at least twice its `quiet_hours`; a job with several times a day counts its longest wait between two slots as its interval; an hourly job that went quiet for more than two hours in the last day and came back (info, reported once). A schedule with no run and no digest at all is judged only twice its interval after the doctor first saw it. And this repository's own cron workflows (`tick.yml`, `heartbeat.yml`): switched off by GitHub for inactivity (action `rearm`: switched back on), switched off by a person (reported, never switched on), or not fired for twice their cron interval plus 30 minutes (a ticket) | the schedule, its `when`, its newest run and digest with links and ages; the workflow, its state, its newest run. A ticket in this repository, in the coordinator's lane. What a per-schedule finding does not say is why the tick did not start the job: the tick's plan (`schedules`) has that line |
| `tick_gaps` | a gap of more than 15 minutes between two starts of this repository's tick runs in the last 24 hours (the related change: on 2026-12-03 a beat hit a rate limit starting the next one, the chain ended, and for three hours only events started ticks until a person started the heartbeat). From this repository's runs of `tick.yml` and `heartbeat.yml` created in the last 24 hours. Who started the ticks again (`restarted_by`) is read from the newest heartbeat run created in the gap, which started the tick that ended it: `person` (a person dispatched it), `keeper` (an App's bot dispatched it: the tick keeper in the account broker), `schedule` (heartbeat.yml's hourly cron) or `chain` (a beat of the heartbeat); with no heartbeat run in the gap, from the tick run itself: `tick_schedule` (tick.yml's own cron), `event` (a review or work run that ended, `scripts/wake_tick.py`) or `person`. A gap still open when the doctor collected is reported as open. Report only (one line per gap, `tick_gaps:<start>`); a gap a person or nobody ended is `slow`, one a keeper, a schedule, a beat or an event ended is `info` | each gap's start, end and length in minutes, who started the ticks again (and their login), and a link to the run that did |
| `cards_waiting_on_nobody` | the cards of the tick's status feed (its Status issue: Needs you and Waiting) that wait on nobody: their `held` says `who: nobody`, or, where the issue was cut short of it, `agentlib/held.py` classes their kind and reason so (a wait in a class no one has: a scout's experiment, an approved draft, a kind the engine has no class for). When the doctor first saw each so is kept in its issue (`cards_seen`, forgotten once the card has an owner again). the related change: a card that waits on no one is a question nobody will answer. VECTOR is offered such a ticket once it has waited unchanged for `unstick.age_hours` ([lead.md](lead.md), "Moving stopped work on"; [sessions.md](sessions.md#the-question-a-card-asks)), so one still here after an hour is one the tick has no class for, or VECTOR has not reached. Report only (`slow`): one finding, `cards_waiting_on_nobody`, that counts them and names each; `info` when the Status issue could not be read | how many waited on nobody for more than an hour, each by name with its title, class, words and hours |
| `stalled_pulls` | an open pull request in the company's repositories that stopped moving: GitHub says it conflicts with its base (`mergeable: false`), or it has had no check run, status or workflow run for its head for over 30 minutes (from `no_checks`' own read). 2026-12-03: such pull requests were rebased by hand all night. A ghost's (an agent branch of the same repository): its own rebase is a `conflict` round of the tick's fix path, which now takes a conflicting pull request before it waits on checks (GitHub starts none while it conflicts), and a missing run goes through `no_checks`' restart; one labelled stuck is the lead's. Anyone else's goes to the shift report for its author. Report only (`slow`), one finding per pull request (`stalled:<repo>#<n>`), and counted in the doctor's summary: "Stalled pull requests: N (G ghosts', O others')". At most 80 open pull requests' records a run, oldest update first | the pull request, why (conflicting, no checks for M minutes), how many commits its base is ahead of it, and whose it is |
| `silent_waits` | a ghost run or a scheduled job whose engine has printed nothing for 15 minutes or more while it still runs (2026-12-03: one behind a prompt nobody could see, one on a test that never ended). From the account broker's `quiet_runs`, which each run's quiet watch fills (`scripts/agentlib/quietwatch.py`: it reads the engine's output, and while the engine is silent past 15 minutes says so every minute on `POST /v1/session/quiet` with the run's session grant, with its last step); a run whose reports stopped (it ended) drops out after 3 minutes. Report only (`slow`, `silent:<run>`) in the control repository; the run's own time limit still ends it | the run, how long it has been silent, its phase and the step it was on (the tool and the first words of its command, scrubbed) |
| `media` | opt-in: only a doctor with `checks: [media]` and `media-read` runs it (the weekly media doctor, never this one). Pictures, clips and diagrams whose sources changed after they were made, from each repository's `media.toml` and `media.lock.json` ([media-keeper.md](media-keeper.md)). Per repository and job, action `pr` for the assets a ghost's shell can remake; the rest are listed, action `none`. Its fingerprint is the set of assets due, so a ticket is filed once while they wait | the asset ids, the manifest at the default branch's tip, and compare links of what changed since each was made |

## The lab model's reads

Two reads no exact rule can make, each one call to the lab's own model (`schedule_local.model`), in the model job, which holds the gateway's key: its own ticket's when the doctor runs on the lab's model (`schedule-local`), else a second `schedule-local` ticket (the same path as a model trial's; never a second one of the same purpose, which the broker refuses), and no GitHub credential (`agentlib/labreads.py`, `schedule.py` `doctor_lab_reads`):

- **Findings in other words**: the headings of the friction pass's window, which the model groups when they name one problem ("Correct the receipt", "Correct the receipt's empty-title claim"). The friction pass then counts a group as one finding under the group's label, and its ticket says in how many wordings.
- **Records that contradict each other**: the decision records in force, title and the first 600 characters of each, of which the model names the pairs that cannot both hold. One ticket for the set on VECTOR's lane (`decision_records`), filed again only when the set changes; a person says which holds, and a new record supersedes the other.

The answers go to the file job in the model job's run record, and the file job uses them only as `labreads.checked` lets it: a group only of headings in its own collection, a pair only of ids that are records in force. A failed call, no key, or no lab model is no read, and the checks run as before.

## What GitHub costs us

On 2026-12-02 the owner decided not to move to a forge of our own for now: first the ledgers move into the session store and the event bus is built, then the Forgejo pilot is decided from the numbers. The `github_cost` check is those numbers (`agentlib/ghcost.py`). Each company's doctor counts its own week, the ISO week in UTC from Monday 00:00 to the run, and reads, in its collection (`Collector.github_cost`):

| Figure | Counted as | Source |
| --- | --- | --- |
| Outage | hours GitHub was down or degraded while our work waited: the watched incidents overlapping the week, merged where they overlap; a span counts when a run of this repository created during it waited 5 minutes or more to start or never started (`startup_failure`), or a tick during it left work waiting on checks | githubstatus.com's incident history (`/api/v2/incidents.json`, its last 50 incidents, read in the prepare job where `AGENTS_STATUS_PAGE` is on), the incidents naming Actions, API Requests or Issues (by the title's words for one that names no part); this repository's runs created during each span; the Waits ledger's rows of kind `checks` |
| List lag | runs repeated or lost to GitHub's lagging lists | a once-a-day job's digest filed twice (the same title, label `schedule:<id>`; a job with no `on:` and no more than one run a day, so a hand start counts too); a ledger issue made twice (the same title, label `agent-state`: `runtime.titled_issue` closes the newer one); the items GitHub's REST list hid that the GraphQL fallbacks found (`runtime.labelled_issues` and `state_issues`, counted on the tick's Plan cost line as `lagged`) |
| API allowance | full Plans the tick did not run | the Plan cost ledger's `yielded` lines: `too_soon`, `behind_pace`, `no_allowance` ([how-it-works.md](how-it-works.md#the-pace)) |
| Polling | starts delayed by polling: for each ticket whose start label came this week and that started this week, the label's time to the first full Plan after it, delayed when over 2 minutes | the Runs ledger's first `start` line of the count (its `epoch` is the label's time); the Plan cost ledger's full Plans (`outcome=ok`) |

The week's total is the outage while work waited plus the polling delays, in hours. The finding's summary is one line ("GitHub cost us 4.4 h in the week of 2026-11-30 (to 12-02 22:20 UTC): ..."), and its evidence says each figure with its source and each outage span with its incidents, how many of our runs waited and how many ticks waited on checks. Past 4 hours, a ticket in this repository for the coordinator (kind `ops`), once a week: the doctor's findings reach a ticket, not the company's must-see channel. The figures, this week's and last week's as its last run left them, are kept in the issue's state (`github_cost`), where two others read them:

- **the retro** puts both weeks' lines among its numbers ([schedules.md](schedules.md#the-retro));
- **the fleet plan Dossier** has a note code fills on every run (`"options": {"fill": "github_cost"}` in `pages/fleet-plan.json`; [pages.md](pages.md#a-jobs-own-page)): both weeks' lines and each figure's source.

What it cannot see yet: the product repositories' runs that waited (only this repository's runs are crossed with an outage), and an incident the status page never posted.

## Broker restarts

A work run's jobs ask the account broker for their tickets and tokens. Until 2 Dec 2026 a call gave up after about two minutes, so a broker that took longer to restart (a new image, a lab update, a crash) voided the start: 37 of 274 of Bromigos's starts (13.5%) and about one in seven at EXAMPLECO, each paid again from the Claude week, and a person took the stuck label off by hand five times (the related change). Now:
- **A job waits a restart out.** Its ticket and token calls to the broker try again for 8 minutes in all (`brokerclient.PATIENCE_SECONDS`, within the ticket job's 10; `AGENT_BROKER_PATIENCE` in seconds sets it for a job), through a refused connection and through the lab front's 502 or 504 with no broker behind it. The broker's own answers, its 502 included, end it at once as before. The shift doctor's and the heartbeat's calls keep the old two minutes: they would rather report.
- **A start a restart voided is retried, never stuck.** The finish job takes the start back (a refund line with `restart=`) and the next tick starts it again; such refunds have their own count (`markers.MAX_RESTART_REFUNDS`, 5) apart from the gateway's 3, so a broker that keeps restarting under one ticket still ends in a person.
- **Each restart says its cause.** The broker leaves a mark in its state directory (`broker-stop.json`): `running` while it runs, `shutdown` when it was told to stop and stopped. The next process reads it (`previous_stop` on `/healthz` and on its `event=start` log line): `shutdown`, `crash` (it never reached its stop), `first` (a new state directory) or `unknown`. The refund line carries it as `cause=`, and `broker_restarts` counts the restarts per day with their causes.

## The watchdog

The fleet notices its own stalls (`agentlib/watchdog.py`). Every full tick writes on its `Plan cost` line what it saw and did: `ready` (ready tickets that waited), `started` (work it started), `promoted` and `backlog` (what grooming promoted, out of how many open backlog items), `asked` (how many of those the owner asked for and still wait: not started, not done, not In Progress; his dated words or "Who raised it: the owner", `groom.owner_asked`), `stuck_day` (tickets stuck for more than a day), and its own reasons as codes: `queued` (why ready work waited: `slots`, `cap`, `accounts`, `outage`, `unreadable`, ...) `groomwhy` (why grooming promoted nothing, by its reason counts) and `askwhy` (the same, for the owner's asks only).

Three conditions, over this tick and the earlier ones of the last 3 hours:

- **`starts`**: ready work existed and the tick started nothing, 3 ticks in a row;
- **`grooming`**: the backlog held items the owner asked for and grooming promoted none, 6 ticks in a row; its top reason is why his asks were not promoted (`askwhy`). A backlog with nothing he asked for is not a stall. A line from before `asked` counts its open backlog;
- **`stuck`**: more tickets are stuck for more than a day than at the start of the window.

Each does three things, once per condition per day:

1. **The tick** puts one line in the founders' channel (a `keeper.notice` the store turns into a must-see alert, keyed by the condition and the day), with the counts, the top reason and who has it ("VECTOR has it").
2. **The shift doctor** files one engine ticket in this repository with the counts, each tick's reasons and the top reason (its fingerprint is the condition and the day).
3. That ticket lands on **VECTOR's lane** (`lead`), which tells it to act on the top reason now (free a slot, an account, a cap, a ticket's missing words, a stuck card's next step) and to hand it to a builder if only an engine change fixes it.

Apart from these three, the tick watches each owner's ask on its own: one with a ticket that nobody started within `watchdog.owner_ask_hours` (policy.yml, 24) is said in the tick report, noted on the item once a day, and promoted or put on a person's lane ([lead.md](lead.md#grooming-the-backlog), "The owner's asks that nobody started").

What runs in the lab but is not this business's to fix is never reported:
`argo`, `outages`, `egress` and `failed_workloads` drop any application,
namespace, workload or lane that the doctor schedule's `lab_ignore` names
(names or globs, case ignored); `argo` and `outages` also drop what matches
`exclude_repos` in business.yml. Here the schedule says
`lab_ignore` names another company's workloads (`["*acme*"]`), which run in the same lab, so they
are never read. Every GitHub check covers only the repositories in scope
(`business.yml`). The checks themselves name no company.

A product the owner paused (`exclude_repos` in `business.yml`) is reported by `failed_workloads` and never acted on: its findings
carry the action `none` (listed, no ticket, against no repository).

`egress` findings are always tickets for a person, never pull requests:
allowing a host widens what every run of the lane can reach, and a ghost must
never be able to ask for that for itself (the lab's `docs/egress-proxy.md`).

## What it does about it

Every finding carries one action, decided by the check, never by the model:

| Action | When | How |
| --- | --- | --- |
| `rearm` | a cron workflow of this repository that GitHub switched off for inactivity (`silent_schedules`) | `PUT .../actions/workflows/<id>/enable` with the file job's own token (`actions: write` on this repository only, which it already holds). Never a workflow a person switched off |
| `rerun` | a `flakes` finding on the run's first attempt, newest run of its workflow and branch, started from the repository itself; or a `preempted` one (the job's own first attempt) | `POST .../runs/<id>/rerun-failed-jobs` (a flake), or `POST .../jobs/<id>/rerun` and one comment on the run's pull request (a stopped lab runner), with a token for that repository with `actions: write` and `pull-requests: write` only. At most 5 a run, and never a second attempt: a run that fails again on a known signature is a ticket |
| `pr` | a lane change backed by evidence and the "Growing" rules (below), a pin of a newer green build whose digest the run found, a stranded change to re-land | a ticket with the start label, so a coding ghost opens the pull request the normal way: the gate reviewer, the second reviewer on high-risk paths, merge when green |
| `ticket` | everything else | a ticket without the start label: a person decides |
| `none` | a paused product's `failed_workloads` | listed in the receipt and the issue, nothing else |
| never | money, secrets, arming, `policy.yml`, turning a check off | no check produces these; the ticket text says what the evidence is, not how to bypass anything |

**Pin safety.** Before a pin becomes a pull request the doctor checks that
the new image can run wherever the chart may schedule it (on 2026-11-29 a
WARDEN pin put an amd64-only image on an arm64 node; the pull failed, and the
Recreate rollout had already removed the old pod):

- the image's architectures come from its build: the publishing workflow's
  `platforms:`, else, for a plain build that pushed one manifest, its
  runner's architecture;
- where the chart may schedule it comes from the chart itself: the template
  documents that run that image (by `.Values.<path>`, a variable assigned
  from its block, or a named template that uses it), the `kubernetes.io/arch`
  and `kubernetes.io/hostname` selectors and affinities in them and in the
  values they read, YAML anchors resolved; with none, every node. Node
  architectures come from Prometheus (`node_uname_info`, the observe query
  `node_arch`).

If everything the workload may land on is covered, the pin is a pull
request as before. If the image is single-architecture and the chart does
not keep the workload on it, the pull request must also add
`nodeSelector: kubernetes.io/arch: <arch>`, and the ticket says so. If either
side cannot be read, the pin is a ticket for a person. A chart switched off
with a top-level `enabled: false` has no pins.

**Growing a lane.** The doctor proposes more slots for a lane only when all
of these hold, following the lab's `docs/ci-runners.md` ("Growing"):

- the lane's waits are over the thresholds above, counted only from jobs
  created after the last change to `values.yaml`, so a lane that was just
  grown is watched, not grown again;
- the node is idle: CPU average under 50% and p95 under 85% over 24 hours;
- no pod of the lane was unschedulable for more than 15 minutes in 24 hours
  (kube-state-metrics' `kube_pod_status_unschedulable`), and the node's
  memory requests are under 95% of its allocatable: otherwise the node is
  full, a higher `maxRunners` would only queue pods, and the finding is a
  ticket ("the node needs memory, or the pods must shrink"), never a pull
  request;
- after the new slots at the lane's 7-day peak working set, the node's
  7-day minimum `MemAvailable` still leaves 10 GiB (the 4 GiB floor plus the
  6 GiB service-restart transient of the October 28 measurement). At most
  two slots at a time.

**Observe first.** Unless the repository variable `DOCTOR_MODE` is exactly
`act`, the doctor files nothing and reruns nothing: each action is listed as
"would" in its report. Switch it on with
`gh variable set DOCTOR_MODE -b act` in a checkout of the control repository,
off by deleting the variable.

**Reruns need one more permission.** The agents' GitHub App reads Actions
but cannot rerun a job. Until the owner gives the App `Actions: Read and
write` (GitHub, the App's settings, then accept the new permission for the
organisation), an act-mode rerun is refused by GitHub and the report says
so. Nothing else depends on it.

## Where it reads from

- **GitHub**, in the schedule's `prepare` job, with the organisation's
  read-only token (`scripts/doctor.py`, `Collector`): job records of the last
  24 hours in the private repositories (the lab lanes run only theirs),
  failed runs and their failing jobs' log tails (job records: the newest 200
  runs of all those repositories together, newest first, so a busy
  repository never crowds out another; the receipt says how many of the
  window's runs were read). A finished work or review run of this
  repository whose jobs the session store keeps, for the attempt the run
  list shows, comes from there at no call (this run's `ledgers` job hands
  them over: [sessions.md](sessions.md#runs-kept-once)); every other run is
  one read of GitHub's, at most 200 a snapshot (`MAX_JOB_LISTS`), and each
  run's jobs are read once a snapshot whichever checks ask (the lanes', the
  flakes', `arch`). The snapshot's `job_reads` says how many came from each.
  Merged pull requests of the
  last 14 days, releases and tag runs, the lab repository's pins
  (`helm/*/values*.yaml`) and lane settings (`helm/arc-runners/values.yaml`,
  and each business's `helm/business/businesses/<name>.yaml` but those the
  schedule's `lab_ignore` names, each with its own file's history for "since
  the last change"). While `AGENT_LANE_AMD64` is set, also the newest 60 work
  and review runs of this repository in the window, with the labels each of
  their jobs asked for (the `arch` check); unset, none.
  For `ci_gap`, each repository's `.github` listing (one call; the workflow
  files only when their tree changed, remembered in the doctor's issue); for
  `silent_schedules`, this repository's `schedule.yml` runs of 15 days, each
  enabled schedule's digests, and its cron workflows' state and newest run
  (their crons are read from this checkout); for `tick_gaps`, this
  repository's `tick.yml` and `heartbeat.yml` runs of the last 24 hours
  (at most 5 pages of 100 each); for `cards_waiting_on_nobody`, this
  repository's state issues (the `Status` issue's feed).
  About 560 API calls a run. Which repository and workflow build each pinned
  image is remembered in the doctor's issue, so later runs skip that search.
- **The lab**, in the schedule's `observe` job, through the account broker:
  `POST /v1/observe` with the job's GitHub identity token. The broker checks
  that the token is the `observe` job's of `schedule.yml` (environment
  `agents`, the default branch, a dispatch, the lab lane), runs every
  Prometheus query its observe configuration names (the lab's
  `helm/agent-broker` `observe`; `broker/observe.example.json` is the same
  set), and returns the numbers. A query the doctor reads that the answer
  lacks is reported ("lab queries ... gave no answer"), never read as zero;
  `lane_failed_runners`, `lane_listener_remade_10m`, `lane_listener_unready_minutes_10m`, the three `ci_jobs_*` queries and `ci_runners_preempted_24h` are optional (read when a lab answers them). The lane never reaches Prometheus or the
  Kubernetes API, holds no cluster credential, and cannot choose a query.
  What Prometheus knows about Argo CD (`argocd_app_info`) and about the
  runner pods (kube-state-metrics) is all the cluster state the doctor needs;
  the lanes' `maxRunners` are read from the GitOps source, which is what Argo
  applies. The numbers leave the observe job as its job output (base64, at
  most 64 KiB): like every job that may ask for an identity token, it touches
  no artifact.

If the lab cannot be reached, the GitHub checks still run, and the lane
findings say that the hardware evidence is missing (so they can only be
tickets). A broker whose answer has no `credentials` block (an image from
before it) is one "could not read" line, and the `credentials` check finds
nothing.

The checks run twice over the same two inputs: in the model's job, so the
model can write about them, and again in the `file` job, which opens the
prepare job's archive only after its hash matched and acts on its own
result. Nothing the model's job hands back decides a ticket or a rerun.

**From a terminal.** `GH_TOKEN=$(gh auth token) python3 scripts/doctor.py
local --prometheus <url> --queries <file>` collects with your token, asks
Prometheus directly with a JSON file of named queries (the observe
configuration's `queries`), and prints the receipt. It observes only.

## Where findings go

- **The run's receipt**: the job summary of every run lists every finding
  with its evidence, the action taken or (in observe mode) the action it
  would take, and what could not be read.
- **The `Shift doctor` issue** in this repository (label `agent-state`): the
  open findings now, with when each was first seen, rewritten every run. Its
  state block is how repeats are recognised.
- **A digest** (label `digest`, `schedule:shift-doctor`) only when something
  changed: a new finding, a changed one, one that cleared, or an action; or
  when no digest was filed for 24 hours, so a quiet doctor still shows it is
  alive and what is still open. An hour whose findings are identical to the
  last run's (`findings_digest` in the issue's state: every finding's key
  and fingerprint) files nothing and **runs no model**: the model's job
  stops before Claude starts (`write_up_due`, asked by the model's job and
  the file job over the same collection, so they agree). The day's
  write-up is told that nothing changed, and says what is still open. The
  digest is where the tickets' markers live, which is how the planner
  knows the start label on them is the system's.
- **SHIFT**: the model job reports the same changes as a ghost `report` on
  the doctor's session in the session store, through the broker's session
  grant for the `schedule` purpose. The session is anchored on the `Shift
  doctor` issue (`github:<this repository's id>#<its number>`): the planner
  finds the issue and passes the anchor as the run's input `session_anchor`,
  the ticket job names it to the broker, and the grant writes to that
  session and no other, as kind `schedule`. Until the first run has opened
  the issue there is no session and no report.

The model reads the findings and writes the digest's opening paragraph. It
decides nothing: the findings, the actions and the tickets' text are the
checks' own.

## Worked on → fully done

Every run's receipt (and so every digest) ends with what the ghosts started
and how much of it is finished all the way (the related change), read from the
tick's status feed in the `Status` issue (`flow`, [status-feed.md](status-feed.md#flow)),
never worked out again here:

- each of the last 7 local days: how many tickets a ghost started, and how
  many of them are **fully done** (the change runs where its repository's
  release flow puts it, and its "Done when" passed there or cannot be
  checked by the system; merged is not done);
- the stuck middle, by step, each with its tickets: `review` (checks, a
  review or a fix round on its pull request), `merge` (approved, waits to
  be merged), and for what merged, the lab pin, the roll-out, the publish
  and the Done-when check ([plane.md](plane.md), "Shipping").

The `Shift doctor` issue and the session report say it in one line ("Today
3 worked on, 0 fully done; waiting in the middle: review 1, publish 3."). It
is a report, not a finding: it never makes a ticket, and a change in it
alone does not make a write-up. A feed from before it says nothing, and the
section is left out.

## Adding a check

A check is one function `check_<name>(github, lab)` in
`scripts/agentlib/doctor.py` that returns findings, one entry in its
`CHECKS` and the same name in `scripts/agentlib/schedules.py`
`DOCTOR_CHECKS` (a test holds the two equal), and one row in the table
above. What it reads from GitHub is one method of `Collector` in
`scripts/doctor.py`, whose result goes under its own key in `collect_all`.
A finding about this repository names its check in `CONTROL_REPO_CHECKS`;
one safe for a public repository (no lab facts) in `PUBLIC_SAFE`; one that
should land on a person's desk sets `lane` (triage decides which, from its
`kind`, repository and files).

## Credentials, from the broker

The broker holds a business's credentials (its Claude setup tokens, its
Plane key, its Linear app or key) and is the one place that sees them work
or fail. So the observe answer carries a `credentials` block beside the
lab's numbers: the asking business's credentials only, each with what is
known and **never a value**.

```json
"credentials": {"schema": 1, "items": [
  {"name": "claude_1", "service": "claude", "kind": "setup_token", "present": true,
   "last_ok": "2026-11-29T17:02:11Z", "last_refused": null, "refused_reason": null, "refusals_24h": 0,
   "issued_at": "2026-11-29T00:00:00Z", "expires_at": "2027-11-29T00:00:00Z", "expiry": "metadata",
   "renews": "no", "renews_at": null},
  {"name": "linear", "service": "linear", "kind": "oauth_app", "present": true, "expiry": "oauth",
   "expires_at": "2026-12-29T17:00:00Z", "renews": "auto", "renews_at": "2026-12-23T17:00:00Z", ...}
]}
```

| Field | Means |
| --- | --- |
| `last_ok` | the broker last used it and was answered. For a Claude token: when the broker last handed it to a job (Anthropic's own answer is never seen here) |
| `last_refused`, `refused_reason`, `refusals_24h` | a service refused it (`http_401`, `http_403`, `oauth_token_<status>`), or the broker could not use it (a Claude token's file is missing or malformed: `no_such_account`, `account_not_a_token`); how many such refusals in the last 24 hours |
| `expires_at`, `expiry` | when it expires and where that came from: `metadata` (the operator's date beside the token, below), `oauth` (the token answer's `expires_in`), or `unknown` |
| `renews` | `auto` for the Linear app's access token, which the broker mints anew at 80% of its life: its expiry is not a deadline for a person |

Where an expiry comes from: files beside the token, which the lab's secret
store fills from fields of the same entry (a date `YYYY-MM-DD` or a time
`YYYY-MM-DDTHH:MM:SSZ`, and nothing else counts):

| File | Says |
| --- | --- |
| `<accounts>/<business>/claude_<n>_issued` | when the setup token was made (`scripts/add_account.py` writes it); a setup token lives a year |
| `<accounts>/<business>/claude_<n>_expires` | its expiry, when it is not a year |
| `<plane dir>/<business>/plane_token_expires` | the Plane key's expiry |
| `<linear dir>/<business>/linear_token_expires`, `client_secret_expires` | the Linear personal key's, or the app secret's |

The state is in memory: a restart forgets `last_ok` and `last_refused`
until each credential is used again. The broker's start line lists each
business's credentials with their expiry (a date, `unknown`, `auto`, or
`missing`), never a value: `"credentials": {"bromigos": {"claude_1":
"2027-11-29", "plane": "unknown"}}`. The observe log line is unchanged.

claude.ai's own connectors (the meeting assistant's Linear and GitHub) are
not the engine's and are not seen here.
