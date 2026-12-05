import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { test } from "node:test"
import plugin from "../server.js"
import { classify, commentOf } from "../lib/comment-check.js"
import { fakeHost, tempDir, textOf, tools } from "./fake-host.js"

async function setup(options = { diagnostics: false }) {
  const root = tempDir()
  const host = fakeHost({ directory: root, options })
  await plugin.setup(host.ctx)
  return { root, host, run: tools(root) }
}

test("an edit that adds change-narrating comments gets one note listing them, with line numbers", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "app.js"), "function load() {\n  return fetchAll()\n}\n")
  const after = await host.call(
    "edit",
    {
      path: "app.js",
      oldString: "  return fetchAll()",
      newString: "  // added retry for flaky network\n  const rows = retry(fetchAll) // now uses retry\n  return rows",
    },
    run.edit,
  )
  assert.equal(after.status, "completed")
  const text = textOf(after.result)
  assert.match(text, /^Edited app\.js/)
  const notes = text.split("\n").filter((line) => line.startsWith("[opencode-layer] Comment check"))
  assert.equal(notes.length, 1, "one note per file per edit")
  assert.match(text, /- line 2: \/\/ added retry for flaky network  \(narrates the change\)/)
  assert.match(text, /- line 3: const rows = retry\(fetchAll\) \/\/ now uses retry  \(describes what changed \('now …'\)\)/)
})

test("the same comment is raised once per session, not on every later edit", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "a.py"), "x = 1\n")
  const first = await host.call("edit", { path: "a.py", oldString: "x = 1", newString: "# changed x to 2\nx = 2" }, run.edit)
  assert.match(textOf(first.result), /changed x to 2/)
  const second = await host.call("edit", { path: "a.py", oldString: "x = 2", newString: "x = 3" }, run.edit)
  assert.doesNotMatch(textOf(second.result), /Comment check/)
  await host.call("read", { path: "a.py" }, run.read)
  const rewrite = await host.call("write", { path: "a.py", content: "# changed x to 2\nx = 4\n" }, run.write)
  assert.doesNotMatch(textOf(rewrite.result), /Comment check/)
})

test("a write only checks lines it added, and a comment that restates the next line counts", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "b.py"), "# fixed the parser\nimport os\n")
  await host.call("read", { path: "b.py" }, run.read)
  const after = await host.call(
    "write",
    { path: "b.py", content: "# fixed the parser\nimport os\n\ndef f(result):\n    # return result\n    return result\n" },
    run.write,
  )
  const text = textOf(after.result)
  assert.doesNotMatch(text, /fixed the parser/, "an existing comment is not the model's new narration")
  assert.match(text, /- line 5: # return result  \(restates the next line\)/)
})

test("a patch's added comments are checked", async () => {
  const { root, host } = await setup()
  fs.writeFileSync(path.join(root, "c.go"), "package c\n")
  const patchText = ["*** Begin Patch", "*** Update File: c.go", "@@", " package c", "+// Updated to use the new client", "+var x = 1", "*** End Patch"].join("\n")
  const after = await host.call("patch", { patchText }, () => {
    fs.writeFileSync(path.join(root, "c.go"), "package c\n// Updated to use the new client\nvar x = 1\n")
    return { output: {}, content: "Success. Updated the following files:\nM c.go" }
  })
  assert.match(textOf(after.result), /Comment check for c\.go[\s\S]*line 2: \/\/ Updated to use the new client/)
})

test("explanations, doc comments, licence headers, linter marks and non-code files are left alone", async () => {
  const { host, run } = await setup()
  const content = [
    "// SPDX-License-Identifier: MIT",
    "// Copyright (c) 2026 Example",
    "/**",
    " * This function returns the user.",
    " */",
    "/// Added in the public API.",
    "// Retry once because the proxy drops the first request after idle.",
    "// eslint-disable-next-line no-console",
    "console.log(x) // eslint-disable-line",
    "// TODO: handle timeouts",
    "const url = 'http://example.com' // a link",
  ].join("\n")
  const after = await host.call("write", { path: "d.ts", content }, run.write)
  assert.doesNotMatch(textOf(after.result), /Comment check/)
  const md = await host.call("write", { path: "notes.md", content: "<!-- added this section -->\n# Notes\n" }, run.write)
  assert.doesNotMatch(textOf(md.result), /Comment check/)
})

test("classify and commentOf", () => {
  assert.equal(classify("added logging"), "narrates the change")
  assert.equal(classify("This function returns the user"), "restates what the code is")
  assert.equal(classify("This function must be called with the lock held"), undefined)
  assert.equal(classify("was changed from 10 to 20"), "narrates the change")
  assert.equal(classify("as requested in the ticket"), "narrates the change")
  assert.equal(classify("increment the counter", "counter += 1"), undefined)
  assert.equal(classify("import os", "import os"), "restates the next line")
  assert.equal(classify("noqa: E501"), undefined)
  assert.equal(commentOf("x = 'a # b'", "hash"), undefined)
  assert.equal(commentOf("#!/usr/bin/env python3", "hash"), undefined)
  assert.deepEqual(commentOf("  y = 2  # was changed", "hash"), { text: "was changed", code: "y = 2" })
})

test("switched off", async () => {
  const { host, run } = await setup({ commentCheck: false, diagnostics: false })
  const after = await host.call("write", { path: "e.js", content: "// added this\nconst a = 1\n" }, run.write)
  assert.doesNotMatch(textOf(after.result), /Comment check/)
})
