# Configure another business

## On bromigOS

On bromigOS 0.1.8 or later, create your company in **Settings → Lab → Fleet setup** (`bromigos fleet setup`), or from a terminal with `bromigos business init FILE`. Enter your own GitHub organization, control repository, App identities, and model aliases. The company manifest is separate from this tree's `business.yml`: Fleet setup renders the engine configuration from it. An incomplete identity stays a non-runnable draft. Keep GitHub App private keys and provider credentials outside the manifest. The steps after that are in [INSTALL](../INSTALL.md) and the [Fleet setup manual page](https://pkgs.bromigos.org/bromigos/manual/fleet.html).

## Editing the engine configuration directly

The example `business.yml` describes the engine's settings. Replace the company name, organization, control repository, bot login, owner login, runner labels, model aliases, gateway URL, and timezone with verified values for your company. Do not reuse another installation's identities or secret references.

The example uses account brokerage and self-hosted runners. Configure your own broker and gateway deployment, separate author/reviewer model access, and isolated worker namespaces. Check [setup](setup.md) and [security](security.md) for the engine contracts. Docker image-building jobs use a separate self-hosted Docker runner as described in [INSTALL](../INSTALL.md).

Review `policy.yml` with your owner. The example disables the lead's autonomous starts. Adapt or remove the example schedule before activating anything; its prompt is read-only, but running a model can still consume your provider allowance.

Validate with `python3 scripts/plan.py --check`. Before starting work, verify your actual infrastructure, provider sign-in, model probes, GitHub permissions, and repository configuration through the fleet readiness checks.
