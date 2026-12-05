import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { test } from "node:test"
import plugin from "../server.js"
import { createLayer } from "../lib/layer.js"
import { findOnPath } from "../lib/diagnostics.js"
import { fakeHost, tempDir, textOf, tools } from "./fake-host.js"

const options = { commentCheck: false, readBeforeWrite: false }

async function setup(extra = {}) {
  const root = tempDir()
  const host = fakeHost({ directory: root, options: { ...options, ...extra } })
  await plugin.setup(host.ctx)
  return { root, host, run: tools(root) }
}

const hasPython = Boolean(findOnPath("python3"))
const hasNode = Boolean(findOnPath("node"))

test("Python: a syntax error after a write is appended; nothing is written next to the file", { skip: !hasPython }, async () => {
  const { root, host, run } = await setup()
  const after = await host.call("write", { path: "pkg/bad.py", content: "def f(:\n    return 1\n" }, run.write)
  const text = textOf(after.result)
  assert.match(text, /\[opencode-layer\] python3 compile found errors in pkg\/bad\.py; fix them before moving on:/)
  assert.match(text, /bad\.py:1:\d+: SyntaxError/)
  assert.ok(!fs.existsSync(path.join(root, "pkg", "__pycache__")), "no .pyc written")
  const good = await host.call("write", { path: "pkg/good.py", content: "def f():\n    return 1\n" }, run.write)
  assert.doesNotMatch(textOf(good.result), /opencode-layer/)
})

test("JavaScript: node --check after an edit", { skip: !hasNode }, async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "a.mjs"), "export const a = 1\n")
  const after = await host.call("edit", { path: "a.mjs", oldString: "= 1", newString: "= (1" }, run.edit)
  assert.match(textOf(after.result), /\[opencode-layer\] node --check found errors in a\.mjs/)
  assert.match(textOf(after.result), /SyntaxError/)
})

test("an unchanged error list is not repeated; a new one is, and a fix clears it", { skip: !hasPython }, async () => {
  const { host, run } = await setup()
  const bad = await host.call("write", { path: "c.py", content: "x = (\n" }, run.write)
  assert.match(textOf(bad.result), /found errors in c\.py/)
  const same = await host.call("write", { path: "c.py", content: "x = (\n" }, run.write)
  assert.doesNotMatch(textOf(same.result), /found errors/)
  const different = await host.call("write", { path: "c.py", content: "def (:\n" }, run.write)
  assert.match(textOf(different.result), /found errors in c\.py/)
  await host.call("write", { path: "c.py", content: "x = 1\n" }, run.write)
  const back = await host.call("write", { path: "c.py", content: "def (:\n" }, run.write)
  assert.match(textOf(back.result), /found errors in c\.py/, "after a clean check the list is shown again")
})

function fakeTsc(dir, script) {
  fs.mkdirSync(path.join(dir, "node_modules", ".bin"), { recursive: true })
  const tsc = path.join(dir, "node_modules", ".bin", "tsc")
  fs.writeFileSync(tsc, `#!/bin/sh\n${script}\n`)
  fs.chmodSync(tsc, 0o755)
  fs.writeFileSync(path.join(dir, "tsconfig.json"), "{}\n")
}

test("TypeScript: nothing runs without a local tsc and tsconfig.json", async () => {
  const calls = []
  const root = tempDir()
  const layer = createLayer({ root, options, run: async (...args) => (calls.push(args), { code: 0, output: "" }) })
  fs.writeFileSync(path.join(root, "x.ts"), "const a: number = 1\n")
  const event = { tool: "write", sessionID: "s", id: "c", status: "completed", input: { path: "x.ts", content: "" }, result: { content: "Wrote x.ts" } }
  await layer.toolAfter(event)
  assert.equal(calls.length, 0)
  assert.equal(event.result.content, "Wrote x.ts")
})

test("TypeScript: the project's own tsc, errors for the edited file only", async () => {
  const { root, host, run } = await setup()
  fakeTsc(
    root,
    [
      'echo "src/other.ts(3,1): error TS2304: Cannot find name \'old\'."',
      'echo "src/x.ts(1,7): error TS2322: Type \'string\' is not assignable to type \'number\'."',
      "exit 2",
    ].join("\n"),
  )
  const after = await host.call("write", { path: "src/x.ts", content: "const a: number = 'b'\n" }, run.write)
  const text = textOf(after.result)
  assert.match(text, /\[opencode-layer\] tsc --noEmit found errors in src\/x\.ts/)
  assert.match(text, /src\/x\.ts\(1,7\): error TS2322/)
  assert.doesNotMatch(text, /other\.ts/)
})

test("a check that runs too long is stopped at its hard limit; the result is untouched and the limit said once", async () => {
  const root = tempDir()
  fakeTsc(root, "sleep 30")
  const notices = []
  const layer = createLayer({ root, options: { ...options, diagnostics: { tscTimeoutMs: 300 } }, notice: (text) => notices.push(text) })
  fs.writeFileSync(path.join(root, "y.ts"), "x\n")
  const event = { tool: "write", sessionID: "s", id: "c", status: "completed", input: { path: "y.ts", content: "x\n" }, result: { content: "Wrote y.ts" } }
  const started = Date.now()
  await layer.toolAfter(event)
  await layer.toolAfter({ ...event, id: "c2", result: { content: "Wrote y.ts" } })
  assert.ok(Date.now() - started < 10_000)
  assert.equal(event.result.content, "Wrote y.ts")
  assert.equal(notices.length, 1)
  assert.match(notices[0], /tsc --noEmit took longer than 300 ms and was stopped/)
})

test("files outside the working tree are never checked", async () => {
  const calls = []
  const root = tempDir()
  const outside = tempDir()
  fs.writeFileSync(path.join(outside, "z.py"), "x = (\n")
  const layer = createLayer({ root, options, run: async (...args) => (calls.push(args), { code: 1, output: "err" }) })
  await layer.toolAfter({ tool: "edit", sessionID: "s", id: "c", status: "completed", input: { path: path.join(outside, "z.py") }, result: { content: "ok" } })
  assert.equal(calls.length, 0)
})

test("switched off", { skip: !hasPython }, async () => {
  const { host, run } = await setup({ diagnostics: false })
  const after = await host.call("write", { path: "d.py", content: "def f(:\n" }, run.write)
  assert.doesNotMatch(textOf(after.result), /opencode-layer/)
})
