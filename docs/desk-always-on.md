# VECTOR's desk, always on

Status: design, 2026-12-09. Owner's goal: "make sure this thing is rock solid", and "why is there a timer on the desk?".

## Why there is a timer

The desk is a GitHub Actions job today ([desk.md](desk.md)). A job has to end, so the desk has a lifetime: `desk.yml` `hours` (1 to 5, 3 for Bromigos), inside the job's own `timeout-minutes: 330`. When the hours pass, the desk ends its call and closes, whatever is happening. That is the timer. A service that is always on has no lifetime, so it has no timer. A call still has a cap of its own (below), but it ends the call's brain, never the desk.

## What went wrong on 2026-12-08

| Failure | Cause | What fixes it here |
| --- | --- | --- |
| Chrome would not start | a `SingletonLock` left in the profile by an earlier pod | one writer per profile, guaranteed by the StatefulSet; deskd clears a lock only when no Chrome runs in its own pod (#2106, kept) |
| x11vnc hung after a deskview rollout | single-threaded x11vnc waiting on dead viewers | KasmVNC (multi-threaded) in the new image; the watchdog from #2121 for the x11vnc path while it is kept |
| A black wheel | the control port's x11vnc blocked behind a stalled viewer | the same; and taking the wheel is a permission change on one server, not a second server |
| The run ended at its hour limit | the job's lifetime | no lifetime |
| Three manual restarts, 7 minutes each | every start installs Chrome, the CLI, Playwright, the MCP SDK and the media kit (`desk/ensure-desk.sh`) | a prebuilt image: start is seconds; and deskd restarts one broken part without restarting the desk |

## The shape

One StatefulSet per company, `desk`, one replica, in the company's lane namespace `business-<name>` (the lab's `helm/business`, a new `deskService` section beside the runner pool's `desk`). It is VECTOR's machine all the time, with or without a call.

| Piece | Today | Always on |
| --- | --- | --- |
| Where it runs | a runner pod of the `<lane>-desk` pool, made per run | the pod `desk-0` of the StatefulSet `desk`, always up |
| Sandbox | Kata VM (`kata-qemu`) | the same; the same node selector and tolerations (the profile volume is local-path on that node) |
| What starts it | the Desk workflow (a person, the app's start, or the calendar) | Kubernetes. A call starts inside it |
| Tools | installed at every start (7 minutes on 2026-12-08) | baked into the image `agent-desk` |
| Chrome's profile | PVC `desk-profile`, mounted by whichever runner pod has the run | the same PVC `desk-profile`, mounted by `desk-0` alone |
| Credentials | a per-run ticket from a trusted job, exchanged once | short-lived grants from the broker that deskd renews itself (below) |
| Network | `business-desk` policy, selected by the lab's desk-runner label | the same policy and label: in, only the live view's pods; out, DNS, the lab services a model job uses, the broker's main and media ports, and the internet |
| The live view | `helm/deskview`, `desk.host: desk-view.business-<name>` | the same chart; `desk.host` names the StatefulSet's Service `desk` |

**One writer per profile.** A StatefulSet with one replica never runs two pods of the same ordinal at once: the old pod is gone before the new one starts, which is what Kubernetes' `Recreate` gives a Deployment. The profile volume is mounted by `desk-0` alone. The runner pool's desk and the service desk never share a profile (see "Moving over").

**Size.** The runner pod requests 3 CPU and 6 GiB for the length of a call. Always on, the pod requests what an idle desk uses (1 CPU, 3 GiB: Xvnc, Chrome with the board, deskd), with a 6 GiB memory limit and no CPU limit, so a call uses the room it needs. The CI node keeps the rest. Measured idle and in-call numbers go in the lab's `docs/business-lanes.md` when the first one runs. The pod keeps the business's preempting priority class: a live call goes before the lab's CI.

## The image: `agent-desk`

Built from `desk/Dockerfile` by `.github/workflows/desk-image.yml`, published to `ghcr.io/bromigos-org/agent-desk:sha-<commit>`, pinned by digest in the lab's infrastructure repository and moved by the pin bot like every image ([lab-pins.md](lab-pins.md)). Everything `ensure-desk.sh` installs today is in it, each at a pinned version and checksum:

- Debian trixie (slim), a non-root user `desk` (uid 1000), `/home/desk`;
- **the display**: KasmVNC's `Xvnc` (the transport, below), and for the kept path Xvfb and x11vnc; openbox, xterm, tmux, xdotool, fonts and Geist;
- **the browser**: Google Chrome stable, from Google's `.deb` at a pinned version and SHA-256;
- **the brain**: Claude Code at the version `ensure-desk.sh` pins, under `/opt/claude`;
- **the desk's tools**: Python 3.13, Playwright (with no browser download: it drives the installed Chrome over its DevTools port), the MCP SDK at the version the shells use, `cryptography`;
- **the media kit**: PulseAudio, ffmpeg, sox;
- **this checkout's `desk/`**, `scripts/agentlib/` the desk imports, and `prompts/desk.md`.

`ensure-desk.sh` stays for the workflow path, and its list and the Dockerfile's are held equal by a test (`tests/test_desk_image.py`), so the two never drift while both exist.

The image's own CI job starts it the way the lab will (read-only root except the volumes, non-root, no added capabilities), waits for deskd's `/status` to say `ready`, and checks that the view answers a KasmVNC handshake, that Chrome's DevTools port answers, and that nothing was installed at start.

**Licences.** KasmVNC and x11vnc are GPL-2.0: run unmodified as separate programs, which is fine for the lab. If bromigOS ever ships this image, it must offer their source. Chrome's terms stay as today.

## The screen: KasmVNC, with the noVNC path kept until proven

Decided: **KasmVNC** in the new image, as the coordinator's research of 2026-12-09 on agent desks and meeting bots recommends (its section 5, "Transport"). No blocker was found:

- Its `Xvnc` is the X server. Chrome, openbox, xdotool and Meet's "Entire screen" share run on it exactly as on Xvfb.
- It encodes on several threads, so one viewer that stops reading does not black out the rest (2026-12-08's hang and black wheel).
- One port serves its web client and its WebSocket. View and control are users of one server (`viewer` read-only, `pilot` read-write), and `pilot`'s write permission is switched at runtime through its API. Taking the wheel is a permission change, not a second server.
- Chrome's async clipboard works with its client, so paste needs no workaround on Chromium browsers.
- No new ports, no TURN: it stays HTTP and WebSocket, inside the lab, behind deskview.
- Its API can take a screenshot, which the frozen-picture probe uses (below).

**On a desk today: x11vnc, the kept path below.** The view was never given KasmVNC's own client: the page still runs noVNC, and on 2026-12-24 the first person at this desk's wheel got no picture. Started without `-SecurityTypes None`, KasmVNC asks for a VNC password, which the page never answers. With that set it would still read a mouse event as ten bytes where noVNC sends five. So `DESK_SCREEN=kasm` waits for what the next paragraph says. The page's part is built: on a KasmVNC desk it embeds Kasm's own client, carried from the desk ([desk.md](desk.md#the-screen-on-a-kasmvnc-desk)); the lab's switch back to `kasm` is the rest.

What it is to change in deskview: KasmVNC does not speak plain RFB, so noVNC cannot drive it. deskview serves KasmVNC's own client from the desk (proxied, same origin) in the page's screen area, and adds the `viewer` or `pilot` credentials itself on the proxied WebSocket. Those credentials are generated per desk (Vault `fleet/generated/<company>/desk-kasm-viewer` and `desk-kasm-pilot`, made create-only by the connections receiver like every generated secret) and are never sent to a browser. Who may hold the wheel does not change: an owner signed in on the page, or an owner's wheel grant.

**The kept path.** The image also carries Xvfb and x11vnc, and deskd starts one or the other by `DESK_SCREEN` (`kasm` or `x11vnc`); deskview's config says which client the page loads (`desk.screen`). The x11vnc path keeps #2121's watchdog. It is removed when KasmVNC has run two weeks of calls and nightly checks without a screen incident.

**Not now:** a WebRTC desk (Neko, kernel-images) only if the founders need to hear the call through the view. It needs a UDP port or TURN in the cluster.

## deskd as the supervisor

`deskd.py service` (new) runs in the image as the container's entrypoint. It owns every process of the desk, and it is the only thing that restarts one.

| Part | Probe (every 15 s unless said) | On failure |
| --- | --- | --- |
| Xvnc (or Xvfb) | the display answers `xdpyinfo` within 2 s | restart it, then Chrome and the window manager on it (the profile is untouched) |
| KasmVNC's web port (or each x11vnc) | a WebSocket upgrade (or the 12-byte `RFB 003.00x` banner, #2121) within 5 s; two misses in a row | restart that part alone, under the process table's lock; viewers reconnect by themselves (every 4 s) |
| The picture | every 60 s, two screenshots 2 s apart differ where the board's clock ticks; three still pictures in a row | restart the screen server; if still frozen, the display |
| Chrome | over deskd's DevTools pipe (never a port): its tabs are listed, and a trivial `Runtime.evaluate` on the board's tab answers within 5 s; two misses | close it (SIGTERM, then SIGKILL after 5 s), clear a stale `Singleton*` only when no Chrome of this pod runs, start it on the same profile, reopen the board |
| openbox, tmux | alive | restart |
| PulseAudio | `pactl info` answers | restart it and recreate the two sinks |
| The brain (in a call) | as today ([desk.md](desk.md), "How it fails") | as today: the desk stays up and says so |

Each restart is one log line and a count on `/status` (`restarts: {part: n}`). A part that fails 5 times in 10 minutes stops being restarted; `/status` says `degraded: <part>` and the shift doctor's `desk_check` reads it (below). Backoff between restarts: 1, 2, 4, 8, 16 s.

**Stand-by and calls.** Between calls the desk shows its board ("VECTOR's desk: ready"), keeps Chrome on the seat's profile, and runs no brain. A call starts when the broker offers one (below): deskd takes the call's grants and records, starts the brain and runs the call exactly as `deskd.py run` does now, then ends the brain, keeps the call's outputs and returns to stand-by. The brain's home is a fresh directory per call, removed at the call's end; the Claude token lives only in the brain's environment, never in a file.

**A call's cap.** `desk.yml` `hours` becomes the cap of one call (1 to 5). At the cap the brain writes its notes and ends; the desk stays.

**Where a call's outputs go.** The workflow's finish job reads `DESK_OUT` and writes the call's page, the media line, the decisions and the tickets. Always on, deskd hands the same files to the broker on the call's grant (`POST /v1/session/desk/finished`, deskd `hand_back`: `{"schema": 1, "files": {name: base64}}`). The broker (`broker/deskcalls.py`) keeps only the five files `scripts/desk_finish.py` reads (`media.json`, `desk.json`, `tickets.json`, `call-notes.md`, `live.json`, each at most 256 KiB; any other name or a larger file is left out, as that reader would), holds them under a one-time id (`dsf_…`, on disk under `BROKER_STATE_DIR/desk-finished`, mode 600, dropped after a day if nobody fetched them), and dispatches the control repository's `desk-finish.yml` with the events App (the tick keeper's token, as the desk starter dispatches) with that id, the call's date and its page. A dispatch GitHub refuses is a 503 to the desk, which tries again; the same call keeps one id. That workflow has two jobs, no model in either: `fetch` (its checkout, an identity token, no other GitHub token) takes the files once (`POST /v1/desk/finished`, only desk-finish.yml's identity of this business) into its sealed file, and `finish` (the job token desk.yml's finish job has) runs that job's own steps on them: `desk_seat.py`, `desk_finish.py`, and a tick for the wrap-up. The broker also says where the call stored its files (`stored`, `<run>-<attempt>` of its media grant): the finish job lists the files under that place and no others, and names the place in its lines (the Reviews ledger's media line, the call page's artifacts line). What reads those lines counts one with a `stored` place only when a run of desk-finish.yml wrote it; the call's notes, live items and tickets count from desk.yml or desk-finish.yml.

**Restarts never cut a call.** deskd answers `POST /drain` (from the pod's `preStop` hook, `deskd.py drain`): with no call live it stops at once; with a call live it says on the board "An update is waiting for this call to end" and returns only when the call ends or the call's cap passes. The pod's `terminationGracePeriodSeconds` is the cap plus 10 minutes. So an Argo sync that changes the pod waits for the call. Kubernetes still kills it at the grace period's end: that is the cap, never sooner.

**A stuck desk still stops.** Only a live call is waited for to its cap. The drain waits for a sign-in or a call's end no longer than the 10 minutes either may take, and 15 seconds for the end of a sign-in. After the stop signal the desk has 40 seconds to end by itself. A call has 10 minutes more, for its brain to hear of it, and a call's end what is left of its own 10. Then deskd closes Chrome properly, so the profile on its volume stays whole, and exits (`watch_stop`). This works though its main thread is stuck: on 2026-12-26 a sign-in's end hung for 75 minutes inside one step, where Python runs no signal handler, and its pod would have waited out the grace period of five hours.

## The brain's container

VECTOR's brain listens to whatever people say in a call, so it must not reach what the desk holds (the grants, the seat's cookies, the screen), and the pod must not offer it a way to gain a privilege. The workflow's desk keeps them apart with `sudo`: deskd starts the brain as another user ([desk.md](desk.md#the-models-own-user)). The lab's pod refuses that for everybody (no capability, no new privileges), so under it the brain did not start at all: VECTOR would have joined calls and said nothing (found on 2026-12-16, before the first call).

So the pod has two containers, from the one image, each started by Kubernetes as its own user. Nobody in it becomes anybody else.

| | `desk` (uid 1000) | `brain` (uid 1001) |
| --- | --- | --- |
| Runs | deskd: the display, Chrome, the board, the call | `desk/modelhost.py`, and what deskd asks it to start: the Claude CLI, its tools, the shell in the terminal people see |
| Holds | the broker's token, the call's grants, the seat's profile, the screen's passwords | none of them: they are not mounted there |
| Limits, both | every capability dropped, no new privileges, a read-only root, its own process namespace | the same |

- **How deskd starts the brain.** Over a Unix socket in the network namespace the pod's containers share (an abstract name: no file, and nothing outside the pod reaches it). The kernel tells each side who the other is: the host serves user 1000 alone, deskd accepts a host of user 1001 alone. The brain's stdin and stdout are deskd's own pipes, handed over the socket; its environment, the Claude token in it, crosses the socket and is never on a command line or in a file.
- **The terminal people see** is a shell of the model's on a terminal the host opens. Its size (rows and columns) goes with the request and the host sets it before the shell starts, so the shell never starts at 0 by 0; later window changes reach it as before.
- **The host is the brain's user too, and the brain cannot take it over**: it is process 1 of its own process namespace, which no signal from inside stops, and not dumpable, so nothing attaches to it or reads its memory. At a call's end it ends everything else that runs there.
- **One host at a time.** The socket's name belongs to the host while it lives. On 2026-12-24 the node's agent restarted, lost sight of this container and started it again beside the one that still ran: the new one found the name taken and stopped, each time, until the pod was replaced. Now it asks the one before to leave. That one takes no new work, ends everything that runs there, then ends itself, and the new one has the name, normally within seconds; after 30 seconds without it, it stops and Kubernetes tries again. Only a process of the brain's user **in another container** may ask, which the kernel tells the host (the caller's pid is none of its namespace). What the model runs is always seen with its pid, so it can't make the host leave and take the name, and a call's token with it.
- **Two folders between them**, each written on one side and only read on the other: the model's own (`DESK_MODEL_TMP`) and the call's records (`DESK_MODEL_RECORDS`). deskd still takes only files the model itself owns.
- **The desk's own ports.** The containers share 127.0.0.1, so the status port takes an action from inside the pod only from deskd's own user: the model can neither drain the desk nor type into it.
- **`brain` is a sidecar**: up before the desk, stopped after it, so a rollout's drain never loses a live call's brain. When it is gone the desk says `degraded: brain`, takes no call until it is back, and the shift doctor's `desk_service` files it.
- **Proved on every change**, on the image just built (`desk/pod-check.sh`): both containers under the lab's limits, the real CLI started by deskd's own code, a command run in its shell, a line said through the desk's tools, and each thing above that it must not reach tried.

**A company's own settings.** One image serves every company, so it carries no `desk.yml` and no `business.yml` (its people, its voice, its gateway). Between calls the desk needs neither. A call does, so they come with it: `desk-prepare.yml` sends this repository's `desk.yml`, `business.yml` and `tracker.md` with the call's page and records (`POST /v1/desk/prepared`, refused without `desk.yml`), the broker gives them with the call, and deskd keeps them in the call's own folder, gone at its end. A call that came without them is taken with nobody on the people list, and the desk says so.

## Credentials: grants that deskd renews

Today the desk gets everything once, from a one-time ticket a trusted job of the same run got with GitHub's identity token. An always-on pod has no run and no GitHub identity. It has a Kubernetes identity instead.

**The desk's identity.** The pod runs as ServiceAccount `desk` in `business-<name>`, with `automountServiceAccountToken: false` and one projected token: audience `agent-broker-<name>` (not the API server's, so it opens nothing in Kubernetes), 10 minutes, bound to the pod. The kubelet rotates it.

**Two kinds of grant.**

| | Stand-by grant | Call grants |
| --- | --- | --- |
| Got with | `POST /v1/desk/lease`, the projected token | `POST /v1/desk/call {join}` or `{request}`, the stand-by grant |
| Lives | 15 minutes, renewed every 5 | 15 minutes, renewed every 5, never past the call's cap |
| Opens | the desk's stop and offer routes (`GET /v1/session/desk/stop`, `GET /v1/desk/offer`), `POST /v1/desk/state` (seat, health), and the seat's kept sign-in, read only, for a volume that lost it (`GET /v1/desk/profile`; [desk.md](desk.md#the-profiles-backup)) | what the desk's ticket opens today: the session grant (purpose `desk`, the call's anchor), the media grant, the Claude token (once per call), the gateway key, the Google and cloud reads the business has |
| Ends | pod deleted (the token's review fails), or the business's stop | the call ends (`POST /v1/session/desk/stopping`), its cap, or the stand-by grant lapses |

**The broker checks the token** with Kubernetes' TokenReview (the broker's ServiceAccount gets `system:auth-delegator`, a ClusterRoleBinding in helm/agent-broker). It takes it only when: authenticated; the audience is exactly its own; the namespace is the business's lane namespace and the ServiceAccount is `desk`; the token is bound to a pod that still exists (TokenReview's `extra` pod name and uid). The pod's uid becomes the grant's run (`svc-<uid>`); each call is an attempt (`svc-<uid>`, `n`), so the call items' and tickets' run names keep their shape.

**Renewing.** `POST /v1/desk/renew` with the current grant returns a new one, 15 minutes from now, only while the stand-by grant behind it lives (which needs a fresh TokenReview each time) and, for a call grant, while the call is live and under its cap. The old grant stops at once. A renewal that fails is retried every 30 s; deskd says on its board and `/status` when it has no grant, and a call grant that lapses ends the call's brain as the business's stop does.

**Calls without a run.** The calendar's join and the owner's start no longer dispatch the Desk workflow for a business whose broker configuration says `desk_service: true`:

1. The broker makes the join exactly as today (`broker/meetjoins.py`: an event that lists the seat among its guests, the seat not declined, a Meet link, not cancelled; [desk.md](desk.md), "Joining by the calendar"), or takes the owner's signed start (`broker/deskstarter.py`).
2. It offers it: `GET /v1/desk/offer` answers the due join (`dsj_…`, the call's date and Meet address) or the request, a few minutes before the call, with the event's end when it is a join. The run that makes the call's page starts 10 minutes before that (`PAGE_AHEAD_SECONDS` in `broker/meetjoins.py`), since it waits for a runner like any other; the desk is not shown the call sooner.
3. deskd takes it with `POST /v1/desk/call`. The broker consumes it once, as it consumes a ticket's join or request today: the join only for an event still on, the request only an owner's start of this business within its ten minutes. The call's grants come back.
4. **Before** it is offered, the call gets its page and memory (`broker/deskcalls.py`). The broker may not write an issue (the events App reads issues only), so the start or join dispatches the control repository's `desk-prepare.yml` with exactly the inputs desk.yml would have had, and the offer stays hidden until it is done. Its `prepare` job runs `scripts/desk_prepare.py` as desk.yml's prepare job does (an owner's signed start or the calendar's join checked the same way; the call's page "Call <date>: VECTOR's desk" made or found; the earlier calls' artifacts and decisions; the brief pages) and seals `call.json` for its `offer` job, which holds no GitHub token: it reads the call records through the broker as desk.yml's records job does (`/v1/google/read`, `/v1/<tracker>/meeting`, which take desk-prepare.yml's identity too, meetings only), and hands the page, memory and records to the broker (`POST /v1/desk/prepared`, only desk-prepare.yml's identity of this business, for an offer that waits for it, once). The page must be an issue of the business's own control repository (`github:<its id>#<issue>`); a record after the call's date is left out, at most seven, 900 KiB in all. Then the broker shows the offer, and `POST /v1/desk/call` answers the call's page as the session grant's anchor, with `call` (issue, url, repo, view, brief pages, the prepare job's problems), `earlier` and `records`, which deskd writes into the call's `call.json` as desk.yml's jobs would (`call_files`). A run of desk-prepare.yml that fails refuses the owner's start with its error line (the starter watches it as it watches desk.yml). A seat's sign-in has no page and is offered at once.
5. Cancelling an event, or the owner's stop, is the stop route as today.

The workflow path is unchanged and still used for a business without `desk_service`.

### On the lab's forge

When the engine lives on the lab's forge, so do a call's page and the two runs around it. The desk itself, its grants, the offer and the outputs' one-time id are as above. What differs:

- **The switch** is `forge_starts` in the business's events entry ([events.md](events.md), "Runs the engine starts on the forge"): the control repository listed for **both** `desk-prepare` and `desk-finish`. With one of them alone, or none, GitHub's two workflows are started as before. Taking them off again is the way back: calls offered from then on are GitHub's. Do it while no call is on: a call's outputs go only to where its page was made, never to the other side, and the broker keeps them on the desk (503, asked again) while it may start nothing there.
- **One job each**, `.forgejo/workflows/desk-prepare.yml` and `desk-finish.yml`, both `python3 scripts/desk_home.py`: GitHub's own scripts, with the passes and names a job there gets from its file. No artifact passes between jobs, for every job of the repository could read it.
- **A run is told the broker's id and nothing else.** Every job of the repository can read a run's inputs, so the call's Meet address and the owner's signed start are not among them. The run asks `POST /v1/desk/offered` for them, with its identity token, while its offer waits. `desk_prepare.py` checks them exactly as it checks a run's inputs on GitHub.
- **The anchor is the broker's.** The sessions know the control repository by its id on GitHub, which a run on the forge can't know: its `GITHUB_REPOSITORY_ID` is the forge's own. So the run hands over none, and the broker puts the anchor and the page's address together from its configuration and the page's number. A page that brings its own is refused.
- **Who is asked:** the forge's client and writer (`agentlib/homes.py` `by_pass`) with the run's pass, for the control repository's tickets alone. Nothing of GitHub's: the run has no token for it.
- **Identity:** the broker's route `desk` ([security.md](security.md), "A run on the forge"), which the business's `forge` entry lists for these two files. The page's run can't fetch a call's outputs, and the other can't ask for an offer. A run is held to the company's own control repository, main's own file and the engine's start. The files also need `ledger_pass`, for their passes.
- **What the desk left is hostile data here too,** and this job can ask for identity tokens. So the job's own process asks for everything first, and hands none of the job's credentials to the scripts that read those files. They run no model and no command from them.
- **What the desk left is kept until it is written down.** On GitHub the fetch job seals it as an artifact for a day, so a finish that failed can be run again. The forge's run has no artifact, so the broker keeps it until the run says it is done (`POST /v1/desk/finished` with `"done": true`), a day at most. A run that ended failed is started again by the broker, three starts in all, the second no sooner than 5 minutes after the first and the third 10 minutes after the second. After that it is still held, and running the last one again by hand on the forge works. Only the run started last gets it. The page's comments and the ledger's lines an earlier run wrote are not written twice.
- **A broker that starts again** has lost what it had offered, on GitHub and here. An owner's start is then refused at the new broker's first pass, within a minute, with "The lab restarted before VECTOR's desk took this. Start it again.", and the run that still asks about it ends. A calendar's join is started again by itself. An owner's start that no desk took in its ten minutes is refused in words too, never left as "getting ready". This is so for the always-on desk alone; a start of the Desk workflow is as before.
- **No tick is started** when the call ends: the broker refuses one started by a job. The next tick starts the wrap-up, at most ten minutes later.

**Tried out on named calls.** The broker's `desk-service.json` may name 1 to 5 Meet codes for a business (`meets`). Its always-on desk then takes those calendar calls and no other, and the seat's sign-in, since its browser profile is its own. Every other call, and an owner's start from the app (which names no Meet), stays the Desk workflow's. The two never take the same call: a call offered to the always-on desk is refused to a workflow run's ticket. Without `meets` the always-on desk takes every call.

- **The seat is signed in on each desk by itself.** `bromigos desk sign-in` goes to the always-on desk for as long as it is tried out, and the command says which desk it signs in: the broker answers the start once that desk has it, with those words. A desk that hasn't taken it within two minutes (in a call, or down) ends the command with that reason.
- **One live view for both.** deskview's `desk.always_on` (`{host, screen}`) names the always-on desk beside `desk.host`. The view shows the one in a call or a sign-in, else the one that is up. It never leaves a desk in use, or one whose wheel is held, for the other. When it moves, the pages' screens close and open again on the other desk. The password box types only for the sign-in whose own control screen is open, and a wheel taken without a control screen is handed back after 20 seconds, so what a person types goes to the desk they see.
- **The way back is that one value**: without the business in `desk-service.json` every call and the sign-in are the workflow's again, and the view follows, since only that desk is then ever in use.

**What does not change.** The same scopes: the session grant's purpose stays `desk`, the media grant reads only the business's prefix, the gateway key and the Google and cloud reads are the same. The broker's checks stay: a join only for an invited event, a start only by an owner's signed request, one call at a time, consumed once. The desk never holds a person's token, the owner's sign-in or a GitHub credential. The seat's Google sign-in stays in Chrome's profile, typed by the owner over the wheel.

### What changes in the broker's ticket model

1. **A second way to prove who asks**: Kubernetes TokenReview for the desk's ServiceAccount, beside GitHub's identity token. It is accepted only on `/v1/desk/lease`.
2. **No ticket for the desk's purpose** when `desk_service` is on: `POST /v1/ticket` with purpose `desk` is refused for that business (`desk_is_a_service`), so a workflow run cannot take a call the service desk may take.
3. **Grants renew.** Today a grant lives as long as the ticket's purpose allows and is never extended. Desk grants get `renew`, a successor that replaces the old one at once, bound to the same run and call.
4. **A run is a pod.** `run_id` is a number made from the pod's uid (`service_run`: 15 digits, the first a 9, which no workflow run has), `run_attempt` the call's number, so a call's stored files, tickets and live items are kept and read like a workflow run's. State (`BROKER_STATE_DIR`) keeps leases and call grants across a broker restart, as it keeps tickets now.
5. **A call's outputs come back on a grant** (`POST /v1/session/desk/finished`) instead of a workflow artifact, and the broker starts `desk-finish.yml` with them.
6. **Two workflows' identities on two routes**: desk-prepare.yml's `offer` job on `POST /v1/desk/prepared` (and the call records' reads), desk-finish.yml's `fetch` job on `POST /v1/desk/finished`; each token once, environment `agents`, the default branch, a dispatch, the lab's runners (`authorise_desk_job`; on the lab's forge see "On the lab's forge"). No other job reaches them, and neither identity gets a ticket, a feed or an account's token.

### What the security review must check

- The TokenReview: audience exact, namespace and ServiceAccount exact, bound-pod checks; a token from any other pod or namespace, an expired one, or one whose pod is gone is refused. The broker's own ServiceAccount gets `system:auth-delegator` and nothing else.
- The desk's projected token cannot be used against the API server (its audience), and the pod mounts no other Kubernetes credential.
- Renewal cannot outlive its source: a call grant dies with its stand-by grant, a stand-by grant with its pod, and any grant at the business's stop.
- `/v1/desk/offer` and `/v1/desk/call` never hand a join for an event the seat is not invited to, never twice, and never a start that is not an owner's signed request for this business.
- `GET /v1/desk/profile` gives the seat's kept sign-in to the business's own desk pod alone (the stand-by grant, so a TokenReview of that pod within 15 minutes), never another business's, and writes nothing. The pod holds that sign-in on its volume anyway.
- The Claude token: once per call, only in the brain's environment, gone from the pod's memory and disk when the call ends (a fresh home per call, removed; no credentials file).
- With `desk_service` on, no workflow run can get a desk ticket for that business.
- The finish path: what deskd hands back is read as hostile data, exactly as `scripts/desk_finish.py` reads the artifact today; the broker keeps only the names and sizes that reader reads, logs no word of them, and hands them to desk-finish.yml of the same business: once on GitHub, on the lab's forge to the run started last until it says it is done.
- The prepare path: only desk-prepare.yml's identity hands a page, only for an offer of its own business that waits for one, once; the page is the business's own control repository's; records are never a job output or a log line (sealed between the two jobs).
- The KasmVNC credentials never reach a browser, and only deskview's pods reach the desk (the network policy, unchanged).
- Nothing new can sign in as the owner or read his tokens.

## Rollouts that never cut a desk in use

| What rolls | How |
| --- | --- |
| The desk (an image pin, a chart change) | StatefulSet, one replica: the old pod's `preStop` runs `deskd.py drain`, which waits for a live call to end (above). Never two pods on the profile |
| Evictions and node drains | a PodDisruptionBudget for `desk` with `maxUnavailable: 0`: an eviction is refused while it stands. The lab's rolling-restart playbook deletes the desk pod itself, after its `/status` says no call is live, instead of evicting it |
| deskview | `RollingUpdate` with `maxUnavailable: 0`, `maxSurge: 1`, and a readiness probe on `/healthz`: the new pod serves before the old one stops. The old one, on SIGTERM, closes every desk socket at once (#2121), and the page reconnects to the new one. Its sign-ins volume is local-path, so the new pod lands on the same node and both mount it for the overlap; a sign-in written in that overlap by the old pod is lost, which costs one sign-in at most |

## Moving over, keeping the workflow path

1. **Image** (`agent-desk`), and its CI test. Nothing in the lab runs it yet.
2. **Broker**: the lease, renewals, offers and `desk/finished`, all off until the business's `desk_service`. Tested against a stand-in TokenReview.
3. **deskd** `service` mode and the supervisor; `run` mode unchanged for the workflow.
4. **Chart** (the lab's `helm/business` `deskService`, off): the StatefulSet, its ServiceAccount, projected token, PDB, Service `desk`; deskview's rolling update.
5. **Proving, beside the workflow.** The service desk runs with a profile volume of its own, `desk-profile-service`, so the two never share one; the owner signs the seat in on it once with the guided sign-in. Calls still go to the workflow (`desk_service: false`). The nightly check (below) runs against it, and a test call proves the join, the wheel, paste and the hand-back.
6. **Cut-over**, one pull request in the lab's repository: `desk_service: true` in the broker's values, deskview's `desk.host` to `desk`, the StatefulSet onto `desk-profile` (the kept volume, already signed in) and the runner pool's desk off (`desk.enabled: false`), in one change so the profile has one writer. The chart refuses both on the same claim.
7. **Rollback**: the same change reversed. The workflow path is removed only after two weeks of calls on the service desk.

## The check before every call

Section for step 2, built first because it is small and also proves today's desk.

A headless browser opens the live desk page as a test identity, never the owner's, and does what a founder does, hours before a call, so a broken desk is found while there is time to fix it.

**When.** A lab CronJob per company (the lab's `helm/deskview`, `check`), every 20 minutes. Each run decides whether it is due:

- **nightly**, the first run after 03:00 in the company's time zone;
- **after a start** of an always-on desk: the run that finds it up for 2 to 23 minutes (`up_s` on its status port). A screen no page can show is then known within the half hour;
- **before a call**, once per call: the run that finds a call or meeting on the company's calendar (`GET /v1/calendar` through the view, kinds `call` and `meeting`) starting 40 to 60 minutes from now, after the first prep runs, which start an hour before.

`DESKCHECK_ALWAYS_ON=true` says the desk is a service: then "not running" is a failure, after the view has had 20 seconds to find it (a view of two desks shows the other one until it has asked both), and the runs after a start are on. Without it an absent desk passes.

Otherwise it signs in and exits, so a recent success also proves the check itself can still sign in.

**Who.** A service identity per company, `desk-check-<company>` (platform `identity/kratos/service-identities/`), a **member** of the company in the session store, never an owner. Its password is in Vault `fleet/<company>/desk-check` (`password`) and read by the Job's own Vault role (Kubernetes auth, `desk-check-<company>`, read on that path alone, 5 minutes); it stays in memory. It signs in with the phone's PKCE flow, as the sandbox's check does, and hands the token to the view (`/api/signin`).

**What it does**, each a step with a name:

1. `view`: loads the page signed in; the screen connects and frames arrive (the canvas changes within 10 s).
2. `wheel`: takes the wheel (the page's own button says so) and sees a picture on the control connection.
3. `paste`: the desk opens its check page (a text box and nothing else, served by deskd). The desk answers when the tab is open, before its page is there, so the check first waits until the desk says the page takes keys (`loaded` in `/check/read`; what is typed earlier is lost); its log says how long that took (`page_s`, seconds). Then it pastes a random line with the page's paste (its box to paste into: the check's address is plain http, where a browser gives no page the clipboard), and the desk reads it back from the page; it must match.
4. `hand_back`: hands the wheel back (again by the button) and sees a picture on the view connection. Not a different picture: an empty check page looks the same before and after.
5. `seat`: the desk opens the Google Account page in a background tab and reads where it lands (`meet.seat_landed`): it must be `signed_in`. An address counts only once the page is really there (it has a title of its own, which a page still loading and Chrome's error page don't have) and two looks in a row agree; otherwise the answer is `unknown`. The always-on desk also looks by itself, two minutes after it starts and once a day, and says "signed in" or "signed out" in its log (`seat: today ...`), whether or not a check ran. For that it needs its grant from the broker. Without one (the broker's configuration doesn't name this desk yet, or the broker doesn't answer) it can take no call and no sign-in either, and its log says so with the reason, at once and then once a day (`lease: no grant ...`).
6. `prep` (before a call only): the company's pages `call-demo` and `call-prep` exist, are pinned, and changed after the call's prep window opened.

**The wheel for a member, only for the check.** Taking the wheel stays an owner's, with one exception: deskview's `check.subs` lists the check identity, which may take the wheel only inside a check window. The desk opens a window only when no call is live and nobody else holds the wheel; it lasts 90 seconds at most; it shows only the check page in front. The window's end closes the control connection.

**Which desk.** The one the view shows. With both desks there, that is the always-on one at night, since the workflow's is up only for a call.

**When the desk is not up.** With the workflow desk there is no desk between calls. The check then runs `view` (the page and sign-in) and `prep`, and reports the desk's steps as "not checked: the desk starts with the call", which is not a failure. With the service desk every step runs.

**Where a failure goes.**
- **The company's lead**: the check posts in the company's channel as itself (`POST /v1/t/{t}/direction` through the view, target `{kind: company}` by default or a line named in deskview's `check.channel`, `to` none, so it is for the lead), one message per night or per call: each failed step and why, when the call is, and where the log is. The lead reads it as a member's message (`member_message`): it answers and files a proposed ticket.
- **The shift doctor**: the Job fails, and the doctor's `desk_check` check reads the lab (through the broker's observe queries `desk_check_failed_24h` and `desk_check_last_success_s`): a failed run in the last day, or no success for an hour (three runs that could not even sign in), is a ticket in the control repository for the lead's lane, one per namespace and day, with where the log is and what each step's failure means. Also a lab alarm, `DeskCheckFailed`.

## What needs the owner

- **A new identity per company** (`desk-check-<company>`; Bromigos's definition is in the platform repository): its password into Vault, then `identity/deploy/gcp/seed-vault-identity.sh desk-check-<company>` from a LAN machine with Vault access, as for the sandbox tester. It prints the uid that goes into the store's members and deskview's `check.subs` (a pull request; the CronJob renders only then, suspended).
- **A new Vault policy and role per company** for the check's password read: `ansible-playbook ansible/playbooks/services/vault.yml --tags desk-check --check`, then without `--check`. Then `check.suspend: false`.
- **The broker's TokenReview** is a Kubernetes ClusterRoleBinding (`system:auth-delegator` for the broker's ServiceAccount), made by the chart, not Vault.
- **The seat's sign-in** on the service desk's own volume during proving: `bromigos desk sign-in --company <company>` against the service desk, once.
- The cut-over itself is a normal merge.

## The pull requests

| Step | Repository | What |
| --- | --- | --- |
| design | agents | this page |
| check, desk side | agents | deskd's check page and seat probe on the status port; deskview's check window and the check identity's wheel; the check script; the doctor's `desk_check` |
| check, identity | platform | `desk-check-bromigos` service identity |
| check, lab side | lab | `helm/deskview` `check` CronJob, its network policy and Vault role values, `DeskCheckFailed`; the broker's observe queries; the store's member (after the owner's identity step) |
| image | agents | `desk/Dockerfile`, `desk-image.yml`, the list test |
| broker | agents | lease, renew, offer, call, finished; `desk_service` |
| call's page and outputs | agents | `desk-prepare.yml`, `desk-finish.yml`, `scripts/desk_service.py`, `broker/deskcalls.py`: the page, memory and records before a call, its outputs after |
| deskd | agents | `service` mode, the supervisor, drain (on top of #2121) |
| chart | lab | `helm/business` `deskService`, PDB, ServiceAccount, Service; deskview rolling update; pins entry |
