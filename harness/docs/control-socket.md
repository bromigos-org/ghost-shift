# ghost's control socket and session events (v1)

The local API another program on the same machine uses to see and drive ghost sessions: list them, read
and follow their events, start one, steer it, and answer its permission requests and questions. It is
the seam `brodec-machine`'s `ghost` adapter (BROMI-1573) builds on, and later the `ghost` TUI's own panels
and an ACP server. It needs no account and no network.

Code: [`packages/control`](../packages/control) (protocol, socket, permission model; no OpenCode imports),
[`packages/session`](../packages/session) (event stream, redaction, ATIF export), and
[`adapters/opencode/lib`](../adapters/opencode/lib) (OpenCode events in, OpenCode acts out).

## The socket

- `$XDG_RUNTIME_DIR/ghost-shift/control.sock`. The folder is created 0700 and the socket 0600, and both
  are checked to belong to the user, so only that user can connect. Node has no `SO_PEERCRED`, so ghost
  relies on the file owner and mode rather than reading the peer's uid. A client can make the same check
  from its side: the owner uid of the socket and of its folder.
- Newline-delimited JSON. Request `{"id": 1, "method": "...", "params": {...}}`; response
  `{"id": 1, "ok": true, "result": {...}}` or `{"id": 1, "ok": false, "error": {"code": "...", "message": "..."}}`.
  Error codes: `bad_request`, `not_found`, `not_pending` (already answered or never asked), `not_offered`
  (an option ghost did not offer), `unavailable`, `failed`.
- Several ghost processes can run (a TUI per folder). Each also listens on
  `$XDG_RUNTIME_DIR/ghost-shift/engines/<pid>.sock`. The first holds `control.sock`, answers list and event
  requests for every session from the durable log, and hands acts on another process's session to that
  process. When it exits, the next one takes `control.sock` over within about three seconds.
- Try it: `ghost ctl hello`, `ghost ctl sessions.list`,
  `ghost ctl events.follow '{"session":"ses_...","after":0}'`.

## Methods

| Method | Params | Result |
|---|---|---|
| `hello` | | `protocol` (`ghost-shift.control/1`), `schema`, `steer`, `ghost`, `pid`, `engines` (name, version, `answers_questions`), `sessions` (count), `account` (null), `methods` |
| `sessions.list` | | `sessions`: one row per session: `session`, `job`, `lane`, `agent`, `model`, `parent`, `folder`, `title`, `mode`, `engine`, `state`, `last_seq`, `updated`, `pending` (`permissions`, `questions`) |
| `events.read` | `session`, `after` (seq, default 0), `limit` (default 500, max 5000) | `events`, `last_seq`, `more` |
| `events.follow` | `session`, `after` | `{following}`, then `{"id": <request id>, "event": {...}}` lines until the connection closes |
| `session.start` | `folder` (absolute), `job` (default `lead`), `lane`, `model`, `mode` (`ask` default, or `auto`), `hard_denies` (`deny` default, or `ask`), `text`, `title` | `session`, `job`, `model`, `mode`, `hard_denies` |
| `steer` | `session`, `kind` (`message`, `stop`, `model`), `text`, `model`, `id` | `steer` (its id) |
| `permission.reply` | `session`, `request_id`, `option` (an `options[].id` from the request), `message` | `option`, `reply`, `saved` |
| `question.reply` | `session`, `request_id`, `answers` (`{<key>: "label"}` or a list where `multiple`), or `cancel: true` | `answered` or `cancelled` |
| `diff` | `session` | `folder`, `diff` (the working tree's diff, redacted) |
| `attach.info` | `session` | `pid`, `folder`, `herdr` (pane, tab, workspace when ghost runs in a Herdr pane), `command` (open the session in a terminal) |

**Modes.** `ask`: every file edit and shell command the job could run waits for an answer, and nothing the
job's own rules deny becomes askable. `auto`: the job runs within its own rules without asking; the
machine's own AUTO mode is a separate switch on the machine side. Hard denies (push, merge, `commit
--amend`, `reset --hard`) never prompt in either mode, so no answer can allow them, unless the session is
started with `hard_denies: "ask"`: then, for a job that may run commands at all, they ask instead, the
request carries `hard_deny: true`, and only `once` and `deny` are offered (never `always`). A caller turns
that on only on its owner's word (brodec-machine: `[ghost] auto_hard_denies`, off by default). Sessions started over
the socket are marked `startedBy: "remote"`. A separate git worktree for remotely started sessions is the
caller's choice (pass its folder).

## Permission requests

`permission.asked` carries `request_id`, `tool`, `action`, a one-line `summary`, the exact `detail` (the
command, or the files), `resources`, `category`, and `options`:

| Option | Label | `widens` | What ghost does |
|---|---|---|---|
| `once` | Allow once | no | replies `once` |
| `always` | Always allow this in this session | yes | adds a session-only rule for this exact action and resource, then replies `once`. Never saved to the project or to ghost's settings. Not offered for reserved categories, or when a resource is itself a pattern |
| `deny` | Deny (this also denies the session's other waiting requests) | no | replies `reject`. OpenCode rejects all of the session's waiting requests with it, so the label says so before the tap |

A remote answer may pick only an option ghost offered for that request id, and only while the request is
still waiting (`not_offered`, `not_pending` otherwise). A hard deny asked under `hard_denies: "ask"` has
`hard_deny: true` and no `always`. `category` is `normal`, or reserved: `money`,
`secret`, `legal`, `send_as_person`. It is pattern-based (Vault, `.env`, SSH keys, kubeconfig, payments,
contracts, `gh pr comment`, mail and webhooks…). A false positive only asks for the stronger confirmation.

## Questions

`question.asked` carries `request_id`, `title` and `questions` (`key`, `header`, `question`, `options`
(labels), `multiple`, `custom` (free text allowed)). An answer must pick offered labels unless `custom`.
OpenCode's plugin API can answer questions from 2.4.5 on; on older builds `question.reply` returns
`unavailable` and the question is answered at the machine.

## Events (schema `ghost-shift.session-event/1`)

Envelope: `{schema, id: "<session>/<seq>", session, seq, at, type, actor, data}`. `seq` starts at 1 and has
no gaps within a session, also across a ghost restart. Ids never change. `actor` is `person` (typed at the
machine), `remote` (came in over the socket), `agent` (the model), `ghost` (the harness) or `engine`
(OpenCode). v0 streams (no `actor`) stay readable.

| Type | Data |
|---|---|
| `session.started` | `job`, `lane`, `agent`, `model`, `parent`, `folder`, `title`, `mode`, `hard_denies` (only when `ask`), `engine` (`name`, `version`, `pid`, `socket`) |
| `run.started`, `run.ended` | `outcome` (`succeeded`, `failed`, `interrupted`), `error`, `reason` |
| `state.changed` | `state`: `working`, `blocked` (waiting on a permission or question), `idle` (finished its turn), `done` (reserved for a session finished for good, such as handed off); `why` |
| `message.user`, `message.assistant` | `text` (`message`: OpenCode's message id) |
| `tool.started`, `tool.finished` | `call`, `tool`, `summary`; `ok`, `error` |
| `permission.asked`, `permission.answered` | see above; `option`, `reply` |
| `question.asked`, `question.answered` | see above; `answers` or `cancelled` |
| `diff.changed` | `call`, `files` |
| `check.finished` | `call`, `kind` (`test`, `build`, `lint`), `command`, `ok`, `exit_code` |
| `job.delegated`, `model.picked`, `steer.received`, `note`, `handoff.made` | as in v0; `handoff.made` is written by BROMI-1575 |
| `model.switched` | `job`, `lane`, `from`, `to` (model ids as in `model.picked`), `reason` (`plan_limit`: `from`'s plan ran out; `plan_reset`: back on the first choice; `stuck`: the loop guard moved it to a stronger model), `plan`, `provider`, `status`, `resets_at` (ISO, or null when the answer gave none), `skipped` |

| `run.guarded` | `kind` (`repeat_call`, `repeat_failure`, `no_progress`), `tool` (null for `no_progress`), `count`, `action` (`redirect`, `escalate`, `stop`), `to` (the model when escalating, else null); an escalation also writes `model.switched` with reason `stuck`, and a stop writes `state.changed` `{ state: "blocked", why: "loop" }` and a `note` |
| `claim.checked` | `claim` (`tests pass`, `build passes`, `lint is clean`), `verdict` (`confirmed`, `unproven`: no such check ran after the last edit, `contradicted`: the last one failed), `evidence` (`command`, `exit_code`, `at`, or null) |

A strict job with no rung left gets `state.changed` `{ state: "blocked", why: "plan_limit" }` and a `note`
saying when the first plan resets, instead of a `model.switched`.

Text is cut (messages 4,000 characters, summaries 300) and secrets are masked (key and token shapes,
private keys, credentials in URLs, `password=`-style values) before an event is written. Model thinking
is never read, so it is never in the stream.

The durable log is `$XDG_STATE_HOME/ghost-shift/sessions/<session>.jsonl`. A reader that reconnects asks
for `after=<last seq it has>` and gets exactly what it missed. `toAtif(events)` in `packages/session` folds a
stream into an ATIF v1.8 trajectory and keeps each step's event ids in `extra.events`, so the export and
the stream share ids.

## Installing system-wide (BROMI-1548)

`brodec-machine` trusts a pane only when its program is root-owned, so on bromigOS ghost is packaged
under `/usr/lib`, not fetched into the user's home:

```
/usr/lib/ghost-shift/harness/              this folder (bin/, packages/, adapters/, opencode-layer/), root-owned
/usr/lib/ghost-shift/opencode/bin/opencode the pinned OpenCode build, root-owned
/usr/bin/ghost -> /usr/lib/ghost-shift/harness/bin/ghost.mjs
```

When `/usr/lib/ghost-shift/opencode/bin/opencode` exists (or `GHOST_OPENCODE` names a binary), `ghost` runs it
and never downloads one. Its settings, session database and event log stay in the user's own XDG folders.
