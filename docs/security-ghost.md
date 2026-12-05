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
- **`model: local`.** The lab's model triages. No Claude account is used.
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
     - Clones go over https. The token goes in an `http.extraheader` that git reads from the environment (`GIT_CONFIG_COUNT`), never in a URL, an argument, a file or a log.
     - Smallest repositories go first. The limits are 1.5 GB of bundles in all, 512 MB for one repository, and 12 minutes. What was skipped is said in the digest.
   - It hands these to the scan job as a second artifact, `schedule-scan-in`: the bundles, `targets.json` and the scan's scripts.
2. **scan** (the lab's scanner pool, `vars.AGENT_SCANNER`)
   - It has an empty job token, no environment, no secret and no checkout.
   - It fetches that artifact by id and checks its hash before unpacking it.
   - It runs `scripts/security_scan.py scan IN OUT --set nightly|weekly`, then uploads one file, `findings.json`, and announces its hash.
   - It never does anything destructive and never contacts a third party's address. An endpoint whose host is not in `allowed_hosts` is refused before anything is sent.
   - Production endpoints get only reads: the header check and ZAP's passive baseline. Nuclei runs only on staging, at 5 requests a second, without its intrusive, fuzzing, brute-force or denial-of-service templates.
   - Lab services are scanned only from inside the lab, by this pool. `security.yml` names public sites only.
3. **ticket, model** (the lab's model through the gateway, as for any `model: local` job)
   - The model job fetches the findings by id. It reads them only after their hash matches the one the scan job announced, and the script checks the hash again, then checks every finding's shape (`security.clean`).
   - The findings go beside the prompt as `_findings.json`: each finding's id, tool, kind, severity, target, path, line, rule and title. No detail, no fix, and never a secret's value, because no finding holds one.
   - The model answers only the triage JSON that `security.apply_triage` reads: `{"order", "duplicates", "false_positives"}`.
   - The same job writes the Dossier (the job's page), in code: counts, what went where, what did not run, and the worst fixes by title. A secret is counted there, never placed.
   - With no findings, no model is asked.
4. **file** (GitHub tokens; no model)
   - Its script reads the findings file only when the file's hash is the one the scan job announced, and checks every finding's shape again. It also reads the settings from the prepare job's archive, checked against that job's hash.
   - It holds the model's triage to the findings code made: unknown ids are ignored, a secret is never a false positive, and a false positive needs a reason.
   - Code decides where each finding goes (`security.where_to`):
     - **A found secret** becomes a rotate step for the founders: one tracker item, labelled `needs-owner` and assigned to the owner. It gives the path, the rule and the commit, never the secret, plus the exact steps. Its "Who can start it" line gives the owner's-lane reason ([lead.md](lead.md#the-owners-lane)).
     - **A GitHub setting** that needs fixing goes to the owner's lane too, because only an organisation owner can change it.
     - **A critical or high finding, or a medium one in code, a chart or a setting**, becomes a fix in the tracker. It is decision-ready ([ticket-style.md](ticket-style.md)) and of kind `fix`, so VECTOR may hand it to a ghost under policy.yml like any tracker item. A fix in a public repository says, under "Not in scope", that its issues, pull request and commits name the change only, never the flaw.
     - **The rest** stays in the digest and on the page.
   - **Each finding is filed once.** An item's key in the tracker is `security/<finding id>`, which the system's next tick uses in place of the run's key (`agentlib/trackeritems.py`, `planner.handle_tracker_items`). The tick takes that key only from a `kind: security` job. The file job also leaves out every finding the Tracker ledger already holds. At most `may_file` new items go out a run, rotate steps first. The rest wait for the next run.
   - **If the model failed**, every finding is still filed, in code's order, and the digest says the findings were not triaged.
5. **keep.** The owners-only digest goes to the session store ([Owners only](schedules.md#owners-only)).

## The owners-only digest and the tracker items

An owners-only job used to be refused when it filed anything, because everything else a job writes lands where members read it. A security job is the one exception:

- **The digest stays the owners'.** It holds the counts by severity and kind, what was filed, what did not run (a scanner missing on the pool, a tool that timed out, a repository not bundled, a setting the read token cannot see, the scan job not run at all), the triage notes, and the worst findings. The issue holds a stub, and the text goes to the session store, as for any owners-only job.
- **The stub keeps one more line: the tracker request block.** This is an HTML comment holding the items' titles and texts. The tick reads requests only from digest issues, so without it nothing would be filed.
  - The block holds only what the private tracker shows its members anyway.
  - It holds the stub's own job's block only (`ownersdigest.stub(..., requests=True)`).
  - Members who can read the control repository can read those item texts in the issue's source. They can never read the digest's own words.
- **The tracker is private.** Rotate steps and settings go to the owner's lane there.

## The business's `security.yml`

It sits at the root of the control repository and belongs to the business (engine.py does not touch it). Only our own public names go in it, never a LAN name or an address (`security.load_spec` refuses both). It holds:

- `allowed_hosts`: our own host names. Every endpoint must be one of them or under one.
- `endpoints`: each a name, with `url` (https) and `stage` (`staging` or `production`). Staging is scanned first.
- `images`: each a name, with `ref` and either `tag` or `tag_from`. With `tag_from`, the tag is `sha-<the default branch head of that repository>`. The scanner pool needs pull access to the registry; an image it cannot pull shows in the digest as a failed run.
- `charts` and `terraform`: `repo:path` folders, scanned when their repository was bundled.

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

## Setting it up

- **The scanner pool.** The lab's repository runs the scanner pool `bromigos-agents-scanner`, with the scanners on its PATH. Its only way out is its egress proxy, which allows our own endpoints and the vulnerability databases.
- **The repository variable `AGENT_SCANNER`** names that pool. An owner sets it; the engine never does. Until it is set:
  - the scan job is skipped;
  - the prepare job prints a notice and bundles nothing;
  - the nightly job still files its GitHub-settings findings, and its digest says the scanners did not run.
- **The tracker** comes from business.yml `tickets`, as for any `file_to: tracker` job.
