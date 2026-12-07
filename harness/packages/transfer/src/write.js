// Writers: a bundle out to another tool, in that tool's own session files, so its real "resume" works.
// Each writes the brief first, then the history as text (earlier tool calls are shown, not replayed), and
// nothing else: no settings, no saved permissions, no sign-ins.
//
//   Claude Code  <config>/projects/<folder slug>/<session>.jsonl          resume: claude --resume <session>
//   Codex        <codex home>/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl   resume: codex resume <id>
//   ghost        the first message of a new session (session.start over the control socket)

import crypto from "node:crypto"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fromTrajectory, HISTORY_NOTE } from "./bundle.js"

export const HISTORY_LIMIT = 60_000

const toolText = (tool) => `[${tool.name}] ${tool.input}${tool.output != null ? `\n→ ${tool.ok === false ? "error: " : ""}${tool.output}` : ""}`

// The history as alternating user and assistant turns (consecutive turns of one role are joined), with
// tool calls written into the assistant's text. The brief opens the first user turn.
export function conversation(bundle, { brief = true } = {}) {
  const { turns } = fromTrajectory(bundle.trajectory)
  const out = brief ? [{ role: "user", text: bundle.brief.text, at: bundle.created }] : []
  for (const turn of turns) {
    const text = [turn.text, ...turn.tools.map(toolText)].filter((part) => part && part.trim()).join("\n\n")
    if (!text) continue
    const last = out.at(-1)
    if (last?.role === turn.role) last.text = `${last.text}\n\n${text}`
    else out.push({ role: turn.role, text, at: turn.at ?? bundle.created })
  }
  return out
}

const fileOwn = (file, body) => {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
  fs.writeFileSync(file, body, { mode: 0o600, flag: "wx" })
  return file
}

// Claude Code keeps a folder's sessions under its path with every other character made a hyphen.
export const claudeProjectDir = (cwd) => cwd.replace(/[^A-Za-z0-9]/g, "-")

export function toClaudeCode(bundle, { cwd, configDir = process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude"), version = "2.0.0" } = {}) {
  if (!cwd || !path.isAbsolute(cwd)) throw new Error("name the absolute folder Claude Code will resume in")
  const sessionId = crypto.randomUUID()
  let parent = null
  const records = conversation(bundle).map((turn, index) => {
    const uuid = crypto.randomUUID()
    const base = { parentUuid: parent, isSidechain: false, userType: "external", cwd, sessionId, version, type: turn.role, uuid, timestamp: turn.at ?? bundle.created }
    parent = uuid
    if (turn.role === "user") return { ...base, message: { role: "user", content: turn.text } }
    return {
      ...base,
      message: {
        id: `msg_imported_${index}`,
        type: "message",
        role: "assistant",
        model: bundle.source.model ?? "imported",
        content: [{ type: "text", text: turn.text }],
        stop_reason: "end_turn",
        stop_sequence: null,
        usage: { input_tokens: 0, output_tokens: 0 },
      },
    }
  })
  const file = path.join(configDir, "projects", claudeProjectDir(cwd), `${sessionId}.jsonl`)
  fileOwn(file, records.map((record) => JSON.stringify(record)).join("\n") + "\n")
  return { tool: "claude-code", session: sessionId, file, resume: `claude --resume ${sessionId}` }
}

// Codex resumes a session only on the model provider it was started with: `modelProvider` is the one the
// person's Codex uses (its `model_provider` setting; "openai" when unset).
export function toCodex(bundle, { cwd, codexHome = process.env.CODEX_HOME || path.join(os.homedir(), ".codex"), now = new Date(), modelProvider = "openai" } = {}) {
  if (!cwd || !path.isAbsolute(cwd)) throw new Error("name the absolute folder Codex will resume in")
  const id = crypto.randomUUID()
  const at = now.toISOString()
  const stamp = at.slice(0, 19).replace(/:/g, "-")
  const records = [
    { timestamp: at, type: "session_meta", payload: { id, timestamp: at, cwd, originator: "ghost_import", cli_version: "0.0.0", source: "cli", model_provider: modelProvider } },
    ...conversation(bundle).map((turn) => ({
      timestamp: turn.at ?? at,
      type: "response_item",
      payload: { type: "message", role: turn.role, content: [{ type: turn.role === "user" ? "input_text" : "output_text", text: turn.text }] },
    })),
  ]
  const file = path.join(codexHome, "sessions", at.slice(0, 4), at.slice(5, 7), at.slice(8, 10), `rollout-${stamp}-${id}.jsonl`)
  fileOwn(file, records.map((record) => JSON.stringify(record)).join("\n") + "\n")
  return { tool: "codex", session: id, file, resume: `codex resume ${id}` }
}

// ghost: one first message holding the brief and the history as a data block, then the person's ask.
export function toGhostText(bundle, ask = "Read the brief and the history, say where the work stands and what you would do next, then wait for me before changing anything.") {
  let history = conversation(bundle, { brief: false })
    .map((turn) => `${turn.role === "user" ? "Person" : "Assistant"}: ${turn.text}`)
    .join("\n\n")
  if (history.length > HISTORY_LIMIT) history = `[earlier history cut]\n…${history.slice(-HISTORY_LIMIT)}`
  const tag = `imported-history-${crypto.randomBytes(4).toString("hex")}`
  return [bundle.brief.text, "", `<${tag}>`, HISTORY_NOTE, "", history, `</${tag}>`, "", ask].join("\n")
}
