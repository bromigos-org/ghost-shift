// Behaviour 2 (LAYER-SPEC A2): a short, targeted note when an edit fails or a tool call's arguments are bad,
// so the model re-reads instead of guessing.
//
// Two places it can happen in OpenCode 2.4.3:
// - The call ran and failed (edit miss, patch mismatch, arguments that do not fit the schema:
//   "Invalid arguments for tool …", core/src/tool/runtime.ts:136). Tool `execute.after` gets
//   `status: "error"` with a mutable `error` (packages/plugin/src/promise/tool.ts:62-80; the Promise
//   adapter copies it back at packages/plugin/src/promise/adapter.ts:285-296). The note goes first,
//   as core's own tool-repair note does, so it survives the output limit (core/src/plugin/tool-input-repair.ts:82-96).
// - The arguments were not JSON at all. Then the call never runs and no tool hook sees it
//   (core/src/session/runner/publish-llm-event.ts:340-354, 51-56); the failure reaches the model as an
//   error tool result in the next request. The session `context` hook can edit those request
//   messages just before dispatch (packages/plugin/src/promise/session.ts:40-43, 210;
//   core/src/session/model-request.ts:460-462). Error results are `{ type: "error", value: { error, content } }`
//   (core/src/session/runner/to-llm-message.ts:132-141).

import { errorMessage, hasTool, MARK, withErrorMessage } from "./util.js"

// LAYER-SPEC A2: a note next to the failure; for an edit, read the file again and use its current
// text exactly; for bad arguments, re-send with valid ones, naming the wrong part when known. The full
// note is given once per run of consecutive failures on the same file or tool; repeats get a short reminder.
export const NOTES = {
  editMiss: (file) =>
    `${MARK} The edit did not apply. Do not guess at the text: read ${file} again with the read tool, then copy the exact current lines (same indentation and whitespace, without line-number prefixes) into oldString.`,
  editMany: (file) =>
    `${MARK} oldString matched more than one place in ${file}. Read the file again and include enough surrounding lines to make it unique, or set replaceAll if every occurrence should change.`,
  editMissingFile: (file) => `${MARK} ${file} does not exist. Check the path with glob, or use write to create a new file.`,
  editOther: (file) =>
    `${MARK} The edit failed. Read ${file} again with the read tool before the next attempt and build the change from its exact current text.`,
  write: (file) =>
    `${MARK} The write failed. Check the path, read ${file} (or list its folder) first, then retry with the complete intended content.`,
  patch: () =>
    `${MARK} The patch did not apply. Read each file it touches again and rebuild the patch from their exact current text (context and - lines must match exactly), or make the change with edit, one file at a time.`,
  args: (detail) =>
    `${MARK} The arguments did not fit this tool. Re-send the call as one JSON object whose field names, types and required fields match the tool's parameters exactly.${detail ? `\nWhat was wrong:\n${detail}` : ""}`,
  json: (detail) =>
    `${MARK} Your last tool call was not valid JSON. Re-send it as a single JSON object: double-quoted keys and strings, \\" and \\n escaped inside strings, no trailing commas, no comments, no code fences. If the content is long, split the change into smaller calls.${detail ? `\nWhere it broke: ${detail}` : ""}`,
  again: (what) => `${MARK} Same kind of failure again on ${what}. Read it fresh before the next try instead of resending a variation of the same call.`,
  againArgs: (tool) => `${MARK} The arguments for ${tool} were rejected again. Check each field against the tool's parameters before re-sending.`,
}

const BAD_ARGS = /^(Invalid arguments for tool|Invalid tool input)/

// core/src/tool/runtime.ts:136 lists the problems between the first line and "Arguments provided:".
export function argumentDetail(message) {
  const rows = message.split("\n").slice(1)
  const end = rows.findIndex((row) => /^Arguments provided:/.test(row))
  return (end === -1 ? rows : rows.slice(0, end))
    .map((row) => row.trimEnd())
    .filter((row) => row.trim() !== "")
    .slice(0, 6)
    .join("\n")
}

// core/src/session/runner/publish-llm-event.ts:630-638 appends the start of the raw input; when it is
// whole, parsing it here names the place the JSON broke.
export function jsonDetail(message) {
  const match = /Input excerpt \(first (\d+) of (\d+) characters\):\n([\s\S]*)$/.exec(message)
  if (!match || match[1] !== match[2]) return undefined
  try {
    JSON.parse(match[3])
    return undefined
  } catch (error) {
    return String(error?.message ?? error).split("\n")[0].slice(0, 200)
  }
}

function fileOf(event) {
  return typeof event.input?.path === "string" && event.input.path ? event.input.path : undefined
}

/** The full note for this failure, or undefined when the failure already says what to do. */
export function noteFor(event, tools) {
  const message = errorMessage(event.error)
  if (message.includes(MARK)) return undefined
  if (BAD_ARGS.test(message)) return NOTES.args(argumentDetail(message))
  const file = fileOf(event) ?? "the file"
  if (hasTool(tools.edit, event.tool)) {
    // Messages from core/src/tool/plugin/edit.ts:284-352.
    if (/Found \d+ matches|expected exactly one|more than one/i.test(message)) return NOTES.editMany(file)
    if (/could not find oldString|must match exactly/i.test(message)) return NOTES.editMiss(file)
    if (/^File not found/i.test(message)) return NOTES.editMissingFile(file)
    // "identical" and "must not be empty" already say exactly what to do.
    if (/identical|must not be empty/i.test(message)) return undefined
    return NOTES.editOther(file)
  }
  if (hasTool(tools.write, event.tool)) return NOTES.write(file)
  if (hasTool(tools.patch, event.tool)) return NOTES.patch()
  return undefined
}

export function editRecovery(_options, tools) {
  return {
    after(event, state) {
      const file = fileOf(event)
      const key = `${event.tool}\0${file ?? ""}`
      if (event.status !== "error") {
        // A success on that file or tool ends the run of failures.
        if (state.lastFailure === key || (state.lastFailure ?? "").startsWith(`${event.tool}\0`)) state.lastFailure = undefined
        return
      }
      const full = noteFor(event, tools)
      if (!full) return
      const repeat = state.lastFailure === key
      state.lastFailure = key
      const bad = BAD_ARGS.test(errorMessage(event.error))
      const note = !repeat ? full : bad ? NOTES.againArgs(event.tool) : NOTES.again(file ?? `the ${event.tool} call`)
      event.error = withErrorMessage(event.error, `${note}\n\n${errorMessage(event.error)}`)
    },

    context(event) {
      const messages = event.messages
      if (!Array.isArray(messages)) return
      // Walk the history in order so the same failure always gets the same note (stable across requests).
      let lastJsonFailure
      for (let index = 0; index < messages.length; index++) {
        const message = messages[index]
        if (!message || message.role !== "tool" || !Array.isArray(message.content)) continue
        let changed = false
        const parts = message.content.map((part) => {
          if (!part || part.type !== "tool-result") return part
          const failure = jsonFailureText(part)
          if (failure === undefined) {
            if (part.name === lastJsonFailure) lastJsonFailure = undefined
            return part
          }
          const repeat = lastJsonFailure === part.name
          lastJsonFailure = part.name
          if (failure.includes(MARK)) return part
          const note = repeat ? NOTES.againArgs(part.name) : NOTES.json(jsonDetail(failure))
          changed = true
          return withNote(part, note)
        })
        if (changed) messages[index] = rebuild(message, parts)
      }
    },
  }
}

function isJsonFailure(type, text) {
  return type === "tool.input-json" || /could not be parsed as JSON|not valid JSON/i.test(text)
}

/** The failure text of a tool result whose arguments were not JSON, else undefined. */
function jsonFailureText(part) {
  if (part.result?.type !== "error") return undefined
  const value = part.result.value
  if (typeof value === "string") return isJsonFailure(undefined, value) ? value : undefined
  const text = errorMessage(value?.error)
  return isJsonFailure(value?.error?.type, text) ? text : undefined
}

// A new part, never an edit of the stored one.
function withNote(part, note) {
  const value = part.result.value
  if (typeof value === "string") return { ...part, result: { ...part.result, value: `${value}\n\n${note}` } }
  const error = value.error
  return {
    ...part,
    result: { ...part.result, value: { ...value, error: { ...error, message: `${errorMessage(error)}\n\n${note}` } } },
  }
}

// Request messages may be class instances (ai/src/schema/messages.ts:277-281); rebuild with the same
// class when it accepts the fields, else hand back a plain message of the same shape.
function rebuild(message, content) {
  const plain = { ...message, content }
  const Ctor = message.constructor
  if (typeof Ctor === "function" && Ctor !== Object) {
    try {
      const copy = new Ctor(plain)
      if (copy && copy.content === content) return copy
      if (copy && Array.isArray(copy.content) && copy.content.length === content.length) return copy
    } catch {
      // Fall through to the plain message.
    }
  }
  return plain
}
