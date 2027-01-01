# The lab's pin bot

The lab pins every image it runs by commit and digest, in its infrastructure
repository, and Argo CD deploys what that repository's default branch says.
Its "Lab follows main" bot (the lab's `lab-follows-main.yml` and
`scripts/pins/`) moves those pins to each image's newest build on its source
repository's main branch, in one pull request, every 15 minutes. The
broker queues that pull request for the coordinator's merge queue when it is
green, never while a desk is in a call ([The merge](#the-merge)). This page is the engine's side: the GitHub App the bot writes
with, how the owner makes it, how the bot gets its tokens, and how its pull request merges. The bot itself
is documented in the lab's repository (`docs/OPERATIONS.md`, "Lab follows
main").

## The App

A third GitHub App of the company, beside the egress App
([connections.md](connections.md), "The egress App") and the events App
([events.md](events.md)):

| | |
|---|---|
| Permissions | Contents: write, Pull requests: write, Metadata: read. Nothing else. |
| Webhook | none (inactive), no events |
| Installed on | the lab's infrastructure repository alone (Only select repositories) |
| Entries | `generated/<company>/github-lab-pins-app-id`, `-key`, `-installation`, field `value`, create-only |

The owner makes it with one command, from any computer on the lab's private
network, and two clicks on GitHub:

```bash
COMPANY=bromigos   # the company's name in the lab's settings: bromigos or northwind
bromigos connect github --company "$COMPANY" --lab-pins
```

**Create GitHub App** (the command's page posts the App's manifest), then
**Install**, choosing **Only select repositories** and the one repository the
lab's settings name (`connect.businesses.$COMPANY.github.labPinsRepository` in
the lab's session-store chart). The connections receiver converts GitHub's
code and writes the App's id, its private key and its installation id
straight into the lab's secret store, each the moment it is known,
create-only: the key never passes through anyone's disk or terminal, and no
existing App's key is copied. `--check` writes nothing and says whether the
receiver may make each entry. An App the lab holds already is never made
again: installed, nothing starts; not installed, the command opens its
install page.

The receiver refuses an App whose permissions are not exactly those three,
or that another account owns.

## The tokens

The pin workflow runs on the lab's own runners and holds no credential. Each
round it asks the company's broker, with the identity token GitHub signs for
its job (audience: the broker's), for two installation tokens:

    POST /v1/lab-pins/token   Authorization: Bearer <the pin workflow's OIDC token>
    -> 200 {"repository", "write_token", "write_expires_at", "read_token", "read_expires_at", "reads"}

| Token | App | Repositories | Permissions |
|---|---|---|---|
| `write_token` | the lab-pins App | the infrastructure repository alone | Contents: write, Pull requests: write |
| `read_token` | the events App | the configured source repositories (`reads`) | Actions, Checks, Contents, Metadata, Pull requests: read |

Both are minted for that round and never kept (the keeper's own pair, below,
is another one). GitHub's answer is checked:
each token is for exactly the repositories asked for, on the configured
owner's account, with exactly the permissions asked for; anything else is a
503 and no token. A reply that fails one of the token's own checks is
`{"reason": "github_answer", "check": ...}`, and the broker's log line (and
the keeper's) names the check with safe facts only, never the token:
`github_answer_json` (not a JSON object), `github_answer_fields` (`token` or
`expires_at` missing or not a string), `github_answer_token_shape` (its
length, its prefix such as `ghs_`, and the classes of any characters outside
base64url and `.`), `github_answer_expires` (the timestamp's shape, digits as
9). A token is base64url and dots, 20 to 4096 characters: GitHub's stateless
`ghs_<app id>_<JWT>` installation tokens are about 520 and vary
([GitHub's notice](https://github.blog/changelog/2026-04-24-notice-about-upcoming-new-format-for-github-app-installation-tokens/)).

Who may ask: the configured repository (its id, its owner's id and its name),
on its default branch, the configured workflow file (and not called from
another), started by its schedule or a dispatch, on a self-hosted runner, in
no environment; each identity token once. Anything else is the one fixed 403.
The broker's configuration (`BROKER_LAB_PINS_CONFIG`, JSON):

```json
{"business": "example", "repository": "example-org/lab", "repository_id": "…", "repository_owner_id": "…",
 "default_branch": "master", "workflow": ".github/workflows/lab-follows-main.yml",
 "reads": ["example-org/engine", "example-org/app", "example-org/lab"]}
```

No file: no route (404).

## The clock

GitHub's schedule can lag for hours (the fleet keeps its own heartbeat for
the same reason), so the broker is the bot's clock too: every 15 minutes its
pin keeper sends the infrastructure repository a `repository_dispatch` of
type `lab-follows-main`, with a lab-pins App token minted for that one call
(Contents: write, which GitHub asks for a dispatch). The round it starts asks
for its two tokens as above (`repository_dispatch` is one of the events the
route answers). One JSON line per dispatch (`lab_pins_keeper`), never the
token. No configuration: no keeper; no App yet: it says so and waits. The App's files are in `BROKER_LAB_PINS_APP_DIR/<business>`
(`github_app_id`, `github_app_installation_id`, `github_app_private_key`),
the events App's in `BROKER_EVENTS_APP_DIR/<business>`. The receiver asks
the broker whether it holds the App (`POST /v1/github/held`, `"kind":
"lab-pins"`) before it offers Create.

## The merge

Merged is not done, and a pin nobody merges keeps every new build out of the
lab. So the pin keeper sees the bot's pull request through to its merge, by
the same path as every other merge: the coordinator's merge queue
(`merge_queue.py`; [how-it-works.md](how-it-works.md), "The merge queue").
Before each dispatch (`LabPinsDesk.merge`), with the round's two tokens:

1. **Which pull request.** The open one on the bot's branch
   (`lab-follows-main`, in the infrastructure repository itself), onto its
   default branch, opened by an App, titled `Lab follows main: …`, not a
   draft. Anything else is not the bot's, and a person merges it.
2. **Green.** Every check run on its head has finished, each `success`,
   `neutral` or `skipped`, and `validate` is among the successes (the lab's
   `validate.yml`: its one job runs every chart's tests, the Account broker
   chart tests among them). Still running: it looks again within a minute of
   their end (below). One red counts as green here: `validate` alone is red,
   and every step that failed passed when the job's last step ran it again
   ([below](#a-step-that-failed-once)).
3. **Pins alone.** Every file it changes (renames' old names too) is one a
   `file:` line of `pins/sources.yaml` or `pins/after.yaml` names on the
   default branch, or `pins/after.yaml` itself. Any other file: a person
   merges it.
4. **No call.** No desk of the business is in a call or about to start one
   (`DeskStarter.live`: a desk that asked for its stop within a minute, or a
   start or calendar join dispatched whose ticket is still good). Not in the
   store's nightly dumps window (11:25 to 12:05 UTC) either. A broker with no
   desk starter cannot tell, and queues nothing.
5. **Queued.** A comment with the queue's `enqueue` record for that head
   (`{"op": "enqueue", "sha": …, "by": "lab-pins"}`) and the `merge-queue`
   label, both with the lab-pins App's token (Pull requests: write). The
   queue tests it merged onto the default branch with the entries ahead of
   it and squash-merges it when every check there is green; a new push (the
   bot's next round) takes it out, and the next green round queues the new
   head.

**A green head does not wait for the next round.** Until 2026-12-22 the keeper
looked only every 15 minutes. That night two heads turned green at 07:35 and
08:01 UTC, the bot pushed over them at 07:37 and 08:07, and the looks at 07:39
and 08:09 found new heads with checks still running. Now it also looks:

- a minute after each of the pin workflow's rounds (each asks the broker for
  its tokens), so it knows a new head at once;
- while that head's checks run, once a minute from four minutes in: one
  GitHub call each (its check runs), and the whole look when they have ended;
- a minute after a call or the nightly window ends, when that held the pins;
- as the broker starts. A new broker used to wait 15 minutes first, and every
  pin of the broker itself starts one.

It uses its own two tokens for 45 minutes instead of minting two a look. A
pin pull request costs about 15 calls more in all, on the two Apps' own
allowances, not on the one the builders and the ghosts share. In a call it
asks nothing.

While a pin it queued has not merged, the keeper looks every minute: a call
that starts (or the nightly window) takes it out of the queue (the label
removed, and a comment saying why), and it is queued again within a minute or
two of the end. The queue takes a head out on a red check or a conflict, with its
`dequeued` record; after two of those for the same head the keeper stops
(`queue_took_it_out`) and a person reads the record and merges. One JSON
line per look, `lab_pins_merge`, with its result (`queued`, `held_live_call`,
`checks_pending`, `other_files`, `taken_out_live_call`, …) and the
businesses with a live desk; never a token.

**The coordinator's side.** The queue takes an `enqueue` record only from
the logins it trusts (`allowed_enqueuers` in its `merge_queue.py`): the lab-pins
App's login (`<app slug>` and `<app slug>[bot]`) is one of them, in
`MERGE_QUEUE_PEOPLE` where the queue runs.

**What it cannot see.** Each business has its own broker, and this one knows
its own desks. A pin that rolls a piece another business's desk uses during
that business's call is not held by this check.

### A step that failed once

When `validate` fails on the bot's branch, its last step runs each failed step
again on the same machine and says what it found in one annotation
(`lab-pin-blame`): `red` (one image's pin fails it), `master` (it fails without
the pins too), `unsure`, or `flaky` (it passed this time). A red that was only
flaky used to stand until a person queued the pin or the bot pushed a new head.
In the week to 27 December 2026 the bot's branch had 200 runs of `validate`:
three were red, and two of them only flaky. Now the keeper queues such a head.
The merge queue runs the whole of `validate` once more, on the default branch,
before it merges, so a real failure still stops the pin there, and after two
tries of one head the keeper stops as for any other.

Any step of a job can print an annotation, so the keeper believes this one only
when what GitHub itself keeps of the job agrees: it is the head's only red
check; the job ran `validate.yml` for this head as a pull request's check; its
last step ended well; there is exactly one such annotation; `red`, `master` and
`unsure` are empty; and `flaky` names exactly the steps GitHub has as failed.
The pull request's files are checked as ever (3), so the workflow and the tests
that ran are the default branch's own. The comment and the keeper's log line
(`flaky`) name the steps.

A `validate` whose runner was stopped under it needs nothing here: the
infrastructure repository's `rerun-stopped.yml` runs that job again, once, and
the keeper sees the new run at its next look.

## At the forge

Once the infrastructure repository's home is the lab's own forge, the round
runs in the lab as a pod of its own and holds no login (`forgepins.py`;
lab-infra docs/OPERATIONS.md "Lab follows main", "At the forge"). No
configuration (`BROKER_FORGE_PINS_CONFIG`): no route. The two pods that may
ask are each proven by a projected ServiceAccount token, checked with
Kubernetes' TokenReview (`queuepod.py`):

| Who | Route | What |
|---|---|---|
| the round | `POST /v1/lab-pins/read` | a build at GitHub or the forge, and its image in the lab's registry, from a list of paths; the repository up to one commit, as a git bundle |
| the round | `POST /v1/lab-pins/act` | `look`, `propose` (the finished change), `close`, `ticket`, `ticket_done`, `says` (what the lab made of a commit) |
| the merge queue | `POST /v1/forge/pins-may-land` | what only the lab knows, before the change lands |

The broker acts on the forge as the account `lab-pins` with the engine's
login and Forgejo's `Sudo`. It takes a change only onto the default branch as
it is now, and only of files that branch's `pins/sources.yaml` and
`pins/after.yaml` name. `sources.yaml`, `scripts/pins/` and the workflow
folders are never among them. It writes one branch of the working copy.

**What the round may do, at GitHub and at the forge:**

| Right | At GitHub | At the forge |
|---|---|---|
| Read the infrastructure repository | its runner's checkout, and the App's token | a bundle of it, from the broker |
| Write its branches | the App, `contents: write` on the whole repository | the working copy alone, one branch, by the broker's code. The account itself could push another branch or a tag there, never in the repository |
| Write its default branch, or a tag in it | the App's permission allows it where no rule stops it | no |
| Pull requests | write, on any of the repository | opens, and closes its own |
| Tickets | the job's token: write, any of the repository | files and closes its own; the broker's engine account puts on the two fixed labels |
| Read builds, commits and logs | the events App's read-only token for three repositories | the same App and repositories, by the broker, from a list of paths. The token stays with the broker. For a repository whose home is the forge, the same of the forge: its runs, their jobs, and the workflow file |
| Read an image | what the publish job's log says of it | for one built in the lab, its tags, manifest and small configuration in the lab's registry (`engine/` alone, never a layer), by the broker. **More than at GitHub**, on purpose. The round works the digest out itself from what the registry sends, which is better than taking it from a log |
| Commit statuses | the running check's and the lab's verification's own workflows write them with their job's token | `says`: `lab/running`, `lab/running/<image>` and `lab/verify`, on a commit of the default branch, and no other name. The broker writes them as the engine's account. The engine believes that account alone (`agentlib/shipping.py` `lab_wrote`): a job's token could write any name |
| Approve, merge, pass a rule by | no | no; in no team, on no list of approvers |
| Kubernetes | none | none: its ServiceAccount is bound to no role |
| Network | a lab runner's | DNS, this broker, and what the lab runs |
| A key in its hands | three tokens a round | none |

The broker itself reaches two things more in the lab: what the lab runs
(helm/lab-pins) and the lab's registry. GitHub's answers that never change
(two commits compared, a finished run's jobs and log) are kept in memory, 32 MiB
at most, for the round's pod keeps nothing: about 17 calls of GitHub a round.

**It lands** by the rule of "The merge" above, carried over: the queue's lane
works the whole change out again from the default branch's files
(`mergequeue/forge_pins.py`; [forge-main.md](forge-main.md), "The lab's
pins") and asks here. The answer is no, or not yet, unless every image is in
the registry its pin names, every waiting setting is due, no call is on and no
dump runs. The lab's registry is asked itself. This broker has no login that
reads our private images at GitHub's, so there the word is the build's own:
the successful publish job of that very commit on the default branch, which
says the digest it pushed.
