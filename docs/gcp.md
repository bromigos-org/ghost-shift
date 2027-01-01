# A company's own Google Cloud identity

**What it is for.** A company's agents (its ghosts, its scheduled jobs, the lab's own trusted jobs) work on the company's Google Cloud project as a **service account of that project**, never as a person. Before this, anything that needed Google Cloud was done with the owner's own sign-in, which expires, and which agents and builder sessions must never use. Now nothing of a person's sign-in is involved after one setup command, and nothing is stored: no key, no refresh token.

Built in agents `broker/gcp.py` (the identity, its acts and its ledger), `scripts/gcloud_wrap.py` (an ordinary gcloud read in a ghost's shell) and the `ghosts` tool's `gcp`; in the lab's repository, the broker's chart (its own Kubernetes service account and the projected token) and each company's file `helm/agent-broker/gcp/<company>.json`; in bromigOS, `bromigos connect gcloud` (the one-time setup).

## How the lab gets a token, with no key and no sign-in

```
broker pod ── projected token (k8s SA agent-broker, audience = the company's provider, 1 h, kubelet-renewed)
   │
   ├─▶ sts.googleapis.com/v1/token                 token exchange: the projected token → a federated token
   │     the company's workload identity pool `bromigos-lab`, OIDC provider `<company>-broker`,
   │     given the cluster's PUBLIC signing keys (JWKS uploaded with the provider: no discovery endpoint,
   │     so nothing of the lab is reachable from outside), condition: the subject is exactly
   │     system:serviceaccount:<broker namespace>:agent-broker
   │
   └─▶ iamcredentials.googleapis.com …:generateAccessToken
         on the company's service account `bromigos-lab-operator@<project>.iam.gserviceaccount.com`,
         allowed only because the company bound roles/iam.workloadIdentityUser on that service account
         to exactly that principal (never a role on the project for the principal itself)
         → an access token of at most an hour, in the broker's memory only
```

- The cluster signs the projected token (k3s's service-account issuer, `https://kubernetes.default.svc.cluster.local`). Google checks the signature against the keys uploaded with the provider, the audience (the provider's full name) and the attribute condition (the subject). A token of any other Kubernetes service account, or one made out to another audience, is refused by Google.
- The broker's pod has no Kubernetes API token (`automountServiceAccountToken: false`): only the projected file, at `/var/run/secrets/gcp/<company>/token`, read on each exchange.
- The broker keeps each access token until five minutes before it ends, per company and scope, in memory. A restart mints new ones.
- **Key rotation.** If k3s's signing key changes, Google refuses the exchange until the provider has the new public keys. The broker reads which key signed its own projected token (the `kid` in its header, a public name) and the shift doctor compares it with the key ids recorded when the company was connected (`jwks_kids`): on a mismatch it files a ticket ([shift-doctor.md](shift-doctor.md), check `gcp`): re-run `bromigos connect gcloud` for a company the lab set up, or send the new public JWKS (`kubectl get --raw /openid/v1/jwks`) to a company that keeps its own Terraform (`managed: external`), which updates its provider by pull request.

## Who uses it, and how

| Who | How | What they get |
| --- | --- | --- |
| The broker itself (the events' Pub/Sub puller, the acts) | `gcp.access_token(business, scopes)` in the broker's process | a token that never leaves the broker |
| A ghost at work, or a scheduled job's model, holding a session grant of a company with an identity (the grant file says `gcp: true`) | the `ghosts` tool's `gcp` (acts and typed reads), and in the shell `python3 <control>/scripts/gcloud_wrap.py <gcloud args>` (ordinary gcloud reads) | acts and reads the broker makes; for gcloud, a read-only token of 15 minutes for exactly that one command |
| The lab's trusted jobs (the events' alerts) | `gcp.act(business, verb, target, args, actor)` in the broker's process | the same acts, logged with the actor |

**Ordinary gcloud, and why a token rather than a proxy.** gcloud is large and talks to many APIs, so a ghost runs the real gcloud. The wrapper asks the broker (`POST /v1/session/gcp/token` with the grant and the command's arguments); the broker checks the command (a group the company lists, a read verb, none of the founders' areas, no flag that changes who acts or where), mints a token with the scope `cloud-platform.read-only` for 15 minutes, logs the group and verb, and answers. The wrapper writes the token to a file of mode 600 in a directory of its own, runs `gcloud … --access-token-file=<it> --project=<company's>` with an empty gcloud configuration of its own and none of the machine's Google variables, and removes both when gcloud ends.

What makes it safe is Google's own rule, not the wrapper: **a read-only-scoped token cannot call a write method, whatever roles the service account has.** The command check is the record and the guide; a hijacked ghost that keeps the token and calls the APIs itself can read, for 15 minutes, what the service account can read, and nothing more. A company that reads logs (below) must give gcloud another identity (`client_service_account`, without the log view), so a token that leaves the broker never reads a log. Proxying every API call through the broker would have meant writing a gcloud of our own; a read-only token is simpler, and Google enforces it.

**Acts and typed reads go through the broker.** Every change, and every read that could touch something sensitive, is an act the broker makes itself, field by field (`gcp.py` `VERBS`), so the token that can write never leaves the broker:

| Act | Fields (`target` is the resource's short name) | What it does |
| --- | --- | --- |
| `rollback_revision` | service; `region`, `revision` (a revision of that service) | all of the service's traffic to that revision |
| `shift_traffic` | service; `region`, `split` {revision or `LATEST`: percent}, adding up to 100 | a traffic split |
| `scale_service` | service; `region`, `min_instances`, `max_instances` | within the company's caps (`max_instances`, `max_min_instances`); more is the founders' decision |
| `restart_service` | service; `region` | a new revision with the same settings (only the label `bromigos-restarted` changes) |
| `run_job` | Cloud Run job; `region` | starts one execution |
| `set_error_group_status` | error group id; `status` OPEN, ACKNOWLEDGED, RESOLVED or MUTED | Error Reporting |
| `set_alert_policy_enabled` | policy number; `enabled` | an alert policy on or off |
| `pause_scheduler_job`, `resume_scheduler_job`, `run_scheduler_job` | Cloud Scheduler job; `region` | Cloud Scheduler |
| `publish_event` | topic (one the company lists); `data`, `attributes` | one message to the company's own topic |
| `billing_costs` (read) | `days` 1-90, `top` 1-50 | cost per service and SKU: one fixed BigQuery query against the company's billing export table, the window and project as query parameters, at most 2 GB billed. No SQL from anyone |
| `run_errors` (read, an opt-in) | a service or empty; `hours` 1-72, `limit` 1-100 | Cloud Run errors through an ERROR-only log view the company made: service, revision, location, time, severity, a hash of the message and 200 characters of it with emails, addresses, phone-like numbers, tokens and query strings removed |
| `search_console` (read) | `days` 1-90, `by` page, query, country, device or date, or a list of two (`["date", "query"]`: each query by day), `top` 1-1000 | Search Console's clicks, impressions, click rate and position for the company's property (`search_console.site`, with the service account added to it as a restricted user), for the growth research; the token's scope is `webmasters.readonly` |
| `traces` (read) | a service or empty; `hours` 1-24, `limit` 1-1000 traces | Cloud Trace's root spans as latency per service and endpoint: count, p50, p95, max. An endpoint is the span's name with its query string cut, ids and numbers as `:id`, and personal data out |
| `image_cves` (read) | `min_severity` (default high), `limit` 1-1000 | Artifact Registry images' vulnerabilities from Container Analysis, as findings in the security ghost's shape (`scripts/agentlib/security.py` `finding`: the same twelve fields and the same id), kind `image`, with the fixed version when there is one |
| `scc_findings` (read) | `min_severity` (default medium), `limit` 1-1000 | the project's active Security Command Center findings (muted ones left out), as the security ghost's findings: kind `config` for a misconfiguration or vulnerability, `settings` for the rest |
| `secret_ages` (read) | none | Secret Manager **metadata only**: each secret's name, when it and its newest enabled version were made, its rotation schedule. Never a value (the desk never calls `:access`, and the role cannot). A secret with no new version for `secrets.stale_days` (default 365) and no rotation schedule is stale: a rotate step for the founders, and a shift doctor ticket on their lane |
| `gke_health` (read) | none | each GKE cluster's status, versions, node pools' status and size, and its conditions' codes; nothing inside the clusters |
| `error_groups` (read) | a service or empty; `hours` 1, 6, 24 or 168, `limit` 1-100 | Error Reporting's groups through the broker's own identity, most first: each group's id, count, first and last seen, services and resolution, and its representative message scrubbed (emails, tokens, keys, ids, addresses, numbers) and cut to 300 characters. Error text can carry customer data, so a company whose logs are kept from its tokens (`logs: true`) may not list `error-reporting` in `gcloud.groups`: its errors are this read and `run_errors` alone |
| `outside_users` (read) | none; `days` 1-60 (default 14) | The platform's daily count of people outside the companies who used their apps (platform `functions/src/outsideUsers.ts`, goal O16): each day's end and its number, from the one Cloud Monitoring metric `custom.googleapis.com/bromigos/outside_daily_users`, with the `roles/monitoring.viewer` the company already gives. The platform counts in production and writes only the number, so no account reaches the lab. The goal keeper's observe job reads it through `POST /v1/usage/outside` |
| `paying_customers` (read) | none; `days` 1-60 (default 14) | The platform's daily count of paying customers (platform `functions/src/payingCustomers.ts`, goal O18): live Stripe customers outside the companies with a charge that succeeded and was not fully refunded in the year before each Pacific day's end. Each day's end and its number, from the one Cloud Monitoring metric `custom.googleapis.com/bromigos/paying_customers`, with the same `roles/monitoring.viewer`. The platform counts in production with its own live key and writes only the number, so no Stripe key, customer, email or card reaches the lab; test-mode data is never written. No point is no count, never 0. The goal keeper's observe job reads it through `POST /v1/usage/paying` |
| `edge_reads` (read) | none | load balancers, certificates (Compute and Certificate Manager) with days left, DNS zones; a certificate within 21 days is a shift doctor ticket |

- **Never acts:** billing and budgets, IAM and service accounts, secret values, deleting data or projects, anything that raises cost past the company's caps. The broker refuses them by name with "the founders' decision" (a decision card, never an act). The service account has no role that could do them either.
- **Infrastructure:** creating or changing infrastructure goes through the company's infrastructure as code (a Terraform pull request to its infra repository, which its pipeline applies). The broker refuses such a verb and says so.
- **Caps and the record.** The company's acts switch (`acts.switch`), its verbs (`acts.verbs`), its regions, its topics and its acts per day (`acts.per_day`, UTC days) are the lab's configuration. A grant makes at most 10 acts and asks at most 200 gcloud tokens. Each act is a line in the ledger (`gcp_acts.jsonl` in the broker's state directory, mode 600) before it is sent and another after, read back at start so a restart keeps the day's count; without a state directory no act changes anything. A key makes an act happen once: the same key again is the first answer. An act a ghost makes is recorded on its session (a `ghost.report`: "Google Cloud: sent all of api's traffic to api-00041-abc (us-central1)."), and the shift doctor sees the day's count. The broker's log has the company, the act, its target, the status and the actor; never a token, a log line or a resource's words.

## What the company sets

A company's file in the lab's repository (`helm/agent-broker/gcp/<company>.json`) is both what `bromigos connect gcloud` sets up and the broker's configuration (`gcp.json`, `BROKER_GCP_CONFIG`). Its `broker` part:

| Key | Says |
| --- | --- |
| `project`, `project_number`, `pool`, `provider`, `service_account` | the identity (the command fills the number and the account) |
| `managed` | `lab` (set up by `bromigos connect gcloud`) or `external` (the company's own Terraform) |
| `held` | true until the owner has run the setup: the routes then answer "not connected yet" |
| `jwks_kids` | the cluster's key ids the provider was given (the command records them) |
| `gcloud.tokens`, `gcloud.groups` | whether its agents may run ordinary gcloud reads, and which groups (default run, monitoring, error-reporting, scheduler, pubsub, builds; never iam, secrets, billing, projects, logging) |
| `logs`, `log_view` | the logs opt-in: off by default, because logs can hold customer data. On, it names an ERROR-only log view the company made, read only through `run_errors` |
| `billing.table` | the billing export table for `billing_costs` |
| `secrets.stale_days` | when a secret counts as stale for `secret_ages` (30-3650, default 365) |
| `search_console.site` | the Search Console property for `search_console` (`sc-domain:<domain>` or `https://<host>/`) |
| `reads` | which typed reads are on |
| `acts` | `switch`, `per_day`, `verbs`, `regions`, `topics`, `max_instances`, `max_min_instances` |

Its `roles` part is what the service account may do in Google, which the setup command grants and reconciles. Bromigos's:

- **Read** (predefined roles on the project): `roles/monitoring.viewer`, `roles/errorreporting.viewer`, `roles/run.viewer`, `roles/cloudbuild.builds.viewer`, `roles/cloudscheduler.viewer`, `roles/pubsub.viewer`, `roles/compute.viewer`, `roles/dns.reader`, `roles/certificatemanager.viewer`. No `roles/logging.viewer`, no data roles (Firestore, Storage objects, Cloud SQL data, BigQuery data beyond the billing export), so no customer data.
- **Act** (one custom role per company, `bromigosLabOperator`, made by the command from the listed permissions): Cloud Run services' and jobs' get, list and update, revisions get and list, jobs run, executions get, list and cancel; alert policies and uptime checks get, list and update; Error Reporting group metadata get and update; Pub/Sub topics get, list and publish; Cloud Scheduler jobs get, list, pause, resume and run. No create, no delete, no IAM, no secret, no billing.
- **Second read set** (for the reads above): `roles/cloudtrace.user`, `roles/containeranalysis.occurrences.viewer`, `roles/securitycenter.findingsViewer`, `roles/secretmanager.viewer` (metadata: names, versions' states and times; it holds no `versions.access`), `roles/container.clusterViewer`.
- **Runtime accounts** (`roles.run_as`): restart and scale make a new Cloud Run revision, which Google allows only to whoever may act as the service's runtime account. `bromigos connect gcloud` gives `roles/iam.serviceAccountUser` on each listed runtime account; `auto` means every runtime account the company's Cloud Run services and jobs use now, except the project's default compute account, which is given only when the file names `default-compute` (it often holds Editor: acting as it is acting as Editor, so it is a founder's explicit choice).
- **Billing**: the billing export dataset only (`roles/bigquery.dataViewer` on that dataset and `roles/bigquery.jobUser` on the project), when the company has an export; billing at the billing-account level (`roles/billing.viewer`) is a separate, flagged step the command prints and does not take, since it sees every project on the account.
- **Pub/Sub subscriptions**: `roles/pubsub.subscriber` on the named subscriptions only (`roles.subscriptions`, and each `roles.events` subscription).
- **The event bus** (`roles.events`): `[{topic, subscription, sender: monitoring | gmail | meet, channel: true | false}]`. The command makes each topic and pull subscription (7 days' retention, a 60-second ack deadline, never expiring), gives publish on the topic to the sender alone (Cloud Monitoring's notification agent `service-<project number>@gcp-sa-monitoring-notification.iam.gserviceaccount.com`, `gmail-api-push@system.gserviceaccount.com`, or for a call's notices `meet-api-event-push@system.gserviceaccount.com`, with the Workspace Events API turned on), the service account subscribe on the subscription, and, with `channel: true`, one Pub/Sub notification channel to the topic. These are made with the owner's own sign-in in this run; the service account gets no permission to create or grant any of them. The broker then keeps the alerting policies wired to the channel ([events.md](events.md#what-the-system-sets-up)) with what it already holds.

**Seeing and changing it.** `bromigos connect gcloud --company <company> --project <project> --show` lists, with the owner's own gcloud, what the identity may do now (its project roles, its custom role's permissions, who may act as it). To change it, change the company's file in the lab's repository and run the command again: it grants what is missing and removes what the file no longer lists, after a dry run that says each change.

## The one-time setup

The owner, once per company, with his own Google Cloud admin sign-in on his own computer (the only time a person's sign-in is used):

```sh
PROJECT=example-project   # the company's Google Cloud project id, as the Cloud console's project picker shows it
bromigos connect gcloud --company bromigos --project "$PROJECT"
```

It reads the company's file from the lab's repository and the cluster's issuer and public keys from the lab (`kubectl get --raw /openid/v1/jwks`, read-only), prints every change as a dry run, asks, then makes them with the owner's gcloud: the APIs it needs (IAM, IAM Credentials, STS), the pool, the provider with the uploaded keys and the subject condition, the service account, its roles and custom role, and the one `roles/iam.workloadIdentityUser` binding for the broker's principal. Then it records the project number, the service account and the key ids in the company's file, sets `held` to false, and opens the lab's pull request; once merged, the broker's pod gets its projected token and the identity works. Run again, it changes only what differs.

A company that keeps its own Terraform makes the same pieces there and fills its file by hand from its outputs, with `managed: external`.

## What does not hold, plainly

- A hijacked ghost can read, for 15 minutes per token and through any API, what the service account (or its `client_service_account`) can read. That is why the read roles are short and hold no customer data, and why logs need their own identity.
- It can spend its grant's acts (at most 10, and the company's day) on junk inside the listed verbs and caps. Each is in the ledger and on its session, and each is reversible by the same act (traffic, scaling, a status, a switch).
- Whoever can change the broker's chart or image in the lab can act as every company's identity within its roles, as for every other credential the broker holds.
- The record of a gcloud read is the broker's log line (group and verb). Google's own audit logs record the service account's calls too, when the company turns on Data Access audit logs.
- Builder sessions on the workstation have no path yet: a builder runs gcloud in a ghost's shell, or asks the broker's acts through a ghost, until a builders' identity exists in the account system.
