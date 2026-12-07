// A session whose plan runs out moves to the next model of its job's chain, with no human step
// (BROMI-1534). The rules are the core's (packages/jobs/src/plans.js); this file reads OpenCode 2's own
// events and acts through its documented API:
//   session.execution.failed   a turn ended on an error; OpenCode classes quota answers as "provider.quota"
//   session.retry.scheduled    OpenCode will retry a rate-limited turn at `at`; a retry an hour away is a
//                              plan limit, so the turn is interrupted and moved instead of waiting
//   ctx.session.switchModel    the session's next turn runs on the new model; its history stays
//   ctx.session.prompt         the turn is asked again on the new model, so nobody has to say "go on"
// Each move is a `model.switched` event (reason plan_limit) on the session's stream; when the plan's reset
// time passes, the session moves back to its first choice (reason plan_reset).

import { createPlanBook, DEFAULTS, fromAgentId, getJob, limitFrom, pausedNote, resolve } from "../../../packages/jobs/src/index.js"

export const FALLOVER_EVENTS = ["session.execution.failed", "session.retry.scheduled", "session.execution.succeeded"]
export const CONTINUE_TEXT = "Your previous model hit its plan limit, so this session moved to another model. Carry on from where you stopped."
const MAX_TIMER = 2 ** 31 - 1

// A reset time as the owner reads it: "3:00 PM" in this machine's time zone (or `timeZone`), with the
// date when it is not today.
export function clockTime(iso, timeZone, now = Date.now()) {
  if (!iso) return null
  const at = new Date(iso)
  const day = (d) => d.toLocaleDateString("en-US", { timeZone, month: "short", day: "numeric" })
  const time = at.toLocaleTimeString("en-US", { timeZone, hour: "numeric", minute: "2-digit" })
  return day(at) === day(new Date(now)) ? time : `${day(at)}, ${time}`
}

// options (the plugin's `fallover`): { enabled, minRetryMs, holdMs, plans, chains, timeZone }
export function createFallover({ ctx, provider, log, translator, liveModel = () => null, available = () => null, engines = () => new Set(), models = {}, options = {}, now = () => Date.now() }) {
  const settings = { ...DEFAULTS, ...options }
  const book = createPlanBook({ holdMs: settings.holdMs, plans: settings.plans ?? {}, models })
  const moved = new Map() // session -> { job, lane, home, current }
  const busy = new Set()
  let timer = null

  const sessionOf = async (sessionID) => {
    const info = await ctx().session.get({ sessionID }).catch(() => null)
    return info?.data ?? info
  }

  const pick = (job, lane) =>
    resolve(job, { lane, available: available(), engines: engines(), chains: settings.chains ?? {}, models, exclude: book.excluded(chainFor(job, lane), now()) })
  const chainFor = (job, lane) => resolve(job, { lane, available: available(), engines: engines(), chains: settings.chains ?? {}, models }).chain

  async function onLimit(data, retrying) {
    const sessionID = data.sessionID
    const error = data.error ?? {}
    const limit = limitFrom({ kind: error.type, status: error.status, message: error.message, body: error.response?.body, retryAfterMs: error.retryAfterMs }, {
      now: now(),
      minRetryMs: settings.minRetryMs,
    })
    if (!limit || busy.has(sessionID)) return null
    const info = await sessionOf(sessionID)
    const agent = fromAgentId(String(info?.agent ?? ""))
    // A session started on its agent has no model of its own: it runs on the agent's live pick.
    const from = moved.get(sessionID)?.current ?? info?.model?.id ?? liveModel(String(info?.agent ?? "")) ?? null
    if (!agent || !from) return null
    busy.add(sessionID)
    try {
      const plan = book.planOf(from)
      book.markOut(plan, limit.resets_at, now())
      arm()
      const next = pick(agent.job, agent.lane)
      if (retrying) await ctx().session.interrupt({ sessionID }).catch(() => {})
      if (next.unavailable) {
        const first = book.nextReset(now())
        await log.emit(sessionID, "state.changed", { state: "blocked", why: "plan_limit" }, { actor: "ghost" })
        await log.emit(sessionID, "note", { text: pausedNote(getJob(agent.job).name, clockTime(first?.resets_at, settings.timeZone, now())) }, { actor: "engine" })
        moved.set(sessionID, { ...agent, home: moved.get(sessionID)?.home ?? from, current: from, paused: true })
        return { paused: true }
      }
      await ctx().session.switchModel({ sessionID, model: { providerID: provider, id: next.model } })
      const home = moved.get(sessionID)?.home ?? from
      moved.set(sessionID, { ...agent, home, current: next.model, paused: false })
      await log.emit(
        sessionID,
        "model.switched",
        { job: agent.job, lane: agent.lane ?? null, from, to: next.model, reason: "plan_limit", plan, provider: limit.provider, status: limit.status, resets_at: limit.resets_at, skipped: next.skipped },
        { actor: "engine" },
      )
      translator?.expectMessage(sessionID, CONTINUE_TEXT, "ghost")
      await ctx().session.prompt({ sessionID, text: CONTINUE_TEXT })
      return { to: next.model }
    } finally {
      busy.delete(sessionID)
    }
  }

  // Sessions whose first choice is usable again go back to it.
  async function restoreDue() {
    const done = []
    for (const [sessionID, entry] of moved) {
      if (busy.has(sessionID) || book.isOut(book.planOf(entry.home), now())) continue
      const best = pick(entry.job, entry.lane)
      if (best.unavailable || best.model !== entry.home) continue
      busy.add(sessionID)
      try {
        await ctx().session.switchModel({ sessionID, model: { providerID: provider, id: entry.home } })
        await log.emit(
          sessionID,
          "model.switched",
          { job: entry.job, lane: entry.lane ?? null, from: entry.current, to: entry.home, reason: "plan_reset", plan: book.planOf(entry.home), provider: null, status: null, resets_at: null, skipped: [] },
          { actor: "engine" },
        )
        if (entry.paused) await ctx().session.prompt({ sessionID, text: CONTINUE_TEXT.replace("moved to another model", "is back on its first model") })
        done.push(sessionID)
      } catch {
        // The session is gone or busy; the next event tries again.
      } finally {
        busy.delete(sessionID)
      }
    }
    for (const sessionID of done) moved.delete(sessionID)
    arm()
    return done
  }

  function arm() {
    if (timer) clearTimeout(timer)
    timer = null
    const first = book.nextReset(now())
    if (!first && ![...moved.values()].length) return
    const wait = first ? Math.min(Math.max(first.until - now(), 0) + 1000, MAX_TIMER) : 60_000
    timer = setTimeout(() => void restoreDue().catch(() => {}), wait)
    timer.unref?.()
  }

  return {
    book,
    moved,
    models,
    settings,
    // The live pick for new work while a plan is out: the row as it is when nothing in it is out.
    current(job, lane, row) {
      if (!row || !book.isOut(book.planOf(row.model), now())) return row
      const next = pick(job, lane)
      return next.unavailable ? null : { ...row, ...next, job, lane: lane ?? row.lane }
    },
    restoreDue,
    async handle(event) {
      if (event?.type === "session.execution.failed") return onLimit(event.data ?? {}, false)
      if (event?.type === "session.retry.scheduled") return onLimit(event.data ?? {}, true)
      if (event?.type === "session.execution.succeeded" && moved.size) return restoreDue()
      return null
    },
    close() {
      if (timer) clearTimeout(timer)
      timer = null
    },
  }
}
