# The lab's pin bot

The lab pins every image it runs by commit and digest, in its infrastructure
repository, and Argo CD deploys what that repository's default branch says.
Its "Lab follows main" bot (the lab's `lab-follows-main.yml` and
`scripts/pins/`) moves those pins to each image's newest build on its source
repository's main branch, in one pull request, every 15 minutes. A person
merges it. This page is the engine's side: the GitHub App the bot writes
with, how the owner makes it, and how the bot gets its tokens. The bot itself
is documented in the lab's repository (`docs/OPERATIONS.md`, "Lab follows
main").

## The App

A third GitHub App of the company, beside the egress App
([connections.md](connections.md), "The egress App") and the events App
([events.md](events.md)):

| | |
|---|---|
| Permissions | Contents: write, Pull requests: write, Metadata: read. Nothing else. |
| Webhook | none (inactive), no events |
| Installed on | the lab's infrastructure repository alone (Only select repositories) |
| Entries | `generated/<company>/github-lab-pins-app-id`, `-key`, `-installation`, field `value`, create-only |

The owner makes it with one command, from any computer on the lab's private
network, and two clicks on GitHub:

```bash
bromigos connect github --company <name> --lab-pins
```

**Create GitHub App** (the command's page posts the App's manifest), then
**Install**, choosing **Only select repositories** and the one repository the
lab's settings name (`connect.businesses.<name>.github.labPinsRepository` in
the lab's session-store chart). The connections receiver converts GitHub's
code and writes the App's id, its private key and its installation id
straight into the lab's secret store, each the moment it is known,
create-only: the key never passes through anyone's disk or terminal, and no
existing App's key is copied. `--check` writes nothing and says whether the
receiver may make each entry. An App the lab holds already is never made
again: installed, nothing starts; not installed, the command opens its
install page.

The receiver refuses an App whose permissions are not exactly those three,
or that another account owns.

## The tokens

The pin workflow runs on the lab's own runners and holds no credential. Each
round it asks the company's broker, with the identity token GitHub signs for
its job (audience: the broker's), for two installation tokens:

    POST /v1/lab-pins/token   Authorization: Bearer <the pin workflow's OIDC token>
    -> 200 {"repository", "write_token", "write_expires_at", "read_token", "read_expires_at", "reads"}

| Token | App | Repositories | Permissions |
|---|---|---|---|
| `write_token` | the lab-pins App | the infrastructure repository alone | Contents: write, Pull requests: write |
| `read_token` | the events App | the configured source repositories (`reads`) | Actions, Checks, Contents, Metadata, Pull requests: read |

Both are minted for that round and never kept. GitHub's answer is checked:
each token is for exactly the repositories asked for, on the configured
owner's account, with exactly the permissions asked for; anything else is a
503 and no token.

Who may ask: the configured repository (its id, its owner's id and its name),
on its default branch, the configured workflow file (and not called from
another), started by its schedule or a dispatch, on a self-hosted runner, in
no environment; each identity token once. Anything else is the one fixed 403.
The broker's configuration (`BROKER_LAB_PINS_CONFIG`, JSON):

```json
{"business": "example", "repository": "example-org/lab", "repository_id": "…", "repository_owner_id": "…",
 "default_branch": "master", "workflow": ".github/workflows/lab-follows-main.yml",
 "reads": ["example-org/engine", "example-org/app", "example-org/lab"]}
```

No file: no route (404).

## The clock

GitHub's schedule can lag for hours (the fleet keeps its own heartbeat for
the same reason), so the broker is the bot's clock too: every 15 minutes its
pin keeper sends the infrastructure repository a `repository_dispatch` of
type `lab-follows-main`, with a lab-pins App token minted for that one call
(Contents: write, which GitHub asks for a dispatch). The round it starts asks
for its two tokens as above (`repository_dispatch` is one of the events the
route answers). One JSON line per dispatch (`lab_pins_keeper`), never the
token. No configuration: no keeper; no App yet: it says so and waits. The App's files are in `BROKER_LAB_PINS_APP_DIR/<business>`
(`github_app_id`, `github_app_installation_id`, `github_app_private_key`),
the events App's in `BROKER_EVENTS_APP_DIR/<business>`. The receiver asks
the broker whether it holds the App (`POST /v1/github/held`, `"kind":
"lab-pins"`) before it offers Create.
