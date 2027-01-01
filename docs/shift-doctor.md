# The shift doctor

A scheduled ghost that looks for what slows down or blocks delivery, says so
with evidence, and unblocks what it safely can. It runs every hour at :20 as
the schedule `shift-doctor` (`schedules/shift-doctor.md`, `kind: doctor`),
worn by Shift Doctor · Nina (`ghost_role: shift_doctor`). The daily
`ci-doctor` schedules read the logs of red and flaky default branches, say
why they fail, and file the flaky ones. A red one is this doctor's ticket
(`red_default`), within hours and not once somebody reads a table.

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
| `schedule_filing` | in a business with a tracker, a GitHub issue a scheduled job filed in the last 48 hours ("Filed by the scheduled job"), or a run's record left open: its output goes to the tracker now ([schedules.md](schedules.md#where-a-jobs-output-goes)) | each issue with its link. A ticket for the builders' lane, once a day: the job's path that still files in GitHub |
| `report_work` | a scheduled job whose findings waited a day in the tracker with none started (`report_work:<job>`), or whose findings mostly end unused (`report_unused:<job>`: at least 5 in two weeks, 80% closed as already done or not needed) | the status feed's `report_work` for the job: filed, started, ended unused, and the waiting ones with their refs. On the lead's lane, never a founder's: the lead ends each waiting finding one of three ways (a ghost starts it; already done, with the evidence; not needed, with the reason), and tunes an unused job's prompt or thresholds by pull request or retires it with the reason on its page |
| `owner_list` | the owner's Needs you holds more than 15 cards and some are not his (`owner_list`): a card with no reason only he can give (money, a purchase, a secret or sign-in only his account gives, legal terms, an outward send, a kind only he decides), or a security rotate card whose finding is in the Security accepted ledger and should have closed | the status feed's `owner_list` (the planner's, agentlib/keepplan.py): the count and up to 30 cards that are not his, each with why. One ticket a day on the coordinator's lane: VECTOR or the coordinator ends each card (work, done with evidence, not needed with a reason) and fixes the path that labelled it `needs-owner`; never a question to a founder |
| `unfiled_tickets` | a tracker item the lead accepted for filing (it told its sender "within a tick") is not in the tracker: one waiting for the day's cap (`tracker-items.proposals_per_day`, `tracker-items.per_day`) more than 30 minutes, one the tick refused in the last 24 hours, or any request of the lead's that expired undecided at the broker | the status feed's `unfiled_tickets` (the planner's): `waiting` (request, title, since, why), `refused` (the Lead ledger's `never` lines of a ticket rule) and `expired` (the broker's `expired`: request, kind, title, at). One ticket a day on the coordinator's lane: raise the cap or find what files so much, fix a refusing rule, have refused items proposed again; never a founder's |
| `lead_backlog` | the oldest of the lead's requests has waited at the broker more than 30 minutes (two ticks) | the status feed's `lead_backlog` (the broker's `queue`: pending, served, oldest_age_seconds). One ticket a day on the coordinator's lane: find what keeps them waiting (a cap, a tick out of time, more than the broker serves a tick); never a founder's |
| `plan_allowance` | two or more ticks in the last hour whose Plan found no GitHub allowance left (`outcome=no_allowance`), `block` when none in that hour planned | the `Plan cost` lines of the last two hours. One ticket an hour on the coordinator's lane: find what spends the App's hour (the `GitHub spend` ledger, each step's "GitHub calls" line). 2026-12-20 to 21: work runs paged whole ledgers from GitHub while the store's copies were too old, and the ticks planned once an hour for more than a day |
| `listeners` | a runner pool (any business's lane, timer or shell pool, or a CI pool) whose ARC listener was made at least 5 times in ten minutes (once when healthy), when the lab answers `lane_listener_remade_10m`: it names a runner set that was replaced, fails at once, and no runner of the pool ever starts (2026-11-30: the sandbox's timer pool, 143 times in ten minutes, until a person deleted the listener) ; or whose listener exists but has had no ready pod for at least 5 of the last ten minutes, when the lab answers `lane_listener_unready_minutes_10m` (its pod gone, Pending or failing: a node restart, no room). One finding per pool; a looping listener is reported as looping. Since 2026-12-18 also a pool that is up and is **offered nothing** (`lane_pool_unserved`): at `maxRunners: 0` for 40 of the last 60 minutes, or with a job waiting 20 minutes at GitHub that its listener was never handed (2026-12-17: the capacity controller left the sandbox's pool at 0 for 9.5 hours and NORTHWIND's shell for 13.5; the ticket says that restarting the listener does not open a shut pool). Since 2026-12-25 also a listener **on a runner set that does not exist**, when the lab answers `listener_crashloop` (by pool, listener, set, namespace and `what`): its AutoscalingListener's `spec.ephemeralRunnerSetName` names an EphemeralRunnerSet that is not there (`set_missing`), or its pod in `arc-systems` restarts 5 or more times in ten minutes or is in Error (`restarts_10m`, `error`) while its log says `could not patch ephemeral runner set … not found` (`log_not_found`). 2026-12-17: ARC 0.14.2 made two runner sets for lab-infra-amd64-kata-trial in the same second, kept one and gave the listener the other; it crash-looped and a builder found it by hand (upstream: https://github.com/actions/actions-runner-controller/issues/4489). That pool gets this finding (`listener_set:<pool>`) and no generic one; its ticket names the set and the fix: a runner-template annotation change in the lab's files (`lab-infra.bromigos.org/listener-reset` in helm/arc-runners/values.yaml for a CI pool, `lab-infra.bromigos.org/runner-set-rollout` in helm/business/businesses/<name>.yaml for a business lane), never a hand delete. The lab's own alarms `RunnerListenerLooping`, `RunnerListenerNotReady`, `RunnerPoolShut` and `LaneJobQueuedUnoffered` say the same in minutes; this check is hourly | the pool and the count. A ticket for a person, with the two commands that compare the listener's runner set with the one that exists, and the fix: delete the listener object (never the runner set); ARC's controller makes it again against the live set |
| `stopped_pods` | the business's own lane, timer and shell pods stopped from outside while they ran in the last 24 h, when the lab answers `lane_pods_stopped_24h`: evicted by the kubelet for memory pressure (`TerminationByKubelet`), preempted (`PreemptionByScheduler`), drained (`EvictionByEvictionAPI`) or lost with their node (`DeletionByTaintManager`), from the pod's DisruptionTarget condition (kube-state-metrics `kube_pod_status_disruption_reason`). Each broker instance asks only of its own business's namespace. A work run stopped mid-push can leave a half-finished branch, and nothing else tells the business; the lab's own `BusinessLanePodStopped` alarm shows only on the Lab page, by pod name | one notice per namespace in the business's own issue, never a ticket: the count, and for each pod its pool, the reason in words, the GitHub job its runner ran (the job record whose `runner_name` is the pod's name: workflow, job, link) and the branch it was working on (a work run's `agent/issue-<n>` in its target repository, a review's pull request, else the run's branch). Nothing is re-run: a CI job stopped under its runner is the `flakes` check's, a work run's retry belongs to its ticket. A new pod stopped reports it again. A doctor that names only this check (`checks: [stopped_pods]`, with `tools: [github-read, lab-read]` and no `lab_repo`) collects the job records alone, and when it finds nothing, as at its last run, it spends no model and files no digest, not even the daily one; its issue is titled with the schedule's `name` |
| `prometheus_ingest` | the lab's Prometheus answers queries but stores nothing: 0 samples a second appended over ten minutes, when the lab answers `prometheus_samples_appended_10m`; before that, `node_arch` and `argocd_apps`, which always have series while it stores, both empty. 2026-12-06: its NAS volume's NFS handle went stale and every write failed `write to WAL ... stale file handle` while the pod stayed Running and ready, so every lab alarm and every lab check here saw no data and said nothing. The lab's own `PrometheusIngestingNothing` alarm says the same in minutes | the rate and the targets up. A blocking ticket for a person in the lab's repository: the log line to read, the restart through `helm/kube-prometheus-stack` (`podMetadata` annotation), and the lasting fix, its storage off NFS |
| `prometheus_backup` | Prometheus's nightly block copy to the NAS (CronJob `monitoring/prometheus-tsdb-backup`, ticket 1586 part 3) is stale or failing: no successful run in 36 hours, 36 hours old without a success, or its newest run failed. Read from `prometheus_tsdb_backup_stale`, the lab's `PrometheusTsdbBackupStale` alarm's own expression (0 when fine). Since 2026-12-07 Prometheus's TSDB is on a worker node's own disk, and this copy is what a lost disk is restored from | none beyond the CronJob's name (the value changes every read). A ticket in the lab's repository: the commands to read the newest run, what its two usual failures mean, and the fix through `helm/kube-prometheus-stack` |
| `paid_runners` | jobs that ran on paid runners in the window (labels starting `blacksmith-`, `PAID_RUNNER_PREFIXES`), a lane a repository variable names when the lab cannot keep up | one line a day while it lasts: "paid runners on for: <repository (label)>…, since …, about N minutes a day", with each repository and label's jobs and minutes (rounded up per job, as they bill). In the control repository's issue; nothing is filed (2026-11-30: brodec's CI_RUNNER and five more on Blacksmith "for now") |
| `paid_runner_budget` | a month's spend on paid runners against a budget in `agentlib/paidbudget.py` (`BUDGETS`): brodec's desktop test parts on Blacksmith through `BRODEC_HEAVY_RUNNER`, $250 a month, the owner's temporary allowance from 2026-12-15 until the second lab CI machine joins. The collection keeps a ledger in the doctor's state (`paid_ledger`): each run reads only the budget's workflows' runs updated since the ledger's `through` (each run's jobs, every attempt, once), and counts each job on a `blacksmith-` label that finished since then in its month, its minutes rounded up as Blacksmith bills, at Blacksmith's price for its size ($0.004 a minute per 2 vCPU on x64, read 2026-12-15; the 3,000 free minutes left out, so the sum is a ceiling) | one report-only line a month, new at each tenth of the budget. At 90%: action `fallback` (below) on the repository, every run while the month stays over, and one ticket a month in this repository on the coordinator's lane: the jobs are back on the lab, what to check, and that the variable's value on the 1st is a decision to record. Blacksmith's own spend limit (its dashboard, "Block new work" at the budget) is the backstop. Since 2026-12-17 brodec's parts take Blacksmith while the variable is unset (`default_paid`), so the fallback makes an unset variable with the lab's label; and the allowance ends when the second lab CI machine is Ready (`until_node`, the lab query `lab_node_ready`): a `fallback` whatever the spend, and one ticket to take the paid default out of the code |
| `sandbox` | the run ledger's `agent-sandbox` lines of the last 7 days: runs killed for memory, runs whose commands were killed while they went on, or at 80% or more of their sandbox | one ticket per repository per week in the control repository: which runs, what to look at first when only commands were killed (what they started at once), and that its `sandbox:` size in projects.yml may be too small (docs/how-it-works.md, "Sandbox sizes") |
| `ghosts_tool` | runs that should have had the ghosts tool (a session grant came with their token) and went on without it, because its MCP SDK could not be installed: the Runs ledger's `agent-mcp` lines of the last 24 hours, which the finish job writes from the run's report | one ticket a day in the control repository: how many runs, each run and its reason (`install`: PyPI, apt or the network; `timeout`; `no_script`) |
| `loop_guard` | the loop guard's live measure, weekly (Mondays, UTC; GS-886, `agentlib/loopwatch.py`): the lab's runs since business.yml `work_local.loop_guard` switched to `stop_first` (their Accounts ledger `lab spent` lines say `loop_guard=1`) against the same length of time before it (lines with no loop guard), up to 28 days a side. A run passed when its change merged (a Runs ledger `merged` line); it counts once merged or 3 days old; tokens are input plus output. With at least 10 runs a side, a regression is a pass rate more than ten points lower or a median run more than a tenth dearer. The bench that chose stop_first could score only 17 of its 30 cases, which is why the live runs are watched | one finding an ISO week: the numbers (info), or a ticket in the control repository when a side got worse |
| `routing_evidence` | which model for which job, weekly (Mondays, UTC; `agentlib/routingwatch.py`, the Dossier "Which model for which job (16 Dec)"): the last 14 days of the Runs and Reviews ledgers, which it reads whole for `same_family` already. A ticket belongs to the family of its first start; a review to the family that wrote the attempt it reviewed. It counts each writer family's tickets, merges and fix rounds; each review seat's verdicts by writer family and by reviewer family; and each reviewer model's input tokens and how many came from its prompt cache. Clearly beaten: a seat answered by the writer's own family (3 or more); the lab's model giving 30% or more of a family's gate verdicts while the second seat sends back 40% or more of that family's changes (10 or more each); a writer family merging 15 points fewer of its tickets than another, or needing 1.5 times the fix rounds and 0.3 more (30 or more tickets each); a reviewer model with 1M or more input tokens and under 5% cached. Our own numbers beat public benchmarks, so this is how a routing choice is kept honest. It also compares what each choice was to cost a month (`data/routing-costs.json`, per plan, at the average and the busiest day's pace) with the gateway's last seven days (`agentlib/routingcost.py`): more than 15% over the stated peak, or a paid model no row states, is named too. Each specialist's real tickets are compared by the family that wrote them, over two months: one whose first family in business.yml `writers.specialists` does worse is named, and so is one with no entry there whose families differ by 15 points (12 tickets of each). And it measures what the specialists' own effort takes of the ChatGPT plan: the credits of a GPT run on it against the same ghost's runs before, named when it is more than the doubling the entries were costed with (20 runs on each side) | one finding an ISO week: the numbers (info), or a ticket in the control repository naming each beaten choice and the setting to look at |
| `nameless_ghosts` | work that started without a ghost of the cast ("Builder · Max", ghosts/cast.json): the Runs ledger's start and hand-over lines of the last 24 hours whose `ghost=` is missing or an old roster id; every screen would have only the role to show ([ghosts.md](ghosts.md#never-a-nameless-ghost)) | one ticket a day in the control repository: how many lines, each with its run and the id it named |
| `carried_on` | no work is lost ([how-it-works.md](how-it-works.md#stopped-work-is-pushed-and-handed-on)): over the Reviews ledger's handoff notes of the last 7 days, the repeat attempts that carried on from the last attempt's work (`started_from` `handed-on` or `branch`) against those that started over from the default branch (`default`), and the ones that started over though the note before them named a stopped attempt's ref | an info finding with the counts each run; one ticket on VECTOR's lane when more than a tenth of them started over with work there to take |
| `stopped_cards` | the Tracker ledger's new items of the last eight days: how many a stopped ticket made (`unstick/<repo>/<n>` filed again, `.../follow` the rest of a narrowed one). One ticket a day on the coordinator's lane when the last day made 150 or more, or at least 60 and half as many again as the week before it a day. 2026-12-18: 771 stopped tickets had made 1,237 cards since 2 December, 47% of all the engine wrote ([lead.md](lead.md#moving-stopped-work-on)) | the number, the two kinds, the share of all new cards, and the eight days one by one |
| `broker_restarts` | the run ledger's restart refund lines of the last 7 days (a job that held a run's grants failed while the account broker restarted: `restart=` names the broker's start, `cause=` how the broker before it stopped), against the week's starts | one ticket per week in the control repository when restarts voided more than 3% of the week's starts (over at least 20) or any restart was a crash: the restarts per day, each with its cause and the starts it voided ("Broker restarts" below) |
| `infra_holds` | the paths the planner holds new starts on because runs failed there on infrastructure (agentlib/infrahold.py): two refund lines of one cause on one path within an hour, from the Runs ledger the `broker_restarts` check reads; and finished public work that waited an hour for the lab's git mirror (`mirror_down`), one failure or more; and a review's verdict that the lab did not keep (`verdict_unkept`), from the first one, though no start waits for it | one ticket per cause and path a day in the control repository, naming what broke and what fixes it ("the shell has no `flutter`: add it to the shell image or to the tests job's toolchain step"); the hold clears by itself when a run on the path succeeds; its evidence says until when the tickets that failed there twice wait (a day), while the others check the path one at a time. A missing tool (`tool_missing`, since 2026-12-12) is one ticket per program instead (`infra_holds:tool_missing:<tool>`, fingerprinted by the program alone, whatever the repository or day), in the lab's repository, asking for it in the ghosts' shell image (lab-infra `images/agent-shell`). One failure is enough there: a ticket that failed on a missing tool is not started again until a run on its repository succeeds or a day passes, and the other tickets of the repository go on. A hold on a shell set says whether its runner is healthy now, from the lab's listener numbers, without starting a run (`runner_health`) |
| `signed_out` | the Claude accounts signed out now: the API refused their sign-in on a run in the last 24 hours (a 401: the Accounts ledger's `account <i> signed out at ...` lines, scripts/work.py; docs/accounts.md, "A refused sign-in") and no run has answered on them since (their latest usage line is older than the refusal) | one card for the owner (lane `owner`, severity block) in the control repository for all such accounts, with the exact command for each (business.yml's `accounts.sign_in_command`, here `bromigos connect claude --rotate {n}`; without one, the pool's steps in docs/accounts.md); it stays one card while the same accounts stay signed out. An account that answered after its refusal files nothing (2026-12-13: four tickets for 401s a broker restart caused) |
| `account_usage` | every configured Claude account (the status feed's `accounts[]`, 1 to the configured number; one it does not list has neither) whose five-hour or weekly usage reading is missing: no share in the feed (the store's `used_pct` null), or one read more than `ACCOUNT_READING_HOURS` (12) hours ago. A reported 0% is a reading. On 2026-12-16 account 3 had no week reading while it started more runs than the other three together | one card on VECTOR's lane (`lead`, severity slow) in the control repository for all such accounts, naming each account and window, and where to look (the broker's usage read, the Accounts ledger's usage lines); it stays one card while the same accounts and windows stay unread. It names no cause: a sign-out has its own check (`signed_out`). An unread feed files nothing, and its silence proves nothing |
| `same_family` | pull requests merged in the last 14 days from work the run ledger names a writer for: the writer's model family, and the passing verdicts the Reviews ledger holds for the merged commit (a second review whose line names no model counts as Claude and the gate of another family that passed it on, so two families; the gate's model's family when its line names it; a gate line from before control#439, 2026-12-01 07:49 UTC, which names no model because none was written then, is never a block; any later line that names none counts as the writer's) | a ticket in the control repository for each one merged with no review by another family, or with no passing review of its commit (docs/how-it-works.md, "Which model writes") |
| `lead_lane` | the organisation's open issues labelled `for:lead` (one search) | each one unchanged for more than an hour, reported once in the digest: the lead decides only the proposals in its triage feed, so one still on its lane has no way to be decided (on 1 Dec 2026 five sat there up to five hours: three split parents, one parked, one stopped; docs/lead.md, "The lead's lane") |
| `unpublished` | a merge to a default branch whose package, image, deploy or release did not go out: a publishing workflow (by its name or file: deploy, publish, package, image, release, iso) whose newest finished run from a push there failed, was cancelled or timed out, with no newer run of it under way, for 20 minutes. Or one whose newest scheduled run failed, with no later scheduled run or run by hand that passed (2026-12-21: bromigOS's weekly ISO; nobody was told, for only pushes were read, and the CI doctor and bromigOS's own watch took the skipped runs after it for its newest) | the run, its commit, the last commit that did go out. A ticket for a person (2026-11-30: brodec's desktop package for #444 was cut off with its lab runner and the fix never reached the owner's machine). And the number: for each publishing workflow, the time from the newest published commit's merge to its run's end; over 20 minutes it is a `slow` line, `publish-time:<repo>:<workflow>`, with the minutes. And what is not out yet: a push whose run still waits or goes 20 minutes after it is a `slow` line, `publish-waits:<repo>:<workflow>`, with the jobs that wait and the runners they wait for. It counts from the first push after the last one that went out, as a newer push takes a waiting run's place. A workflow whose last good run has a publish job counts too, whatever its name |
| `stuck` | jobs queued now on a lab CI pool for longer than 20 minutes, whatever its p90 (since 2026-12-12: a slow week's grown p90 hid 49-minute waits); on a business lane, longer than 30 minutes and three times the lane's p90 | the jobs, their age, the lane's normal wait |
| `flakes` | a failed run whose every failed job ends on a known infrastructure signature (`FLAKE_SIGNATURES`: Gradle's transform of nativeruntime-dist-compat, "Self-suppression not permitted", apt mirror timeouts, the runner losing contact, registry and git fetch timeouts, and a job's process crashing with exit 139, a segmentation fault) | the matching log line, the job, the run |
| `preempted` (part of `flakes`) | a job whose **lab runner was stopped** under it: it ran on a runner of one of the lab's CI lanes (an ARC pod, `<lane>-<5>-runner-<5>`), and one of these holds, in this order (`runner_stopped`): **the runner said so**, its own `##[error]` line in its log, or an annotation, says "The runner has received a shutdown signal" or "lost communication with the server" (the business lanes preempt CI runners when the node is full; an eviction or a node going down says the same; GitHub writes those only when the runner process was stopped, never for a test or build failure); **the lab says so**, and it decides: its `ci_runner_pods_stopped_24h` names the job's runner pod (the pod's DisruptionTarget reason: `PreemptionByScheduler`, `TerminationByKubelet`, `EvictionByEvictionAPI`, `DeletionByTaintManager`), whatever the job's steps say (a runner told to stop cancels its job and writes "Complete job" too), and a pod it does not name was not stopped; or, **only when the lab cannot be asked**, the job's shape: it ended cancelled while it ran (a step cancelled, or no "Complete job"), none of the run's cancelled jobs carries GitHub's own word for a cancel by someone ("The run was canceled by @...", a concurrency group's "higher priority waiting request", a matrix's "... was canceled because ..."; annotations that cannot be read count as such a word) and no newer run of the workflow and branch exists. The same rule as the lab repository's `rerun_stopped.py` (lab-infra#713). The last two since 2026-12-08: NORTHWIND's Kata runner `northwind-ci-docker-s77hg-runner-q6t5s`, preempted at 01:25 UTC with the default 30 s grace, was killed before it wrote its line, so its job had only "The operation was canceled.", an empty log, its test step cancelled and "Complete job" success | the job, its runner, the line. Exactly that job is re-run, once (its own first attempt), with one plain note on the pull request; one job per pass, since GitHub reruns one part of a run at a time and its dependents re-run with it. A job that failed for any other reason is never re-run. GitHub calls such a job **cancelled**, and a run with no failed job ends cancelled too: the doctor reads a cancelled run unless a newer run of its workflow and branch superseded it, and keeps a cancelled job only when it ran on an ARC runner and the runner's own line says it was stopped (since 2026-12-03, ticket 1244: brodec's Wear OS job) or it was cancelled while it ran (since 2026-12-08). A cancelled job whose runner was not stopped is neither a failure nor a flake. The product repositories' own `rerun-stopped.yml` does the same within a minute; the doctor is the backstop, and the only one for the engine's own repository, whose workflows may not trigger on `workflow_run`. `preempted:lab` reports the lab's `ci_runners_preempted_24h` against the doctor's re-runs in 24 h (kept in its issue's state) and any run a stopped runner left red that nothing will re-run |
| `stranded` | a merged pull request whose base was not the default branch, merged after that base's own pull request had landed, whose added lines are not on the default branch | the two pull requests, both merge times, how many of its added lines the default branch has |
| `stranded_runs` | a run of a private repository queued or in progress with a job queued and no runner for 2 hours or more: GitHub lost the job, and a workflow whose pushes share one concurrency group that never cancels holds every later run behind it (2026-12-08: brodec's run 47979470964, main `f20c305f`, had a job queued 11 h; main's next CI waited 1 h 40 m until a person cancelled it). Read from the runs GitHub lists as queued or in progress now (one list a repository), each candidate's jobs, its branch's head, and the runs of its workflow pending behind it | the run, its stuck jobs and their lanes, the runs waiting behind it. Action `cancel` (below): when its commit is superseded on its branch, the run is cancelled. At its branch's head, it is cancelled and its cancelled jobs re-run once, but only on its first attempt, from the repository itself, and when its lane has started later jobs with the same labels (the job was lost, not waiting its turn; a lane that starts nothing is `stuck`'s). Stranded again after that re-run: a ticket in the repository. At most 5 a run. **After 15 minutes** for a run that holds its workflow's one place (a concurrency group) without having started, while a later run on its branch waits behind it: cancelled when the workflow no longer asks for the runners it waits for, so the later run asks for others; otherwise reported with why not (2026-12-17: the lab's pin bot had moved to runners of its own, and the run before the move held every pin up for half an hour on the old, crowded set) |
| `passed_over` | a **required check** (the lab merge queue's `required` list, lab-infra `helm/merge-queue/values.yaml`) that waited 15 minutes or more for a runner while its runner set started jobs queued after it: still waiting, or started within the last 75 minutes, since the doctor looks once an hour. GitHub hands a full set its queued jobs in no order of age, so the check is neither lost (`stranded_runs`) nor on a stopped lane (`stuck`). 2026-12-17: agents' two gate jobs, 7 and 62 seconds long, waited up to 54 minutes on the light pool behind newer ten-minute checks, and nothing in agents could merge | one finding a runner set: each check, how long it waited, how many newer jobs started first and what they were. `block` while one still waits, else `slow`. A ticket in the waiting checks' own repository when they are all of one and the doctor files there (`Finding.file_in`; since 2026-12-25, after lab-infra#2371, #2376 and #2378 were each handed over to agents), else in the lab's repository. Where it is filed is not in its fingerprint, so a ticket already filed for the same finding, in the lab's repository too, keeps it one. Never a re-run, which only enters the same draw again |
| `unplaced_runners` | a CI runner set with a pod that **no node has had room for** at every minute of the last ten (the lab's `ci_runner_pods_unplaced`: lab-infra `helm/arc-runners/templates/unplaced.yaml`). ARC makes a runner only for a job it has taken, so each is a job waiting; the set has the slot, and the machine has nothing left to *book*, whatever it really uses. 2026-12-17: a gate runner and two light ones waited for CPU requests on a node a third idle, and two arm64 ones for their node's spark-memory budget | what the pod is short of (CPU, memory or the node's spark-memory budget), what one pod asks for and what the node has left to book, and the jobs waiting. When the node has room by all three it says so: a taint, a selector or a hold. `block`, a ticket in the lab's repository: lower the bookings that stand far over their pods' peak, never one under its use |
| `mcp_cache` | ghost runs that installed their MCP SDK from PyPI although their trusted jobs announced the kit in the business's sandbox cache (`AGENT_MCP_CACHE`), because the cache let them down: their log's `mcp: not from the sandbox cache (the cache front did not serve it (…))` line, or an archive that was not the announced one or did not unpack. The model's job reads it from ensure-mcp.sh's `mcp:` line (`mcpkit.cache_miss`: `refused` when the front answered with an error, `unreachable` when it did not answer, `hash`, `unpack`), its report carries it, and the finish job writes an `agent-mcp-cache` line on the Runs ledger; the check reads those of the last 24 hours. A miss of the run's own (no announcement, no archive kept yet for its machine, a failed install) is not one. In early December 2026 the front refused every fetch as `no-key` for about five days (its pod could not read its key; lab-infra#731) and nothing noticed | one ticket a day in the control repository: how many runs, each run and its reason, and where to read why. **The front's own reasons (`no-key`, `missing`, `s3-error`) are not read**: the front answers every refusal with the same 404 and says why only in its log (one JSON line per request, `reason`), and the doctor reads the lab only through the broker's Prometheus queries; the front has no metric. Reading them needs the front to count its answers by `reason` as a metric Prometheus scrapes (lab-infra `helm/sandbox-cache`) and an observe query for it by namespace (`helm/agent-broker` `observe`); until then the ticket gives the `kubectl logs` command |
| `repo_cache` | ghost runs that downloaded their repository's dependencies although the cachelookup job announced its prepared caches for the run's machine (`AGENT_REPO_CACHE`; docs/caches.md, "A repository's caches in a run"), because the cache let them down: the front refused the archive (`refused`) or did not answer (`unreachable`), served another one (`hash`), or one that did not unpack (`unpack`). The run's report carries it and the finish job writes an `agent-repo-cache` line on the Runs ledger; the check reads those of the last 24 hours, the way `mcp_cache` reads the MCP kit's. A miss of the run's own (nothing announced, nothing kept for its machine, a key not built yet) is not one | one ticket a day in the control repository: how many runs, each run and its reason, and where to read why |
| `act_unknown` | planned actions the tick's Act step had no handler for (scripts/act.py `ORDER` and `Actor`), so it skipped them: Act writes one `agent-act-unknown` line a tick per action type on the Runs ledger, and the check reads those of the last 24 hours. Until 2026-12-12 Act counted such an action as a failure and exited 1, failing the whole tick after its starts had gone out (the planner's `lapse_block`, control#2333, had no handler); now it is skipped and the tick goes on. tests/test_act_handlers.py holds every action the planner emits to a handler | one ticket per action type in the control repository, on the coordinator's lane: how many ticks skipped it, and where to add the handler |
| `forge` | The company's lab forge (the lab's helm/forgejo, docs/forgejo.md there; #2860) is down, has no fresh database dump, or its mirrors stopped following the lab's git mirror. Read from the lab's general queries in the forge's namespaces (`forgejo-<business>`), so it needs no query of its own: `deploy_unavailable_minutes_15m` (`forgejo` or `forgejo-postgres` with no available replica for all of the last 15 minutes) and `cronjob_last_success` (`forgejo-backup` last succeeded over 30 hours before the run's `taken_at`; `forgejo-mirrors` over 2 hours), when the lab answers them. The lab's `ForgejoDown`, `ForgejoBackupStale` and `ForgejoMirrorsStale` alarms say the same through `lab_alarms`. A `slow` ticket: nothing in the engine depends on the forge until its phase 2 | the namespace and the day. A ticket in the control repository for the lead: what is down or stale, where the logs are, fixed in the lab repository's chart |
| `control_server` | the lab's control server (`a control-plane node`) is too slow for the controllers that depend on it: 10 or more writes to the cluster's datastore took over 5 seconds in the last hour (a controller gives its lease renewal 5 seconds, then stops), or its cores were never under 75% busy for 15 minutes. From one lab query, `control_server`, by `what` (`updates_over_5s_1h`, `cpu_15m`), when the lab answers it. `block`: everything the cluster starts or stops goes through it | while it lasts. A ticket in the lab repository on the lead's lane: take CPU off the server, then give it more |
| `router_names` | the router serves other lab names than the lab repository gives it (since 2026-12-24, control#6066, a part of ticket 559): a name in `nginx_services` of the lab repository's `ansible/inventory/group_vars/gateway.yml` that the router's reverse proxy does not serve (its apply failed or never ran: on 2026-12-02 the live view of VECTOR's desk answered "not found", its name merged on 11-30 and the router's play not run since), or one it still serves that the file no longer has. The router's names are the lab's optional `router_served_names` query: one series per name (label `name`, the host's first label), value 1 while the router's live configuration serves it; the lab repository publishes it and adds it to the broker's observe configuration (lab-infra ticket 5821). Nothing within `ROUTER_APPLY_MINUTES` (60) of the file's last change, while the apply may still run. While the query is not answered or answers no series (Prometheus's answer for a metric nobody publishes yet), or the file or its history cannot be read, the check proves nothing and closes no ticket | one ticket on the **lead's lane** in the lab repository naming each name in the repository and not served, and each served and no longer in the repository; it closes itself once two runs find them the same. One read of the file and one of its history an hour |
| `node_settings` | a machine of the cluster runs with other kubelet arguments than the lab repository gives it, or without a container runtime it should have (since 2026-12-27, control#7168): merged, and its play never run there. That day a look by hand found a worker node without its pod-DNS guard and without an eviction on a full disk, both merged on 11-09. The repository's side is `ansible/inventory/hosts.yml` (`k3s_kubelet_memory_args`, `kata_reclaim_trial`) and `sandboxRuntime.nodes` of `helm/arc-runners/values.yaml`; the machine's is the lab's optional `node_settings` query, by `node`, `setting` and `value`: each kubelet argument, each `runtime` it has, and each `runtime-needed`, one a RuntimeClass names that sends its pods there. A difference that waits on purpose has a line under `node_settings_waiting` in the inventory, `"<node> <setting> until <day>: <why>"`: nothing is said through that day (Pacific), and it is after it. Nothing about a machine the cluster doesn't have. Within `NODE_SETTINGS_MINUTES` (60) of a change to the inventory, while either side or the time of that change is not read, or while the query has no series, the check says nothing, proves nothing and closes no ticket; the same for one machine the lab's answer leaves out or names no runtime of. It can't see any other file on a machine (lab-infra#2698) | one ticket for each machine on the **lead's lane** in the lab repository, with each setting's two values and the play that brings it; it closes itself once two runs find them the same. Two files and one history an hour |
| `forge_unknown` | What the doctor could not read of a repository that lives on the lab forge (projects.yml `home`), or whose home nobody can tell: a log that could not be read whole, what the forge doesn't say, and what has no reader there yet ([A repository on the lab forge](#a-repository-on-the-lab-forge)). Each is said as "not known yet on the forge", never as fine, and the checks it feeds don't count as passed. An `info` | none |
| `forge_writes` | A moved repository's ticket writes are off: the account broker couldn't read its state file back at its start (broker/forgewrites.py `DoneKeys`), so it writes nothing to the forge's tickets (every write answers `no_state`) until every write key it could have held has expired, a day, or until a restart reads a readable file. Read from the broker's /healthz `forge_writes`. A `block`: no moved repository's ticket can be labelled, closed or commented on meanwhile | the day it ends. Read the file the broker set aside (`state.json.unreadable-<time>` beside its state file), then restart the broker |
| `forge_refused` | The lab forge's routes refused a write or a log read outside a run's pass's scope since the broker started: its /healthz `forge_refused`, by why (`out_of_scope`; `not_engines`, a schedule closing or commenting on a ticket our store's record doesn't show the engine wrote; `log_out_of_scope`). Each is also a broker log line and a warning in the asking run's log. A `slow` ticket: a narrowing that refuses a path in use shows the first day | the day. Find the job: either it asked for something it shouldn't, or its pass's scope is too narrow for a real path |
| `forge_branches` | branches of a working copy on the lab forge that would run a workflow file their default branch never had, by its name and content, and are nobody's: no open ticket, no open pull request, and none that was merged at that commit. A push runs the pushed branch's own files on the forge's runners before the engine checks anything. The forge's actions exporter names the branches once an hour (the lab's `forge_branches` query and docs/forgejo.md, "Reading the checks"); the doctor's next run asks whose each is, so a new one is named an hour or two after its push. A tracker item's branch (`agent/ticket 12`) counts as nobody's after seven days without a pull request: its state isn't read here. A branch that is behind, or mixes files the default branch had, is not named | each branch, its commit, and what became of its pull request. One `slow` ticket for the lead in the control repository; another branch is a comment on it, and it closes when none is left. A second ticket when branches could not be looked at for three hours |
| `forge_runners` | The lab forge's runners (the lab's helm/forgejo, docs/forgejo.md "Runners" there; control#2862) are not running: a runner pod (`forgejo-runner-<node>-<n>` in `forgejo-<business>`) Pending for more than 20 minutes (no room on its node or in the node's spark-memory budget, or its node lost its Kata label), or Docker failing to start inside its Kata VM: the `dind` sidecar waiting in `CrashLoopBackOff` or last terminated with `Error`, or restarted more than 3 times; or a check on the forge (a job of a working copy's `.forgejo/workflows`) waiting more than 20 minutes with no online runner carrying its labels, or more than an hour with one; or a check that failed 10 times in a row, or 3 times and has never passed. Read from one lab query, `forge_runners`, by namespace, pod and `what`: `pending_s` (seconds a runner pod has been Pending), `dind_failing` (with `reason`) and `dind_restarts`; and by namespace and the job's `runs_on`, from the forge's actions exporter (docs/forgejo.md "Reading the checks" there): `job_wait_s` and `unmatched_wait_s`; and `failing_row` by `repo`, `check` and `ever_passed`, when the lab answers it (one query, not three: the broker holds at most `MAX_OBSERVE_QUERIES`) (`dind` is a sidecar, so kube-state-metrics' `kube_pod_init_container_*` series). A `slow` ticket: checks on the forge wait for the runners, nothing in the engine does yet | the namespace and the day. A ticket in the control repository for the lead: each pod or label and what is wrong, where its events and `dind`'s log are, fixed in the lab repository's chart |
| `desk_seat` | VECTOR's Google seat signed out on its desk. The desk workflow's finish job writes an `agent-desk-seat` line on the Runs ledger after each desk run (`scripts/desk_seat.py`, from `desk.json`): `signed_in` once the seat got past Meet's green room or a sign-in desk saw it signed in, `signed_out` when Meet asked it to sign in, `not_signed_in` when a sign-in desk closed first. The check reads the newest line of the last 30 days; anything but `signed_in` means VECTOR can't join the next call | one ticket for the owner (lane `owner`, severity block) per run that saw it, carrying desk.yml's `sign_in_command` (for this business `bromigos desk sign-in --company bromigos`); without one, the Desk workflow with mode `sign-in`. Either way the ticket links the manual steps, docs/desk.md [Signing the seat in](desk.md#signing-the-seat-in) (`https://github.com/<org>/<control>/blob/main/docs/desk.md#signing-the-seat-in`; the file and section in words when the doctor's data has no org). A newer `signed_in` line files nothing |
| `desk_check` | VECTOR's desk failed its end-to-end check (docs/desk-always-on.md, "The check before every call"): the lab's check Job (helm/deskview `check`, every 20 minutes; it does the steps nightly and 40 to 60 minutes before each call on the company's calendar) signs in as the company's own check identity, never the owner's, loads the live view, takes the wheel in a window the desk opens for it and sees the screen paint, pastes a line into the desk's check page and reads it back, hands back, reads where VECTOR's seat lands on Google's Account page, and before a call that the call's `call-demo` and `call-prep` pages are pinned and fresh. Read from `desk_check_failed_24h` (its Jobs failed in 24 h) and `desk_check_last_success_s` (seconds since one succeeded: past an hour, three runs could not even sign in), by namespace, when the lab answers them. The check's own report, naming the failed step, goes to the lead in the company's channel first | the namespace and the day. A ticket in the control repository for the lead: where the Job's log is, what each failed step means (`seat` is the owner's sign-in command), and how to run it again |
| `git_mirror` | The company's lab git mirror (the lab's helm/git-mirror, docs/git-mirror.md there; #2834) is not keeping up with GitHub, so work runs clone from GitHub again. Read from `git_mirror_behind_s` (per repository, seconds since a GitHub push its copy lacks; past 30 minutes) and `git_mirror_sweep_age_s` (seconds since the sweep listed the App's repositories; past 45 minutes), by namespace, when the lab answers them. The lab's `GitMirrorBehind` and `GitMirrorNotSweeping` alarms say the same through `lab_alarms` | the namespace and the day. A ticket in the control repository for the lead: the repositories behind and by how long, where the log is, what `sweep_failed` and `fetch_failed` mean (the App's Vault entries or installation; a repository renamed or too large), fixed in the lab repository's chart |
| `store_answer_size` | A read of the session store came near what the account broker relays (1 MiB, `MAX_SESSIONS_ANSWER_BYTES`), or past it and was refused (control#2870: on 2026-12-12 one such read stopped the fleet). Read from the broker's `store_answers` in `/v1/observe`: per store route, the largest answer of the last day, how many passed 60% of the limit and how many were refused as `answer_too_large` (the broker's `store_answer_size` log lines say the same, one per answer). And from the tick's feed: a warning that it could not read a list of the store whole ("The tick could not read ...": over `MAX_LIST_BYTES` of scripts/tickets_tick.py, or cut short), at once as `block` | the day and the routes. A ticket in the control repository for the lead (`block` when an answer was refused, else `slow`): each route with its largest answer and its counts, and what to do: page the read (the store's `page_cut` with `more`, a caller that follows it), never a larger limit. It closes itself after two clean runs |
| `ledger_copies` | The session store's copy of a ledger that work runs read is over an hour old, or was never made whole. Past 40 minutes a run stops before its model for most of them, and its ticket waits for the next copy ([how-it-works.md](how-it-works.md#when-a-run-fails-on-infrastructure), "An old copy of a ledger"). From the doctor's own ledgers file; a ledger that has left GitHub for good, and will never be copied again, is not counted. Silent when the file is missing | one blocking ticket on the coordinator's lane, with each ledger's age, until the copies are made again |
| `session_starts` | What the ghosts start does not reach the session store: cards without attempts, and runs whose ghost the store does not know. From 2026-12-24 15:51 PT every start was left out for a day while each run ended green. From the account broker's `session_starts` (the newest start the store took, the newest planned tick it was told of, what the tick says it left out) beside the Runs ledger: three or more starts the store never took, the first an hour or more before a tick it was told of; or a tick that told it nothing of more than five of one hour's ledger lines, with the reasons | one blocking ticket for the lead, closed by the next run that finds both right. Silent while the lab doesn't answer, while no tick reaches the store at all, or with a broker from before it |
| `events_aside` | The session store could not write some of a tick's events within its database's time limit, three times each, and set them aside so that no tick waits for them (2026-12-24: one such event held every later tick back for hours; [sessions.md](sessions.md), "Set aside"). From the account broker's `events_aside` (the store's `GET /v1/aside`): how many wait or were refused after their wait since yesterday, how many of them hold a person's words or a question to a person, since when, of what kind and why, never their words | a blocking ticket for the lead while there is one, a person's first: until it is stored, what it says is missing on every screen. It says where the slow statement is named. Closes itself once the store has them. Silent while the lab doesn't answer or the store is older |
| `search_index` | The search of past runs' transcripts still has no index a day after the store version that needs it ([sessions.md](sessions.md#searching-transcripts)); until then every search of them answers `timed_out`. From the same answer of the store as `events_aside` (`search_index_missing_since`) | one ticket for the lead that says where the reason is; it closes itself once the index is there. Silent while the lab doesn't answer or the store is older |
| `ticket_lists` | The company's ticket list in the session store, which VECTOR, BRODEC and every screen read, is more than 30 minutes old (2026-12-16: the store refused every pass for six hours, the runs that sent them ended green, and nothing said so). From the account broker's `ticket_lists`: per project, when the store last took a whole pass, by its own receipt, and why it refused one since. Also a list that is fresh but was never whole for three hours: the store refuses a ticket every time, or the tracker's list was cut. Nothing is removed from such a list, so tickets that are gone stay on every screen. The ticket names what the store refused and its reason (`not_whole_since`, `refused_entries`; the broker counts from its own start). | one blocking ticket a day on the lead's lane, closed by the next run that finds every list fresh; for a list that is never whole, one ticket that stays until it is |
| `create_cap` | new tracker items in the last day. Linear: its daily cap (broker.py `MAX_CREATES_PER_DAY`, 500 a company, kept across the broker's restarts) refused items. Plane: it has no cap (`limit` null), and 600 or more were made, which is unusual. From the broker's `create_cap` (/v1/observe): the cap, what was created and refused in the last day, and by whose kind (the first part of each key: the lead's and founders' proposals, ghosts', builders', the lead's follow-ups, the doctors' findings...). One ticket a day on the coordinator's lane while it holds. 2026-12-17: refused all afternoon, and a proposal waited four hours | the cap, what was made, how many waited and whose, the first and last refusal |
| `plane_reads` | The tick's reads of the company's ready Plane items in the last day: two reads in a row, or more than 10% of at least 10, got no fresh list. Each such read answered the last good list (each item read again first) or nothing ([plane.md](plane.md#when-plane-is-slow)). From the broker's `plane_reads` (/v1/observe): the day's reads by outcome (`fresh`, `cut`, `stale`, `failed`) and the newest ten. One ticket a day on the coordinator's lane while it holds. 2026-12-22: three of the first five reads after a restart failed | the counts, the newest reads with their reason and seconds |
| `forge_room` | The newest two or more ticks weren't told how many places the lab's room for models has ([how-it-works.md](how-it-works.md#runs-on-the-labs-forge)): each counts on one, and the rest may stand empty. From the `Plan cost` lines of the last two hours (`forge_room`), which only a company with models on the lab forge has | one finding until a tick is told again. A ticket on the coordinator's lane |
| `forge_claims` | A second claim for a ghost's run on the lab forge, by a model pod that had claimed one, or by another run's job ([security.md](security.md), "A model's run on the forge"). Read from the broker's `forge_claims` in `/v1/observe`: the claims refused in the last day, each with its run, purpose and pod | the day. A blocking ticket in the control repository: each refused claim, and what it means. It closes itself after two clean runs |
| `homes` | A repository's move to our own forge done by halves ([security.md](security.md), "A moved repository's runs"). Read from the broker's `homes` in `/v1/observe`: a run of the last day that could open neither GitHub nor the forge, or a moved repository while the tick's last word on the homes is unreadable or over six hours old | the day. A blocking ticket in the control repository: each run and why. It closes itself after two clean runs |
| `project_ids` | projects.yml has another number for a repository than GitHub (`github_id`, [projects.md](projects.md)); or, once some repository lives on our own forge, none for one the agents work on | the day. A ticket in the control repository for the lead: each repository and both numbers. It closes itself when they agree |
| `run_chain` | A ghost's run on the lab forge as a chain of runs ([security.md](security.md), "A run as a chain of runs"): one that failed for good, one that goes on for more than a day, or a home run's passes asked for twice. Also a ghost's unfinished work that did not stay for its ticket's next round ([sessions.md](sessions.md)): no room for any more (one finding for the company), or too large, or never copied (one a day, with each ticket's name). Read from the broker's `run_chain` in `/v1/observe`; when that is null, the session store did not answer: it is said, and no ticket of this check closes in that run; lost starts and dead runs it finds and repeats itself, so they are no finding | the day. A ticket in the control repository with each chain and its reason; blocking unless it is only a second ask. It closes itself after two clean runs |
| `tick_switch` | The switch between GitHub's tick and the forge's is half done ([security.md](security.md), "Whose tick counts"). From the broker's `tick_switch` in `/v1/observe`, which counts since the broker started: its word was not taken (misspelled, or it can't work yet); the side that is off still asks 50 minutes after the switch; the forge's tick counts and none has come for 50 minutes; or somebody other than the engine started a tick on the forge | the day. A blocking ticket in the control repository that names the side which was refused, how often, and by which run. It closes itself after two clean runs |
| `desk_calls` | a call VECTOR was invited to that no desk run joined (docs/desk.md, "Joining by the calendar"): from the broker's observe answer's `desk_calls` (`broker/meetjoins.py` `observed`), each invited call of the last 24 hours that began over ten minutes ago whose join no desk took (the dispatch refused, the Desk workflow never ran, its runner pool down, its prepare job refused it, or the broker missed its time); and a company with VECTOR's desk whose joins cannot run at all: no `meet.seat` in the broker's Google configuration (2026-12-11: NORTHWIND's founders' call invited VECTOR's seat, the lab had set only `desk.seat`, and no desk came), no Google sign-in, or no desk starter | the call's start and its join id (never a title or link), or why the joins do not run. A ticket in the control repository for the lead, one per call or per cause |
| `desk_service` | VECTOR's always-on desk (docs/desk-always-on.md; the lab's helm/business `deskService`) is not up, not well, or not reachable by its broker: from the lab's `desk_service` query by namespace (its pod not ready for 10 minutes of the last hour; its container, deskd itself, restarted 3 times in a day) and the broker's observe answer's `desk_service` (`broker/deskservice.py` `Leases.observed`): no lease (its pod is down or cannot prove itself with TokenReview, so it takes no call), its word to the broker older than 15 minutes (it says how it stands every minute), a part deskd gave up restarting (5 failures in 10 minutes), or VECTOR's seat signed out on it | the namespace and the day. A ticket in the control repository for the lead: what was seen, where the desk's and the broker's logs say why, and that a fix goes through the lab's repository or desk/, never by hand |
| `plane_webhooks` | Plane's webhook to the account broker is off or not delivering (docs/plane.md, "The early tick"). Plane switches a webhook off after 5 failed deliveries and keeps no event while it is off, so the fleet then wakes only on its 10-minute resync. The lab's `plane-webhook-keeper` CronJob (helm/plane, every 5 minutes) turns it back on, and fails when a work item or comment changed more than 10 minutes ago with no successful delivery since. After 15 minutes without a success the lab's alarm `PlaneWebhookNotDelivering` fires; the check reads it from `lab_alarms`, the alarms firing now (no query of its own: the broker takes at most 40, lab-infra #935), when the lab answers it | the namespace (`plane`) and the day. A ticket in the control repository for the lead: where the keeper's log is, what a refused delivery or a connection error means, and how to run it again |
| `logs_lost` | The lab's log store (Loki) has accepted no line from any sender for 15 minutes, so every pod's logs are being lost. From 2026-12-06 to 12-12 it refused every line while its pod said it was ready, and nobody was told. Read from the lab's alarm `LokiStoresNothing` in `lab_alarms` (no query of its own), which counts successful writes where they are sent from and needs none of the logs | the day. A ticket in the control repository for the lead: which container says why, when the pod has to be made anew, and when the senders are at fault |
| `gpu_render` | the lab's GPU render job (lab-infra `helm/blender-render`; [media.md](media.md), "Renders on the lab's GPU") is down, fails every render, or its queue does not move: one of its alarms `BlenderRenderDown` (no pod has answered Prometheus for 15 minutes), `BlenderRenderFailing` (3 or more renders failed in 6 hours and none finished) or `BlenderRenderQueueStuck` (a render waited 45 minutes and none started since) fires. Read from `lab_alarms`, the alarms firing now (no query of its own), when the lab answers it; a namespace `outages` already reports is left to it | the namespace (`blender-render`), the day and the signals. A ticket in the lab's repository for the lead, kind ops: where the job's log is, and what a Pending pod, "Cycles found no GPU" and "the GPU stayed busy" each mean |
| `pins` | an image of ours pinned in the lab's repository (a chart not switched off with a top-level `enabled: false`) by `sha-<commit>` whose source repository published a newer build on its default branch more than two hours ago (a pull request with the new digest); or whose own sources changed on the default branch more than 12 hours ago with no build after them (`PIN_DRIFT_HOURS`; a ticket to build and pin it). Its sources are what the image copies: the COPY lines of the Dockerfile its build workflow's `docker build` names. On 2026-12-04 to 07 the lead missed control#1473 for three days: its build existed, but its pin sat ~140 comment lines below `repository:`, past the 80 lines the reader looked at (comment lines no longer count) | the pinned commit, the newer build's run, commits between, the digest from that run's log; the changed files it copies and when the first landed |
| `argo` | an Argo CD application OutOfSync or not Healthy for 45 minutes | `argocd_app_info` samples |
| `outages` | a Deployment that wants replicas with none available, or pods waiting in ImagePullBackOff, ErrImagePull, CrashLoopBackOff or a container config error, for more than 10 of the last 15 minutes, whatever Argo says (an app can stay Synced while its pods never start). A **pinned service** (a workload in the lab repository's `pins/sources.yaml`: an image built from our own repositories) whose pod crash-loops or waits on such a reason for 10 minutes or more, or that is down while the lab's running check says it broke on its pin, is a blocking ticket on the **lead's lane**, titled with its image, with the pod's last start line: the running check's block in the lab's "Lab follows main: running vs pinned" issue (lab-infra `scripts/pins/running.py`), read once a run with `pins/sources.yaml`. 2026-12-09: the store crash-looped 80 minutes on a pin (a migration that failed on start) and nothing noticed. The lab's pin bot now puts such a pin back by itself (lab-infra docs/OPERATIONS.md, "A pin that breaks the lab"); this ticket is the backstop and asks why, if it did not With no lab numbers (they come through the broker; 2026-12-12 the broker itself crash-looped), the running check's word alone still files a pinned service's ticket: that check reads the lab without the broker | `kube_deployment_status_replicas_available`, `kube_pod_container_status_waiting_reason`; for a pinned service the pod, its image and its last start's lines |
| `core_services` | the services every ghost depends on: the session store, the account broker and each company's broker, each company's lead, the BRODEC bridge (`brodec-vector`) and the LiteLLM gateway (`CORE_SERVICES`, by namespace), while one of the lab's alarms for them fires (`CORE_ALARMS`, read through `lab_alarms`; the rules are lab-infra `helm/kube-prometheus-stack` group `core-services`): `CoreServiceRestarting` (more than 3 restarts in an hour or 10 in a day, its pods together), `CoreServiceMemoryNearLimit` (a container's working set at or above 85% of its memory limit for 30 minutes), `CoreServiceReadinessFailing` (10 readiness probe failures in an hour), `CoreServiceConnectionsFull` (the session store refused something 10 times in 15 minutes because every database connection was in use). Its ticket's impact is always big ([lead.md](lead.md), "Worth"). No observe query of its own: the broker takes at most 40, and five more crash-looped it (lab-infra#935). A crash loop or a pod not Ready is `outages`', the lab's running check's (lab-infra#937) and `lab_read`'s; a namespace `outages` already reports is left to it. 2026-12-12: the session store sat at its 256Mi limit from at least 12-09, restarted 129 times in three days, then crash-looped for two hours and took VECTOR, the ghosts, the pages and the coordinator's tools down; nothing flagged it (lab-infra#930, control#2807) | one finding per namespace, on the **lead's lane** in the lab repository: memory near its limit is a `pr` (a ghost raises the limit in its chart), the rest a ticket, each with the read-only commands for why it stopped and what to change (limits, probe timing, a probe that checks a dependency). Restarting is `block`, so the founders' channel hears it after two hours ([Where findings go](#where-findings-go)); while the store itself does not answer, the broker tells them at ten minutes, directly |
| `lab_read` | a doctor that reads the lab (`lab-read`) got no lab numbers this run: every check above that reads them says nothing because it saw nothing. From at least 2026-12-03 to 12-09 the broker answered every query (about 90 KB) and the observe job threw the answer away (the client's 32 KB read), with only a warning in its log; the store's 80-minute crash loop went unseen. The observe job now reads up to 4 MB, hands on only the queries a check reads (64 KB at most; the largest optional answer left out first, said as `too_large`), and says why when it has none; when the lab's running check says the broker itself is crash-looping, the ticket says so, with its last line; or the broker leaves out lab queries, past the number it asks (`MAX_OBSERVE_QUERIES`; each answers `over_the_limit`): what reads them is blind while everything else goes on | why, in the observe job's words (`LAB_UNREAD`, sealed like the numbers). A blocking ticket on the lead's lane in this repository; it closes itself once a run reads the lab again |
| `tags` | a release tag whose latest workflow run failed, with no later success for that tag | the run |
| `channel` | a release candidate newer than the stable release, older than three days, all of its tag's runs green | the two releases |
| `release_stalled` | a repository on the release schedule (it keeps an open issue labelled `release-schedule`: bromigOS's and ghost's `release-schedule.yml`) with no release for three weekdays (California's calendar) while commits wait on its default branch; release commits themselves don't count. Says why from the schedule's own latest word on that issue, names an open release pull request and whether it is queued, and notes a schedule whose workflow is off or hasn't run for two weekdays (read from the workflow, not the issue). Costs no call for a repository whose newest release is younger than three weekdays. 2026-12-21: bromigOS went seven days with no release while about 20 changes waited, every release cut by hand | the repository and the release it is stuck behind. A ticket in the control repository on the coordinator's lane (since 2026-12-23, ticket 4599: a ticket in the repository itself was never filed for a public one, and bromigOS, vector and ghost are public) with the fix for that reason: queue the release pull request, fix the red workflow it names, set the missing token, or turn the schedule back on |
| `left_on_branch` | a file that a workflow left on a branch at GitHub for somebody to bring in (projects.yml `left_on_branch`, [projects.md](projects.md)) and that isn't the default branch's: bromigOS's weekly model list, for one. One ticket in that repository, on the coordinator's lane, while it waits: a newer one is a comment on it, never a second ticket, and it closes itself once both files are the same. No branch, or no difference: nothing. A branch that could not be read is said in the report, asks nobody and closes nothing. A file made from one that has changed on the default branch since is said and not asked for: the workflow's next run makes it again. The branch is read at GitHub, the default branch where the repository lives | the branch's commit, its date and the comparison |
| `ledger_left_out` | a ledger the session store's fetch left out on 3 ticks in a row: the tick's `Plan cost` line says it read it whole from GitHub because the store's lines were not fetched (`<ledger>_why=not_fetched`; the Runs, Reviews and Accounts ledgers, which the line names one by one), while the store gave that tick at least one other ledger, so the store was up. A tick that did not read the ledger neither counts nor breaks the run; one that read it from the store ends it. The `Plan cost` lines of the last 4 hours. 2026-12-20 16:47 UTC on: the Reviews ledger was left out on every tick, every work run paged it from GitHub, and the App's allowance ran out | each tick of the run: its run, time, and how many ledgers the store gave it. One ticket per ledger in the control repository on the coordinator's lane: read the fetch step's warning and fix what stops it |
| `red_default` | a default branch red for more than 2 hours: a workflow whose newest finished run there failed, and whose runs have all failed since more than 2 hours ago. Its pushes and its schedule are two lines, each with its own key: a push that never ran what fails on the schedule repairs nothing. Pushes are the window's runs, which the doctor reads anyway; scheduled runs are read as far back as the newest 30 (a stretch that goes back past what was read says "at least"); and a `lab/running` status the lab's own workflow wrote that is red on the lab's default branch since more than 2 hours ago (its newest 10 commits of the last 4 days, one call each). 2026-12-20 to 22: bromigOS main red on its faces publish job, lab/running red for three days on an evicted pod, both found by people | the repository, workflow, since when and how many runs, the newest run; or the status, its lab commit and its description. One ticket per workflow and line (one alone when the same jobs fail on both), in the repository that is red, and a ghost starts on it by itself, in the control repository and in a public one too ([below](#a-red-default-branch)). A red `lab/running` is a ticket in the lab repository's queue, with the `lab` label |
| `red_at_github` | a repository lives on the lab forge, and GitHub still builds, publishes and releases from its copy ([below](#red-at-github-on-a-copy)): a workflow there that failed over 2 hours ago with nothing since that makes it good; one that publishes and whose machine died over 5 hours ago; or one that publishes and has no run for what landed there an hour ago or more, though its `on: push` names it. The checks on the forge, `red_default` and the CI doctors all read the forge, so nobody else would hear of it | the run, its commit, its failed jobs, since when, its last pass, and the repository's own `main-broken` issue when that names the same run. One ticket a workflow (its schedule is a line of its own, as `red_default`'s) in the repository, which starts a ghost by itself. It clears once the workflow passed there |
| `work_failures` | more than 30% of the control repository's work runs that ended in the last hour failed, over at least 10 of them (cancelled ones left out: a newer start cancels an older one). 2026-12-21: 210 of 322 work runs failed and nobody was told | the share, up to 10 failed runs with their tickets, the tickets that failed most. One ticket a day in the control repository on the coordinator's lane: find the one cause and fix it |
| `workflows` | a workflow file on a default branch that GitHub refuses to read (a duplicate env key, an unknown expression): its pushes make runs named after the file that fail with no jobs, and the workflow never runs; resolved once a later push makes no such run | the newest refused run, its commit, how many since when |
| `mirrors` | a scheduled job whose brief restates a section of another file (`mirrors` in its schedule file, for example the lab's model list in `model-watch`, which reads the web and so never reads the private page itself): the section's fingerprint now differs from the one taken when the copy was made, or its heading is gone. One ticket in this repository (with `arch`, the only findings that file here): bring the copy in step and set the new fingerprint | the section's address, the fingerprint the brief carries and the one it has now |
| `arch` | while the repository variable `AGENT_LANE_AMD64` is set: a work or review run of the last 24 hours whose own jobs asked for the wide lane (`runners.lane`, which may land on arm64) for a repository that is `arch: amd64` in projects.yml (or not listed there). Runs started before the first run that used the amd64 lane are left out (they started before the variable was set). One ticket per repository in this repository, for a person: flip the repository to `arch: any` if it works on arm64, or find why the engine chose the wrong lane ([how-it-works.md](how-it-works.md#lanes-and-architectures)). Unset, it reads and reports nothing | the runs, the jobs that asked for the wide lane and the runner that took them, in a sentence such as "2 work run(s) of `app` asked for `acme-agents`, the lane that may run on arm64, but `app` is `arch: amd64` in projects.yml: they belong on `acme-agents-amd64` (amd64 machines only)." |
| `egress` | a lane's egress proxy refused (or, observing, would have refused) a real run's traffic in the last hour for something not refused by design | ONE finding per lane per day (UTC), key `egress:<lane>:<day>`, listing every host of the hour in two parts: hosts a run may need (a person decides: allow, expected, or find out), and "Fix the caller" (loopback, lab and cluster addresses and names, `name.namespace`, `.local`, reserved test names such as `.invalid` and `.test`, and refusals for how it was asked: an address literal, a held credential, the forge), which never get an allow rule. A later hour's new hosts are a comment on the same ticket; the ticket stays open through its day and closes after its day once the check passes. From the proxy's `egress_refusals_total` (the broker's query leaves out self-checks, the enforce preview and the lab's `expected` list). Until 2026-12-16 each host was a ticket of its own (32 in three hours that day) |
| `failed_workloads` | per namespace: Failed pods older than an hour, and CronJobs whose latest run failed (a failed run that a later one made good is history) | each CronJob's failed latest job, when it started and the CronJob's last success; each Failed pod's age, owner and reason, from kube-state-metrics |
| `credentials` | a credential the account broker holds (a Claude setup token, the Plane key, the Linear app or key) that expires within 7 days or has expired, or that a service refused in the last 24 hours. A credential the broker renews itself (the Linear app's access token) never warns for its expiry. Action `ticket` only: rotating a credential is the owner's job. The same problem is filed once: its fingerprint is the credential, the problem and the date or reason, not the counts | the broker's `credentials` block in the observe answer: name, service, expiry date and where it came from, refusal reason, count and time, whether it worked since. Never a value |
| `gcp` | a company's own Google Cloud identity ([gcp.md](gcp.md)): the key the lab now signs its service-account tokens with is not one the company's workload identity provider was given (a k3s key rotation: every exchange is refused until the provider has the new public keys), and a certificate of the company's edge that ends within 21 days (7 or fewer: blocking). And a secret of the project with no new version for its stale age and no rotation schedule (`secret_ages`, metadata only): a rotate step on the founders' lane (`owner`), never a value. Action `ticket` in the lab's repository: for a company the lab set up, re-run `bromigos connect gcloud`; for one that keeps its own Terraform (`managed: external`), send it the lab's new public JWKS for its own pull request. Once per key and per certificate and date | the broker's `gcp` block in the observe answer: the provider's key ids (`gcp.<business>.jwks_kids`), the key id in the broker's own projected token, the certificates near their end from an edge read at most every 6 hours. Key ids and dates, never a token |
| `copilot` | the owner's Copilot plan through the gateway ([copilot.md](copilot.md#counting)): the month's credits past half or four fifths of `copilot.plan_credits`, or the engine's own keys past the owner's optional `copilot.engine_monthly_credits`. Once per month and threshold, a ticket for a person in this repository. Also once a month while the companies on the plan disagree on its size (`copilot.shared_with`, [copilot.md](copilot.md#one-plan-two-companies)), and the digest's Copilot line shows each company's part. It stops nothing: a budget and the switch are the owner's | the lab's optional `copilot_credits_month` (LiteLLM's spend at GitHub's published per-token prices, summed since 00:00 UTC on the first, times 100), by route and key: the total, the engine's share and the routes that used most. An estimate, not GitHub's meter, and without the owner's editor use. The month's total is also kept in the doctor's state (`plans.copilot`) for the store's plans |
| `gemini_budget` | the paid Gemini API through the gateway ([gemini.md](gemini.md#the-cap)): the month's dollars past `gemini.warn_pct` (75) or `gemini.fallback_pct` (90) of `gemini.monthly_cap_usd`, or the cap itself; and any spend while `gemini.on` is false. Once per month and threshold, a ticket for a person in this repository. At the fallback share the gateway's own routes have already stopped; the switch and the cap are the owner's | the lab's optional `gemini_usd_month` (LiteLLM's spend at Google's paid-tier prices, which the gateway's routes carry, summed since 00:00 UTC on the first), by route and key: the total, the engine's share and each route. An estimate; Google's billing page is the truth |
| `plan_pace` | a plan on course to run out before its reset, with the date (`agentlib/planpace.py`): the Copilot plan's month and the paid Gemini cap's, from the gateway's own count (Copilot less `copilot.owner_credits`, kept back for the owner's editor); the ChatGPT plan's week and our Claude accounts' weeks, from the Accounts ledger. The pace is the last day's where the readings reach back 20 hours, else the window's average. Reported when it ends half a day before a week's reset or two days before a month's. One full Claude account is normal, so the accounts are reported only for a time when none of them has room. One account is reported by itself when it fills from outside this company's runs (a session on somebody's workstation signed in to it, another company's ghosts): at least 4 points of its week in the last 6 hours, half of them or more not explained by our runs' own spending, and on course to be full 12 hours or more before its reset. Those sessions stop when it is full. Read from the broker's half-hourly readings in the status feed, whoever uses the account. The card gives the projected full time and the reset, and splits the rise into the points this company's run records explain (how many records, their dollars at list price) and the points left unexplained. Every account is one shared pool (CR-93), so unexplained points name no session, and the card asks nobody to change a sign-in. It clears by itself after the reset, or once the pace no longer fills the account 12 hours before it, and its evidence says so with both times (`Clears:`) (tests/test_plan_pace_account3.py) | a ticket in this repository, one for each plan and window; never a person's |
| `watchdog` | the fleet's own work stalling, from what each tick saw and did (its `Plan cost` line: ready tickets and starts, backlog and promotions, tickets stuck for more than a day, and its reasons as codes): ready work and no start for 3 ticks in a row, or ready tickets and no work run started for 2 hours whatever held them, with the causes in plain words (`starts`), items the owner asked for waiting in the backlog and no promotion for 6 ticks (`grooming`), or more tickets stuck for more than a day than at the start of the last 3 hours (`stuck`). One engine ticket per condition per day in this repository, on VECTOR's lane, with the counts, the tick's reasons and the top reason to act on; the tick itself says it in the founders' channel ("The watchdog" below) | each tick's numbers and reasons, newest first |
| `runner_deaths` | runner sets whose pods died under a job more than 3 times in 24 hours (the lab's query `ci_runner_died_with_job_24h`, from its busy-runner marker: the runner container ended with exit 255 or 137, the VM's memory limit, while its EphemeralRunner had a job; ARC logs only "Deleting the ephemeral runner that has a job assigned but the pod has failed", and the job leaves no log; 2026-12-15 brodec#812 lost three runs so). One blocking ticket a day per set on the coordinator's lane, naming the tickets whose work runs failed or were cancelled in those 24 hours on that set (their title's target and their start line's `shell=`: the dead runner's own repository is always this one) | the lab's count by set; this repository's failed work runs and the Runs ledger's start lines |
| `ghost_runs` | runs of this repository stuck `waiting` or `queued` for over an hour (a job's time limit starts only when the job does, so nothing else ends them; 2026-12-15: run 48584782925 waited on the `agents` environment for five days and held `schedule-ideas-filer`, so every later ideas-filer run pended a day and was replaced). One ticket on the coordinator's lane per new stuck run that holds a concurrency group, once, naming the group and what the run waits on (an environment, or its jobs' runner labels); all the others are one line of the report, naming every run by its id, also past its first 40 lines (a ticket each was 206 of them from 2026-12-17 to 12-22). No ticket asks to cancel a run: a work run can't, and 18 runs on 13 tickets were spent on it in the day before 2026-12-24. A run `queued` over the hour whose jobs GitHub lists as none was lost: nothing will ever start it, so the doctor cancels it (`cancel`, with the file job's rerun token as for `stranded_runs`, at most 5 a run of the doctor) and files nothing; one still there 3 hours after it was made outlived those cancels, so one ticket for all of them asks to add them to `KNOWN_GHOST_RUNS` (2026-12-23, control#5448: three merge-queue runs waited 4 to 13 hours on "no job yet"). A run whose jobs could not be read is never taken for one with none. Known GitHub ghost runs, which refuse every cancel (`KNOWN_GHOST_RUNS`), in one finding filed once; the code steps past the groups they hold. For a run on a queue commit (titled `merge queue: #<N> ...`, where `#<N>` is the pull request, not the run), the steps from cancel to the ghost list are in [merge-queue.md](merge-queue.md#a-queue-commits-run-that-will-not-end) | the stuck runs, their pending deployments or queued jobs, and their workflows' concurrency groups |
| `idle_fleet` | work that waits while slots stand free: every tick for 30 minutes or more (their `Plan cost` lines) left tickets that only waited to start (`ready`) with at least one work slot free after its own starts (`free`, of `limits.max_parallel_work`). Until 2026-12-21 it took more than 5 ready tickets and under a quarter of the slots in use, so 108 waiting with 6 of 24 in use said nothing. One blocking ticket a day on the lead's lane that says what holds them, in the planner's own words from the newest status feed (such as "GitHub's API allowance ran out"), largest first, and what lifts a hold on every start (`infra_holds`) | each tick's waiting tickets and free slots, with their times |
| `plan_incremental` | the incremental Plan ([how-it-works.md](how-it-works.md), "The incremental Plan"), every way. A tick of the last 24 hours in `shadow` or `on` whose per-issue answers (`incr_differ`) or since-list (`incr_lists`) differed from what memory would have given is one engine ticket a day on the coordinator's lane (a `late` read, `incr_late`, whose answer GitHub had only caught up on or which changed during the tick, is no difference and blocks neither this nor the switch), with each such tick's numbers and the differing read kinds; blocking when `on` answered from memory (business.yml's `plan.incremental` back to `"shadow"`, or the kind named in `plan.incremental_skip`). A whole day of `shadow` ticks (the oldest at least 23 hours old) that never differed, over at least 72 ticks, and answered the same at least 500 times is one decision-ready ticket, filed once: "Switch the incremental Plan on", with the evidence and the one-line business.yml change. The engine's pull request reads, judged by the lab's bus ([how-it-works.md](how-it-works.md), "The incremental Plan"), the same way: a tick whose read differed with no bus event (`prs_differ`) is one engine ticket a day naming the differing kinds; a day with none asks for nothing, since those reads can't be answered from memory safely. The check reads, judged by the bus's check events: a tick whose settled read differed with no check event (`checks_differ`) is one engine ticket a day naming the differing kinds; a whole day of `shadow` ticks, every one with the bus (`checks_bus=ok`), over at least 72 ticks, none differing, none with a run started on a settled commit (`checks_started`: explained, it files no ticket, but memory would have missed that run) and at least 300 the same (about 8 settled reads a tick, so an ordinary day gives about 1,150), is one decision-ready ticket, filed once: "Answer the engine's check reads from memory", with the one-line change (`plan.incremental_checks` to `"on"`); a difference while it is `on` blocks, with what to do now, and so does a `checks_started` read in `on`, which memory answered | each tick's `incr_*`, `prs_*` and `checks_*` fields from its `Plan cost` line |
| `plane_direct` | starting Plane work from the item itself ([plane.md](plane.md), "The planner starts from the item"). While business.yml's `tickets.plane.direct` is off, a whole day of ticks (the oldest at least 23 hours old, at least 24 ticks) whose "From the item itself (shadow)" counts were all `same` (at least 24 items compared, none `edited` since their copy, none with another issue) is one decision-ready ticket on the coordinator's lane, filed once: "Start Plane work from the item itself, not its GitHub copy", with the evidence and the one-line business.yml change | each tick's `pd_same`, `pd_edited` and `pd_other` fields from its `Plan cost` line, and business.yml's `tickets.plane.direct` |
| `merge_queue_next` | the lab merge queue's cut-over ([merge-queue.md](merge-queue.md), "The cut-over"). Once every repository the lab queue drives has driven a whole week (its `shadow` 0 for 7 days, its series six days old) with no lost merge and merges landing, the first repository of the schedule's `merge_queue_order` (agents, bromigOS, brodec) that it still watches is one decision-ready ticket on the coordinator's lane, filed once per repository: "Lab merge queue: drive <next>", with the lab-infra values change (drop `shadow: true`) and the coordinator's line (add it to `merge-queue.lab-driven`) | the lab's `merge_queue_week` query (`shadow_now`, `shadow_max_7d`, `samples_6d_ago`, `lost_7d`, `merged_7d` by repository) |
| `merge_queue_workflows` | the lab merge queue took out an entry in the last 7 days because its queue commit would have merged a file under `.github/workflows/` that its App may not push ([merge-queue.md](merge-queue.md), "Workflow files"; `merge_queue_workflow_refused_total`, the lab's `merge_queue_week` query): one decision-ready ticket per repository on the coordinator's lane, filed once, with the owner's one step (the App's Workflows permission) and the lab-infra line after it | per repository: how many in 7 days |
| `merge_queue_unread` | the lab merge queue's list of a line is not GitHub's: for ten minutes it has read another number of labelled pull requests than GitHub counts ([merge-queue.md](merge-queue.md), "The whole line"; `merge_queue_labelled` and `merge_queue_read`, the lab's `merge_queue_week` query). Red: a change the queue does not see does not land and nothing says so (2026-12-22, 50 of 61 read). A page that cannot be read is not this: the queue keeps its list and tries again | per repository |
| `decision_records` | the company's decision records (`agentlib/decisions.py`, docs/decisions/README.md): what the linter finds on the default branch (a cited file gone or a line past its end, a record whose paths match no file so no run loads it), and the records in force whose cited code changed after they were written (GitHub's day of each cited path's last commit, at most 20 paths a run). One ticket for each set on VECTOR's lane, filed again only when the set changes | the records' ids and cited paths, and those paths' last commit days |
| `review_rules` | the learned review rules (`agentlib/reviewrules.py`, `review-rules.yml`): over 14 days of the Reviews ledger, each rule's record by its heading; a candidate with 3 catches or more and at most a third as many false holds is proposed for promotion, an active rule with 3 false holds or more and no catch for retirement, and a finding given 3 times or more and caught at least once that nothing covers as a new candidate (at most two a run). One decision-ready ticket per rule and proposal on VECTOR's lane; the change is a pull request to the stricter-path file, merged by a person | the verdicts' headings and the rules' ids, headings and states |
| `friction` | The friction pass looks back 48 hours for the same review finding on at least three tickets, at least three tickets stopped for the same reason (a hold before a start, `cannot_pass` or `needs_file`, is counted by the step that held it: the Waits ledger's `rule=` for that ticket at the lead's move, such as `backoff_hold` or `readiness_hold`, so three tickets held by three different steps are not one pattern; control#6062; never `one_writer`: a change both model families wrote for is written again by one family on purpose, the intended route and not friction; a stop on a question, `blocked`, is counted by the engine step that wrote it and the reason its run gave: the doctor reads the engine's comments where each stopped, every such ticket or pull request (in batched queries, one read each for what a batch did not answer whole), and only when such stops reach three tickets; a stop's evidence must follow the previous move on the same ticket. The doctor reads 48 extra hours of Unstick history to find those moves and excludes any evidence older than that history; the heading scripts/work.py puts over the run's words names the step, such as `cannot_as_asked`, `other_repo` or `ended_without_pr`, and those words the reason, such as `needs_split`, `needs_file`, `waits_on_question` or a machine's need like `machine_network`; a stop whose comments could not be read, were not read or show no step or no reason is counted under `unknown`, a group of its own; control#6204: on 2026-12-18 one ticket counted 133 such stops from different steps together; a stop whose question was declined, `declined`, stays one pattern for every such ticket, never split below the threshold, but the doctor reads the same engine comments for each, and its ticket lists every decline with the step its run stopped at, the reason the run gave and the decline as VECTOR recorded it on its Unstick line, `close` when VECTOR's answer closed it (`close_answered`), else VECTOR's move and its why; what is not recorded is written "not recorded", and the causes (step, run's reason, decline and VECTOR's recorded reason, two reasons that differ being two causes) are ranked so that no one fix is claimed for declines of different causes; a group with any part not recorded is listed apart as unresolved evidence, never as a cause they share, and such a ticket never says "One fix answers them all"; control#7024: on 2026-12-27 "4 tickets had its question declined" asked for the one step they all stopped on, which the evidence did not show); a stop that used up its reviews, `review_cap`, also stays one pattern for every such ticket, and its ticket lists every one with the headings of the reviewer's findings the Reviews ledger recorded for it in the window up to its stop, groups them by the findings repeated across two of them or more (most tickets first), and lists apart, in no group, a ticket whose findings no other of them has (unrelated) and one with none recorded; it never says "One fix answers them all", its one corrective action starts from the finding most of them repeat, and the review cap itself is never its fix (control#7158: on 2026-12-27 "5 tickets used up its reviews" said "One fix answers them all" from the shared outcome alone), or at least three distinct owner-authored revert pull requests merged into default branches. It files one engine ticket per stop or revert pattern per day on VECTOR's lane. A ticket for tickets held before a start by one step is decision-ready, never a menu of fixes (control#6943: on 2026-12-24 "45 tickets could not pass as written" offered three fixes and chose none, so the readiness check rightly held it): it lists every held ticket, says where each one's hold reason is recorded (for `readiness_hold`, the readiness check's Split ledger line and its question; else the words the tick held it with), and asks for a ranked breakdown by cause with example tickets and one corrective action for the top cause, citing the reasons it rests on and never loosening the check; its Done when is that breakdown and action in the pull request, with a test. Every other friction ticket is decision-ready the same way (control#7147, from control#7093): a repeated review finding, stops at one engine step, stops with no readable step, declined questions, owner reverts and any other stop each list every ticket (or pull request) and where its evidence is recorded, and ask, in numbered steps, for a ranked breakdown by cause with example tickets and one corrective action for the top cause, citing that evidence and never loosening a check. The action is the one the evidence points at, never a choice left to the reader: for stops at a step, the reason their runs gave picks it (`needs_split` and `waits_on_question`: what wrote the tickets; `needs_file`: the planner's pre-flight; a machine's need: where such tickets start; no reason: the step writes one); for stops with no step, why none shows, by ticket (comments read with no heading: the step writes its heading; a read that failed or never ran: the doctor's read, with no heading claimed missing; `agentlib/friction.py` `with_evidence` records which); a decline ticket reads every decline and asks one action for its top cause, keeping unresolved declines apart with no action asked for them; when no cause is recorded it ranks what the evidence lacks (a missing step told apart by why, as for stops, and a decline line with no why told apart from one whose why comes with a move the pass does not name, which asks for the pass to learn that move) and asks one action for the top gap; none ends in "or file it as a builder's ticket", and none is done when the pass "stops finding this pattern for a week", which no run can check. The same review finding on several tickets is a count: it stays on the doctor's page ([tickets.md](tickets.md#things-that-are-not-tickets)). | Review headings, Unstick classes, the Waits ledger's rules (read only when a held class has three tickets), the engine's comments where a stop on a question stopped (step and reason only, never the run's words; read only when such stops reach three tickets), and for a declined question the move and the why (cut to 300 characters) of VECTOR's Unstick line, and pull request references and merge times. Revert detection looks for titles beginning with `Revert ` from human authors with GitHub's `OWNER` association, among the 100 most recently updated closed pull requests per repository. |
| `skill_use` | skills that earn their place (`agentlib/skilluse.py`): each work run notes which skill and knowledge files its writer read with its Read tool, and the finish job writes them on the Runs ledger (`agent-skills` lines). Over the last 30 days, each skill on the default branches has its reads and how many of those runs passed their first review; once the skills lines go back the whole 30 days, the files no writer read are proposed for deletion, one ticket for the set on VECTOR's lane, filed again only when the set changes. A file read through a shell command is not seen | the files' repositories and paths, and the counts |
| `house_rules` | the house rules, one at a time (decision 20261203-015424, `agentlib/houserules.py`): each rule in prompts/house-rules.md has a stable id (an anchor on its bullet) and a comment line naming its area (`all` jobs or `code`) and the finding headings it covers (`*`: any heading that starts so). Over the last 30 days of the Reviews ledger: how many findings cite each rule (a heading it covers, or `house rule <id>` in the finding) and on how many tickets, and how many first reviews passed. One ticket on VECTOR's lane for the rules no finding cited (trim or merge), one for the rules cited 10 times or more (strengthen, or turn into a check); each filed again only when its set changes. The ids and comments never reach a prompt | the rules' ids and titles, and the counts |
| `skill_blocks` | ghost-written skills spreading a bad block : every skill or knowledge file on each repository's default branch (a `SKILL.md` anywhere, or a file under a `skills/`, `.skills/` or `knowledge/` folder; at most 40 a repository) is cut into blocks, paragraphs and fenced code, with whitespace made single so a re-wrapped copy is the same block. A block that pipes a download into a shell, decodes base64 to run it, reads SSH, cloud or token files, sends data out with curl or wget, reads the environment's secrets to send them, or tells the reader to ignore its instructions is suspicious (`agentlib/skillscan.py`, code only). The same suspicious block in two or more files is a planted skill's mark: one ticket per block in this repository, in the coordinator's lane (a security matter, never a ghost's to start alone), filed again only when it spreads to more files. One call per repository while its default branch has not moved; then its tree, and only the files whose content changed, at most 20 a run (kept in the doctor's state) | the block's first 100 characters with marks removed, what it does, and every file that carries it |
| `unproven_main` | a commit on a repository's default branch, 30 minutes to 24 hours after it landed, with no green required checks (the doctor's schedule, `required_checks`; a repository it does not name needs some check to have succeeded and none to have failed): **urgent**, on the coordinator's lane, one ticket a repository. A commit is proven by its own checks, by those of the head its pull request was merged at (a gate's squash), by the merge queue's test of the very same tree (its pull request's `merge-queue/<base>/pr-<N>` runs), or by landing in the same batch as one so proven. Queued, missing, skipped or cancelled proves nothing. It goes by itself once the commit's own checks end green; proven commits are kept in the doctor's state with when each landed, while they are within those 24 hours, and not read again; one past them goes even while a repository can't be read (control#6962) (2026-12-17: the lab lane landed three commits with every check queued, [merge-queue.md](merge-queue.md#the-lab-forges-lane)) | each commit, how long it has been there and what is missing |
| `no_checks` | an open pull request whose head commit has no workflow run, no check and no status 10 minutes or more after it was pushed (up to 48 hours), in a repository whose pull requests got a workflow run in the last 14 days: GitHub missed the push (three pull requests sat for hours in the Actions outage of 2026-12-02). Action `rerun`: the pull request is closed and reopened at once, which GitHub's `reopened` event starts its workflows on, with one note on it; at most 3 a pass, once per commit (kept in the doctor's state). Never a pull request from a fork, one with auto-merge on (closing would turn it off), or while GitHub's status page reports an outage ([how-it-works.md](how-it-works.md#when-github-itself-is-down)); a commit still without checks after its one re-start is reported for a person | the pull request, its head commit and how many minutes ago it was pushed |
| `lane_needs` | the agents' reasons for stopping without a pull request in the last 48 hours (GitHub's search, at most 20 issues) that name their machine ([how-it-works.md](how-it-works.md#what-a-ticket-needs-of-its-lane)): network refused (GitHub's release downloads apart), a missing tool, a GPU or a device. One ticket per need in the lab's repository (and for a missing tool, one per program the stop names, `lane_needs:tool:<program>`, from `envfit.stop_tool`), with the stopped tickets and the agents' own words as evidence, and what to change; the planner holds those tickets off the shell meanwhile. Out of memory is not here: the next start goes one sandbox size up, and `sandbox` reports memory | the stop comments only; nothing of the lab |
| `github_cost` | what GitHub cost us this ISO week (UTC, Monday 00:00 to now), four figures, each with its source ("What GitHub costs us" below): hours GitHub's Actions, API or Issues were down or degraded while our work waited, runs repeated or lost to list lag, Plans yielded for the API allowance, and starts delayed by polling | one report-only line a week (`github_cost:<week>`, its summary rewritten every run in this repository's issue), each figure's source in its evidence; past 4 hours in the week, one ticket in this repository for the coordinator (`github_cost:<week>:over`, once a week) |
| `github_spend` | who spent each of GitHub's hourly allowances in the last hour: the `GitHub spend` ledger's lines of it, one per run of the tick, the scheduled jobs, the work and the review runs, each with its jobs' counts ("GitHub spend by consumer" below). 2026-12-14: eight scheduled jobs failed on the App installation's rate limit while the tick and the work runs spent the same hour, and only the tick's Plan step was written down | one report-only line, rewritten every run: per allowance (by the limit GitHub named), the calls counted against it, its share, how many runs, the calls answered 304, and the largest spenders by workflow and job (a scheduled run's by its schedule, `schedule shift-doctor/prepare`). Action `none` |
| `spend` | a business's acts against its founders' budgets ([tools.md](tools.md)): a connection at 80% or more of its budget for the period, acts refused for the budget (or a hold) in the last 24 hours, an act held because the cost the product reported passed what was reserved or estimated, a call sent with no answer to trust (counted at what was reserved), and a broker with no spend ledger. Reports only (action `none`): a budget is the founders' to change, never a check's. Each once per period and problem | the broker's `spend` block in the observe answer (for a business with acts): per connection the period, budget, spent, share, counts and held acts. Never what was made or with what words |
| `ci_gap` | a repository whose workflow runs on a push to its default branch but not on a pull request into it (`pull_request`, `pull_request_target` or `merge_group`): a change can merge while that check would have failed, and the break is found on the default branch. Read from each repository's `.github/workflows/*.yml` on its default branch (`on:` in every form GitHub takes, branch and tag filters with `!` patterns; a push filtered to tags only, or to other branches, is not one). A workflow whose every job only publishes or deploys (`PUBLISH_WORDS` in its id or name, and no word that builds or tests: "Build, sign and publish" builds) is listed but alone makes no finding; so is one that carries a whole-line comment `# after-merge-only: <why>`, for a check that has nothing to look at before the merge (the lab repository's `lab-running` and `lab-verify` read what the lab runs once master moved). One decision-ready ticket per repository ([ticket-style.md](ticket-style.md)), kind `ci-fix`, in the coordinator's lane (triage decides it from the kind, like any proposal: `for:coordinator`). Its fingerprint is the set of workflow files, so it is filed once, and again only when that set changes; declined, it stays declined | per workflow file: its link, "runs on a push to `main` (filtered by paths), not on pull requests", and each job's id and name, `[publishes]` on those that only publish. The files are read again only when a repository's `.github/workflows` tree changed (its hash is kept in the doctor's state): one call per repository an hour |
| `shell_tools` | a tool the repositories' CI sets up or calls that the ghosts' shell lacks (since 2026-12-12; the throughput analysis counted 96 attempts in a week that stopped on a tool the shell did not have). Each repository's "tools needed" list is read from its own workflow files with `ci_gap`'s files (`agentlib/repotools.py`): its setup actions (`subosito/flutter-action` is flutter and dart, `android-actions/setup-android` is sdkmanager, `dtolnay/rust-toolchain` is cargo and rustc, `azure/setup-helm` is helm, and so on) and the known programs its `run:` scripts start (helm, promtool, kubeconform, shellcheck, actionlint, yamllint, flutter, cargo, go, uv, pnpm). Deploy and publish steps (docker, gcloud) are not listed. The shell's list is the lab repository's `images/agent-shell/tools.json` (amd64), the same file the image's build checks itself against. `pnpm` and `yarn` count as had through corepack, and `npm` through node. One ticket per missing tool in the lab's repository, fingerprinted by the tool, so it is filed once and closes itself when the list has it. When the shell's list cannot be read, the check proves nothing that run (`DATA_CHECKS`) | per repository, the workflow file and the step that needs the tool; no extra call per repository (the workflow files are read only when their tree changes), plus one read of `tools.json` an hour |
| `silent_schedules` | a scheduled job that stopped without saying so. (A job held on the lab forge isn't one, [schedules.md](schedules.md#held-on-the-lab-forge); those held for more than 10 days are one finding and one ticket, from when the doctor first saw them held.) A security job also has its last scan watched: "No security scan since DATE" when one has not come 18 hours after its time, and a ticket when it is more than three days late. For one held on the forge its digests are read at GitHub. Green runs of the last day that worked without some of the ledgers, as their digests say, are one finding for all jobs, and one ticket from three runs on. What the newest scan did not look at is a finding as well, by name: one ticket for files too large, too slow or too heavy to read whole and for tools that did not work, a line without a ticket for files a tool can't parse ([security-ghost.md](security-ghost.md#files-not-read)). On the lab forge a run is a chain of runs, read from the account broker's `/v1/chain/show` (scripts/agentlib/chainreads.py; the route `chain_show`, for `schedule.yml` there). A chain has no link, so a finding names its key. A job's clock starts with the doctor's first look on the forge, since its runs at GitHub are in no list there. Chains that can't be read are a problem in the report, and close nothing. What counts is a digest whose run's scanners looked (`<!-- agent-schedule-scanned -->`), never one that says they did not. From `schedules/` and this repository's runs of `schedule.yml` (15 days) and digests: an enabled schedule with no run for more than twice its longest interval (`schedules.interval_hours`: 1 h hourly, 24 h daily, 72 h weekdays, 168 h weekly), or no digest for as long (a doctor: twice a day, see "Where findings go"; a wrap-up files only for a new call and is not asked); its newest run concluded `success` but filed no digest, or filed a "(failed)" one (the workflow green while its job failed: the 42-hour loop's shape), unless the newest digest names that run as "checked, nothing new" (a `skip_unchanged` job, [schedules.md](schedules.md#free-when-nothing-moved)), whose no-digest limit is also at least twice its `quiet_hours`; a job with several times a day counts its longest wait between two slots as its interval; an hourly job that went quiet for more than two hours in the last day and came back (info, reported once). A schedule with no run and no digest at all is judged only twice its interval after the doctor first saw it. And this repository's own cron workflows (`tick.yml`, `heartbeat.yml`): switched off by GitHub for inactivity (action `rearm`: switched back on), switched off by a person (reported, never switched on), or not fired for twice their cron interval plus 30 minutes (a ticket) | the schedule, its `when`, its newest run and digest with links and ages; the workflow, its state, its newest run. A ticket in this repository, in the coordinator's lane. What a per-schedule finding does not say is why the tick did not start the job: the tick's plan (`schedules`) has that line |
| `failing_schedules` | a scheduled job whose newest 3 finished runs of `schedule.yml` all failed (from the same runs as `silent_schedules`); for at most 6 such jobs a run, its newest failed run's jobs and their annotations (`failing_causes`). A run that GitHub stopped at a job's time limit counts as failed, though GitHub calls it cancelled (`note_cut`: `experiments` was stopped so five times in a row on 2026-12-26 and 27, unheard); a cancelled run that never started, or that a person ended, is passed over. The system runs a failed job once more by itself; after that the Command Center says "Keeps failing: the shift doctor finds the cause and files the fix", and until 2026-12-16 no check did: `model-costs` failed 8 runs in a row ("Argument list too long": 600 KiB of quality scores in one environment variable) and `agent-summary` 11 (the run's token limit, counting cache reads whole) | the job, how many runs in a row, the failed job and step, its error lines and the run. `block`: a ticket on the coordinator's lane, fingerprinted by the job and its error with the numbers taken out, so a new cause files again A run that **ran and could not file** all it found (its job "Not everything was filed" ran, or its filing job failed, and not because the model didn't answer) is a ticket after the first one: on 2026-12-23 the nightly security scan's requests were too long for one issue, and three nights would have passed. On the lab forge every failure of a run goes to the step that files, so a failed chain is always of this kind: a ticket after the first, with the chain's own reason. `run_chain` names that chain too. |
| `tick_gaps` | a gap of more than 15 minutes between two starts of this repository's tick runs in the last 24 hours (ticket 1209: on 2026-12-03 a beat hit a rate limit starting the next one, the chain ended, and for three hours only events started ticks until a person started the heartbeat). From this repository's runs of `tick.yml` and `heartbeat.yml` created in the last 24 hours. Who started the ticks again (`restarted_by`) is read from the newest heartbeat run created in the gap, which started the tick that ended it: `person` (a person dispatched it), `keeper` (an App's bot dispatched it: the tick keeper in the account broker), `schedule` (heartbeat.yml's hourly cron) or `chain` (a beat of the heartbeat); with no heartbeat run in the gap, from the tick run itself: `tick_schedule` (tick.yml's own cron), `event` (a review or work run that ended, `scripts/wake_tick.py`) or `person`. A gap still open when the doctor collected is reported as open. Report only (one line per gap, `tick_gaps:<start>`); a gap a person or nobody ended is `slow`, one a keeper, a schedule, a beat or an event ended is `info` | each gap's start, end and length in minutes, who started the ticks again (and their login), and a link to the run that did |
| `heartbeat_failing` | the heartbeat chain failing: 2 or more of `heartbeat.yml`'s newest finished runs failed in a row (cancelled ones, a restart behind a live chain, neither break nor make a streak), or no tick run completed successfully in the last 30 minutes (2026-12-10: from 17:02Z every beat the tick keeper restarted was refused, no tick ran for five hours, and on 12-08 and 12-09 the same refusal failed 65 beats; `tick_gaps` reported gaps only). From the same runs as `tick_gaps`, with each run's status and conclusion, and for the newest finished beat that failed, its failed job, step and error line (its check run's first failure annotation that is not the runner's "Process completed with exit code"). The restart is the tick keeper's (docs/events.md, "Failing beats"): it starts the heartbeat again when no tick has started for 15 minutes and sends the failing step as a must-see line. A doctor that runs while ticks run from events or the hourly schedule files the ticket. `block`, files a ticket in the control repository (lane `coordinator`, kind `ops`), one per outage (`heartbeat_failing:<the streak's first failed run>`) | how many beats failed in a row and since when, minutes since the last completed tick, the failing job and step, its error line, and a link to the newest failed beat |
| `planner_stopped` | whether this company's planner still runs: when the planner (`tick.yml`) last finished a cycle and when its wake-up job (`heartbeat.yml`) last succeeded, against the company's own limit, business.yml `limits.planner_stopped_cycles` (3 unless it says; 2 to 24) missed cycles of `limits.tick_minutes`. Every run says both times in one `info` line (`planner_stopped:status`: "The planner runs", or "The planner is paused" when the kill switch is off or a person switched `tick.yml` off; the wake-up job alone switched off leaves the planner judged). When either is older than the limit: one `block` finding, `planner_stopped:stopped`, that names which of the two stopped (the planner, its wake-up job, or both) and each one's last error line; it clears when the planner runs again. Report only here: the planner watch (below, "When the planner stops") runs the same check without the planner and files and closes the stop's one ticket. From the same runs as `tick_gaps`, the two workflows' states, and each one's newest failed run | for each part: when it last did its work and how long ago, its newest run, and its newest failed run's job, step and error line (or that none failed in the runs read, or that GitHub never started it); the limit and where it is set |
| `cards_read` | a card the card keeper read six times or more in seven days with no outcome ([lead.md](lead.md#keeping-the-cards-true)): two readings that differ twice are decided by the lead's best model, or the card rests a week, so this means that rule failed. 15 to 22 December 2026: one card was read 47 times and nothing said so. One ticket a day on the coordinator's lane while it holds | each card, how often it was read, since when, and what the last reading said |
| `cards_sweep` | the tick's status feed left cards out that it names nowhere else: proposals past the 30 `proposed` lists that `proposed_refs` does not name, or needs-person, working or waiting cards `fit_file` cut, so the session store's `keeper.carried` is never complete and no card whose ticket left the feed goes ([sessions.md](sessions.md#gone-from-the-feed)). 2026-12-14: 88 of the 96 cards on the lead's lane were tickets closed days before, each reading "Lead · Sam is sorting this out". Silent when the issue left `proposed_refs` out for length (`mirror_only`: the mirror has it). It speaks too when the feed names more than 80% of the 30,000 cards one tick's list holds, and when the feed's file had no room for every open proposal (`omitted.proposed_more`: those cards hear nothing). One ticket a day on the coordinator's lane while it holds | what the feed left out, how many proposals it listed and how many tickets `proposed_refs` names, or how many cards it names in all |
| `status_stale` | the tick's status feed gone stale: the newest feed a tick kept is more than 45 minutes old, or none can be read, while 2 or more tick runs finished successfully after it (2026-12-14: from 15:16Z "Update the Status issue" warned `KeyError: 'repo'` or `RateLimited` on every tick, the step is a warning by design, so every tick stayed green while the Command Center and `flow` showed cards hours old, 13 of them "Workflow status unavailable"). From the feed's `generated_at` and the same tick runs as `tick_gaps`. Also `slow`, when the feed is fresh but the Status issue (a summary, rewritten at least once an hour) has not moved for two hours: GitHub does not take it. `block`, files a ticket in the control repository (lane `coordinator`, kind `ops`), one per stale spell (`status_stale:<the feed's time>`) | the feed's time and age, how many ticks passed since, and a link to the newest, whose step's warning says why |
| `cards_waiting_on_nobody` | the cards of the tick's status feed (Needs you and Waiting) that wait on nobody: their `held` says `who: nobody`, or, where the card has none, `agentlib/held.py` classes their kind and reason so (a wait in a class no one has: a scout's experiment, an approved draft, a kind the engine has no class for). When the doctor first saw each so is kept in its issue (`cards_seen`, forgotten once the card has an owner again). ticket 911: a card that waits on no one is a question nobody will answer. VECTOR is offered such a ticket once it has waited unchanged for `unstick.age_hours` ([lead.md](lead.md), "Moving stopped work on"; [sessions.md](sessions.md#the-question-a-card-asks)), so one still here after an hour is one the tick has no class for, or VECTOR has not reached. Report only (`slow`): one finding, `cards_waiting_on_nobody`, that counts them and names each; `info` when the Status issue could not be read | how many waited on nobody for more than an hour, each by name with its title, class, words and hours |
| `held_too_long` | every card of the tick's status feed that waits (Needs you, Waiting, Working), classed as `agentlib/held.py` does, held in one class longer than that class's timeout in the state table (`agentlib/statetable.py`; [how-it-works.md](how-it-works.md#every-state-has-an-owner-and-a-timeout)). When the doctor first saw each card in its class is kept in its issue (`held_seen`; a new class starts the clock again, a card gone from the feed is forgotten). The audit of 2026-12-09: tickets sat parked, split, too large or on a question for six to seven days and nothing moved them. One ticket on the coordinator's lane, fingerprinted by the set of cards, so a new overdue card files again and the same ones do not; `info` when the Status issue could not be read | each overdue card with its title, class, hours, owner, timeout and what its timeout says happens next |
| `clock_ahead` | the note on the newest finished run of `clock-ahead.yml`, which runs every suite with the clock 30 days ahead once a week ([clock-ahead.md](clock-ahead.md)): the tests that fail only there, for a fixed date in them. On 2026-12-17 the mail store's tests expired and main was red | each test and its suite, and the run. A ticket on the coordinator's lane, fingerprinted by the set of tests |
| `tick_duration` | the control repository's tick runs of the last day (the same read as `tick_gaps`), and whether the newest successful one left its answers for the next (its `plan-kept` artifact, one call) | the median wall time (created to finished: the wait behind the tick before, then the run) of the last 6 successful ticks, past 20 minutes or 1.4 times the median of the window's first 6; whether the newest tick kept its answers. 2026-12-16: from 04:15 UTC no tick kept them (the ledgers' comment pages filled the 48 MB file and only runs were shed), each Plan asked about 100 more runs, and ticks went from 18 to 30 minutes, all "success". One ticket a day on the coordinator's lane |
| `updates_refused` | the note of the newest tick that told the trackers, and of one at least six hours older (`scripts/tickets_tick.py`): the comments and moves the account broker refused in both, by the first word of their key and its reason. Such a one never arrives. On 2026-12-26 two kinds had been refused every round since they were built, and only the job's log said it | each key, its item, the broker's reason and both runs. A ticket on the coordinator's lane, one for each set of kinds |
| `github_documents` | every document we keep on GitHub, against what it may hold: each state issue's body (65,536 characters, what GitHub names) and comments (2,500), and the tick's status feed (4,000,000 bytes, and 1,572,864 for the lab's copy, past which its lists are cut; with its three largest parts). From 80%, one ticket per document while it holds (lane `lead`, kind `ops`; `block` once it is over). A ledger goes on in a new issue by itself at 2,400 lines, so a nearly full one is a line of the report, and a ticket only when it went past that and no new one was made. The listing is one this run reads anyway. 2026-12-17: the Status issue was 70,079 characters and this doctor's own 106,122, and nothing had said so. Also the Status issue against its own limit (`feed.STATUS_BODY_LIMIT`, 16,000): when the summary of the tick's newest feed passes it even with one card a list, so its text is cut at a line's end (`feed.status_fit`), one ticket while it holds (`github_documents:status_summary`, `slow`, lane `lead`, kind `ops`; control#4693) | its size, its limit, and how much it grows a day (for the Status issue's cut: the length with one card a list, how many of its lines and which whole sections the cut left out): from one size a day of every document over half full, kept 8 days in the doctor's state (`doc_sizes`); for a ledger, its lines over the days since its first issue |
| `lists_cut` | the tick's status feed's `cuts`: lists that Plan or the feed cut with work left out (`scripts/agentlib/whole.py`, which also says "Cut <what>: N of M." in the run's log). One ticket names them all (`slow`, on the coordinator's lane) and closes once nothing is cut. A cut in another job (the session tick, Act) is in that run's log only. On 2026-12-24 eight such lists were found, cut without a word | each list with how many went on and how many there were |
| `missing_blockers` | the tick's status feed's `missing_blockers`: tickets a `ticket <REF> done` line named that no longer exist in the tracker (the broker's whole list has no such number), whose waits the tick let go (planner `tracker_missing`) | the deleted tickets. A ticket on the coordinator's lane, fingerprinted by the set: check that what waited on each does not still need it |
| `early_deaths` | the control repository's failed `work.yml` runs of the last 24 hours (the newest 40): those whose prepare job failed, with the error line it printed. The same error (its numbers, hashes and ticket names left out) 3 times in a day, on any tickets, is one urgent finding: no model ran, so it is the engine's fault. On 2026-12-18 22 runs on 10 tickets died one way in 13 hours and nothing said so | the error, the tickets and up to ten runs. One ticket per error on the coordinator's lane |
| `same_error` | the control repository's own runs (started by a dispatch or a clock, never a pull request's checks) that failed in the last 3 hours, the newest 40, each with the last error line its failed jobs printed. The same line (its numbers, hashes and ticket names left out) in 5 of them or more, in any workflows and on any pull requests, is one urgent finding. On 2026-12-23 every review failed on one line for 19 hours, 47 runs, and nothing said so | the error, the workflows and up to ten runs. One ticket per error on the coordinator's lane |
| `answers_unmoved` | the tick's status feed's `answers_unmoved`: a run parked on a question ([how-it-works.md](how-it-works.md#a-parked-run)) whose question was answered, and no attempt that counts started since: none at all, each died before its model did, its start label is off, or its ticket was closed before the answer. Over 1 hour is urgent. On 2026-12-17 one stood 17 hours (lab-infra#1447) | each ticket with its question, when it was answered and why it has not moved. A ticket on the coordinator's lane, fingerprinted by the set of tickets |
| `orders_unheard` | the orders to close its own tickets that this doctor wrote ("An order is not a closed ticket", below) against the tickets the tick's plan still lists as open (`open_findings`): how many each run wrote and how many were carried out. On 2026-12-24, 53 of 499 had been lost without a word | each run whose numbers differ, and each ticket still open; it is ordered again by itself. Once a second order was lost too, a ticket on the coordinator's lane, for then the way from the doctor to the tracker is broken |
| `owner_answers` | the tick's status feed's `owner_answers`: items a founder answered, not started, with nothing written on them since. The broker reads the comments of the items on the owner's and the coordinator's lanes (40 a tick, each again only once it changed). Over 2 hours is urgent. On 2026-12-17 there were 17, answered on 15 December: a choice no ghost may act on was read as `other`, which only posted the words | each item with when it was answered and its lane. A ticket on the coordinator's lane, fingerprinted by the set of items |
| `tracker_lanes` | the tick's status feed's `tracker_lanes`: the tracker's open items on each triage lane and the ones unchanged the longest. Each held to its lane's timeout in the state table (`agentlib/statetable.py` LANES: `for:lead` a day, `queued` a day, `for:coordinator` and `needs-owner` three days). On the lead's lane it counts from when the doctor first saw an item there, kept from run to run (`lead_lane_seen`), because any edit restarts an item's own clock. `held_too_long` holds only GitHub cards; until 2026-12-16 nothing held the tracker's own items, and 55 sat on the lead's lane for up to 21 days while its triage listed only ghosts' fresh proposals | each overdue item with its lane, hours unchanged, the lane's owner, timeout and what happens next, and each lane's count. A ticket on the coordinator's lane, fingerprinted by the set of items |
| `untold_tickets` | tickets on the lab forge that were labelled or changed while the broker was away (the planner's wait `not-told`). Forgejo sends each event once and never again, so nobody knows how such a text read, and none of them is started. The tick and VECTOR read each again ([lead.md](lead.md#moving-stopped-work-on)); one VECTOR has counts here after six hours. One ticket on the coordinator's lane for all that are left to a person, the same one while any is left: someone who may start a ticket reads it, then takes the ready label off and puts it on again | each ticket with its title |
| `idle_ghost` | the tick's status feed's `idle_ghosts` (`agentlib/idleghost.py`): tracker items that still name a ghost while no run, no open GitHub copy and no open pull request is on them. The lead passes over what a named ghost has, so they never start: on 2026-12-22 there were 383 and nothing said so. More than a day since anything ran is a finding, but for one that may be someone's ask and waits for what replaced it ([lead.md](lead.md#a-ghost-that-let-go)) | how many, and the 20 idle the longest, each with its ghost, its days and its closed copy. One ticket until none is left; it says whether the tick takes the ghost off here (`groom.free_idle`). A second one, the same day, when items are on accounts the ghost register does not know: which accounts, and how many items each |
| `builder_lane` | every card of the tick's status feed on the builder lane (its class a builder's in `agentlib/held.py`: `for-builder`, `needs-lane`) that the doctor has seen there for more than a day. The lead's building pass asks the session store for a builder for each such card within minutes, and the builder host starts it ([lead.md](lead.md#starting-builders), [sessions.md](sessions.md#vectors-builders)); one still there a day later means the pass, the host or the builder is not moving it. The doctor reads no store, so a builder working on a card for over a day shows here too. One ticket on the coordinator's lane, fingerprinted by the set of cards | each card with its title, class and hours, and where to look: the lead's `building` log lines and `GET /v1/t/<company>/builders?card=` |
| `lost_runs` | the Runs ledger's starts and hand-overs of the last 24 hours that no `work <repo>#<issue>` run of the control repository followed within 30 minutes (a start a cancel line took back is not lost; a start older than the oldest run read is not judged). A label left on after its run ended is not one: the status feed says `Workflow finished · awaiting next plan` for that | one ticket a day in the control repository, listing up to 12 such starts with the tick run that wrote each, and what to look at (the Act step's dispatch answer) |
| `work_flowing` | the health numbers from the tick's status feed (`agentlib/doctor.py` `work_flowing`): started an hour and ghost merges a day over 7 days, starts per merge, the ready set and what held it, and the backlog of each hop (proposed, the lead's lane, waiting, needs a person, working, and the middle: review, merge, pin, roll-out, publish, check). One ticket on the coordinator's lane each, at most once an ISO week while it holds, when merges fall under `FLOW_MERGED_PER_DAY_MIN` (5 a day), a merge costs more than `FLOW_STARTS_PER_MERGE_MAX` (8) starts, more than `FLOW_PROPOSED_MAX` (150; raised from 100 by the lead on 2026-12-23) proposals (only those waiting for a ready label, `issue:proposal`: a split parent waiting on its parts is held to the split's timeout instead, and has not counted here since 2026-12-27, control#6953) or `FLOW_NEEDS_PERSON_MAX` (10) stuck and blocked tickets wait, or 20 or more tickets were worked on in 7 days and none reached live. Ready tickets that do not start at all are the tick's own alarm | the numbers in one line, and which line each crossed |
| `shipping_stuck` | changes that are done but not live, from the tick's status feed (`flow` `middle`, each with `since`): approved and not merged, or merged and waiting at the lab pin, the roll-out or its Done-when check, for more than `SHIPPING_STUCK_HOURS` (12); or merged and waiting at the publish for more than `SHIPPING_STUCK_PUBLISH_HOURS` (24, Saturdays and Sundays in UTC not counted: releases run on weekdays). One ticket a step on the lead's lane, at most once an ISO week while it holds, naming the changes, what each waits for and the causes seen before (2026-12-16: `lab_charts` paths no image build follows, a values file several sources pin, a `lab/verify` the lab stopped looking at, a flaky check on the merge commit; 2026-12-21: approved changes left for a person to merge, a release nobody cut). A tick asks where a few merged changes stand, in turn, so after the merge step the list is those the newest tick asked about. **And the lab's pin pull request** (branch `lab-follows-main`, [lab-pins.md](lab-pins.md)) open for `PIN_PULL_MINUTES` (60) or more: nothing merged since it opened reaches the lab, so it is one ticket a pull request on the lead's lane, with how `validate` ended for each of its heads and where to look for each cause. On 2026-12-22 lab-infra#1811 was open over two hours while the bot's own pushes cancelled its checks 13 times; the 12 hours above would have said so the next morning, and `pins` an image at a time, after two hours, with the wrong remedy (a pin by hand) | each change, since when, how long it has waited and for what |
| `yield_day` | how many starts one merge cost over the last 24 hours and 7 days, and why the rest were thrown away (`agentlib/yieldwatch.py`, the yield audit of 2026-12-14): starts (the Runs ledger's, less cancelled and refunded ones), merges (its `merged` lines), rejections by cause as the status feed counts them (gate, second, tests, stand-ins, an approval with a risk above low), every send-back by cause (`agentlib/refusals.py`) and how each run ended (its handoff note). A report-only line every run; one ticket on the coordinator's lane a day when the day's starts per merge is over `FLOW_STARTS_PER_MERGE_MAX` (8), or `YIELD_MIN_STARTS` (10) starts made no merge | the day's and the week's numbers, including distinct tickets merged after a bot-recorded review-cap requeue, and the top causes. Requeue evidence comes from the current and previous months of the Reviews ledger. |
| `writers_silent` | a writer model or plan that worked every day went almost silent while work waited for it (`agentlib/writersilence.py`). One table lists every writer: the lab's model, each Claude account seen, the ChatGPT plan, and Gemini (reviews only, never writes). From the Runs ledger's starts, the Accounts ledger's spent lines (runs that reached the model and their tokens) and the handoff notes, by 24-hour window: a writer that did real work on each of the last 3 days (`WRITER_WORK_TOKENS`, 1M tokens, or `WRITER_WORK_RUNS`, 3 runs that reached the model) and under `WRITER_SILENT_SHARE` (10%) of the least of them in the last 24 hours (tokens, or runs when a day reported none), while it was given starts or cards of the status feed wait with it as their last start's writer. Quiet for a writer idle because nothing waits for it, and for one resting at its plan's limit until a known reset (the tick's `gpt_until` for the ChatGPT plan, a Claude account the broker holds; replayed on 23 and 24 December, it rang for the ChatGPT plan's first day at its limit before this). On 2026-12-20 the lab's model fell from 77-91M tokens a day to 0-4M for three days, unseen: 28 of its 30 starts ended before the model on control#4190 and #4370 (`file_not_open`) | the writer and the day. One ticket on the coordinator's lane naming the model, the drop day by day, how its last day's runs ended (in `yield_day`'s words, `file_not_open` among them) and the tickets started on it more than once; a report-only line every run with each writer's days. |
| `gated_waiting` | a change that is green and approved has waited over an hour for a person to merge it (it touches a path only a person may merge; [how-it-works.md](how-it-works.md#work-that-stalls)), and it is not in the merge queue. Names each, the longest first | no ticket: each is already on the coordinator's lane as "Merge it: ..." since the tick it was ready, or in the owner's question when only they may land it |
| `queued_again` | the same commit of an open pull request was put in the merge queue more than twice ([how-it-works.md](how-it-works.md#the-merge-queue)): the engine queues a head once, and once more only when the default branch failed the same tests or a check never ran. From the queue's records on the pull requests touched in the last day, in the repositories the queue serves | no ticket: it names each, how often, and why the queue last took it out |
| `stalled_pulls` | an open pull request in the company's repositories that stopped moving: GitHub says it conflicts with its base (`mergeable: false`), or it has had no check run, status or workflow run for its head for over 30 minutes (from `no_checks`' own read), or nothing at all has changed on it for 5 days (`IDLE_PULL_DAYS`; idle, from the open lists already read, with no call of its own; ticket 153: on 2026-11-30 a dozen pull requests across six repositories sat for days with nobody deciding them). 2026-12-03: such pull requests were rebased by hand all night. A ghost's (an agent branch of the same repository): its own rebase is a `conflict` round of the tick's fix path, which now takes a conflicting pull request before it waits on checks (GitHub starts none while it conflicts), and a missing run goes through `no_checks`' restart; one labelled stuck is the lead's. Anyone else's goes to the shift report for its author. Report only (`slow`), one finding per pull request (`stalled:<repo>#<n>`), and counted in the doctor's summary: "Stalled pull requests: N (G ghosts', O others')". Every open pull request, from one combined query for each 100; what GitHub doesn't know yet is asked again after a moment, and what it still doesn't know is said in the report | the pull request, why (conflicting, no checks for M minutes, no update for D days), how many commits its base is ahead of it, whose it is, and for an idle one what settles it (merge, rebase, or close with a reason) |
| `silent_waits` | a ghost run or a scheduled job whose engine has printed nothing for 15 minutes or more while it still runs (2026-12-03: one behind a prompt nobody could see, one on a test that never ended). From the account broker's `quiet_runs`, which each run's quiet watch fills (`scripts/agentlib/quietwatch.py`: it reads the engine's output, and while the engine is silent past 15 minutes says so every minute on `POST /v1/session/quiet` with the run's session grant, with its last step); a run whose reports stopped (it ended) drops out after 3 minutes. Report only (`slow`, `silent:<run>`) in the control repository; the run's own time limit still ends it | the run, how long it has been silent, its phase and the step it was on (the tool and the first words of its command, scrubbed) |
| `media` | opt-in: only a doctor with `checks: [media]` and `media-read` runs it (the weekly media doctor, never this one). Pictures, clips and diagrams whose sources changed after they were made, from each repository's `media.toml` and `media.lock.json` ([media-keeper.md](media-keeper.md)). Per repository and job, action `pr` for the assets a ghost's shell can remake; the rest are listed, action `none`. Its fingerprint is the set of assets due, so a ticket is filed once while they wait | the asset ids, the manifest at the default branch's tip, and compare links of what changed since each was made |

## The lab model's reads

Two reads no exact rule can make, each one call to the lab's own model (`schedule_local.model`), in the model job, which holds the gateway's key: its own ticket's when the doctor runs on the lab's model (`schedule-local`), else a second `schedule-local` ticket (the same path as a model trial's; never a second one of the same purpose, which the broker refuses), and no GitHub credential (`agentlib/labreads.py`, `schedule.py` `doctor_lab_reads`):

- **Findings in other words**: the headings of the friction pass's window, which the model groups when they name one problem ("Correct the receipt", "Correct the receipt's empty-title claim"). The friction pass then counts a group as one finding under the group's label, and says in how many wordings.
- **Records that contradict each other**: the decision records in force, title and the first 600 characters of each, of which the model names the pairs that cannot both hold. One ticket for the set on VECTOR's lane (`decision_records`), filed again only when the set changes; a person says which holds, and a new record supersedes the other.

The answers go to the file job in the model job's run record, and the file job uses them only as `labreads.checked` lets it: a group only of headings in its own collection, a pair only of ids that are records in force. A failed call, no key, or no lab model is no read, and the checks run as before.

## What GitHub costs us

On 2026-12-02 the owner decided not to move to a forge of our own for now: first the ledgers move into the session store and the event bus is built, then the Forgejo pilot is decided from the numbers. The `github_cost` check is those numbers (`agentlib/ghcost.py`). Each company's doctor counts its own week, the ISO week in UTC from Monday 00:00 to the run, and reads, in its collection (`Collector.github_cost`):

| Figure | Counted as | Source |
| --- | --- | --- |
| Outage | hours GitHub was down or degraded while our work waited: the watched incidents overlapping the week, merged where they overlap; a span counts when a run of this repository created during it waited 5 minutes or more to start or never started (`startup_failure`), or a tick during it left work waiting on checks | githubstatus.com's incident history (`/api/v2/incidents.json`, its last 50 incidents, read in the prepare job where `AGENTS_STATUS_PAGE` is on), the incidents naming Actions, API Requests or Issues (by the title's words for one that names no part); this repository's runs created during each span; the Waits ledger's rows of kind `checks` |
| List lag | runs repeated or lost to GitHub's lagging lists | a once-a-day job's digest filed twice (the same title, label `schedule:<id>`; a job with no `on:` and no more than one run a day, so a hand start counts too); a ledger issue made twice (the same title, label `agent-state`: `runtime.titled_issue` closes the newer one); the items GitHub's REST list hid that the GraphQL fallbacks found (`runtime.labelled_issues` and `state_issues`, counted on the tick's Plan cost line as `lagged`) |
| API allowance | full Plans the tick did not run | the Plan cost ledger's `yielded` lines: `too_soon`, `behind_pace`, `no_allowance` ([how-it-works.md](how-it-works.md#the-pace)) |
| Polling | starts delayed by polling: for each ticket whose start label came this week and that started this week, the label's time to the first full Plan after it, delayed when over 2 minutes. A delay during which a tick yielded for the API allowance (`behind_pace`, `no_allowance`) is split: from the first such tick to the full Plan is held for the allowance (had that tick planned, the start came then), the time before it stays polling | the Runs ledger's first `start` line of the count (its `epoch` is the label's time); the Plan cost ledger's full Plans (`outcome=ok`) and its allowance yields |

The week's total is the outage while work waited plus the polling delays, in hours. The finding's summary is one line ("GitHub cost us 4.4 h in the week of 2026-11-30 (to 12-02 22:20 UTC): ..."), and its evidence says each figure with its source and each outage span with its incidents, how many of our runs waited and how many ticks waited on checks. Its last line names the cause that dominated, ranked on the measured hours before rounding, and says which sources it could not read (with nothing measured and a source unread, the cause is "not known", never "none"): the outage, the starts held for the API allowance, or polling (the rest of the start delays), with the engine change that answers it (the forge decision ticket 733, the ledgers in the store ticket 732, the event bus ticket 727). The week of 2026-12-21 is why: it counted 6.7 h, all as polling, while 99 of 117 Plans yielded with no allowance (control#5367). Past 4 hours, a ticket in this repository for the coordinator (kind `ops`), once a week: the doctor's findings reach a ticket, not the company's must-see channel. The figures, this week's and last week's as its last run left them, are kept in the issue's state (`github_cost`), where two others read them:

- **the retro** puts both weeks' lines among its numbers ([schedules.md](schedules.md#the-retro));
- **the fleet plan Dossier** has a note code fills on every run (`"options": {"fill": "github_cost"}` in `pages/fleet-plan.json`; [pages.md](pages.md#a-jobs-own-page)): both weeks' lines and each figure's source.

What it cannot see yet: the product repositories' runs that waited (only this repository's runs are crossed with an outage), and an incident the status page never posted.

## GitHub spend by consumer

The App installation's allowance (5,000 calls an hour, and more for an organisation with many repositories) is shared by the tick, the scheduled jobs, the work runs and the review runs. Each job printed its own `GitHub calls` line in its own log, and only the tick's Plan step was written down (the Plan cost ledger), so on 2026-12-14, when eight scheduled jobs failed on "API rate limit exceeded for installation", nothing said who had spent the hour. Now each run says it once (`agentlib/ghspend.py`, `scripts/github_spend.py`):

- **Every process** that talks to GitHub adds what it spent to its job's file when it ends (`runtime.report_github_calls`, beside its `GitHub calls` line): per allowance, by the limit GitHub's answers named, the requests that counted and the ones answered 304. The file is under `RUNNER_TEMP`, which the runner empties for each job.
- **Each job that spends** ends with the step `Count this job's GitHub calls` (`github_spend.py output`): its file summed into the job's output `github_spend`, `limit:counted:free` per allowance. Counts only, so a job output may carry it: the schedule's prepare job, the work run's prepare, verify and review jobs, the review run's review job.
- **The run's last job** (the schedule's file job, the work run's finish job, the review run's report job; the tick's job itself) writes one line in the `GitHub spend` ledger, a comment in this repository with the workflow's own token unless `ledger_sources` says otherwise: `<!-- agent-github-spend run=… attempt=… workflow=… schedule=… jobs=prepare/5000:120:3,file/5000:20:0 at=… -->` and the same in words. A run whose jobs counted nothing writes nothing. Its own writing (two or three calls of the workflow's own allowance) is not in its line.
- **The session store** keeps the ledger like every other (`ledgerstore.REGISTRY`, `github_spend`): the session store's run copies its new lines, and the tick's line goes there directly too. No fetch brings it (`ledgerstore.NOT_FETCHED`): about 1,200 lines a day that no Plan and no run reads. Its one reader, the shift doctor's run, fetches its last day: its lines may be in the store alone once `ledger_sources` names it ([sessions.md](sessions.md), "The store as the ledgers' record", slice c).
- **Two Apps of the same limit** are told apart: a step that mints from the scheduled jobs' own App (`scripts/schedule_github.py token`; [schedules.md](schedules.md), "The scheduled jobs' own budget") writes the token's SHA-256 beside the word `schedule` in the job's `agent-github-budgets` file under `RUNNER_TEMP` (`github.tag_budget`, never the token), every client made from that token says so (`GitHub.budget`), and its calls are counted as `schedule@5000:…`, apart from the fleet's `5000:…`. A line from before the tags reads as the fleet's.
- **The doctor** (`github_spend`) reads the last hour of it (store-first, else GitHub's comments since then: a page or two) and says, per allowance, what was counted, its share, how many runs and the largest spenders by workflow and job, a scheduled run's by its schedule.

What it cannot see yet: a job outside these four workflows (the desk, the caches, the bench, the heartbeat; the session store's run spends the workflow's own allowance), a run still going.

## Broker restarts

A work run's jobs ask the account broker for their tickets and tokens. Until 2 Dec 2026 a call gave up after about two minutes, so a broker that took longer to restart (a new image, a lab update, a crash) voided the start: 37 of 274 of Bromigos's starts (13.5%) and about one in seven at NORTHWIND, each paid again from the Claude week, and a person took the stuck label off by hand five times. Now:
- **A job waits a restart out.** Its ticket and token calls to the broker try again for 8 minutes in all (`brokerclient.PATIENCE_SECONDS`, within the ticket job's 10; `AGENT_BROKER_PATIENCE` in seconds sets it for a job), through a refused connection and through the lab front's 502 or 504 with no broker behind it. The broker's own answers, its 502 included, end it at once as before. The shift doctor's and the heartbeat's calls keep the old two minutes: they would rather report.
- **Each try carries a new identity token.** The broker takes an identity token (and a ticket) once: one it read before answering 503 itself (a JSON answer: a store behind it failed) is spent, and the same token sent again was refused as `replayed_token` on every try. So every caller hands `brokerclient.post` a way to mint one (`lambda: brokerclient.identity_token(broker)`), called for each try. A bearer that cannot be minted again (the model job's ticket) is sent again only when the broker never saw it (no answer, or the lab front's answer with no JSON); the broker's own 503 for it ends the call at once.
- **A start a restart voided is retried, never stuck.** The finish job takes the start back (a refund line with `restart=`) and the next tick starts it again; such refunds have their own count (`markers.MAX_RESTART_REFUNDS`, 5) apart from the gateway's 3, so a broker that keeps restarting under one ticket still ends in a person.
- **A paid start lives through a restart.** The broker keeps a redeemed start's grant in its state file (broker/state.py) and reads its held credentials again at the grant's first resolve after the restart (broker/egress.py), so the model job carries on with the account's token on the one ticket it redeemed: no second ticket or redeem, and its finish job finds no lost job and writes no refund. tests/test_broker_restart_resume.py plays it end to end (the real state file and stop mark, a new process, the new process's own `/healthz` read by work.py `broker_restart_during`), and its contrast: a broker that forgot the held credentials voids the start, counted against that restart.
- **Each restart says its cause.** The broker leaves a mark in its state directory (`broker-stop.json`): `running` while it runs, `shutdown` when it was told to stop and stopped. The next process reads it (`previous_stop` on `/healthz` and on its `event=start` log line): `shutdown`, `crash` (it never reached its stop), `first` (a new state directory) or `unknown`. The refund line carries it as `cause=`, and `broker_restarts` counts the restarts per day with their causes.

**The week's refund report, and where its warning is.** Every run of the doctor that read the Runs ledger without a problem lists one finding, `broker_restarts:refund_report` ("Broker restart refunds", `_restart_refund_report` in `agentlib/doctor.py`), in its receipt: the run's job summary ([Where findings go](#where-findings-go)), which `doctor.py local` prints too. A run that could not read the ledger says so under "Could not read" and lists no report. Its summary counts the broker restarts that the Runs ledger's refund lines name in the last seven days ("2 broker restart(s) with refunds in the last 7 days"). Under it, the receipt gives one line per restart: its UTC start time, its refund count, and the runs it affected, each a link to the run with its ticket.

A restart with more than two refunds has its line start with `Warning:` ("Warning: 2026-11-26T01:00:00Z: 3 refund(s); …"). That warning is a line of the run's receipt, under that finding, and nothing more:

- **It is not a check of its own.** The check is `broker_restarts`, and the warning is part of its report. No other finding carries it and nothing runs before it. The one other thing it changes is the finding's level, from `info` to `slow`.
- **It files nothing.** The finding's action is "report only" (`none`): no ticket, no rerun, nothing done in its name. A ticket comes only from the check's other finding, "Broker restarts are voiding starts" (`broker_restarts:<year>w<week>`), when any restart in the last seven days crashed, or restarts voided more than 3% of at least 20 starts (`RESTART_VOIDED_SHARE`, `RESTART_MIN_STARTS`).
- **It is not on the `Shift doctor` issue.** The issue shows each finding's one-line summary, the count, without the per-restart lines. Look in the run's job summary for the `Warning:` lines. As the finding is never `block`, it never reaches the founders' channel either.

## The watchdog

The fleet notices its own stalls (`agentlib/watchdog.py`). Every full tick writes on its `Plan cost` line what it saw and did: `ready` (ready tickets that waited), `started` (work it started), `promoted` and `backlog` (what grooming promoted, out of how many open backlog items), `asked` (how many of those the owner asked for and still wait: not started, not done, not In Progress; his dated words or "Who raised it: the owner", `groom.owner_asked`), `stuck_day` (tickets stuck for more than a day), and its own reasons as codes: `queued` (why ready work waited: `infra`, `slots`, `cap`, `accounts`, `outage`, `unreadable`, ...) `groomwhy` (why grooming promoted nothing, by its reason counts) and `askwhy` (the same, for the owner's asks only).

Three conditions, over this tick and the earlier ones of the last 3 hours:

- **`starts`**: ready work existed and the tick started nothing, 3 ticks in a row;
  or, whatever held the ready tickets, no work run has started for 2 hours (`IDLE_MINUTES`; the tick also writes `ready_all`, every ready ticket, `held`, what held them by class, `idle_m`, minutes since the newest work start in the Runs ledger, and `out`, the writers with no room and the hours until they have it). Its line names the causes in plain words, the largest first: "No work run started for 6.4 h with 73 ticket(s) ready: 44 wait on an answer to a question, 11 stuck, 7 wait for a writer (every Claude account at its limit, 27 h more; the lab's fallback took none of them), 3 refused at preflight (they need a file opened first)...". It replaces the three-tick line when both hold. On 2026-12-07 the three-tick line counted only the 7 tickets that waited for a writer, and said "no account had room" while GPT and the lab had room;
- **`grooming`**: the backlog held items the owner asked for and grooming promoted none, 6 ticks in a row; its top reason is why his asks were not promoted (`askwhy`). A backlog with nothing he asked for is not a stall. A line from before `asked` counts its open backlog;
- **`stuck`**: more tickets are stuck for more than a day than at the start of the window.

Each does three things, once per condition per day:

1. **The tick** puts one line in the founders' channel (a `keeper.notice` the store turns into a must-see alert, keyed by the condition and the day), with the counts, the top reason and who has it ("VECTOR has it").
2. **The shift doctor** files one engine ticket in this repository with the counts, each tick's reasons and the top reason (its fingerprint is the condition and the day).
3. That ticket lands on **VECTOR's lane** (`lead`), which tells it to act on the top reason now (free a slot, an account, a cap, a ticket's missing words, a stuck card's next step) and to hand it to a builder if only an engine change fixes it.

A `starts` stall the lead's ticket did not end escalates: ready tickets and no work run started for 4 hours (`ESCALATE_MINUTES`), or 12 ticks in a row with ready tickets and no start when the ticks do not say since when (`ESCALATE_TICKS`), is a second ticket, `watchdog:escalated`, on the **coordinator's lane** (kind `ops`, blocking, once a day): "The fleet has started no work for 14.1 h: fix what holds it", with the ready and free counts, what held them by class, and why the queued ones waited in the planner's own words (`queued`, now with `infra`: a path the infrastructure broke is held, its check one ticket at a time). It says where to read the planner's own reasons (the Tick's `cycle-plan` artifact: `waiting` of kind `queued`, and `infra_holds`). On 2026-12-14 a held path's one check went to a ticket that then waited for a review, every other ready ticket waited on that check, and nothing started for 13 hours while the lead's ticket said "47 queued read".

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
One exception, a report and not a ticket: a `dns` refusal of a single-label
name, or of a name under the proxy's own (`egress-proxy`,
`_grpc_config.egress-proxy`), is the end of a shell's search-list walk for an
in-cluster name, not traffic going out. Those are one `info` finding per lane
(`egress:<lane>:search-tail`). Every egress finding says it counts its one name
only, so a digest never reads one as the lane's whole traffic blocked
(2026-12-11: ~1,050 AAAA lookups an hour of the bare `egress-proxy` were graded
`block` and called "all outbound traffic" blocked).

**Writers stand free and nothing starts** (`idle`, 2026-12-09). Each tick also writes its free work slots (`free`). No work started for `IDLE_MINUTES` (two hours) while a slot is free fires on one tick, whether or not tickets are ready (the `starts` condition needs ready tickets; on 12-08 none could start and the backlog's 1,259 items were all held). The shift doctor files one engine ticket a day on VECTOR's lane ("Writers stand free and nothing starts"), with grooming's top hold, and the tick fixes it in the same tick: grooming fills the free slots from the system's own proposals as `groom.fill` does ([lead.md](lead.md#grooming-the-backlog)), whatever policy.yml says, until a start ends it.

## When the planner stops

The shift doctor is started by the planner: the tick plans it, like every
scheduled job. So a planner that has stopped stops its doctor too, and from
outside a company whose planner stopped looks exactly like one with no work.
On 2026-12-01 the sandbox company's planner had not finished a cycle since
22:37 Pacific the night before, and its wake-up job had failed three times
in a row; nothing reported it.

**The check** is `planner_stopped` (the table above). Its limit is each
company's own, in business.yml:

```yaml
limits:
  tick_minutes: 10             # one cycle
  planner_stopped_cycles: 3    # missed cycles before it is a stop (2 to 24)
```

Left out, it is 3 cycles of `tick_minutes`: 30 minutes at 10 a cycle. A part
whose newest run was skipped (the kill switch was off then; for the tick, a
run it was started for, not its own schedule's, which `AGENT_TICK_CRON` off
also skips) counts its time from that run, so a company switched on again is
not stopped for the hours it was off. A company with no timer pool (every
beat of the day skipped) has its planner judged alone.

**Paused, not broken.** A person who switches `tick.yml` off in the Actions
tab pauses the planner: the watch below still runs, shows "The planner is
paused", and never calls it a stop. The kill switch (`AGENTS_ENABLED`
anything but `true`) stops every job, the watch's too, so while it is off
nothing reports anything, a stop least of all; switched on again, the time
it was off does not count (above), and a run that reads the switch as off
(`doctor.py local` with `AGENTS_ENABLED` set) shows it as paused. GitHub
switching a workflow off for inactivity is not a pause: that is a stop, and
`silent_schedules` switches it back on.

**A manual run reads further back**. `doctor.py local` reads,
on its own token, more than the day the scheduled doctor reads:

- **Each part's last success, from its whole history.** Every page of
  `tick.yml`'s and `heartbeat.yml`'s successful runs (GitHub lists at most
  1,000 of a filtered list), and the latest *completion* wins, so a long run
  created before a shorter one that finished after it still counts. A
  paused part is judged the same way, and its line says when it last did
  its work. A part with no success in that history "has never" done it; it
  is a stop like any other, so a planner that never ran is still reported
  when its wake-up job is fresh, and the other way round.
- **The latest available error line, from further back** (control#6468).
  A stopped part (past the company's limit) whose day held no failed run,
  or whose newest failed run left no error line (a `startup_failure`, or
  only the runner's "Process completed with exit code" line), has its
  failed runs read from its whole history: GitHub's `status=failure` and
  `status=timed_out` lists, 10 runs a page, page after page as far as
  needed (a page shorter than 10 is the last; GitHub lists at most 1,000),
  merged newest created first, each run's jobs and its failed job's
  annotations read until one has an error line, at most 20 runs
  (`ERROR_LOOKUPS` in scripts/doctor.py). The day's newest failed run stays
  the one named; the older run's line is added ("Its latest error line,
  from an earlier failed run at ...") or, with no failure in the day,
  stands in its place. `planner.error_search` says per part how many runs
  were read and why it stopped (`budget`, or `not_known` on the forge). A
  part within the limit, or one whose day already gave an error line, costs
  no such read. The scheduled doctor still quotes the day's newest failed
  run only.
- A wake-up job with no timer pool here (every beat of the day skipped)
  still says when it last succeeded.
- When the day's runs cannot be read (a problem line says why) but the
  history can, nothing is judged; the report is one info finding,
  `planner_stopped:unread`, saying when each part last did its work.

So with no run of either part in the day (both histories aged out of what
the scheduled doctor reads) the stop is still one finding, with both last
successes, and it clears only when both parts are
within the limit again. The scheduled doctor and the planner watch read
none of this: their reads and costs are as above.

**The observer's decision** (`scripts/agentlib/plannerobserver.py`). The planner watch runs in the same company's GitHub Actions, so
an Actions outage or a broken workflow can take it down with the planner. The
observer is the deciding half of a watch the lab runs on its own clock (its
schedule and its reads of each company's kept runs through the broker are a
ticket of their own): one look at a company's kept runs, judged as
`planner_stopped` judges them (`doctor.planner_status`), plus what it
remembered from its last look. It remembers each signal's last success (the
planner's last finished cycle, the wake-up job's last success) and its latest
error, so its report still says both when the runs have aged out of the read
or cannot be read. One finding per company (`planner_observer:<company>`)
lists each stale signal with its latest error; it opens at the company's
limit, stays while the runs cannot be read, have aged out or the company is
paused, and clears only when both signals are fresh (a company with no timer
pool waits for the planner alone). A paused company shows as paused with no
recent runs. It does not import the planner.

**The planner watch** (`.github/workflows/planner-watch.yml`,
`scripts/planner_watch.py`) runs the same check on GitHub's schedule, every
half hour, without the planner. Each run's summary says when the planner
last finished a cycle and when its wake-up job last succeeded.

What it reads, so that it costs no GitHub allowance while the planner runs:

- **The runs, from the session store.** With the account broker, tick.yml's
  and heartbeat.yml's completed runs of the last day come from the runs the
  store keeps ([sessions.md](sessions.md#runs-kept-once), `POST
  /v1/sessions/runs/read`; the broker answers this job that one read and
  nothing else). Their ages count from the store's newest kept run, so the
  copy's lag (the session store's run copies every half hour) is never a
  stop. A store not there, a copy older than 90 minutes, or a broker that
  does not know the watch yet: GitHub's run lists for that run, and the
  summary says why. Without the broker (`accounts.source: github-secrets`),
  always GitHub's run lists. While GitHub's tick isn't the one that acts
  ([security.md](security.md), "Whose tick counts"), the broker says so
  instead, and the watch ends without deciding anything.
- **GitHub, only when it matters.** The workflows' states (one call) when the
  store's runs say stopped, since a person may have switched `tick.yml` off;
  its one ticket while the planner is stopped or paused; while it runs, its
  ticket only when the last watch run saw it otherwise (worked out from the
  same runs), that run failed, or every 6 hours, to close one left open; and
  each stopped part's last error line (its newest failed run's job, step and
  annotation) only when the ticket is filed or its facts change. All on this
  workflow's own token, never the App's allowance.

On a stop it files one ticket in this repository (labelled `agent-filed` and
`for:coordinator`) and, while the stop lasts, comments on that ticket when
the facts change (the other part stopped too) instead of filing a second.
When the planner runs again, or the company is paused on purpose, it closes
the ticket with a comment saying which. It is a GitHub issue rather than a
tracker item because the tracker's items are written by the tick, which is
what stopped. When this repository's tickets live on the lab's forge and the
engine still runs at GitHub, the ticket is one of the engine's records at
GitHub (it also carries `agent-state`, like the ledgers), so it is written and
closed while the forge and the broker don't answer, and the shift doctor looks
for it there. A ticket the doctor filed first is on the forge, where the watch
can't look: the watch then files its own and names the doctor's in a comment. The job holds this workflow's own token alone (`actions: read`,
`checks: read`, `issues: write` here), with the broker an identity token for
the store's one read, and runs where the tick runs (`AGENT_LANE`; a lane down
for good leaves its runs queued, which the lab's queue alarms see). It is its
own workflow, not a run of `schedule.yml`: every run of that one is one the
planner decided (its first job proves it, `scripts/start_check.py`) on a lane
and account the planner picked, and this one must run exactly when the
planner does not. As a cron workflow of this repository, `silent_schedules`
watches its own schedule. Each company runs its own copy, so each company's
watch reports its own planner, NORTHWIND's from the version of the engine that
has it. The broker serves the watch's read from the version that has this
change; until the lab runs it, the watch reads GitHub's run lists.

**One stop, one ticket.** The watch's `planner_stopped` and the doctor's
`heartbeat_failing` see the same outage, and whichever files first holds it.
The doctor reads the watch's open ticket (its own issue here, with its mark)
only when `heartbeat_failing` would file and its state holds no ticket for it
yet; with one open, its finding says so and files nothing (action `none`).
The watch reads the doctor's state (the `Shift doctor` issue's
`shift-doctor-state`) only when it is about to file; a current
`heartbeat_failing` finding with a ticket there (`org/repo#n`, or
`tracker:<identity>` in a company with a tracker) holds the stop, and the
watch files nothing, leaving its facts once as a comment on a GitHub ticket
(none on a tracker item). One exception, above: a ticket of the doctor's on
the lab's forge doesn't keep a watch at GitHub from filing. Each closes only its own: the watch its issue when
the planner runs again, the doctor its ticket by its own clearing ("Tickets
close when fixed").

What it does not do: start the planner again. The tick keeper in the lab
does that when it is switched on for the company ([events.md](events.md),
"The tick keeper"), and `heartbeat_failing` files a ticket for failing beats
when the doctor still runs.

## What it does about it

Every finding carries one action, decided by the check, never by the model:

| Action | When | How |
| --- | --- | --- |
| `rearm` | a cron workflow of this repository that GitHub switched off for inactivity (`silent_schedules`) | `PUT .../actions/workflows/<id>/enable` with the file job's own token (`actions: write` on this repository only, which it already holds). Never a workflow a person switched off |
| `cancel` | a `stranded_runs` finding: a run with a job queued and no runner for 2 hours or more, whose commit is superseded on its branch, or at its branch's head whose lane moved on past the job (its first attempt, from the repository itself); or, after 15 minutes, a run that never started, holds up later runs of its workflow and waits for runners the workflow no longer asks for | `POST .../runs/<id>/cancel` with the rerun token (`actions: write` on that repository only, a repository of the business's, as for `rerun`); at the branch's head, then `POST .../runs/<id>/rerun-failed-jobs` once the run has finished cancelling (the file job looks for up to 90 seconds; longer, and the report says to re-run it by hand). At most 5 a run, never a second attempt |
| `rerun` | a `flakes` finding on the run's first attempt, newest run of its workflow and branch, started from the repository itself; or a `preempted` one (the job's own first attempt) | `POST .../runs/<id>/rerun-failed-jobs` (a flake), or `POST .../jobs/<id>/rerun` and one comment on the run's pull request (a stopped lab runner), with a token for that repository with `actions: write` and `pull-requests: write` only. At most 5 a run, and never a second attempt: a run that fails again on a known signature is a ticket |
| `fallback` | a `paid_runner_budget` finding at 90% of the month's budget | reads the repository variable that names the paid runner (`GET .../actions/variables/<name>`) and, if it still names one (`blacksmith-`), sets it to the lab's label (`PATCH`), with a token minted for that repository alone with `Variables: write` alone (the file job's "Mint a token to move paid runner jobs back to the lab"). Every run while the month is over the line, so a variable pointed at the paid runner again goes back; any other value is left alone, and so is an unset one unless the budget says unset means the paid runner (`default_paid`), when it is made with the lab's label (`POST .../actions/variables`) |
| `pr` | a lane change backed by evidence and the "Growing" rules (below), a pin of a newer green build whose digest the run found, a stranded change to re-land | a ticket with the start label, so a coding ghost opens the pull request the normal way: the gate reviewer, the second reviewer on high-risk paths, merge when green |
| `ticket` | everything else | a ticket without the start label: a person decides |
| `none` | a paused product's `failed_workloads` | listed in the receipt and the issue, nothing else |
| never | money, secrets, arming, `policy.yml`, turning a check off | no check produces these; the ticket text says what the evidence is, not how to bypass anything |

**Corrections that target the same check**. The run's receipt
(its job summary, written as it reports what it did or would do; there is no
separate check before it acts) groups its pending corrections by the exact
automated check each acts on (`correction_target` in `agentlib/doctor.py`): a run (`rerun`,
`cancel`: its repository and run id), a commit's checks (a `no_checks`
retrigger: its repository and whole commit SHA, shown by its first 12
characters), a workflow (`dispatch`: its file and
ref; `rearm`: its path). A group of two or more is listed under its own
heading, "Corrections that target the same check (report only)", with the
findings' keys. A shared target is possible interference, not proof of a
conflict: the warning blocks nothing, and every correction goes ahead (or, in
observe mode, would) exactly as its check decided. A ticket, a pull request
to open and a report-only finding target no check and are never grouped.
`python3 scripts/doctor_overlaps.py replay tests/fixtures/doctor/overlap-cases.json`
replays the labelled cases and prints, before the warning and after, how
many known overlaps the rendered receipts surface and how many pairs on
different checks they flag; the cases are made from the checks' code, not
read from past runs.

**Past proposals, labelled**. The doctor's past corrections
are read back from its digests (the issues labelled `schedule:shift-doctor`)
into a source-linked export the same replay reads:

- `python3 scripts/doctor_overlaps.py collect digests.json -o export.json --by <who>`
  takes the digests saved as GitHub returns an issue (`number`, `html_url`,
  `body`, `created_at`; one or a list) and writes one case per digest that
  proposed a correction (a rerun, cancel, dispatch or rearm). Each proposal
  is the doctor's own `Finding`, keyed `<check>:<digest>:<n>`, and its
  `sources` entry names the digest's address and the proposal's line. A
  receipt shows no key and a commit only by 12 characters, so a target is
  rebuilt only where the receipt names it exactly (one run's address for a
  rerun or cancel, the workflow's path for a rearm); any other proposal is
  `exact: false`, with why, and is never grouped. A receipt with fewer
  findings than its heading says is said: a long digest is cut at GitHub's
  size (on 2026-12-25 control#6431 kept 66 of its receipt's 254 findings),
  and the whole receipt is only in that run's job summary.
- `python3 scripts/doctor_overlaps.py label export.json --case agents#<n> --group KEY,KEY --by <who>`
  (or `--none`) records the groups a labeller found to act on the same
  check, with who and when. Every case comes out of `collect` unlabelled,
  and `replay` refuses one until it is labelled: unlabelled history never
  counts as "no overlap".
- `python3 scripts/doctor_overlaps.py replay export.json` then prints the
  before and after counts over the real history.
- `python3 scripts/doctor_export_check.py export.json --labelled`
  holds an export to its written schema before it is replayed
  or handed on: `SCHEMA` in that file (JSON Schema, draft 2020-12) names
  every field an export, a case's overlap labels and a proposal's source
  reference may have, and refuses any other; it also checks that every
  proposal has one source in its own digest, that overlap labels name the
  case's own proposals once, and (with `--labelled`) that every case is
  labelled. Any key or value holding a credential shape (the list
  `agentlib/scrub.py` cleans transcripts with) or customer data (an email
  address, a phone number) is refused, with its place named and the value
  masked. Exit 0 when it holds, 1 with the problems, 2 when the file cannot
  be read. Standard library only, like `doctor_overlaps.py`: the schema is
  read by the file's own reader of exactly the keywords it uses, and the
  tests hold that reader to `jsonschema`'s verdicts where it is installed.
  `tests/fixtures/doctor/past-proposals-export.json` is the digests
  fixture through `collect` and `label`, and holds.

Reading the digests needs the control repository's private records, so
collecting and labelling are an authorized agent's work (CR-1), not CI's.
CI runs the three steps over a hand-made fixture in the digests' shape
(`tests/fixtures/doctor/past-digests.json`, `tests/test_doctor_proposals.py`;
CR-65): it tests the tools and is never historical evidence.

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
`act`, the doctor files nothing, reruns nothing and cancels nothing: each action is listed as
"would" in its report. Switch it on with
`gh variable set DOCTOR_MODE -b act` in a checkout of the control repository,
off by deleting the variable.

**Reruns need one more permission.** The agents' GitHub App reads Actions
but cannot rerun a job. Until the owner gives the App `Actions: Read and
write` (GitHub, the App's settings, then accept the new permission for the
organisation), an act-mode rerun (or cancel) is refused by GitHub and the report says
so. Nothing else depends on it.

**Paid runner fallbacks need one more permission.** Setting a repository
variable needs the agents' GitHub App to hold `Variables: Read and write`
(GitHub's `actions_variables`). Until the owner grants it (the App's
settings, Permissions, Repository, Variables; then accept the change for
the organisation), the mint is refused, nothing is set, and the digest
says so; the month's ticket is still filed, and Blacksmith's own spend
limit still stops the spend at the budget.

## Where it reads from

- **GitHub**, in the schedule's `prepare` job, with the organisation's
  read-only token (`scripts/doctor.py`, `Collector`): job records of the last
  24 hours in the private repositories (the lab lanes run only theirs),
  failed runs and their failing jobs' log tails. Job records: 200 runs of
  all those repositories together, up to half of them the oldest that have
  not finished (only an old one can be stuck), the rest the newest. Failed
  runs: 60 (`MAX_FAILED_RUNS`), each repository's newest three first, then
  the newest of all, 20 places kept for cancelled ones. A repository's run
  list goes as far back as GitHub lists it, 1,000 runs. The receipt says how
  many were read wherever a list was cut. A finished work or review run of this
  repository whose jobs the session store keeps, for the attempt the run
  list shows, comes from there at no call (this run's `ledgers` job hands
  them over: [sessions.md](sessions.md#runs-kept-once)); every other run is
  one read of GitHub's, at most 200 a snapshot (`MAX_JOB_LISTS`), and each
  run's jobs are read once a snapshot whichever checks ask (the lanes', the
  flakes', `arch`). The snapshot's `job_reads` says how many came from each.
  The ledgers the checks read (Runs, Reviews, Plan cost, Unstick: this
  month's issue and the last's) come from this run's `ledgers` file when the
  job has one, the mirror's tail from GitHub; without it, from GitHub, with the
  state issues listed once per snapshot. Checks reuse an issue's cached
  comments when the cached read covers the requested time range. A later
  check that asks for older comments or the whole issue after a partial
  read triggers another GitHub read
  (ticket 1581: before, each check listed and read them itself, and two read
  the whole Runs ledger of two months). The Runs and Reviews ledgers are read
  whole, once, because `same_family` needs them whole; every check with a
  window is served from that read (2026-12-07: read by window first and whole
  after, they cost 228 comment pages a snapshot instead of 177).
  Merged pull requests of the
  last 14 days, releases and tag runs, the lab repository's pins
  (`helm/*/values*.yaml`) and lane settings (`helm/arc-runners/values.yaml`,
  and each business's `helm/business/businesses/<name>.yaml` but those the
  schedule's `lab_ignore` names, each with its own file's history for "since
  the last change"). While `AGENT_LANE_AMD64` is set, also the newest 200 work
  and review runs of this repository in the window (at most 60 of them asked
  of GitHub, the rest only where the session store keeps their jobs), with the labels each of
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
  `lane_failed_runners`, `lane_listener_remade_10m`, `lane_listener_unready_minutes_10m`, `lane_pool_unserved`, `listener_crashloop`, `prometheus_samples_appended_10m`, `prometheus_targets_up`, the three `ci_jobs_*` queries, `ci_runners_preempted_24h`, `ci_runner_pods_stopped_24h` and `lane_pods_stopped_24h` are optional (read when a lab answers them). A broker that answers none of the lab-wide queries, only its business's own (NORTHWIND's: `lane_pods_stopped_24h` for its namespace), is not reported as missing them. The lane never reaches Prometheus or the
  Kubernetes API, holds no cluster credential, and cannot choose a query.
  What Prometheus knows about Argo CD (`argocd_app_info`) and about the
  runner pods (kube-state-metrics) is all the cluster state the doctor needs;
  the lanes' `maxRunners` are read from the GitOps source, which is what Argo
  applies. The numbers leave the observe job in its sealed file (base64, at
  most 64 KiB), an artifact of the run that the model and file jobs fetch by
  id and check by hash, never a job output in a step's env, which GitHub
  prints in the log (security.md, "Nothing sensitive in a step's env").

If the lab cannot be reached, the GitHub checks still run, and the lane
findings say that the hardware evidence is missing (so they can only be
tickets). A broker whose answer has no `credentials` block (an image from
before it) is one "could not read" line, and the `credentials` check finds
nothing.

The checks run twice over the same two inputs: in the model's job, so the
model can write about them, and again in the `file` job, which opens the
prepare job's archive only after its hash matched and acts on its own
result. Nothing the model's job hands back decides a ticket or a rerun.

### A repository on the lab forge

A repository whose `home` in projects.yml is the forge is read there, by the
same client as the planner's (`scripts/agentlib/homes.py`), and never from its
copy on GitHub. `scripts/doctor.py` still asks by GitHub's addresses;
`scripts/agentlib/homeaddress.py` turns each address of a moved repository into
the forge's read of that name. An address it doesn't know, a question it can't
put, and a list the forge ended early are errors. A company with no moved
repository gets the plain GitHub client, and nothing changes for it.

**Three clients.** `gh` reads each repository where it lives. `engine` reads
the control repository's own runs, ledgers and records, which stay on GitHub
while its jobs run there. `left` reads what is GitHub's for good.

**One place that can't be read stops nothing else.** Each read fails by itself
and is listed under what could not be read. When it was the forge's, the checks
fed by it (`FEEDS` in `scripts/doctor.py`) don't count as passed, so no ticket
closes on it. The same holds for what GitHub keeps of a repository that moved
(its releases, its paid month) when GitHub doesn't answer. And for
the account broker's health page: when it doesn't answer, `forge_writes` and
`forge_refused` close nothing. A projects.yml that can't be read closes no
`project_ids` ticket. A repository or a
branch the forge doesn't find is not read; only a file missing from one that
is there counts as gone.

**What stays on GitHub, and why:**

| Read | Why |
|---|---|
| Releases, and the runs of a tag | Releases are published on GitHub, where people download them |
| Search over the whole organisation | GitHub's index. Its hits in a moved repository are dropped, and that repository's own list is read on the forge |
| The month on paid runners | Only GitHub's jobs can take one. For a repository that moved there is nothing to switch back, and the check says so |
| Pull requests from before the move (`same_family`) | The reviews of those days are there |

**What is not known there:** whether a job's runner was stopped under it (the
forge names no runner); which step of a job failed (its log names only the
first; the error lines are read); whether a workflow is
switched off; whether a stacked change reached the default branch line by line;
pull requests whose checks never began (they run on a test branch,
`candidate/pr-<n>`, not on the pull request's own commit); the last lines of a
pinned service that broke (the lab's running check wrote them, and it ends with
that repository's move; `outages` goes on with the lab's own numbers); and the
newest build of an image of a moved repository that `pins/sources.yaml` doesn't
name in the lab's own store.

**The lab's own repository, and the images it pins.** Lane settings, business
pools, required checks and the shell's tools are read from it wherever it
lives. An image the engine builds on the lab forge is pinned as
`<host>:<port>/engine/<image>`; `pins/sources.yaml` (`lab: engine/<image>`)
says which repository builds it. Its newest build is the newest run of
`lab-images-publish.yml` on that repository's `main` whose job
`Publish (<image>)` succeeded, even if another image failed in the run, and
whose commit's required checks are green: the lab's pin bot leaves any other
alone too. Its digest is the one in that job's `lab-pin` notice, and the ticket
says to check it with the store. The doctor walks back from the
newest run to the pinned commit's, 40 runs at most; past them it says "not
known". What an image is made of is `.forgejo/lab_publish.py`'s table and that
Dockerfile's COPY lines. An image still pinned in GitHub's registry gets the
lab's store as its new repository in the same ticket. The pin bot opens a new
pull request there for each change, so `shipping_stuck` sees one that stands
still for an hour; one replaced all the time shows as `pins`, after two hours.

**What the doctor can't do there:** run a job again or cancel a run (Forgejo 15
has neither in its API), start a workflow, or open a pull request. A known
flake is then one ticket for its repository, the same one while its kinds of
flake are the same, and a re-shoot is a ticket with the step to take. The file
job never sends one of these to GitHub for a repository that moved.

A commit on a moved repository's `main` is the very commit that was tested, so
its own checks prove it (`unproven_main`): those `main`'s rule asks for. A
commit status proves nothing, because any job of the repository can write one.

**From a terminal.** `GH_TOKEN=$(gh auth token) python3 scripts/doctor.py
local --prometheus <url> --queries <file>` collects with your token, asks
Prometheus directly with a JSON file of named queries (the observe
configuration's `queries`), and prints the receipt. It observes only. A
terminal has no way to the lab forge, so what lives there is listed as not known.

## Where findings go

- **The run's receipt**: the job summary of every run lists every finding
  with its evidence, the action taken or (in observe mode) the action it
  would take, and what could not be read. When a previously reported finding
  disappears, the receipt and the session report list its key under
  "Recovery unconfirmed", even after one clean run. Ticket closure still
  follows the rules in [Tickets close when fixed](#tickets-close-when-fixed).
- **The `Shift doctor` issue** in this repository (label `agent-state`): the
  open findings now, with when each was first seen, rewritten every run. Its
  state block (compressed, and the list above it cut at 8,000 characters, so
  the issue stays far below what GitHub takes) is how repeats are recognised.
  For checks added after renewal tracking was introduced, the
  `check_renewals` map records the UTC date of the first saved snapshot,
  a renewal deadline 30 days later, and a count of snapshots in which the
  check produced at least one finding. A repeat of the latest snapshot
  leaves the count alone. Metadata stays available when a finding clears.
  The owner's weekly overdue-rule report reads that map:
  `python3 scripts/rule_renewal_report.py --issue <the issue's body, or
  gh issue view --json body> [--date YYYY-MM-DD] [--json]` lists the checks
  whose `renew_by` is before the date (today, UTC, by default), oldest
  first, each with its fire count. It is report-only: it reads only the
  file it is given and changes no entry. An entry it cannot read is named
  and the report says it is incomplete; a `renew_by` (and `--date`) is read
  over its whole string, exactly YYYY-MM-DD and a real day
  (`agentlib/rulerenewals.py`), so "20260214xx" or
  "2026-W07-6" counts as unreadable, not as 14 February; an issue with no readable state, or with no `check_renewals` map or
  one that is not a map, exits 2 rather than reporting none.
  A check past its renewal date is listed for the lead by the
  [overdue-rules report](#overdue-rules).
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
- **The founders' channel**: the state block keeps each
  finding's level (`severity`), and the lab's alarms firing now
  (`lab_alarms`, from the optional lab query of that name: each alarm's
  name, severity, namespace and company, with when the doctor first saw
  it). Every tick, the store's run reads that state and sends a `block`
  finding still found two hours after it was first seen, and an alarm of
  this company (or of the lab as a whole) firing past its severity's time,
  as must-see alerts named by the check or the alarm, never by a finding's
  words ([events.md](events.md#alerts-that-reach-the-founders)).

- **When the session store is down**: nothing above that goes through the
  store (SHIFT, the founders' channel) can go out, but the tickets can: they
  are GitHub issues (or tracker items), filed by the file job without the
  store, and `core_services` names the store's own trouble. The founders hear
  it from the account broker itself: its notice sink (broker/notify.py), which
  takes the store's messages every few seconds, posts one fixed message
  straight to the company's Slack or Discord once the store has not answered
  for 10 minutes ("The session store is not answering", with since when), and
  one more when it answers again.

The model reads the findings and writes the digest's opening paragraph. It
decides nothing: the findings, the actions and the tickets' text are the
checks' own. It gets `findings.md` alone, never the rest of the collection
(`run_doctor_model`): on 2026-12-23, with the whole collection packed into
each request, one hour's runs took 2.2 M of the lab model's tokens for 150
words.

## Overdue rules

The rules that carry a renewal date are the checks above (`check_renewals`)
and the owner's lessons in the session store (`renew_by`, `fire_count`;
[sessions.md](sessions.md)). The overdue-rules report lists the ones past
that date, each with how often it fired, for the **lead's triage**: renew it,
merge or trim it, or retire it (a rule that never fired is the first to
question). It never goes to the owner.

```
python3 scripts/overdue_rules_report.py --doctor doctor.md --learning learning.json [--today 2026-12-22] [--json]
```

`--doctor` is the `Shift doctor` issue's body (or its state as JSON),
`--learning` the owners' learning view (`GET /v1/t/{t}/learning`). It reads
only those files and changes nothing. A rule is overdue the day after its
`renew_by`; a lesson from before renewal tracking is not tracked, and an
entry whose date or count cannot be read is counted as not read, never
guessed (a renewal date is read only as `YYYY-MM-DD`). Every overdue rule
is listed; none is cut for room. A very long check name or lesson is
shortened in its line (marked …), never its date or fire count; `--json`
keeps it whole, and the weekly key is made from the whole text. `--json` adds the tracker entry it asks for:
on the lead's lane (`for:lead`), split into "part n of m" entries when the
list does not fit one item's text, keyed by the whole set of overdue rules
and the week's Monday, so the same set is asked for once a week and any
changed rule asks again (`agentlib/overduerules.py`). Running it
weekly from the scheduler is not wired yet: `scripts/schedule.py` is gated
and was split off from control#4432.

## Telling the ghost

A finding about one pull request or issue is news for the ghost working it. After its session report, the doctor's run sends that work one note per new or changed finding whose facts name a repository and a number (`agentlib/doctor.py` `ghost_notes`, `scripts/schedule.py` `doctor_tells_ghosts`), through its own session grant (`POST /v1/session/send`, `to` `org/repo#n`; [sessions.md](sessions.md#ghost-to-ghost-messages)): "Shift Doctor here: what it found, the numbers, and what happens next". The store hands it to the ghost on that work, between its steps or at its next run, and the desktop shows it in both conversations with both ghosts named. At most 5 a run; a cleared finding and one about no one's work send nothing; work no ghost has had is the store's 404 and nothing fails. In observe mode the note says nothing is done by itself.

## How we're improving: the weekly check

The system names its own worst bottleneck, files its fix, and measures what the fix moved (`improving`, agentlib/improvecheck.py). It reads the same numbers as the Dashboard's "How we're improving" card: the session store's `/v1/improving` for this business ([sessions.md](sessions.md#how-were-improving)), which the doctor's run's `ledgers` job fetches through the broker (`POST /v1/sessions/improving/read`, read only, asked for by `IMPROVING_READ` in schedule.yml for the shift doctor alone) and hands on in the ledgers file.

- **What it compares**: the hours work lost in the last whole week (the seven local days before the last midnight): waiting at each step of the stuck middle (review, the merge, the lab pin, the roll-out, the publish), and CI jobs waiting for a runner (all their waits added up, from the lab's Prometheus through the store).
- **What it names**: the largest at or over 24 hours (`FLOOR_HOURS`). One decision-ready ticket on the lead's lane (kind `ops`; [ticket-style.md](ticket-style.md)): its title says what waits and how long ("Work waits for the publish 412 hours a week: halve it"), then why, the weeks before it, where to start looking, Done when (a whole week after the fix lands, the number is at most half), its size, and last the mark the store reads, `<!-- improving {"metric", "before", "week_to"} -->`. The lead and the ghosts take it from there; nothing goes to the owner.
- **How long it holds**: while the newest week is over its target, and also in a run that could not read the store (nothing says it is fixed). Under its target it is clearing: no finding, so the doctor counts the runs towards closing its ticket ("Tickets close when fixed", below); a rebound, or a run without the numbers, holds it again and starts that count over. After `CLOSE_AFTER_PASSES` runs in a row under target the ticket closes and the bottleneck rests 14 days (`REST_DAYS`: the store measures the fix over the seven days after its merge) before it may be named again. Only the week's one worst is ever named: while it is held, clearing or resting, nothing else is named in its place. At most three are held at once (`MAX_OPEN`). The state (`improving_seen`: each one's number before, its target, the week and when it was named, its passes while clearing, or when it was fixed) is kept from run to run.
- **The mark survives filing**: the file step neutralises a ticket's text (no HTML comments), except the mark at its very end, which it keeps only in exactly the shape the check writes (`improvecheck.split_mark`).
- **What each fix moved**: the store lists every piece of work whose ticket carries the mark, once merged, with the number before and in the first whole week after the merge (`fixes` in `/v1/improving`), which the Dashboard shows as "Fixes this month and what each moved".

Code decides; no model reads the numbers.

## Tickets close when fixed

A doctor's ticket closes itself once its check passes again (since
2026-12-09; the pipeline audit found doctor findings fixed and their tickets
left open). Code: `agentlib/doctor.py` (`checks_that_ran`,
`track_clearing`, `due_to_close`) and `agentlib/doctorclose.py`.

- **A `kind: doctor` job** (this one, the media doctor, a business's
  stopped-pods doctor). When a finding that has a ticket is no longer found,
  its entry moves to `clearing` in the issue's state. Each later run on which
  its check **ran cleanly** counts one pass: the check was among the run's
  checks, did not break on odd data, none of the reads it needs failed (a
  rate limit, an error, no answer: `FEEDS` in `scripts/doctor.py` says which
  checks each read feeds, and one it doesn't name feeds them all), and, for a
  check that reads the lab (`LAB_CHECKS`), the lab's numbers all answered. A
  job's log that GitHub doesn't have (404, 410) is an answer, not a failed read.
  Where a list was cut short, only a finding about something beyond the cut
  counts no pass (`beyond_cut`): a run or pull request that was not read, for
  a day a run older than the repository's list, a lane of which fewer than
  10 jobs were read. A run where it did not run
  cleanly neither counts nor resets. Only distinct snapshots later than
  the finding and any counted pass provide evidence of recovery. A replayed
  or older snapshot adds no pass. A count in the saved state that is not
  a whole number above 0 (text, a float, `true`: `pass_count`) counts none,
  so the count starts again rather than the run stopping. After **2 passes in a row**
  (`CLOSE_AFTER_PASSES`) the file job comments on the ticket (which check
  passed, when, and since when the finding is gone) and closes it as
  completed, with the same token it files with (issues: write on that
  repository alone). In observe mode the receipt says it would.
- **The CI doctors** (`ci-doctor`, `ci-doctor-public`). Their tickets are
  titled `CI: <workflow> fails on <branch>: ...`. Every run (a run that
  skipped its model too), the tickets step reads the job's own open tickets
  (filed by the App, with its footer) in the repositories it reads, and the
  runs on that branch. When the workflow's newest 2 completed runs since the
  ticket was filed both succeeded (a cancelled or skipped run says nothing
  either way), the file job comments with links to those runs and closes it.
- **A repository that moved to the lab forge.** Both read the ticket and its
  runs there, and comment and close there through the account broker with the
  run's pass (`schedule.filer`), never on GitHub's copy. A
  ticket from before the move closes by the number it has now. The broker
  refuses one our store doesn't show the engine wrote (`forge_refused`). A
  ticket names its workflow by the `name:` in its file and the forge's runs by
  the file, so the CI doctors read that name from the file. Two files of one
  name close nothing; a file they can't read closes nothing and is said in the
  digest.
- **What the CI doctors count and file** (2026-12-22). A failed push or
  scheduled run counts only while the workflow's file still has the trigger
  that started it, and until its next run passes, one by hand too
  (`schedule.still_counted`): the lab repository's lane check, by hand only since a
  failed push of 30 November, was reported red every day. Since 2026-12-25
  they file flaky workflows only; a red one is `red_default`'s
  ([below](#a-red-default-branch)). A flaky one whose fault is in a
  workflow file is on the builders' lane at once, where the store
  starts a builder by itself as for this doctor's tickets
  ([sessions.md](sessions.md)). Two repositories with a workflow of one name have two
  tickets: in the tracker, the title names the repository.
- **Every order reaches the tick** (2026-12-24). A run's record holds its
  orders for the tracker in blocks of 20, as many as it takes
  (`schedroute.update_block`). Until then the rest was cut away while the
  state counted it as told: 53 of 499 closings in six days were never done,
  and ghosts were sent to cancel twelve runs that had long ended.
- **An order is not a closed ticket** (2026-12-24, `agentlib/closings.py`).
  Each order to close a ticket stays in the doctor's state (`closings`) until
  the tick's plan no longer lists the ticket as open (`open_findings`, which
  the tick keeps beside its status feed, not in it). One still open after 2 hours is ordered again, and then
  once a day. The list marks the tickets a second order never closes, and why:
  the owner asked for it, it is on the owner's list or a person's, or its
  finished work is approved. A ticket a ghost works on, or with an open pull
  request, waits until that ends. A stuck or blocked one doesn't: its
  item is closed, and the tick closes the GitHub copy with it
  (`close_mirrors`). A problem that is back takes its order away. One that was
  closed and that a person opened again is never closed by an old order.
  A state from before this reads the orders once from the doctor's own run
  records of the last 30 days, where the ones that were cut away still stand.
  A finding that comes back on a later day while its ticket is open keeps that
  ticket, which has the first day's key. New facts and the order to close go
  to that ticket (`at_home`); until 24 December 2026 they named the later
  day, which has no ticket, and were dropped.
- **A finding that comes back.** Before its ticket closes, with the same
  facts: it takes its open ticket back, and nothing new is filed. With other
  facts, or after the ticket closed: it is filed again, as before.
- **Closed while it is still found** (2026-12-22). A finding at `block` or
  `slow` whose ticket ended comes back, with "Filed again" in its text: the
  old ticket's name, since when the doctor has found it, and that what was
  done there is read first. For `block` two hours after the close (a merged
  fix needs time to go live), for `slow` a day; then a day later each time, at
  most seven (`schedroute.again_wait`). Not for the checks that tell of
  something past (`NOTICES`).
  - *Its tracker item is closed too:* the doctor files a new one
    (`filed_again` in `scripts/schedule.py`). The tick names those tickets in
    its status feed (`ended_findings`); where GitHub is the tracker the doctor
    reads the ticket itself, and one a person closed stays closed. In Plane an
    item counts as closed only when the broker read the whole project and names
    it in none of its lists: `backlog`, `items`, and `unlisted` (the system's
    other open items: handed over, in the intake, or past a list's limit).
    Linear's answer does not name them all, so there only what it lists as
    closed counts.
  - *Its item is still in the backlog* (a drop closes only the GitHub copy):
    the item gets a new copy (the planner's `copy_again`), so a ghost starts
    it. One of the control repository goes back through grooming, as before.

  Until then a finding kept its ticket's number for good, and an item had one
  copy ever: a lab helper was down for 80 hours because both of its tickets
  had been closed while the doctor still found it.
- **Only its own tickets.** A ticket a person closed already is left alone. A
  cleared finding whose check never runs cleanly again (a lab that stays
  unread) is let go after 30 days with its ticket open, as before.

### A red default branch

The ticket of `red_default` is filed in the repository that is red and starts
a ghost by itself (2026-12-25). Until then it went to the lead's list in the
control repository. From 23 to 25 December 143 of this doctor's tickets went
there and none reached a ghost, and a red main stood 17 hours after its ticket.

From 1 to 25 December 35 default-branch workflows were red for over 2 hours, 24
of them in public repositories. About 20 were the code's or the workflow's
fault, ten a machine's, GitHub's or another service's, and four a test that
fails now and then. So a ghost's run is not spent on the first sign:

| What the doctor sees | What it does |
|---|---|
| one failed run, for over 1 hour | runs its failed jobs again, once (at most 5 a run of the doctor) |
| it failed again, or a second run failed, for over 2 hours | the ticket. Also when nothing could run it again for 5 hours |
| no step of any job failed: its machine died, or none came | runs it again once, then only says so in the report |
| that, or jobs it could not read, for over 48 hours | the ticket: whatever is red for two days is one |

On the lab forge no run can be started again and a job names no steps, so there
two hours are enough and every failed job counts as the code's.

- **One red workflow, one ticket.** `unpublished` and `flakes` leave a red
  workflow to this check (`unpublished` still says it after 20 minutes), and
  the CI doctors file no red ones. In December they filed one of the 35.
- **The schedule is a line of its own.** A push often leaves out what the
  schedule runs. From 23 December 2026 brodec's engine tests failed on three
  nights running while every push to main passed, because none of those pushes
  ran the engine. The ticket then says "on its schedule". It ends with a
  scheduled run or one by hand that passed, or with a push in which every job
  that failed ran and passed (a job cut into parts counts as a whole). A push
  ends nothing when the schedule failed twice in a row in the same jobs though a
  push between the two passed them: then they fail only on the schedule. When
  the same jobs fail on both lines, the older line has the one ticket.
- **What the schedule costs in calls.** One for each workflow that had a failed
  scheduled run in the last 32 days, three more when its newest one failed, then
  one for its pushes since and one for each push looked at (at most 40).
- **It stays open until a run passes.** A workflow that runs once a week is out
  of the day the doctor reads long before its next run. Its silence closes nothing
  (`default_green` holds what was seen to pass). A ticket that ended comes back
  only when a newer run failed after it.
- **In a public repository** its linked copy is a public issue: the finding's
  own words (the workflow, its branch, the jobs and steps that failed, the run),
  after the same guards as any public issue. When the repository has moved to our
  own Git server the copy is filed there, not at GitHub, and names the run
  without the server's address, which the guards would refuse. `policy.yml`
  `start_alone.public_repos` switches it. No other finding gets a copy there.
- **A red `lab/running`** goes to the lab repository's queue with the `lab`
  label, so whoever takes it can read the machines.

### Red at GitHub, on a copy

A repository that moved to the lab forge is read there alone. Its images,
packages, deploys and releases are still made at GitHub, from the copy. The
check `red_at_github` asks GitHub about those runs
([copyruns.py](../scripts/agentlib/copyruns.py)), about 5 to 40 calls an hour
for a repository, and one more for each push looked at after a scheduled
failure (at most 40).

- **What counts:** the default branch's runs after a push, on the schedule, after
  another workflow, or started by a release step of ours. A run a person
  started is theirs to read.
- **What makes a failure good:** the same as [above](#a-red-default-branch).
  The schedule is a line of its own, with its own ticket, and a push ends it
  only when every job that failed ran in it and passed. A skipped or cancelled
  run is no result.
- **GitHub's own fault** (no machine, "lost communication", billing) is told in
  the report. When it publishes, it is a ticket after 5 hours: start it again,
  nothing here is at fault. Any other is one after 48 hours.
- **It didn't start:** GitHub's list of changed files since its last run, held
  against its `on: push`. A cancelled run is no start.
- **The copy itself is late or refused:** the lab's own alarms say that
  (`ForgeCopyLate` and the others of the lab's helm/forge-copy).
- **GitHub away:** said once. Nothing is red then, and no ticket closes.
- Nothing is written at GitHub. A `main-broken` issue there closes itself.

## Worked on → fully done

Every run's receipt (and so every digest) ends with what the ghosts started
and how much of it is finished all the way, read from the
tick's status feed in the `Status` issue (`flow`, [status-feed.md](status-feed.md#flow)),
never worked out again here:

- each of the last 7 local days: how many tickets a ghost started, and how
  many of them are **fully done** (the change runs where its repository's
  release flow puts it, and its "Done when" passed there or cannot be
  checked by the system; merged is not done);
- the stuck middle, by step, each with its tickets: `review` (checks, a
  review or a fix round on its pull request), `merge` (approved, waits to
  be merged), and for what merged, the lab pin, the roll-out, the publish
  and the Done-when check ([plane.md](plane.md), "Shipping");
- how many finished changes wait for a reviewer because the plans of every
  model that may read them are spent, and until when (the feed's
  `review_waiting`; [how-it-works.md](how-it-works.md), "A review waits for
  its reviewers' reset"). Such a wait is never called overdue.

- how many starts the ticks planned and Act refused, by day and reason
  ("planned but refused at the last step: 21 starts (GitHub's allowance
  21)"), from the `Plan cost` ledger; one ticket refused in two rounds
  counts twice ([how-it-works.md](how-it-works.md), "GitHub's rate limit").

The `Shift doctor` issue and the session report say it in one line ("Today
3 worked on, 0 fully done; waiting in the middle: review 1, publish 3."). It
is a report, not a finding: it never makes a ticket, and a change in it
alone does not make a write-up. A feed from before it says nothing, and the
section is left out.

## Adding a check

The cast check has an offline replay in
`tests/test_doctor_cast_replay.py`: run
`python3 -m unittest discover -s tests -p test_doctor_cast_replay.py`.
It reconstructs the start cited in control#3807 (control#2146, run
48283942751, `governor_voss`) and passes it through the ledger reader,
collector and finding. It uses the checkout's `ghosts/cast.json`:
`release` is a current cast ID, while `governor_voss` is only its legacy
alias. The latter is still flagged because new starts must record current
cast IDs, even though display readers can resolve old aliases. Unknown
IDs retain their value in the evidence; missing IDs read as `none`.
The replay does not establish which checkout produced the original start
or whether any cast entry is missing.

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

## A runner path's health

`agentlib/doctor.py` `runner_health` tells whether a runner pool (a shell set's label, a CI pool) is reachable now, from the two listener numbers the lab already answers (`lane_listener_remade_10m`, `lane_listener_unready_minutes_10m`). It starts no run and spends no attempt.

- **Healthy:** the pool's listener exists, was not remade again and again, and was ready most of the last ten minutes.
- **Not healthy:** no listener for the pool (no runner of it can start), a listener remade 5 or more times in ten minutes, or one with no ready pod for 5 or more of them; or a pool that is offered no job (`lane_pool_unserved`).
- **Unknown:** the lab could not be asked.

The `infra_holds` check adds it to a hold on a shell set (`shell:<label>`). A person or a builder asks it directly with `python3 scripts/doctor.py runner-health <pool> --observe <file>` (or `--prometheus <url> --queries <file>`). It exits 0 when healthy, 1 when not, and 3 when unknown.

