# The security ghost

Each company runs two security jobs on the lab's machines. Open-source scanners look at its code, its git history, its images, its charts and its websites. Code then decides where each finding goes. The lab's model only triages: it ranks the findings, merges duplicates, and marks false positives with a reason. Findings go to the company's private tracker and to a digest only its owners read. Nothing goes to a public repository's issues, digests or pages.

| Job | When | What it scans |
| --- | --- | --- |
| `security-nightly` | every night | each repository in scope, with its whole history: dependency advisories (osv-scanner, which reads every lock file: pip, npm, cargo and go), semgrep, gitleaks; our images (trivy, or grype when trivy is missing); the lab's charts and any Terraform (kube-linter, checkov); and GitHub's settings of each repository |
| `security-weekly` | once a week | only our own endpoints, as listed in `security.yml`: TLS and headers, ZAP's passive baseline, and nuclei's safe templates on staging only |

Both jobs are `kind: security` in `schedules/` ([schedules.md](schedules.md#a-schedule-file)). Their pages are `pages/security-nightly.json` and `pages/security-weekly.json`, which make the company's security Dossiers.

## The rules a security job is held to

The loader refuses a security job that breaks any of these (`agentlib/schedules.py`):

- **`scan: nightly` or `scan: weekly`.** This key comes only with this kind.
- **`model: local`.** The lab's model triages the weekly job's findings. No Claude account is used. With `read_code: true` nobody triages: the gateway's reviewing model (`review.gate_model`, then `schedule_local.gateway_model`) reads the code around the nightly findings first ([Read in the code](#read-in-the-code)); both read our changes for review already.
- **`tools: [github-read]`, and nothing else.** The job never reads the web, so findings never sit beside a way out. GitHub is read by the prepare job, with its read token.
- **`audience: owners`.** The digest is for the owners alone ([Owners only](schedules.md#owners-only)).
- **`no_public: true`, and never `visibility: public`.** Nothing the job writes may reach a public repository.
- **`file_to: tracker`** whenever it may file (`may_file` above 0).
- **Nothing starts by itself.** No `auto_start`, `shape`, `on`, `turns`, `rota`, `may_create`, `may_propose`, `keep_days` or web key.

A copy made from the Schedules screen still loads, but files nothing until an owner switches filing on.

## The jobs of one run

This is `.github/workflows/schedule.yml`:

1. **prepare** (the lane; GitHub read token; no model)
   - Reads the business's `security.yml` and puts it in the handoff tar.
   - Nightly, it also reads GitHub's settings of each repository and turns them into findings.
   - When the scanner pool is named, it also clones each repository in scope, public ones too, and writes it as a `git bundle --all`.
     - Clones go over https. Git gets the token from its environment, for that token's own server alone ([security.md](security.md#which-git-server-gets-which-token)), never in a URL, an argument, a file or a log.
     - Smallest repositories go first. The limits are 1.5 GB of bundles in all, 512 MB for one repository, and 12 minutes. What was skipped is said in the digest.
   - It hands these to the scan job as a second artifact, `schedule-scan-in`: the bundles, `targets.json` and the scan's scripts.
2. **scan** (the lab's scanner pool, `vars.AGENT_SCANNER`)
   - It has an empty job token, no environment, no secret and no checkout.
   - It fetches that artifact by id and checks its hash before unpacking it.
   - It runs `scripts/security_scan.py scan IN OUT --set nightly|weekly`, then uploads one file, `findings.json`, and announces its hash.
   - Each secret gitleaks found is checked by code there first ([A found secret](#a-found-secret)). The scan reads the one matched line at its commit, in memory, and never writes or logs it.
   - It never does anything destructive and never contacts a third party's address. An endpoint whose host is not in `allowed_hosts` is refused before anything is sent.
   - Production endpoints get only reads: the header check and ZAP's passive baseline. Nuclei runs only on staging, at 5 requests a second, without its intrusive, fuzzing, brute-force or denial-of-service templates.
   - Lab services are scanned only from inside the lab, by this pool. `security.yml` names public sites only.
3. **ticket, model** (the lab's model through the gateway, as for any `model: local` job)
   - The model job fetches the findings by id. It reads them only after their hash matches the one the scan job announced, and the script checks the hash again, then checks every finding's shape (`security.clean`).
   - What becomes a ticket to fix goes beside the prompt as `_findings.json`: each rule in one repository once (tool, kind, severity, target, rule, title), with its places below it (id, path, line). Secrets and low findings are left out, for the model's word changes nothing about them. With every finding listed one by one, the job's time ran out on 2026-12-23 while the model still read (1,158 findings, 464,000 characters; now 147,000). No detail, no fix, and never a secret's value, because no finding holds one.
   - The model answers only the triage JSON that `security.apply_triage` reads: `{"order", "duplicates", "false_positives"}`.
   - The same job writes the Dossier (the job's page), in code: counts, what went where, what did not run, and the worst fixes by title. A secret is counted there, never placed.
   - With no findings, no model is asked. Nor for the nightly job, which reads the code: [No triage where the code is read](#no-triage-where-the-code-is-read).
4. **file** (GitHub tokens; no model)
   - Its script reads the findings file only when the file's hash is the one the scan job announced, and checks every finding's shape again. It also reads the settings from the prepare job's archive, checked against that job's hash.
   - It applies the business's word on its secrets first (`security.yml` `secrets:`, and the fingerprints the owner accepted; [The secrets allowlist](#the-secrets-allowlist)), then leaves out every secret set aside by code or by that list. The digest names each one set aside, with the reason, except those the owner accepted: those are never counted or listed again.
   - It holds the model's triage to the findings code made: unknown ids are ignored, the model never sets a secret aside (it sees only the path and the rule), and a false positive needs a reason.
   - Code decides where each finding goes (`security.where_to`):
     - **A found secret code did not rule out** goes to the coordinator's lane (`for:coordinator`), never to the owner: one item per rule and repository, "Check if the … match in … is live". A builder opens the line, then adds the finding's id to `security.yml`, under `false_positives` (with why) or `confirmed`. The item gives the path, the line, the rule, the commit and what code saw, never the secret.
     - **The credentials a builder confirmed** go to the owner on **one card a scan**: "Rotate N credentials found in … repositories", labelled `needs-owner` and assigned to him, with an exact step for each (where it is, and where it is issued). It is never one card per match. Its "Who can start it" line gives the owner's-lane reason ([lead.md](lead.md#the-owners-lane)). A credential already on an earlier card is not put on another. At most 10 go on one card; the rest wait for the next run.
     - **A GitHub setting** that needs fixing goes to the owner's lane too, because only an organisation owner can change it.
     - **A critical or high finding, or a medium one in code, a chart or a setting**, becomes a fix in the tracker. Some chart rules are no ticket ([Chart rules](#chart-rules)). It is decision-ready ([ticket-style.md](ticket-style.md)) and of kind `fix`, so VECTOR may hand it to a ghost under policy.yml like any tracker item. A fix in a public repository says, under "Not in scope", that its issues, pull request and commits name the change only, never the flaw.
     - **The rest** stays in the digest and on the page.
   - **Every new finding, the worst first.** Both jobs have `may_file: all`: a run files every new finding, by severity; the triage's order counts only within one severity. Until 2026-12-22 a run filed 10 at most, and all twelve runs before it stood at 10. A job whose file names a number files that many tickets, and counts the rest in the digest ("Not filed by this run").
   - **One ticket for what one fix covers** (`security.together`): the same rule in the same repository; every advisory of one package in one repository; every advisory of one image. The ticket names each finding on a line of its own (`Finding <id>: <where>`), and more than fit go in a second one. A request longer than one issue holds goes on in closed issues of its own (`schedule.security_parts`), which hold the request and nothing of the digest.
   - **Each finding is filed once.** Its id is made of the tool, the rule and the path inside the repository, never of the line or of the scan's own folder. An item's key in the tracker is `security/<finding id>` (for several, a digest of their ids; the ids its text names count as filed), which the system's next tick uses in place of the run's key (`agentlib/trackeritems.py`, `planner.handle_tracker_items`). The owner's rotate card's key is `security/<a digest of the findings on it>`. The tick takes that key only from a `kind: security` job. The file job also leaves out every finding the Tracker ledger already holds. The prepare job reads that ledger and hands the keys on in its checked archive: it has the session store's copy, and the file job has none. The owner's one rotate card goes first.
   - **If the model failed**, every finding is still filed, in code's order, and the digest says the findings were not triaged.
5. **keep.** The owners-only digest goes to the session store ([Owners only](schedules.md#owners-only)).

## Read in the code

A code scanner names a rule and a line. Whether it is a problem is in the code around that line. Until 2026-12-26 every such finding became a ticket on its rule and path, and nothing ever closed one: 250 security tickets stood open that day. GPT-6.3 Astra read 36 places of theirs in the code: 24 were plainly no problem, 10 could not be settled from the lines shown, and 2 were real.

`read_code: true` in the nightly job's file turns this on; `false` turns it off, and every finding is filed on its rule and path again (`agentlib/seccode.py`).

1. **The scan job puts the code beside the finding** (`security_scan.show_code`): 9 lines before and after every line the scanner named, for a finding of a code or chart scanner that would become a ticket. One finding is all of one rule in one file, so it carries every place or none. A file in which a secret was found and not ruled out is never shown; a long value of letters and digits is masked, except a commit behind `@`. A finding with no line, or with more places than 7,000 characters hold, has no code beside it and goes on as before.
2. **The model job asks one question a rule**, the worst first, four at a time, for at most 10 minutes. What is left is asked the next night. Only code nobody has judged is asked about. Each place is `real`, `false` or `unsure`, with a sentence that names what in the code shows it. The verdicts go to the file job in a file of their own (`code-read.json`), with room for every finding a scan may hold; what is too large to take is named in the digest and ends the run red.
3. **Every question holds two planted problems** (`seccode.PLANTED`), made up by us, that are real. An answer that doesn't call both of them real counts for nothing, and the next model is asked, then the next night. So a model that waves things through closes nothing.
4. **Only a clear `false` changes anything.** The finding is not filed. A ticket all of whose findings are `false` closes as not needed, with each one's file, line and reason (`seccode.closings`). A ticket of which some are `false` gets a comment that says which, and stays open for the rest. `unsure` and `real` stay as they are. A secret's ticket and one on the owner's list are never closed this way (`planner.finding_updates`). The closing is asked for each night while the ticket is open, and only when nobody works on it: the tick says which those are (`open_security` in its plan, `Planner.open_scanned`). The tracker takes the same words once, so a ticket somebody opens again stays open. When the tick's list can't be read, only tickets read today or yesterday are asked to close.
5. **A verdict holds for that code.** It is kept with a sum of the lines shown, without their numbers and spacing. When the code changes, the finding is read again: `false` again, and nothing happens; anything else, and it is filed anew, once, saying that its code changed (`seccode.again`).
6. **A ghost starts one only after its reading, and it waits two nights at most** (`planner.reading_due`). A free writer (`groom.fill`) leaves a code scanner's ticket that nobody accepted. One place judged `real` frees it at once, and `unsure` for all that is not `false` frees it too. Judged `false` as a whole, it closes (point 4). Not judged within two nights (`READING_NIGHTS`: 54 hours, with the time a run takes), because the job failed or the place can't be shown, or judged `false` and opened again, it goes on the lead's list (`lane/code`) with its places, and the lead decides. The ticket says in one line what it waits for and until when (`hold/code/...`, for 20 tickets a tick). A ticket a ghost ever started, so also one with its pull request open, is never held afterwards. The wait of tickets from before counts from 2026-12-28, the first night whose verdicts are kept. An advisory names a version and no line, so it doesn't wait. Nothing waits where no job has `read_code: true`.

The verdicts stand in the `Security accepted` ledger, beside the owner's own noes, one line for a run (`<!-- agent-security-read run=... -->`). If that ledger can't be read, nothing is read, dropped or closed that night.

It does not close a ticket whose finding is gone because somebody fixed it.

### No triage where the code is read

A job with `read_code: true` asks no triage (`seccode.NO_TRIAGE`). The triage saw a rule and a path alone, in one question for all findings: 605 of them, about 54,000 tokens, on 2026-12-27. What it did from 21 to 27 December, one run a night:

| Nights | What the triage did |
|---|---|
| 1 (26 December) | set 170 of 935 findings aside, as false alarms or repeats, on their rule and path |
| 3 | set nothing aside |
| 3 | no answer: cut off at its length twice, nothing within 900 seconds once |

It may not overrule a reading of the code, and its order decides nothing where every new finding is filed (`may_file: all`). What is lost: an advisory two scanners name may get two tickets, and an advisory that doesn't touch us is no longer set aside by its name alone. The weekly job reads no code and keeps its triage.

## A found secret

From 3 to 7 December 2026 the nightly scan filed 48 "Rotate the … credential" cards straight onto the owner's list, one per gitleaks match. A builder triaged them by hand: 33 were test fixtures, 9 public identifiers (Firebase web keys, a Discord client id), 4 placeholders and 2 build output removed later. None was live. Now nothing reaches the owner until code and then a builder have looked.

**Code looks first, in the scan job** (`security.check_secret`, `security_scan.check_secrets`). It uses only the finding's path, line, rule and commit. It reads that one line at that commit from the clone, in memory, and finds the value from gitleaks's redacted match (the text around `REDACTED`). The value and the line are never written, logged or put in a finding. It sets a match aside, with its reason, when:

| Rule | Examples |
| --- | --- |
| a test, fixture, example, docs or mock path | `tests/`, `test_x.py`, `x_test.go`, `x.test.ts`, `fixtures/`, `__snapshots__/`, `examples/`, `.env.example`, `docs/`, `*.md`, `__mocks__/`, `api.mock.ts` |
| a placeholder | `xxx`, `***`, `changeme`, `example`, `placeholder`, `dummy`, `fake`, `your-api-key`; `<...>`, `${VAR}`, `$(...)`, `{{ ... }}`; one character or a short run repeated |
| a dummy key a service publishes in its own docs | matched by its length, then its SHA-256 (`security.DUMMY_KEYS`; the values are not kept) |
| an identifier public by design | a Firebase web `apiKey` (`AIza…`) in a client config, a client id (`*-client-id` rules, `client_id`/`application_id` names, a Google OAuth client id), a publishable key (`pk_live_`, `pk_test_`, `pk.eyJ…`) |

Everything else is marked `check`, with what code saw: whether the value is still in that file at the default branch's head. **Removed later is not enough to set a match aside.** The brief asked for "removed later and in the company's Vault under a different value", by hash comparison only if a safe way exists. None does: the scan job holds no token of any kind by design, and Vault cannot compare a hash without the value being read out or sent to it. So that half is not checked, and a builder decides. The scan job can say `dropped` or `check`; only `security.yml` can say `confirmed`.

### The secrets allowlist

The business's word on its secrets sits in `security.yml` under `secrets:`, one entry per repository, and overrides the scan's:

```yaml
secrets:
  app:
    false_positives:            # finding id: why (12 characters or more). Never filed again.
      0123456789abcdef: "a fixture key that no service ever issued"
    rotated:                    # finding id: when. Never filed again.
      fedcba9876543210: "2026-12-09"
    paths: ["legacy/fixtures/**"]   # globs that hold no live secret
    accepted:                   # gitleaks fingerprints the owner accepted as they are: never filed, never counted
      - "<commit>:<path>:<rule>:<line> | owner decided 2026-12-07: accepted, not rotated"
    confirmed: [00112233aabbccdd]   # a builder checked it is live: it goes on the owner's card
```

A finding id is the 16 characters the digest and the builder's item show. A fingerprint is gitleaks's own, `commit:path:rule:line`. It names the finding for that commit, path and rule; the line is kept, not compared, because one finding holds every line gitleaks matched for them. A repository may also keep a `.gitleaksignore` of its own, which gitleaks reads by itself.

The 48 findings the owner accepted on 7 December 2026 are listed under `accepted`. 33 of them are in test or fixture paths and 1 in docs, so the path rule alone sets those aside now; the list keeps the rest from ever coming back.

### When the owner declines

Declining or cancelling a rotate card accepts its credentials as they are, for good, and nobody edits a file (`agentlib/secaccept.py`):

1. The broker lists the items finished or cancelled in the last 30 days, with the key of each one the system made (`keep.closed`, [plane.md](plane.md#fetch)).
2. The tick finds each cancelled one whose key is a security card it filed into the owner's lane. Its Tracker ledger line must check out as a tick run's. It reads the fingerprints the card names, on a grouped card or on an old card with one finding, and writes one line in the `Security accepted <yyyy-mm>` ledger, once per card (`security_accept`, at most 10 a tick).
3. The nightly job's prepare job reads every month of that ledger and hands the fingerprints on in its checked archive. The model and file jobs leave those findings out: never filed, never counted, never listed.

This needs policy.yml `keep:` on, as the card keeper does.

### The old one-finding cards

Until 2026-12-11 the scan filed every match as its own "Rotate the … credential found in …" card in the owner's lane, unchecked. On 2026-12-07 the owner declined rotating any of them. The tick closes each one still open, in his lane or his intake, as declined, with a comment saying why (`security_legacy`, `secaccept.legacy`):

1. The broker lists the system's key with each open card and each pending intake item (`keep.cards[].key`, `intake_refs`).
2. A card the tick filed with a security key into the owner's lane, naming one finding (no grouped `Credential` lines), and whose Tracker line checks out as a tick run's, gets its line in the `Security accepted` ledger, as if he had cancelled it, at most 10 a tick. The scan never files, counts or lists that finding again.
3. Its item is cancelled and declined out of the intake, with no lane. One written down already that is still open is closed again; the broker keeps the comment once.

A grouped "Rotate N credentials" card is never closed this way: a builder confirmed each credential on it as live.

## The owners-only digest and the tracker items

An owners-only job used to be refused when it filed anything, because everything else a job writes lands where members read it. A security job is the one exception:

- **The digest stays the owners'.** It holds the counts by severity and kind, what was filed, what did not run (a scanner missing on the pool, a tool that timed out, a repository not bundled, a setting the read token cannot see, the scan job not run at all), the triage notes, and the worst findings. The issue holds a stub, and the text goes to the session store, as for any owners-only job.
- **The stub keeps one more line: the tracker request block.** This is an HTML comment holding the items' titles and texts. The tick reads requests only from digest issues, so without it nothing would be filed.
  - The block holds only what the private tracker shows its members anyway.
  - It holds the stub's own job's block only (`ownersdigest.stub(..., requests=True)`).
  - Members who can read the control repository can read those item texts in the issue's source. They can never read the digest's own words.
- **The tracker is private.** The owner's rotate card and settings go to the owner's lane there; secrets to check go to the coordinator's.

## The business's `security.yml`

It sits at the root of the control repository and belongs to the business (engine.py does not touch it). Only our own public names go in it, never a LAN name or an address (`security.load_spec` refuses both). It holds:

- `secrets`: the secrets allowlist, per repository ([The secrets allowlist](#the-secrets-allowlist)).
- `allowed_hosts`: our own host names. Every endpoint must be one of them or under one.
- `endpoints`: each a name, with `url` (https) and `stage` (`staging` or `production`). Staging is scanned first.
- `images`: each a name, with `ref` and either `tag` or `tag_from`. With `tag_from`, the tag is `sha-<the default branch head of that repository>`. The scanner pool needs pull access to the registry; an image it cannot pull shows in the digest as a failed run.
- `charts` and `terraform`: `repo:path` folders, scanned when their repository was bundled.

## Did the tool work?

A tool that broke is never counted as one that found nothing. `agentlib/security.py` `worked` judges each run, and anything but `ok` stands in the digest under "What did not run". Tried on 2026-12-22 with each tool at the version the scanner image pins:

| Tool | Worked | Broke |
| --- | --- | --- |
| semgrep | exit 0, with findings or without; a file it can't parse is only a warning | 2 without a network (it says nothing at all), 7 without its rules |
| osv-scanner | 0, 1 with findings, 128 without any lock file | 127; a lock file it can't read shows only on stderr, whatever the exit code |
| gitleaks | 0 | 1; when git fails inside it, still 0 and an empty report, with "0 commits scanned" on stderr |
| trivy, grype | 0 | 1, an image it may not pull included |
| kube-linter | 0, 1 with findings | 1 without a document; "no valid objects found" |
| checkov | 0, 1 with findings | 0 with `resource_count` 0: it read nothing. Without `helm` it leaves every Helm chart out in silence |
| nuclei | 0 | 1, 2 |
| ZAP | 0, 1, 2 | 3; 0 without a report when it can't write it |

Until that day exit 1 counted as "ok" for every tool, and semgrep's and ZAP's whatever it was. So "Everything ran" in a digest from 2026-12-02 to then doesn't say so.

### Files not read

A tool that worked can still leave a file out. Until 2026-12-25 semgrep left out every file over 1,000,000 bytes (its default), and with `--quiet` its report didn't say so: the engine's three largest files, the account broker among them, were never read. It also gave a rule 5 seconds on a file and dropped the file after three rules that needed more.

Now (`scripts/security_scan.py`, `EVERY_FILE`):

- Files of any size are read. A rule may take 10 minutes on one file, and a slow rule never costs the file its other rules. The slowest one took 197 seconds on our largest file.
- One repository may take an hour and all of them 105 minutes. One that would need longer is read again with semgrep's own quick limits.
- What is left out by name is the scan's own list (`IGNORED`): tests, other people's code and built files. A repository's own `.semgrepignore` doesn't count, so no pull request can hide a file with it.
- Everything else that wasn't read, or not whole, is named with its reason under "Files not read, or not whole": too large, out of memory, a rule that ran out of time, a file semgrep can't parse. A reason semgrep gives that this code doesn't know is named too. A Helm template is no YAML until it is rendered, so semgrep can't parse one: those are counted by folder (552 in one repository), and kube-linter and checkov read the chart.
- The digest's stub carries the same list for the shift doctor ([shift-doctor.md](shift-doctor.md), `silent_schedules`), at most 30 names of each kind. A file too large, too slow or too heavy, and a tool that didn't work, become one ticket while there are any. A file semgrep can't parse is only named, a Helm template not even that.
- Findings over 2,000 and notes over 60 are cut, and the cut is counted in a note.

### A scan that isn't finished

The repositories are scanned one after the other, the smallest first, then the charts and the images. The scan has 160 minutes of its own (`SCAN_MINUTES`; `--minutes` for a job with less) inside its job's 180, and no tool runs past that. When it is over, the scan hands on what it found and names every tool and target it didn't reach. A job that is stopped from outside (its machine went, or GitHub's limit) hands on nothing. Either way the digest starts with "THIS SCAN IS NOT FINISHED" and why, its title ends in "(scan not finished)", the page says it first, and the next shift doctor run files a ticket. The pod itself has no time limit in the lab's chart.

### The other tools

The other tools have no limit that hides a file of ours: gitleaks reads every commit whole (it skips lock files, images and packages by name), osv-scanner reads every lock file git doesn't ignore, kube-linter skips YAML over 10 MB.

The digest also says how much was read: "Read: 26 of 26 repositories with their history, 80 of 80 charts, 4 of 4 images."

## Charts that don't render alone

Some charts need a business's values before they render. kube-linter leaves such a chart out without a word, and checkov says so only in its log. So the scan first renders each chart with `helm`. For one that fails it looks up how Argo CD runs that chart (its Application files in the same repository: values files, release name, namespace), and gives both tools the result, every instance in one file, `as-the-lab-runs-it.yaml`. A finding in that file belongs to the chart whose folder it is in. A chart that still doesn't render is named under "What did not run". Values written into an Application itself are not read.

## Chart rules

kube-linter and checkov give no severity, so each of their findings counts as medium and becomes a ticket. The rules in `security.NO_TICKET` don't, each for a reason written beside it:

- it keeps a service running well, and stops nobody (probes, CPU and memory, job clean-up);
- it is a second wall, which only counts once somebody is already inside the container (a read-only file system, seccomp, dropped capabilities);
- the other tool files it already;
- it doesn't hold for how the charts are read (the namespace).

Each of these is one low finding a rule in the digest, with the number of places and an example. Access to the machine itself (privileged, the host's network, its Docker socket) is high, so it comes first. A rule that is not on the list becomes a ticket, a new one included.

## A repository on the lab's forge

A run on the forge clones it there. A run at GitHub has no way to the forge, so it scans the copy GitHub gets of every landed commit ([forge-main.md](forge-main.md), "The copy"), which can be behind if copying has stopped (that has an alarm of its own). A run at GitHub can't ask the forge what its newest commit is. So the digest, the page and the title of such a scan never pass for a full one: they say "not known to be a full scan", with the copy's newest commit, its time and how old it was. Nothing else reads the copy.

## GitHub's settings

The prepare job reads these with its read token and turns them into findings (kind `settings`, tool `github-settings`):

| Setting | Rule | Severity |
| --- | --- | --- |
| Secret scanning off | `secret-scanning` | high on a public repository; low on a private one, which needs GitHub's paid security plan |
| Push protection off | `push-protection` | same as secret scanning |
| Dependabot alerts off | `dependabot-alerts` | medium |
| Default branch protected by neither a branch protection rule nor a ruleset | `branch-protection` | medium |
| Workflows get a write token by default | `workflow-permissions` | medium |
| Workflows may approve pull requests | `actions-approve-reviews` | medium |

GitHub shows `security_and_analysis` and the Actions permissions only to an administrator. The read token is not one, so what it cannot read is said once per setting in the digest. It is never guessed.

## On the lab forge

There the same parts are steps of a chain ([schedules.md](schedules.md#on-the-lab-forge)): `prepare`, `scan`, `scanned`, `model`, `file`. What differs:

- **The scanners run in the ghosts' room**, on machines with the label `ghost-scan`, and get the bundles as a file of the chain. They have no key and no token for anything here. The account broker gives a scan's files to those machines alone, and gives them nothing else (`scan_account`, [security.md](security.md)).
- **The chain holds the findings to their hash.** `scanned` takes `findings.json` from the scan by name and size, and passes it on with its hash. The model's step and `file` check that hash, as on GitHub.
- **It reads what the scan at GitHub reads.** A repository that moved here is taken from GitHub's copy of it ("A repository on the lab's forge"), since no scheduled run has a token that clones another repository on the forge. So the two scans can be held against each other. While GitHub can't be reached there is no scan, and the digest says so.
- **`AGENT_SCANNER`** has to be set here too, to any value. Without it a security job runs with no scanners, and says so.

## Setting it up

- **The scanner pool.** The lab's repository runs the scanner pool `example-agents-scanner`, with the scanners on its PATH. Its only way out is its egress proxy, which allows our own endpoints and the vulnerability databases.
- **The repository variable `AGENT_SCANNER`** names that pool. An owner sets it; the engine never does. Until it is set:
  - the scan job is skipped;
  - the prepare job prints a notice and bundles nothing;
  - the nightly job still files its GitHub-settings findings, and its digest says the scanners did not run.
- **The tracker** comes from business.yml `tickets`, as for any `file_to: tracker` job.
