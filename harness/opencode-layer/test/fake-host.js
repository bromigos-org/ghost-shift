// A small fake of the OpenCode 2.4.3 plugin host, shaped after its source:
// - ctx: packages/plugin/src/promise/plugin.ts:27-62 (app, location, options, tool, session …)
// - hook registration returns { dispose } (packages/plugin/src/promise/registration.ts:1-19)
// - tool execute.before: callbacks run in order; a throw rejects the call as a Tool.Error, and only
//   `tool` and `input` are copied back (packages/plugin/src/promise/adapter.ts:271-284, core/src/tool.ts:167-177, 242-246)
// - tool execute.after: callbacks see a shallow copy; `result` / `error` are copied back
//   (packages/plugin/src/promise/adapter.ts:285-296, core/src/tool.ts:179-231)
// - session hooks get the event itself (packages/plugin/src/promise/adapter.ts:681-683)
// - the idle loop: run the hook; if it admitted input, the model takes another turn (core/src/session/runner/llm.ts:181-193)

import fs from "node:fs"
import os from "node:os"
import path from "node:path"

export class ToolError extends Error {
  constructor(fields) {
    super(fields?.message)
    this._tag = "Tool.Error"
    if (fields?.error !== undefined) this.error = fields.error
    if (fields?.metadata !== undefined) this.metadata = fields.metadata
  }
}

const toolError = (error) =>
  error instanceof ToolError ? error : new ToolError({ message: error instanceof Error ? error.message : String(error), error })

export function tempDir(prefix = "layer-") {
  const base = process.env.LAYER_TEST_TMP ?? os.tmpdir()
  fs.mkdirSync(base, { recursive: true })
  return fs.realpathSync(fs.mkdtempSync(path.join(base, prefix)))
}

export function fakeHost({ directory, options = {} } = {}) {
  const registered = { tool: [], session: [] }
  const synthetic = []
  let counter = 0
  const register = (domain) => async (name, callback) => {
    const entry = { name, callback }
    registered[domain].push(entry)
    return {
      dispose: async () => {
        const index = registered[domain].indexOf(entry)
        if (index !== -1) registered[domain].splice(index, 1)
      },
    }
  }
  const callbacks = (domain, name) => registered[domain].filter((entry) => entry.name === name).map((entry) => entry.callback)

  const ctx = {
    app: { name: "opencode", version: "2.4.3", channel: "test" },
    location: { directory },
    options,
    tool: { hook: register("tool") },
    session: {
      hook: register("session"),
      synthetic: async (input) => {
        synthetic.push(input)
        return { data: { id: `msg_${++counter}` } }
      },
    },
  }

  /** One tool call through before → execute → after, as core runs it. Returns what the model would get. */
  async function call(tool, input, execute, { sessionID = "ses_1" } = {}) {
    const id = `call_${++counter}`
    const event = { tool, codemode: false, sessionID, agent: "build", messageID: "msg_0", id, input }
    for (const callback of callbacks("tool", "execute.before")) {
      const adapted = { ...event }
      try {
        await callback(adapted)
      } catch (error) {
        return { status: "rejected", error: toolError(error) }
      }
      event.tool = adapted.tool
      event.input = adapted.input
    }
    let after
    try {
      const result = await execute(event.input)
      after = { ...event, status: "completed", result }
    } catch (error) {
      after = { ...event, status: "error", error: toolError(error) }
    }
    for (const callback of callbacks("tool", "execute.after")) {
      const adapted = { ...after }
      await callback(adapted)
      if (after.status === "completed") after.result = adapted.result
      else after.error = adapted.error
    }
    return after
  }

  async function context(event) {
    for (const callback of callbacks("session", "context")) await callback(event)
    return event
  }

  /** The runner's idle step: true when a hook admitted input (the session keeps going). */
  async function idle({ sessionID = "ses_1", background = [] } = {}) {
    const before = synthetic.length
    for (const callback of callbacks("session", "experimental.idle")) await callback({ sessionID, background })
    return synthetic.length > before
  }

  return { ctx, registered, synthetic, call, context, idle }
}

export function textOf(result) {
  const content = result?.content
  if (typeof content === "string") return content
  if (Array.isArray(content)) return content.filter((part) => part.type === "text").map((part) => part.text).join("\n")
  return typeof result?.output === "string" ? result.output : JSON.stringify(result?.output ?? "")
}

/** Minimal stand-ins for the built-in tools, enough for the behaviours to see realistic results. */
export function tools(root) {
  const abs = (p) => path.resolve(root, p)
  return {
    read: (input) => {
      const text = fs.readFileSync(abs(input.path), "utf8")
      return { output: { output: text, path: input.path }, content: text.split("\n").map((line, i) => `${i + 1}: ${line}`).join("\n") }
    },
    write: (input) => {
      fs.mkdirSync(path.dirname(abs(input.path)), { recursive: true })
      fs.writeFileSync(abs(input.path), input.content)
      return { output: `Wrote ${input.path}`, content: `Wrote ${input.path}` }
    },
    edit: (input) => {
      const text = fs.readFileSync(abs(input.path), "utf8")
      if (!text.includes(input.oldString)) {
        throw new ToolError({ message: `Could not find oldString in ${input.path}. It must match exactly, including whitespace and indentation.` })
      }
      fs.writeFileSync(abs(input.path), text.replace(input.oldString, input.newString))
      return { output: `Edited ${input.path}`, content: `Edited ${input.path}` }
    },
  }
}
