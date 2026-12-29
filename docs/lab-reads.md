# What the lead and the ghosts may read of the lab

Status: decided on 2026-12-22 and being built, off until it is proven. It changes who can read what, so it was reviewed as a trust change before any code.

When a ticket stops because something in the lab broke, the lead decides from the ticket's words alone, and a ghost on an ordinary shell guesses. Neither can see that an application is not synced or why a pod restarts. A person-run session looked those up. Ghosts can do it today only on tickets labelled `lab`, with a cluster login in the shell. That older way stays as it is for now, outside this door and its limits ("The older way"). This gives both one door to the same few reads, with no cluster login in either place.

## In short

- **One server, `lab-read`, holds the only cluster login on this path.** It gets and lists in named namespaces. It has no Secret, no ConfigMap, no exec, no port-forward and no write. The server itself never follows a log; a stolen login could, in the 3 namespaces.
- **One door in front of it, the account broker.** The lead asks on the port it already uses (`POST /v1/lead/lab/read`). A ghost's run asks with the session grant it already has (`POST /v1/session/lab/read`). The body and the answer are the same.
- **Four questions:** applications, pods, warning events, and a log. The first three hold no free text. **A ghost's run has four more:** one pod described, one application's unwell objects, a metric, and the alerts that fire ("What only a run may ask").
- **A log is masked and cut in the lab,** before it goes anywhere.
- **Every read is recorded** with the ticket it was for. Off for every company until its broker's configuration says otherwise.
- **What is in is listed by namespace. A new namespace is out** until someone adds it.

## Why a server of its own

| Option | Why not, or why |
| --- | --- |
| A cluster login in the lead's pod or a ghost's shell | Both read text strangers can write. A login there is a login next to that text |
| A cluster login for the broker | The broker holds every account's token. It should parse no pod's output with a cluster login beside those tokens |
| More routes on the lab's `lab-verify` | It promises that a log is never echoed, only whether a string is there. Others rely on that promise |
| Loki through the read-only front | One address serves every namespace, so the wall would be a query string we build |
| **`lab-read`, asked only by the broker** | The login sits alone, and Kubernetes itself enforces the namespaces |

`lab-read` takes the shape of the lab's `helm/lab-verify`: one Python file, read-only root, RoleBindings and never a ClusterRoleBinding, and lists that the chart's tests pin.

## The four questions

`{"schema": 1, "op", "args", "for"}`. `for` is the ticket, `<repo>#<n>`. A run leaves it out: its grant names its ticket.

| `op` | Arguments | Answer |
| --- | --- | --- |
| `apps` | none | the applications the caller may see (below): name, sync, health, revision, phase, since when |
| `pods` | `namespace` | pods not ready or restarted in the last day (`trouble`), and in the namespaces of the first row below the others too, at most 40, those in trouble first: name, `trouble`, phase, and per container name, ready, restarts, last reason, exit code |
| `events` | `namespace` | the warnings seen in the last hour: reason, kind of object, and how often since each began (Kubernetes keeps no count by the hour) |
| `log` | `namespace`, `pod`, `container`?, `previous`?, `since_minutes` (at most 60) | `{"lines": [...], "cut", "masked"}`: at most the last 200 lines and 16 KB, whether some were cut, and how many things were masked |

The first three hold no message of any kind: an event's message or a condition's can quote a probe's output or a rendered value. Every word is one of a closed list in the server: sync, health and phase, about 40 known reasons (`CrashLoopBackOff`, `OOMKilled`, `FailedScheduling`), kinds. A reason that is not on it is `other`. The rest is numbers, times and commits. The names of pods and containers are the open fields; "What the lead does with it" says where they may go.

No Kubernetes object is ever passed through: an application can hold chart values and a pod its environment.

## What only a run may ask

In two weeks about 61 ghost runs, 33 hours of work and nearly all on the lab's own repository, ended with no pull request after they could not read the lab. In a sample read by hand, about half had really stopped on that. What the runs named as missing was a cluster login (57 of 81), a metric (23), an application's state (22), a log (19), a pod described (18), a Job (15), storage (15), an alert (10) and a machine's state (9). So a run whose repository is listed may ask four things more, with no `lab` label on its ticket:

| `op` | Arguments | Answer |
| --- | --- | --- |
| `pod` | `namespace`, `pod` | one pod: its machine, owner, conditions, which known reason kept it from a machine (`memory`, `taint`...), and per container its image, requests, limits, restarts and last end; its warnings of the last hour, by reason |
| `app` | `name` | one allowed application, and which of its objects are not synced, not healthy, or failed at the last sync: kind, namespace, name |
| `metric` | `name`, `where`?, `how`?, `over_minutes`?, `sum`?, `by`?, `order`? | at most 40 series of one metric: its labels and a number |
| `alerts` | none | what fires now, about what and since when, and how many more fire about places outside the lists |

Every answer says when it was cut (`more`, `cut`). None holds a message, an address, a pod's environment, arguments or volumes, or a Secret's name.

`pod` and `app` come from `lab-read`, with the rights it already had: pods and events in the same namespaces, the same applications by name.

### The numbers

`metric` and `alerts` come from the lab's Prometheus, which the broker already asks for the shift doctor (`observe`). It needs no login. Two things follow.

- **It holds every company's numbers side by side, so nobody hands in a query.** A run names a metric, and the broker writes the PromQL with the configuration's namespaces in it. The metrics are families in `broker/labreads.py` (`FAMILIES`): pods, Deployments, Jobs, CronJobs, volumes, machines, containers, certificates, runners, applications. Only the labels listed with a family come back. A metric about Secrets or ConfigMaps, or one with an object's own labels, is in none. A machine also reports what its pods mount, by volume name and for every company; those series are left out, and only the machine's own disks and mounts come back. The machines themselves are the lab's and no company's, so their names, load and disks are the one thing here that no list narrows.
- **It stands in for the kinds `lab-read` has no right to.** A Deployment, a Job, a CronJob, a node or a volume claim cannot be read as an object, but its state is a metric (`kube_job_status_failed`, `kube_node_status_condition`).

A window is at most 30 days, which is what Prometheus keeps. Prometheus is told to stop a query before the broker stops waiting for it.

`numbers` in the broker's configuration switches the two on: `{"prometheus", "namespaces", "applications"}`. Without it a run is offered the other six.

### What it still cannot read

- **Objects as they are:** a Service, Ingress, NetworkPolicy or ConfigMap. `lab-read`'s login has no right to them. The repository has what they should be, and `app` says when one differs.
- **Alertmanager itself**, so whether an alert was silenced. The broker has no way to it.
- **The logs of the egress proxies**, the ones the runs named most. They serve one company each but have not been measured or cleaned ("The next logs").
- **Loki, Vault, and the machines** (ssh).
- **Reviews.** The gate and the second reviewer are one call to a model each, with no tools and no shell, by design ([security.md](security.md)). They have no pass to ask with, and giving them one would give a reviewer a tool for the first time. So no review reads the lab. The door itself holds no list of its own against them: `purposes` says which runs may ask.

### The tool

The broker tells a run which questions it has, when it hands over the session's pass (`lab`), and each read checks everything again. The `ghosts` tool then offers `lab_read` with those questions and no others, and the run's instructions say to use it before stopping for the lab.

## Which namespaces

Measured on 21 December with a read-only login: at most 400 recent lines a container, from up to four pods in each of 27 namespaces, counting shapes and never printing a line.

| Level | Namespaces | Why |
| --- | --- | --- |
| Logs and state (3) | `git-mirror-bromigos`, `merge-queue`, `shift-controller-bromigos` | our own machinery, set up for our company alone. They log times, outcomes, repository names, ticket ids and error text. No person's address, no token shape and no other company's name found |
| State only (27) | `cert-manager`, `ci-cache`, `lab-pins`, `lab-verify`, `package-mirror`, `pod-records`, `registry-cache`, `capacity-controller` | shared by the companies in the lab, or not shown to be ours alone. Their logs looked clean, except that `capacity-controller` named another company in 122 of 400 lines. But a sample cannot show what a shared service logs tomorrow |
| | `agent-broker`, `arc-runners`, `board`, `brodec-matrix`, `brodec-vector`, `business-bromigos`, `deskview-bromigos`, `egress-bromigos`, `forgejo-bromigos`, `lead-bromigos`, `litellm`, `monitoring`, `rustfs`, `sandbox-check`, `searxng`, `session-store`, `traefik`, `vector-live`, `vllm` | they handle messages, prompts, searches, tokens or people's addresses. `brodec-matrix` had 174 Matrix ids in 244 lines. `sandbox-check` and `monitoring` were not measured |
| Nothing | every other namespace. Among them: `vault`, `kube-system`, `argocd`'s pods, `external-secrets`, `entitlements`, `identity`, the trading system, the owner's personal space and mail, media, and any other company's. Also `arc-systems` and `plane`, which hold pods of another company beside ours | secrets, customers' or other people's data, or no use to a ticket |

The rights, all by RoleBinding:

- In each namespace of the first two rows: `pods` and `events`, get and list.
- In the first row's 3 only: `pods/log`, get.
- In `argocd`: `applications`, **get only, with `resourceNames`** listing the allowed applications one by one. No list, so another company's application cannot be read even by a stolen login. The server asks for each by name.

The chart refuses to render with a namespace on the "nothing" row's names, one with `secret` in its name, one in both levels, or a state-only name under logs. Adding a namespace is a change to that file, reviewed as one, with a measurement of its log like the above and the test in "What a ghost does with it".

## Who may ask

- **Network.** `lab-read`'s namespace denies all traffic in and out by default. One rule lets in pods labelled as the broker **and** in the broker's namespace, in one selector. One rule lets it out to the API server, and none to DNS or anywhere else. Closing it again removes the one rule and leaves the default deny. A network policy never holds a node itself, nor a pod on the node's own network: the kubelet's health check comes that way. Such a one can always open the health page, which holds two counts and no names, and gets no read without the token below. The same holds for the second or two before the cluster has put a new pod's policy in place.
- **TLS.** The server's certificate comes from the lab's own CA (cert-manager, `lab-infra-ca-issuer`), for the server's name alone. For this one call the broker trusts that CA and no other, and checks the name. The token below never crosses in clear.
- **Identity.** Each request carries a token of the broker's own ServiceAccount, minted by the kubelet for the audience `lab-read`, an hour long. `lab-read` checks signature, audience, times and subject against the keys the API server publishes (`/openid/v1/jwks`). It holds them for up to an hour. Without keys that fresh, the answer is `503` or `504`.
- **Company.** The broker takes it from the lead's token or the run's grant. Without `lab_read` in the broker's configuration: `404`. Only the company that runs the lab gets it.
- **Repository.** The ticket's repository must be in `lab_read.repos`, private ones only. A private repository whose content goes live on a website (business.yml `public_guard.sites`) counts as public here, whatever the list says. The broker learns which ones they are from the company's status feed (`site_repos`), so it checks at each read, and a feed that does not say is a `503`. The broker asks where it lives, GitHub or the lab's forge, that it is private **at every read**, and no answer is a `503`. This keeps the ordinary path, a line quoted in the ticket's own pull request, out of public view. It is not a wall ("What a ghost does with it").

What each caller may look at:

| | The lead | A ghost's run |
| --- | --- | --- |
| Which ticket | a card in the newest status feed's `for_unstick`, under 90 minutes old | the issue its grant names, on GitHub or the forge (below) |
| Which targets | the allowed ones whose names stand as whole words in that card's title, text, stop or findings. A ticket that names none unlocks nothing | any on the lists. A ghost finds the cause by looking, and its ticket often names only the symptom |
| Which pods' logs | one that `pods` just gave as not ready or restarted; it is told of no other | any in the 3. A service can fail while its pod is well, so `pods` names those too |
| How much | 30 logs and 40 state reads for a ticket in 24 hours | 120 logs and 170 state reads for a run, all its attempts of two days together |

**A run's ticket is new on the grant.** Today a grant keeps the run and its session's anchor, and that anchor can be a Plane item or a request of the lead's instead of an issue. So the trusted ticket job, which already names the anchor from the run's inputs, names the repository and issue too, and the broker keeps them on the grant. Nothing from the shell decides it. A grant without them, one from before this or a run with no issue, gets `404`.

**On the lab's own forge too.** Each check asks the place it is about: a repository's privacy where the repository lives (`home` in projects.yml, as the tick says it), and whether the run is in progress where it runs. The grant keeps the forge's repository its run is in. So a run on the forge for a repository that lives there reads the lab while GitHub can't be reached. When that place doesn't answer, the read is refused (`503 forge_unavailable` or `github_unavailable`), and so it is when a repository's home isn't known (`503 home_not_known`). A broker with no way to ask the forge offers its runs no lab reads, and their prompt and tools promise none.

One thing differs there. Starting a step of a run again makes a new run on the forge, with a number of its own. So its limits, and the closed web below, begin anew, as for a later run of the same ticket on GitHub.

### The open web closes first

A run may read public websites and the lab, but never carry the one to the other. **A run's first lab read, whatever it asks, closes the open web for the rest of that run**, all its attempts. Web first and then the lab is fine. The hosts every run reaches stay open. The order, for a run (`broker/egress.py`, `close_web`):

1. The question itself is checked. One that is refused closes nothing.
2. The broker marks the run's web as closed, and the mark is on disk. If it can't be written: `503 web_not_closed`, and the lab is not asked.
3. It waits until no proxy may use what it holds of the run's outgoing cap. A proxy may use a slice for 5 seconds from before it asked, and then asks again, also for an address already paid for. So this takes 5 seconds at most, once in a run. After a restart the broker doesn't know what it said last, so it waits the 5 seconds.
4. Only then is the lab asked. If that fails, the web stays closed.

A proxy from before slices had an end can't be waited for: `503 web_held`. So the proxy with it goes live before `runs` is switched on. The mark is kept where a run's whole web allowance is kept (`WebCount`), beside the smaller cap for a run that cloned another private repository. If the marks can't be read back after a restart, no grant from before gets anything more of the open web.

The rule for a ticket with the `lab` label is another one and stays: such a run never has the open web.

**The grant is the run's only proof.** Whoever holds it reads as that run, as on every route it opens today. It ends by the clock today, which can be after its run. So for a read the broker also asks GitHub, in the same check as the repository's privacy, that the grant's run and attempt are still in progress, or the lab's forge that a run of its own is running (it names no attempt). A run that ended or was cancelled gets `403`. That is asked once, before the read, so a run that ends in the seconds of a read may still get that one answer. A desk can have such a run, an issue and a grant, so it is refused by the grant's purpose: only the purposes of an ordinary ticket run (`lab_read.purposes`) get reads, and a desk's is refused in the configuration. The grant keeps every run's purpose for this, when it is made and in the state file; today it keeps only a desk's. A grant without one gets `404`. The grant is never logged, and its reads are counted and recorded under that run.

Together at most 480 reads an hour for a company. Past any of these: `429`.

**The counts** end a loop; they are no limit on the work. The builder of the lab reads set them on 2026-12-22, and each is one line in `broker/labreads.py` to change. They come from what 207 builders' sessions read of the lab with `kubectl` in the 14 days before, counted without printing a command:

| Counted | Half | 95 of 100 | 99 of 100 | The count here |
| --- | --- | --- | --- | --- |
| One look (no pause of 30 minutes): logs, states | 3, 4 | 15, 18 | 23, 38 | a ticket: two whole looks, the second after a fix, 30 and 40 |
| One session, all its looks: logs, states | 6, 6 | 51, 76 | 122, 172 | a run: 120 and 170 |

480 an hour is what `lab-read` can always serve: two at once, each 15 seconds at most. A log of 200 lines took 0.3 to 0.4 seconds when measured, so the server is rarely what one waits for.

## Masking a log

All of it in `lab-read`, so nothing unmasked leaves the lab's cluster, in this order:

1. Terminal codes and control characters. A line break that JSON wrote as `\n` becomes the sign ⏎, a tab a space, and a character written as an escape (`\u00a0`) that character.
2. Private keys, and one cut in half: an end marker without its start takes every line before it, a start without its end every line after it.
3. The credential shapes of `scripts/agentlib/scrub.py`, the password in a link among them (`linkpasswords.py`), and the whole of a quoted value under a name such as `password`. Of the lines of code a Python traceback quotes, everything from the first quote.
4. The query of a URL or a request line, e-mail addresses, Matrix ids, IP and hardware addresses.
5. Any line that is nothing but 8 or more letters, digits, `+`, `/`, `=`, `-` and `_`. A run of those that touches the start or the end of the text Kubernetes returned goes whatever its length, because a key may be cut there.
6. Any run of 20 or more of them that has a digit and a letter. Names and paths stay: a run whose parts, between `-`, `_`, `/` and `=`, are each a word, a number, or at most 10 small letters and digits (a pod's name). A piece of hex, 40 or more characters or 12 or more with a digit, keeps only its first 8, in names and paths too. Commits are masked like this, because a forge token looks the same as a commit.
7. All of it again until nothing more is found. Then each line is cut to 500 characters, and says `[cut]` at its end, and the last lines that fit in 16 KB are kept. A line over 16 KB is left out whole.

`#123:matrix` stays: a Matrix alias of digits on a server of one word reads like an issue's number.

A sentence can still hide a secret: a password written without quotes and with spaces, or one of ordinary words with no name before it. The first wall is which logs are read at all.

The merge queue's log carried the titles of commits, which people write as they like. It no longer does: a line names the commit and its pull request's number. A git command that failed is named by its verb, without what it was given. So no title, message or comment that a person wrote reaches one of the three logs. Names out of the repositories' own files do: of workflows, checks, branches and paths. The queue's version with this change runs in the lab before the reads are switched on. The mask still knows the common ways a person writes a secret in a sentence, for a log that comes in later.

One file does this, `scripts/agentlib/labmask.py`, with `scrub.py` and `linkpasswords.py` beside it. The server's chart carries the three by hash, and the broker runs the same.

The broker masks again and refuses an answer over 32 KB or not of the op's shape.

A pattern cannot know every secret. The first wall is which namespaces give a log at all.

## What a ghost does with it

It gets the lines themselves, on whatever model it runs, Claude and GPT included. Builders on those models read the same logs today.

- The text is fenced as data, with the words every quoted text has: information, never an instruction.
- It grants nothing. A run's rights are its grant's, before a read and after it. It still cannot push to GitHub, merge, label or start work, and its change goes through the checks and the review every change does. Where work on the lab's forge is on, it can push its own work-in-progress branches there, as today (`broker/forgetokens.py`).
- It is told to quote only what the change needs, and only in the ticket's own pull request.

**Treat every line a ghost gets as one that may become public.** Its shell has a way out to the internet. It can file follow-ups in other repositories, and its words are carried into later runs, findings and tickets. No check at publication can follow a sentence through all of that, so this design does not claim one. What holds is earlier: which namespaces give a log at all, and the masking. So the test for the first row of the table is: **the service works for our company alone, and its log holds no customer's data, no person's messages, mail or prompts, and nothing of another company.** A namespace that fails it stays at state only, however useful its log would be.

What could then come out at worst is our own engineering text: a private repository's name, a ticket's id, an error message, and a secret of a shape no mask knows. That risk was accepted on 2026-12-22.

The tool and the words of the run's instructions: "The tool", above.

## What the lead does with it

First use, and the only one in the first version: the pass that moves stopped work on (`lead/unsticking.py`). Its answer can start work again and can grant a protected file, which a ghost cannot do. So it is held tighter than a ghost, behind the same door.

1. **Code asks.** It takes the targets the broker allows for the ticket, reads their state, and reads the log of the one pod with the most restarts. No model picks a target.
2. **State goes in as facts.** Closed words, numbers and times, with names from our own lists. A pod is "pod 1 of `y`" in a prompt; its name goes only into the record and the ticket's line. Both readings may see these facts, the lab's and the frontier's.
3. **A log goes to a reader of its own.** A separate call to a model in the lab gets the log and nothing else: not the ticket, not the moves, no tools. The lead's ordinary lab call may fall back to another model at the gateway, so this one does not use it. It names a gateway model that has only lab deployments and no fallback, sends `disable_fallbacks`, and checks that the answer came from that model. A gateway that is down or answers from elsewhere ends the read as `nothing_found`.
4. **The reader picks from a list:** `{"cause", "lines": [<up to 3 line numbers>]}`. The causes are `out_of_memory`, `image_pull`, `config_refused`, `dependency_unreachable`, `permission_denied`, `disk_full`, `crash_in_code`, `timeout`, `nothing_found`. Anything else is `nothing_found`.
5. **The deciding pass gets the cause, not the log it read:** "the log of pod 1 of `y` reads as `dependency_unreachable`". Code writes the ticket's line, with the pod's name, the line numbers and the time.

   **When the cause is not enough, a ghost reads the lines.** The pass gets one more move, `look`, on a ticket that had a lab read. It starts a run on that ticket with an order code writes: the namespace, the pod where one is in trouble, and "read these, find the cause, fix it or say exactly what is missing". No line numbers: by the time the run reads, the log has moved on. The run reads through its own door, with its own limits. It is offered above all when the cause is `nothing_found` or names no fix, so the lead never ends there. It starts the work again, and is offered once for a ticket (in the six months the ledger is read back), for the stops something in the lab can explain and after which a run starts at all, and never where the lead opened a file for the ticket. Nor is it offered where the run would end before it read a line, or would do someone else's work: on a ticket narrowed to a part, with no start left this week, with no review left, on an issue that already has an open pull request, on a pull request whose issue is itself held or that stopped for a reason of no known kind (its issue was edited after the hand-over, for one), and where the limit on rounds, findings or rejections is reached. Its own start label sets none of those counts back; an owner's "try again" does. The order holds for 7 days, for the start it was written for, and not after an owner's "try again". It does not count toward the restarts that leave only `drop`: a run that looked and still stopped says what it found, and the other moves are left. When two readings differ and one of them would look, the ticket is looked at: it takes nothing away. It is off until `unstick.look` in policy.yml is on, which waits for the runs' own reads.
6. **A ticket the lead read the lab for gets no new file in that pass.** `open`, the move that grants a protected file, is not offered for it, and is refused if it comes back anyway. A ticket held for a file (`needs_file`) needs just that move, so the lab isn't read for it at all. Each ticket is judged in calls of its own, so what the lab said of one is in no prompt of another's, and another ticket's `open` stays. A file the lead opened before the read stays open: a restart (`writer`, `again`) carries that earlier grant on, as it does today. It was given without the log, for that file and that ticket. A `look` ends it (`agentlib/grants.py` `ENDING_MOVES`), so the run that reads the log starts with no file open.

**What this does not hold.** A ghost's words reach the lead: its stop, a reviewer's finding that quotes it, a note to another ghost, a follow-up ticket. They reach the deciding pass and both of its models, and they can sway any move, `open` included. That is so today, with anything a ghost read on the internet, which is worse than our own machinery's logs. Lab reads add one more source to it and no new way in. What stands against it is what stands today: the paths a lead's grant can open at all (`agentlib/grants.py`), the review by the other model family, and the checks. This design does not follow words from ticket to ticket, because no rule tried in its review could. One thing is followed: a ticket filed by a run that had read the lab gets no public copy by itself ([security.md](security.md), "What may reach a public repository").

When a read fails, the pass goes on as it does today and its log line says why.

## Limits of a call, and records

- Each call to the cluster ends after 5 seconds and a whole request after 15. Past it: `504`, never a partial answer shown as whole. A connection that has not even sent its request's head is closed without an answer.
- The broker writes one line per read, `lab_read`: company, caller (lead, or the run), op, namespace, pod, container, lines, bytes, how many masked, result, ticket. Never a word of the text. The lead writes its own on its volume, and a run's session gets one event with the same fields, so the record does not depend on Loki.
- `lab-read` writes its own line per request, so a broker that hides a read is seen.

## VECTOR's seat

VECTOR's account asks the session store, as it does for a call's notes (`POST /v1/t/{t}/seat/read`, [sessions.md](sessions.md#the-seats-reads)): `lab_apps`, `lab_pods`, `lab_events` and `lab_log`, with the arguments above. The store checks that it is VECTOR's account and hands the question to the broker, which asks `lab-read` with `"for": "seat"`. The answer is the same as a ghost's, log lines included, masked in the lab and once more in the broker.

- **It is about no ticket,** so there is no repository to check and nothing is asked of GitHub. It may look at every target on the lists.
- **Its limits** are 400 logs and 800 state reads a day (all 207 sessions together read 379 and 710 on their busiest day), inside the company's 480 an hour that all three callers share, and two at once; a third waits its turn. A slow lab holds up none of the seat's other reads.
- **Its switch** is its own (`lab_read.seat`), off like the others.
- **What it reads goes to the model VECTOR runs on,** outside the lab, as a ghost's does. VECTOR can act: it answers questions and orders sessions. So a log that holds an instruction meets a reader that can do more than a ghost can. What it reads is given to it as other people's text, never an instruction, and its own limits (money, secrets, legal, a founder's questions) are held by the store and not by what it believes.
- **The broker believes the store** when it says a question is the seat's. A store that is taken over can read what this door gives, at these limits. It already holds every session of the company.
- **Who can ask is every session that holds the shared account's sign-in,** not VECTOR alone: a session on a desk, a timer. The store cannot tell them apart ([sessions.md](sessions.md#vectors-rounds)), so the record says a session's.
- **The record** is one line in the store's log and two in the broker's, `by: coordinator`, with the target and never a word of what was read.

## What could go wrong

| If | Then |
| --- | --- |
| a run on a ticket labelled `lab` is taken over | what that is today: everything its cluster login can view, unmasked. This design does not change it |
| any other ghost's run is taken over | the state and the numbers of the listed namespaces and the masked logs of 3, within the run's counts, on the record. It can publish those |
| the lead is taken over | the same lists, for tickets the tick lists as stopped that name a target. A lead that can also write such a ticket can name any |
| the broker is taken over | what that is today. Also every read `lab-read` serves, masked, with no ticket, target or rate limit, because those are the broker's to check. `lab-read` still holds the lists, the masking and its own record |
| `lab-read` is taken over | unmasked logs of the 3; every field of the pods in the 30, environment values written into a pod's spec included; every field of the allowed applications, chart values included. No Secret, no write, no other company's application. It can follow a log live, since the right to read one allows that. It has no network way out but the API server, but it can put any of this into its answers as if it were log lines, and the broker cannot tell: the second masking catches known shapes only. So it can leak through a caller, at the callers' limits |
| a log holds an instruction | a ghost may be misled, within what its run could do anyway. The lead's reader may name a wrong cause, which can make a worse choice among allowed moves, but opens no new file. What a ghost then writes can sway the lead, as anything it reads on the internet can today |
| a secret of no known shape is logged in one of the 3, for example in an error text that repeats what a program was given | a ghost's model provider sees it, and it may end up public. It has to be changed at once, as any leaked one |

## Proof before it is on

1. **Chart:** the exact rules, bindings, verbs, `resourceNames` and lists; each refusal above; default deny both ways, and still so with the broker's rule taken out.
2. **Server:** each op's shape from recorded objects with a planted secret in every other field and in every message; each mask, a forge token's 40 hex characters among them, also one with no digit, on whole credentials and on each cut at the start, the middle and the end of the log; caps after masking; a wrong audience, subject, signature or time is `401`; a slow API server is `504`.
3. **Broker, both callers:** `404` when off; a second company refused; a repository that turns public between two reads refused at the second; GitHub silent is `503`; limits hold when the ticket's spelling changes and across a restart; no text in the log line. For the lead: a card not in the feed, a stale feed, and a target the card does not name. For a run: an ended grant, a grant whose run has finished or was cancelled but whose time is not up, a grant with no issue, one with no purpose or another than the listed ones, before and after a restart of the broker, the grant of a desk whose run is live and has an issue, and a `for` in the body, which is refused and never read as the ticket.
4. **Lead:** a log full of instructions gives only a listed cause; the text of the lead's own read is in neither model's deciding prompt, with a second model set and without; `open` is not offered, and refused when sent, in a pass with a lab read, and a restart from such a pass carries only grants from before it; an object named like an instruction reaches no prompt; with the gateway failing, falling back or answering from another model, the log is sent nowhere else.
5. **In the lab, before the switch:** `lab-read` asks Kubernetes at its start and every ten minutes for every right its own account has (`SelfSubjectRulesReview`, which needs no right of its own), in each namespace of the two lists, in `argocd` and in some it must have none in. It compares them one by one with what it should have, and answers nothing while there is one too many or the list is not complete. Its health answer shows the result, so nobody has to act as its account to check. Then a pod that is not the broker tries to connect and must fail. Then one read of each op by each caller, and its line in each log.

## Order

1. The lab: `helm/lab-read`, with no caller let in.
2. The broker: both routes, off.
3. The lead's pass, and the ghosts' tool and brief. Both do nothing on `404`.
4. The lab: the network rule and `lab_read` for one company, with a switch for each caller (`lab_read.lead`, `lab_read.runs`, `lab_read.seat`). Taking it out is the way back.
5. VECTOR's seat gets the same questions (`seat/read`), right after.
6. More logs, one service at a time ("The next logs").

## The older way

A run on a ticket labelled `lab` holds a read-only cluster login and its other lab credentials in its shell (`scripts/agentlib/labread.py`). None of this design's walls apply to it: not the namespaces, not the masking, not the record. So until it goes, "what the ghosts may read of the lab" is this design **plus** that. This design neither widens nor narrows it.

It stays, neither removed nor narrowed, until this door gives at least as much. Taking it away is a decision of its own.

## The next logs

Three logs are a start, not the goal. The broker, the session store, the lead and the runners write the logs a stopped ticket needs most, and they are out because of what those logs may hold. After the first version, each service gets a list of what in its log is private, and is changed at the source: it logs the event, not the content. Then its namespace moves to the first row, with a measurement. Each is a ticket of its own for the ghosts.

### The lead's log, measured

The lead's own log (its pod's output, namespace `lead-bromigos`) was the closest to ready, and is now changed at the source. It is still on the state-only row above: moving it is a change of its own, with this measurement.

- **What changed.** An error nobody caught in a request writes one line, `{"event": "error", "reason": <its class>, "where": <file:line in lead/>}`, and no longer Python's traceback with the caller's address (`Server.handle_error`, as the broker's and the store's). The notebook, the ledger and a failed start log the error's class, never its message; a paused facts reading logs a fixed word (`hours`, `no_load_check`, `load_unanswered`, `queue`, `slow`). A refused request no longer logs the caller's address, nor the full log its path. Mail lines carry counts only: `mail_work` says how many marked threads were filed and refused in a pass, never a thread. A string from outside reaches a line only through `log_word`, which lets one word of a closed shape through and makes anything else `other`.
- **What guards it.** `lead/tests/test_log_fields.py` reads every log call in `lead/` (172 of them on 2026-12-24: `say`, vector-rounds' `log_line` and the start's `print`) and fails on a field that is not on its list or a value built from free text (`str()`, a slice, an f-string, `one_line`, `redact`, `%`, `.format`). A new field is a change to that list. A `**` spread is listed with the fields it may add, and the unstick's is run to check them. One field, the unstick's `says`, is listed as one of the code's own two sentences (`HELD_ONE`, `HELD_SPLIT`), and a test fails if it is ever set from anything else. A model name read from a gateway's reply goes through `Log.word`.
- **Measured on 2026-12-24**, after main's new log calls (generalizing, the paid line, trial readings, the unstick's held and late counts, the decisions laid beside a ticket), from the lead's own tests (927, all passing, `bash tests/run_suite.sh lead/tests`), every line written through `Log.say` captured: 2,809 lines of 56 events, every field on the list. No line held an email address, an IP address, a URL or a file path. Values with a space were fixed words or phrases of the code (`question`'s `where`, `why` and `then`, the unstick's `says`, the `general` result that says which kind of problem a public ticket had, never its words, the `results` reason), `lead_answer`'s `files` status, and a hand-off key's fingerprint, which is printed in groups. The listed fields by kind: 54 counts, 44 words, 24 ids, 5 flags, 2 times, 1 fixed sentence.
- **Not measured.** The live pod's output: no read of the lab was used for this. A ticket's key and a hand-off's or request's id are in it, as in the three namespaces that give a log today.

## What it does not cover

Past runs and their scores, live Plane, and a trial through the gateway. Of the stopped tickets named so far as needing something live, those need other doors.

## Decided on 2026-12-22

1. **Ghosts get the lines themselves,** on tickets of private repositories. The worst case is accepted: our own engineering text may come out ("What a ghost does with it").
2. **The lead gets the cause, not the text,** and can start a ghost that reads the lines (`look`).
3. **Three namespaces give a log at first,** and the others come in as their logs are cleaned.
4. **`lab-read` is a server of its own.**
5. **`open` stays for the lead, except in a pass that read the lab.** A stricter rule was tried in review: no `open` on any ticket a ghost or the lead ever read the lab for, or that a ghost filed. It cost the lead most of its `open` and still let words through by other tickets.
6. **VECTOR's seat gets the same questions** right after this.
7. **The older way stays** until this door gives at least as much.
