import assert from "node:assert/strict"
import { test } from "node:test"
import plugin from "../server.js"
import { createLayer } from "../lib/layer.js"
import { resolveOptions } from "../lib/options.js"
import { fakeHost, tempDir } from "./fake-host.js"

test("default export is the { id, setup } shape core/src/plugin/module.ts:81-94 accepts", () => {
  assert.equal(typeof plugin.id, "string")
  assert.equal(typeof plugin.setup, "function")
})

test("setup registers only documented hooks, subscribes to events, and cleanup undoes both", async () => {
  const host = fakeHost({ directory: tempDir() })
  const cleanup = await plugin.setup(host.ctx)
  assert.deepEqual(host.registered.tool.map((entry) => entry.name).sort(), ["execute.after", "execute.before"])
  assert.deepEqual(host.registered.session.map((entry) => entry.name).sort(), ["context"])
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(host.subscribers(), 1)
  await cleanup()
  assert.equal(host.registered.tool.length + host.registered.session.length, 0)
  assert.equal(host.subscribers(), 0)
})

test("no experimental hook names are used", async () => {
  const fs = await import("node:fs")
  const source = fs.readFileSync(new URL("../server.js", import.meta.url), "utf8").replace(/^\s*\/\/.*$/gm, "")
  assert.doesNotMatch(source, /experimental\./)
})

test("every behaviour can be switched off", async () => {
  const off = { todoContinuation: false, editRecovery: false, readBeforeWrite: false, outputCap: false, commentCheck: false, diagnostics: false }
  const host = fakeHost({ directory: tempDir(), options: off })
  await plugin.setup(host.ctx)
  assert.equal(host.registered.tool.length + host.registered.session.length, 0)
})

test("options: true, false and override objects", () => {
  const options = resolveOptions({ outputCap: { maxChars: 20_000, perTool: { shell: { maxChars: 300 } } }, commentCheck: false })
  assert.equal(options.outputCap.enabled, true)
  assert.equal(options.outputCap.maxChars, 20_000)
  assert.equal(options.outputCap.perTool.shell.maxChars, 300)
  assert.equal(options.outputCap.perTool.shell.tailShare, 0.6)
  assert.equal(options.outputCap.perTool.grep.maxChars, 12_000)
  assert.equal(resolveOptions({ outputCap: { maxChars: 400 } }).outputCap.perTool.grep.maxChars, 400, "a lower global cap lowers the built-in ones")
  assert.equal(options.commentCheck.enabled, false)
  assert.equal(options.diagnostics.enabled, true)
  assert.equal(options.todoContinuation.maxInjections, 5)
})

test("a bug inside a behaviour never fails the tool call or the run", async () => {
  const layer = createLayer({ root: tempDir(), log: () => {}, notice: () => {} })
  const hostile = new Proxy(
    {},
    {
      get() {
        throw new Error("boom")
      },
    },
  )
  await layer.toolBefore({ tool: "write", sessionID: "s", id: "c1", input: hostile })
  await layer.toolAfter({ tool: "edit", sessionID: "s", id: "c1", status: "completed", input: hostile, result: { content: "ok" } })
  await layer.context({ messages: [hostile] })
  await layer.idle({ sessionID: "s", background: hostile })
})
