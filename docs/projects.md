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
| `lab_charts` | no | The lab charts that run an image built from it, each with the globs of the paths that go into that image (1 to 20; at most 20 charts): `brodec-matrix: ["engine/crates/brodec-warden/**"]`. A merged change to those paths is live once the lab pins and rolls that image; the rest of the change goes by `shipped_by` ([plane.md](plane.md#shipping)). Read from each image's workflow (`push: paths:`) or Dockerfile. |
| `words` | no | The words it is known by, its products and screens (`[phone, watch face, play listing]`), lowercase, at most 40. The lead's grooming settles the repository of a tracker item that names none from them: the project whose words the item uses most, by two or more and twice the next ([lead.md](lead.md#grooming-the-backlog)). |
| `merge_queue` | no | `true`: the coordinator's merge queue serves it. The engine queues an approved, green pull request instead of merging it, and the queue merges it once it is green on the default branch with the entries ahead of it ([how-it-works.md](how-it-works.md#the-merge-queue)), and an approval there stands when the default branch moves under the change's own files (the related change). In the control repository the engine still merges nothing by itself; the flag says the coordinator's gate queues what it merges there. Only once the repository's workflows run on `merge-queue/**` and the coordinator's gate lists it. |

The parser is strict: an unknown key, a value of the wrong kind, a repository listed twice (names compared without case), or two keys that contradict each other (`release-cadence` without `release_every_days`, `release_files` without `release_tool` or a `release_tool` that names no project in the file, `public_rules` on a private repository, health checks or a watcher on a retired one) is an error that names the project.

## Declaring tests

`test:` is the repository's own check before the gate. Its CI cannot be that check: the commits are not pushed yet when the gate is asked. Once they are pushed, its CI is the second check: the planner asks for a review, or merges, only once the pull request's checks are green, and a red check is a fix run for the writer, never a review.

The tests job has **no network** and only what GitHub's runner image brings: Python 3 with its standard library, git, bash, jq. No Go, Node, Rust or Flutter, no pip packages, no apt. So:
- Declare `test:` only for a command that passes there. Check it with the runner image the shell pool uses (`shell/Dockerfile`'s base) on a fresh checkout: `docker run --rm --network none -v "$PWD:/work" -w /work <image> bash -c '<command>'`.
- A repository whose tests all need a package or a toolchain declares none until the tests job can reach dependency caches (the related change). Say in a comment which ones and why.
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
