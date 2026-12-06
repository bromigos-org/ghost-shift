// OpenCode 2's public event stream (ctx.event.subscribe) in, the core's session events (v1) out.
// It also keeps what the control socket needs to check a remote answer: the permission requests and
// questions still waiting, with the options ghost offered for each, and each session's own rules.
//
// Event shapes are OpenCode 2.4's public ones (permission.asked/replied, form.created/replied/cancelled,
// session.created/permissions/inbox.enqueued/execution.*/text.ended/tool.*). Reasoning events are never read,
// so a model's thinking never reaches the stream.

import { fromAgentId } from "../../../packages/jobs/src/index.js"
import { redact, redactDeep, TEXT_LIMITS } from "../../../packages/session/src/index.js"
import { describePermission } from "../../../packages/control/src/index.js"
import { isHardDeny } from "./permissions.js"

export const SUBSCRIBED = [
  "session.created",
  "session.permissions",
  "session.inbox.enqueued",
  "session.execution.started",
  "session.execution.succeeded",
  "session.execution.failed",
  "session.execution.interrupted",
  "session.text.ended",
  "session.tool.input.started",
  "session.tool.called",
  "session.tool.success",
  "session.tool.failed",
  "permission.asked",
  "permission.replied",
  "form.created",
  "form.replied",
  "form.cancelled",
]

const EDIT_TOOLS = new Set(["write", "edit", "patch", "multiedit", "apply_patch"])
const SHELL_TOOLS = new Set(["shell", "bash"])

// Commands that are tests, builds or lint, for check.finished.
const CHECKS = [
  ["test", /\b(npm|pnpm|yarn|bun)\s+(run\s+)?test\b|\bnode\s+--test\b|\bpytest\b|\bpython3?\s+-m\s+(pytest|unittest)\b|\bcargo\s+(test|nextest)\b|\bgo\s+test\b|\bmake\s+(test|check)\b|\bvitest\b|\bjest\b|\bctest\b|\bmvn\s+test\b|\bgradlew?\s+test\b/],
  ["build", /\b(npm|pnpm|yarn|bun)\s+(run\s+)?build\b|\bcargo\s+build\b|\bgo\s+build\b|\bmake\b(?!\s+(test|check))|\btsc\b|\bmvn\s+(package|install)\b|\bgradlew?\s+build\b/],
  ["lint", /\b(npm|pnpm|yarn|bun)\s+(run\s+)?lint\b|\beslint\b|\bruff\b|\bclippy\b|\bflake8\b|\bshellcheck\b|\bprettier\s+--check\b|\bbiome\s+(check|lint)\b/],
]
export const checkKind = (command) => CHECKS.find(([, pattern]) => pattern.test(command ?? ""))?.[0] ?? null

const textOf = (content) =>
  Array.isArray(content) ? content.map((part) => (typeof part === "string" ? part : part?.text ?? "")).filter(Boolean).join("\n") : String(content ?? "")

function summarizeInput(tool, input = {}) {
  if (SHELL_TOOLS.has(tool)) return input.command ?? ""
  if (input.path ?? input.filePath ?? input.file) return String(input.path ?? input.filePath ?? input.file)
  if (typeof input.patchText === "string") return changedFiles(input).join(", ")
  if (input.pattern) return `${input.pattern}${input.path ? ` in ${input.path}` : ""}`
  if (input.url) return String(input.url)
  if (input.job && input.goal) return `${input.job}: ${input.goal}`
  return JSON.stringify(input)
}

function changedFiles(input = {}) {
  const files = []
  for (const key of ["path", "filePath", "file"]) if (typeof input[key] === "string") files.push(input[key])
  if (typeof input.patchText === "string") {
    for (const match of input.patchText.matchAll(/^\*\*\* (?:Add|Update|Delete) File: (.+)$/gm)) files.push(match[1].trim())
    for (const match of input.patchText.matchAll(/^\*\*\* Move to: (.+)$/gm)) files.push(match[1].trim())
  }
  return [...new Set(files)]
}

function exitCode(data) {
  const meta = data.metadata ?? {}
  for (const value of [meta.exit, meta.exitCode, meta.exit_code]) if (typeof value === "number") return value
  const match = textOf(data.content).match(/exit(?:ed with)? code:?\s*(-?\d+)/i)
  return match ? Number(match[1]) : null
}

// sessionInfo(id) -> OpenCode's Session.Info, used when a session's first event is not session.created
// (plugins load per location, so the first session of a folder can be created before ghost listens).
export function createTranslator({ log, sessionInfo = async () => null, engine = () => ({}) }) {
  const known = new Map() // session -> { job, ... }
  const states = new Map()
  const toolNames = new Map()
  const toolInputs = new Map()
  const permissions = new Map() // request id -> { session, request, offered }
  const questions = new Map() // form id -> { session, offered, values }
  const rules = new Map() // session -> the session's own permission rules
  const expected = new Map() // session -> [{ text, actor }]
  const answeredBy = new Map() // request id -> { actor, option }

  const emit = (session, type, data, actor = "engine") => log.emit(session, type, data, { actor })

  async function ensure(session, created) {
    if (known.has(session)) return known.get(session)
    const entry = { pending: 0 }
    known.set(session, entry)
    const info = created ?? (await sessionInfo(session).catch(() => null)) ?? {}
    const agent = info.agent ?? null
    const job = agent ? fromAgentId(String(agent)) : null
    const meta = info.metadata?.ghostShift ?? {}
    entry.job = job?.job ?? null
    if (Array.isArray(info.permissions)) rules.set(session, info.permissions)
    await emit(session, "session.started", {
      job: job?.job ?? null,
      lane: job?.lane ?? null,
      agent,
      model: info.model?.id ?? null,
      parent: info.parentID ?? null,
      folder: info.location?.directory ?? null,
      title: redact(info.title ?? "", TEXT_LIMITS.summary),
      mode: meta.mode ?? null,
      ...(meta.hardDenies === "ask" ? { hard_denies: "ask" } : {}),
      engine: engine(),
    })
    return entry
  }

  async function setState(session, state, why) {
    if (states.get(session) === state) return
    states.set(session, state)
    await emit(session, "state.changed", why ? { state, why } : { state }, "ghost")
  }

  const pendingIn = (session) => [...permissions.values(), ...questions.values()].some((item) => item.session === session)

  const handlers = {
    "session.created": async (data) => ensure(data.sessionID, data),
    "session.permissions": async (data) => void rules.set(data.sessionID, data.permissions ?? []),
    "session.inbox.enqueued": async (data) => {
      const item = data.item ?? {}
      if (item.type !== "user") return
      const text = String(item.payload?.text ?? "")
      const waiting = expected.get(data.sessionID) ?? []
      const index = waiting.findIndex((entry) => text.startsWith(entry.text))
      const actor = index >= 0 ? waiting.splice(index, 1)[0].actor : "person"
      await emit(data.sessionID, "message.user", { text: redact(text) }, actor)
    },
    "session.execution.started": async (data) => {
      await emit(data.sessionID, "run.started", {})
      await setState(data.sessionID, pendingIn(data.sessionID) ? "blocked" : "working")
    },
    "session.execution.succeeded": async (data) => {
      await emit(data.sessionID, "run.ended", { outcome: "succeeded" })
      await setState(data.sessionID, "idle")
    },
    "session.execution.failed": async (data) => {
      await emit(data.sessionID, "run.ended", { outcome: "failed", error: redact(data.error?.message ?? null, TEXT_LIMITS.detail) })
      await setState(data.sessionID, "idle", "failed")
    },
    "session.execution.interrupted": async (data) => {
      await emit(data.sessionID, "run.ended", { outcome: "interrupted", reason: data.reason ?? null })
      await setState(data.sessionID, "idle", "interrupted")
    },
    "session.text.ended": async (data) => {
      if (!String(data.text ?? "").trim()) return
      await emit(data.sessionID, "message.assistant", { message: data.assistantMessageID ?? null, text: redact(data.text) }, "agent")
    },
    "session.tool.input.started": async (data) => void toolNames.set(data.id, data.name),
    "session.tool.called": async (data) => {
      const tool = toolNames.get(data.id) ?? data.name ?? "tool"
      toolInputs.set(data.id, data.input ?? {})
      await emit(data.sessionID, "tool.started", { call: data.id, tool, summary: redact(summarizeInput(tool, data.input), TEXT_LIMITS.summary) }, "agent")
    },
    "session.tool.success": async (data) => finished(data, true),
    "session.tool.failed": async (data) => finished(data, false),
    "permission.asked": async (data) => {
      const tool = toolNames.get(data.source?.id) ?? data.action
      const command = SHELL_TOOLS.has(data.action) || SHELL_TOOLS.has(tool) ? String(data.metadata?.command ?? data.resources?.[0] ?? "") : undefined
      const request = { id: data.id, tool, action: data.action, resources: data.resources ?? [], command }
      const offered = describePermission(request, { rejectsOthers: true, redact, hardDeny: command !== undefined && isHardDeny(command) })
      permissions.set(data.id, { session: data.sessionID, request, offered })
      await emit(data.sessionID, "permission.asked", offered)
      await setState(data.sessionID, "blocked", "permission")
    },
    "permission.replied": async (data) => {
      const pending = permissions.get(data.requestID)
      permissions.delete(data.requestID)
      const by = answeredBy.get(data.requestID)
      answeredBy.delete(data.requestID)
      const option = by?.option ?? (data.reply === "reject" ? "deny" : data.reply)
      await emit(data.sessionID, "permission.answered", { request_id: data.requestID, option, reply: data.reply }, by?.actor ?? "person")
      if (pending && !pendingIn(data.sessionID)) await setState(data.sessionID, "working")
    },
    "form.created": async (data) => {
      const form = data.form ?? {}
      if (form.metadata?.kind !== "question") return
      const values = {}
      const asked = (form.fields ?? []).map((field) => {
        values[field.key] = Object.fromEntries((field.options ?? []).map((option) => [option.label ?? String(option.value), option.value ?? option.label]))
        return {
          key: field.key,
          header: redact(field.title ?? "", TEXT_LIMITS.summary),
          question: redact(field.description ?? "", TEXT_LIMITS.detail),
          options: (field.options ?? []).map((option) => redact(option.label ?? String(option.value), TEXT_LIMITS.summary)),
          multiple: field.type === "multiselect" || field.multiple === true,
          custom: field.custom === true,
        }
      })
      const offered = { request_id: form.id, title: redact(form.title ?? "Questions", TEXT_LIMITS.summary), questions: asked }
      questions.set(form.id, { session: form.sessionID, offered, values })
      await emit(form.sessionID, "question.asked", offered)
      await setState(form.sessionID, "blocked", "question")
    },
    "form.replied": async (data) => answeredQuestion(data, { answers: redactDeep(data.answer ?? {}, TEXT_LIMITS.detail) }),
    "form.cancelled": async (data) => answeredQuestion(data, { cancelled: true }),
  }

  async function answeredQuestion(data, extra) {
    if (!questions.has(data.id)) return
    questions.delete(data.id)
    const by = answeredBy.get(data.id)
    answeredBy.delete(data.id)
    await emit(data.sessionID, "question.answered", { request_id: data.id, ...extra }, by?.actor ?? "person")
    if (!pendingIn(data.sessionID)) await setState(data.sessionID, "working")
  }

  async function finished(data, success) {
    const tool = toolNames.get(data.id) ?? "tool"
    const input = toolInputs.get(data.id) ?? {}
    toolNames.delete(data.id)
    toolInputs.delete(data.id)
    const output = textOf(data.content)
    const code = SHELL_TOOLS.has(tool) ? exitCode(data) : null
    const ok = success && (code === null || code === 0)
    await emit(
      data.sessionID,
      "tool.finished",
      { call: data.id, tool, ok, summary: redact(output, TEXT_LIMITS.output), ...(success ? {} : { error: redact(data.error?.message ?? output ?? "failed", TEXT_LIMITS.detail) }) },
      "engine",
    )
    if (success && EDIT_TOOLS.has(tool)) {
      const files = changedFiles(input)
      if (files.length) await emit(data.sessionID, "diff.changed", { call: data.id, files: files.map((file) => redact(file, TEXT_LIMITS.summary)) })
    }
    const kind = SHELL_TOOLS.has(tool) ? checkKind(input.command) : null
    if (kind) await emit(data.sessionID, "check.finished", { call: data.id, kind, command: redact(input.command, TEXT_LIMITS.summary), ok, exit_code: code })
  }

  return {
    known,
    permissions,
    questions,
    rules,
    async handle(event) {
      const handler = handlers[event?.type]
      const data = event?.data ?? {}
      const session = data.sessionID ?? data.form?.sessionID
      if (!handler || !session) return
      if (event.type !== "session.created") await ensure(session)
      await handler(data)
    },
    // A message ghost or a remote client is about to send, so its message.user gets the right actor.
    expectMessage(session, text, actor) {
      if (!expected.has(session)) expected.set(session, [])
      expected.get(session).push({ text: String(text), actor })
    },
    answering(requestId, actor, option) {
      answeredBy.set(requestId, { actor, option })
    },
  }
}
