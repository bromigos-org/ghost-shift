# Main on the lab forge

For a repository that has moved, main lives on the lab forge (our own Forgejo). Changes are proposed, reviewed, tested and landed there. GitHub gets a copy of every landed commit, and nothing waits for GitHub. This page says how a change lands, how the copy works, what to do when the copy stops, and how a repository goes back.

It ships off. A repository has moved only when both are true:

1. The chart lists it in `merge-queue.forge-main` (lab-infra `helm/merge-queue`).
2. `projects.yml` on this repository's main says `home: forge` for it.

The second is the switch. The first arms it, and closes GitHub to our merge queue whenever the switch cannot be read.

## A person's merge

Some changes wait for a person: a file that decides who may approve or instructs agents ([the list](security.md#two-approvals)), or a change labelled `agent-gated-path`. A workflow lands on two approvals, in every repository (decision 20261225-010600). On the forge there is no merge button for them, because main takes merges from the lane alone. **Their Approve on the lab PR is the merge.** They press it signed in to the forge as themselves, and the lane lands the change within a few minutes.

- **Who:** the accounts in `merge-queue.forge-people`, `<account id on the forge> <name>` a line. The id decides, so another account with the same name does not count. Empty means nobody. **agents' main must say so too:** in `business.yml`, `sessions.forge.people` gives that number a login, and `allowed_actors` lists the login. Only a person can merge a change to that file, so a number added to the lab's chart alone lets nobody in. A builder's account and a bot's never count. If `business.yml` cannot be read, its last version that could counts. Names of ghosts, builders and the forge's own accounts are refused. A list that cannot be read lands nothing.
- **What it stands for:** the reviewer's approval, the store's verdict and this repository's rule on protected files. The rule is then not asked.
- **What it never stands for:** the checks. Every named check must have run and succeeded on the very commit that lands.
- **For which commit:** the head they approved, and no other. Any push after it takes the approval away, even one that changes no content. The one exception is the lane's own push of the tested commit, which it makes just before the merge. If main has changed one of the same files since the change left it, Forgejo drops the approval at that push all the same, though every added and removed line is what it was (15.0.13; #100321 on 2026-12-28, green and refused). The lab PR then says so. An Approve on the tested commit, now the branch's newest, lands it at once and without another test, while main stays where it was. So bring main into a branch before you ask a person for their Approve.
- **A review's approval** falls the same way. The lane looks before the test: such a change is neither tested nor pushed. It stays open with the reason and the files on it, and those behind it go on (`drops`).
- **Taken back:** dismissing it, or a later "Request changes" by anybody on the list, stops the change up to the moment of the merge.
- **`agent-stuck`** on the lab PR still holds the change; one on its ticket does not, since the person decides. So does an open "Request changes" by the reviewer's ghost, at which Forgejo itself would refuse the merge: dismiss it first.
- **Each such landing is one line in the company's channel**, sent through the account broker (`POST /v1/forge/person-landed`) and kept until the broker has it (`merge_queue_main_unsaid`). Whoever holds the forge's admin login could write a review in a person's name, and Forgejo 15 does not record whether a review came from its web page or its API. This line is where the person would notice.

**A change that waits stays open.** When the rule says that a person must approve it, or that its approvals are not proven yet, the lab PR says so once, and again only when the reason is another one. It is never closed or labelled for it, not even when main has moved into a conflict with it meanwhile. An Approve is for one head: a push takes it away, and it counts again only if the branch is put back to that very commit.

**When this repository's own rule is broken** (`approvals.py` or another file that decides here cannot run), nothing lands on the models' approvals, however many there are. A change to repair it lands on a person's Approve and green checks. The same holds when `projects.yml` or its reader is broken, for this repository alone.

## How a change lands

`mergequeue/forge_main.py` does this for each moved repository. It runs in the merge queue's pod, in a thread of its own that starts before anything there asks GitHub. It reaches the forge only through its door, an allow-list of the calls it needs.

1. A ghost pushes `agent/issue-<N>` to the working copies' fork (`bromigos-org-work/<name>`) and opens a lab PR into `bromigos-org/<name>`.
2. It is approved at its head. What proves that is said for each repository in `merge-queue.forge-main`:
   - `approval=store`: the engine's own verdict, asked of the account broker before the test and again just before the landing. Every real repository needs this. No answer is a no, and a yes says only that nobody refused ("How many approvals" below).
   - `approval=forge`: `ghost-reviewer`'s newest review on the forge, of the exact head. Any job's token can post a review there, so this proves nothing where a merge means something. Only the names in the code (`REVIEW_IS_ENOUGH`: `sandbox-work`) may say it. Any other keeps the lane from starting, until the store's verdict can be read in the lab and the exception goes.
   - With neither, nothing lands.

   The lane takes the oldest approval first. A draft, a lab PR that is held, itself or its ticket (`agent-gated-path` or `agent-stuck`; one that a job took off still holds, because any job can), a dismissed or stale approval and a head other than the approved one are all left alone.
3. The lane makes one commit of the change on main, with the change's author. It pushes that commit to `candidate/pr-<N>` in the home repository, where the lab's checks run on it.
4. Every check in `merge-queue.forge-checks` must have run on that commit and succeeded.
   - The lane reads the forge's own record of its runs (`actions/runs` and `actions/tasks`), never the commit's statuses. Any job of the repository can write a status, with any name and on any commit; a run it cannot write. A skipped job counts as one that did not run.
   - Every other run that the push of the candidate started must be green too, except for jobs that were skipped.
   - Write a workflow's name as one plain line, `name: Lab checks`. The lane reads no other form, and would wait for a check that is there. Two workflows may share a name, as this repository's do, but a required job's name may occur only once in them, as a job's name or its id: a skipped one may never reach the forge's list, and the other would speak for both. The lane looks that up in the files, and a second one holds the change.
   - **No workflow that a change needs may use `paths:`.** On a push Forgejo 15 compares with the branch's tip before, and on a new branch it looks only at the last commit; a merge commit lists no files at all. The workflow would then start no run. A check on the list would hold the change for good, and one that is not on it would be missed by nobody. The lane makes each candidate a new branch, which helps where the candidate is one commit. A chain is several, and a change brought in from GitHub is a merge commit. So let one small job, on the list above, compare the candidate with main, and let the others follow from it with `if:`.
   - A required check that says nothing within five minutes never started: its workflow was deleted or renamed, or no runner took it. The change waits, the log and the metric say so, and the changes behind it go on.
   - When no machine has taken any of the candidate's checks after five minutes, the log says so once. The change keeps its place.
   - Red is tested once more, then the lab PR is closed with the reason. The ticket's next attempt goes on from its commits, and is given that reason and the end of the output of each check that failed on the lane's last candidate. So is a conflict with main.
   - A job whose machine was lost is no result: the registrar marks it `reached-end / <workflow> / <job>` as `pending`. The change is tested again, twice at most, then it waits half an hour. It is never closed for that. Any job can write such a mark, so it can only bring another test, never a landing.
5. This repository's rule on protected and workflow files is asked twice: before the test, and again just before the landing. Its answer counts for every change in every moved repository. No answer holds that change alone. The rule is told who opened the lab PR and, where the branch names no ticket, every account that pushed to it, by number. The lane reads the pushes from the forge's own record of them; if one could be missing, it says that it doesn't know, and a person decides. The rule runs from main with the modules it imports there and no others. Each of them must be a protected file: while one isn't, nothing lands here but what a person approves, and in the trial repository. Should the rule on main ever not answer for the forge (`approvals.PLACES`), a change to a workflow, an action or a file that instructs agents is held (anything in `.forgejo/` and `.gitea/` too: Forgejo reads workflows from the first of `.forgejo`, `.gitea` and `.github` there is and ignores the others, so one new file could switch the checks off or stand in for them), and in this repository so is one to any protected file. The sandbox company's control repository, `sandbox-control`, is judged like this one, by this repository's rule, list and settings (`business.yml`), all from this repository's main and never from its own copy of them (`forge_main.py` `CONTROLS`).
6. The lane reads everything again: the switch, main, the lab PR, the approval and the checks. Then it puts the tested commit on the lab PR's branch and deletes the commit's candidate branch, and Forgejo merges the lab PR by a fast-forward to that very commit. The candidate goes first because of the workflows with `schedule:`: Forgejo moves them to main's new commit only if git's own name for that commit is `main`, and with a candidate branch on it git names that one (tried on 15.0.13; until 2026-12-28 agents' scheduled runs stayed on an old main). A candidate that can't be deleted holds the landing, which is tried again; if the lane stops in between, it lands the same commit afterwards. Schedules that stayed behind follow with the next landing. The branch rule of main allows only that: no push by anyone, a merge by the lane's account alone, with the reviewer's approval and the same checks. Forgejo takes those check names from the commit's statuses, which any job can write: there they can only hold a landing back, and prove nothing.

The landed commit names its lab PR (`Lab-PR: forge:<name>!<number>`) and the commit that was reviewed.

A merge that gave no answer holds the repository until main shows what became of it, for 20 minutes at most.

A merge on GitHub and a landing on the forge never run at once: each holds the other off while it runs. The older lab lane ([merge-queue.md](merge-queue.md#the-lab-forges-lane)), which carries work to GitHub, leaves a repository alone from the moment the chart lists it.

### Several tested together

`chain=<N>` on a repository's line in `merge-queue.forge-main` lets up to N approved changes be tested together, 12 at most. With nothing said it is 1, and everything above holds as it stands. With more:

1. The lane takes the oldest approvals first and makes one commit of each, each on the one before it. Each is judged on its own, as in steps 2 and 5 above, against the commit before it.
2. Only the last commit goes to a candidate branch (`candidate/pr-<N>` of the last lab PR). It holds all the others, so its test is theirs.
3. Green, the changes land one after the other, each as its own commit through its own lab PR. Right before each landing everything about that change is asked again, against main as it is then. Nobody's approval counts for a neighbour. The log says for each which commit it was tested in (`tested as a part of <commit>`).
4. Red, no single change is blamed. The first half is tested next. Green, it lands, and the rest is known to hold the red one and is halved in its turn; red, it is halved, and the rest goes back in the line. One change alone is tested a second time before its lab PR is closed. A test without a result is treated the same way; a lost machine has the same changes tested again.

At every step the lane builds the commits again from what it finds. The same change on the same commit gives the same commit, so the chain under test is good exactly as far as it comes out the same:

- A member that is closed, pushed to, held or no longer approved drops out, and those behind it are tested again without it. Those before it land. If some have landed by then, they stay on main, though they were only tested together with the one that left.
- Another main, from whatever cause, has all of them tested again.
- After a restart the lane finds the same commits and their result. Without its state file too.
- If something gives no answer about a member, the lane waits for it up to five minutes. Those before it land meanwhile. Then it is left out.

A newer approval waits for the next chain. These are never tested with others:

- a change of the forge's workflows or of what lies in their folder: the candidate runs its own workflows, and they would speak for its neighbours
- a commit brought in from GitHub
- anything behind the lab's pins, which land only at their moment: they are the last of a chain

If a workflow on main starts for a candidate only by `paths:`, the lane tests one change at a time and says so, because Forgejo compares only the last commit with them.

**The checks Forgejo's rule wants.** The rule of main asks for the named checks on every commit it merges, and only the last one has had a run. So each test job of the candidate, as its last step and only once its own tests have passed, writes its own check on the commits between main and its own (`tested in <commit>`; `lab-checks.yml` and `lab-candidate.yml`, "Say it on the commits under this one"). If it can't, the job fails and nothing lands. The lane never reads those: it goes by the candidate's runs. A repository whose workflows lack that step gains nothing from `chain=`: Forgejo refuses the first commit, the lane logs `the forge does not merge`, counts an error and tests that change by itself.

### How many approvals

Under `approval=store` the store names who approved the commit, by model, and which model family wrote the change. The lane hands both to main's own rule, `scripts/agentlib/reviewsowed.py`, before the test and again just before the landing. It is as strict as the engine is on GitHub:

- One approval by another model family than the writer's is always needed.
- Two, by two such families, are needed where a second review is owed:
  - a protected file in a control repository,
  - a path on `review.high_risk_paths`, or a file reserved for every business (`RESERVED`: payments, secrets, access rights, SQL, Terraform, CI, the licence), by the same reading as the review's (`highrisk.py`),
  - a change of 3000 files or more,
  - a change GPT or the lab's model wrote (`work_gpt.merge`, `work_local.merge`).
- Until 31 December 2026, 16:00 Pacific, one or two approvals by GPT are enough for the files listed for it ([security.md](security.md#two-approvals)).

Two models of one family count as one, and the writer's own family counts for nothing. The families are those of `approvals.py`, with `review.model_families` in business.yml. When the store doesn't say who approved or who wrote the change, or a model's family isn't known, the change waits. The reason is said once on the lab PR, and the lane asks again by itself. A protected file also needs its two approvals proven by `approvals.py`, from the ledger's own lines. After a person's Approve none of this is asked.

### The owner's money limits

A change that raises one waits for a person's Approve, on the lane's own check of the numbers with `agentlib/moneylimits.py` and `money-limits.yml` of the control repository's main ([security.md](security.md#the-owners-money-limits)). The lab's pins are asked the same.

## The lab's pins

The pin bot's pull request lands without a ghost's review, as at GitHub ([lab-pins.md](lab-pins.md), "The merge"). `merge-queue.forge-pins` names the bot's account for a repository by its number there; none, no such rule. Where the approval would be asked for, `Main.pins` asks this instead, before the test and again before the landing:

- **Whose.** The account with that number opened it, from the branch `lab-follows-main` of the working copy, and only that account pushed there since the branch was made. The broker deletes the branch and makes it anew for every change, so its making is never far back in the forge's list.
- **Green.** Every required check succeeded on the very commit that lands. A missing one is a no. This is the lane's own rule, for every change.
- **Only pins.** `forge_pins.py` works the change out again from the default branch's `pins/sources.yaml`, `pins/after.yaml` and files, and compares it with the change's, letter for letter. An image's name, commit and digest may move, all its places together, with one comment line above. `after.yaml` may lose an entry, with exactly that entry's edits. Never `pins/sources.yaml`, `scripts/pins/` or a workflow; never a file added, removed, renamed or made executable.
- **True now.** The account broker says that each image is in the registry it names, each setting is due, no call is on and no dump runs (`POST /v1/forge/pins-may-land`). No answer: it waits.

What is not only pins waits for a person's merge; the log says why, and a comment on it says whose Approve lands it. Whether a pin is newer than main's is not asked: a way back is an older one, and the round decides which way, as at GitHub. Each landing has its line: `… is only pins, and may land as <commit>: <image> <from> to <to>, …`.

## The copy

`mergequeue/forge_copy.py` runs in a pod of its own (lab-infra `helm/forge-copy`), because its login can write to every repository we have. Every minute it reads both mains:

| What it finds | What it does |
| --- | --- |
| The same commit | Nothing. |
| GitHub is behind | Pushes the forge's commits, the same ids, as a fast-forward. |
| GitHub is away, slow or refuses | Tries again every minute. A long lag is an alarm, and landing goes on. |
| GitHub has a commit the forge has not | Pushes nothing, and names the commit in the log and in `merge_queue_copy_foreign`. Landing goes on. |
| The forge's repository is still a mirror | Nothing: it has not moved. |

It never forces a push. It knows a foreign commit by its id, not by who pushed it, so one pushed with the copier's own login is found the same way.

`merge_queue_copy_refused` is 1 when GitHub's answer is a refusal that no later try will change: a token that ended, or one without the right for that file.

## A commit GitHub has and the forge has not

Somebody merged or pushed on GitHub after the move. The alarm names the commit. Bring it in through review:

1. Push it to the working copies' fork as `github/<the full commit id>`. It must be the newest commit of GitHub's main.
2. Open a lab PR from that branch into main, and have it reviewed like any other.
3. The lane checks that GitHub's main ends at that commit, and lands it as a merge that keeps it as the second parent.

GitHub's main is then an ancestor of the forge's again, and the copy goes on by itself. If the commit should not be kept, bring it in the same way and revert it with a second lab PR. Never remove it from GitHub's main by force.

## Release changes made at GitHub

bromigOS prepares its releases at GitHub: a workflow there writes the version and the notes on a branch `release/vX.Y.Z[-rcN]`, and another moves a package to a new release on `packaging/<package>-X.Y.Z`. After the move no pull request is opened there, because merging one would stop the copy. `mergequeue/forge_bring.py` carries those two kinds of branches over, every ten minutes, in a pod of its own (lab-infra `helm/forge-copy`, `bring`).

- **What it opens:** a lab PR from `builder/release-vX.Y.Z-rcN` or `builder/<package>-X.Y.Z`, as the builders' account. From there it is a builder's change like any other: a model of another family reviews it, the lane tests it on main and lands it. It lands nothing itself, and the engine's rule for release pull requests at GitHub (`release_prs`) isn't used here.
- **What it brings:** the very commit GitHub has, when it is one commit on the forge's main, changes exactly the files of its kind in place, names the branch's version, and is newer than what main has. Only the newest of each kind, and only within two days of its making. Anything else is said in the round's log, and the round fails.
- **Prepared again** (the next morning's candidate of the same version): it takes the older commit's place in the open lab PR, and is reviewed anew. One that somebody changed on the forge is left as they made it.
- **Closed** without landing: it isn't opened again. The next one prepared is.
- **After the landing** the copy takes it to GitHub, and the release starts there as before.

It holds no login for GitHub. While the repository lives at GitHub it does nothing. To stop it: `bring.enabled: false` in the lab repository's `helm/forge-copy/values.yaml`.

## Moving a repository

1. Stop new work for the repository, and let the merge queue empty its line on GitHub.
2. Merge the lab-infra change that lists it. The forge's Job reads GitHub once more, turns the mirror into an ordinary repository and sets the rule of its main.
3. Check that both mains are the same commit.
4. Set `home: forge` in `projects.yml`.

The first landing also checks that GitHub's main holds nothing the forge's has not, and so does the first one after a repository has been back on GitHub. After that no landing asks GitHub anything, with one exception: the lab PR that brings a foreign commit in.

The workstation's merge queue does not know this setting. A repository is moved only when the lab's queue alone drives it (docs/merge-queue.md).

## Going back to GitHub

**With the forge up.** Set `home: github`. The lane stops at once. The copier pushes what is left, and our merge queue merges on GitHub again only when GitHub's main holds the forge's last landed commit. Leave the copier and the chart's line in place until then. Lab PRs still open stay open on the forge: reopen them on GitHub.

**The tickets, before it goes back.** With `home: github` the tick reads GitHub's own tickets again at once, under their old numbers. One that was closed on the forge is still open there and would start again; one that was written on the forge isn't there at all. So, while the forge is up, `home` still says `forge` and the starts are stopped:

1. Start the Tick workflow at GitHub by hand, with `way_back` set to `OWNER/REPO`. That run is no tick: it plans nothing, starts nothing and writes no ledger. Its log names each step it would take, and it writes nothing (`scripts/reopen.py back <name>`).
2. Read them. Then start it once more with `way_back_do` set to `yes`.
   - A ticket closed on the forge is closed at GitHub, as done or as not planned, with one line that says when, and its number on the forge.
   - A ticket written on the forge and still open is filed at GitHub, with one line that says who wrote it and when, and what was said on it in one comment. The numbers of moved tickets in it are GitHub's again. A label that decides something is named in the text and not given: the engine's account posts it, and whoever may give the label didn't.
3. A run cut short is started again: it finds what it did. When a dry run has no step left, set `home: github`.

It is the tick's own job, so no other job gets a right for it. It runs on the lane's ordinary runner, because the tick's own is at zero while the starts are stopped, and in a queue of its own, so a waiting tick neither holds it nor loses its place. Only a person of `allowed_actors` may start it. Its App token is for the tickets of that one repository: to read them, and to write only with `way_back_do`. A tick's own write token has the contents, pull requests and tickets of every repository in its plan. Every other step of the job is skipped by the input, and `tests/test_way_back.py` fails on a new one that isn't.

**What stays on the forge because of its words.** A ticket written there was written where only the business reads, and the repository may be public at GitHub. So its title, its text, its labels and what was said on it are held to the public guard ([security.md](security.md), "What may reach a public repository") and the credential check before any of it is posted; in a private repository to the credential check alone. When one of them doesn't pass, nothing of that ticket is posted. The run ends red and names its number on the forge and where it failed (a private term, by its place in `business.yml`; an address; a private repository; a credential), never the word. `home: github` may be set all the same: the ticket is still on the forge, and nothing starts from it. Whoever takes the repository back, a person or VECTOR, files it anew at GitHub in words that anyone may read, and closes it on the forge; the next dry run then doesn't name it. A credential that was written there is replaced first, wherever the ticket ends up.

What it only names: a ticket open on both sides that was written on on the forge, or has other labels there; one closed at GitHub and open on the forge (it stays closed). What it leaves alone: tickets written and closed on the forge, the engine's own records, pull requests. The run ends red when a ticket can't be taken back, and says which. With the forge gone there is nothing to read, and this can't be done. The same while the tick's switch says `forge`: the broker then answers no tick of GitHub's, so set the switch back first and wait the 30 minutes of its hand-over.

**With the forge gone.** Commits that landed and were not copied are on GitHub nowhere, so find them first.

1. Find the last commit that landed or may have, in the lane's log. Take the last `ASKED to land as <sha>` that has no `NOT landed as <sha>` after it. That one landed, or the forge went away before it answered; its commit is approved and tested either way. Never take one that has a `NOT landed` after its last ask: its approval may have been taken back since.
2. Find a repository that has it: a restored backup, or the lane's own `<name>-main.git`.
3. Run `python3 mergequeue/forge_copy.py recover <name> --from <that repository> --tip <sha>`. It lists what GitHub lacks. With `--push` it pushes that as a fast-forward.
4. If the commit is nowhere, it says which commit is lost and pushes nothing. Going back without it is the owner's decision.
5. Add `gone=<sha>` to its line in the chart's `merge-queue.forge-main`. The merge queue then no longer asks the forge, and merges on GitHub as soon as GitHub's main holds that commit. It refuses a `gone` that leaves out a commit it knows of, and names that commit.
6. Set `home: github`.

## The state file

`<name>-main.json` in the lane's state folder says which merge was asked for and not answered. If it cannot be read, nothing lands or merges for that repository on either side, and the log names the file. Look at the forge's main and at the lane's last `ASKED`. Once that commit is on main, or the lab PR is closed, remove the file: the lane starts fresh.

## Which change a candidate holds

`<name>-candidates.json` beside the state file holds the last 200 candidates of the repository: the commit, main's commit under it, when its test began, and each change in it with its reviewed head. The queue says them on `GET /line` ([merge-queue.md](merge-queue.md)), the session store answers one commit from there (`POST /v1/forge/candidates`), and by that the account broker lets a run read the log of a check that failed on its own change in the lane, after the candidate's branch is gone too. Nothing that lands is decided on it: a file that can't be read begins again, and one that can't be written is a line in the log.

## A new image proves itself first

Before Argo CD replaces the running merge queue, the new image runs `merge_queue.py check` in a pod of its own (lab-infra `helm/merge-queue`, `templates/start-check.yaml`). It gets the lists the new pod would get and a copy of what the running one has kept. If it fails, nothing is replaced: the running queue goes on, and it can land the repair.

It tries:

- the lists, and the App's sign-in with a key made on the spot
- where the repositories live, read with main's own code
- main's rule on protected files, on a made-up change that nobody approved: the answer must be a no
- one whole step for each repository on the list, up to the first write
- one look at the first GitHub repository's line, without driving it

It writes nothing on either side. If the forge is away, it asks again for five minutes and then fails. A repository that is new to the list fails it too, with 403 or 404, until the forge's door has its new list and the mirrors job has let the queue in: the line says so, and Argo CD asks again. If GitHub is away, that is only said.

It cannot see:

- a fault in the writing itself: the push of the candidate, the merge, the comment
- a change that lands something it should not, unless main's rule itself says yes to everything
- what only shows after hours, such as a leak or a lock that is never given back
- the store's verdict and the people's line in the company's channel: its pod has no identity at the account broker

One lab PR that breaks the new code does not stop it as long as another gets through. Is that one the only approved change, the new image waits until it is closed or read.

## What it says

| Metric | Meaning |
| --- | --- |
| `merge_queue_main_home` | 1 it lives on the forge, 0 on GitHub, -1 nobody can tell, and then nothing lands on either side |
| `merge_queue_main_last_step` | The lane's last whole step |
| `merge_queue_main_waiting`, `_held`, `_front_since`, `_chain` | Approved changes; those that cannot go now; since when the one under test is, and how many changes it holds |
| `merge_queue_main_landed_total`, `_closed_total`, `_errors_total` | Counts |
| `merge_queue_copy_lag_seconds` | How long a landed commit has not been seen on GitHub |
| `merge_queue_copy_behind_commits`, `_refused`, `_foreign`, `_last_look_seconds` | The copy, above |

## Known limits

- A test that a chain no longer needs, because a member left it, runs to its end: the lane has no right to stop a run.
- When a chain is red, the lane halves it and doesn't look for the failing test's own change: it can't read a job's log.
- The lane runs this repository's own reader of `projects.yml` and its own path rule, from main. While main lets any of those files, or `mergequeue/`, change like an ordinary file, the lane lands nothing for a repository that is not the trial one, and names the files (`forge_main.py` `DECIDING`).
- The lane's state folder is kept between pods. If it is lost, the next landing reads GitHub's main once first, and so waits if GitHub is away just then.
- Pushing the tested commit to the lab PR's branch is a push like any other. In this repository the jobs of `lab-pull.yml` see who pushed and test nothing, though each still takes a machine for a moment; another repository's checks of a pull request run once more there, and nothing waits for them.
- A repository that has gone back is no longer a mirror on the forge. Making it one again is by hand for now.
- The copier's login can write to every repository of the organisation. A narrower one is a ticket.

## Trying it

`mergequeue/tests/test_forge_main.py` runs with the suite. `python3 mergequeue/tests/forge_main_proof.py` runs the same code against a real Forgejo in Docker, through the whole of this page; run it before the lab's Forgejo is upgraded.
