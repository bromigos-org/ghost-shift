# Automation workflows that run independently of brief generation

ticket 4312 (control#4647) records the existing automation paths under CR-74.
The brief-generator change belongs to control#4362.

Each workflow below is eligible to run without the brief-generator gate
when its own trigger, filters and prerequisites are satisfied. Use the
repository paths for the exact conditions and job dependencies. Keep
their existing runner restrictions, permissions, concurrency rules and
checks. For example, Work and Review retain their own review gates.

## GitHub Actions

In the table, **engine events** means the workflow's configured push,
pull request and merge-group events, including their branch and path
filters. **Build switch** refers to `ENGINE_BUILDS`. **Fleet switch**
refers to `AGENTS_ENABLED`.

| Repository path | Existing entry point | Checks and safeguards to keep |
| --- | --- | --- |
| `.github/workflows/bench.yml` | Dispatch | Fleet switch and App availability at preparation, runner and case checks, artifact hashes, broker admission for case runs, repository tests and case checks before scoring. |
| `.github/workflows/broker.yml` | Engine events or cron | Build switch, unit tests and real Plane check, image config loading and startup checks. Publish from a main push after both test jobs pass. |
| `.github/workflows/cache.yml` | Dispatch | Fleet switch and App availability at preparation, lockfile and store hash checks, entry scan and successful scan before upload. |
| `.github/workflows/ci.yml` | Engine events | Private-repo pool read and public-tree check, test job's kept-work check and public-repo privacy scan, pinned dependencies, repository suite and clean-business copy suite. |
| `.github/workflows/clock-ahead.yml` | Cron or dispatch | Fleet and build switches, suites run with the clock 30 days ahead. |
| `.github/workflows/controller.yml` | Engine events or cron | Build switch, unit suite, image build and lab-style startup. Publish from a main push after tests pass. |
| `.github/workflows/desk-finish.yml` | Dispatch | Fleet switch, runner check, successful fetch and sealed-result verification before recording the output. |
| `.github/workflows/desk-image.yml` | Engine events | Build switch, image build, lab-style smoke check and VECTOR startup under lab pod limits. Publish from a main push after tests pass. |
| `.github/workflows/desk-prepare.yml` | Dispatch | Fleet switch, runner checks, successful preparation and sealed-page verification before offering the call. |
| `.github/workflows/desk.yml` | Dispatch | Fleet switch, runner checks, successful preparation and records jobs, bundle and sealed-record verification, and broker admission before running the desk. |
| `.github/workflows/deskview.yml` | Engine events or cron | Build switch, tests, image build and lab-style smoke check. Publish from a main push after tests pass. |
| `.github/workflows/diagrams.yml` | Engine events or cron | Build switch and diagram render checks before artifact upload. |
| `.github/workflows/heartbeat.yml` | Cron or dispatch | Fleet switch and configured timer before dispatching ticks. Tick applies its own preflight. |
| `.github/workflows/lead.yml` | Engine events or cron | Build switch, tests, image build and lab-style smoke check. Publish from a main push after tests pass. |
| `.github/workflows/merge-queue.yml` | Engine events or cron | Build switch, tests, image build, push-trigger checks and lab-style startup. Publish from a main push after tests pass. The queue still checks the candidate before merging. |
| `.github/workflows/planner-watch.yml` | Cron or dispatch | Fleet switch and planner liveness check. |
| `.github/workflows/public-sync.yml` | Cron or dispatch | Fleet switch, App availability, private repository and default-branch checks, and public-tree build and privacy validation before proposing a sync. |
| `.github/workflows/qa-environment.yml` | Dispatch | Fleet switch, App availability, default-branch and trusted-source checks, pinned manifest and provenance validation, fixed build recipe and anonymous digest-pull verification. |
| `.github/workflows/review.yml` | Planner dispatch | Fleet switch and App availability, planner-start and runner checks, ledger and artifact integrity, broker admission, pre-filter and gate review, and Claude review where required. |
| `.github/workflows/schedule.yml` | Planner dispatch for a scheduled job | Fleet switch, planner-start and runner checks, sealed artifacts and hashes, configured scan and observation steps, broker admission for model work and policy checks before filing. |
| `.github/workflows/sessions-tick.yml` | Cron or dispatch | Fleet switch, configured broker endpoint and runner check before projecting fleet activity into the session store. |
| `.github/workflows/sessions.yml` | Engine events or cron | Build switch, unit and diagram tests, image, bundled diagram and emoji checks, lab-style smoke and board read checks. Publish from a main push after both test jobs pass. |
| `.github/workflows/shell.yml` | Engine events or cron | Build switch, unit and broker media-port tests, image build and in-image end-to-end checks. |
| `.github/workflows/tick.yml` | Cron or dispatch | Fleet switch, cron switch for scheduled runs, runner check and preflight. Plan determines eligible actions and Act retains its authorization and merge checks. |
| `.github/workflows/work.yml` | Planner dispatch | Fleet switch and App availability, planner-start and runner checks, protected-path and bundle verification, applicable repository, contract and lab checks, pre-filter and gate review, and second-family review where required before publication. |

## Forgejo

| Repository path | Existing entry point | Checks and safeguards to keep |
| --- | --- | --- |
| `.forgejo/workflows/lab-candidate.yml` | Push to `candidate/**` | Check the candidate commit with the unit tests on arm64 and the clean-business copy, copied lead and broker suites. At home the copies ask for arm64 machines too: the queue is short of amd64 ones. The broker's and the session store's tests end at once when main's rule says the change needs none of them; any doubt runs them. Preserve the status names the engine follows. |
| `.forgejo/workflows/lab-checks.yml` | Push to `builder/**` or `candidate/**` | Test the triggering commit on amd64 with read-only checkout and pinned dependencies. A candidate gets the same tests on arm64 from `lab-candidate.yml`, a builder's push doesn't. Keep both named statuses, and give neither job a condition, so a skip cannot count as a test pass. |
| `.forgejo/workflows/lab-pull.yml` | Lab pull request | Test the pull request's commit: the unit tests on arm64, the unit tests in a copy for another business, and the public build. Keep the three jobs word for word those of `lab-checks.yml` and `lab-candidate.yml`, under names of their own. |
| `.forgejo/workflows/lab-images.yml` | Push to `candidate/pr-*` | Made by `.forgejo/lab_images.py` from GitHub's workflows: build and start each changed image on a machine of its own. Keep the first job without a condition, and never a sign-in to a registry. |

Workflow files remain protected under [the repository's security rules](security.md).
The existing review and merge rules apply to changes that these workflows produce.
