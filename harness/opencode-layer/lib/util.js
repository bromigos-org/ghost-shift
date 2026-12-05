// Shared helpers: paths, tool-result content, error rewriting and per-session state.
// Only node built-ins; nothing here touches the network or spawns processes.

import fs from "node:fs"
import os from "node:os"
import path from "node:path"

export const MARK = "[opencode-layer]"

/**
 * Per-session state. Everything is in memory: one ticket per run, so a restart starting
 * fresh is the safe outcome (the todo loop comes back with a clean budget, not an endless one).
 */
export function createSessions() {
  const sessions = new Map()
  return {
    get(sessionID) {
      const key = String(sessionID ?? "")
      let state = sessions.get(key)
      if (!state) {
        state = {
          cwd: undefined,
          reads: new Map(),
          todos: [],
          progress: false,
          idleWithoutProgress: 0,
          injections: 0,
          stopped: false,
          flaggedComments: new Set(),
          before: new Map(),
        }
        sessions.set(key, state)
      }
      return state
    },
    size: () => sessions.size,
  }
}

/** Resolve a path the model typed, the way core does: `~` is home, relative is against the working directory. */
export function resolveToolPath(text, base) {
  if (typeof text !== "string" || text.trim() === "") return undefined
  // `local:/x`, `gpu:/x`, `wrk_…:/x` address other environments (core/src/file-access.ts); not ours to judge.
  if (/^[A-Za-z][\w-]*:(?!\\)/.test(text) && !/^[A-Za-z]:[\\/]/.test(text)) return undefined
  const home = os.homedir()
  const expanded = text === "~" ? home : text.startsWith("~/") ? path.join(home, text.slice(2)) : text
  return path.resolve(base, expanded)
}

export function isInside(root, file) {
  const rel = path.relative(root, file)
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel))
}

export function statFile(file) {
  try {
    const info = fs.statSync(file)
    return info.isFile() ? { mtimeMs: info.mtimeMs, size: info.size } : undefined
  } catch {
    return undefined
  }
}

export function readSmall(file, limit = 2 * 1024 * 1024) {
  try {
    const info = fs.statSync(file)
    if (!info.isFile() || info.size > limit) return undefined
    return fs.readFileSync(file, "utf8")
  } catch {
    return undefined
  }
}

/**
 * The content a tool result shows the model, as an array. Mirrors normalizeContent in
 * core/src/tool/runtime.ts:321-334: a string becomes one text part, an empty or missing
 * content falls back to the stringified structured output.
 */
export function contentOf(result) {
  const value = result?.content
  if (typeof value === "string") return [{ type: "text", text: value }]
  if (Array.isArray(value) && value.length > 0) return [...value]
  const output = result?.output
  if (output === undefined) return [{ type: "text", text: "" }]
  if (typeof output === "string") return [{ type: "text", text: output }]
  try {
    return [{ type: "text", text: JSON.stringify(output) ?? String(output) }]
  } catch {
    return [{ type: "text", text: String(output) }]
  }
}

export function appendText(result, text) {
  return { ...result, content: [...contentOf(result), { type: "text", text }] }
}

/**
 * A copy of a Tool.Error with a new message. The host class is reused when it takes the
 * `{ message, error, metadata }` fields (packages/schema/src/tool.ts:106-110); otherwise a plain
 * record, which core turns back into a Tool.Error (core/src/tool.ts:508-518).
 */
export function withErrorMessage(error, message) {
  const fields = {
    message,
    ...(error && error.error !== undefined ? { error: error.error } : {}),
    ...(error && error.metadata && typeof error.metadata === "object" ? { metadata: error.metadata } : {}),
  }
  const Ctor = error?.constructor
  if (typeof Ctor === "function" && Ctor !== Object) {
    try {
      const copy = new Ctor(fields)
      if (copy && copy.message === message) return copy
    } catch {
      // Fall through to the plain record.
    }
  }
  return fields
}

export function errorMessage(error) {
  if (!error) return ""
  if (typeof error === "string") return error
  return typeof error.message === "string" ? error.message : String(error)
}

/** Files a `patch` call names, from its patchText (core/src/tool/patch.txt). Move targets replace sources. */
export function patchSections(patchText) {
  if (typeof patchText !== "string") return []
  const sections = []
  let current
  for (const line of patchText.split(/\r?\n/)) {
    const header = /^\*\*\* (Add|Update|Delete) File: (.+?)\s*$/.exec(line)
    if (header) {
      current = { kind: header[1].toLowerCase(), path: header[2], added: [], removed: [], after: [] }
      sections.push(current)
      continue
    }
    const move = /^\*\*\* Move to: (.+?)\s*$/.exec(line)
    if (move && current) {
      current.path = move[1]
      continue
    }
    if (!current || line.startsWith("***")) continue
    if (line.startsWith("@@")) {
      current.after.push(null)
      continue
    }
    if (line.startsWith("+")) {
      current.added.push(line.slice(1))
      current.after.push(line.slice(1))
    } else if (line.startsWith("-")) {
      current.removed.push(line.slice(1))
    } else if (line.startsWith(" ")) {
      current.after.push(line.slice(1))
    }
  }
  return sections
}

export function lines(text) {
  return typeof text === "string" ? text.split(/\r?\n/) : []
}

/** Lines of `after` that are not in `before`, counting repeats (a multiset difference), with their index in `after`. */
export function newLines(before, after) {
  const counts = new Map()
  for (const line of before) counts.set(line, (counts.get(line) ?? 0) + 1)
  const added = []
  after.forEach((line, index) => {
    const left = counts.get(line) ?? 0
    if (left > 0) counts.set(line, left - 1)
    else added.push(index)
  })
  return added
}

export function hasTool(list, name) {
  return Array.isArray(list) && list.includes(name)
}
