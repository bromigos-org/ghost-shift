# Install your own fleet

This source tree does not include a hosted service, shared account, or preconfigured cluster. You run the fleet on your own computer, with your own GitHub organization and model accounts.

## What you need

- **bromigOS 0.1.8 or later**, Desktop or Server, on an x86-64 computer with hardware virtualization turned on. Fleet setup first shipped in [bromigOS 0.1.8](https://github.com/bromigos-org/bromigOS/releases/tag/v0.1.8). Download it from [bromigos.org/download](https://bromigos.org/download); an installed system gets it with `bromigos update`. The [Fleet setup manual page](https://pkgs.bromigos.org/bromigos/manual/fleet.html) is the full guide to the screens below.
- At least one Claude or GPT subscription for the writers. Local models can join as extra lanes, but a fleet with local models only is not supported yet.
- Your own GitHub organization for the control repository and the GitHub Apps.

Other operating systems are not supported for fleet setup yet. Without bromigOS you can still read the engine and check a configuration with the source-level checks at the end of this page; they don't start a fleet.

## Set up

On bromigOS, open **Settings → Lab → Fleet setup**, or run `bromigos fleet setup`. If you chose **Fleet** in the installer's lab choices, the page opens once after your first login; the installer saves only that choice. The page and the `bromigos fleet` commands below use the same backend, and saving a company does not start services.

1. Create your company using the setup page or `bromigos business init`. Enter your own GitHub organization, control repository, App identities, and provider model aliases. Check GitHub identity before proceeding. An incomplete company is saved as a non-runnable draft. See [new business](docs/new-business.md). This tree's example `business.yml` is engine configuration, not the installer company manifest.
2. Choose an available public runtime version. `bromigos fleet releases --json` lists the versions pinned by your installed OS. Set the company engine version to one listed there. If the catalog is empty, preparation is unavailable: install an OS release containing reviewed public release metadata. Do not substitute an unverified download or assume a source checkout starts a fleet.
3. Review local cluster setup with `bromigos fleet cluster plan --json`. After reading its changes, run `sudo bromigos fleet cluster apply --expected-plan DIGEST --json`, replacing `DIGEST` with that plan's fingerprint. This installs the local K3s prerequisites; it does not activate autonomous work.
4. Prepare the selected runtime and save an explicit deployment request:

   ```sh
   bromigos fleet prepare /path/company.yml --out /path/runtime --json
   bromigos fleet init /path/fleet.json --company-manifest /path/company.yml --runtime-bundle /path/runtime --kubeconfig /etc/rancher/k3s/k3s.yaml --context default --json
   ```

   For a local model, preparation also accepts `--local-endpoint URL`. The endpoint must be reachable from the fleet; select the actual model aliases in your company. Preparation verifies the OS-pinned public archive and compiles the company's configuration.
5. Verify and import your own runner App key before applying:

   ```sh
   bromigos fleet github-app check /path/company.yml --key-file /path/runner.pem --role runner --json
   sudo bromigos fleet github-app import-runner /path/company.yml --key-file /path/runner.pem --role runner --expected-plan DIGEST --json
   bromigos fleet plan /path/fleet.json --trust-local-bundle --json
   sudo bromigos fleet apply /path/fleet.json --trust-local-bundle --expected-plan DIGEST --json
   ```

   Use the fingerprint from the immediately preceding check or plan for each corresponding action. Read all blockers and the exact target before applying. Explicit bundle trust authorizes the locally compiled deployment. The applied request is installed at `/etc/bromigos/fleets/COMPANY_ID.json`; use that path for subsequent operations.
6. In the same setup page, review publication to your own control repository, publish a review PR, and review and merge it. Configure your own agent App credentials, sign in to your selected providers, reconcile provider keys, and run explicit model probes. Model probes may incur provider charges. Source publication, credential setup, and model checks are separate actions.
7. Refresh status and verify the company runner sets, broker, gateway, session store, repository settings, and provider readiness. Start autonomous work only through the separate **Activate scheduler** action after all checks pass. Infrastructure application alone does not activate it.

Coding runners require Kata isolation. Workflows that run on pull requests and pushes (ci, lead, broker, sessions, shell, diagrams, deskview) run on GitHub-hosted runners when the repository is public, so a pull request never reaches a self-hosted runner, and on your own runners when it is private. In a private repository, the Docker-building ones need a Docker-capable self-hosted runner labeled `ghost-shift-docker`, or the custom label set in `CI_RUNNER_DOCKER`; the QA image build, started by hand, needs it in either case. Do not assign those jobs to the minimal coding lane.

For a source-level configuration check, run `python3 scripts/account_source.py --write`, `python3 scripts/plan.py --check`, then `python3 scripts/account_source.py`. These commands check configuration; they do not prove cluster or provider readiness. Follow component Dockerfiles for build dependencies and preserve image digests in your release manifest.

Doctor schedules that inspect chart pins or shipping must explicitly name their own infrastructure repository with `lab_repo`. If schedules name different infrastructure repositories, the engine holds those operations instead of guessing which one to use.

The connections receiver defaults to Vault prefix `fleet/arc`. When migrating an existing installation, explicitly configure `vault.prefix` to its existing path before starting the receiver; changing the default does not move existing credentials.

## Public release maintainers

The public publisher runs only by manual dispatch on this public repository's `main`, with `PUBLIC_RELEASES=true`, on GitHub's hosted runner (`ubuntu-latest`): it needs no runner of yours. Leave `ENGINE_BUILDS=false`: legacy image publishers use a different package layout. Leave `AGENTS_ENABLED=false` until a company's separate readiness checks pass.

Register a repository-specific self-hosted runner with Docker/buildx, Git, gzip, Python 3.13 or later, and GitHub CLI. Set `CI_RUNNER` and `CI_RUNNER_DOCKER` to that runner's label (or use separate general and Docker pools). Defaults are `ghost-shift` and `ghost-shift-docker`; a private repository never falls back to a hosted runner, and a public one uses hosted runners for pull request and push jobs. Company ticks require `AGENT_LANE`; writer/reviewer dispatches require their explicit runner inputs.

Dispatch **Public release** with an unused `major.minor.patch` version. It archives the exact public commit, builds broker and sessions from that checkout, signs and verifies both immutable image digests with GitHub OIDC, and attaches the source archive plus `channel.json` to the versioned release. The catalog records the public source commit and archive SHA-256. Maintainers must make both `ghcr.io/bromigos-org/ghost-shift` packages public and independently verify anonymous digest pulls and release downloads before distributing the catalog. A successful local build does not prove package visibility or signing.
