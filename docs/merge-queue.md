# The merge queue in the lab

The merge queue tests each queued pull request merged onto the default branch with the entries ahead of it, and squash-merges it when that is green ([how-it-works.md](how-it-works.md#the-merge-queue) has the rules). Until December 2026 it ran on the owner's workstation as the user service `bromigos-merge-queue`, under the owner's own GitHub sign-in. It spent the 5,000 calls an hour that the gates, the watchers and the builders share, and it stopped whenever the workstation slept. Orchestrator plan P2-2 moves it into the engine (`mergequeue/merge_queue.py`) and runs it in the lab as a Deployment under its own GitHub App (lab-infra `helm/merge-queue`).

## What is the same

The rules are the workstation script's, line for line:

- the enqueue record;
- the queue commit on `merge-queue/<base>/pr-<N>`;
- `build` entries tested at once: `merge-queue.conf`, with agents and brodec at 6 and others at 3;
- for a merge, the queue commit's checks must be green and seen the same twice a minute apart, with no workflow run still going and nothing pending;
- a red result is seen twice three minutes apart, and the failed jobs are re-run once;
- an entry that fails only what the default branch fails too is not taken out (below, "When the default branch fails it too");
- an entry that conflicts with one ahead of it keeps its place, and those behind it go on without it. One comment on its pull request says with which one and in which files, once for each head;
- the merge is a squash pinned to the queued head, and the default branch must be unmoved by tree;
- a change that raises one of the owner's money limits leaves the line until a person approves that very head on GitHub, whoever wrote it or queued it: main's own `agentlib/moneylimits.py`, asked just before the merge ([security.md](security.md#the-owners-money-limits));
- the engine's own entries keep the engine's rules: the hold and stuck labels, and in the control repository main's own `agentlib/approvals.py`, in its own interpreter: no file that is a person's to merge, no workflow, and a closed or gated one only on [two approvals](security.md#two-approvals) of exactly the queued head. It is asked at the entry's first look and again just before the merge; no answer waits, and an answer it cannot read refuses. The queue's image must carry `cryptography` and PyYAML for it; an older queue refuses every gated path.

The repositories are `merge-queue.repos`: agents, lab-infra, bromigOS and brodec. In the lab, both files are the chart's ConfigMap.

A repository that has moved to the lab forge (`home: forge`) is not merged here: the queue leaves its entries on GitHub untouched and says why. Its changes land on the forge, by the lane in [forge-main.md](forge-main.md).

## What is new

- **Its own identity.** The queue mints an installation token of its own GitHub App from three files: `github_app_id`, `github_app_installation_id` and `github_app_private_key`, in `MERGE_QUEUE_APP_DIR`. It renews the token ten minutes before it expires.
  - It calls GitHub over HTTPS with that token, and git gets the token from the environment, never from argv.
  - Its login, `<app-slug>[bot]`, is the identity whose `dequeued` records count and whose enqueue records it trusts besides the engine's.
  - **Before the App exists**, it waits quietly. It logs one line ("no identity yet: the App's files are not in … yet"), steps nothing, counts no failed step, and `/healthz` answers `waiting_for_identity`. `merge_queue_identity` is 0, which holds the lab's `MergeQueueNotStepping` alert. It checks the folder every 30 seconds. When the owner's `bromigos connect github --merge-queue` has written the entries, the kubelet fills the mounted Secret, and the queue starts with no restart ("the App's files are here: the queue starts").
  - The App needs:
    - Contents: write, to push the queue commits and merge;
    - Pull requests: write;
    - Issues: write, for the records and the label;
    - Actions: write, to re-run failed jobs and cancel the runs of a dropped queue commit;
    - Checks, Commit statuses and Metadata: read.
- **Shadow mode.** A repository listed `<name> shadow` is watched, never driven.
  - The queue judges the queue commits the driver built, by the same rules. It logs `(shadow) would merge` and `(shadow) would dequeue`, and writes nothing to GitHub.
  - It never builds a queue commit itself.
- **Lost merges.** Every entry is followed until it leaves the queue. An entry leaves well when:
  - it merged;
  - it was closed;
  - its head moved (a new push);
  - a queue wrote a `dequeued` record for it: this queue, or its peer of the cut-over (`MERGE_QUEUE_PEERS`), naming its queued head and written after that head was last queued (of one second, the comment ids tell which was first): a removal of an older head says nothing about the new one;
  - someone took its label off by hand and said why in a comment: a hold;
  - it was back at the same head within 15 minutes (its label off and on again).

  Anything else is a **lost merge**, said 15 minutes after it left: a label taken off with no word and not put back, or a queue that died between its decision and its record. In shadow mode, an entry judged green 30 minutes ago and still queued at that head is lost too, because the driver did not merge it. Each lost merge is a `LOST MERGE` log line and `merge_queue_lost_total{repo}`, and the lab alerts on it.
- **`serve`.** This is the lab's command: every listed repository steps every 30 seconds, and `/metrics` and `/healthz` are served on 9100. `/healthz` answers 503 when a repository has not stepped for 15 minutes.
- **`wait --no-drive`** (or `MERGE_QUEUE_NO_DRIVE=1`): a gate waits for its pull request's outcome without stepping the queue. Use it once the lab drives.

`inherited` and `rerun-failed` were the gate's own questions and stay in the coordinator's copy.

## Watching the line

`GET /line` on the metrics port answers what each listed repository's line holds now, as JSON, for people to watch (the desktop's Merge line, through the session store's `GET /v1/line`, [sessions.md](sessions.md#the-merge-line)). It is built from what each step already read, so it asks GitHub for nothing more:

- a repository on the lab forge's lane also has `candidates`: the commits tested there and the changes in each ([forge-main.md](forge-main.md)). With `candidates_only` the entry is that alone and no line, and no screen shows it;
- each repository: `repo`, `branch`, `base` (the default branch's commit the chain is built on), `shadow`, `build`, `stepped_at` (its last full step);
- `entries`, in the queue's order: `number`, `title`, `author`, `position`, `enqueued_at`, `front`, `doing` (`testing`, `waiting` or `deferred`), `verdict` (the step's verdict on its queue commit), `failing`, `queue_commit`, `built_at` and `runs` (the workflow runs the step read on the queue commit: name, status, conclusion, created, started and updated, link);
- `events`: the newest 40 merges, removals (`dequeued`, with the reason the record gives) and lost merges, with `shadow` true for what a shadow would have done;
- `identity`: whether the queue can sign in.

What a step merged or took out has left the line in the same answer. The lab's NetworkPolicy lets only the session store and Prometheus reach the port.

`GET /landed` answers who landed what: for each repository the queue drives, `merges`, the commits of the last nine days on its default branch, each with `at` (when it landed), `by` (its author's name: who opened the pull request; an app's ends in `[bot]`), `engine` (whether that is the engine's App or this line's own, which opens the pull request that carries a ghost's approved change here from the forge) and `number` (the pull request its title names, or null). It reads the clone the line already keeps, so it asks nobody. `merges` is null where there is no clone yet; `behind` is true when the branch has moved on since the clone was last brought up to date, which the next queue commit does. The session store reads it for its evaluation ([sessions.md](sessions.md#evaluate-the-system)).

## When the first entry is red

The failed jobs of a red queue commit run once more before the entry goes: each workflow run's as soon as that run has ended, while the commit's others go on (`rerun_early`; until 2026-12-22 they waited for the slowest, a quarter of an hour for control#4907). A run that fails twice takes the entry out once all have ended. No re-run then when an entry behind it, finished, fails every one of the same tests: that entry holds the first one's change and ran by itself, so it has already said what a re-run would. Then the first entry goes at once, also in the middle of its re-run. The tests are read by name from the failed jobs' logs (the App's Actions permission); where a log names none, the re-run stays.

**A machine's failure is not the change's.** When a job's setup or checkout failed, or its error says GitHub couldn't be reached, the run goes again as soon as it has ended, on any queue commit of the line, and the entry's one re-run is not spent. If it fails that way again, it runs again after 5, 10, 20 and 30 minutes. After that it is judged like any other failure, so a checkout that the change itself broke doesn't hold the line for ever. GitHub re-runs all failed jobs of a run together, so a real failure beside it runs again too, and counts then. `merge_queue_machine_reruns_total` counts them.

**A job that never got a machine says nothing about the change either.** GitHub cancels a job that waited 15 minutes for one of its machines (bromigOS#747 on 2026-12-22, on a Mac). Its run starts again at once, up to twice, and the entry's one re-run is not spent. After the third wait it isn't started again: another failed run of the entry still has its one re-run, and then the entry is taken out with that reason.

Entries behind it are not charged with its failure: their queue commits held its change, so they are thrown away, built again without it, and only those count.

The `dequeued` record of a red entry says, beside the reason and the head: `queue` (its queue commit), `main` (the default branch's commit it was tested on), `tests` (the failing ones by name, at most ten) and `on_main` (whether that commit of the default branch fails every one of them too; null while its own checks still run). The engine reads them ([how-it-works.md](how-it-works.md#the-merge-queue)).

## When the default branch fails it too

A check that is broken on the default branch fails every change that runs it. Such an entry is not at fault, and must not stop the rest.

- **How the queue knows.** It reads the newest commit of the default branch on which every one of the entry's failing checks ended, among the last 20. The very newest is often no answer: its run is still going, the ones before it were cancelled by the next push, and a check that runs by path has none on most commits (brodec, 2026-12-18: the watch's tests). All of them failed there: inherited. One passed there: the failure is the entry's own.
- **Once more first.** Its failed jobs run again once. One failure on each side can both be chance.
- **Then set aside.** It keeps its label and its place and gets one comment. Those behind it are built without it and land. The next entry that fails the same checks is set aside without a second run. `merge_queue_aside{repo}` counts them, and the log names each.
- **Back by itself** once the default branch passes one of those checks, read every ten minutes. Queued again, or with a new head, it is tested at once.
- **Only the first entry is judged so.** Those behind hold its change and fail with it.

So a fix for the default branch needs no special treatment: queue it, at the front if it should go first. It passes on its own queue commit and lands, and the entries set aside come back when the default branch's own run is green.

## The whole line

Every round reads every labelled pull request, page after page. The log has one line a round, `N labelled, N read`: what GitHub counts and what the queue has. `merge_queue_labelled{repo}` and `merge_queue_read{repo}` are the same two numbers, and the shift doctor's `merge_queue_unread` check goes red when they differ for ten minutes. Until 2026-12-22 the queue read the oldest 50 and no more, and with 61 waiting the newest eleven left the line without a word.

- **A page that can't be read is not a shorter list.** The step ends there. The line keeps its last list, and nobody is taken out, moved or called lost for it.
- **No list has a silent end.** Past 40 pages the read is an error, and the step ends the same way. That is 2,000 pull requests, or 4,000 workflow runs of one commit.
- **Records in old comments count.** GitHub gives the newest 40 comments of each pull request with the list. If none of them holds the `enqueue` record, the queue reads further back until it finds it. A `front` or `dequeued` record counts only when it is newer than the last `enqueue`, so nothing older is needed.
- The same holds for a commit's workflow runs, a run's jobs and a commit's statuses, and for what the lab forge's lane reads: its pull requests, its issues and their records, a lab pull request's reviews and its checks.

## When GitHub does not answer

No answer (a 5xx, a rate limit, a timeout, no connection, git failing on the way) says nothing about an entry. The step ends, the next one, 45 seconds on, asks again, and nothing is taken out, landed or built again for it. `MergeQueueNotStepping` tells when steps have kept ending so for 15 minutes. In particular:

- the workflows a queue commit must start, its runs and its checks: unread is not missing (lab-infra#1547 was taken out for it on 2026-12-18);
- a merge with no answer: the next step looks whether it landed;
- a push is refused only when GitHub says it rejected the branch; anything else is no answer;
- a red entry is not taken out while its one re-run can't be asked for;
- the list of queue branches: unread, it does not mean there are none;
- an entry whose own files can't be read waits, and the others go on;
- workflows that had to start and not one did, on two pushes: GitHub's trouble. The entry is built again, not taken out.

A refusal is an answer, and is acted on as before.

## A queue commit's run that will not end

GitHub sometimes leaves a workflow run `queued` or `waiting` for good. When it does, both cancels answer "Cannot cancel a workflow run that is completed". Such a run is a **ghost**. The shift doctor's `ghost_runs` check files a ticket for each stuck run that holds a concurrency group and one for all that outlived its own cancels ([shift-doctor.md](shift-doctor.md), `ghost_runs`). Runs on the ghost list, `KNOWN_GHOST_RUNS` in `scripts/agentlib/doctor.py`, go in one finding instead. A run on a queue commit needs the steps below. Cancelling takes Actions write on the repository, which a ghost's work run does not have, so the coordinator or a person does it.

**1. Find the run's ID.** The doctor's ticket title ends in the run's title, and a queue commit's run takes its title from the commit message: `merge queue: #<N> at <head> onto <parent>` (`mergequeue/merge_queue.py`, `make_queue_commit`). `#<N>` is the pull request's number, not the run. The run's ID is the first number in the ticket's body (`run <id> (...) has been queued since ...`). The runs of the line on that pull request's queue branch list it too:

```
PR=0   # put the pull request's number in place of 0: the #N in the run's title
gh run list -R example-org/control --branch "merge-queue/main/pr-$PR" --status queued
gh run list -R example-org/control --branch "merge-queue/main/pr-$PR" --status waiting
```

**2. Cancel it, then force-cancel it.**

```
RUN=0   # put the run's ID in place of 0: the first number in the doctor's ticket's body
gh run cancel "$RUN" -R example-org/control
gh api -X POST "repos/example-org/control/actions/runs/$RUN/force-cancel"
```

After each one, check with `gh run view "$RUN" -R example-org/control --json status,conclusion`. If either cancel took, the run is gone and steps 3 and 4 are not needed.

**3. If both answer "Cannot cancel a workflow run that is completed" and the run is still `queued` or `waiting`, add it to the ghost list.** Write one line in `KNOWN_GHOST_RUNS` (`scripts/agentlib/doctor.py`): the run's ID, then what it was, when, and its status, as the earlier entries do (`47900902981: "lead's merge queue for #1806 of 2026-12-07, queued"`). For example, `<id>: "merge queue for #<N> of <date>, queued"`. Run `python3 -m unittest discover -s tests -p test_ghost_runs.py`. From then on the doctor files no ticket of its own for that run, and names it in the one `ghost_runs:known` finding. Close the doctor's ticket for the run, citing the change that listed it.

**4. Step the line past it.** The queue counts any run of a queue commit that is still `queued` or `waiting` as still going, so it never judges that commit (`Queue.checks`). It gets past a ghost in three ways:

- **A new queue commit, by itself.** The queue builds the entry again whenever the default branch moves under it (`Queue.step`: the commit's parent is no longer the base). It also builds again when a queue-branch run has been `queued` for `STUCK_QUEUED_MINUTES` (20) since its last update and none of its jobs is still live (`Queue.checks`); a run that was started again gets `LOST_RERUN_MINUTES` (5), as GitHub lists a real re-run's jobs within seconds. When GitHub loses a run on the entry's next queue commit too (`LOST_RUNS`), the entry is taken out with that reason, so one that never starts can't hold the line. A run on the new commit has a new SHA, so the ghost no longer holds the entry's result.
- **A new queue commit, by hand.** When neither happens (for example, a job of the ghost stays `queued`), delete the queue branch the same way the queue does: `gh api -X DELETE repos/example-org/control/git/refs/heads/merge-queue/main/pr-<N>`. The next step builds a fresh queue commit (`Queue.step`: no branch, so it is built).
- **The concurrency group it may hold.** `ci.yml` groups pushes by commit (`ci-${{ github.sha }}`), so a ghost of it holds nothing a later commit needs. Several workflows that run on `merge-queue/**` group by branch: broker, controller, desk-image, deskview, diagrams, lead, merge-queue, sessions and shell (`<name>-${{ github.ref }}`, so `<name>-refs/heads/merge-queue/main/pr-<N>`). A ghost of one of those may hold its group for every later queue commit of the same pull request, the way run 48584782925 held `schedule-ideas-filer` (`tests/test_concurrency_ghosts.py`). Later runs of that workflow on the branch would pend and be replaced. The doctor's ticket names no group for these workflows, because `concurrency_group` reads only a fixed name or schedule.yml's own shape. Stepping past such a group means renaming it in the workflow, as `schedule.yml` did (`schedule-2-<id>`). Workflows are closed to ghosts, so a person makes that edit.

**Done when** the entry's line moves again: `merge_queue.py status` (or `GET /line`) shows it testing on a new queue commit, or it has merged. The ghost is either gone or listed in `KNOWN_GHOST_RUNS`. If GitHub support later removes a listed run, take its line out of `KNOWN_GHOST_RUNS`, as the doctor's `ghost_runs:known` ticket says.

## No test runs twice

From the moment a change is queued, its pull request's own runs are cancelled if they are still queued or going: the line tests the same change, merged. On 2026-12-18 43 such runs held the machines the lines' own commits waited for; until 2026-12-22 only the entries under test gave theirs up, and 21 others in the line still held theirs.

- **Only what the line runs too, with every job.** On a queue commit, that is what runs there. Before there is one, it is what GitHub will start for the change's files by the default branch's workflows, with the jobs the line's newest good run of that workflow had. A workflow that runs on pull requests alone (an image or package build) goes on: nothing in the line runs it. So does a run with a job only pull requests run (`if: github.event_name == 'pull_request'`, skipped on the queue commit). If the queue commit lacks a job after all, the cancelled run is started again and left alone. While an entry's own commit is not pushed ([the last commit first](#the-last-commit-first)), its group's last commit stands for it here: that one's runs decide what is cancelled and what is started again.
- **Only that pull request's run.** A run GitHub lists for another pull request on the same commit, or for none (a fork's), goes on.
- **Not run again for a member its group's green last commit tests.** When the group's pushed last commit ran that workflow and it ended green, a member's own cancelled run is not started again, whatever jobs its list shows: a cancelled run lists jobs that would have ended skipped too (2026-12-23, 06:23 PT: #5096's own Sessions run went again beside the green tip that then landed it). It stays the member's stopped run, started again if it leaves the line without landing. A member with a queue commit of its own is judged by its jobs, as before. This holds because no job that checks something runs only for a pull request's own run in a workflow the queue branches start. Checked on 2026-12-23 across agents, lab-infra, brodec and bromigOS: the only such jobs are brodec's two image `impact` jobs (wake-relay, WARDEN). They only decide whether a pull request may skip its image build; a queue commit always builds the image, and a failed `impact` builds it too. A workflow the queue branches never start (image and package builds) is never cancelled, so it ends on its own. `mergequeue/tests/triggers_cases.py` fails when such a job appears in this repository's workflows.
- **Never a pull request that changes a workflow file.** Its own files are read, from where it left the default branch: its queue commit may add less, when the entry ahead made the same change. It may have to be landed by hand, on its own checks.
- **Started again** when the entry leaves the line for any reason but a merge, while the pull request is still open on the same head: the newest cancelled run of each workflow on it, also one a person cancelled to make room. So it never sits there without a result. Each run the queue cancels is written down first, and each start is asked for again at every step until GitHub answers, for a day.

**A cancelled check is no failure**, anywhere. `head_state` (`scripts/agentlib/planner.py`) counts it as pending, so nothing is green on it and no fix run or builder's note starts from it, and a fix run is not told it failed. If nothing else is open and nobody started them again within 15 minutes, the tick does (a `Stalls` line, shape `cancelled`). When a run that began after that is cancelled too, it counts as the change's: GitHub also ends a job that ran out of its time as cancelled. A head the queue took out red goes to its writer at once, without waiting for its own checks.

So a pull request in the line can show cancelled checks. The queue's own commit has the result.

**Nothing runs for a change that has left.** When an entry lands (on its own green or vouched for by one behind it), is taken out, or its queue commit is built anew, the line cancels that commit's runs in the same step, waiting and going alike. On 2026-12-22 lab-infra#1991's `validate` ran for ten minutes on one of the two landing machines after it had landed, while the next three waited. A cancel that GitHub refuses or doesn't answer is a line in the log, and the step goes on. A commit still in the chain is never one of them.

### Main tests nothing twice

A push to main lands exactly the files the queue tested. So the first job of each workflow the queue also runs asks GitHub for a successful run of that very workflow on a `merge-queue/**` commit with the same tree (`scripts/tested_tree.py`, seconds on the gate jobs' lane). Found: its tests are skipped, and `publish` starts at once. Not found, or no answer: everything runs. That is so for a merge by hand, and for an entry landed on the word of one behind it before its own tests had ended.

- **A tree inside a green queue commit's line** counts too. The line pushes only the last commit of a group when tip-first is on, so the entries ahead of it have no run of their own. The first job then looks at the newest ten successful queue runs of the workflow, at most twelve commits of each one's first-parent line (GitHub's commits list). A queue commit there with this very tree is "tested", and the log names the run's commit and that queue commit. The run's own commit is not looked at a second time: two runs of one tree stay "everything runs". A commit that no green queue commit holds is never skipped, and a re-run tests everything.

- **Why** (2026-12-22): main's runs waited behind every pull request's. The store's image had been waiting for over an hour, on tests that had passed in the queue, and thirteen runs of main's `CI` stood in the same line.
- **What main does test** asks for the runners of the merge lines, and an image that needs the Docker pool for main's own (`ghost-shift-docker-main`): no pull request's job stands before it there.
- **A re-run of a main run tests everything**, always.
- **Is main itself broken?** The queue asks that of main's checks ("When the default branch fails it too"), and a skipped one says nothing by itself. For a commit this queue landed, the answer is its queue commit's, for an hour. After that the queue starts main's run again, once, and an entry that failed twice waits for what it says, 45 minutes at most. Only a run that did nothing but ask, `CI`'s: one that published would publish an old commit again, and those suites all run on main four times a day anyway.
- **The shift doctor says so** when an image has waited 20 minutes (`publish-waits`, [shift-doctor.md](shift-doctor.md)).

### A draft runs its short checks

A push to a draft runs only what takes about a minute: which runner the tests use, and whether the public build holds nothing private. The unit tests and the image builds wait until the pull request is marked ready, which starts them on its newest commit without a new push. Of the newest hundred open pull requests 24 were drafts on 2026-12-22, and each push to one took about ten minutes of the machines the line waits for. A draft that is queued is tested whole all the same: the queue's own commit is a push, never a draft's.

A skipped check of a draft looks green on GitHub. It lets nothing through: GitHub merges no draft, and the line tests every change itself.

## From where a change is merged

A queue commit merges an entry from where its branch left the default branch, as GitHub does when it lands it, so what is tested is what lands.

git cannot always find that place by itself. An entry lands as a squash, so the default branch and the chain behind it hold the same change in two commits with no history in common. A branch made after the landing starts from the squash. Merged onto a chain from before it, git goes back further, sees the landed change made on both sides, and calls it a conflict. On a busy evening the chain never goes back to the default branch's own history, so such a pull request waited for ever (2026-12-17: control#3786, #3728 and #3767, after #3724 landed). Where the chain had since taken part of the landed change back, git put it in again, with no conflict to show for it.

`merge_from` names the place, and only when the chain holds it:

| Where the branch left the default branch | What happens |
| --- | --- |
| In the chain's history (an old branch, or one stacked on an entry) | git finds it by itself, as before |
| Not in its history, but a commit of the chain's own line has exactly the same files (a queue commit and its squash) | it is named, and the change is merged from there |
| Neither: the default branch has something the chain lacks | nothing is built, so nothing can be green. The entry waits, said once in the log, and is built once those ahead of it have landed; those behind it go on without it |

When nothing is ahead of it, the default branch moved during that very step: the step ends and touches nothing, and the next one reads the new tip. The lab forge's lane uses the same rule.

## Several changes in one test: measured, not built

Testing two or three entries as one commit, and halving when it is red, was built and measured on 2026-12-22, and left out. A replay of a week (340 good changes, 17 bad ones; none let in, none thrown out wrongly, either way), minutes from queued to merged:

| Load, machines | Each alone: mean / p90 / longest | In groups: mean / p90 / longest | Machine hours |
| --- | --- | --- | --- |
| that week's, 5 | 9.3 / 12 / 36 | 9.3 / 11 / 46 | 56.5 to 53.8 |
| twice, 5 | 10.7 / 15 / 46 | 10.7 / 16 / 52 | 58.5 to 53.7 |
| twice, 3 | 13.9 / 23 / 64 | 13.3 / 21 / 74 | 57.5 to 51.1 |
| four times, 5 | 16.1 / 29 / 74 | 16.7 / 36 / 94 | 65.7 to 61.4 |

Groups save 5 to 11% of the machine hours, and nobody waits less: the mean gains at most 0.6 minutes, and the longest wait grows. Testing more than six entries ahead changes no wait either, at any of these loads. It only starts more runs that are thrown away.

## The safety net

A queue commit is tested by the suites its own change starts. So two changes can pass one after the other and still break each other: one changes what a suite tests, the next changes something that suite needs but its path filter doesn't name. Neither's queue commit runs that suite on both, and neither does a push to main, which follows the same filters. What catches it is a run of everything on main:

| Repository | When all of main is tested |
|---|---|
| agents | `ci.yml` tests everything on every queue commit, and on a push to main that the queue did not test. The other suites (`broker`, `controller`, `deskview`, `diagrams`, `lead`, `merge-queue`, `sessions`, `shell`) four times a day on GitHub's schedule, at 01, 13, 17 and 21 UTC. They publish nothing then. The desk's image is tested on main only when something it carries changes, which is most pushes |
| lab-infra | `validate` tests everything on every commit, in the queue and on master |
| brodec | `ci.yml` runs every suite each night (10:17 UTC). Its images are built only when their own files change |

A red one is heard: the shift doctor looks every hour, runs a single failure again once, and after two hours files a ticket that starts a ghost ([shift-doctor.md](shift-doctor.md#a-red-default-branch)). So such a clash is on main for two to three hours before its ticket; it is not stopped before it lands.

The lab forge's candidates run everything but the broker's and the session store's tests, which follow GitHub's `paths` there too. **Nothing on the forge tests all of main on a schedule yet**: once this repository lives there and GitHub's schedule no longer sees its main, those two need such a run.

## The runners of a queue commit

A line waits for its queue commits' jobs, so on a push (`merge-queue/**`, and main since 2026-12-22) the plain workflows ask for runners that pull requests can't take (2026-12-18). Until then a queue commit's jobs waited longer than a pull request's on every busy pool: 44 minutes against 16 at the median on the larger one.

Each `runs-on` names the line's runner first, and after it what it always asked for. Only a private repository whose `CI_RUNNER` is the lab's asks for it. The gate job keeps its own small lane, which is fast for everyone. The sets and their sizes are the lab's (lab-infra `docs/ci-runners.md`, "The merge lines' runners"). A new job in a workflow that runs on `merge-queue/**` needs the clause too: `tests/test_this_business.py` says so.

## Moving one to the front

Comment this record on a pull request that is already queued, with the head that is queued:

```
<!-- merge-queue {"op":"front","sha":"<the queued head, 40 characters>"} -->
```

or, to queue one ahead of the rest in the first place, add `"front": true` to its `enqueue` record. It goes right behind the changes whose queue commits are under test, in the order they stand, and ahead of everything else. Of two, the last asked is ahead. `merge_queue.py status` marks it `(front)`.

- **Who.** Only an account that may queue: the engine, this queue and `MERGE_QUEUE_PEOPLE`. Anyone else's record is ignored, with a line in the log.
- **For that head only, since it was last queued.** A new push, or being dequeued and queued again, ends it. A record that moves nothing is answered on the pull request with why.
- **The order and nothing else.** It still needs an enqueue record and every green check. For a pull request that is already queued use `front`, not a second `enqueue`: a person's `enqueue` takes the place of the engine's, with the approval it carries.
- **A whole order in one record.** Comment this on any queued pull request of the line, naming each change with its queued head, in the wanted order:

  ```
  <!-- merge-queue {"op":"order","order":[[5437,"<head>"],[5391,"<head>"],[4974,"<head>"]]} -->
  ```

  It counts as one `front` record on each change it names: the first named goes ahead of the second, and the whole order goes ahead of every front asked before it. Who may write it, and which head and time count, are judged as for a `front`; a change named at another head is not moved, and the log and its pull request say why. One record is a whole request, so it doesn't wait for the 20 quiet seconds. `"now": true` works as for a `front`. `coordinator/behind-tests.py` writes one of these instead of a `front` record per change 1.3 s apart.
- **Before those in test too: `"now": true`** in the `front` record. Those already being tested are then built again behind it, so their checks start over.
- **Not a change whose own check failed.** A change whose own check really failed (failure, timed out) on the very head it was queued at is not moved, and the log and its pull request say which check. One whose checks are only queued, going or cancelled is moved as before. GitHub is asked at most every ten minutes for each head.
- **Records less than 20 seconds apart are one request.** None of them counts until 20 seconds have passed with no new one, so an order asked for in pieces is never seen half made.
- **Why behind, not ahead** (2026-12-22, 14:23 PT): fourteen changes were moved up one by one. The line stepped halfway, saw a half-made order and built everything again. control#5280 (six checks green, one left) and #5126 (six green, three left) began again: about 20 minutes and two full sets of tests lost.
- **Tip-first:** "in test" is the whole group under test, up to the last commit pushed. Those waiting behind it for a turn are not.
- **One in test that leaves** (red, or taken out) lets nobody in ahead of the others still in test. Only the fronted change moves: every other keeps its place, including one waiting among those in test (a conflict, a pull request that could not be read).

The `front` command does the same from where the queue runs.

## One parent

A queue commit has one parent: the commit before it, which is the default branch or the queue commit of the entry ahead. The pull request's head is not a parent. It is a line of the commit's message, `Queue-Head: <sha>`.

**Why.** GitHub starts a new branch's path-filtered workflows by the files it changed. For a commit with one parent that is on GitHub already, it compares with that parent: the entry's own change. With the pull request's head as a second parent it compared with the commit where the pull request had left the default branch. Everything the default branch had gained since counted as changed, and those suites ran too. In the week to 17 December that was 1,332 of the 2,185 workflow runs agents' queue started (439 queue commits, checked one by one).

**The head.** The queue writes it in the message and in its own state when it makes the commit. Before a batch lands, for each of its entries, the head in the commit, the one that was queued and the one GitHub has now must be the same, and GitHub pins the merge to it. A commit that names no head, or two, or another than the state has, is never merged: it is built again.

**Whose green it is.** A green commit behind used to have run most of the suites of those ahead of it, by that accident. Now it has run its own. So an entry lands on its own green, or when every workflow its own change starts ran and passed on its own commit or on a later one that holds its change. Skipped is not passed. Until then those behind it wait, as they always did for a head under test.

**What lands is the same**: GitHub's squash of the pull request, with the same author, title and text. So is what is tested: the files of the queue commit. One thing is seen earlier: a pull request branched from another queued one that changes the same lines. GitHub refuses it once the first has landed as a squash; the queue now finds that conflict before any check is spent.

**What it gives up** is what those extra suites found by accident: see "The safety net".

**The way back**: `<repo> parents=2` in `merge-queue.conf` (the lab chart's `parents: 2`). Both kinds are read whichever is set, so switching builds nothing again.

## The last commit first

Off unless a repository is named in `MERGE_QUEUE_TIP_FIRST` (the lab chart's `tipFirst: true`). Then the line builds its chain as before, one commit per entry, but pushes only the chain's last commit. Only that one's workflows start. When it is green, the whole chain lands, each entry vouched for by it ("One parent", "Whose green it is").

**Why** (2026-12-22, 09:18 to 13:18 PT): agents' line built and pushed 122 queue commits. It landed 23 changes, nearly all vouched for by the green commit behind them. Replayed (`mergequeue/tests/test_tip_first.py`), the same afternoon pushes 27.

**Which workflows the last one starts.** For a push to a new branch, GitHub compares the files with the parent of the deepest commit it has not seen. The commits ahead were never pushed, so that is every file the group changes, and every workflow any of them starts. That is GitHub's documented rule; it has not been measured here yet, so the look two minutes after the push stands guard. Before the push, the queue checks each entry ahead against that, with GitHub's rules (`triggers.py`). An entry's own commit is pushed too only when one of its own workflows is not among those the push starts, when the group changes over 2,900 files (GitHub filters on the first 3,000), or when it can't tell. One GitHub saw already, in an earlier tip's push that left the line, brings no files to the new push, so the files are those since the first one it hasn't seen; changing a workflow file is no reason by itself. Two minutes after the push it looks again: an entry with a workflow that no pushed commit behind it started, up to the last one pushed, is pushed by itself. A run of that workflow that ended red on one of them keeps it uncovered. (2026-12-23: lab-infra #1938, #2070 and #1987, and agents #5377, were pushed by themselves though the tip behind them ran their only workflows; each such push kept a green group waiting about 13 to 16 minutes.)

**An entry that was never pushed** is "not tested yet" (`untested` in the line), never red and never "not started". GitHub is never asked about its commit, so nothing of it counts as cancelled, missing or lost, and nothing of it runs again. It is pushed, and judged on its own commit as before, only when:

- the last commit is red after its one re-run. Before that re-run, the queue looks for the change that holds the failing test: when the jobs' logs name every failing test, the default branch doesn't fail them too, and each failing test is new with one and the same change of the group (its function is in that change's own commit, and not in its file on the default branch, or the file isn't there), that change is said in the log and taken out at once (2026-12-23: lab-infra#1919 and #1959, found by hand with `git log -- FILE` over the queue commits). Those left are built and tested again without it, with no second run and no search. A failing test the default branch already has goes the old way, re-run and searched: that one change edited its file proves nothing (control#5403 broke `test_this_business.py`, and #5456 edited it the same night). The log then gives that change only as a hint. Machine failures and the default branch's own failures are looked at first, as for any commit. The green ones ahead land, and the first red one goes.
- the last commit is held (the default branch fails the same checks), or no checks ran on it.
- it is green but has not run and passed every workflow the entry starts.

Such an entry goes out as a new commit with the same files on the same parent. GitHub has already seen the original in the last one's push.

**A workflow file GitHub won't take.** A merged workflow file nobody owns never gets a queue commit, as before: that entry waits and those behind it are built without it. If GitHub refuses the last commit's push all the same, the chain is cut before the change it refuses. That is the first entry of the group whose own commit changes the workflow file GitHub names. It is taken out as any refused queue commit is, never marked red, and the next step builds those behind it without it.

**A member GitHub refuses to merge.** Sometimes the group's last commit is green but GitHub refuses to merge one member of it (2026-12-22: control#5008, "Resource not accessible by integration"). That member is not taken out. It keeps its place as "refused, tested green" for 12 hours (`REFUSED_KEEP`), and the line says so once, on the pull request and in the log.
- Those behind it are built again without it and tested again; they are the only ones.
- The same green tip proved those behind it (`state["proven"]`), and they land without a new test if a person lands the refused one by hand. Each must still be open at the very head that was tested, and the default branch plus that head must be exactly the files that were tested; after each landing, the default branch must have exactly those files. These are the conditions of the coordinator's `land-tested.sh`. The first one that differs ends it, and the rest are tested again.
- After 12 hours the refused member is taken out with GitHub's words, as before.

**After a start**, with nothing kept, a member not pushed belongs to the first pushed commit behind it that is a group's last. One pushed by itself as a member says so in its commit (`Queue-Group: member`, or the reason older images wrote) and is never taken for one (2026-12-23, 03:15 PT: #5181 was, and #5377 was pushed and run again).

**Groups.** A commit under test is not thrown away when entries join behind it. They wait, and the next step pushes the new last commit as the next group's, on top of the first. At most two groups are tested at once; a third waits until a group's last commit has left the line. A group is written down before its last commit is pushed. Without that record (a step that ended early, an older state), an entry not pushed belongs to the first pushed commit behind it, which holds its change. The shift doctor's `unproven_main` proves those entries by their group's last commit, which landed seconds after them.

**What lands is no less tested.** Every workflow an entry's own change starts must have run and passed on its own commit or on a later one that holds it. That is the same test that lands vouched entries today. What changes: the default branch runs in full for an entry whose own commit never ran ("Main tests nothing twice" finds no run with its tree). Only the last entry of a group is skipped there.

## Its own folder

The queue keeps its git folders, its state and the approvals files it reads (`approvals-<commit>`) in `MERGE_QUEUE_STATE`, an emptyDir with a size limit in the lab. On 2026-12-23 the pod was evicted every few minutes for going over it (4 GiB, then 10), and nobody could see what grew. Now:

- **It says its size.** At the start and once a turn, the log has the folder's total and, for each folder directly under it, its size, its packs, its loose objects and its leftover `tmp_*` files. Approvals folders are one line, loose files another. When walking the folder takes over a second, this happens at most every five minutes. The metrics have `merge_queue_state_bytes{folder=…}` and `merge_queue_state_limit_bytes`.
- **It warns at 70%** of `MERGE_QUEUE_STATE_LIMIT` (bytes, or `10Gi`), at most every five minutes, before the pod is evicted.
- **A fetch cut short leaves nothing.** A git the forge lanes stop for its time leaves a `tmp_pack_*` nearly the size of what it fetched (three cut-short fetches of agents left 47, 84 and 131 MB). That git's own `tmp_*` files are removed at once (`forge_git.drop_tmp`, only files written since it started, only in its folder). In the queue's own git folders, `tmp_*` files older than 15 minutes are removed at the start and between turns: no git here runs that long.
- **git's own gc never runs in a turn.** The queue's git commands carry `gc.auto=0`, so no gc runs detached beside the next command. Between turns, each of its own git folders gets `git gc --auto` every 30 minutes, with nothing else running in it.
- Only the newest three approvals folders are kept, once an hour old; a missing one is made again when asked.

## The cut-over

The workstation queue keeps running until the lab's queue has merged for a week with no lost merge. The steps, in order:

1. **Shadow.** The chart starts with every repository listed `shadow`. The lab watches the workstation's queue and agrees with it, or says where it does not.

   Read it in Grafana or Prometheus: `merge_queue_would_merge_total`, and `increase(merge_queue_lost_total[1d]) == 0`.

   For the owner, once: create the App and install it on the organisation's queued repositories:

   ```
   bromigos connect github --company bromigos --merge-queue
   ```

   This writes `fleet/generated/bromigos/github-merge-queue-app-id`, `-key` and `-installation`. The chart's ExternalSecret reads them.
2. **Drive, one repository at a time.** In lab-infra `helm/merge-queue/values.yaml`, drop `shadow` from one repository's line. In the same hour, remove that repository's line from the coordinator's `merge-queue.repos`, and make the coordinator's gates wait with `--no-drive`, so that only one queue steps it.

   The workstation's `drive-all` releases the repository at its next round. The workstation service itself keeps running for the rest.

   Set `MERGE_QUEUE_PEERS` (values `peers`) to the coordinator's login, so its earlier `dequeued` records still count.
3. **A week.** Every repository is driven by the lab, and `increase(merge_queue_lost_total[7d]) == 0`. Then, and only then, stop the workstation service:

   ```
   systemctl --user disable --now bromigos-merge-queue
   ```

   Nobody but the coordinator runs this, and only after that week.

To go back, put the repository's line back in the coordinator's `merge-queue.repos` and mark it `shadow` in the lab's values.

## The lab forge's lane

F4 of the lab forge ([control#2863](https://github.com/example-org/control/issues/2863); the architecture page "Less GitHub, fewer waits", section 9). A ghost's change is reviewed on the lab forge before GitHub sees it, and reaches GitHub as one pull request whose CI runs once. The lane is this queue's, in the same pod, under the same App.

**Where it starts.** A ghost's run that its reviewer approved does not push to GitHub when its project has `forge_review: true` in projects.yml. Its agent job has already handed the commits to the forge's working copy (`<owner>-work/<name>`, branch `agent/issue-<N>`; F2). The finish job writes the engine's record on the issue instead (`<!-- agent-lab {"head", "title", "review", ...} -->`, then the change's description and receipt) and labels it `agent-lab-pr`, so the planner starts nothing else on it.

**Turning it off** (agents: since 2026-12-24, before its move to the forge). Deleting `forge_review` changes only where work approved from then on goes: from its run straight to GitHub, one pull request with its own CI. A run uses the setting of the commit it started from, so one already going when the line went still hands its change to the lane. The lane carries what is labelled `agent-lab-pr`, whatever the setting says, and the Reviews ledger's verdict on a carried change counts as before, so nothing is reviewed again for it. One sent back is still carried on by its next attempt (work.py `came_back`). Turn the lane itself off only when no open ticket has the label.

**Who opens it and who approves it: the account broker.** On Forgejo one permission covers pushing, merging, approving and writing a check's result, so what lands a change must not be what vouches for it. The finish job also hands the record on in one file, and the run's last job, **Open the lab pull request** (`scripts/lab_pr.py`: no model, no GitHub token, an identity token), gives it to the broker (`POST /v1/forge/pull` `{repo, issue, head, title, text, review}`; `broker/forgetokens.py` `propose`). The broker holds the forge's account. It brings `agent/issue-<N>` to exactly the approved commit, replacing an earlier attempt's work there, opens the lab PR as `ghost-builder` and posts `APPROVED` as `ghost-reviewer` at that commit. Two optional fields: `approve: false` opens it (or finds it at that head) and approves nothing (a change for a person, one published for its checks, a fix round), and `labels` (`agent`, `agent-gated-path` only) are put on it first, so a gated one is answered `held` and never approved. In a repository whose main lives on the forge it never deletes `agent/issue-<N>` while a pull request comes from it (Forgejo would close that pull request): it answers `branch_has_pull`. It answers `opened`, `approved` or `there`, or what stopped it: `absent` (the forge does not hold the commit), `moved` (the branch left it meanwhile) or `not_ours` (someone else's pull request holds the branch). In a moved repository it also answers `over` when a pull request with this very commit as its last was closed or landed: a step that lost its machine and asks again never opens it a second time, and new commits on the ticket still open their own. The ask may be repeated, and the job repeats it for 12 minutes while the broker or the forge is away. It never fails the run: the job's warning says what happened.

**What the lane does**, every minute, for each repository `merge-queue.forge-land` lists:

0. **Opens the lab PR, when the broker has not** (until the lane goes through the forge's door, control#2863; then only the broker can). For each issue labelled `agent-lab-pr` whose last engine record (`bromigos-agent[bot]`'s; anyone else's never counts) names a head that is the forge's `agent/issue-<N>`, it opens the **lab PR** onto the working copy's default branch **as the writer's ghost** (`ghost-builder`, "Builder · Max") and posts the reviewer's verdict **as the reviewer ghost** (`ghost-reviewer`, "Reviewer · Ruth"): `APPROVED` at exactly that head, with the review's words. Forgejo's `Sudo` does it, so each carries the ghost's own name. When an earlier attempt's unreviewed work held `agent/issue-<N>`, the run's handoff push was refused and its work went to its own WIP branch: the record names that branch, and when it is exactly the approved head the lane points `agent/issue-<N>` at it first (the approved attempt replaces the unreviewed one). A head not on the forge within 30 minutes hands the issue back.
1. **Takes** each open lab PR from a `ghost-*` user on `agent/issue-<N>` whose reviewer ghost's last review is `APPROVED` at its head.
2. **Rebases it** onto GitHub's default branch as one commit: the lab PR's change, its author kept, its title, and `Lab PR:`, `Plane:` (private repositories) and `Closes #<N>` in the message. Up to `build` entries at once, as a chain: each is built on the one ahead of it, so each is the would-be default branch with it. A conflict, or nothing left to change, takes it out.
3. **Tests it.** `test=github` (the default, until F3's runners take every repository): the GitHub pull request's own CI is the test. `test=lab`: the commit is pushed to the working copy's `merge-queue/<base>/lab-<n>` first, and only a green combined status from the forge's runners lets it go on; red, or nothing within 90 minutes, takes it out. F3 switches a repository by its line.
4. **Ships it**: one push to GitHub's `agent/issue-<N>` and one pull request, label `forge-shipped`, carrying the lab PR's text, its link (a public repository's names it without the LAN address), and a hidden `forge-ship` record of the lab PR, its reviewed head and the shipped commit. The pull request's CI runs once, on that commit.
5. **Lands it.** When that CI is green, by this queue's rule (seen the same twice a minute apart, nothing still going, a red result re-run once, "held" when the default branch is red there too), the default branch is **fast-forwarded** over the entries at the front of the chain that are each green **themselves**: none is vouched for by one behind it. Right before the push, each commit is read from GitHub again (`Queue.unproven`). Every check that `merge-queue.required` names for the repository must have run on that very commit and succeeded, every workflow run of it must be over and have ended well, and no other check of it may have failed or been cancelled. Queued, missing, skipped or cancelled is never green; an answer that cannot be read lands nothing. A repository with no required check has no lane. (2026-12-16 and 17: control#3608, then #3687, #3688 and #3689 together, landed with their checks still queued. "No checks" had counted as green while the default branch's own checks were still going.) It is the same commit that lands, so GitHub marks each pull request merged and closes the issue. The lane then points the lab PR's branch at the landed commit, and once the mirror brings it into the working copy, Forgejo marks the lab PR merged (`AUTODETECT_MANUAL_MERGE`). One not marked within an hour is closed with its link. A protected default branch refuses the fast-forward: GitHub squashes the first entry instead, and its lab PR is closed with the link.
6. **Takes out** an entry that cannot land (red after its re-run, no checks on its commit within 10 minutes, a conflict, the control repository's closed paths, someone else's push to its branch, a lab PR that changed or lost its approval). Its pull request and its lab PR close with the reason, the lab branch is deleted (its commits stay on the closed PR), and the issue gets the reason and loses `agent-lab-pr`. The planner then starts a new attempt, or (closed paths, a branch already in use) the issue is labelled stuck for a person.

**Turns.** The queue and the lane drive one default branch, so they take turns: the lane ships nothing new while the queue's own chain is under test, and the queue builds no new queue commit while the lane's chain is under test. A lane kept waiting 30 minutes gets the next turn: the queue builds nothing new, finishes its chain, and only then does the lane ship. So neither's CI is spent on a base the other moves (2026-12-16: the lane's first change, control#3608, was rebuilt when the queue merged a builder's change under its CI).

**What it never touches.** It never adds `merge-queue` and never builds `merge-queue/<base>/pr-<N>` branches, so the workstation's queue (`merge_queue.py`) never sees a lab change. GitHub's default branch moving under the chain (another driver merged, or a person pushed) means the chain is rebuilt on it and its CI runs again: `merge_queue_forge_rebuilt_total`. With the lab driving the whole repository and the turns above, that is a person's push or the workstation's queue in a repository it still drives. A rebuild keeps its new record in the lane's state before the push and writes it to the pull request after, and keeps it until a later step's read of the pull requests shows it. A step that stops between the two leaves it for the next one, which first reads the pushed branch with git (`ls-remote`, which does not lag): at the record's commit, it writes the record into the body as it is then and ends the step; else the push never landed and the record that names the real head stands. A failed read or write fails the step and keeps it; a merged or closed pull request lets it go; an open one is never let go while GitHub's read does not show the record, and the lane says so every ten writes. So an approved change is never taken out because its record lagged its head.

**Its forge account.** The forge's engine account (`forge-engine`, an admin, so it may act for the ghosts with `Sudo`; lab-infra `helm/forgejo`, "The engine's door"). Its username and password are files in `MERGE_QUEUE_FORGE_DIR` (in the lab, a Secret copied from the forge's namespace), sent to git by the environment, never argv. Settings: `MERGE_QUEUE_FORGE_URL` (the forge's in-cluster address), `MERGE_QUEUE_FORGE_WEB` (the address people open), `MERGE_QUEUE_FORGE_SUFFIX` (`-work`), `MERGE_QUEUE_FORGE_REVIEWER` (`ghost-reviewer`), `MERGE_QUEUE_ENGINE_LOGINS` (more logins whose records count, besides the engine's). No file, no account or no URL: the lane waits, says so once, and the queue goes on.

**Stopping one by hand.** Closing a shipped pull request stops that change: its lab PR is not shipped again at that head, and its issue is labelled stuck for a person.

**`merge-queue.required`**, `<repo>: <check name>` a line: the checks a commit must have passed to land. The queue's own entries need them too, on their queue commit.

**Workflows that should have started.** A workflow filtered by path that GitHub never started leaves no check, so it looks like one that wasn't needed. Before a queue commit counts as green, the queue reads that commit's workflow files and the files it changes, works out by GitHub's own rules which workflows the push had to start (`mergequeue/triggers.py`), and compares them with the ones that ran. One that never started gets a second chance: after 2 minutes the queue pushes the same files once more, as a commit of its own on the same parents, and says so in its log. (All the workflows a push starts appear within seconds. Pushing the same commit again is no push to GitHub, and few workflows can be started by hand.) The entries behind were built on those very files, so their checks go on. If the second push doesn't start it either within 10 minutes, the entry is taken out with the workflow's name (`sessions.yml=NEVER_STARTED`), without waiting for its other checks. So is a workflow file the queue can't read. **One switched off in GitHub** (by hand, or by GitHub for lack of use) is not called missing, and gets no second push. It blocks only when a required check (`merge-queue.required`) is in it, and the reason then says `ci.yml is switched off in GitHub`. Otherwise it is one line in the log for each queue commit and stops nothing: switching a workflow off is somebody's decision, and the required checks are what a repository has said it can't do without. A repository that wants every switched-off workflow to block can have a required check of its own for that (bromigOS#619's `CI ok`). A green entry lands the ones ahead of it only where every workflow their own commits had to start ran well on its commit too. GitHub reads only the first 300 changed files for a path filter, so a larger change can miss its tests and is taken out: split it.

**Workflow files.** The queue's App has no `workflows` permission, so GitHub refuses any push of it that holds workflow content GitHub hasn't got (control#3920 and #3955 on 2026-12-17). A pull request's own change to a workflow file is content GitHub has, and is pushed and lands as any other. The refusal comes when the pull request and what is under its queue commit both changed the same workflow file, so the commit holds the two merged. The queue checks for that before it pushes: never pushed, the entry is taken out at once as a conflict, "its `.github/workflows/<file>` conflicts with what main gained since it branched, … rebase it onto main and queue it again", and its writer rebases it (the engine hands a conflict back on its own). Behind an entry that changed the same file it waits, as for any conflict with those ahead, and is taken out if that one lands. A push GitHub refuses about workflows anyway is taken out at the first refusal, not the third. Each counts in `merge_queue_workflow_refused_total`, and the shift doctor's `merge_queue_workflows` files one ticket a repository with the owner's one step that would end it: the App's Repository permission "Workflows: Read and write", accepted on the organisation's installation, then `<repo> workflows=app` in `merge-queue.conf` (the lab chart's `workflows: app`).

**Carrying work out without landing it** (`merge-queue.forge-gate`). The lane still opens each lab PR from its record, then opens each approved change as one ordinary pull request, on its own on the default branch, and does nothing more: no chain, no rebuild, no landing, no turn held. The gate and the queue test and merge it like any other, and its branch is theirs to rebase. Once it merges, the lab PR is closed with its link. This is how approved work leaves the lab while the lane may not land. A repository listed for both is only carried. In either mode a change whose issue is closed is not shipped.

**The engine queues what was carried.** A carried pull request is the merge queue App's, so no run of the engine's can review or fix it, and before 2026-12-22 a person queued each one by hand. Now the tick queues it itself, by exactly the rule it queues its own by (planner `handle_pull`, Act `merge`), with one difference: the Reviews ledger's verdict that counts is the one at the **lab head**, against the base the lab head left the default branch at, or against a later commit of the default branch with that base among its ancestors: the reviewer's diff is then exactly the same change (`labgate.reviewed_against`, one helper for the planner and Act; GitHub's compare status answers, and an unanswered one waits). Until 2026-12-23 only the first counted, and 13 approved, green changes went back to their ghosts because the default branch had moved between where each lab head began and its review. When that approval no longer stands (the default branch moved into the review contract, say), the change is not sent back to be written again: like a bot's change it gets a **fresh review** (`review.yml`) of the pull request's own head, the commit the proof shows is the lab head's change, under today's rules and the narrowing published for the lab head, and stays open meanwhile. That verdict counts only from a review run of that very commit, with the proof valid for that head when it is read (plan and Act), the Runs ledger naming the lab work's writer, and a reviewer of another family; with no writer on record it waits. Changes asked or red checks still send it back to its ghost. An engine hand-back that says all checks green, whether or not the lane can still tell it for the engine's (its state goes with a start), never closes the lab PR, frees the issue or is refused: the lab PR, still open at its approved head, is carried again, once per branch; a second green one goes back as any other (`Lane.green_again`, `lift_green_backs`). What the lane refused lives in its state, which goes with each start of the pod; so before it first ships a lab head in a new state, it reads GitHub's closed, unmerged carried pull requests for that branch, and one whose record names this lab PR at this head refuses it again, as a pull request closed by hand did before the start (`Lane.clear_on_github`). One the lane closed itself as stale (its own unedited "Closed by the lab merge queue:", which promises the approved head is carried again) does not, once: a second stale closing at that head refuses. "Taken out of the lab merge queue" refuses as before. One GitHub does not answer for ships nothing that step. The engine counts the same way: an earlier green send-back does not make the next one a person's the first time. What makes the commit on GitHub stand for that lab head is the lane's **proof**:

- When it carries a change, the lane makes the GitHub commit's change again on the lab head's base with git (`Lane.same_change`: a merge with nothing resolved by hand) and requires exactly the lab head's tree. Trees, not patches: the same lines landing elsewhere, a mode, a name, a binary or one more file all fail.
- It then writes one comment as the App on the pull request, `<!-- forge-ship-proof {"base":…,"forge":…,"head":…,"issue":…,"sha":…} -->` (`ship_proof`), again at the next step until GitHub took it.
- The engine reads only the App's own comments (agentlib/labgate.py). One that was edited, two that name one lab head with two commits or one commit with two heads, another issue or two bases: no proof, and nothing is queued. Act reads the proof and the verdict again just before it queues (reviewguard `check`).
- **Every carried pull request open without a proof** gets one at each step, by the same check, from GitHub and the forge alone: never the lane's kept state, never the pull request's text (2026-12-23: 31 open, none landing; the state that named their lab PRs went with each start of the pod, and those carried before proofs existed never got one). Its lab PR is the open one for the issue its branch names (`agent/issue-N`). That lab PR's head must be the approved one, the commit must be on the default branch, and `same_change` must hold. A lab PR closed since without being merged counts too when its reviewer's last review approves its very head: its change was reviewed. A proof the App already wrote on it for that very head counts as written. Finished, approved work isn't thrown away for what a start forgot. While its lab PR is still open, a pull request the lane doesn't know as carried from that very head is only closed, with why, when its lab PR's head moved on, isn't approved yet, or isn't the same change: the lab PR, its branch and the issue stay as they are, and the approved head is carried afresh, with its proof, or once it is reviewed. Only a freshly carried one that fails again, or one with no open or approved lab PR at all, goes out and back to its ghost. The second time for an issue, counted from its earlier carried pull requests closed unmerged, a person decides.
- **Its own runs that only ended cancelled** (a runner stopped, a newer push, the line's `stop_pull_runs`) are started again, twice at most each (`RESTARTS_MOST`), looked at every ten minutes (`LANE_RUNS_LOOK`). Not while it is in the merge line, where the line's commit tests it. A run that really failed is left as it is.
- No proof: the lane does not open the pull request. It says why in its log and on the issue, and the change goes back to its ghost: a new attempt from the default branch, reviewed again. The second time for one issue, a person decides (`NO_PROOF_TRIES`).
- While its own workflows run, a planning round asks for its pull request and those workflows, and nothing else (`lab_checks_run`). Its proof, reviews and comments are read once they have ended. A conflict, a label, a cancelled or repeated workflow, or a ticket that isn't open is still looked at whole.
- **Red checks run once more first.** What failed of a carried, approved change is started again on the same commit, once (planner `failed_once`, a `Stalls` line of shape `red`), as the line does for its own commits. Green, it goes on with its approval. Red again, or not started again within 15 minutes, it goes back with the names of the tests that failed. Nothing in code lists tests that fail at times: only the repeat decides. Of 28 changes sent back for red checks from 20 to 24 December 2026, 8 had only a suite out of its time or a test that fails at times. The repeat costs the failed job again, about 10 minutes of one test place; a new attempt costs a writer, a review and both test jobs. Only in the control repository, where the tick's own token may start a run's jobs.
- Anything the rule would answer with a review or a fix run (red checks, a conflict, an approval that no longer counts) sends the pull request back the same way: the engine closes it with `<!-- forge-shipped-back person=no|yes -->`, and the lane, seeing only the engine's word, closes the lab PR and frees the issue. A person the second time. When what the lane shipped went with a start of its pod, its own unedited proof on the pull request says which lab PR and issue it was (`Lane.shown`); until 2026-12-24 such a one counted as closed by hand, 21 of 33, and waited for a person. The next attempt carries the change on ([how-it-works.md](how-it-works.md#work-from-the-ticket-before), "A change that came back").

The proof is worth what the App's credential is worth. Its private key is in Vault (`fleet/generated/bromigos/github-merge-queue-app-key`), written create-only by `bromigos connect github --merge-queue`, and read only by the merge queue chart's ExternalSecret into namespace `merge-queue`, the lab merge queue's pod. No workflow, runner, ghost shell or builder holds it, and no job a model runs in can reach it: those reach the lab only through the account broker's API. An organization owner can make a new key in the App's settings on GitHub. Nothing here reads the forge's own reviews: a forge job's token can post an approval there (2026-12-22, lab-infra `helm/forgejo/tests/job_token_proof.py`).

**Testing it all together first** (`merge-queue.forge-trial`). The lane pushes every approved change that is not on GitHub yet as one branch, `lab-trial/<default branch>`: one commit each, on top of one another, and a last one that says what is in it and what was left out and why. If the default branch moves under the step, so that a change can't be built yet ("From where a change is merged", above), nothing is pushed and the next step tries again: it is not "left out". It opens, closes and lands nothing. What only the forge held can then be read on GitHub, and the full suite run on all of it, so a change that passes alone and fails with the rest shows before any pull request is opened (control#3706 was one). The branch proves nothing: no workflow runs on it, so nothing on it ever has a green run, and neither the queue nor the lane reads its name. The same approved heads are pushed once; delete the branch to have it built again on today's default branch.

**`merge-queue.forge-land`**, one repository a line: `<name> [test=github|lab] [build=<n>]`. `merge-queue.forge-gate` has the same lines for the repositories the lane only carries, and `merge-queue.forge-trial` for those it only tries together; one in more than one gets the one that does least. None is the old name, `merge-queue.forge`, which nothing reads or writes any more: an older image reads that one, and would land changes on checks that never finished. So after a rollback there is no lane, whatever the settings say. A repository need not be in `merge-queue.repos`, and its line there (drive or shadow) does not change the lane.

**Counters**, by repository: `merge_queue_forge_opened_total` (lab PRs opened from a record), `merge_queue_forge_shipped_total`, `_forge_merged_total`, `_forge_dequeued_total`, `_forge_rebuilt_total` and `_forge_marked_total` (lab PRs Forgejo marked merged). A shipped pull request that leaves any other way is a `LOST MERGE`, as in the queue.

## Untested commits on main

GitHub's Free plan gives private repositories no branch protection and no ruleset, so nothing there refuses an untested push. The queue watches instead (`watch_main`): at each step, for every listed repository with checks in `merge-queue.required`, driven or only watched, it judges what reached the default branch since its last look, whoever pushed it. Anything nothing proves is a log line (`UNTESTED ON MAIN`) and `merge_queue_unproven_main{repo}` at once, and is read again every five minutes.

What proves a commit:
- **A green run on main:** its own required checks, or those of a queue commit or pull request head with the very same tree. It proves everything under the commit too, because the tested tree contains it.
- **A green pull request on an older main:** a gate's squash whose head passed on a different tree. It is not untested, so there is no alert, but it can still break main, as the log says (`proven on an older main`). It proves nothing under it. A change that landed under a later one with a green run on main (a batch of the queue's) is not called that: the run held it too.

Time proves nothing. In a repository the queue or the lane lands in, an untested commit stays, and holds the lane, until its own checks end green or a green run on a later commit includes it. A restart loses the queue's memory, so it looks back to the last commit a green run on main proves (at most 50 commits). A repository that is only watched forgets after a day.

The lab alerts on the gauge as critical, and the lane lands nothing while it is above zero. It notices after the fact: it does not stop a push. The shift doctor's `unproven_main` is the same judgement once an hour over every repository.
