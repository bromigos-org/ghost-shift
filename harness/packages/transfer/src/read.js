// Readers: one coding tool's saved session in, one plain history out. They read only the session file the
// person names (or ghost's own event log); never a tool's settings, sign-ins or credential stores.
//
// History: { source: { tool, id, cwd, version, model, started }, turns: [{ role, text, at, tools }] }
//   role   "user" or "assistant"
//   tools  on assistant turns: [{ call, name, input, output, ok }] (input and output as text)
// Hidden reasoning (Claude's thinking, Codex's encrypted reasoning) is skipped: it is the vendor's and it
// never transfers. The brief covers that gap.

import fs from "node:fs"
import { readEvents } from "../../session/src/index.js"

export const TOOLS = ["claude-code", "codex", "ghost"]

const lines = (file) =>
  fs
    .readFileSync(file, "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .flatMap((line) => {
      try {
        return [JSON.parse(line)]
      } catch {
        return []
      }
    })

const asText = (value) => (typeof value === "string" ? value : value == null ? "" : JSON.stringify(value))

function history(tool) {
  const turns = []
  const calls = new Map()
  return {
    turns,
    user(text, at) {
      if (text.trim()) turns.push({ role: "user", text, at: at ?? null, tools: [] })
    },
    assistant(text, at) {
      const last = turns.at(-1)
      if (last?.role === "assistant" && !last.tools.length && text) last.text = [last.text, text].filter(Boolean).join("\n\n")
      else if (last?.role === "assistant" && !text) return last
      else turns.push({ role: "assistant", text, at: at ?? null, tools: [] })
      return turns.at(-1)
    },
    call(call, name, input, at) {
      const turn = turns.at(-1)?.role === "assistant" ? turns.at(-1) : this.assistant("", at) ?? turns.at(-1)
      const entry = { call, name, input: asText(input), output: null, ok: null }
      turn.tools.push(entry)
      calls.set(call, entry)
    },
    result(call, output, ok = true) {
      const entry = calls.get(call)
      if (entry) Object.assign(entry, { output: asText(output), ok })
    },
    done: (source) => ({ source: { tool, ...source }, turns }),
  }
}

// Claude Code: ~/.claude/projects/<folder>/<session>.jsonl, one record per line; the conversation is the
// "user" and "assistant" records' `message` (Anthropic Messages shape). Side chains (its own subagents) and
// thinking blocks are left out.
export function readClaudeCode(file) {
  const h = history("claude-code")
  let meta = {}
  for (const record of lines(file)) {
    if ((record.type !== "user" && record.type !== "assistant") || record.isSidechain) continue
    meta = { id: record.sessionId ?? meta.id, cwd: record.cwd ?? meta.cwd, version: record.version ?? meta.version, started: meta.started ?? record.timestamp ?? null, model: record.message?.model ?? meta.model }
    const content = record.message?.content
    const blocks = typeof content === "string" ? [{ type: "text", text: content }] : Array.isArray(content) ? content : []
    for (const block of blocks) {
      if (block.type === "text" && record.type === "user") h.user(block.text ?? "", record.timestamp)
      else if (block.type === "text") h.assistant(block.text ?? "", record.timestamp)
      else if (block.type === "tool_use") h.call(block.id, block.name, block.input, record.timestamp)
      else if (block.type === "tool_result") {
        const out = Array.isArray(block.content) ? block.content.map((part) => part.text ?? "").join("\n") : block.content
        h.result(block.tool_use_id, out, !block.is_error)
      }
    }
  }
  return h.done({ id: meta.id ?? null, cwd: meta.cwd ?? null, version: meta.version ?? null, model: meta.model ?? null, started: meta.started ?? null })
}

// Codex: ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl. `session_meta` names the session; the
// conversation is the `response_item` records (OpenAI Responses items: message, function_call and
// custom_tool_call with their outputs). Encrypted reasoning and Codex's own instructions are left out.
export function readCodex(file) {
  const h = history("codex")
  let meta = {}
  for (const record of lines(file)) {
    const item = record.payload ?? {}
    if (record.type === "session_meta") meta = { id: item.id ?? item.session_id, cwd: item.cwd, version: item.cli_version, started: item.timestamp ?? record.timestamp }
    else if (record.type === "turn_context" && item.model) meta.model = item.model
    if (record.type !== "response_item") continue
    if (item.type === "message") {
      const text = (item.content ?? []).map((part) => part.text ?? "").join("\n")
      if (item.role === "user" && !/^<(environment_context|user_instructions|permissions)/.test(text.trim())) h.user(text, record.timestamp)
      else if (item.role === "assistant") h.assistant(text, record.timestamp)
    } else if (item.type === "function_call" || item.type === "custom_tool_call" || item.type === "local_shell_call") {
      h.call(item.call_id, item.name ?? "shell", item.arguments ?? item.input ?? item.action, record.timestamp)
    } else if (item.type === "function_call_output" || item.type === "custom_tool_call_output") {
      const out = typeof item.output === "object" && item.output ? (item.output.content ?? item.output.output ?? item.output) : item.output
      h.result(item.call_id, out)
    }
  }
  return h.done({ id: meta.id ?? null, cwd: meta.cwd ?? null, version: meta.version ?? null, model: meta.model ?? null, started: meta.started ?? null })
}

// ghost (OpenCode with the ghost jobs): its own session event log, never OpenCode's database.
export function readGhost(eventsDir, session) {
  const h = history("ghost")
  const { events } = readEvents(eventsDir, session, { limit: Number.MAX_SAFE_INTEGER })
  const started = events.find((event) => event.type === "session.started")?.data ?? {}
  for (const event of events) {
    if (event.type === "message.user") h.user(event.data.text ?? "", event.at)
    else if (event.type === "message.assistant") h.assistant(event.data.text ?? "", event.at)
    else if (event.type === "tool.started") h.call(event.data.call, event.data.tool, event.data.summary ?? "", event.at)
    else if (event.type === "tool.finished") h.result(event.data.call, event.data.ok ? (event.data.summary ?? "") : `error: ${event.data.error ?? ""}`, Boolean(event.data.ok))
  }
  return h.done({ id: session, cwd: started.folder ?? null, version: started.engine?.version ?? null, model: started.model ?? null, started: events[0]?.at ?? null })
}

// Which tool wrote a session file, from its first records.
export function detectTool(file) {
  for (const record of lines(file).slice(0, 20)) {
    if (record.type === "session_meta" || record.type === "response_item") return "codex"
    if ((record.type === "user" || record.type === "assistant") && record.sessionId) return "claude-code"
  }
  return null
}

export function readSession(file, tool = detectTool(file)) {
  if (tool === "claude-code") return readClaudeCode(file)
  if (tool === "codex") return readCodex(file)
  throw new Error(`can't tell which tool wrote ${file}; name it (${TOOLS.join(", ")})`)
}
