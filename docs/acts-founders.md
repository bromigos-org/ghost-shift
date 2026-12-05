# Letting the agents make things, for founders

Your product can make things (images, videos, drafts). This page is how you let your company's scheduled jobs and ghosts use it, with a budget you set and a stop you can pull at any time. It takes four decisions and one secret. The full reference is [tools.md](tools.md).

**Where you will set it: Connections.** Each business gets one Connections place, on the board, the phone and the desktop (being built now). Each of your product's connections shows there with its acts, its **Budget**, its **Cap per act** and **Cap per run**, and two switches, **Make things** and **Post outside**, plus a **Stop** for everything at once. Until that place ships, **these same settings are set in the lab's configuration** (the broker's admin configuration for your business, by a pull request your session or the coordinator writes); this page gives both names.

- You decide what they may make, and how much they may spend.
- The secret stays in the lab's secret store; no model ever sees it.
- Every spend is recorded, and the cap is a hard stop.
- Nothing goes out to the world (posting, scheduling, boosting) unless you switch that on too.

## 1. Give the agents an account

In your product, make an account (or use an admin account) for the agents and give it a **prepaid balance**: the wallet is a second hard cap, under whatever the broker allows. Then make a token for it:

- a personal access token, if your product's command-line tool signs in with one;
- or an OAuth client (client id and secret) with only the scopes it needs, if your product's MCP server uses those.

## 2. Put the secret in the store

Write it into the lab's Vault, at the path for your business and the connection's name (pick a short name, for example `studio`):

| What | Vault path | Field(s) |
| --- | --- | --- |
| a token | `example-secrets/fleet/arc/admin/<business>-<connection>` | `token` |
| an OAuth client | `example-secrets/fleet/arc/admin/<business>-<connection>` | `client_id`, `client_secret` |

Until it is there, everything below is refused with a plain reason, and nothing is spent.

## 3. Say what they may make, and how much

The four decisions, by the names Connections will show (and, today, the lab configuration's key for each, in the broker's admin configuration for your business: `helm/agent-broker/instances/<business>.yaml` in the lab's repository for a business with a broker of its own):

1. **Acts** (`acts`). Each is one call of your product: what it is called, which fields the agents may set, and their limits (which models, how long a prompt, how many seconds, which aspect ratios), and anything the agents may not choose (for example the project every piece is filed into). Anything outside the limits is refused before a cent is held. Keep the list short: generation first.
2. **Budget**, **Cap per act**, **Cap per run** (`budgets`), per connection: an amount per day, week or month in your time zone, in credits or a currency; the most one act may hold; the most one run may spend.

   ```json
   "budgets": {"studio": {"unit": "credits", "period": "month", "amount": 5500, "per_act": 300, "per_run": 600}}
   ```

3. **Make things** (`acts_switch`): on to start. Off, nothing is made.
   **Per connection** (`connection_switches`): turn on only the connections you want, `{"studio": "on", "content_drafts": "off"}`. A connection you leave out stays off. The stop still stops every one of them at once. Leave the map out and the one switch above decides for all of them.
4. **Post outside** (`outward_switch`): leave it off unless you want the agents to publish, post, schedule or boost by themselves. Off, an act that goes outward is refused, and posting stays yours.

If your product can price a request before it runs (a quote or a `--cost-only`), name it: the broker then holds exactly that price before each call. If it cannot, the broker holds the per-act cap.

## 4. Choose who may ask

- **A scheduled job**: list `admin-create` (beside `admin-read`) and `may_create: 1` to `8` in its file (at most 8 acts a run; your budgets cap what they cost). Its digest then says what it made and what it cost.
- **A ghost on one ticket**: put the label `agent-may-create` on the ticket yourself. Its session then shows what it made and what it cost.

## Stopping it

**Stop**, one command, any time: `bromigos ghosts acts stop --company <business>` (and `acts start` to go on). It goes through the lab's receiver to **`example-secrets/fleet/arc/admin/<business>-stop`, field `acts_stop`**, which the lab mounts beside the admin client; within a few minutes (the lab's secret store copies it, then the broker reads it before every act) every act of your business is refused, with no restart, and the command waits until the lab itself reports it stopped. Writing that entry by hand does the same. Turning **Make things** off does the same, more slowly (a configuration change).

## What you will see

- On each digest of a job that spent: what it made, what it cost, and the month's total.
- On the ghost's session: one note per thing made, with its link and cost.
- From the shift doctor: a warning at 80% of the budget; acts refused for the budget; an act held because your product charged more than it quoted (held for the rest of the period, for you to check against the product's bill).
- In Connections, when it ships: "spent X of Y this month" per connection, beside its budget (it needs a change to the session store, which is next).

## What it never does

- Spend past the budget, the per-act cap or the per-run cap: the broker reserves before every call, under one lock, and refuses at the cap.
- Raise a budget or switch anything on: only a change to the configuration does that, and the system never files one for itself.
- Hand your token to a model: the broker makes every call itself.
