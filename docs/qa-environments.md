# Independent acceptance environments

The trusted `board` and `flutter` profiles prepare dependencies independently of
writer output. Only commands beginning with `flutter ` or `cd board/web &&` select their mapped profile. Runs with no matching checks keep their original sandbox. Mixed commands require separate sandbox and prepared-container jobs; they must remain unavailable until that aggregation is implemented. Never execute acceptance code directly on a Docker-capable host. QA verifies the retained source archive, recomputes a key from the
profile, reviewed recipe, architecture and exact manifest bytes, and accepts only
a matching immutable OCI image. Acceptance runs offline as the runner's nonroot
UID with dropped capabilities and only the clean checkout mounted. It neither
mounts the Docker socket nor reuses the writer's HOME or node_modules. The Docker
runner supplies the resource limit; no smaller nested limit is introduced.

## Publish and activate a profile

Run the **QA environment** (`qa-environment.yml`) workflow on the engine's default
branch with `profile: board|flutter` and `source_sha: <full reviewed commit SHA>`.
`projects.yml` must map the profile to exactly one repository. The existing App
installation must already grant contents read there; the publisher does not
expand that installation. The workflow requires the existing agents environment,
`AGENTS_ENABLED=true`, and the existing Docker-capable self-hosted lane selected
by `CI_RUNNER_DOCKER` (default `ghost-shift-docker`).

The single job verifies that the SHA exists in that repository and reads only
fixed manifests through the scoped App identity. Its bounded private bundle stays
local to the job: it is never uploaded as an artifact. The build revalidates the
bundle hash, source/run/engine provenance, recipe and preparation key. Fixed
recipes install pinned official toolchains and locked public dependencies;
npm lifecycle scripts are disabled. Target source is never executed on the host.
BuildKit mounts manifests only during a build step; manifests are removed in the
same layer, preventing private manifests from entering a public image layer.
Build children receive no GitHub/registry token and an empty Docker config.

Only the push step receives the job's packages-write token. It publishes
`ghcr.io/<owner>/agent-qa-<profile>:key-<key>`, obtains the registry manifest digest,
and pulls that digest with an empty Docker config. Architecture, profile, recipe
and key labels must match. Public package visibility is an operator prerequisite:
a private package fails this anonymous verification and produces no activation
receipt. The operator must review the sanitized job summary before pinning the
returned digest in the mapped project's `qa_image`. There is no automatic pin.
The summary records source SHA, engine SHA, run, bundle hash, recipe hash, key and
registry digest. Private local preparation files are cleaned on success/failure.

For local recipe validation only:

```
PYTHONPATH=scripts python3 -m agentlib.qa_prepare build PROFILE CLEAN_CHECKOUT NEW_OUTPUT_DIRECTORY
```

This produces a local image ID, not a published registry digest. It cannot satisfy
production activation until the publisher's anonymous digest verification passes.

## Lifecycle and failure handling

An unchanged lock/profile/recipe reuses the pinned digest on every replay. A
changed manifest, lock, architecture or recipe requires a newly published matching
profile. This implementation does not schedule a build automatically. Missing or
mismatched preparation is `unavailable`; its receipt names the profile, computed
key, saved source SHA and exact publisher operation. Saved work remains available
for bounded review retries instead of being sent to a writer to rewrite. The
operator must publish and pin the matching profile before retrying. Invalid
manifests must first be corrected; a preparation key is unavailable until valid.

Once preparation succeeds, a failing acceptance command remains a test failure.
Container cleanup errors are reported separately and cannot erase its verdict or
artifact. A root runner UID is rejected before image acquisition.

Images are intentionally reusable, not built/uploaded per writer round. Retain
only active profiles and any deliberately selected rollback image; registry
retention is an operator responsibility. Fresh ephemeral Docker runners may
still download the image again. These toolchains are multi-GB; digest reuse avoids
rebuilding and uploading, not the cost of cold pulls. This workflow uses only the
existing self-hosted Docker lane and does not enable paid hosted runners.

## Two-phase rollout

Land publisher, profile metadata and preparation modules first, without the
work.py/work.yml execution integration. Publish both profiles from that default
branch and obtain successful anonymous-pull receipts. Only then land execution
integration together with the two exact `qa_image` digests. Never activate the
execution integration using an unpublished or placeholder image. This ordering
keeps existing QA behavior until both profiles can actually be acquired.

## No running product

An acceptance environment runs the contract's `check:` commands offline; it serves no address. The user session, which tries a user-facing change in the running product with a browser before merge ([how-it-works.md](how-it-works.md#the-user-session)), therefore needs a project's own `try_url` (a deployment of each change) and reports "not run" without one.
