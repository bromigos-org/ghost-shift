import assert from "node:assert/strict"
import { test } from "node:test"
import plugin from "../server.js"
import { cut } from "../lib/output-cap.js"
import { fakeHost, tempDir, textOf } from "./fake-host.js"

async function setup(options) {
  const host = fakeHost({ directory: tempDir(), options })
  await plugin.setup(host.ctx)
  return host
}

const numbered = (count, width = 60) =>
  Array.from({ length: count }, (_, i) => `line ${String(i + 1).padStart(6, "0")} ${"x".repeat(width)}`).join("\n")

test("output above the 48,000-character default keeps head and tail with a marker of what was cut", async () => {
  const host = await setup()
  const big = numbered(2000)
  assert.ok(big.length > 48_000)
  const after = await host.call("read", { path: "big.txt" }, () => ({ content: big }))
  const text = textOf(after.result)
  assert.ok(text.length < 48_000 + 400, `capped: ${text.length}`)
  assert.match(text, /^line 000001 /)
  assert.match(text, /line 002000 x+$/)
  assert.match(text, /\n\[opencode-layer\] left out \d+ characters \(\d+ lines\) from the middle of this output; to see them, narrow the search .*read a range/)
})

test("grep, glob and shell are capped tighter; shell keeps more of the tail", async () => {
  const host = await setup()
  const medium = numbered(400) // ~29k chars: under the default cap, over grep's and shell's
  const grep = textOf((await host.call("grep", { pattern: "x" }, () => ({ content: medium }))).result)
  assert.ok(grep.length < 12_000 + 400)
  const shell = textOf((await host.call("shell", { command: "make" }, () => ({ content: medium }))).result)
  assert.ok(shell.length < 24_000 + 400)
  const [head, tail] = shell.split(/\[opencode-layer\] left out .*\n/)
  assert.ok(tail.length > head.length, "shell keeps more of the end, where errors are")
  const read = textOf((await host.call("read", { path: "m" }, () => ({ content: medium }))).result)
  assert.equal(read, medium)
})

test("small output, structured output and non-text parts are left as they are", async () => {
  const host = await setup()
  const small = await host.call("glob", { pattern: "*" }, () => ({ output: { files: ["a"] }, content: "a" }))
  assert.deepEqual(small.result, { output: { files: ["a"] }, content: "a" })
  const image = { type: "file", uri: "data:image/png;base64,AAAA", mime: "image/png" }
  const after = await host.call("read", { path: "i" }, () => ({ content: [{ type: "text", text: numbered(2000) }, image] }))
  assert.deepEqual(after.result.content.at(-1), image)
})

test("the cap is an option", async () => {
  const host = await setup({ outputCap: { maxChars: 2_000 } })
  const after = await host.call("read", { path: "m" }, () => ({ content: numbered(200) }))
  assert.ok(textOf(after.result).length < 2_000 + 400)
})

test("cut breaks on line boundaries", () => {
  const text = numbered(100)
  const out = cut(text, 1000, 0.5)
  const [head, tail] = out.split(/\n\[opencode-layer\][^\n]*\n/)
  assert.ok(head.split("\n").every((line) => /^line \d{6} x+$/.test(line)))
  assert.ok(tail.split("\n").every((line) => /^line \d{6} x+$/.test(line)))
})

test("switched off", async () => {
  const host = await setup({ outputCap: false })
  const big = numbered(2000)
  assert.equal(textOf((await host.call("read", { path: "b" }, () => ({ content: big }))).result), big)
})
