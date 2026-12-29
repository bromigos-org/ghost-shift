# The media keeper: pictures that keep up with the product

Every project shows itself in pictures: the screenshots in its README and manual, the websites' media, the store listing, the clips and GIFs, the architecture diagrams. They go out of date the moment a screen changes. Three scheduled jobs keep them current, from each repository's own record of what every picture shows and how it is made.

| Job | When | What it does |
| --- | --- | --- |
| `media-doctor` | Mon 09:00 | Deterministic. Finds the pictures whose sources changed after they were made, and files a ticket that starts a ghost for each batch a ghost's shell can remake. |
| `media-keeper` | Mon 09:30 | The lab's model writes the week's digest from the same data, every claim cited, and asks for tracker items for what needs a person. |
| `visual-watch` | the 1st of the month, 10:00 | The lab's model looks at how other products present themselves (hero media, feature tours, diagrams, changelogs with pictures) and proposes what to copy, with links. |

Beside them, in [schedules.md](schedules.md): `site-keeper` (Sundays) files a ticket when a shipped BRODEC feature is missing from brodec.ai, using the site's own feature list and the renders above. `ui-scout` and `ui-review` (Mondays, Wednesdays and Fridays) compare one BRODEC surface a run with the best current products.

## What a repository keeps

`media.toml` at the repository's root lists every asset: its id, the files it writes (`out`), the job that makes it (`[jobs.<name>]`, a headless command or test), the file in the job's output it takes, the source globs whose change makes it stale (`sources`), how it is made (`how`: render, test, vm, site, copy, diagram, clip, or hand and generated), what it shows, its licence, and whether it is public or a store listing's (`public`, `store`). `media.lock.json` records, for each asset, a digest of its sources and its outputs as they were when it was last made. The repository's own `tools/media/media.py` reads and writes both (`media.py status`, `media.py run --only <ids>`); bromigOS's `docs/media.md` describes it.

A job that runs in a ghost's shell says so: `shell = true` under `[jobs.<name>]`. Only those jobs' assets are remade by a ghost on its own. A job that needs a nested desktop, a GPU or a virtual machine leaves it out, and its assets are a person's.

## The states

The digest is every file of the commit's tree matching any source glob, as `<path> <blob sha1>` lines sorted by path, hashed with SHA-256; `scripts/agentlib/media.py` computes it from GitHub's tree exactly as `media.py` does from a checkout (`tests/test_media.py` holds the two to one fixture).

| State | Meaning |
| --- | --- |
| fresh | the sources are as they were when it was made |
| stale | a source changed after it was made |
| missing | the manifest names a file that is not in the repository |
| unverified | the file changed outside `media run`: nobody knows what it shows |
| unlocked | never made or locked by `media run` |

## `media-read`

A schedule that lists `media-read` (always beside `github-read`) reads every repository in scope with the snapshot's read token: one call to see whether it has a `media.toml`; for one that does, the default branch's tip, its tree and the two files. No model and no write token touch it.

- A digest gets `_media.json` beside the snapshot, and a section of `index.md`: per repository, the counts, every asset that is not fresh (worst first: store listings, then public pictures), with a `changes` compare address (what changed since it was made), and the fresh ones by id. A citing digest cites `_media.json`, a `changes` address or a repository's `manifest_url`.
- A doctor gets the same, whole, in its collection, for the `media` check. A doctor that runs only opt-in checks collects nothing else: no runs, jobs, lanes, pins or releases.

## The media doctor

Its only check, `media` ([shift-doctor.md](shift-doctor.md#what-it-checks)), groups the stale and missing assets by repository and job.

- **The repository's own CI remakes it** when the repository has `.github/workflows/media-reshoot.yml` on its default branch (see "Re-shoots in CI" below): one finding per repository for every due asset whose job runs in a shell, action `dispatch`, and later `open_pr`. No ghost and no model.
- **A ghost remakes it** in a repository without that workflow, when the asset has a job, is not made by hand or generated, and its job runs in a shell: one finding per repository and job, action `pr`. In act mode (`DOCTOR_MODE`, the same switch as the shift doctor's) the ticket gets the start label: a ghost runs `python3 tools/media/media.py run --only <ids>`, looks at every picture and opens the pull request the normal way, through every reviewer. The ticket says its kind (docs), the paths it touches and when it is done (`media.py status` says fresh). A store listing's pictures are remade the same way; the ticket says the owner uploads them in the store's console after the merge, and the ghost uploads nothing.
- **A person remakes it** otherwise: listed, action `none`, for the keeper's digest to ask about.
- **Once per batch.** The fingerprint is the set of assets due, not the digest of their sources: while the same pictures wait, more source changes file nothing new; once they were remade and go stale again, a new ticket follows. The findings may go to a public repository (bromigOS): they carry only the repository's own paths and ids.

It runs four times a day (09:05, 13:05, 17:05, 21:05), whatever became of each run: a doctor files a digest only when something changed.

### Re-shoots in CI

Re-shooting is mechanical and needs no ghost, and a lane's egress proxy may refuse what a build downloads. brodec's desktop renders build `brodec-desktop`, whose livekit dependency downloads a prebuilt libwebrtc from GitHub's release downloads; 17 ghost runs of 8 to 25 minutes each stopped without a pull request on that 403 (brodec #558 to #579, 2 Dec 2026; the lane lets that download through since 14 Dec). So a repository that can, re-shoots in its own CI:

1. **The workflow.** `.github/workflows/media-reshoot.yml` in the repository (brodec's runs in the Arch container its `desktop.yml` uses), started by `workflow_dispatch` with the input `only` (asset ids, comma separated; empty: every stale or missing asset whose job runs in a shell). It runs `tools/media/media.py run --only <ids>` (which runs the privacy check and updates media.lock.json), commits what changed to the branch `media/reshoot` with the workflow's own token and pushes it. It cannot open the pull request: GitHub does not let a workflow's token open one, and a pull request it opened would start no checks.
2. **The dispatch.** The media doctor's `media` check sees the workflow in the default branch's tree (agentlib/media.py `RESHOOT_WORKFLOW`) and, while no re-shoot branch is ahead and no re-shoot pull request is open, dispatches it with the due ids (action `dispatch`). The fingerprint is the set of assets due; the same set is dispatched again only after 20 hours (`DISPATCH_AGAIN_HOURS` in scripts/schedule.py: the run failed, or its branch never became a pull request).
3. **The pull request.** A later run sees `media/reshoot` ahead of the default branch with no pull request open, and opens one from it with the App (action `open_pr`), once per branch commit. An App's pull request starts the repository's checks, and the design judge and the public guard review it like any change. While it is open the finding is report only.

Both steps use the file job's rerun token (`Actions` and `Pull requests: write`, minted only for the repositories with a rerun, a dispatch or a pull request this run). In observe mode the receipt says what it would do. A repository without the workflow keeps the ghost's ticket above.

## The media keeper

A digest on the lab's model, `citations: true`, `file_to: tracker`. It reports per project, worst first (what outsiders see first: a store listing, a README's or a site's hero, then the manuals, then the rest), says which batches a ghost already has, names projects without a manifest as gaps, and points out features merged without a picture. Its tracker items (at most 6) are for people only, in the shared ticket shape (`shape: ticket`: kind `docs`, the repository, why, acceptance, size, evidence, paths, goal O9): a picture made by hand or generated, a job that does not run in a shell, an unverified file, a project without a manifest. It complements the docs keeper ([schedules.md](schedules.md)), which reads merged pull requests for features without docs; this one reads the manifests. A tracker item never starts a ghost by itself ([tickets.md](tickets.md#creating-items)); a person hands it over with the ready label.

## The visual watch

Monthly, on the web, with the lab's model: how well-made products present themselves visually, and what our surfaces (bromigos.org, brodec.ai, the bromigOS manual and README, the BRODEC and VECTOR READMEs, the Play listing) should copy. Every claim cites its source (`citations: true`: a web job on the lab's model). At most 3 tracker items in the shared ticket shape, for people. It reads nothing private, so it may sit beside the web.
