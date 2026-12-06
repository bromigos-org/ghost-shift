# opencode-layer

A thin server plugin for OpenCode 2.4.3 that makes an unattended coding run on a local open model more reliable. It is meant for a headless run in a sandbox (`opencode run --standalone --format json --auto`), one ticket per run.

The plugin is plain JavaScript ES modules with no dependencies. It makes no network calls. It writes nothing; it only reads files in the working tree. It never commits, pushes, opens pull requests, asks a person or starts another model. The only processes it starts are the local checkers of behaviour 6.

## What each behaviour does

| Option | Behaviour (LAYER-SPEC) | OpenCode hook |
|---|---|---|
| `todoContinuation` | **Keep going while todos remain (A1).** The session is about to go idle while the model's own `todowrite` list still has pending or in-progress items. The plugin then adds a short "continue: these todos are still open: …" message, and the run carries on. It stops after 3 idles in a row with no tool call and no todo change, or after 5 messages in total. It waits while the session's own shells or subagents are still running (tracked from the same event stream). Idle is read from the documented `session.execution.succeeded` event, not the undocumented `experimental.idle` hook, so the reminder starts the next run rather than extending the last one. | `session.execution.succeeded` event (documented event stream), `tool.execute.after` |
| `editRecovery` | **Recovery after a failed edit or bad arguments (A2).** A failed `edit`, `write` or `patch` gets a note placed before the error: read the file again and use its exact current text. Arguments that do not fit a tool's schema get a note naming what was wrong. Arguments that were not JSON at all get a note saying where the JSON broke. The full note is given once per run of failures on the same file or tool; repeats get a short reminder. | `tool.execute.after`, `session.context` |
| `readBeforeWrite` | **Read before overwrite (A3).** A `write` to an existing file is refused before it runs if this session has not read the file since it last changed. "Changed" means the size or mtime differs. The model is told to read it first. New files, `edit` calls, and files the session itself last wrote are not refused. | `tool.execute.before`, `tool.execute.after` |
| `outputCap` | **Caps on tool output (A4).** Output over the cap keeps its beginning and end. One line in between says how much was left out and how to see it. Caps are in characters: 48,000 by default (about 12k tokens), 12,000 for `grep`, 10,000 for `glob` and 24,000 for `shell`. Shell keeps more of the end, where errors are. | `tool.execute.after` |
| `commentCheck` | **Comment check (A5).** After an edit, write or patch, the plugin looks at the comments that call added. Some narrate the change ("added …", "now uses …", "was changed", "as requested"), and some only restate the line below them. Those are listed in one note per file, asking the model to remove or rewrite them. The edit is never blocked, and each comment is raised once per session. Doc comments, licence headers and linter or type-checker marks are left alone. | `tool.execute.before`, `tool.execute.after` |
| `diagnostics` | **Diagnostics after edits (A6).** After an edit to a source file, the project's own fast checker runs, and its first errors are added to the result. Python gets a syntax check (compiled in memory, so no `.pyc` is written). `.js`, `.mjs` and `.cjs` files get `node --check`. TypeScript gets `node_modules/.bin/tsc --noEmit -p <dir>`, but only if that local `tsc` and a `tsconfig.json` are already there, and only errors in the edited files are shown. Each check has a hard time limit (10 s, or 30 s for tsc). When time runs out, the process group is killed. A missing checker means nothing happens, and nothing is installed. The same unchanged error list is not repeated. | `tool.execute.after` |

When a limit is reached, the plugin says so once on stderr, starting `opencode-layer:`. This happens when the todo reminders stop or a checker times out. Stdout is left to OpenCode's JSON events.

Source citations (file:line in OpenCode 2.4.3, commit 5225062b) are in the comment at the top of each module and of `server.js`.

## Turning it on

OpenCode's v2 config key is `plugins`. A local entry is a directory, given as an absolute path or as `./` relative to the config file. OpenCode loads `server.js` from it.

```json
{
  "plugins": [
    { "package": "/abs/path/to/harness/opencode-layer", "options": {} }
  ]
}
```

Every behaviour is on by default. Set one to `false` to turn it off, or pass an object to change its limits:

```json
{
  "options": {
    "commentCheck": false,
    "todoContinuation": { "maxInjections": 3, "maxIdleWithoutProgress": 2 },
    "outputCap": { "maxChars": 32000, "perTool": { "shell": { "maxChars": 16000 } } },
    "diagnostics": { "timeoutMs": 5000, "tscTimeoutMs": 20000 },
    "debug": false
  }
}
```

`tools` can map behaviours to other tool names, for example `{ "tools": { "patch": ["patch", "apply_patch"] } }`. Use it if a run renames the built-in tools.

## Tests

```sh
cd harness/opencode-layer && nice -n 19 node --test test/*.test.js
```

The tests run each behaviour against a small fake of the plugin host (`test/fake-host.js`), built from the shapes in OpenCode's source. A separate test (`test/static.test.js`) checks the plugin's code: no network modules, no `fetch`, no dynamic loading, child processes only in `lib/diagnostics.js`, no git push or commit, and no dependencies.

## ATTRIBUTION

The ideas for these behaviours come from oh-my-openagent by Yeongyu Kim (Sustainable Use License); this layer is an independent implementation written from our own specification (SPEC.md, beside this file) and contains none of its code or prompts.

No code was copied or adapted from lazycodex's MIT components (comment-checker, lsp, rules). They were read for comparison only, so this directory has no NOTICE file. If code from them is adapted later, their MIT notice (© Yeongyu Kim) goes in `NOTICE`.

The plugin API shapes come from reading OpenCode's own source (MIT, anomalyco/opencode at release 2.4.3). No OpenCode code is included.
