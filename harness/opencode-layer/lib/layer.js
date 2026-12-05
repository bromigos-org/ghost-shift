// Composes the six behaviours into one handler per OpenCode hook, in a fixed order, and makes sure
// a bug in the layer can never fail the run: every behaviour is wrapped, and only a deliberate
// read-before-write refusal is allowed to reject a tool call.

import path from "node:path"
import { commentCheck } from "./comment-check.js"
import { diagnostics } from "./diagnostics.js"
import { editRecovery } from "./edit-recovery.js"
import { resolveOptions } from "./options.js"
import { outputCap } from "./output-cap.js"
import { readBeforeWrite } from "./read-before-write.js"
import { todoContinuation } from "./todo-continuation.js"
import { createSessions, hasTool, MARK, resolveToolPath } from "./util.js"

export function createLayer({ options: raw, root, synthetic, log, notice, run } = {}) {
  const options = resolveOptions(raw)
  const noticed = new Set()
  const host = {
    root: path.resolve(root ?? process.cwd()),
    synthetic: synthetic ?? (async () => {}),
    run,
    log: (message, fields) => {
      if (log) log(message, fields)
      else if (options.debug) process.stderr.write(`${JSON.stringify({ plugin: "opencode-layer", message, ...fields })}\n`)
    },
    // A limit that is reached is said once per run, on stderr: stdout carries `--format json` events.
    notice: (key, message) => {
      if (noticed.has(key)) return
      noticed.add(key)
      if (notice) notice(message)
      else process.stderr.write(`opencode-layer: ${message}\n`)
    },
  }
  const tools = options.tools
  const sessions = createSessions()

  const parts = []
  const add = (name, factory) => {
    if (options[name].enabled) parts.push({ name, ...factory(options[name], tools, host) })
  }
  // Order matters in `after`: track first, cap the tool's own output, then add the layer's short notes.
  add("todoContinuation", todoContinuation)
  add("readBeforeWrite", readBeforeWrite)
  add("outputCap", outputCap)
  add("editRecovery", editRecovery)
  add("commentCheck", commentCheck)
  add("diagnostics", diagnostics)

  const guard = async (part, hook, call) => {
    try {
      await call()
    } catch (error) {
      if (error instanceof LayerBlock) throw error
      host.log("behaviour failed; skipped", { behaviour: part.name, hook, error: String(error?.stack ?? error) })
    }
  }

  // The session's working directory follows `cd` (core/src/tool/plugin/cd.ts:13-18) for plain paths.
  const trackCwd = (event, state) => {
    if (event.status !== "completed" || !hasTool(tools.cd, event.tool)) return
    const target = event.input?.path
    if (target === null) state.cwd = undefined
    else state.cwd = resolveToolPath(target, state.cwd ?? host.root) ?? state.cwd
  }

  const has = (hook) => parts.some((part) => typeof part[hook] === "function")

  return {
    options,
    sessions,
    hooks: {
      toolBefore: has("before"),
      toolAfter: has("after"),
      context: has("context"),
      idle: has("idle"),
    },

    async toolBefore(event) {
      const state = sessions.get(event.sessionID)
      for (const part of parts) {
        if (!part.before) continue
        await guard(part, "execute.before", async () => {
          try {
            await part.before(event, state)
          } catch (error) {
            if (error instanceof Error && error.message.startsWith(MARK)) throw new LayerBlock(error.message)
            throw error
          }
        })
      }
    },

    async toolAfter(event) {
      const state = sessions.get(event.sessionID)
      try {
        trackCwd(event, state)
      } catch (error) {
        host.log("cwd tracking failed", { error: String(error) })
      }
      for (const part of parts) {
        if (part.after) await guard(part, "execute.after", () => part.after(event, state))
      }
    },

    async context(event) {
      for (const part of parts) {
        if (part.context) await guard(part, "context", () => part.context(event))
      }
    },

    async idle(event) {
      const state = sessions.get(event.sessionID)
      for (const part of parts) {
        if (part.idle) await guard(part, "experimental.idle", () => part.idle(event, state))
      }
    },
  }
}

/** The one error the layer lets through: a deliberate refusal of a tool call. */
export class LayerBlock extends Error {}
