# Sandbox caches

Every ghost run starts cold: its sandbox downloads the repository's dependencies, and the pinned model CLI, from the internet, through the lane's egress proxy. The tests job that runs before the gate has no network at all, so a repository whose tests need installed dependencies can't use it yet. A **sandbox cache** fixes both. It is a repository's dependency store, built once from its lock file and kept in the lab. A sandbox fetches it instead of downloading the same packages again.

What is built so far (slice 1): the caches are built, checked and kept. Sandboxes don't read them yet. That is slice 2, through the business's cache front in the lab (the lab's `docs/sandbox-cache.md`).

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

## How one is built (`cache.yml`)

Started by hand for now (the engine dispatches it in slice 2), with `repo`, `ecosystem`, `dir`, `arch` and the lane's `runner`. The repository must list the cache in `projects.yml` (a closed file, so a person decides):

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

## The broker's routes (`broker/cache.py`)

Only a job of the business's `cache.yml` (environment `agents`, dispatched, on the lab's runners) can call these, each with an identity token used once:

- `POST /v1/cache/status` `{repo, ecosystem, arch, key}` → `{"exists": bool}`.
- `POST /v1/cache/upload` `{repo, ecosystem, arch, key, sha256, bytes}` → a PUT of that one object, signed for 15 minutes. It answers 409 if the key has a manifest.
- `POST /v1/cache/commit`, the manifest → written once the archive is in the bucket at its declared size. It answers 409 if one exists.

Configuration: `BROKER_CACHE_CONFIG` (the object storage's in-lab address, its region, and per business its bucket and largest archive) and `BROKER_CACHE_DIR/<business>/s3_access_key`, `s3_secret_key`. Without the file, the routes answer 404.
