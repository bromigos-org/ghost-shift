// The loop guard and claim checks (BROMI-1536) in OpenCode 2. The rules are the core's
// (packages/guard/src/index.js); this file feeds it every session event the hub writes and acts through
// OpenCode's documented session API:
//   redirect   ctx.session.prompt: ghost's note joins the session's inbox, so the model reads it next
//   escalate   ctx.session.switchModel to the first rung of the job's chain that is not the lab's own, not
//              the current model and not on a plan that ran out; then the note
//   stop       ctx.session.interrupt; the session is blocked with a plain note for the owner
//   claim      ctx.session.prompt with what the session's own check runs show
// Every act is an event: `run.guarded` and `claim.checked`, plus `model.switched` (reason "stuck") when
// it escalates.

import { createGuard, guardMessage } from "../../../packages/guard/src/index.js"
import { getJob, isLab, parseRung, resolve } from "../../../packages/jobs/src/index.js"

export function createGuardRunner({ ctx, provider, log, translator, fallover = null, available = () => null, engines = () => new Set(), models = {}, options = {} }) {
  const guard = createGuard(options)
  const queue = []
  let draining = null

  const say = async (session, text) => {
    translator?.expectMessage(session, text, "ghost")
    await ctx().session.prompt({ sessionID: session, text })
  }

  // A stronger model for the job: its chain without the lab's models, the current one, or an out plan.
  function stronger(action) {
    if (!action.job) return null
    let chain
    try {
      chain = resolve(action.job, { lane: action.lane ?? undefined, available: available(), engines: engines(), chains: fallover?.settings?.chains ?? {}, models }).chain
    } catch {
      return null
    }
    const exclude = new Map(
      chain
        .filter((rung) => isLab(rung) || rung === action.model || parseRung(rung, models).model === action.model || fallover?.book.isOut(fallover.book.planOf(rung)))
        .map((rung) => [rung, "not stronger"]),
    )
    const pick = resolve(action.job, { lane: action.lane ?? undefined, available: available(), engines: engines(), chains: fallover?.settings?.chains ?? {}, models, exclude })
    return pick.unavailable ? null : pick.model
  }

  async function act(session, action) {
    if (action.type === "claim") {
      await log.emit(session, "claim.checked", { claim: action.claim, verdict: action.verdict, evidence: action.evidence }, { actor: "ghost" })
      if (action.verdict !== "confirmed") await say(session, guardMessage(action))
      return
    }
    let step = action.action
    const to = step === "escalate" ? stronger(action) : null
    if (step === "escalate" && !to) step = "stop"
    await log.emit(session, "run.guarded", { kind: action.kind, tool: action.tool, count: action.count, action: step, to }, { actor: "ghost" })
    if (step === "redirect") return say(session, guardMessage(action))
    if (step === "escalate") {
      await ctx().session.switchModel({ sessionID: session, model: { providerID: provider, id: to } })
      await log.emit(session, "model.switched", { job: action.job, lane: action.lane ?? null, from: action.model, to, reason: "stuck", plan: null, provider: null, status: null, resets_at: null, skipped: [] }, { actor: "engine" })
      return say(session, `${guardMessage(action)} This session now runs on ${to}, a stronger model.`)
    }
    await ctx().session.interrupt({ sessionID: session }).catch(() => {})
    await log.emit(session, "state.changed", { state: "blocked", why: "loop" }, { actor: "ghost" })
    const name = action.job ? getJob(action.job)?.name ?? "The session" : "The session"
    const what = { repeat_call: `kept making the same ${action.tool} call`, repeat_failure: `kept hitting the same ${action.tool} failure`, no_progress: "stopped making progress" }[action.kind]
    await log.emit(session, "note", { text: `${name} is paused: it ${what}, and changing approach${options.escalate === false ? "" : " and a stronger model"} did not help. Look at the session and send it a new instruction to carry on.` }, { actor: "ghost" })
  }

  async function drain() {
    while (queue.length) {
      const event = queue.shift()
      for (const action of guard.observe(event)) await act(event.session, action).catch((error) => console.error(`ghost: guard: ${error.message}`))
    }
    draining = null
  }

  // Every event the hub writes, in order, after it is written.
  const unsubscribe = log.subscribe((event) => {
    queue.push(event)
    draining ??= Promise.resolve().then(drain)
  })

  return {
    guard,
    async idle() {
      while (draining) await draining
    },
    close: unsubscribe,
  }
}
