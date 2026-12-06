// The session's event stream, engine-neutral and serializable: one ordered stream per session, every event
// plain JSON with a stable id. Adapters translate their host's happenings into these events; sinks decide
// where they go. Today the sinks are local (memory, a JSON Lines file). A later "sync to account" sink and
// the session-bundle export (ATIF-based, build step 5) read the same events, so nothing here assumes an
// account: ghost works fully without one.
//
// Inbound, a "steer" message is the one way anything outside the session (another window, BRODEC later)
// asks it to do something. This package defines and checks the message; adapters apply it.

import fs from "node:fs"
import path from "node:path"

export const EVENT_SCHEMA = "ghost-shift.session-event/0"
export const STEER_SCHEMA = "ghost-shift.steer/0"

export const EVENT_TYPES = [
  "session.started", // { job, model, parent? }
  "run.started", // {}
  "run.ended", // { outcome: succeeded | failed | interrupted, error? }
  "job.delegated", // { child, job, lane, model, brief }
  "model.picked", // { job, lane, model, skipped: [{ rung, why }] }
  "steer.received", // { steer }
  "note", // { text }
]

// One stream per session. `seq` counts from 1; the id is `<session>/<seq>`, stable across exports.
export function createEventLog({ sinks = [], now = () => new Date().toISOString(), onSinkError = () => {} } = {}) {
  const seqs = new Map()
  return {
    async emit(session, type, data = {}) {
      if (!EVENT_TYPES.includes(type)) throw new Error(`unknown session event type ${type}`)
      const seq = (seqs.get(session) ?? 0) + 1
      seqs.set(session, seq)
      const event = { schema: EVENT_SCHEMA, id: `${session}/${seq}`, session, seq, at: now(), type, data: JSON.parse(JSON.stringify(data)) }
      for (const sink of sinks) {
        try {
          await sink.write(event)
        } catch (error) {
          onSinkError(error, sink, event)
        }
      }
      return event
    },
  }
}

export function memorySink() {
  const events = []
  return { name: "memory", events, write: (event) => void events.push(event) }
}

// One file per session: <dir>/<session>.jsonl, appended in order.
export function jsonlSink(dir) {
  return {
    name: "jsonl",
    dir,
    write(event) {
      fs.mkdirSync(dir, { recursive: true })
      const safe = String(event.session).replace(/[^A-Za-z0-9_.-]/g, "_")
      fs.appendFileSync(path.join(dir, `${safe}.jsonl`), `${JSON.stringify(event)}\n`)
    },
  }
}

export function readJsonl(file) {
  return fs.readFileSync(file, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line))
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
