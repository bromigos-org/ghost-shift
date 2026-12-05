# Scheduled jobs

One file per job in `schedules/`. The file name is the job's id.

| Job | When (business time zone) | Reads | Tickets |
| --- | --- | --- | --- |
| `mission-control` | daily 07:05,13:05, Claude, free when nothing moved | GitHub | none |
| `ci-doctor` | daily 06:35,10:35,14:35,18:35, lab model, free when nothing moved | GitHub, private repositories, restricted | up to 3, and they start agents |
| `ci-doctor-public` | daily 06:50,10:50,14:50,18:50, lab model, free when nothing moved | GitHub, public repositories, restricted | up to 3, and they start agents |
| `stale-triage` | daily 08:10, lab model, free when nothing moved | GitHub | up to 3, a person starts them |
| `competitor-watch` | mon,wed,fri 08:20, lab model | the web | up to 3, a person starts them |
| `weekly-recap` | mon,thu 16:10, lab model, free when nothing moved | GitHub | none |
| `retro` | tue,fri 15:10, lab model, free when nothing moved | GitHub, the Runs, Reviews, Ghost tickets and Triage ledgers ([below](#the-retro)) | up to 3, in the tracker, for people |
| `roadmap-planner` | mon,thu 08:45, Claude, free when nothing moved | GitHub, the tracker, the goals, two weeks of digests ([below](#the-roadmap-planner)) | up to 6, in the tracker, labelled `roadmap` |
| `agent-summary` | daily 12:15,18:15, lab model, free when nothing moved | GitHub | none |
| `founders-brief` | daily 07:35, Claude, free when nothing moved | GitHub (private), the tracker; every claim cited ([below](#citations)) | none |
| `model-watch` | mon,thu 06:35, lab model | the web; every claim cited | up to 3 tracker items (shared shape, kind `ops`): a model that beats what the lab serves, with its licence |
| `model-watch-daily` | daily 05:50,13:50,21:50, lab model | the web; cited | up to 1 tracker item, for a release that cannot wait |
| `os-scout` | daily 06:25, lab model | the web, two release feeds, bromigOS's theming doc; cited; private (`no_public`) | up to 3 tracker items: features for bromigOS (monthly: documentation practice) |
| `rice-watch` | daily 06:15, lab model | r/unixporn and r/hyprland listings ([feeds](#feeds)), the web; cited | none: setups, tool counts and palette counts for `tool-coverage` |
| `tool-coverage` | mon,wed,fri 07:40, lab model, free when nothing moved | GitHub (private), data/tool-coverage.md, bromigOS's theming doc, the week's scene digests; cited; private | up to 3 tracker items: "theme X", "configure X from Settings", "integrate X with VECTOR", new colour themes |
| `goal-keeper` | daily 06:20, lab model, its proposals structured by one frontier call when its block is missing | GitHub, the tracker, the goals, this repository's digests; each objective's number counted by code ([below](#the-goal-keeper)); cited | up to 3 tracker items, all for the objective with the biggest gap, each naming it and its number, through the ghost tickets' intake |
| `world-keeper` | daily 05:25, lab model, free when nothing moved | GitHub (bromigOS), the tracker, the goals, the worlds playbook; cited | up to 2 tracker items: the worlds program's next stage, and a lab gap a stage needs ([below](#the-world-keeper)) |
| `docs-keeper` | daily 07:15, lab model, free when nothing moved | GitHub (the products' and websites' merged pull requests); cited | up to 3 tracker items, kind `docs`: a feature with no doc, a stale doc, an old screenshot |
| `project-keeper` | daily 05:45,11:45, lab model, every kept project every day, shared over its two slots ([below](#the-project-keeper)), free when nothing moved | GitHub: today's projects of projects.yml, with their health computed by code; cited | up to 9 tracker items (3 per project) in the ticket shape, each labelled with its project |
| `shift-doctor` | every hour at :20, lab model | GitHub, the lab's numbers ([shift-doctor.md](shift-doctor.md)) | up to 4, from its checks; in act mode the pull-request kind start ghosts |
| `media-doctor` | daily 09:05, lab model | GitHub, the media manifests ([media-keeper.md](media-keeper.md)) | up to 4, from its `media` check; in act mode each re-shoot starts a ghost |
| `media-keeper` | daily 09:40, lab model, free when nothing moved | GitHub, the media manifests; every claim cited | up to 6 tracker items (shared shape, kind `docs`), for people: pictures made by hand, jobs that need a desktop |
| `visual-watch` | tue,fri 10:10, lab model | the web; every claim cited | up to 3 tracker items (shared shape, kind `docs`): what to copy from how other products present themselves |
| `ui-scout` | daily 07:10,15:10, lab model, one BRODEC surface a run ([turns](#turns)) | the web, eight reference products' changelogs ([feeds](#feeds)), bromigOS's shift and board docs on its lab turn; cited | none: ideas for `ui-review` ([below](#the-ui-scout-and-the-ui-review)) |
| `ui-review` | daily 11:10,19:10, lab model, the same surface as that slot's scout, free when nothing moved | GitHub, the tracker, the scout's digest of today ([`digests_from`](#a-schedule-file)), that surface's design docs, BRODEC's render list and our current renders as pictures, seen by the vision model ([renders](#renders)); cited | up to 2 tracker items (shared shape): a small screen change, or one request for three design options |
| `overnight` | daily 06:00, lab model | the night's digests of six jobs (`control_digests`) | none: it keeps the company's pinned page "Overnight" ([its own page](pages.md#a-jobs-own-page)); the page's widgets read the store, the model writes only its note |
| `fleet-plan` | mon,thu 06:50, lab model | the tracker (`tracker-read`), its own last note | none: it keeps the company's pinned Dossier "Fleet architecture and improvement plan" ([its own page](pages.md#a-jobs-own-page)); the architecture, the improvements and how they fit are the page file's fixed parts, the model writes only where each ticket stands |
| `expert-learning` | mon,thu 06:55, lab model | the tracker (`tracker-read`), its own last note | none: it keeps the company's pinned Dossier "Systems that learn from experts"; the research is the page file's fixed parts, the model writes only where each idea's ticket stands |
| `own-forge` | mon,thu 07:00, lab model | the tracker (`tracker-read`), its own last note | none: it keeps the company's pinned Dossier "Our own forge: Forgejo, GitLab or GitHub"; the cost, the comparison, the fit and the plan are the page file's fixed parts, the model writes only where each step's ticket stands |
| `oh-my-openagent` | mon,thu 07:05, lab model | the tracker (`tracker-read`), its own last note | none: it keeps the company's pinned Dossier "What we take from Oh My OpenAgent"; what it is, its licence, how it is built, what we already do and the changes are the page file's fixed parts, the model writes only where each change's ticket stands |
| `fleet-unstuck` | mon,thu 07:10, lab model | the tracker (`tracker-read`), its own last note | none: it keeps the company's pinned Dossier "How the fleet stops getting stuck"; the numbers of 2 Dec, the hand-off ladder and the fixes are the page file's fixed parts, beside live counts from the store; the model writes only where each fix's ticket stands |
| `model-costs` | daily 06:40, lab model | the business's model usage from the lab's trace store (`traces-read`), its own last note | none: it keeps the company's pinned Dossier "Model costs and quality" ([below](#model-costs-and-quality)); code writes every number, the model writes only what stands out |
| `site-keeper` | daily 08:40, lab model, free when nothing moved | GitHub, the tracker, the media manifests, brodec.ai's feature list ([below](#the-site-keeper)); cited | up to 2 tracker items, kind `docs`: a shipped BRODEC feature brodec.ai doesn't show, or bromigos.org not sending people there |
| `guide-writer` | mon,wed,fri 09:20, lab model only, free when nothing moved | GitHub (merged pull requests, docs, the manual, the site's articles), the article format; cited ([below](#the-guide-and-blog-writers)) | up to 1 tracker item, kind `content`: one guide for bromigos.org, planned, started on the lab's model (`writer: lab`) |
| `blog-writer` | tue,thu,sat 09:20, lab model only, free when nothing moved | GitHub (the week's merges and releases), today's model-watch and ideas-scout digests, the site's articles; cited ([below](#the-guide-and-blog-writers)) | up to 1 tracker item, kind `content`: one post for bromigos.org, planned, started on the lab's model (`writer: lab`) |
| `security-nightly` | daily 02:40, lab model | every repository in scope with its history (bundled by the prepare job), our images, the lab's charts, GitHub's settings; scanned in the lab's scanner lane ([security-ghost.md](security-ghost.md)) | up to 10 tracker items, decided by code: a rotate step per found secret (the founders'), a fix per serious finding; owners-only digest |
| `security-weekly` | sun 03:20, lab model | our own endpoints from security.yml: TLS, headers, ZAP's passive baseline, nuclei's safe templates on staging ([security-ghost.md](security-ghost.md)) | up to 6 tracker items, decided by code; owners-only digest |
| `desktop-audit-judge` | never by the clock (`enabled: false`): started by hand once the desktop audit is merged | BRODEC's desktop renders and the audit's table of screens ([below](#the-design-judges-table)) | none: the judge's verdict beside the audit's for each screen, and which agree |
| `observability-research` | never by the clock (`enabled: false`): started by hand once, on the gateway's model (the ChatGPT plan) | the web; every claim cited; private (`no_public`) | up to 3 tracker items (shared shape): the first steps to build the stack it picks for tracing, cost and evaluation of the ghosts, `infra` in the lab's repository and `feature` in the engine |
| `experiments` | daily 09:20,15:20, the gateway's model (code asks the gate; no model writes), free when nothing moved | this repository's experiment tickets, the replay cases and their changes on GitHub ([below](#the-experiments)) | none: each experiment kept or dropped on its numbers, its scorecard on the ticket |
| `desktop-motion-audit` | never by the clock (`enabled: false`): started by hand, on the gateway's model (the ChatGPT plan) | GitHub, the tracker, DRIFTGLASS and BRODEC's motion docs, the render list and every desktop render as pictures (`renders_max`, the vision model's `renders_focus`, [below](#renders)), the UI research digests; cited | up to 7 tracker items (shared shape): motion tickets for the ghosts, kind `feature`, and one request for three motion directions |
| `design-pick` | daily 08:30,14:30, and within ten minutes of a merge labelled `design-options`; the gateway's model (the ChatGPT plan), free when nothing moved | the oldest design option set under design/options not yet picked, as pictures ([below](#the-design-pick)), DRIFTGLASS and BRODEC's design docs, the UI research digests, the tracker; cited | none: scores, the pick, the changes it wants |
| `ux-walk` | mon 09:40, and after each brodec release; the gateway's model (the ChatGPT plan), free when nothing moved | brodec's UX walk (docs/ux-walk: what every click led to, by code) and each screen's picture, the UI research digests, the tracker; cited | up to 8 tracker items (shared shape): crashes, dead ends, missing hints, places that send people away |
| `progress-highlights` | daily 05:40, lab model, free when nothing moved (no model when no piece of work moved) | the store's pieces of work that moved since their highlights, with their merged changes and releases, through the run's grant ([below](#the-highlights)) | none: up to three highlights per piece, kept in the store for the Progress screen; nothing public |

Every job's file also says what it is for (`purpose`) and its group (`category`), for the Schedules screen.

Each run files a digest as an issue in this repository, labelled `digest` and `schedule:<id>` and assigned to the first person in `allowed_actors`. Close the ones you have read. A doctor (`kind: doctor`, below) files one only when something changed, and at least once a day. A job that stops running, or runs green and files nothing, is found by the shift doctor's `silent_schedules` check ([shift-doctor.md](shift-doctor.md)).

## A schedule file

```
---
name: CI doctor
when: daily 06:30
tools: [github-read]
may_file: 3
auto_start: true
repos: any
---
The prompt: what to look at, what to write, how long.
```

| Key | Meaning |
| --- | --- |
| `name` | Shown in the digest's title, and in the Status issue next to the tickets the job filed ("Proposed by Mission Control"). |
| `purpose` | One line, at most 120 characters, on what the job is for ("Finds broken checks in private repositories"), shown under its name on the Schedules screen ([sessions.md](sessions.md#the-schedules-screen)). Quote it when it holds a colon or an apostrophe. |
| `category` | Its group on the Schedules screen: `brief`, `doctor`, `watcher` or `keeper`. Left out: the screen guesses from the kind and the id. |
| `template` | The id of the template the job was made from, for the template's track record. Set by the tick when it adds a job from a template. |
| `when` | Days and `HH:MM`, or several times a day as a comma list (`daily 06:35,10:35,14:35`: at most 8, in order, at least an hour apart; each time is its own run slot, [below](#when-a-job-is-due)). Days: `daily`, `weekdays`, `weekends`, or a comma list of `mon`..`sun`. Or `monthly D HH:MM`: on day D of every month, 1 to 28 (so every month has it). Or `hourly :MM` (a doctor). The time zone is `timezone` in business.yml. A comment line above it says why the job runs that often. |
| `tools` | `github-read`: the model gets a snapshot of GitHub as files (below). `tracker-read`: a read-only snapshot of the company's tracker as `_tracker.json` ([below](#what-tracker-read-gives-the-model)). `media-read`: the repositories' media manifests, assessed, as `_media.json` ([media-keeper.md](media-keeper.md)); only with `github-read`. `web`: web search and page fetch. Listing `github-read` and `web` gives one run private data and a way out; avoid it ([security.md](security.md)). `tracker-read` is never allowed with `web` or `auto_start`. `admin-read`: the business's own admin numbers, aggregates only, through the account broker, only the reads `admin_reads` names ([admin.md](admin.md)). `meeting-read`: one call's notes and transcript, from Meet when the business has Google, else from its own tracker, every line numbered ([meetings.md](meetings.md)). `calendar-read`: the business's Google calendar for the coming days as `_calendar.json`; `drive-read`: the Google documents `drive:` names (ids or links, at most 10), every line numbered, in `_drive/` ([google.md](google.md)). Neither comes with `web`. `traces-read`: the business's own model usage from the lab's trace store, counts only, through the account broker, as `_costs.json` ([below](#model-costs-and-quality)); never with `web` or `visibility: public`. `admin-create`: the job may ask for things its business makes through its own product (an image, a video, a draft in its calendar), under the budget its founders set; with `admin-read` and `may_create` (1 to 8 a run, as a person writes it; the budgets cap what they cost), never in a public job. The model only asks, in a fenced `admin-acts` block; the tick sends; the broker checks every field and the budget, and the digest then says what was made and what it cost ([tools.md](tools.md)). |
| `may_file` | The most tickets one run may file. Default 0. Without `auto_start`, a filed ticket waits for a person's `agent-ready`; until it gets one, the Status issue lists it under **Proposed**. |
| `auto_start` | `true`: filed tickets also get `agent-ready`, so agents start on them with nobody reading them first. Default `false`. Only allowed with `tools: [github-read]`; the loader refuses it with `web`. Such a job gets the restricted snapshot (below), and a ticket may only go to a repository whose failing run is in it. |
| `visibility` | Which repositories the snapshot covers: `any` (default), `private` or `public`. A run that read anything private files no ticket in a public repository, so a job that should file in public repositories is a `public` one. |
| `ghost_role` | Optional: the role whose ghost wears this schedule's runs ([ghosts.md](ghosts.md)), for example `scout` or `scribe`; a pin in `ghosts.yml` comes first. Default `ci_doctor`. Display only. |
| `repos` | Where tickets may go: `any` (every repository in scope), a list of names, or `projects`: projects.yml's active and maintained projects ([projects.md](projects.md)), so a retired repository leaves every such job at once (docs-keeper and the scouts use it). With a list, the prompt names only those repositories. |
| `kind` | `security`: the security ghost ([security-ghost.md](security-ghost.md)): open scanners in the lab's scanner lane, code decides where each finding goes, the lab's model only triages; with `scan`, `model: local`, `tools: [github-read]`, `audience: owners`, `no_public: true` and `file_to: tracker` when it files. `retro`: a digest whose numbers come from the engine's own ledgers, computed by code ([below](#the-retro)); reads `github-read`, never the web or public-only, no `auto_start`. `digest` (default): the model writes the digest and may ask for tickets. `doctor`: deterministic checks find problems and decide every ticket and rerun; the model only writes the opening paragraph ([shift-doctor.md](shift-doctor.md)). A doctor reads `github-read` and may add `lab-read`; never `web`, never `auto_start`. |
| `lab_repo` | A doctor's: the repository the lab is described in (lanes, image pins), and where its lab tickets go. |
| `enabled` | Optional, default `true`. `false`: the job is kept and never due (paused). |
| `file_to` | Where the tickets go: `github` (default), issues in a repository; or `tracker`, items in the company's tracker ([below](#filing-to-the-tracker)). `tracker` needs `may_file` above 0, a digest, and no `auto_start`. |
| `lab_ignore` | A doctor's: lab namespaces, workloads and Argo CD applications it never reports, as a list of names or globs (case ignored). For what runs in the lab but is someone else's, for example another company's (`["*acme*"]`). |
| `citations` | `true`: every claim line of the digest names its source, or the file job marks it "Unverified:" ([below](#citations)). For a digest that reads `github-read` (sources: the snapshot), or that reads the web with `model: local` (sources: what its own run read, [below](#citations-on-the-web)). Default `false`. |
| `feeds` | Optional, with `web`: up to 10 public feeds (RSS, Atom, a subreddit's listing) read before the model starts ([below](#feeds)). |
| `read_files` | Optional: up to 5 files of repositories in scope (or this repository's), `repo:path` or `repo:path#Heading` for one Markdown section, put beside the snapshot as `file--<repo>--<path>` (with `--<heading>.md` for a section), each starting with its address. A job that reads the web reads only public repositories' files. |
| `doc_files` | Optional, `true`: each repository's snapshot also lists its documentation files (`doc_files`: Markdown and reStructuredText outside vendored folders, at most 300) and the files each pull request closed in the window changed (`pull_request_files`, at most 30 pull requests and 60 files each), so a docs job can name the exact paths a ticket may touch. |
| `no_public` | Optional, `true`: nothing this job writes may reach a public repository. Needs `file_to: tracker` or `visibility: private`; the prepare job drops every public repository from where its tickets may go, and the prompt says so. For a job whose subject a public repository must never name. |
| `mirrors`, `mirrors_sha256` | Optional, together: the brief restates a section of another file (`repo:path#Heading`), for example a web job's copy of a private list it may not read itself, and `mirrors_sha256` is that section's fingerprint (`schedules.section_sha256`) when the copy was made. The shift doctor files one ticket here when the section changes or is gone ([shift-doctor.md](shift-doctor.md)), so nobody has to remember the copy. |
| `rota` | Optional, `projects`: each run covers only the projects of `projects.yml` whose rota day it is ([projects.md](projects.md#the-rota)), and the prepare job writes their health, computed by code, beside the snapshot as `_projects.json` ([below](#the-project-keeper)). Only for a digest that reads `github-read` (not the web), with `citations: true` and no `repos` list. |
| `goals` | Optional, `keep`: the goal keeper ([below](#the-goal-keeper)). Only for a digest that reads `github-read`, `tracker-read` and `goals-read` (not the web), with `citations: true`, `file_to: tracker`, `shape: ticket` and `may_file` 1 to 3, never `rota`. |
| `goal_checks` | Optional, with `goals: keep`: how code counts each objective's check, a mapping of objective ids to one measure line each ([below](#the-goal-keeper)). An objective it leaves out has no number. |
| `shape` | Optional, `ticket`, with `file_to: tracker`: the model writes its items in the shared ticket shape (agentlib/ticketshape.py: `title`, `why`, `acceptance`, `kind`, `repo`, `size`, `evidence`, `paths` (exact files; without them a ticket never starts by itself), optionally `goal`, `estimate`), checked there and written as tracker items with "Done when", the evidence and the numbers in their text. A `why` over 1000 characters or an `acceptance` over 500 is shortened at a sentence to fit, with a note; a proposal dropped for any other reason is named, with the reason, in the digest's notes. |
| `writer` | Optional, `lab`, with `shape: ticket` and `model: local` (never `no_public`): the `content` tickets this job files itself start on the lab's model with no person's `model:lab` label, for a public repository or one in business.yml `public_guard.sites`, naming exact files only ([below](#the-guide-and-blog-writers); decision 20261202-232216). A job VECTOR drafts never has it, and a copy from the screen leaves it out. |
| `labels` | Optional, with `file_to: tracker`: up to 3 of the system's labels (`roadmap`, `board:todo`, `board:research`) put on every item the job files, besides `agent-filed`. |
| `window_days` | Optional, 1 to 14, for a digest that reads `github-read`: what happened in the last N days is listed by code, not by the model ([below](#the-window)). |
| `carry_forward` | Optional, for a digest that reads `tracker-read`: the id of the business's call wrap-up (`kind: wrapup`). The digest opens with last call's items and where each stands, written by code from the tracker snapshot ([meetings.md](meetings.md#carried-into-the-next-brief)). |
| `follow_through_days` | With `carry_forward`, 1 to 14, default 3: from this many days after the call, every item with no movement is listed as such. |
| `checks` | A doctor's: the checks it runs, by name. Left out: every check but the opt-in ones. `media` is opt-in, and needs `media-read` ([media-keeper.md](media-keeper.md)). |
| `model` | Optional: `local` (the lab's own model, through the gateway), `gateway` (the gateway's stronger model, business.yml `schedule_local.gateway_model`, with the lab's own as its fall-back) or `frontier` (Claude, through the subscription's accounts). Left out, business.yml's `schedule_model` decides ([below](#which-model)). |
| `skip_unchanged` | Optional, `true`: a run whose inputs are exactly the last written run's skips the model, files no digest and says "checked, nothing new" ([below](#free-when-nothing-moved)). Default `false`: every run asks the model, as before. |
| `quiet_hours` | Optional, with `skip_unchanged`: 1 to 168, default 24. At least one written run this often, even when nothing moved. |
| `digests_from` | Optional, with `github-read`: up to 3 other jobs' ids. Each one's digest of today (the business's day, filed by the system's bot) goes beside the snapshot whole, as `_digest--<id>.md` starting with its address, instead of being found inside `_control.json`'s list of earlier digests, which is cut to 6,000 characters each and may be cut again to fit a lab model's prompt. A job that filed nothing today is said in the prompt. |
| `control_digests` | Optional: whose earlier digests `_control.json` holds, a list of 1 to 10 schedule ids, `own` for this job's own (`[own]`, `[own, ig-comment-topics]`). Left out: every job's, as before. A job that compares only with its own last runs should name `[own]`: otherwise it is handed a week of every job's digests, about 144,000 characters for one business on 2 Dec 2026, which a job on the lab's model must page through. |
| `page` | Optional, `true`: the job keeps one page of the company's, named by its id, for members, its widgets from `pages/<id>.json` in this repository and nothing else; each run writes its next version through the run's session grant, with the note the model wrote under `## For the page`, ids taken out ([pages.md, "A job's own page"](pages.md#a-jobs-own-page)) |
| `lab_only` | Optional, `true`, with `model: local`: every model call of the run is the lab's own ([Lab only](#lab-only)). An input too long for the lab's model fails the run with a line saying so, never the gateway's model; no `renders`, `judge` or `option_sets` (a vision model on the gateway describes pictures), and the proposals are the lab model's own words (no structure model). The guide and blog writers say it. |
| `page_audience` | Optional, with `page: true`: `owners` keeps the job's page for the company's owners alone, so its owners-only reads read on it ([pages.md, "A job's own page"](pages.md#a-jobs-own-page)). Only for a job that is owners-only itself (`audience: owners`), and never with `post`. `members` (the default) as before. |
| `post` | Optional, `no_call`, with `page: true` and `calendar-read`: the run reads the business's calendar (the account broker's events, `call` when it has a Meet link). On a day with a call its page is the brief and it posts nothing. On a day without one it posts its answer's `## For the channel` section (ids taken out) into the company's General channel with its page attached, keyed by the day (never twice a day) and not at all when the words are its last post's ([sessions.md](sessions.md), "Messages in a channel"). Code decides, never the model; the run's record says what it did and why (`post`) |
| `google` | Optional, with `calendar-read`, `drive-read` or `meeting-read`: only these of the business's Google accounts (`[default, nick]`). Without it, every account the business connected for its agents ([google.md](google.md#several-accounts)). A narrowing, never a way to more. |
| `admin_reads` | Optional, with `admin-read`: the business's admin queries this job reads, by name (`[funnel_health, signups]`, at most 24). The broker calls those and no other, and a name it does not list comes back `not_listed`. Without it, the job gets only the queries the lab marks `any_job` ([admin.md](admin.md#which-reads-a-job-gets)). A narrowing, never a way to more: a money or sales read reaches only a job that names it. |
| `audience` | Optional: `owners` keeps the job's digest and its card to the company's owners ([Owners only](#owners-only)); `members` (the default) is everyone in the company, as before. An owners-only job is a digest that files nothing: never with `may_file`, `may_propose`, `may_create`, `rota`, `carry_forward` or `visibility: public`. The one exception is a `kind: security` job, which files tracker items ([security-ghost.md](security-ghost.md#the-owners-only-digest-and-the-tracker-items)). |
| `on` | Optional: what else starts the job besides its times ([Starting on an event](#starting-on-an-event)): `merged` (a label and `repos`), `released` (`repos`), `tracker` (a Plane `project` and the state or state group it moves `to`), `admin` (one of its `admin_reads`). A digest that runs at its times of day only. |
| `max_per_hour`, `max_per_day` | With `on`: the most event starts an hour (1 to 6, default 2) and a day (1 to 24, default 12). Events over them wait and go into the next run that may start. |
| `keep_days` | Optional: its digest is kept this many days (1 to 365) in the app, then removed; its issue holds a stub ([Kept only so long](#kept-only-so-long)). Never with `may_file`. |
| `renders` | Optional: our own renders as pictures ([below](#renders)): up to 4 `repo:<asset id glob>` of that repository's `media.toml`, for every run, or a mapping of `turns` names to such lists. A job that reads the web gets public repositories' pictures only. |
| `renders_max` | Optional, with `renders`: how many pictures a run fetches, 1 to 40 (default 6), for a job that looks at a whole app in one run; the vision model still sees them 6 at a time ([below](#renders)). Not with `judge`, which fetches up to 40 already. |
| `renders_focus` | Optional, with `renders`: one line (at most 400 characters) the vision model is also asked to say about each picture, inside its description: what this job looks for (the motion audit: where a screen is flat against DRIFTGLASS). |
| `option_sets` | Optional: a folder of this repository (`design/options`) of design option sets. Each run takes the oldest set no digest of the job has picked, its `brief.md` and its pictures as renders ([below](#the-design-pick)). For a citing digest that reads `github-read`, not the web, with no `renders` or `judge`. |
| `judge` | Optional, a digest with `model: local`, `renders` as one list and `may_file: 0`: one of its `read_files`, `repo:path#Heading`, whose Markdown table lists screens (columns `Screen`, `Verdict (audit)`, `Pictures`); the prompt's `## Acceptance` says what each screen is held to ([below](#the-design-judges-table)) |
| `scan` | `kind: security` only, and needed there: `nightly` (repositories with their history, images, charts, GitHub's settings) or `weekly` (our own endpoints) ([security-ghost.md](security-ghost.md)). |
| `turns` | Optional: a mapping of 2 to 8 names, each to a list of at most 5 files in `read_files`' form (`[]` for none). Each run covers one turn, chosen by code from the date, reads that turn's files beside `read_files`, and gets only its own `## Turn: <name>` section of the prompt ([below](#turns)). For a digest or a retro; never with `rota` or `hourly`. |

`when` may also be `hourly :MM`, every hour from that minute, for a doctor only. `tools` may also list `lab-read`, for a doctor only: the lab's numbers, which the schedule's `observe` job gets from the account broker (`POST /v1/observe`) with its identity token.

## Which model

A job runs on one of three paths, and the prepare job decides which:

- **`frontier`**: Claude Code, on one of the subscription's accounts, with file tools over the snapshot and, for `web`, WebSearch and WebFetch. The model is business.yml's `schedule_model` when that names a Claude model, else the subscription's default. The Claude model is `schedule_model` when it names a Claude model, otherwise `agent_model` (the model the business chose for its ghosts' work), otherwise the subscription's default; a name the CLI would refuse (`local`, a lab model) is never passed on.
- **`local`**: the lab's own model (`schedule_local.model` in business.yml) through the model gateway (`review.gateway_url`). It has no file tools, so the snapshot's files go into the prompt, each under a `## File: <name>` heading, smallest first, within about 600,000 characters (what does not fit is cut, and the prompt says so). A `web` job gets two tools the job answers itself: `web_search`, through the lab's search service (`schedule_local.search_url`, a SearXNG JSON API), and `fetch_page`, one public `http(s)` page as text (never a private or cluster address, at most 24 calls a run). The answer then goes through the same steps as Claude's: the same checks of tickets and citations, the same file job.

- **`gateway`**: the gateway's stronger model (`schedule_local.gateway_model`; Bromigos: `gpt-6.2-sol`, covered by the subscription, uncapped) on the `local` path above: the same gateway, the same key, the files in the prompt. When it cannot answer (the gateway's error, an unknown model, no connection; not a run that ran out of time), the lab's own model (`schedule_local.model`) writes the run instead, in what time is left, and the digest's first line says so: "*Written by the lab's model (hive): gpt-6.2-sol could not answer (…).*". It never waits and never fails for that. For a job whose answer should come from the gateway's stronger model; no Bromigos job names it today (Mission Control, the founders' brief and the roadmap planner run `frontier`, Claude).

**No Claude account for the lab's models.** A `local` or `gateway` job's ticket carries only the gateway key (the account broker uses no account for it), so the planner gives it any account's environment, in turn, benched or not: a usage limit on every Claude account never holds back a job that does not use one. A `frontier` job never waits for an account either: when none has room it runs on the gateway's model ([Claude, in order](#claude-in-order)). Only a business with no gateway (`accounts.source: github-secrets`) still has its Claude jobs wait for a free account.

Which one: the job's own `model:` if it has one; else `local` when `schedule_model` is `local` (and, for a `web` job, there is a `search_url`); else `frontier`. A job that names `model: local` without the settings it needs does not load. Only `local` needs `accounts.source: broker`.

**A missing proposals block is asked for once.** On 2026-11-30 the lab's model twice wrote its proposals as "Suggestion:" lines, with no JSON block, so nothing was filed. On the local path, a job that may file whose answer has no proposals block is asked once more, with no tools, for exactly that block. The follow-up lists the answer's own "Suggestion:" lines and asks for one item per suggestion, with the shape's keys spelled out; it may answer NONE only when it suggested nothing. The reply is added after the answer, and the file job checks it like any block.

**Structuring a local job's proposals (optional).** A job with `structure_proposals: true` may still end up with no proposals block after its one follow-up, even though its digest has "Suggestion:" lines. In that case the model job makes one more call, to business.yml's `schedule_local.structure_model` (Bromigos: `gpt-6.2-sol`), through the same gateway and with the same key: the `bromigos-agents` gateway key lists that model (the lab's SERVICES.md, "The agents' key").

That call:
- has no tools and no web;
- gets only the job's own digest (at most 16000 characters) and the ticket shape, and nothing else of the run;
- must take every address, file and number from the digest itself.

Its block is capped at the job's `may_file`, then checked by the file job like any block. The digest's notes say "the proposals block was structured by the frontier model …". The run log says what happened, never the content.

It is off in the engine: a job without the key, or a business without `structure_model`, never makes the call. Bromigos sets it for docs-keeper and project-keeper. The lab's model still does all the reading and writes the digest; the frontier call only reformats suggestions the digest already makes.

**The local path's credential.** The model job still holds no GitHub credential, and now no Claude token either. The prepare job's output `purpose` is `schedule-local` instead of `schedule`; the ticket job sends that one word, and the account broker, which lists `schedule-local` for `schedule.yml` like any purpose, redeems such a ticket to the business's **model-gateway key** (`gateway_key` beside the account files) under its own name, never a Claude token ([security.md](security.md#the-account-broker)). The token step masks it and hands it to the model step as `SCHEDULE_GATEWAY_KEY`. The lane's network already lets its pods reach the gateway and the search service, and nothing else in the lab.

Here (the owner's direction, 2026-11-30): the two Claude accounts do the scheduled work that needs judgement or sits close to development, and the lab's model does what is mechanical.

- **On Claude (`model: frontier`), 20 jobs.**
  - What the owner reads: mission-control, founders-brief, agent-summary, weekly-recap, retro.
  - Close to development: ci-doctor, ci-doctor-public, ui-review, ui-scout, docs-keeper, tool-coverage, competitor-watch, visual-watch, model-watch, os-scout, roadmap-planner, stale-triage, project-keeper, site-keeper, world-keeper.
- **On the lab's model (`schedule_model: local`), 5 jobs:** shift-doctor, media-doctor, rice-watch, model-watch-daily, media-keeper. Their checks are code; the model only writes the opening, a tally or a release check.
- **The security ghost (`model: local`), 2 jobs:** security-nightly, security-weekly. Code decides where each finding goes; the model only triages ([security-ghost.md](security-ghost.md)).

The job catalog shows each job's model and tier, and which model wrote each run.

## Claude, in order

The Claude accounts are shared between the ghosts' coding and the scheduled jobs, and coding comes first. This is an **ordering rule, not a cap**: nothing waits, and nothing is turned away. The numbers are settings in policy.yml (`schedule_claude`) that the owner can change like any other.

0. **Off the coding accounts by default** (business.yml `writers.schedules_on_claude: false`, Bromigos since 2026-12-02). A `model: frontier` job then runs on the gateway's model (the ChatGPT plan), with the fallback code `writing_first`, and the rest of this order does not apply. Its digest's first line says so: "*Written by gpt-6.2-sol through the gateway, not Claude: the Claude accounts are kept for the ghosts' writing …*". With `true`, the order below.
1. **Coding and review take an account first.** Each tick handles pull requests and new work before the schedules. When a ghost's run finds no account free, every scheduled job of that tick leaves Claude to it (`coding_waits`).
2. **Only a fresh reading counts.** The ledger sees only the fleet's own runs. On 2026-11-30, account 1 went from 83% to 100% of its week between two of them, with nothing in the ledger. So a reading older than `max_age_hours` (6), or no reading at all, means no room, and the plan says so: "account 1: last reading 9 hours old: treated as no room". Every Claude run, coding and scheduled alike, records every window it left: the week, and the five-hour window that coding fills. A limit benches the account until the reset that limit names.
3. **The five-hour window counts too.** One more run must leave it at or under `five_hour_ceiling_pct` (90), counting `five_hour_cost_tenths` (5.0%) a run.
4. **A scheduled job takes Claude only where one more run leaves coding clear.** For each account, the planner projects its share of the week at its reset: the share used now (its latest usage line), plus its pace over the last `pace_hours` (24) times the hours left until the reset, plus one run (`run_cost_tenths`, 20 = 2.0% of a week: what two Claude runs used on 2026-11-30, provisional until the model trial measures it cleanly), plus any runs this tick already put on it. An account whose projection stays at or under `ceiling_pct` (90) has room. A benched account has none.
5. **The load spreads.** Of the accounts with room, the one with the most takes the run; accounts within 10 points of it take turns, so two jobs in one tick go one to each.
6. **Otherwise it runs at once on the gateway's model** (`schedule_local.gateway_model`, `no_room`). If that cannot answer, it runs on the gateway's fallbacks (`schedule_local.gateway_fallback_models`, Bromigos: the owner's Copilot plan's `copilot-claude-sonnet-5.5`, [copilot.md](copilot.md)), and on the lab's model only if none of those can either. A fallback the run's first request would not fit is skipped (its context counts as 128,000 tokens), and with `copilot.on: false` the Copilot one is skipped too. Its digest's first line says which model wrote it and why: "*Written by gpt-6.2-sol through the gateway, not Claude: one more run on either Claude account would have pushed coding into a bench before its week resets.*"
7. **Nothing new costs nothing.** `skip_unchanged` holds as before: a run whose inputs have not moved runs no model at all, Claude or not.

How it travels:
- The planner passes its decision as the run's input `fallback` (`coding_waits` or `no_room`; empty when the job takes Claude). The start line binds it like every input.
- The prepare job then asks for the gateway's key (`schedule-local`) instead of a Claude token.
- Every digest carries `<!-- agent-schedule-wrote by=claude|gateway|local -->`. The status feed reads it into `schedules[].last_wrote`, and the job catalog into `last_run.wrote`. The session store's `/v1/stats` shows, per job, which model wrote each run of the last week and the shares.
- The planner also splits each account's week between scheduled jobs and coding. It puts each usage line's rise to the run that wrote it, which is an estimate when runs overlap. The split is in `accounts[].scheduled` and `accounts[].coding` in the feed, and `scheduled_pct` and `coding_pct` in the store's accounts block.

**Citations on Claude.** A `web` job's citations are checked against the pages the run itself fetched. On the lab's model and the gateway, this engine answers the fetches, so it has the pages. On Claude, the pages are read from the CLI's own output: the address of every WebFetch call. So `citations: true` holds on every model.

## Our own load first in line

On 2026-11-30, eight model trials were started within 12 seconds. Six ran at once and held every lane pod, and the lab's main model went from nothing waiting to 62 requests waiting. Each token took 4 seconds instead of 0.23 for every caller in the lab, the ghosts and the lead included, for about twenty minutes. The engine now orders its own load. It is **ordering, not a cap** on the model: a run past these numbers waits for a later tick, within its window, and nothing is turned away. Both numbers are settings in policy.yml (`schedule_order`).

- **One after another on the lab's model.** Scheduled runs on the lab's model (`local`), with every model trial in progress, run at most `local_at_once` (2) at a time. The planner counts the ones in progress and the ones it starts in this tick. A due run past the number waits, and its status line says why.
- **The ghosts' work and the tick go first.** Scheduled runs of any model, trials included, hold at most `at_once` (3) lane pods at once. The lane has six, so a ghost's run and the tick always find one.
- **Starts spread out.** At most `starts_per_tick` (2) new scheduled runs a tick. Jobs that share a start minute go out ten minutes apart, tick by tick, within their windows, so a burst cannot land at once.
- **Hand starts and trials keep the same order.** The planner does not start them, so their prepare job checks the same numbers against the runs in progress (`schedule.py` `load_held`). Past them it does not start, and says why.
- **Trials one at a time.** Every trial shares one concurrency group (`schedule-trial`), so two never run at once. GitHub keeps one waiting run per group: a trial started while another waits replaces the waiting one. Start them one at a time, each after the last has finished, and not in the lab's busy hours.

## The run's folder

The model starts in its own folder, which holds only its snapshot: the prepare job's archive, unpacked into a fresh, empty folder after its hash matched (the workflow removes any earlier one first and everything at the end, on a runner that is thrown away after the job), plus what the model job itself writes there before the model starts (`_feeds.json`, the tracker's or the call's files). Three guards (`agentlib/rundir.py`):

- **No model beside a secret's file.** Before any model starts, on every route (Claude, the gateway, the lab's model, a trial), the folder is checked: a file or folder shaped like a secret's (the broker's list, the same as `broker/secretpaths.py`: `.env*`, `.npmrc`, keys, credentials and the rest), a symbolic link or a special file fails the run with their names, and no model is asked.
- **Nothing outside it is readable.** A Claude run gets a settings file that denies reading every entry beside its folder and beside each folder above it, by name, and the runner's own registration files (`.runner`, `.credentials`, `.credentials_rsaparams`, the runner's `.env` and the rest) by name, whatever the CLI's own rule on reads outside its working directory is. The lab's and the gateway's models read files only through the job's own `read_file`, inside the folder.
- **Its listing is on the record.** The files in the folder, as the system listed them just before the model started, go in the run's record (`run.json` `listing`). When the digest says something about the run's own files (a line under "Odd:", or one that speaks of the data folder, the snapshot, the working directory, a file not opened or one it could not reach) and names files in backticks, the file job puts the system's listing under the model's first line, and says which of the named files were not in it. On 2026-12-02 the Ideas scout wrote that its data folder held `.env`, `.env.production` and `.npmrc` next to `_feeds.json`; none was there, and now the digest would say so beside it.

## Lab only

The owner asked for guides and posts written purely by our self-hosted models (the related change). A job that says `lab_only: true` (with `model: local`) never calls another model:

- **Too long for the lab's model fails the run.** Counted before anything is sent, a first request that does not fit the lab model's context ends the run with one line, "lab-only job: its input is about N tokens against its context of M for the lab's model (hive); a `lab_only` job never goes to the gateway's model, so nothing more was sent". The same applies when the lab model refuses it for length after all. The run fails and its digest and card say why, as any failed run's do.
- **No other model's hand in it.** No gateway fall-back, no vision model (so no `renders`, `judge` or `option_sets`), and no structure or rewrite model on its proposals: what it files is the lab model's own text. A job that asks for no proposals block when it writes none files nothing.
- `guide-writer` and `blog-writer` say it.

## What fits the model

On 2026-11-30 every run on the lab's model sent about 208,000 tokens. The engine pasted the run's whole data folder into one prompt, up to 600,000 characters, and our JSON is about 2.9 characters a token. The lab's model (`hive`) is Qwen3.8 with a 1M context, but it falls back to Qwen3.5-9B (262,144 tokens) whenever Qwen is down or cooled down. Then those prompts are refused (`ContextWindowExceededError`), and while Qwen is up they fill its cache.

Now a run counts before it sends. The numbers are in business.yml `schedule_local`:
- `context_tokens`: the lab model's context, the smallest of its deployments;
- `gateway_context_tokens`: the gateway's model's;
- `chars_per_token_tenths`: how many characters a token of our files is;
- `pack_tokens`: how much of the files goes into the first message.

The rules:
- **The files are paged, not pasted.** `pack_tokens` (60,000) bounds the whole first request: the instructions, the system prompt and the tools' definitions come off it first, and the small files fill what is left, whole. Every file that did not fit is listed with its size and its first characters, and the model reads it with `read_file` (name, start), 20,000 characters at a time. Measured on two of 2026-11-30's real inputs: stale-triage's first request went from 608,322 characters (about 210k tokens) to 155,404 (about 54k); tool-coverage's from 610,277 to 147,811 (about 51k).
- **Nothing longer than the context is sent.** Every request is counted, on the safe side (2.5 characters a token), before it goes:
  - A first request that cannot fit the lab model goes to the gateway's model (`schedule_local.gateway_model`), never to the lab model to be refused. The digest's first line says so: "*Written by gpt-6.2-sol through the gateway, not the lab's model (hive): its input is longer than the lab model's context (262144 tokens).*"
  - A refusal for length from the gateway, if its tokenizer counts more than ours, sends the run to the gateway's model once.
  - When the gateway's model cannot answer and the run cannot fit the lab model either, it fails and says why. Nothing more is sent.
- **Conversations stop at the limit.** A page or a file slice that would push a conversation past the context is cut. Once nothing more fits, the model's further tool calls are answered "Not read: … write your answer now" and it writes from what it has. The tools stay offered even then: on the lab's model, a request that offers none makes it write a tool call that the server parses away, and the answer comes back empty (null content, `finish_reason` stop, tokens spent; 6 of 8 measured on 2026-12-01, none with the tools kept).
- **Reads are counted, and an under-read is said.** A run may make 24 tool calls in all, web and `read_file` together; past that every call is answered "No more tool calls in this run". The model job records, per paged file, how many `read_file` calls it made and how many of the file's characters reached the model (`run.json` `reads`: names and counts only; the log's `Read:` lines). When the model began paging a file and stopped before its end, the digest's script-written top line says so, below the model line: "**This run did not read all of its files:** read 200,000 of 297,677 characters of `_control.json`. Nothing in this digest comes from the parts it did not read." The same rule as the admin reads: the model can't under-read silently. A paged file it never opened is in the record, not in that line: a brief may need only some of its files. (Measured on one company's funnel-doctor, 2026-12-02: it paged `_control.json` to character 200,000 of 297,677 and stopped, and only its own words said so.)
- **Told to answer when the reading is over** (2 Dec 2026: the Dossier job oh-my-openagent read its 24 calls' worth of a 390,000-character tracker and went on calling tools, each refused, until its 60 turns ran out). Once the 24 calls are used, the conversation is full, or two turns before the last, the model gets one turn of its own: "Stop reading: no more files or tools in this run. Write your final answer now …" (`localmodel.FORCE_ANSWER`). The tools stay offered, as above. A model that still calls tools fails as before.
- **A page job reads only the tickets it names.** A job that keeps a page (`page: true`) with `tracker-read` gets `_tracker.json` cut to the items its own text names by key (`ACME-740`), with no documents and no catalogs (`trackerread.narrowed`). `named` in the file and a line in `index.md` say which are open and which are not among the open items: "finished or closed" when the snapshot listed every open item, else "not among the items listed". A page job that names no ticket gets the whole snapshot, and a test holds every page job that reads the tracker to naming its tickets.
- **An empty answer is asked once more.** The run sends one more turn, "Your last reply was empty. Write your final answer now …", and fails only if that is empty too ("the model gave no answer …, also after one re-ask").
- **A cancelled run drops its call.** GitHub sends SIGINT and then SIGTERM. The model step stops at once, says so in its log, and its connection to the gateway closes; nothing more is sent. The engine can't ask the gateway to stop a request it already sent: an OpenAI-compatible API has no cancel call, so closing the connection is the only signal. Whether that stops the work upstream is the gateway's part. vLLM aborts a request whose client went away, so the work stops if LiteLLM passes the disconnect on.

## A model trial

Which model a job should run on is a question for evidence, not opinion. A trial runs one job's real input through each model it names, judged blind, and files nothing. A person in `allowed_actors` starts it by hand:

```sh
gh workflow run schedule.yml -f schedule=ci-doctor -f runner=<lane> -f account=<n> -f timeout_minutes=120 -f trial=local,gateway,frontier
```

- **The same input for each.** The run's prepare and observe jobs are the job's own: the same snapshot and prompt a real run would read, taken once.
- **Each model once.** The model job runs the prompt on each model in turn (`local` is `schedule_local.model`, `gateway` is `schedule_local.gateway_model`, `frontier` is Claude on the account given) with no skip, whatever the inputs' fingerprint, and no fall-back. It needs both a Claude token and the gateway's key, so in a trial the ticket job asks for a second ticket (`schedule-local`) and the model job exchanges both ([security.md](security.md#what-each-job-can-reach)).
- **Judged blind, twice.** The answers are labelled A, B, C in an order nobody chooses, with every model's and maker's name masked. Two judges of different families, the gateway's model and the lab's, each score every answer from 1 to 5 against the job's rubric (`scripts/agentlib/trial.py` `RUBRICS`, written before any answer was read): did it find the real problem, is it correct and worth filing, did it invent anything, would a person act on it as written. They may open the files the job read.
- **Code tallies.** `trial.json` has each model's time, turns and the usage its CLI or the gateway reported, the key, both judges' scores and their means, every criterion where the judges are two or more apart, and how much higher each judge scored its own family's answer than the other judge did.
- **Nothing is filed.** No digest, no ticket, no mark on the job's digest. The only line written is the Claude account's usage, as every run on an account leaves. The answers and `trial.json` stay in the model job's artifact for a day. The run is named `schedule <id> (trial)` and waits in its own concurrency group, so the planner, the feed and the shift doctor never take it for one of the job's runs.

A trial decides nothing. A person reads the tally and the answers and decides which model the job runs on; for a brief the owner reads, the owner's pick of the blinded answers outweighs any score.

## Feeds

A job's `feeds` are read by the model job before the model starts (`agentlib/feeds.py`), into `_feeds.json` in its working directory: per feed, the address that answered (or, for each address tried, why not) and up to 25 items: title, link, author, date, text (cleaned, cut), image addresses, and `image_only` for a post with no words of its own (the prompt tells the model to write "image not read" for those, never to describe them). Public `https` addresses only, no login, two seconds between requests, each address once per run.

A subreddit (`https://www.reddit.com/r/<name>/top/?t=week`) is tried in this order:
1. Reddit's official API as the business's own app, when the account broker holds one (below);
2. its RSS listing;
3. its JSON listing;
4. old.reddit's RSS.

Reddit refuses many automated clients: from the lane on 2026-11-29 the three public forms answered 404, 403 and "not a feed". The run records which form worked.

Other sources, besides a feed address:

| Source | What is read |
|---|---|
| `https://<instance>/c/<community>` | A Lemmy community: its RSS of the week's top posts, then its public API (`/api/v3/post/list`). |
| `github-topics:<topic>,...` | GitHub's public search for repositories with each topic pushed in the last 7 days, the 12 most starred overall, each with the opening of its README. A setup's README names its tools, which is better data than a screenshot. Up to 6 topics. |
| `search:<query>` | The lab's own search engine (business.yml `schedule_local.search_url`; the schedule names only the query), this week's results: titles, links and snippets. `search:site:reddit.com/r/unixporn` reads Reddit's week through the engine's index. |

A commit feed (`https://github.com/<owner>/<repo>/commits/<branch>.atom`) is a plain Atom feed. For an awesome list, it shows what was added this week.

Every item carries the desktop tools and colour palettes its words name (`tools`, `palettes`). They are matched against a fixed list in `agentlib/feeds.py`; names that are also ordinary words (foot, river, fish, ...) count only from a README or a post's own text, never from a title or a snippet. `_feeds.json`'s `counts` holds the totals over all items, computed in code, so a scout reports counts it didn't make up. The feeds' items are other people's text: data for the model, and sources its citations may name.

**Reddit's API (optional).** When the business's accounts entry holds a Reddit app, a schedule's ticket also carries it (`feeds.reddit`, for the purposes `schedule` and `schedule-local` only, never a work or review run). The account step masks both values and writes them to a file (mode 600). The run step reads that file and removes it before any model starts, and passes the values to the feed reader, which uses them only for Reddit's app-only token and listings. No model, and no tool a model runs, can read them. They are never written into `_feeds.json`.

To create the app (about two minutes, the owner):
1. Signed in to Reddit as the account the app should belong to, open https://www.reddit.com/prefs/apps and choose "create another app...".
2. Name: `bromigos-scout`. Type: **script**. Redirect URI: `http://localhost:8080` (it isn't used). Choose "create app".
3. The client id is the string under "personal use script"; the client secret is next to "secret".
4. Into the business's accounts entry in the secret store (`accounts` in `data/vault-paths.json`), as the fields `reddit_client_id` and `reddit_client_secret`, with neither value on a command line or in the shell history, keeping the entry's other fields: this business's commands are in [lab-secrets.md](lab-secrets.md#reddits-app). The broker sees them as `/accounts/bromigos/reddit_client_id` and `reddit_client_secret` within ESO's refresh, and serves them from the next schedule ticket. No restart.

Reddit's API terms allow this read-only use. Their free tier allows 100 requests a minute, and a run makes 3. Without the app, the job runs on the other sources.

## Citations on the web

A `citations` job that reads the web runs on the lab's model (`model: local`), whose two web tools this engine answers itself. The model job records every page `fetch_page` opened, every result `web_search` returned and every feed item, and hands the list over as `sources.json`; the file job checks the digest's `[src: ...]` lines against it (and against the prepare job's archive, which holds any `read_files`). A cited address the run never read is marked "Unverified:". Claude's own web tools leave no such record, so a citing web job on the frontier does not load. The model has no way to write that file on either path: it is the job's code that writes it.

## Turns

A job that covers one subject a run, in a fixed order, so each gets regular attention without one long run (the UI scout and review take one BRODEC surface a run). In the front matter:

```
turns:
  brodec.ai: ["brodec:brodec.ai/DESIGN.md"]
  phone: ["brodec:DESIGN.md#App navigation"]
  watch: []
```

- **Which turn.** Code decides, from the date and the slot alone (`schedules.turn_of`): the number of the job's run slots from 2026-01-05 up to this one (run days times its times a day, plus this slot's place), counted from 0, modulo the number of turns. Two jobs with the same days, the same number of times a day and the same turns cover the same subject in the same slot, so a morning web job and an afternoon job that reads private files can split one subject between them. A run that is missed (the system was off, or both tries failed) skips its turn until the next round; the round goes on in order.
- **Its files.** The prepare job reads the turn's files with `read_files`' rules (a job that reads the web gets public repositories' files only; a file that cannot be read is said in the prompt, never fatal) and puts them beside the snapshot under the same names, so citations name them the same way.
- **Its brief.** A section of the prompt headed exactly `## Turn: <name>` is kept only on that turn's runs: it runs to the next level-2 heading, and every other part of the prompt is kept on every run. A `## Turn:` heading that names no turn does not load. The prepare job adds a note naming this run's turn, its place in the round, the turns that come next, and its files.

## Renders

A job's `renders` name assets of our repositories' media manifests (`media.toml`, [media-keeper.md](media-keeper.md)) by id glob. The prepare job reads each manifest at the default branch, takes the first picture (PNG, JPEG or WebP) of each matching asset, at most 6 in all (or the job's `renders_max`, up to 40) and 3 MB each, checked by its own header, into `renders/` beside the snapshot, and lists them in `_renders.json`: id, repository, path, the picture's address (citable), what the manifest says it shows, its size, and `sees` and `issues`, empty.

**Eyes for a text-only model.** The lab's model reads no pictures. So before it starts, the model job asks the vision model (business.yml `review.vision_model`, through the gateway with the job's own key, [media.md](media.md#the-design-judge)) what is on each screen and where it breaks a standing design rule, and writes that into `_renders.json` (`sees`, `issues`, `model`). When it could not look (no key, the key does not list the model, the gateway refused), `note` says why and the model has the captions only. It sees at most 6 pictures a request: a job with more (`renders_max`) is looked at in batches of 6, and `note` names a batch it could not look at. A job's `renders_focus` adds one thing to say about each picture, inside the same description, which may then run to 200 words instead of 120. It describes; it decides nothing. A job on the frontier path gets the pictures in its working directory and opens them with its own file tools.

**Screenshots of other products' pages** are not taken: the web lane has no browser (its web is `fetch_page`, a page's text), and a job that reads private files never reads the web. The UI review therefore sees our own renders, and the UI scout reads the reference products in words.

## The design judge's table

A job with `judge` asks the design judge ([media.md](media.md#the-design-judge): the same rubric, model and code-decided verdict as a review) once per row of a table of screens, so a screen audit written by a person is checked by the strongest vision model before its tickets are filed. The first is `desktop-audit-judge`, over BRODEC's desktop audit (brodec docs/DESKTOP_AUDIT.md, "Every screen").

- **Its pictures.** The prepare job fetches every render its `renders` names, up to 40 for a `judge` job (6 for any other). A row's `Pictures` cell names its assets by the end of their id (`board` is `desktop-board`, the shortest id that ends so); at most 6 a row.
- **Its verdicts.** The model job, on the job's own gateway key, asks the judge for each row (4 at a time), with that row's pictures as the after and the `## Acceptance` statements, the audit's verdict given as context only. Whether the two agree is decided by code (agentlib/judgetable.py): an audit verdict of exactly "Keep" agrees with a pass, any other (a change of some kind) with a fail; a row the judge could not judge agrees with nothing, with the reason. No model decides it.
- **Its record.** The digest opens with the table written by code: each screen, the audit's verdict, the judge's, whether they agree and the judge's summary, then the screens both say to change (file their tickets), the ones they disagree on (for the lead) and the ones not judged, and the judge's points per screen. The run's `run.json` carries `judged` (each screen's two verdicts and whether they agree). The lab's model only writes a short note under it, and the job files nothing: a person files the agreed tickets from the table.
- **Never by the clock.** `enabled: false`; a person in `allowed_actors` starts it by hand (`gh workflow run schedule.yml -f schedule=desktop-audit-judge -f runner=<lane> -f account=1 -f timeout_minutes=60`).

## The design pick

The owner, 2026-12-02: design choices come from the design judge, never from him. `design-pick` is that judge in the ghost system. Every option set is picked once, oldest first, and nobody asks the owner.

- **An option set** is a folder `design/options/<date>-<subject>/` in this repository: a `brief.md` and the pictures. The brief says what is decided, the ticket, what each option is, and the owner's recorded directions under "Owner directions". The pictures are PNG, JPEG or WebP, at most 3 MB each, each named for its option (`a-dark.webp`, `nav-b-light.webp`; the first one-letter part of the name is the option). A film goes in as a sheet of its frames, since the vision model sees stills. Open a pull request labelled `design-options`; its merge starts the job within ten minutes.
- **Which set** (agentlib/optionsets.py): the prepare job lists the folder at the default branch and reads the markers in the job's own digests. It takes the oldest set by name that none has picked, writes its brief beside the snapshot as `_option-set--brief.md`, its pictures into `renders/` with `_renders.json` (at most `renders_max`), and `_option-set.json` naming the set. With no set waiting, the run says so in one line, and `skip_unchanged` keeps later runs free.
- **Eyes**: the vision model (`review.vision_model`, the ChatGPT plan) describes every picture six at a time, with the job's `renders_focus`: how each fits DRIFTGLASS and the HOLO look, how usable it looks, and what to change.
- **The judge** (`model: gateway`, the same plan, of another family than the Claude that usually drew the options) scores each option on our look, clarity, usability, fit to the brief and the owner's directions, and craft. It picks one, with reasons and up to six changes. Its pick stands unless it conflicts with a recorded owner direction. Research on other products comes from the web jobs' cited digests (`digests_from: [ui-scout]`, `control_digests`), since a job that reads our private design docs never reads the web itself.
- **The marker**: the file job reads `_option-set.json` from the prepare job's archive, opened only after its hash matched, and writes `<!-- agent-design-pick set=<id> -->` under the digest. The model's text can't write one. The next run takes the next set.
- **Where the pick goes**: the digest, and its line in the company's #jobs channel (the TL;DR, [sessions.md](sessions.md#the-jobs-channel)). Posting the pick to the set's ticket and to a design channel is not built yet.

## The UI scout and the UI review

The owner, 2026-11-30: brodec.ai should be part of our scheduled research and design work, "constantly updating and doing research on other UIs and seeing how we could update the website and the app and different systems. desktop and mobile" (goal O12). brodec.ai is the public home of the ghost features; bromigos.org links to it.

Two jobs, one surface a run, five [turns](#turns) on Mondays, Wednesdays and Fridays: brodec.ai, the phone app, the desktop app, the watch app, and the ghosts' screens (the Command Center, the work view and a ticket's page, on phone, desktop and bromigOS's Lab board). Three runs a week cover every surface every 12 days or so, within the two weeks the goal asks for. A run costs nothing but lab time (both run on the lab's model), so the cadence is set by usefulness: daily would outrun what the review can file and what the ghosts can build, and weekly would leave a surface five weeks between looks.

- **`ui-scout`** (07:10) reads the web: the reference products' own sites, docs, changelogs and design blogs, and their latest changelog entries as [feeds](#feeds). Its brief names, per surface, our screens and the products to study (messengers such as Signal, Element, Discord and Telegram; Discord's settings and Steam's friends list; Claude Duet's tasks and chat; Linear, GitHub's coding agent, Cursor's background agents, Devin and Vercel for the ghosts' screens; desktop assistants and launchers; Wear OS apps with one central action and Google's Wear OS guidance; product sites with interactive demos). It writes up to 6 ideas, each tied to one of our screens and cited, and one recommendation. It files nothing: a job that reads the web never reads a private file, so it cannot see our design docs. For the phone turn it restates the app's screens from brodec's design doc (`mirrors`: the shift doctor files a ticket when that section changes).
- **`ui-review`** (11:10) reads no web: the scout's digest of the morning, whole (`digests_from`), that surface's design docs and BRODEC's render list (`media.toml`: each render's caption and source files) through its turn's files, our current renders of that surface as pictures, which the vision model looks at first ([renders](#renders)), the Ghost UI kit, the tracker and GitHub. For each idea it checks, in order, that the design doc doesn't already describe it, that no open item, issue or pull request covers it, that nothing merged in 14 days did it, and that no earlier review proposed it. It files at most 2 items: a small change to one screen (`feature`, or `fix` when a screen breaks a standing rule; a `fix` with exact paths taken from the render list may start by itself, within `schedule_filed`'s caps), or, for anything bigger, one `design` item asking for three genuinely different options. Items carry no assignee: they go to the coordinator, never to the owner's Needs you.

**Images.** The lab's model reads text only. The scout describes other products only from their own words (`fetch_page` returns a page's text, and the lane has no browser to take screenshots) and marks an idea that depends on looks "(seen in words only)". The review sees our own current renders through the vision model's words ([renders](#renders)). Every screen ticket asks the worker for before and after renders, drawn headlessly on sample data, and the design judge scores them in the review of the change ([media.md](media.md#the-design-judge)); the founders don't review screens.

**The rules every ticket is held to.** Icons over words; a hover hint on everything hoverable; a plain path first with full depth behind it; clusters that expand by zooming in, never by fanning out; real data or clearly labelled sample data; the newest platform features over backward compatibility; actions in our own screens, not on GitHub or in the tracker; friendly task cards plus chat for the ghosts' work; another product's structure, never its look. And the public rules, since an item for bromigOS lands in a public repository: no lab host or machine names, private addresses, secret-store paths or personal names, never the desktop project bromigOS derives from.

## The guide and blog writers

bromigos.org publishes guides and a blog (its docs/ARTICLES.md: one Markdown file per article under `content/`, frontmatter with the sources, a build that refuses a bad one). The owner, 2 Dec 2026: written by scheduled jobs "with the home lab with purely our self-hosted models". Two jobs plan them, `guide-writer` (a how-to from what shipped) and `blog-writer` (what's new: releases, merged features, models the lab added, the ideas scout's finds we built, the fleet behind the scenes).

They take the path every site change takes, not one of their own:

1. **Plan, on the lab's model.** `model: local`, `tools: [github-read]` only, never the web (the blog writer reads the week's `model-watch` and `ideas-scout` digests through `digests_from`). Each run checks the site's published articles (`doc_files` of bromigos.org lists `content/**/*.md`) and its open pull requests, and both jobs' earlier digests (`control_digests`), picks one topic not covered, and writes the plan: title, summary, tags, the outline with every fact cited (`citations: true`), and the public sources the article will list. No `structure_proposals`: that call goes to the gateway's frontier model.
2. **One ticket, started on the lab's model by itself.** At most one item a run, in the shared ticket shape, kind `content`, repository `bromigos.org`, the exact path of the new file (`content/guides/<slug>.md` or `content/blog/<slug>.md`). Both jobs say `writer: lab` (decision 20261202-232216: the owner asked for the content "purely on our self-hosted models"), so no person's `model:lab` label is needed. The path end to end:
   - **The file job** sends a `content` item of a `writer: lab` job to the ghost tickets' intake (`schedule.startable`), not to the tracker: one request line in the `Reviews` ledger, keyed `ghost/<run>/schedule/1` ([Starting a schedule's tickets](#starting-a-schedules-tickets)).
   - **The tick's intake** (planner `handle_ghost_tickets`, `ghost_start_decision`) lets kind `content` start beside `start_alone.kinds` only when `lab_content` holds: the line's run is a `schedule.yml` run of a job whose file says `writer: lab` now (`lab_writer_job`, from the run GitHub names, never the ticket's words), the repository is public or in `public_guard.sites`, and every path is an exact file. Every other line still holds: `schedule_filed` in `start_alone.provenance`, its caps (`schedule_filed.starts_per_day`, `per_origin`, `per_day`) and `limits` (`open_at_once`, `per_repo_at_once`), checks on the default branch, `LEAD_AUTOSTART`, the size, the paths not asked about, and the private terms on its text (in a public site's private repository too). It files the issue in bromigos.org with the public-safe body, writes its `start` line in the `Ghost tickets` ledger, then puts the start label on (rule `start_alone.content`). Anything that does not start is a proposal for the tracker, as before.
   - **The start** (planner `writer_for`, `schedule_lab_writer`): an issue the bot opened whose `Ghost tickets` start line counts (written by a tick run), from a scheduled job, of kind `content`, for such a job, is written by the lab's model through OpenCode ([how-it-works.md](how-it-works.md), "The lab's own model"), and its reason says which job asked. A `model:` label on it (a person's, or a hand-off's) chooses instead. Without `work_local` in business.yml it waits, as a labelled ticket does.
   - **The work run** is held to the files the ticket names and its size by its `Ghost tickets` line (work.py `lead_scope_of`), as every ghost-filed ticket is.

   The caps hold by the calendar too: one item a run, three runs a week each, so at most 3 guides and 3 posts a week.
3. **The normal review.** The work run's change is held to the private terms as in a public repository (business.yml `public_guard.sites`, [security.md](security.md), "What may reach a public repository"). A lab-written change is gated by a model of another family and waits for a Claude review before it merges. The site's own build refuses an article whose frontmatter, sources or words break its rules (a private repository's address, a network address, a private hostname, a secret path, a ticket id), and the design judge sees it like any page.

What stays lab-only and what doesn't: the plan is the lab model's unless its first request cannot fit the lab model's context, and then the digest's first line names the model that wrote it. The article is the lab model's: the job's own started ticket by `writer: lab`, or a person's `model:lab` label. A `model:claude` or `model:gpt` label, or the same article filed by hand or by another job, gets the writer chosen as for any ticket.

## The site keeper

`site-keeper` (Sundays) makes sure a shipped BRODEC feature the site does not show becomes a ticket by itself (goals O9 and O12). It compares what brodec shipped (the pull requests merged in the last 14 days, its README's "The app today") with what brodec.ai shows, from the site's own feature list, and checks that bromigos.org's ghosts page sends people to brodec.ai. It files at most 2 `docs` items; one with exact paths, small enough, may start by itself. Old pictures are the media doctor's, and docs, manuals and READMEs stay the docs keeper's.

**The feature list** is `brodec.ai/src/content/site-features.json` in the brodec repository, kept by whoever changes a section:

```json
{
  "schema": 1,
  "site": "brodec.ai",
  "sections": [
    {"id": "ghosts-command-center", "page": "/ghosts", "anchor": "command-center", "title": "The Command Center",
     "file": "brodec.ai/src/app/ghosts/page.tsx", "features": ["command-center"], "render": "site-ghosts-command-center"}
  ],
  "features": [
    {"id": "command-center", "name": "The Command Center", "status": "shipped", "shipped_in": ["brodec#430"],
     "surfaces": ["phone", "desktop", "watch", "board"]}
  ],
  "not_shown": [
    {"feature": "machine-jobs", "why": "for lab owners inside the app; not a reason to visit the site"}
  ]
}
```

| Key | Meaning |
| --- | --- |
| `sections[].id`, `page`, `anchor`, `title` | The section: its stable id, the path of its page, its HTML id on that page, its heading. |
| `sections[].file` | The repository path of the file that draws it: what a ticket's `paths` names. |
| `sections[].features` | The ids of the features it shows. |
| `sections[].render` | The media manifest (`media.toml`) asset id of the picture or clip it uses, or `null` when the section draws sample data live. |
| `features[].id`, `name` | The feature: a stable id and the name people know. |
| `features[].status` | `shipped`, `preview` (behind a beta) or `planned`. |
| `features[].shipped_in` | Where it shipped: `brodec#<n>` pull requests, or release tags. |
| `features[].surfaces` | Where it is: `phone`, `desktop`, `watch`, `board`, `site`. |
| `not_shown[]` | Features left off the site on purpose, with why: the keeper never proposes them. |

Without the list (it doesn't exist yet, or it moved), the keeper says so in its first line, works from the home page's file and the README, and proposes adding the list, unless an open pull request already adds it.

## Scene, models and docs jobs

`model-watch` (weekly) and `model-watch-daily` keep the lab's models current (goal O8): open-weight releases that fit the lab, the plans' models, and the serving stack, against what the lab serves (listed in the job's own file, since a job that reads the web never reads a private repository's files; its `mirrors` names the lab's docs/ai-model-stack.md "What runs now", and the shift doctor files a ticket when that section changes). A proposal names the model, what it replaces, the cited numbers, the VRAM fit and a "Licence:" line, and only asks: the job never downloads or loads a model, and a big download on the lab needs the owner's yes.

`os-scout`, `rice-watch` and `tool-coverage` keep bromigOS improving from what the scene ships (goal O7). The two scouts read the web and feeds and count which tools and colour palettes the scene uses; `tool-coverage` (no web, so it may read private files) compares those counts with `data/tool-coverage.md`, the baseline of what bromigOS themes, configures and integrates, and proposes the top gaps. `os-scout` and `tool-coverage` are `no_public`: comparisons that name another distribution stay in this private repository and the tracker. Later jobs (the worlds program, for example) read the scouts' digests through `_control.json` and the baseline file; a person updates the baseline when coverage changes, and `tool-coverage` says when it should.

`docs-keeper` (goal O9) holds the rule that docs, the manual and the website change with every feature: it compares the week's merged pull requests of the products and websites with their docs, and proposes the gaps as `docs` items. With `doc_files` it sees which files each change touched and every doc file there is, so its items name exact paths. A `docs` item with exact paths, small enough, starts by itself, also in a public repository such as bromigOS or vector ([Starting a schedule's tickets](#starting-a-schedules-tickets)). One without exact paths goes to the tracker.

## The goal keeper

`goal-keeper` works toward the company's own goals every day (the owner, 2026-12-02: "each company is autonomous in its own way and has goals"). Every business takes it from the template (`templates/schedules/goal-keeper.md`) with its own `goal_checks`; Bromigos's is `schedules/goal-keeper.md`. It runs on the lab's model, and the model only drafts words: code counts, weighs and decides (`scripts/agentlib/goalkeeper.py`; [goals.md](goals.md#the-goal-keeper)).

- **The numbers** (the prepare job, `_goalchecks.json`): each objective of goals.md whose check `goal_checks` gives a measure is counted from the snapshot and this repository's digests, with its gap to the target (0, met, to 1). A measure is one line:

  | Measure | Counts |
  | --- | --- |
  | `digests <job>[,<job>...] in <N>d at least <T\|all>` | how many of those jobs filed a digest in the last N days (1 to 15) |
  | `merged <repo,...\|any> in <N>d at least <T>` | pull requests merged in those repositories in the last N days (1 to 14) |
  | `green <repo,...\|any> at least <T\|all>` | repositories whose default branch's latest run of every workflow passed (one where nothing ran is left out) |
  | `open <repo,...\|any\|tracker> label <name> at most <T>` | open issues and pull requests, or the tracker's open items, with that label |

  An objective without one shows "no number" in the digest's table and gets nothing filed: write its measure, or the number stays a guess nobody makes.
- **Work in flight** (the model job, from the whole tracker snapshot, and again in the file job from the same snapshot): the open tracker items, issues and pull requests that name the objective: a `goal:O3` label, or "goal O3" or "objective O3" in their words. Every ticket a schedule files with a `goal` says "goal O3" in its details, and every goal keeper ticket says it at the start of its text, so its own work is counted.
- **Today's plan** (`_goalplan.json`): the objective with the biggest gap (fewer in flight first, then the lower id). While fewer than 3 items are in flight for it, up to 3 less that many new tickets, each optionally a narrower part of one of its tracker items (`parent`); with 3 or more, at most one ticket, and only a narrower part of one in flight. Nothing when every counted objective is met. When something is in flight, the model reads only those items of the tracker.
- **The hold** (the file job): a ticket naming another objective, or a parent not in flight, is dropped, the rest capped at the plan's room, each said in the digest's notes. Each kept ticket gets the objective (`goal`), the label `goal:<id>`, and a first sentence written by code: "It serves goal O3 (...). Its check stands at 1 of 4 (merged app in 7d at least 4); this should move that number." The digest opens with code's table: each objective, its number and measure, its gap, what is in flight, and today's decision.
- **Where the tickets go**: every held ticket for a repository this run may file in that ghosts work in goes the ghost tickets' way ([Starting a schedule's tickets](#starting-a-schedules-tickets)), whatever its kind, when policy.yml lists `schedule_filed`: a `start_alone` kind that meets every rule starts; any other is proposed, triage gives it a lane, and once the lead accepts it grooming starts it within `groom.system_per_day` ([lead.md](lead.md#grooming-the-backlog)). One for the control repository, a public repository or without `schedule_filed` is a tracker item for people, as before. The intake's own caps hold (`schedule_filed.per_origin`, `per_day`).

## The world keeper

`world-keeper` runs the worlds program (goal O10): bromigOS's colour themes become painted worlds, one at a time, every asset made on the lab. Each Monday it reads the tracker's Worlds module, bromigOS's pull requests and the playbook in bromigOS's docs/worlds.md, says where each world stands and what is stuck, and proposes the next stage that can start, plus a lab item when a coming stage needs something the lab can't do. It paints nothing and runs no lab job: whoever works a stage's ticket makes its art on the lab. It never adds `ghost-ready` or `agent-ready`; the lead does, or a ghost is assigned the item, under the rules in [lead.md](lead.md).

## A call's wrap-up

A `kind: wrapup` job reads one call's notes and transcript (`meeting-read`) and turns them into a cited wrap-up: what was asked for and not captured anywhere first, then decisions with their limits, action items with owners, automation asks (implied monitors included), open questions, what stays manual, what was only suggested, and what was corrected later in the call. It proposes tracker items for what isn't ticketed, keyed by the call and line, and nothing from it starts. See [meetings.md](meetings.md), "The wrap-up".

## The retro

A `kind: retro` job looks back over the engine's last 14 days. Its prepare job computes the numbers itself (`agentlib/retro.py`), from the Runs and Reviews ledgers here and the agents' pull requests in the snapshot, and puts them in `_retro.json` beside the snapshot:

- tickets started, and starts and hand-overs; the tickets retried 3 times or more;
- stuck work (`stale` lines);
- reviews approved, rejected and failed, and the rejections by reason (a reason's first four words, without paths, numbers or quotes, so the same complaint counts once);
- the agents' pull requests merged and closed without a merge, the merge rate, the median hours from opened to merged;
- reverts (merged pull requests titled `Revert …`) and follow-up tickets (issues with a `from:` label, which ghosts file for what they noticed), each as a rate of the merges;
- the agents' pull requests waiting for review more than 3 days;
- **the size check** ([how-it-works.md](how-it-works.md#the-size-check)), from the Split ledger: the tickets it read before their first start, and of those how many it split, linked as the same outcome as another, or started whole; how many it narrowed after their reviews and how many went to a person; and how the parts ended (from the Ghost tickets ledger, the Runs and Reviews ledgers and the snapshot): merged on the first try (one start, no reviewer sent it back, its pull request merged), merged later, sent back, stuck, still going, or waiting as proposals. That is how to tell whether it works;
- **review rounds per merged change**: the gate's reviews of each change merged in the 14 days before the round rules (3 Dec 2026) and of each merged since, as merged, median, mean and most, from the Runs ledger's merged lines and the Reviews ledger;
- **the gate's citations**, in the 14 days before the citation rule (3 Dec 2026, 12:00 UTC) and since: how many of the gate's verdicts asked for changes and how many the rule turned into approvals, how many commits both the gate and the second reviewer judged and on how many they agreed, and how many of the agents' merged pull requests were reverts;
- **tokens per gate review** (`agentlib/reviewtokens.py`): the input tokens (mean, median, the share from the cache) and output tokens of the gate's reviews in the last 7 days against the 7 before, from the gateway's own usage on each Reviews line (`input=`, `output=`, `cached=`, written from 2026-12-02); and the reviews that were shown only the decision records that apply (`records=` on the line) against those shown every record in force, so routing is measured by what it saved;
- **learned review rules** (`agentlib/reviewrules.py`, `review-rules.yml`): each rule's state and record (given, caught, held) by its heading, with the proposals: promote a candidate (3 catches or more, at most a third as many holds), retire an active rule (3 holds or more, no catch), and new candidates (a heading given 3 times or more and caught at least once that no rule or numbered check covers); each change of state is a reviewed pull request ([how-it-works.md](how-it-works.md#review-rules-learned-from-findings));
- **review findings that earn their place** (`agentlib/findingrecord.py`): for each kind of finding the gate gave in the last 14 days (its heading), how often it was given, how often it **caught** something (the gate's next verdict on the ticket approved it plainly without that finding) and how often it **held** a change for nothing (the next verdict approved it by a rule, `round_rule`, `unchanged_rule` or `read_only`, with the finding still there, or it was a follow-up); a finding held 3 times or more and never caught is proposed for demotion to a note, as a reviewed pull request (the rubric is a gated path);
- **the weekly ticket check** ([ticket-style.md](ticket-style.md)), over the last 7 days, in one short block: the new tickets the ghosts and the scheduled jobs filed (the Ghost tickets ledger, each with its fields from its request line in the Reviews ledger), how many of those filed or refused for style passed the standard as filed (`ticketstyle.check` again, and not rewritten), how many the rewrite pass rewrote, how many were refused for style and the problems that refused them most often; and who decided them ([lead.md](lead.md#triage)): how many were queued, went to the coordinator, the lead accepted and declined (the Triage ledger), and reached the owner.
- **the weekly ticket check** ([ticket-style.md](ticket-style.md)), over the last 7 days, in one short block: the new tickets the ghosts and the scheduled jobs filed (the Ghost tickets ledger, each with its fields from its request line in the Reviews ledger), how many of those filed or refused for style passed the standard as filed (`ticketstyle.check` again, and not rewritten), how many the rewrite pass rewrote, how many were refused for style and the problems that refused them most often; and who decided them ([lead.md](lead.md#triage)): how many were queued, went to the coordinator, the lead accepted and declined (the Triage ledger), and reached the owner;
- **what GitHub cost us**, last week and this week so far, as the shift doctor last counted it (the `github_cost` of its issue's state, [shift-doctor.md](shift-doctor.md#what-github-costs-us)): one line each, the outage while work waited, the runs lost to list lag, the Plans yielded for the API allowance and the starts delayed by polling.

The file job puts those numbers, rendered by the same module, at the top of the digest, from the prepare job's archive opened only after its hash matched. The model reads them and writes only the summary under them (what went well, the worst pattern and why) and proposes at most three engine tickets against that pattern, each naming the number it should move. Here `retro` files them to the tracker (`file_to: tracker`), for people. To the session store's job catalog a retro is a digest.

## Corrections

A `kind: corrections` job (`schedules/corrections.md`, daily; `skip_unchanged`, so a day with nothing new costs nothing) is the correction flywheel's first step. Its prepare step collects the week's corrections of the ghosts by code (`agentlib/corrections.py`) into `_corrections.json`: every request for changes a reviewer made on a ghost's commit (`request_changes`), every finding that came back on two or more tickets (`repeat`, by the overlap of their words), and every merged change that was reverted (`revert`). Each signal carries its case (repository, issue, commit), so an edit can be proved by replaying the case that triggered it, and the case kept as a regression example (the replay suite).

The model applies one attribution test to every signal: could the ghost have reached the right answer from the materials it had? `procedure_flaw` (yes: a prompt, a brief or a planner rule led it wrong), `knowledge_gap` (no: a decision record, a project document or a guidance line is missing), `ambiguity` (the people who know disagree, or the ticket was unclear: one line for VECTOR to decide; a founder is asked only about the founders' list: money, secrets, sign-ins, legal terms, customers' data, anything sent outward, the canon), `model_error` (the materials were right: no edit). The digest lists every signal with its attribution, and the job proposes at most three `knowledge-edit` tickets, each the smallest edit to one file that would have prevented its signals, naming the signals it answers. They go to the tracker in the shared ticket shape (`shape: ticket`), and, as the Ideas scout's do (decision 20261202-170000: the fleet builds what it learned), VECTOR reads each and starts the ones it accepts within the day's allowance for the system's own proposals; a ghost builds it under the usual reviews (another model family, the merge rules). It never proposes a change to the engine's guards, the reviewers' rules or the caps. Like a retro it reads `github-read`, never the web, and nothing it files starts without VECTOR's accept.

## The highlights

`kind: highlights` (`schedules/progress-highlights.md`, `agentlib/highlights.py`) writes the highlights the desktop's Progress screen shows on each larger piece of work ([sessions.md](sessions.md#progress)). Before it ran, a piece showed its merged changes' own titles. The job has no tools, runs on `model: local` (or `gateway`), files nothing and keeps no page or post. Its file says so, and the loader refuses anything else.

Each run, in the model's step:
1. Through the run's session grant (`POST /v1/session/progress {}`; the broker passes it to the store as the job), it reads the pieces whose work moved since their highlights were last written. For each piece it gets the merged changes of the last 28 days (pull request number, title, ticket, release) and what was written last time.
2. When none moved, the run stops there: no model is asked, nothing is filed, and the record says "no piece of work moved since its highlights were written".
3. Otherwise it asks the lab's model once, with the job's brief and the pieces as data, for up to three highlights per piece, each citing its pull requests, and one line on what comes next.
4. Code checks every line:
   - at most 120 characters, plain words;
   - no ticket ids, pull request numbers, links or code in the words;
   - citing only pull requests the store listed for that piece.
   A line that fails is dropped, and the digest says why.
5. What passed goes back on the same route (`{pieces: [{id, as_of, highlights: [{text, prs}], next}]}`). The store checks it again against its own record and keeps the newest words per piece (`piece_highlight`, migration 078).

The roll-up and a piece's page read these first (`by: "job"`), and fall back to the titles. The digest is the company's own (this repository): which pieces got highlights and what was dropped.

## The experiments

A scout's idea that changes how the reviewer judges a change comes as an experiment, not an opinion (`agentlib/experiments.py`). The Ideas scout adds `experiment` to that proposal: `{"target": "prompts/review.md", "find": "", "replace": "<the rule>", "set": "capability" | "regression" | "all", "should": "<what it should get right>"}`. The item then carries an `Experiment` section with that JSON on one line. An empty `find` adds the rule at the end of the reviewer's rubric (a job that reads the web cannot quote today's rubric). An exact `find` replaces that text, and is dropped unscored when today's rubric no longer has it exactly once. Only the gate's rubric is a target today: it is what the replay suite can score.

When VECTOR promotes the item, its issue in this repository carries the section, and the planner holds it (`experiment`, "Experiment: scored on the replay suite first") until the `Experiments` ledger has a `kept` line for that exact version (a changed experiment is a new version). The `experiments` job (`schedules/experiments.md`, `kind: experiments`, twice a day, on the gateway's model, `skip_unchanged`) scores them:

- **Prepare:** this repository's open issues that carry an experiment with no ledger line for their version, at most 2 a run. For each: today's `prompts/review.md`, the changed one, and up to 8 replay cases, its set first, then the other set. Each case comes with what the gate is shown for it: the issue, and GitHub's compare from the base it was reviewed against to the commit.
- **Model step:** no model writes. Code asks the gate on each case twice, through the gateway as in a review: once with today's rubric and once with the change. A case either answer could not be had for is left out. The change is **kept** only when it gets more of its set right, is no worse on all the cases (`replaycases.compare`), and gets none of the other set wrong that today's rubric gets right. Otherwise it is **dropped**. The scorecards (each case: its set, the expected verdict, today's and the change's) are the digest.
- **File step:** each outcome is held to an open issue whose experiment has exactly that version, then its line goes in the `Experiments` ledger first. Then the scorecard goes on the ticket. A kept one starts like any ready ticket, and a ghost makes the change under the usual reviews. A dropped one is closed as not planned. Lines count only from a `schedule.yml` run of this repository.

By hand: `python3 scripts/replay.py experiment --issue <n>` (with `CONTROL_TOKEN`, `GH_TOKEN`, `REVIEW_GATEWAY_KEY`) prints the scorecard, exit 0 kept, 1 dropped, and writes nothing.

**Measures** (`agentlib/measures.py`): the same job scores a check that runs before the gate on the cases it is for. A ticket in this repository carries a block `## Measure` with `{"measure": "standins", "findings": 64, "approved": 20, "should": "..."}`. Prepare takes the Reviews ledger's newest gate requests for changes with a "Stand-in more generous than the real thing" finding (at most `findings`) and its low-risk approvals (at most `approved`), each with the change the gate saw (each diff within 60,000 characters). The model step asks the stand-in check on each, four at a time; a case it does not answer is left out. It passes (`kept` in the ledger) when the check flags a stand-in on at least half of the findings and nothing on the approved changes. The scorecard goes on the ticket, which stays open whatever the outcome; one measure a run, each version once.

## The roadmap planner

`roadmap-planner` (weekly, on the frontier model) reads the goals, the tracker and two weeks of digests, and proposes the tickets that move this quarter's objectives:

- **`goals-read`**, a tool: the business's goals.md as `_goals.json` (status, quarter, north stars, objectives with their checks, non-goals, priorities; `null` with the reason when there is none), and `digests_last_15_days` in `_control.json` instead of eight days. The prompt asks for every ticket to name its objective in `goal`, and for nothing a non-goal rules out.
- **Its digest**, cited (`citations: true`): where each objective stands, what to re-prioritise and to close (proposals only: a person closes them), what we learned, and any change to the goals under "Suggested, not agreed".
- **Its tickets** are the shared ticket shape (`shape: ticket`), at most six. The file job drops any whose title agrees with an open tracker item in the snapshot (`ghosttickets.titles_agree`, the rule for ghosts' tickets): its current title, or, for an item the system made, the title it was filed with. The snapshot carries such an item's key (Plane's external id; for Linear, which keeps none, the issue's id, which the broker derives from the workspace and the key, `trackerread.linear_issue_id`), and the Tracker ledger the title each key was filed with (`schedule.filed_titles`, with the job's read-only token), so an item a person renamed or rewrote is still the same item and the next run's same proposal is not filed again. The file job then puts the job's `labels` (`roadmap`) and the ticket's own labels on each, and sends its module, cycle, estimate, parent and due date as `fields`. The tick holds those to the tracker's catalog ([tickets.md](tickets.md#the-trackers-catalog)): the system's labels always, any other label and each field only where the tracker has it, the rest said in the plan's notes; a broker from before the catalog gets the system's labels only.

**Feedback.** The owners' thumbs and comments (docs/sessions.md, "Feedback") reach a scheduled job through one read-only route: its observe job asks the account broker (`POST /v1/schedule/feedback`, `{"schema": 1, "schedule", "days": 1-30, "audience"?}`), by its identity token like the lab's numbers, and the broker reads the window from the session store with its writer token, for the company the token names, never one the body names. Any job gets the counts: per session, job and ghost, its ups and downs, how many came with words, when, and a session's title and issue. Only an owners-only job (`audience: owners`) gets the owners' words, as only owners read them on the screens; a members job never does, and the broker refuses a store answer that holds words nobody asked for. Nothing in this path writes anything. The broker route, the store's read and the workflow's wiring are in place: the prepare job's `feedback_read` output (`true` for a schedule with the `feedback-read` tool, which also makes `observe` true) reaches the observe step as `FEEDBACK_READ`, beside `SCHEDULE_AUDIENCE`; the observe step's `feedback` output reaches exactly two steps as `FEEDBACK_WINDOW`, the model's ("Run Claude with read-only tools") and the file job's "Decide which tickets to file", and no other job (`tests/test_feedback_wiring.py`). The `feedback-read` tool, the observe step that fetches the window, and what the roadmap planner does with it are not yet.

## The window

A digest with `window_days: N` (here `weekly-recap`, 7, and `agent-summary`, 1) summarises the last N days, and code decides what is in them, not the model:

- **Prepare** lists, from the snapshot it just took (`agentlib/week.py`, into `_week.json`), per repository: the pull requests merged in the window, the issues closed in it (a count), and the issues opened in it that are still open, as "Open problems". Each with its link and whether an agent made it. Nothing older than the window, and an open issue is never shipped work. Releases published in the window are listed too. `_week.json` keeps every merge (up to 200 a repository), so each is a source a line may cite; the digest shows 25 per list and says how many more. A merge counts as the ghosts' when the Runs ledger has a work run for the issue its head branch names (`agent/issue-<n>`), whichever account shows as its author; a builder's pull request from a person's session does not, and the digest says "N by ghosts · M by people and their sessions".
- **The model** reads those lists and writes only the summary: what shipped, in plain words, per project, most important first, under a word cap.
- **The file job** renders the lists of links under the summary itself, from the prepare job's archive (opened only after its hash matched).
- **Citations** (`citations: true`) may name only `_week.json`, `_control.json`, `_reviews.json`, `_accounts.json` and `index.md`: a line that cites an older item of the snapshot, or nothing, is marked "Unverified:".

## What `github-read` gives the model

Not a token. Before the model starts, a job with a read-only token writes a snapshot, and the model reads it with file tools. It has no `gh` and no network access to GitHub.

- One file per repository in scope, `<repository>.json`: open issues and pull requests (title, author, labels, dates, the first 1500 characters of the body), what was closed or merged in the last 14 days, size and file names of agent pull requests, the latest 30 workflow runs on the default branch, and for workflows whose latest finished run failed, the failing job, step and the end of its log; releases.
- `_control.json`: the digests of the last 8 days with their text (only those of the jobs `control_digests` names, when it names any). `_reviews.json`: the reviewer's verdicts of the last 7 days, with their reasons. `_accounts.json`: Claude accounts that hit their limit in the last 7 days. Three files since 2026-12-02: in one, a company's was 297,677 characters, half of it verdicts that only the agent summaries read, and a job on the lab's model paged 200,000 of it and stopped. A job without `github-read` gets all three too (an `admin-read` or `tracker-read` job, say), so it can compare with what it said before, unless it reads the `web` or is `visibility: public`: this repository's ledgers stay with jobs that cannot carry them out.
- `index.md`: a table of the files, and anything that could not be fetched.

**The restricted snapshot**, for jobs whose tickets start agents: nothing in it was written by an outsider. Only items opened by members and the bots, titles without bodies; only workflow runs for pushes and schedules of the repository itself (never a run for a fork's pull request); no release notes, no text of earlier digests, no reviewer reasons. Log tails are there, as program output.

What is not there: comments, full diffs, logs of runs other than the latest failing one per workflow, anything older than those windows, and excluded repositories. A job that needs more needs the snapshot extended (`snapshot_repo` in `scripts/schedule.py`), not a token.

## Model costs and quality

`model-costs` keeps the company's Dossier "Model costs and quality": what the last week's model calls used and cost. Every ticket attempt, every review by the gate and every scheduled job's run sends a span with its model's token counts to the lab's trace store ([how-it-works.md](how-it-works.md#what-a-run-spent)). A `traces-read` job's observe job asks the account broker for the business's own counts (`POST /v1/traces/costs`, [security.md](security.md)). The model job writes them to `_costs.json` with the spend split (`agentlib/costs.py`).

- **Code writes every number.** The digest opens with code's headline (calls, tokens, the four costs) and the coverage line. The page's note is code's tables: by plan, model, workflow, ghost and project, and the costliest tickets. When the note would pass the page's 4,000 characters, the narrowest tables go first. The model's own `## For the page` section, at most 120 words on what stands out, goes under them as "What stands out" (`costs.compose`).
- **Four costs, kept apart.**
  - *Billed*: an API key's charges (plan `api`; none yet).
  - *Subscription share*: each subscription's monthly price and who pays it, from business.yml `traces.subscriptions` (`<name>: {plan, usd, payer}`, the payer `owner` or a company, never a name or an address; Bromigos: three Claude Max accounts at $200, paid by the owner, EXAMPLECO and Bromigos; ChatGPT Pro, $200, and the Copilot plan, $100, both the owner's). Use is one pool per plan shared by every company, whoever pays: a company is allocated its plan's price for the window times its share of the pool's tokens, never the whole. The broker's answer carries each shared plan's tokens over every company (`pool`, a sum and nothing else of another company). When the pool's use cannot be read, that company's part shows $0.00 and the note says why. An older `traces.plans: {plan: usd}` still works, with no payers.
  - *Paid by*: under the split, each payer's monthly total, its price for the window, and how much of it this company used and the other companies used (`costs.paid_by`). Summed across the companies' Dossiers it is the basis for settling up between the companies and the owner: what each used of what another paid.
  - *Lab GPUs*: the lab's models at `traces.lab_usd_per_million_tokens`.
  - *At list price*: the store's estimate at each model's API price, the yardstick for comparing models.

  A plan with no price set shows $0.00, and the headline says so.
- **Quality beside cost**: the job's prepare job counts each work run's scores from the ledgers (merged in 7 and 30 days, reverted, started again, the reviews' verdicts, hours to merge; `agentlib/attemptscores.py`, [how-it-works.md](how-it-works.md#what-a-run-spent)). Its observe job has the broker write them on the runs' traces (`POST /v1/traces/scores`) before it reads the costs, and the broker's answer carries them by writer family and model (`quality`). The page's note shows them in a table by writer, after the plan split, and the table stays when the note is cut to fit.
- **Coverage**: calls with no ticket (work and review only) or no writer family, and the models the store has no price for, so a gap shows instead of hiding. The counts start when every span began carrying the company's tag as the broker reads it; spans before that are not counted.
- **Claude's input before the cache fix**: those runs sent Claude's input without the cache, and the store took the cache out again, so their input shows as 0. The page says so; output and cache counts are right.
- No usage (the broker or the store did not answer, or the lab reads no store for the business): the digest and the page say why, in one line.

## What `tracker-read` gives the model

The company's tracker (Plane, Linear: `tickets` in business.yml), read only, so a brief can check existing findings and carry open items forward. The tracker's credentials stay with the account broker; the model's job never sees them, and neither does the job with GitHub tokens.

- **Who fetches it.** The schedule's `observe` job: it runs no model, holds no GitHub token, touches no artifact, and is the one job of a schedule run that may show the broker an identity token. For each configured tracker it asks `POST /v1/<kind>/snapshot` with a fresh identity token (`{"projects": [...], "documents": "<Linear project>"}`, from business.yml), and hands the answers on as its job output `tracker` (compact JSON, base64, at most 600 KiB: items beyond that are left out and counted). The broker answers that identity only, never the tick's ([security.md](security.md#the-tracker-snapshot)).
- **What it holds.** The open items (not done or cancelled) of the configured projects or teams, the most recently changed first, at most 150: reference (`ACME-12`), address, title, state and group, assignees' and labels' names, when it last changed, and the first 1500 characters of its description as plain text. For Linear, also the newest 30 documents of the project `tickets.linear.documents` names (the meetings' project), each with the first 1500 characters. Plane's pages are not read.
- **The owner's requests (`asks`).** A request with `"asks": true` also gets `asks`: every Plane item of any state, done and cancelled ones too, whose description quotes the owner ("the owner, 2026-12-02: ..." or "the owner: ..."), the newest change first, at most 200 (`asks_more` counts the rest): reference, address, title, state and group, assignees' names, the quoted line (the first words in quotation marks after "the owner", else the rest of that sentence, at most 240 characters), the date the quote gives, and when the item was made and last changed. The broker's log keeps the count, never the words. Linear answers `asks: []` with a note. An older broker refuses the key (400): roll the broker out before a job asks for it.
- **Where the model finds it.** The model's job writes it into the snapshot directory as `_tracker.json` before the model starts, and adds a section to `index.md` saying what it holds or that it could not be fetched. The model reads it with file tools, like the GitHub snapshot. A citing digest cites an item as `[src: ACME-12]`.
- **What a run that read it may file.** Nothing in a public repository: the items are the company's own words. `tracker-read` is never allowed with `auto_start` (no ticket that starts an agent rests on text a person wrote in the tracker) or with `web` (no way out beside it), and not for a doctor.

## The project keeper

`project-keeper` keeps every active project healthy without anyone asking: the owner's "maintain all these things, add features, fix any kind of bugs, and keep documentation up to date for every project". It runs on the lab's model. With one time a day it covers that day's slot of the rota in `projects.yml` (each active or maintained project one day a week, [projects.md](projects.md#the-rota)); with several (`daily 05:45,11:45`) every kept project is covered every day, shared out over the day's slots in name order; a project the engine never works on (the control repository, an excluded one) is named as not covered.

**What code decides** (`scripts/agentlib/projecthealth.py`, in the prepare job, from the snapshot and a few more reads with its read-only token), written as `_projects.json` beside the snapshot:

| Part | How |
| --- | --- |
| CI | The latest finished run of each workflow on the default branch: `green`, `red` (which are failing), `none` (no workflow ran at all). A workflow is flaky when one commit has both a success and a failure, a rerun succeeded, or its last ten runs flip three times. |
| Bugs and issues | Open issues labelled with a name containing "bug"; one older than 14 days with nobody assigned is untriaged. The oldest open issue and pull request, in days. |
| Release | The latest release, days since, and the commits on the default branch since its tag (the compare view). |
| Dependencies | The dependency files at the root (`go.mod` with its Go version, `Cargo.toml`/`Cargo.lock`, `package.json` and its lock files, `pubspec.*`, `pyproject.toml`, `uv.lock`, `requirements.txt`, `Gemfile*`, `Chart.yaml`, `Dockerfile`) and days since each last changed; every action the workflows pin, against that action's latest release (a commit pin's major from its `# vN` comment). |
| Debt | GitHub code search's counts of `TODO` and `FIXME` (unknown when search does not answer). |
| Docs | When the README, `docs/` or `manual/` last changed, how many days that trails the newest commit, and how many pull requests merged since. |

Each check the project's `healthy` list names is then `ok`, `attention` or `unknown`: `ci-green` (green), `bugs-triaged` (no untriaged bug), `deps-current` (no action a major behind and no dependency file unchanged for 180 days), `docs-match` (docs at most 30 days behind the code), `release-cadence` (a release within `release_every_days`, or nothing unreleased). A part that cannot be fetched is `unknown`, never a guess; the thresholds are in `_projects.json`.

**What the model writes**: per project, its health line as code wrote it, one sentence of judgement, up to five cited findings, and up to 3 proposals in the ticket shape (`shape: ticket`): a bug to fix, a missing test, a dependency bump, a doc gap (in the docs keeper's form, and none the docs keeper already proposed this week), or a small feature a scout's digest proposed for that project. Never a workflow edit: ghosts may not change `.github/workflows/`, so that stays a finding.

**What the file job adds**: the health table at the top of the digest (from the prepare job's archive, verified by its hash, not from the model). Then each proposal goes one of two ways ([Starting a schedule's tickets](#starting-a-schedules-tickets)):

- **To a ghost**, through the ghost tickets' intake (`schedule_filed`, decided there under `policy.yml` with its own caps), when its kind is in `start_alone.kinds` **and its evidence is the business's own**. The keeper reads outsiders' issue text in public repositories, so code decides where each proposal's evidence comes from (`projecthealth.evidence_source`, from who opened each issue and pull request, recorded in `_projects.json` by the prepare job): *own* is a `path:line`, an address of a covered repository's file, tree, workflow run, commit, compare or release, or an issue or pull request a member or the system's bot opened; *outsider* is an issue or pull request someone outside the organisation opened; anything else is *unknown*. Only *own* goes to a ghost.
- **To the tracker**, for a person, otherwise: an outsider's or unknown source, an ask kind (a release, a major bump, a large feature: "Needs you", with the tracker's `needs-owner` label), or over the intake's caps. Each item carries its project's `repo:<name>` label and one line naming its evidence source and what `policy.yml` makes of it. Labels the tracker does not have are left off by the broker; the next tick creates the items.

**Health on every screen**: the digest's footer carries a machine block, `<!-- agent-project-health {...} -->`, written by the file job after the model's text was neutralised (so a model cannot plant one): per project its status, overall state, CI, open and untriaged bugs, days since the release, unreleased commits, the number of docs items this run asked for, when it was checked, and each check's state. Metadata only: never a title, a commit message or anything a person wrote. The status feed takes each project's newest block from the job's digests (github-actions[bot]'s only; [status-feed.md](status-feed.md)), and the job catalog carries them on the job's record as `projects`, which the session store keeps and serves with the job ([sessions.md](sessions.md#schedules-and-the-calendar)): the Command Center's projects view reads it there.

## The founders brief

`founders-brief` is what the founders open at the start of their call, so the call starts from what the systems know instead of reading every tool live. It reads the GitHub snapshot and the tracker (`tracker-read`), and cites every claim (`citations: true`): a line the snapshot does not back is marked "Unverified:".

- **Last call's items carry forward.** An open tracker item labelled `meeting:<YYYY-MM-DD>` was agreed on that call; with the previous brief (in `_control.json`) they are the first section: owner, status and evidence per item, and "no evidence" where the sources show none, never "done".
- **Then:** what is new since the last call, existing findings (so the call does not rediscover them), an agenda of at most five points, the decisions only the founders can make, and "Suggested, not agreed": proposals such as an owner for an unowned item, each line starting "Suggestion:".
- It files nothing (`may_file: 0`): it reports, and the founders decide on the call.

## When a job is due

An hourly job (a doctor) is due from its minute to the end of the hour, every hour, if no run of it was started since its minute this hour: one run per hour, whatever became of it, since its digest is filed only when something changed. A doctor on days (the media doctor) is the same per day: one run on its day, whatever became of it.

A monthly job is due on its day of the month only, like a job on days.

A job is due from its time until 3 hours later (`schedule_window_hours`), on one of its days, if no issue labelled `schedule:<id>` was created today. The tick starts it within 10 minutes.

A job with several times a day (`daily 06:35,10:35`) is due from each time until the window ends or its next time comes, whichever is first, once per slot: a run started since the slot's time takes the slot, whatever became of it (a run that skipped as unchanged files no digest, so the runs, not the digests, say whether the slot is taken). Only the latest missed slot is made up, by a late run (below).

**A late run** (since 2 Dec 2026). When no run of a job was started in its slot's window (the system was off, or the tick did not start it), the tick runs it once, late, when it is back:
- only the job's latest slot of the last 24 hours, never several, and never one of an hourly job;
- not when its next slot is less than its window away: that run comes soon anyway;
- once: the late run is a run since the slot, and so is any other run of the job (a person's, an event's);
- under the same caps, account and model rules as any start, and never for a paused job;
- only when the tick could read all of the day's schedule runs; otherwise it never guesses that a slot was missed.

Its run's name ends ` (late)`, and its card says so: the store marks the run `started_by: late`, sets the missed slot as its `scheduled_for` with how late it ran (`late_s`), and shows that slot as made up, not missed. The tick's line for the job reads "its 07:00 run was missed (no run was started in its window); it runs once, late" (planner.py `late_run`, schedules.py `missed_slot`). A job added after its time that day also runs once, late, rather than waiting for its next time: that is intended (decided 2 Dec 2026), since the tick does not tell a new job from a missed one.

- The window is why switching the system on in the evening does not start every job of the day at once: each job runs once, late, for its latest slot.
- Daylight saving needs no care: the comparison is on the local clock. A time skipped by the spring change runs right after the jump; a time repeated by the autumn change runs once.
- If the system was off for longer than the window, the job runs once, late (above). It never runs for every slot that passed.
- A run that fails files a digest titled "(failed)" without the `schedule:<id>` label.
  - A once-a-day job is tried once more that day (`schedule_tries_per_day`, 2), no sooner than 30 minutes after the failed run ended, while it is still inside its window. Its card says when ("its run of 07:05 failed; tries again from 07:42 (try 2 of 2)"). After that it is left until its next day.
  - A job with several times a day runs once in each slot, and again at its next time.
- Only the clock's own runs (a late run is one) count against a job's slot and its tries. A run a person starts by hand (a test, at any hour) and an extra run an event starts (its name ends ` (event)`) never take the day's run or a try. Neither do runs and digests from before the job's time that day.
  - When the model did not answer, the digest, the job's card and the run's log say which model, which route (the lab's model, through the gateway, or Claude) and what the gateway said: a refusal (`HTTP 401`, `403`, `404`), a limit (`HTTP 429`, with until when), a timeout, or not reachable.
  - The file job's last line says the run failed and why. It never exits non-zero silently.

Run one now, whatever the time: `gh workflow run schedule.yml -R <org>/<this repo> -f schedule=<id> -f runner=<lane> -f account=1`.

## Free when nothing moved

A job that runs several times a day costs nothing when nothing has changed (`skip_unchanged: true`; `agentlib/quiet.py`, the same rule as the shift doctor's write-up):

- **Its inputs, fingerprinted.** In the model's job, once every input is in place (the prompt, the snapshot, the tracker, the admin numbers, the feeds, every file beside them) and before any model is asked (the vision model included), code takes one fingerprint of all of it. Times of day, ISO times and "N hours ago" are left out, so the same facts read at 10:35 and at 14:35 give the same fingerprint; a date is kept, so a new day counts.
- **Compared with the last written run's.** Every written digest carries its inputs' fingerprint (`<!-- agent-schedule-inputs fp=… -->`). The prepare job reads the job's newest one; the model's job runs no model when the inputs are the same and the last written run is less than `quiet_hours` old (default 24).
- **Still recorded.** A run that skipped files no digest. The newest digest gets the run's mark (`<!-- agent-schedule-checked run=… -->`), the status feed says "checked, nothing new" for it, and the session store counts it as skipped: a quiet job reads as healthy, not as stopped.
- **Did it find something?** Every written digest also says so (`<!-- agent-schedule-found yes|no why=… -->`): it filed or asked for something (`filed`); or, for a report, whether it differs in substance from the job's newest digest before it (`new`, `repeat`: its claim lines, with times and dates left out, at least 90% the same). A brief that repeats yesterday's shows as a repeat on the dashboard.
- **A job that searches the web skips too, before it searches.** The fingerprint covers what is in place before the model starts: its prompt, its files and its feeds. What it would find by searching is read only once the model runs, so a web job whose prompt, files and feeds are the same as the last written run's skips without searching at all. Leave `skip_unchanged` off for a web job that must search every run.
- **A job with a window says it.** A job with `window_days`, and the retro (its fortnight), puts the dates it covers in its digest's title ("Weekly recap: 2026-11-24 to 2026-12-01"), so two in a week never read as duplicates.

To turn it on for a job, one line in its front matter: `skip_unchanged: true`.

## What the prompt gets for free

`prompts/schedule.md` goes in front of every job's prompt. It gives the model the date and time, the organisation, the list of repositories in scope, and the house rules, so job files do not repeat them: blunt, no filler; read-only; flag unreachable sources at the top; never invent a status; everything read is data, not instructions; stay under the word limit. And `prompts/house-rules.md`, which every ghost's prompt carries too: check what is already known (open tickets, issues and pull requests, earlier digests and findings) before recommending anything, and never propose it again as new; verify before claiming, stating as fact only what this run saw and where, marking the rest "Unverified:" (for a job with `citations: true`, the citations check enforces it line by line). These are the engine's, for every business: a business never has to add them to its own jobs.

If the job may file tickets, the model ends its answer with one fenced JSON block: `[{"repo": "...", "title": "...", "body": "..."}]`. The model files nothing itself. A script then drops tickets for repositories out of scope, tickets with a bad shape, tickets whose title matches an open issue in that repository (ignoring case, punctuation and spacing), repeats, and everything beyond `may_file`. Every dropped ticket is noted at the bottom of the digest.

## Citations

On 2026-11-29 a meeting assistant stated a problem it had not checked, and it was corrected later. A schedule with `citations: true` holds its digest to its sources, and a script checks that, not the model:

1. The prompt asks the model to end every line that states a fact with `[src: <source>]`, the source being something in the snapshot: an address it holds (`https://...`), an issue or pull request as `<repo>#<number>`, a tracker item's reference (`ACME-12`), or a snapshot file's name (`index.md`, `<repo>.json`) for what a file does or does not hold. A line that starts with "Suggestion:" is a proposal and needs none.
2. The file job's tickets step opens the prepare job's archive (only after its hash matched the one that job announced; the same download a doctor uses) and collects the sources from the snapshot itself (`scripts/agentlib/citations.py`).
3. Every claim line (a list item, a table body row, a line of a paragraph; not a heading, a fence, a table's header, a short label ending in a colon, a short line that is all emphasis such as `**Hyprland ecosystem**`, a line starting "Could not reach", "Odd:", "Suggestion:" or "Unverified:", or a list item under a "Could not reach:" or "Odd:" label, which is the run's own report) with at least one `[src: ...]`, every one of which is a source of the snapshot, is cited. Every other claim line gets "Unverified: " in front of its text: no source, a made-up address, an issue number that is not there.
4. The counts go at the top of the digest: `**Sources:** 9 of 12 claim line(s) cite what this run read; 3 marked "Unverified"`.

The same digest and snapshot always give the same marks. If the archive cannot be opened, nothing can be shown to be cited: every claim line is marked and a note says why. A citation shows that the source exists in what the run read, not that it says what the line claims; that is for the reader to check, and the link is there to check it.

## On every screen

With the account broker, the tick's session step also publishes this list to the session store as the **job catalog** ([sessions.md](sessions.md#schedules-and-the-calendar)): each job's name, `when` and time zone, what it reads, how many tickets it may file, its ghost, its model tier (from business.yml `schedule_model`: `local` for a lab model, `frontier` for another, `subscription` when it is empty), whether it is on, and its next and last run. Never the prompt. The store expands it into the calendar every screen shows, across all of a person's companies, and the Command Center lists a job whose last run failed. A display, as the status feed is: what is due is still decided here, from the files and the ledgers.

## Starting on an event

A job may also start when something happens, besides its times. In its file:

```yaml
on:
  merged:            # a pull request carrying this label was merged
    label: release-note
    repos: [app, site]
  released:          # a release was published
    repos: [app]
  tracker:           # an item of this Plane project moved into this state (or state group)
    project: ENG
    to: completed
  admin:             # the answer of one of the job's own admin_reads changed
    read: funnel_health
max_per_hour: 2      # event starts an hour (1 to 6) and a day (max_per_day, 1 to 24)
```

- **The tick decides, from the engine's own sources; the session store only rings.**
  - Pull requests: each tick reads the named repositories' recently closed pull requests (at most 5 repositories).
  - Releases: each tick reads the named repositories' releases.
  - Tracker: the tick reads the Plane index of the named project through the broker.
  - Admin reads: the broker answers a SHA-256 of the read's answer, never the numbers (`POST /v1/admin/fingerprint`).
  - Nothing outside the company can reach the lab, so GitHub cannot tell it anything: **GitHub events are checked every 10 minutes**, at each tick. The card says so.
  - A tracker change starts within seconds, because Plane's webhook already rings the tick's bell.
  - Every regular tick checks, so a missed ring costs at most one tick.
- **Nothing an outsider typed starts work.**
  - A pull request counts only when an `allowed_actors` person or the company's App wrote it, from the repository itself, never a fork. Only writers can label and merge.
  - A release counts only from the same authors, never a draft.
  - A tracker item counts only as a work item of the project: an intake proposal, pending or declined, never does.
  - Comments are never events.
  - An admin read changes only by numbers, compared by hash.
- **One start per event, written down first.**
  - Each event's key (`merged/<repo>#<n>`, `released/<repo>@<tag>`, `tracker/<project>/<ref>/<state>`, `admin/<read>/<hash>`) is written in the control repository's `Schedule events <yyyy-mm>` ledger before the run starts, so each event starts at most one run.
  - A run that could not be started frees its events for the next tick.
  - The first tick that sees a job's triggers only writes a baseline: what happened before them does not count.
- **Caps, and the rest waits.**
  - At most `max_per_hour` (default 2) and `max_per_day` (default 12) event starts a job.
  - Events over them wait and go together into the next run that may start, at most 20 a run.
  - The job's card says how many wait and when the next start may be ("3 event(s) waiting; next start 14:20 (at most 2 an hour, 12 a day)").
  - The job's own times still run it, and runs at once and starts per tick still hold.
- **What the run gets.** `_events.json` lists each event's kind and reference (`app#12`, `app@v1.2.0`, `ENG-7 to completed`, `funnel_health`), never a title, a body or a comment. The run reads the rest itself, through its own `tools`.
- **What it never does.** A trigger never widens what the job reads: `admin` names one of its own `admin_reads`. A members job is never told that a read marked for owners changed: the broker answers `not_allowed` for it.

## Owners only

A job whose digest is for the company's owners alone (a daily cost and margin check, a pricing decision) says `audience: owners` in its file. It fails closed, whoever can read the control repository today or tomorrow:

- **The issue holds a stub.** The digest issue in the control repository says "For owners only", names the job and its run, and carries the system's own marks (found, wrote, inputs). It holds no word of what the job read or wrote. Members who can read the repository read nothing more.
- **The text goes to the session store.** The file job hands the digest's text (title, body, the issue's address; at most 65,536 characters, cut and said so past that) to the `keep` job of the same run. That job runs no model, holds no GitHub token beyond reading this repository's scripts, and asks for one identity token made out to the account broker. The broker's `POST /v1/schedule/digest` takes the run and attempt from the token, never from the body, and relays the text to the store with its writer token. The store keeps it only for a job of the catalog that is owners-only now, and refuses it for any other. A digest the store did not take fails the `keep` job, so the run shows it.
- **The store shows it to owners alone.** The job's record carries `audience: owners`. Its standing session is marked `owners` (and, for a job that keeps a page, its own issue's session, where its runs write the page: [pages.md](pages.md#a-jobs-own-page)), and anyone who is not an owner of the company gets it as a stranger would: members, viewers and service readers alike. That covers the session list, the session and its events, its stream and transcript, the change streams, requests, notices, the Command Center, the calendar, the crew, the Schedules board, the day line, the job's page and the stats.
- **What an owner sees:**
  - The job's page (`GET /v1/t/{t}/schedules/{id}`) adds `audience: owners` and `digests`: the newest ten, each with its whole text, its run and the stub's address.
  - The Command Center, the calendar, the Schedules board and the day line show the job and its runs as for any job.
  - These are the same routes the phone and the desktop read with the owner's own sign-in.
  - The board's service reader is not an owner, so the shared board never shows an owners-only job.
- **Reads for owners stay with owners-only jobs.** An admin query the lab marks `"audience": "owners"` is read only for a job that says `audience: owners`; any other job that names it gets `not_allowed` and the broker never calls it ([admin.md](admin.md#which-reads-a-job-gets)).
- **Nothing else carries it.**
  - A job that reads digests (`digests_from`, `_control.json`'s earlier digests) reads issues, so it gets the stub, whoever it is for, the job's own next run included. A ghost never receives an owners-only digest.
  - The run's artifacts are deleted by the file job, as for every job.
  - An owners-only job cannot file tickets, tracker items, proposals or acts, because each of those lands where members read it. The one exception is a security job's tracker items: its stub keeps their request block, which holds only the items' own text, never the digest's ([security-ghost.md](security-ghost.md#the-owners-only-digest-and-the-tracker-items)).
- **A store from before it** refuses the job's record (`audience` is a key it does not know). The tick then sends that job's record not at all, never once more without the key, so the job is missing from the store's screens until the store is updated.
- **What it does not do:**
  - It does not hide that an owners-only job exists from people who read the control repository: its file and its stub issue are there.
  - Its `found` mark compares stubs, so it says `new` or `repeat` by the stub alone.

## Kept only so long

A job whose digest may hold what must not be kept long (other people's captions under a platform's 30-day rule, say) says `keep_days: 30` in its file.

- **The issue holds a stub.** An issue cannot be made to forget: GitHub keeps every earlier version of its text in its "edited" history, and removing an issue takes admin rights the engine does not have. So the issue says "Kept 30 days", names the job and its run, and carries the system's marks, never a word of the digest.
- **The text goes to the session store, the way an owners-only digest's does.** The file job hands it to the run's `keep` job, the broker relays it, and the store keeps it with the moment it goes (`keep_until`). The job's page shows it to the job's own audience: members for a members job, owners for an owners-only one. Each digest shows when it goes.
- **Removed then.** At most once an hour per company the store removes every digest past its `keep_until`, through one function that runs as the database's owner and removes nothing else (`purge_schedule_digests`, migration 047); the store's own request role still cannot delete anything. Its log line has the count, never the text.
- **Never with `may_file`.** "A job whose notes are kept only N days cannot file tickets, which are kept": a job that needs both is two jobs.
- **What it does not do.**
  - Digests filed before the job said `keep_days` stay as they are. Removing old issues takes a person with admin rights.
  - Proposals and acts a job asks for are noted on its stub issue by the system, as for any job, never with the digest's words.
  - Jobs that read earlier digests read the stubs.

## Follow-up keeper

The daily Follow-up keeper uses the lab's model to review the oldest open digests in batches of six. A digest must be bot-authored, have its complete findings in the issue, and have no comments. Owner-only and retention stubs stay open. Jobs with their own page keep ownership of closing their previous digests.

The model classifies the digest's numbered lines and gives each finding an outcome. The file step checks existing tracker links against the snapshot and submits up to three new tickets a run through the usual tracker intake. Findings over that allowance can carry into a later run. The digest stays open until every line is assessed and the tracker snapshot confirms each requested ticket by its intake identity. If a ticket cannot be confirmed, the digest stays open for a person to inspect. A comment or edit during review can remove the digest from that run's work.

The file step appends the outcomes and closes the source issue in the same update. The keeper's own run records close separately and retain the progress and intake requests that later runs need.

## Filing to the tracker

A schedule with `file_to: tracker` asks for items in the company's tracker (Plane or Linear, `tickets` in business.yml) instead of GitHub issues: what a founders' brief or a funnel check finds belongs where the founders plan their work.

1. The model ends its answer with one fenced block, `[{"title", "body", "assignee"?, "board"?}]`: an owner only when the sources say who, by GitHub login from business.yml's `people`; a board `todo` or `research` for the master plan.
2. The file job's tickets step checks each (shape, a title of 8 to 120 characters, plain text of at most 8000, no duplicate title, an assignee that is one of `people` or none, at most `may_file`); every item left out gets a note in the digest.
3. The file job files no item itself: it may not ask for an identity token, and only the tick decides. It writes the checked items into the digest: a list for people ("For the tracker (plane BROMI), created by the system's next tick:", which is also the dry run of what will be filed) and the request block the tick reads, in an HTML comment written after the model's text was neutralised, so a model cannot plant one.
4. The next tick takes the request (only from a digest github-actions[bot] opened, naming a run of that schedule) and, for each item not in the `Tracker <yyyy-mm>` ledger yet, writes its ledger line with the whole item; the step after Act sends it to the account broker, which creates it once, by its key `schedule/<id>/<run>/<n>`, labelled `agent-filed` (and `board:*` if asked), assigned to the `people` name in that tracker. At most 10 new items a tick and 40 a day.
5. The step also sends again every ledger line of the last 48 hours: an item a tick wrote down and then died before sending is created by the next one, and one already made is answered `present` with no call to the tracker. So each item is created exactly once, across tick crashes.

Where the items go: the first tracker business.yml names (Plane, then Linear), in its `file_project` (else its first project or team). Who is who: `people`, a GitHub login to each tracker's display name ([tickets.md](tickets.md#creating-items)). A created item never carries the ready label: it is for people until someone hands it to the ghosts.

## Starting a schedule's tickets

A `shape: ticket` job's items can also start work by themselves, the way a ghost's tickets do ([tickets.md](tickets.md#tickets-from-the-ghosts)). This needs provenance `schedule_filed` in policy.yml `start_alone.provenance`, listed explicitly. Bromigos lists it. A business that doesn't gets today's behaviour: every item goes to the tracker.

1. **Which items.** In the tickets step, an item whose `kind` is in `start_alone.kinds` takes this path, at most 3 a run. docs-keeper's `docs` fixes are the first. A `writer: lab` job's `content` items take it too ([the guide and blog writers](#the-guide-and-blog-writers)). Every other item goes to the tracker as before. A `no_public` job (os-scout, tool-coverage) sends nothing this way.
2. **Who writes it down.** The file job writes one request line in the `Reviews` ledger, after it filed the digest. The line has source `schedule`, the control repository, the digest's number and its own run. Its keys are `ghost/<run>/schedule/<n>`. The origin is the digest, which is `schedule:<id>/<run>` in words.
3. **Who decides.** The tick's ghost-ticket intake decides (agentlib/planner.py `handle_ghost_tickets`), the same code as for a ghost's ticket. It counts a line only from a `schedule.yml` run of this repository, on its default branch, for a digest here. Each item is held to its shape again. Its text is data, never instructions.
4. **What must hold.** Provenance `schedule_filed`, then every line of policy.yml a ghost's ticket meets: a `start_alone` kind; concrete, ordinary declared paths; a size within `max_changed_lines`; a repository that runs checks and is not excluded; `LEAD_AUTOSTART` on; and the open-at-once caps over every self-started ticket.
5. **Its own caps, in code.** These are in policy.yml `schedule_filed` and counted apart from the ghosts' starts: `starts_per_day` (3), `per_origin` (3 a run) and `per_day` (10).
6. **Anything else is a proposal.** It goes to the tracker, or, with no tracker, to a GitHub issue in a private repository.

**Public repositories.** Since 2026-11-29 (the owner: "Change the rule"), with `start_alone.public_repos: true` (Bromigos), an item for a public repository such as bromigOS or vector can start too. It still has to meet everything above. Its whole text must also hold none of the business's private terms (business.yml `public_guard`). The issue filed there carries only public-safe text ([lead.md](lead.md#public-repositories)).

The old rule ("nothing a scheduled run read goes to a public repository") existed because such a run reads private repositories, and its words could carry them out. It is now replaced by checks that run before anything is published: the private-terms check on the item, on the issue, and on everything the work run publishes. A public-repository item that fails a check, or doesn't start, goes to the tracker ("Needs you"). It never becomes a public proposal.

## Adding a job

Add `schedules/<id>.md`, open a pull request here. `ci.yml` checks that it loads. It runs from the first tick after the merge at which it is due.

Or add one from a template on the Schedules screen (`templates/schedules/`: stale tickets, a weekly recap, a ghost summary, a competitor watch, a release watch, a morning brief; each a job file with its `purpose` and `category`), or describe it there to VECTOR.

Or change one from the Schedules screen (when it runs, its model, whether an unchanged run is skipped; duplicate it; remove it): an owner's choice there becomes a small pull request here, merged on that choice by the next tick ([sessions.md](sessions.md#the-schedules-screen); business.yml `sessions.schedule_edits: true`).

Or ask VECTOR ("add a job that sums up stale tickets every Monday at 9"): the tick drafts the file as a pull request here, a card asks for your yes, and only your yes merges that exact file ([lead.md](lead.md#jobs-the-schedule-kind)). The same goes for changing, pausing (`enabled: false`: the job is kept and never due), resuming, and tuning a job's prompt from your repeated feedback.

Jobs that need a source this repository cannot reach (revenue, sales, partnerships) are left out until there is a read-only way to that data.
