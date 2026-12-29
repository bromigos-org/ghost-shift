# Sandbox caches

Every ghost run starts cold: its sandbox downloads the repository's dependencies, and the pinned model CLI, from the internet, through the lane's egress proxy. The tests job that runs before the gate has no network at all, so a repository whose tests need installed dependencies can't use it yet. A **sandbox cache** fixes both. It is a repository's dependency store, built once from its lock file and kept in the lab. A sandbox fetches it instead of downloading the same packages again.

What is built so far (slice 1): the caches are built, checked and kept. Slice 2, sandboxes reading them through the business's cache front in the lab (the lab's `docs/sandbox-cache.md`), begins with the engine's own MCP kit ("The MCP kit in a run" below); a repository's own caches follow ("A repository's caches in a run"), announced to each work run first.

## What a cache is

- **One immutable archive per key.** The key is the SHA-256 of these, together:
  - the lock files;
  - the toolchain that builds the store (Go's version from `go.mod`; pnpm's exact `packageManager` pin from `package.json`);
  - the architecture;
  - the packing layout.

  Change any of them and it is another cache. A cache is never changed or replaced.
- **What it holds.**
  - Go: the module cache's `cache/download` (zips, `.mod`, `.info`, the checksum database's tiles).
  - pnpm: the content-addressed store.
- **How it is packed** (layout 2): a tar (sorted names, owner 0, time 0) in one zstd frame of raw (stored) blocks (`depcache.pack_stored`), streamed, never whole in memory. GitHub's runner image, which the lanes and the shells run, has no zstd binary, and its Python (3.12) no zstd module, so the standard library writes and reads every cache; any zstd tool reads it too, and a reader refuses a frame with compressed blocks. It is not compressed: Go's module zips and the wheels are compressed already, and an archive travels only inside the lab. A stored archive is its files plus a header each, so its size limit is the unpacked limit plus 1.5 KiB a file (`MAX_ARCHIVE_BYTES`).
- **Where it lives.** In the business's own bucket of the lab's object storage (`sandbox-cache-<business>`), named `<repo>/<ecosystem>/<arch>/<key>/<archive sha256>.tar.zst`, with a `manifest.json` beside it. The manifest holds the archive's hash and size, its unpacked size and file count, the commit it was built at, the toolchain, and how long and how many bytes the cold download took.
- **The account broker alone holds the bucket's writer key.** A company's caches are never another company's: separate buckets, keys, fronts and network rules.

## Two rules

1. **Only what the public registries serve.**
   - Go modules come through `proxy.golang.org` (no `direct`, no private modules).
   - npm packages come from `registry.npmjs.org`, with install scripts off.
   - A lock file that names the business's own GitHub organisation is refused before anything is fetched:
     - a Go module `github.com/<org>/...`;
     - a codeload or git URL;
     - a `github:<org>/...` dependency.
   - So is a pnpm lock file that resolves any package from somewhere other than the npm registry: a tarball URL, a git repository, another registry.
   - The archive is scanned again before it is kept. A module path under the organisation refuses it.
   - So a cache can never become a way to read another repository of the company.
2. **Nothing a run produces is ever written back.**
   - The caches are built by `cache.yml`, never by a model's job.
   - The repository's own code never runs there: only its lock files are fetched.
   - A sandbox can only ever read an archive by its full name.

## The MCP kit in a run

The engine's stdio MCP servers (the ghosts tool, the desk) run on the official MCP SDK (`scripts/mcp-requirements.txt`). A business lane runs GitHub's public runner image, which has neither the SDK nor `ensurepip`, so without a cache every ghost's run apt-installs `python3-venv` and pip-installs the SDK from PyPI through the egress proxy: about 20 seconds, and no ghosts tool while PyPI or Ubuntu's archive is down. The kit's archive in the sandbox cache (`cache.yml`, ecosystem `pip`: the pinned wheels and pip's own wheel, `scripts/mcp-pip.txt`, per architecture and Python) replaces both. How a run gets it (work.yml):

1. The `ledgers` job (environment `agents`, no model, no GitHub token) works out the kit's key for each architecture and Python version (`depcache.pip_key`, `depcache.PIP_PYTHONS`) from its own checkout, and asks the broker which are kept (`POST /v1/cache/lookup`, `scripts/kit_lookup.py`). Its output `mcp_kit` is one line of JSON: the control repository, the business's cache front (business.yml `caches.front`) and each kept archive's key and SHA-256. The step never fails the run.
2. The `prepare` job announces it to the model's job (its output `mcp_kit`, the agent step's `AGENT_MCP_CACHE`).
3. In the model's job, `scripts/ensure-mcp.sh` tries the cache first (`python3 -m agentlib.mcpkit from-cache`, `mcpkit.from_cache`). It works out its own key from its own copy of the kit's files, its architecture and its `python3`, and takes the announced archive with that key from the front, straight (no proxy): `<front>/<repo>/pip/<arch>/<key>/<sha256>.tar.zst`, the path the lab's front serves. It uses the archive only if its SHA-256 is the announced one. Then `python3 -m venv --without-pip`, pip run from its wheel in the archive, `pip install --no-index --find-links wheels --require-hashes --only-binary=:all: -r mcp-requirements.txt`. No apt, no PyPI: about 4 seconds. It prints `mcp: the SDK came from the sandbox cache (no apt, no PyPI)`.
4. Anything less is one `mcp: not from the sandbox cache (<why>); installing it from PyPI` line in the run's log, and ensure-mcp.sh's PyPI path, as before: no front in business.yml, an engine or broker without the kit (before agents #1855 and #1857), no archive kept for this machine, a front that does not answer, a hash that does not match, a failed install. A run that then cannot install it from PyPI either goes on without the ghosts tool and says so in a warning. When the kit was announced and named an archive for the run's machine but the cache let it down (the front refused it or did not answer, or it was not the announced archive or did not unpack), the run's report says so and the finish job writes an `agent-mcp-cache` line on the Runs ledger, which the shift doctor's `mcp_cache` check files once a day (docs/shift-doctor.md).

The kit's archives are built by dispatching `cache.yml` with `ecosystem: pip`, `dir: scripts`, and each `arch` and `python` the lanes run (amd64 and arm64, Python 3.12 on GitHub's Ubuntu 24.04 image). Bumping `scripts/mcp-requirements.txt` (with lab-infra `images/actions-runner/mcp-requirements.txt`, together) is another key: until its archives are built, runs fall back to PyPI.

## The media kit's wheels

A run with a media grant installs the shell media kit (`shell/ensure-media.sh`, docs/media.md), whose Python half is Playwright and greenlet (`shell/requirements.txt`). From PyPI that was Playwright's 53.5 MB wheel on every such run: about 1,800 a week on Bromigos's lane in December 2026. The MCP kit's archive carries them too:

- **What:** `scripts/media-requirements.txt`, a copy of `shell/requirements.txt` (`tests/test_media_kit_cache.py` holds the two equal; copy it again when you bump the kit), is the `pip` ecosystem's third file (`depcache.LOCK_FILES`). The build job downloads its pinned wheels beside the SDK's, the scan lets in nothing but the three files' hashes, and the file is part of the key: bumping it is another archive, built the same way.
- **How a run uses it:** with the kit announced (`AGENT_MCP_CACHE`), `ensure-media.sh` asks `python3 -m agentlib.mcpkit media-wheels <prefix>/cache` (`mcpkit.media_wheels`) for the archive for its own machine and `python3`, by its announced SHA-256 from the front, unpacked, and installs its venv with `pip install --no-index --find-links <wheels> --require-hashes --only-binary=:all: -r requirements.txt`: the same pins and hashes, no PyPI. It removes the unpacked wheels after. One `media:` line on stderr says which.
- **Anything less** (no announcement, no archive for this machine, a hash that does not match, a failed install) is PyPI, as before. The shell image's own build (shell/Dockerfile) has no announcement and installs from PyPI.

Bumping the kit's files, this one included, moves the key: the MCP kit and the media kit's wheels come from PyPI until `cache.yml` (`ecosystem: pip`) has built the new archives (dispatch it for amd64 and arm64, Python 3.12). Where the lab builds the kit ("The MCP kit, built in the lab"), it does so by itself within three hours.

## A repository's caches in a run

A repository that lists caches in projects.yml (`cache:`) has them built by `cache.yml` (below). A work run starts from them instead of downloading the same packages cold:

1. The `prepare` job holds the clone. At the run's base commit it reads the repository's lock files straight from the clone's objects (`git cat-file blob`: no checkout, no filters, so the very bytes `cache.yml` reads). It refuses them on the same checks, and works out the same key (`depcache.cache_key`) for each architecture the model's job may run on: both for `arch: any`, else amd64 (`agentlib/repocache.py`, `ask_from_clone`). Its output `repo_cache_ask` is one line of JSON, names and hashes only; empty when the repository lists no cache. A lock file that is missing or refused is listed with why, and asks nothing.
2. The `cachelookup` job (environment `agents`, no model, no GitHub token, nothing of the repository on its machine but those names and hashes) asks the broker which keys are kept: `POST /v1/cache/lookup`, one ask per ecosystem, each with its own identity token (`scripts/repo_cache_lookup.py`). The broker already lets work.yml's `agents` jobs look up (`authorise_cache_lookup`). Its output `repo_cache` is one line of JSON: the repository, the business's cache front, the base commit, what is kept (`found`, each with its archive's SHA-256 and size) and what is not (`missing`: never built, or the lock files changed since the last build).

3. The model's job starts from them (part 2; `agentlib/repocache.py` `start_from`, from work.py's run step). The `cachelookup` job runs only with a broker and something to ask; the model's job waits for it, and starts all the same when it was skipped or failed. The run step reads the announcement (`AGENT_REPO_CACHE`). For each kept archive for its own machine's architecture, it fetches `<front>/<repo>/<ecosystem>/<arch>/<key>/<sha256>.tar.zst` straight from the front (no proxy). It uses the archive only if its SHA-256 is the announced one. It unpacks it outside the checkout (`$RUNNER_TEMP/agent-depcache/<ecosystem>`, removed with everything else), and the writer's tools get its place: `GOMODCACHE` for Go (its `cache/download`, which go reads before any proxy), pnpm's `store-dir` (`npm_config_store_dir`, `pnpm_config_store_dir`). The log says `repo-cache: go in . came from the sandbox cache`.
4. Anything less is a `repo-cache:` line in the log, and that ecosystem downloads as before: nothing announced, nothing kept for this machine, a missing key. When an archive was announced for the run's machine but the cache let the run down (the front refused it or did not answer, it was not the announced archive, or it did not unpack), the run's report says so. The finish job then writes an `agent-repo-cache` line on the Runs ledger. The shift doctor's `repo_cache` check counts those the way `mcp_cache` counts the MCP kit's, and files one ticket a day (docs/shift-doctor.md).

5. A changed description rebuilds it (part 3, `scripts/repo_cache_rebuild.py`, a step of the finish job). A key the prepare job worked out that the broker does not keep (`missing`) means the repository's lock files or toolchain changed since its caches were built, or they never were. The step starts `cache.yml` for that repository, ecosystem, folder and architecture, on the run's lane, with this workflow's own token. Before each dispatch it writes `<!-- agent-cache-build repo= ecosystem= dir= arch= key= run= -->` on the Runs ledger. A key with such a line in the last 24 hours is not sent again: two runs of the same repository send it once, and a build that failed is tried again the next day. The next run is announced the rebuilt archive and starts from it.

It never fails a run: no front, no broker, an older broker, a refusal or no cache listed is one line in the log, and the run downloads its dependencies as before. With `accounts.source: github-secrets` the job lacks its identity token and looks nothing up.

## How one is built (`cache.yml`)

Started by a work run's finish job when the run's lock files give a key that is not kept ("A repository's caches in a run" above), or by hand, with `repo`, `ecosystem`, `dir`, `arch` and the lane's `runner`. The repository must list the cache in `projects.yml` (a gated file, so two approvals decide):

```yaml
  app:
    cache:
      go: "."          # the folder of go.mod and go.sum
      pnpm: web        # the folder of pnpm-lock.yaml and package.json
```

| Job | Where | Holds | Does |
|---|---|---|---|
| `prepare` | the lane | a read-only App token for the one repository | reads the `cache:` entry; fetches the lock files at the default branch's head; refuses them on the rules above; works out the key; hands on the lock files, the plan and the scripts, by hash |
| `build` | the shell, behind the egress proxy | nothing (`permissions: {}`) | downloads exactly what the lock files name into an empty store; packs it |
| `scan` | the lane | nothing | reads the build's hand-over as hostile data: its hash, then every entry (`agentlib/depcache.scan`) |
| `publish` | the lane | its identity token, for the broker | sends the checked archive, never opened, to a URL the broker signed for that one object; commits the manifest |

What `build` does for each ecosystem:
- **Go:** the toolchain from `go.dev/dl`, checked against the SHA-256 Go publishes, then `go mod download` with `GOPROXY=https://proxy.golang.org` and `GOTOOLCHAIN=local`.
- **pnpm:** `pnpm fetch`, at the pinned version, against the npm registry, with scripts off.

`scan` refuses the archive on any of these:
- an absolute or `..` path;
- a link, a device or a pipe;
- a setuid file;
- more than 3 GiB unpacked, or more than 400 000 files;
- a module of the organisation;
- metadata shaped like a credential.

Each job's hand-over is fetched by the id its uploading step reported and checked against the hash that job announced. A key that is already kept is refused at the upload (409), so building it again costs only the build.

## The MCP kit (`pip`)

The engine's stdio MCP servers (the ghosts tool, the desk) run on the official MCP SDK, installed at a run's start by `scripts/ensure-mcp.sh`. On GitHub's runner image, which has no `ensurepip`, that is an apt install of `python3-venv` and a pip install from PyPI: about 20 seconds a run, and no ghosts tool while PyPI is down. The `pip` ecosystem keeps the kit in the sandbox cache instead:

- **What it holds:** `wheels/`, with pip's own wheel (`scripts/mcp-pip.txt`) and the wheels `scripts/mcp-requirements.txt` and `scripts/media-requirements.txt` (the media kit's Playwright and greenlet, "The media kit's wheels" above) pin for one Python version and one architecture. Nothing else: the scan refuses any file that is not a wheel in `wheels/` or whose SHA-256 is not one of the three files' hashes.
- **Its key:** the three files, the Python version (`python3.N`, the toolchain), the architecture. Bumping any of them is another cache.
- **Where it comes from:** the control repository's own checkout, never a target repository's, so the prepare job mints no token. `repo` is the control repository's name.
- **How it is built:** `cache.yml` with `ecosystem: pip`, `dir: scripts`, `arch` and `python` (3.10 to 3.14). The build job takes pip's wheel from PyPI by its pinned hash, picks the requirements whose markers hold for that Python on Linux and that architecture (`depcache.pip_selected`: evaluated for the target, not the build machine's interpreter), and runs `pip download --no-deps --only-binary=:all: --require-hashes` from PyPI alone, for manylinux wheels up to glibc 2.35.
- **How a sandbox installs it** (slice 2, with agents #1841's `ensure-mcp.sh`): `python3 -m venv --without-pip`, then pip run from its wheel, `pip install --no-index --find-links wheels --require-hashes`. No apt, no PyPI. A run whose archive is not kept yet falls back to PyPI.

### The MCP kit, built in the lab

Where the lab has it (`BROKER_CACHE_PUBLISHER_CONFIG`; lab-infra `helm/kit-build` and its `docs/kit-build.md`), the kit is built by a Kubernetes job, with no GitHub and no forge runner in it. The steps are the same four of `scripts/sandbox_cache.py`, taken from this repository's main on the lab forge (its read-only mirror there while the repository lives at GitHub; `ForgeTokens.read`, `mirror`):

- **The publisher**, a small service, prepares the plan, reads the build's hand-over as hostile data (`scan`), and publishes. It is the only part that can prove anything to the broker: its pod's own projected token, checked with TokenReview (`broker/cachepublisher.py`). It holds no key.
- **The build**, a job per architecture, holds nothing at all and reaches two places: the publisher, and PyPI through the business's egress proxy.
- **The trial**, in the same job after the build, installs the kit as a sandbox does (`agentlib/mcpkit.py` `from-cache`), from the very archive the publisher checked. Only then is it published.

A key that is kept already is never replaced (409), and an older kit stays under its own key: putting the kit's files back is the way back.

The lab builds the kit alone. No company has a `go`, `pnpm` or `sandbox` cache in use, so asking the broker for one with the publisher's token is refused with a sentence that says how it would be added (`cachepublisher.refusal`).

## The broker's routes (`broker/cache.py`)

A job of the business's `cache.yml` (environment `agents`, dispatched, on the lab's runners) can call these, each with an identity token used once. So can the lab's publisher of the MCP kit, for `pip` and the control repository alone:

- `POST /v1/cache/status` `{repo, ecosystem, arch, key}` → `{"exists": bool}`.
- `POST /v1/cache/upload` `{repo, ecosystem, arch, key, sha256, bytes}` → a PUT of that one object, signed for 15 minutes. It answers 409 if the key has a manifest.
- `POST /v1/cache/commit`, the manifest → written once the archive is in the bucket at its declared size. It answers 409 if one exists.

One route reads, for the trusted jobs that announce an archive to a sandbox: a job of cache.yml, or of work.yml in the environment `agents` (its `ledgers` job, which runs no model, holds no GitHub token and has nothing of a target repository on its machine). It can never write: the three routes above refuse work.yml's token.

- `POST /v1/cache/lookup` `{repo, ecosystem, entries: [{arch, key}, ...]}` (at most 16) → `{"found": [{arch, key, sha256, bytes}, ...]}`, the entries whose key has a manifest, read from it. A manifest that is not one the broker would have written, or that names another object, counts as not there. No store, or no key: 503, never an empty answer.
  - **No job on the lab's forge asks it** (checked with each part's builder, 2026-12-22): not a model's run and the steps around it, not a review, not a scheduled job. The broker takes only GitHub's tokens here and refuses the forge's. On GitHub only `work.yml` asks. So a writer's run on the forge starts without the caches and downloads its dependencies, which costs time and breaks nothing. To add it later: ask from the trusted step before the run (`prepare`), with that step's grant as for the ledgers, never from the room where the model runs.

The asker works out every key itself; the broker never lists the bucket. That is how a sandbox learns the one name it may fetch: the trusted job hands the hash on, and the sandbox checks what it fetched against it. The `pip` ecosystem (the engine's own MCP kit) is the first to use it.

Configuration: `BROKER_CACHE_CONFIG` (the object storage's in-lab address, its region, and per business its bucket and largest archive) and `BROKER_CACHE_DIR/<business>/s3_access_key`, `s3_secret_key`. Without the file, the routes answer 404. `BROKER_CACHE_PUBLISHER_CONFIG` (default `/config/cache-publisher.json`): per business, the namespace, ServiceAccount and audience of the lab's publisher. Without it there is none.

## The company's sandbox snapshot

Each ghost sandbox of a company used to be set up by hand, run by run. A **sandbox description** says once what every sandbox of the company starts with. It is `sandbox.yml` in the control repository (`agentlib/sandboxsnap.py`). It is built into a **snapshot**, one immutable archive per architecture, and every work run starts from it.

**What already existed, and is reused.** All of these were there before, and the snapshot is one more ecosystem of them (`sandbox`):

- the sandbox caches' pipeline: cache.yml's prepare, build, scan and publish jobs;
- `agentlib/depcache.py`'s stored packing and its scan;
- the broker's `/v1/cache/lookup`, `upload` and `commit`;
- the lab's cache front;
- the once-a-day rebuild line on the Runs ledger (`agent-cache-build`).

The MCP kit and the repositories' dependency caches (above) work the same way.

**The description**, strict (anything else is refused with why):

```yaml
hosts: [registry.npmjs.org]           # the sites its sandboxes reach (the lab's egress list carries them)
env:                                  # plain settings for the writer's tools; never PATH, HOME, proxies, GIT_*, GH_*, AGENT_* and the like
  NODE_OPTIONS: "--max-old-space-size=4096"
secrets: [NPM_TOKEN]                  # names only, never a value
tools:                                # pinned downloads: one https URL and its SHA-256 per architecture
  jq:
    amd64:
      url: https://example.org/jq-linux-amd64
      sha256: <64 hex>
  node:
    unpack: tar.gz                    # file (one binary, the default) or tar.gz
    bin: [node-v22.12.0-linux-x64/bin]
    amd64:
      url: https://nodejs.org/dist/v22.12.0/node-v22.12.0-linux-x64.tar.gz
      sha256: <64 hex>
setup: ["mkdir -p etc"]               # one-line commands, run in the snapshot's folder with no credential
```

**The key** is the SHA-256 of these, together:
- the description as it applies to one architecture;
- the ISO week;
- the packing layout.

So a change to the description is another key, and so is a new week: a snapshot is rebuilt when it changes, and about weekly.

**The build** is cache.yml with `ecosystem: sandbox` and `repo` set to the control repository.
- **prepare:** reads this checkout's `sandbox.yml`, never a target repository's, and mints no token.
- **build:** runs on the shell, with no credential. It downloads each tool and uses it only if its SHA-256 matches the pin. It unpacks the tools into `sandbox/tools/<name>`, runs the setup steps, and turns a link inside the snapshot into a copy (a link out of it is refused). Then it writes `sandbox/sandbox.json`: its key, its folders for PATH, its settings, sites and secret names.
- **scan:** the usual scan, plus a check of `sandbox.json`. It must name the plan's key, keep PATH inside the snapshot, and set only settings a description may set.
- **publish:** as for every cache.

**A run starts from it** (work.yml).

1. **The ledgers job looks it up** (`scripts/sandbox_lookup.py`). It works out the keys for each architecture, this week's and last week's, and asks the broker which are kept. Its output `sandbox_snapshot` names, for each architecture, the archive to start from (this week's, or else last week's) and this week's keys that are not kept.
2. **The prepare job hands it on** to the model's job (`AGENT_SANDBOX_SNAPSHOT`).
3. **The model's job unpacks it** (`work.py` `start_from_sandbox`, `sandboxsnap.start_from`). It fetches the archive for its own machine from the cache front and uses it only if its SHA-256 matches the announced one. It unpacks it outside the checkout and reads `sandbox.json`. The writer's tools then get the snapshot's tool folders first on PATH, plus its settings. The log says `sandbox: started from the company's snapshot (...)`.
4. **Anything less starts the sandbox as before**, with one `sandbox:` line saying why: no `sandbox.yml`, no broker, nothing kept, a hash that does not match, or an archive that does not unpack.
5. **The finish job builds what is missing** (`sandbox_lookup.py rebuild`). It starts cache.yml (`ecosystem: sandbox`) for this week's missing key, once per key a day (an `agent-cache-build` line on the Runs ledger first). So the first run after a change or a new week builds it, and the runs after start from it.

**The order to turn it on:**
1. the broker with `sandbox` among its ecosystems (`broker/cache.py`);
2. the lab's cache front serving `/<repo>/sandbox/...` (lab-infra `helm/sandbox-cache`);
3. then a company adds its `sandbox.yml`.

Before that, nothing is looked up, and every sandbox starts as before.

## The lab's copy of the code

business.yml `caches.git_mirror` is the company's lab git mirror (the lab's `helm/git-mirror`, docs/git-mirror.md there; #2834): plain bare copies of the company's repositories, kept current on every GitHub event and a 15-minute sweep. A work run's prepare job asks it to fetch the target and wait, then clones from it with no GitHub token (agentlib/gitmirror.py, `work.py clone_target`). When the copy is not current, the mirror is away, or a fetch from it fails, the clone comes from GitHub as before; the log says which. GitHub stays the clone's `origin`: every push goes there. Absent: GitHub, as before. The repository variable `GIT_MIRROR`, when set, is used instead ([setup.md](setup.md)).
