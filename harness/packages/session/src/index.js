// The session's event stream, engine-neutral and serializable: one ordered stream per session, every event
// plain JSON with a stable id. Adapters translate their host's happenings into these events; sinks decide
// where they go. Today the sinks are local (memory, a JSON Lines file). A later "sync to account" sink and
// the session-bundle export (ATIF, see atif.js) read the same events, so nothing here assumes an account:
// ghost works fully without one.
//
// Envelope (v1): { schema, id: "<session>/<seq>", session, seq, at, type, actor, data }
//   seq    counts from 1 and has no gaps within a session, across restarts: the log asks its sinks for the
//          last seq already stored before it writes the first new event of a session.
//   actor  who caused the event: "person" (typed at this machine), "remote" (came in over the control
//          socket), "agent" (the model working the session), "ghost" (the harness itself), "engine" (the
//          program that hosts the session, such as OpenCode).
// Text is cut and secrets are masked before an event is written (redact.js). Model thinking is never an
// event.
//
// Inbound, a "steer" message is the one way anything outside the session (another window, the control
// socket, BRODEC later) asks it to do something. This package defines and checks the message; adapters
// apply it.

import fs from "node:fs"
import path from "node:path"

export { redact, redactDeep, TEXT_LIMITS } from "./redact.js"
export { ATIF_SCHEMA, toAtif } from "./atif.js"

export const EVENT_SCHEMA = "ghost-shift.session-event/1"
// Streams written before v1 stay readable: v0 events have the same envelope without `actor`.
export const EVENT_SCHEMAS = ["ghost-shift.session-event/0", EVENT_SCHEMA]
export const STEER_SCHEMA = "ghost-shift.steer/0"

export const ACTORS = ["person", "remote", "agent", "ghost", "engine"]

export const EVENT_TYPES = [
  "session.started", // { job, lane, agent, model, parent, folder, title, mode, engine: { name, version, pid, socket } }
  "run.started", // {}
  "run.ended", // { outcome: succeeded | failed | interrupted, error?, reason? }
  "job.delegated", // { child, job, lane, model, skipped, brief }
  "model.picked", // { job, lane, model, skipped: [{ rung, why }] }
  "model.switched", // { job, lane, from, to, reason: plan_limit | plan_reset | stuck, plan, provider, status, resets_at, skipped }
  "run.guarded", // { kind: repeat_call | repeat_failure | no_progress, tool, count, action: redirect | escalate | stop, to }
  "claim.checked", // { claim, verdict: confirmed | unproven | contradicted, evidence: { command, exit_code, at } | null }
  "steer.received", // { steer }
  "note", // { text }
  "message.user", // { text }
  "message.assistant", // { message, text }
  "tool.started", // { call, tool, summary }
  "tool.finished", // { call, tool, ok, summary, error? }
  "permission.asked", // { request_id, tool, summary, detail, options: [{ id, label, widens }], category }
  "permission.answered", // { request_id, option, reply }
  "question.asked", // { request_id, title, questions: [{ key, header, question, options, multiple, custom }] }
  "question.answered", // { request_id, answers?, cancelled? }
  "diff.changed", // { call, files: [path] }
  "check.finished", // { call, kind: test | build | lint, command, ok, exit_code }
  "state.changed", // { state: idle | working | blocked | done, why? }
  "handoff.made", // { to, request?, bundle? }
]

export const STATES = ["idle", "working", "blocked", "done"]

// One stream per session, written in order. `lastSeq(session)` is asked of the sinks once per session so a
// restarted ghost carries on the same numbering; the id `<session>/<seq>` never changes once written.
export function createEventLog({ sinks = [], now = () => new Date().toISOString(), onSinkError = () => {} } = {}) {
  const seqs = new Map()
  const queues = new Map()
  const listeners = new Set()
  const startSeq = (session) => {
    for (const sink of sinks) {
      if (typeof sink.lastSeq !== "function") continue
      try {
        const last = sink.lastSeq(session)
        if (Number.isInteger(last) && last > 0) return last
      } catch (error) {
        onSinkError(error, sink, null)
      }
    }
    return 0
  }
  const write = async (session, type, data, actor) => {
    const seq = (seqs.has(session) ? seqs.get(session) : startSeq(session)) + 1
    seqs.set(session, seq)
    const event = { schema: EVENT_SCHEMA, id: `${session}/${seq}`, session, seq, at: now(), type, actor, data: JSON.parse(JSON.stringify(data ?? {})) }
    for (const sink of sinks) {
      try {
        await sink.write(event)
      } catch (error) {
        onSinkError(error, sink, event)
      }
    }
    for (const listener of listeners) {
      try {
        listener(event)
      } catch {}
    }
    return event
  }
  return {
    emit(session, type, data = {}, { actor = "ghost" } = {}) {
      if (!EVENT_TYPES.includes(type)) return Promise.reject(new Error(`unknown session event type ${type}`))
      if (!ACTORS.includes(actor)) return Promise.reject(new Error(`unknown actor ${actor}`))
      if (typeof session !== "string" || !session) return Promise.reject(new Error("an event names its session"))
      const next = (queues.get(session) ?? Promise.resolve()).then(() => write(session, type, data, actor))
      queues.set(session, next.catch(() => {}))
      return next
    },
    lastSeq: (session) => seqs.get(session) ?? startSeq(session),
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
  }
}

export function memorySink() {
  const events = []
  return {
    name: "memory",
    events,
    write: (event) => void events.push(event),
    lastSeq: (session) => events.filter((event) => event.session === session).reduce((max, event) => Math.max(max, event.seq), 0),
  }
}

export const sessionFileName = (session) => `${String(session).replace(/[^A-Za-z0-9_.-]/g, "_")}.jsonl`

// One file per session: <dir>/<session>.jsonl, appended in order. This file is the durable log: a reader
// that reconnects asks for the events after the last seq it has and gets exactly what it missed.
export function jsonlSink(dir) {
  const file = (session) => path.join(dir, sessionFileName(session))
  return {
    name: "jsonl",
    dir,
    file,
    write(event) {
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
      fs.appendFileSync(file(event.session), `${JSON.stringify(event)}\n`, { mode: 0o600 })
    },
    lastSeq(session) {
      let text
      try {
        text = fs.readFileSync(file(session), "utf8")
      } catch (error) {
        if (error.code === "ENOENT") return 0
        throw error
      }
      const lines = text.split("\n").filter(Boolean)
      for (let i = lines.length - 1; i >= 0; i--) {
        try {
          return JSON.parse(lines[i]).seq ?? 0
        } catch {}
      }
      return 0
    },
  }
}

export function readJsonl(file) {
  return fs
    .readFileSync(file, "utf8")
    .split("\n")
    .filter(Boolean)
    .flatMap((line) => {
      try {
        return [JSON.parse(line)]
      } catch {
        return [] // a line still being written
      }
    })
}

// The events of one session after `after`, oldest first, at most `limit`.
export function readEvents(dir, session, { after = 0, limit = 1000 } = {}) {
  let events
  try {
    events = readJsonl(path.join(dir, sessionFileName(session)))
  } catch (error) {
    if (error.code === "ENOENT") return { events: [], last_seq: 0, more: false, found: false }
    throw error
  }
  const newer = events.filter((event) => event.seq > after)
  const last = events.at(-1)?.seq ?? 0
  return { events: newer.slice(0, limit), last_seq: last, more: newer.length > limit, found: true }
}

// Steer: { schema, id, session, kind, text?, model?, from? }
//   message: add a message to the session as if typed (delivered at the next step)
//   stop:    stop the session's current run
//   model:   switch the session's model for the following turns
export const STEER_KINDS = ["message", "stop", "model"]

export function validateSteer(steer) {
  const problems = []
  if (!steer || typeof steer !== "object") return ["a steer is an object"]
  if (steer.schema !== STEER_SCHEMA) problems.push(`schema must be ${STEER_SCHEMA}`)
  if (typeof steer.id !== "string" || !steer.id) problems.push("a steer needs a stable id")
  if (typeof steer.session !== "string" || !steer.session) problems.push("a steer names its session")
  if (!STEER_KINDS.includes(steer.kind)) problems.push(`kind is one of ${STEER_KINDS.join(", ")}`)
  if (steer.kind === "message" && !(typeof steer.text === "string" && steer.text.trim())) problems.push("a message steer has text")
  if (steer.kind === "model" && !(typeof steer.model === "string" && steer.model.trim())) problems.push("a model steer names the model")
  return problems
}
