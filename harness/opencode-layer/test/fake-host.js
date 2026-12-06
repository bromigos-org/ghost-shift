// A small fake of the OpenCode 2.4.3 plugin host, shaped after its source:
// - ctx: packages/plugin/src/promise/plugin.ts:27-62 (app, location, options, tool, session …)
// - hook registration returns { dispose } (packages/plugin/src/promise/registration.ts:1-19)
// - tool execute.before: callbacks run in order; a throw rejects the call as a Tool.Error, and only
//   `tool` and `input` are copied back (packages/plugin/src/promise/adapter.ts:271-284, core/src/tool.ts:167-177, 242-246)
// - tool execute.after: callbacks see a shallow copy; `result` / `error` are copied back
//   (packages/plugin/src/promise/adapter.ts:285-296, core/src/tool.ts:179-231)
// - session hooks get the event itself (packages/plugin/src/promise/adapter.ts:681-683)
// - events: ctx.event.subscribe({ types, signal }) yields events in order (server plugin docs, "Events");
//   idle() emits session.execution.succeeded, and any synthetic message the plugin sends then starts the next run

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

  const bus = eventBus()
  const ctx = {
    event: { subscribe: bus.subscribe },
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

  /**
   * A run ends: true when the plugin sent a synthetic message (which starts the next run).
   * `background` is work still running for the session, given as the events that started it; it ends
   * right after, as when a shell or child finishes and wakes the session.
   */
  async function idle({ sessionID = "ses_1", background = [] } = {}) {
    const before = synthetic.length
    const ends = []
    for (const [i, work] of background.entries()) {
      if (work.kind === "subagent") {
        const child = work.childID ?? `${work.sessionID}_child${i}`
        await bus.emit({ type: "session.created", data: { sessionID: child, parentID: work.sessionID } })
        await bus.emit({ type: "session.execution.started", data: { sessionID: child } })
        ends.push({ type: "session.execution.failed", data: { sessionID: child, error: { message: "test" } } })
      } else {
        const shell = { id: work.shellID ?? `sh_${i}`, command: work.command }
        await bus.emit({ type: "session.shell.started", data: { sessionID: work.sessionID, shell } })
        ends.push({ type: "session.shell.ended", data: { sessionID: work.sessionID, shell, output: { output: "", cursor: 0, size: 0, truncated: false } } })
      }
    }
    await bus.emit({ type: "session.execution.started", data: { sessionID } })
    await bus.emit({ type: "session.execution.succeeded", data: { sessionID } })
    for (const event of ends) await bus.emit(event)
    return synthetic.length > before
  }

  return { ctx, registered, synthetic, call, context, idle, subscribers: bus.count }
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

/**
 * The host's event stream. emit() resolves once every subscriber has finished with the event, which a
 * subscriber shows by asking for the next one (the plugin's for-await loop handles one event at a time).
 */
function eventBus() {
  const subscribers = new Set()
  function subscribe({ types, signal } = {}) {
    const sub = { types, queue: [], wake: null, handled: null }
    subscribers.add(sub)
    signal?.addEventListener("abort", () => {
      subscribers.delete(sub)
      sub.wake?.({ done: true, value: undefined })
      sub.handled?.()
    })
    return {
      [Symbol.asyncIterator]() {
        return this
      },
      next() {
        sub.handled?.()
        sub.handled = null
        if (signal?.aborted) return Promise.resolve({ done: true, value: undefined })
        if (sub.queue.length) return Promise.resolve({ done: false, value: sub.queue.shift() })
        return new Promise((resolve) => (sub.wake = resolve))
      },
      return() {
        subscribers.delete(sub)
        return Promise.resolve({ done: true, value: undefined })
      },
    }
  }
  async function emit(event) {
    const waits = []
    for (const sub of subscribers) {
      if (sub.types && !sub.types.includes(event.type)) continue
      waits.push(new Promise((resolve) => (sub.handled = resolve)))
      if (sub.wake) {
        const wake = sub.wake
        sub.wake = null
        wake({ done: false, value: event })
      } else sub.queue.push(event)
    }
    await Promise.all(waits)
  }
  return { subscribe, emit, count: () => subscribers.size }
}
