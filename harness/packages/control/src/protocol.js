// The control protocol, independent of the transport and of the engine. One request, one response:
//   request   { id, method, params }
//   response  { id, ok: true, result }  or  { id, ok: false, error: { code, message } }
// `events.follow` answers once and then pushes { id, event } lines until the connection closes.
//
// The engine (an adapter, such as the OpenCode one) does the acts; this file checks every request first,
// including that a remote answer picks only an option ghost offered for that request.

import crypto from "node:crypto"
import fs from "node:fs"
import path from "node:path"
import { getJob, JOB_IDS } from "../../jobs/src/index.js"
import { EVENT_SCHEMA, STEER_SCHEMA, validateSteer } from "../../session/src/index.js"
import { checkPermissionAnswer, checkQuestionAnswer } from "./permission.js"
import { followEvents, listSessions, readEvents, sessionInfo } from "./store.js"

export const PROTOCOL = "ghost-shift.control/1"
export const METHODS = [
  "hello",
  "sessions.list",
  "events.read",
  "events.follow",
  "session.start",
  "steer",
  "permission.reply",
  "question.reply",
  "diff",
  "attach.info",
]
export const MODES = ["ask", "auto"]
export const HARD_DENIES = ["deny", "ask"]
export const LANES = ["quick", "standard", "deep"]

export class ControlError extends Error {
  constructor(code, message) {
    super(message)
    this.code = code
  }
}

const need = (condition, message) => {
  if (!condition) throw new ControlError("bad_request", message)
}
const sessionParam = (params) => {
  need(typeof params.session === "string" && params.session.length > 0 && params.session.length < 200, "params.session names a session")
  return params.session
}

// engine: { info(), owns(session), startSession(spec), steer(steer), pendingPermission(session, id),
//           replyPermission(answer), pendingQuestion(session, id), replyQuestion(answer), diff(session),
//           attachInfo(session) }
// forward(session, method, params): hands a request for a session another ghost process runs to that
//           process (the socket layer provides it); without it such requests answer not_found.
export function createControl({ engine, eventsDir, version = "0", pid = process.pid, forward = null }) {
  const routed = async (session, method, params, local) => {
    if (await engine.owns(session)) return local()
    if (params.forwarded || !forward) throw new ControlError("not_found", `no running ghost has session ${session}`)
    return forward(session, method, params)
  }

  const handlers = {
    hello: async () => ({
      protocol: PROTOCOL,
      schema: EVENT_SCHEMA,
      steer: STEER_SCHEMA,
      ghost: version,
      pid,
      engines: [await engine.info()],
      sessions: listSessions(eventsDir).length,
      account: null,
      methods: METHODS,
    }),

    "sessions.list": async () => ({ sessions: listSessions(eventsDir) }),

    "events.read": async (params) => {
      const session = sessionParam(params)
      const after = params.after ?? 0
      const limit = params.limit ?? 500
      need(Number.isInteger(after) && after >= 0, "params.after is a seq (0 for the start)")
      need(Number.isInteger(limit) && limit > 0 && limit <= 5000, "params.limit is 1 to 5000")
      const page = readEvents(eventsDir, session, { after, limit })
      if (!page.found) throw new ControlError("not_found", `no session ${session}`)
      return { events: page.events, last_seq: page.last_seq, more: page.more }
    },

    "events.follow": async (params, { push, signal }) => {
      const session = sessionParam(params)
      const after = params.after ?? 0
      need(Number.isInteger(after) && after >= 0, "params.after is a seq (0 for the start)")
      if (!sessionInfo(eventsDir, session)) throw new ControlError("not_found", `no session ${session}`)
      followEvents(eventsDir, session, { after, signal, onEvent: push })
      return { following: session, after }
    },

    "session.start": async (params) => {
      need(typeof params.folder === "string" && path.isAbsolute(params.folder), "params.folder is an absolute path")
      need(fs.statSync(params.folder, { throwIfNoEntry: false })?.isDirectory(), `no folder ${params.folder}`)
      const job = params.job ?? "lead"
      need(JOB_IDS.includes(job), `params.job is one of ${JOB_IDS.join(", ")}`)
      need(params.lane === undefined || (job === "builder" && LANES.includes(params.lane)), "params.lane is quick, standard or deep, for the builder")
      need(params.model === undefined || (typeof params.model === "string" && params.model.trim()), "params.model names a model")
      const mode = params.mode ?? "ask"
      need(MODES.includes(mode), "params.mode is ask or auto")
      need(typeof params.text === "string" && params.text.trim(), "params.text is the first message")
      const hardDenies = params.hard_denies ?? "deny"
      need(HARD_DENIES.includes(hardDenies), "params.hard_denies is deny or ask")
      return engine.startSession({ folder: params.folder, job, jobName: getJob(job).name, lane: params.lane, model: params.model, mode, text: params.text, title: params.title, hardDenies })
    },

    steer: async (params) => {
      const session = sessionParam(params)
      const steer = {
        schema: STEER_SCHEMA,
        id: params.id ?? `st_${crypto.randomUUID()}`,
        session,
        kind: params.kind,
        ...(params.text !== undefined ? { text: params.text } : {}),
        ...(params.model !== undefined ? { model: params.model } : {}),
        from: "remote",
      }
      const problems = validateSteer(steer)
      need(problems.length === 0, problems.join("; "))
      return routed(session, "steer", params, async () => {
        await engine.steer(steer)
        return { steer: steer.id }
      })
    },

    "permission.reply": async (params) => {
      const session = sessionParam(params)
      need(typeof params.request_id === "string" && params.request_id, "params.request_id names the request")
      need(params.message === undefined || typeof params.message === "string", "params.message is text")
      return routed(session, "permission.reply", params, async () => {
        const offered = await engine.pendingPermission(session, params.request_id)
        const problems = checkPermissionAnswer(offered, params.option)
        if (problems.length) throw new ControlError(offered ? "not_offered" : "not_pending", problems.join("; "))
        return engine.replyPermission({ session, request_id: params.request_id, option: params.option, message: params.message, offered })
      })
    },

    "question.reply": async (params) => {
      const session = sessionParam(params)
      need(typeof params.request_id === "string" && params.request_id, "params.request_id names the question")
      return routed(session, "question.reply", params, async () => {
        const offered = await engine.pendingQuestion(session, params.request_id)
        if (params.cancel === true) {
          if (!offered) throw new ControlError("not_pending", "that question is not waiting for an answer")
          return engine.cancelQuestion({ session, request_id: params.request_id, message: params.message })
        }
        const problems = checkQuestionAnswer(offered, params.answers)
        if (problems.length) throw new ControlError(offered ? "not_offered" : "not_pending", problems.join("; "))
        return engine.replyQuestion({ session, request_id: params.request_id, answers: params.answers, offered })
      })
    },

    diff: async (params) => {
      const session = sessionParam(params)
      return routed(session, "diff", params, () => engine.diff(session))
    },

    "attach.info": async (params) => {
      const session = sessionParam(params)
      return routed(session, "attach.info", params, () => engine.attachInfo(session))
    },
  }

  return {
    async handle(request, { push = () => {}, signal } = {}) {
      const id = request?.id ?? null
      try {
        need(request && typeof request === "object", "a request is a JSON object")
        need(typeof request.method === "string" && Object.hasOwn(handlers, request.method), `method is one of ${METHODS.join(", ")}`)
        const params = request.params ?? {}
        need(typeof params === "object" && !Array.isArray(params), "params is an object")
        const result = await handlers[request.method](params, { push: (event) => push({ id, event }), signal })
        return { id, ok: true, result: result ?? {} }
      } catch (error) {
        const code = error instanceof ControlError ? error.code : ["not_found", "unavailable"].includes(error.code) ? error.code : "failed"
        return { id, ok: false, error: { code, message: String(error.message ?? error).slice(0, 500) } }
      }
    },
  }
}
