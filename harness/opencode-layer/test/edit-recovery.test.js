import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { test } from "node:test"
import plugin from "../server.js"
import { fakeHost, tempDir, ToolError, tools } from "./fake-host.js"

async function setup(options) {
  const root = tempDir()
  const host = fakeHost({ directory: root, options })
  await plugin.setup(host.ctx)
  return { root, host, run: tools(root) }
}

test("an edit whose oldString misses gets a re-read note first, original message kept", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "a.py"), "x = 1\n")
  const after = await host.call("edit", { path: "a.py", oldString: "x = 2", newString: "x = 3" }, run.edit)
  assert.equal(after.status, "error")
  assert.ok(after.error instanceof ToolError, "keeps the host's error class")
  assert.match(after.error.message, /^\[opencode-layer\] The edit did not apply\. .*read a\.py again/)
  assert.match(after.error.message, /Could not find oldString in a\.py/)
})

test("multiple matches, missing file and patch failures get their own notes", async () => {
  const { host } = await setup()
  const fail = (message) => () => {
    throw new ToolError({ message })
  }
  let after = await host.call("edit", { path: "b.js", oldString: "x", newString: "y" }, fail("Found 3 matches for oldString, but expected exactly one."))
  assert.match(after.error.message, /matched more than one place in b\.js/)
  after = await host.call("edit", { path: "c.js", oldString: "x", newString: "y" }, fail("File not found: c.js"))
  assert.match(after.error.message, /c\.js does not exist/)
  after = await host.call("patch", { patchText: "*** Begin Patch\n*** End Patch" }, fail("patch verification failed: Failed to find expected lines"))
  assert.match(after.error.message, /^\[opencode-layer\] The patch did not apply/)
  after = await host.call("write", { path: "d.txt", content: "" }, fail("Unable to write d.txt"))
  assert.match(after.error.message, /^\[opencode-layer\] The write failed/)
})

test("messages that already say what to do get no note", async () => {
  const { host } = await setup()
  const after = await host.call("edit", { path: "a", oldString: "x", newString: "x" }, () => {
    throw new ToolError({ message: "No changes to apply: oldString and newString are identical." })
  })
  assert.equal(after.error.message, "No changes to apply: oldString and newString are identical.")
})

test("arguments that do not fit a tool's schema, on any tool", async () => {
  const { host } = await setup()
  const after = await host.call("grep", { patern: "x" }, () => {
    throw new ToolError({ message: 'Invalid arguments for tool "grep":\n- pattern: missing\n\nUpdate the arguments and call the tool again.' })
  })
  assert.match(after.error.message, /^\[opencode-layer\] The arguments did not fit this tool/)
  assert.match(after.error.message, /Invalid arguments for tool "grep"/)
})

test("other tools' failures are left alone", async () => {
  const { host } = await setup()
  const after = await host.call("shell", { command: "false" }, () => {
    throw new ToolError({ message: "exit 1" })
  })
  assert.equal(after.error.message, "exit 1")
})

class ToolMessage {
  constructor(fields) {
    Object.assign(this, fields)
  }
}

const jsonFailure = () => ({
  type: "tool-result",
  id: "call_9",
  name: "edit",
  result: {
    type: "error",
    value: {
      error: {
        type: "tool.input-json",
        message: "The tool input could not be parsed as JSON, so the call was not executed. Reissue the call with valid JSON arguments.",
      },
      content: [],
    },
  },
})

test("a call whose JSON did not parse gets a fix-the-JSON note in the next request, once", async () => {
  const { host } = await setup()
  const ok = { type: "tool-result", id: "call_1", name: "read", result: { type: "text", value: "fine" } }
  const event = {
    sessionID: "ses_1",
    agent: "build",
    system: [],
    options: {},
    tools: {},
    messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }, new ToolMessage({ role: "tool", content: [ok, jsonFailure()] })],
  }
  await host.context(event)
  const message = event.messages[1]
  assert.ok(message instanceof ToolMessage)
  assert.equal(message.content[0], ok)
  const text = message.content[1].result.value.error.message
  assert.match(text, /could not be parsed as JSON/)
  assert.match(text, /\[opencode-layer\] Your last tool call was not valid JSON/)
  await host.context(event)
  assert.equal(event.messages[1].content[1].result.value.error.message, text, "not added twice")
})

test("the stored history is not mutated", async () => {
  const { host } = await setup()
  const part = jsonFailure()
  const original = part.result.value.error.message
  const event = { messages: [{ role: "tool", content: [part] }] }
  await host.context(event)
  assert.equal(part.result.value.error.message, original)
})

test("switched off", async () => {
  const { root, host, run } = await setup({ editRecovery: false })
  fs.writeFileSync(path.join(root, "a.py"), "x = 1\n")
  const after = await host.call("edit", { path: "a.py", oldString: "nope", newString: "y" }, run.edit)
  assert.doesNotMatch(after.error.message, /opencode-layer/)
})

test("the full note once per run of failures on the same file; repeats get a short reminder", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "a.py"), "x = 1\n")
  const miss = () => host.call("edit", { path: "a.py", oldString: "nope", newString: "y" }, run.edit)
  const first = await miss()
  assert.match(first.error.message, /The edit did not apply/)
  await host.call("read", { path: "a.py" }, run.read)
  const second = await miss()
  assert.match(second.error.message, /^\[opencode-layer\] Same kind of failure again on a\.py\./)
  assert.doesNotMatch(second.error.message, /The edit did not apply/)
  assert.ok(second.error.message.length < first.error.message.length)
  // A success ends the run of failures; the next failure gets the full note again.
  await host.call("edit", { path: "a.py", oldString: "x = 1", newString: "x = 2" }, run.edit)
  assert.match((await miss()).error.message, /The edit did not apply/)
  // A failure on another file is a new run of failures.
  fs.writeFileSync(path.join(root, "b.py"), "z\n")
  const other = await host.call("edit", { path: "b.py", oldString: "nope", newString: "y" }, run.edit)
  assert.match(other.error.message, /The edit did not apply\. .*b\.py/)
})

test("bad arguments name the wrong part when core reports it", async () => {
  const { host } = await setup()
  const message = 'Invalid arguments for tool "read":\n- path: Missing key\n- limit: Expected number, got "ten"\n\nArguments provided:\n{"limit":"ten"}\n\nUpdate the arguments and call the tool again.'
  const after = await host.call("read", { limit: "ten" }, () => {
    throw new ToolError({ message })
  })
  assert.match(after.error.message, /What was wrong:\n- path: Missing key\n- limit: Expected number, got "ten"\n/)
  const again = await host.call("read", { limit: "ten" }, () => {
    throw new ToolError({ message })
  })
  assert.match(again.error.message, /^\[opencode-layer\] The arguments for read were rejected again/)
})

test("unparseable JSON: the note says where it broke, and a repeat on the same tool is short", async () => {
  const { host } = await setup()
  const excerpt = '{"path": "a.py", "content": "x = 1",}'
  const failure = (id) => ({
    type: "tool-result",
    id,
    name: "write",
    result: {
      type: "error",
      value: {
        error: {
          type: "tool.input-json",
          message: `The tool input could not be parsed as JSON, so the call was not executed. Reissue the call with valid JSON arguments.\n\nInput excerpt (first ${excerpt.length} of ${excerpt.length} characters):\n${excerpt}`,
        },
        content: [],
      },
    },
  })
  const event = { messages: [{ role: "tool", content: [failure("c1")] }, { role: "tool", content: [failure("c2")] }] }
  await host.context(event)
  const first = event.messages[0].content[0].result.value.error.message
  const second = event.messages[1].content[0].result.value.error.message
  assert.match(first, /Your last tool call was not valid JSON\..*\nWhere it broke: .+/s)
  assert.match(second, /The arguments for write were rejected again/)
})
