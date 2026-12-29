# The project registry

`projects.yml` lists every repository the business has and says, for each, what it is, whether anyone still works on it, and what "healthy" means for it. People read it to see the whole estate in one place; the weekly project keeper ([schedules.md](schedules.md#the-project-keeper)) reads it to know which repositories to look at, on which day, and against what.

It also says which repositories' ghost runs may use an arm64 machine (`arch`, [below](#an-entry)).

It is one of the business's own files, like `business.yml` and `policy.yml`. The engine (`scripts/agentlib/projects.py`) knows only the keys and their rules. A copy for another business writes its own, or deletes this one ([new-business.md](new-business.md)); without the file nothing reads one.

## An entry

```yaml
projects:
  app:
    status: active
    about: "The company's web app, in TypeScript."
    visibility: private
    healthy: [ci-green, bugs-triaged, deps-current, docs-match, release-cadence]
    release_by: coordinator
    release_flow: "A `v*` tag on main runs release.yml, which deploys."
    release_every_days: 30
    watched_by: [project-keeper, ci-doctor]
    module: "Web app"
    inferred: [release_every_days]
```

| Key | Required | Meaning |
| --- | --- | --- |
| `status` | yes | `active` (worked on), `maintained` (kept working, little new), `paused` (left alone on purpose; nothing touches it), `retired` (finished; kept for its history), `fork` (someone else's project, kept for reference), `trial` (a trial repository, business.yml `scope.trial_repos`: private, releases nothing, watched by no job; only a ticket a person labelled `model:<family>` runs there, and its merges mean nothing; [how-it-works.md](how-it-works.md#which-model-writes)). |
| `about` | yes | What it is, in one line of 8 to 160 characters. |
| `visibility` | yes | `public` or `private`, as on GitHub. The project keeper says so when the two disagree. |
| `healthy` | active and maintained | What healthy means for it, from: `ci-green` (the default branch's latest finished runs succeeded), `bugs-triaged` (no open bug older than two weeks without an assignee or a label beyond `bug`), `deps-current` (its dependency files and pinned actions are not far behind), `docs-match` (its README and docs describe the code as it is), `release-cadence` (a release at least every `release_every_days`). Each is checked by code from what GitHub holds. A paused, retired or forked project has none. |
| `release_by` | no (`none`) | Who may tag a release or deploy: `coordinator` (only the business's coordinating session pushes the tag), `owner` (only the owner), `workflow` (the default branch deploys by itself, or another repository's release writes it), `anyone` (anyone with write access), `none` (it does not release). Ghosts never tag or deploy, whatever this says: a release is an `always_ask` kind ([lead.md](lead.md#policyyml)). |
| `release_flow` | with a `release_by` | How a release happens, from its workflows, in one line of at most 400 characters. |
| `release_every_days` | with `release-cadence` | The longest the project should go without a release. |
| `release_tool` | no | The repository whose release-prepare workflow writes this project's release files (itself, or the project it is released with). With it, no one prepares a release by hand: a proposal that would bump the version or write a changelog section (kind `release`, a declared path among `release_files`, or a title, why or "Done when" that names one of them and a release or version) is filed as one item for the coordinator, "Run the release-prepare workflow for <tool>", kind `release`, unassigned, once for every project the tool releases (`projects.release_desk_item`). |
| `release_files` | with `release_tool` | The files that tool writes (exact repository paths, at most 10), never edited by hand. |
| `watched_by` | no | The scheduled jobs that look at it (`schedules/<id>.md`). The tests check that each one exists. |
| `public_rules` | no | A public repository's own rules besides "no private data", at most 10 lines: words or kinds of things it must never name. Write the kind of thing, never the private word itself. |
| `keeper_day` | no | `mon` .. `sun`: pins the project keeper's day for it. |
| `module` | no | The tracker module its tickets go in, when one fits. |
| `inferred` | no | Which of this entry's keys were inferred rather than read from the repository, so the next person checks those first. |
| `note` | no | One line: why it is paused, what replaced it. |
| `shipped_by` | no | How the session store learns its merged work reached people ([below](#how-a-project-ships)): `release` or `deploy`. Only with a `release_by`. |
| `deploy_workflow` | with `shipped_by: deploy` | The workflow file (`deploy.yml`) whose successful run on the default branch deploys it. |
| `shipped_where` | no, with `shipped_by` | Where it goes, in a few words (4 to 120 characters): "an app release (the app stores and GitHub)". |
| `arch` | no (`amd64`) | Which machines its ghost runs may use: `amd64` (amd64 machines only, through the amd64 lane `AGENT_LANE_AMD64`) or `any` (the lane that may also land on arm64). Write `any` only after a run of it has passed on arm64; delete the line to turn it back. A repository this file does not list is `amd64`. Nothing reads it until `AGENT_LANE_AMD64` is set ([how-it-works.md](how-it-works.md#lanes-and-architectures)). |
| `decisions` | no | The folder of its own decision records, from the repository's root (`.agents/decisions`), for a repository whose records are not in `docs/decisions/`: one whose `docs/` is published as a documentation site, for one. Left out, the reviewer reads `docs/decisions/` on its default branch, else `.agents/decisions/` ([decisions/README.md](decisions/README.md#who-reads-them)). At most 120 characters, no `.` or `..` parts. |
| `test` | no | The command that runs its tests, one line of at most 500 characters (`python3 -m unittest discover -s tests`). A work run runs it on the writer's commits before the gate, with no credential and no network; red goes back to the writer and the gate is not asked ([below](#declaring-tests), [how-it-works.md](how-it-works.md#tests-before-the-gate)). |
| `test_minutes` | with `test` | Its time limit, 1 to 60 minutes (15 when left out). |
| `targeted_test` | no | How a ghost runs only the tests for what it changed, one line of at most 300 characters, with a placeholder for the test file or folder (`npx vitest run {path}`). It goes into the writer's brief as written; the engine never runs it. Full builds and end-to-end tests are left to CI, and the sandbox refuses them ([how-it-works.md](how-it-works.md#targeted-checks-in-the-sandbox)). |
| `lab_charts` | no | The lab charts that run an image built from it, each with the globs of the paths that go into that image (1 to 20; at most 20 charts): `brodec-matrix: ["engine/crates/brodec-warden/**"]`. A merged change to those paths is live once the lab pins and rolls that image; the rest of the change goes by `shipped_by` ([plane.md](plane.md#shipping)). Exactly the files the image's Dockerfile copies, each one a path its workflow builds on (`push: paths:`); for the engine's own images tests/test_shipping.py holds the three equal, since a path no build follows waits at the pin for good. |
| `deployed_paths` | no | Paths a deploy workflow of its own puts out, whatever `shipped_by` says for the rest: a workflow file's name, each with 1 to 20 globs (at most 5 workflows): `deploy-web.yml: ["brodec.ai/**"]`. A merged change to those paths is live once that workflow's run on the default branch after the merge succeeded; the rest of the change goes by `shipped_by` ([plane.md](plane.md#shipping)). Only paths the release does not carry. |
| `left_on_branch` | no | What a workflow leaves on a branch at GitHub for somebody to bring in, when it may not write the default branch itself: lines of an exact branch and an exact file, `"lab-catalog/refresh: lab-infra/share/lab/models.toml"` (at most 5). While that file differs from the default branch's, the shift doctor keeps one ticket open ([shift-doctor.md](shift-doctor.md), `left_on_branch`). The branch is read at GitHub wherever the repository lives. |
| `words` | no | The words it is known by, its products and screens (`[phone, watch face, play listing]`), lowercase, at most 40. The lead's grooming settles the repository of a tracker item that names none from them: the project whose words the item uses most, by two or more and twice the next ([lead.md](lead.md#grooming-the-backlog)). |
| `home` | no (`github`) | Where its code and pull requests live: `github`, or `forge`, the lab's Forgejo, once it has moved there and GitHub holds only a copy. Everything about a change of a moved one is on the forge: labels, comments, reviews, checks and the merge. One place at a time, never both. The home is not known when this file can't be read, or while any entry says `forge` and this repository isn't listed: it could be a moved one whose entry was renamed. The file holds only what is so now, not what was: with the last `forge` entry taken out, an unlisted repository reads as GitHub's again. Whoever reads a home that is not known must hold that repository's work. Links to its tickets and pull requests follow the home too (`agentlib/ticketlinks.py`): GitHub's own address for one at home on GitHub and for every number below 100001 (a moved repository's numbers start there), the lab forge's (`sessions.forge.web`, else the variable `AGENT_FORGE_WEB`) for a moved one's, only where every reader may have the lab's address (`sessions.forge.readers: members`), and no link while its home or the forge's address is not known or may not be given. Never the runner's `GITHUB_SERVER_URL`, which on the forge is the forge's for every repository. Each tick tells the account broker every repository's home, or that this file can't be read, as its first act (`scripts/lead_tick.py homes`; [security.md](security.md)): the broker has no copy of this file. **A moved repository's entry is never taken out**; moving back is `home: github`. The engine itself merges and queues nothing on GitHub for a repository that says `forge`, or whose home is not known (scripts/act.py `moved`). The engine's GitHub client refuses, unsent, every call about a moved repository or one whose home is not known (agentlib/moved.py), so a job that hasn't learnt to ask the forge stops with that reason instead of reading a stale copy or writing where nobody looks. The control repository is two things: its code, pull requests and tickets move with its `home`, while the engine's runs and its records (issues labelled `agent-state`, `digest`, `desk-call` or `schedule:…` that the workflows' own account opened, so that a label on a ticket makes it none) stay where the engine runs, on GitHub until the tick itself runs on the forge (`AGENT_RUN_PLACE`). **No entry may say `forge` yet:** the planner and the shift doctor read it, Act and the runs don't. |
| `left_on_github` | no | Only with `home: forge`: nothing is to be brought over from GitHub, for a repository that was made on the forge or left no work behind. It lists the open tickets that stay there by number (`[1]`, at most 3), or `[]` for none. The tick then keeps the repository's last row without moving a ticket, and refuses with a warning when something speaks against it ([how-it-works.md](how-it-works.md#when-a-repository-moves)). Never for a repository whose tickets have to come over. |
| `github_id` | no | GitHub's number of the repository (`gh api repos/<org>/<name> --jq .id`), each once. The session store keeps a ticket's sessions by it, so a planning round that GitHub doesn't answer needs it from here. In such a round a repository that still lives at GitHub is unread: nothing about it is closed, moved, cleared or counted as empty (agentlib/homes.py `unread`). GitHub's own answer counts when there is one; a difference is a warning in the round and a ticket from the shift doctor (`project_ids`). |
| `try_url` | no | The address of the running product for one change, which the user session opens before the change merges ([how-it-works.md](how-it-works.md#the-user-session)): one `http` or `https` address of at most 300 characters, with `{pr}` (the pull request's number), `{sha}` (the head commit), `{branch}` (the branch, its slashes as dashes) or `{repo}` in it, e.g. `https://pr-{pr}.preview.example.org/`. Only where something really deploys each change there (a preview deployment); the QA environment runs commands offline and serves no address. Left out, a user-facing change's session reports "not run" and why, never a pass. No repository has one yet. |
| `merge_queue` | no | `true`: the coordinator's merge queue serves it. The engine queues an approved, green pull request instead of merging it, and the queue merges it once it is green on the default branch with the entries ahead of it ([how-it-works.md](how-it-works.md#the-merge-queue)), and an approval there stands when the default branch moves under the change's own files. In the control repository the engine still merges nothing by itself; the flag says the coordinator's gate queues what it merges there. Only once the repository's workflows run on `merge-queue/**` and the coordinator's gate lists it. |

The parser is strict: an unknown key, a value of the wrong kind, a repository listed twice (names compared without case), or two keys that contradict each other (`release-cadence` without `release_every_days`, `release_files` without `release_tool` or a `release_tool` that names no project in the file, `public_rules` on a private repository, health checks or a watcher on a retired one) is an error that names the project.

## Declaring tests

`test:` is the repository's own check before the gate. Its CI cannot be that check: the commits are not pushed yet when the gate is asked. Once they are pushed, its CI is the second check: the planner asks for a review, or merges, only once the pull request's checks are green, and a red check is a fix run for the writer, never a review.

The tests job has only what GitHub's runner image brings: Python 3 with its standard library, git, bash, jq; no Rust, no pip packages, no apt. Three toolchains it adds itself ([how-it-works.md](how-it-works.md#tests-before-the-gate)):
- **Go** for a checkout with `go.mod`, at its version.
- **Node 24 and the project's package manager** for a checkout with `package.json` or `pnpm-lock.yaml`, when a check runs its tooling: the version `packageManager` pins (`"packageManager": "pnpm@11.5.3"`; a pnpm lock with no pin gets 11.5.3), on PATH, then the frozen install once before the checks. Pin it in `package.json` so the tests job and your CI agree.
- **Flutter** for a checkout with a `pubspec.yaml` (at the top or one folder down) that depends on the Flutter SDK, on x64 runners: the version the repository pins, first found of `.fvmrc`, `.fvm/fvm_config.json`, `.flutter-version`, an exact `flutter:` under the pubspec's `environment:`, and its own CI's `flutter-version:`; none pinned is the newest stable. Pin it in one of those so the tests job and your CI agree.

So:
- Declare `test:` only for a command that passes there. Check it with the runner image the shell pool uses (`shell/Dockerfile`'s base) on a fresh checkout: `docker run --rm --network none -v "$PWD:/work" -w /work <image> bash -c '<command>'`.
- A repository whose tests all need a package or a toolchain declares none until the tests job can reach dependency caches. Say in a comment which ones and why.
- Part of a repository's tests is fine: name what is left out, so nobody reads a green tests job as the whole suite.
- A command that fails in the job for the job's own reasons (a missing tool) sends every change of that repository back to its writer. Keep it to what passed.

projects.yml says which of this business's repositories declare one and why the others do not.

## How a project ships

"Done" means usable, not merged. The session store's statistics keep the two apart: a merge is shipped only when something that is the whole truth for its project says it went out, so `shipped_by` is set only where one thing is:

| `shipped_by` | Shipped when | Use it when |
| --- | --- | --- |
| `release` | a published GitHub release (never a draft) carries the merge; a prerelease is marked as one (an rc for testers) | a tag's release run makes a GitHub release, as each of this business's tagged products does (its projects.yml) |
| `deploy` | a successful run of `deploy_workflow` on the default branch carries it; runs of the same commit are one deploy | the workflow's success is the deploy itself, as a website's `deploy.yml` on every push is |

What a release or deploy carried is exact: the pull requests whose merge commit lies between it and the one before (GitHub's compare), matched by commit, never by a title. The plan step reads them with its read-only token (`agentlib/shipments.py`) and the tick sends them to the store ([sessions.md](sessions.md#accounts-and-releases)).

Left without one on purpose until a single signal is the truth: a repository whose CI both tests and deploys (a run's success does not say a deploy happened), what Argo CD applies (the sync is the truth, not the merge), and images the lab pins by digest (the pin is the deploy). Their merges show as "not tracked", never as shipped.

## The rota

Every `active` and `maintained` project gets one day of the week for the project keeper: its `keeper_day` if it has one, otherwise the day with the fewest projects so far, the projects taken in name order. The same file always gives the same days; adding a project can move the unpinned ones, and a `keeper_day` holds one still. Paused, retired and forked projects get no day.

A project the engine never works on (the control repository, `exclude_repos`, an archived repository) can still be listed, so people see it, but no job reads it: the keeper's snapshot covers only repositories in scope.

## In the tracker

The tracker already routes ghost work by a `repo:<name>` label ([tickets.md](tickets.md)). The same label says which project an item is about: the project keeper's proposals carry it, and a filter on `repo:*` grouped by label is the projects view. Labels the tracker does not have are left off an item, never made by the tick; the lab's Plane bot makes the `repo:` labels its values list (the lab's `helm/plane/values.yaml`, `ghostsBot.repoLabels`).
