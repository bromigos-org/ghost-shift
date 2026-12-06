// The control socket's engine for OpenCode 2: the acts a remote client asks for, done through OpenCode's
// plugin API (ctx.session, ctx.permission, ctx.vcs). The control package has already checked the request,
// including that a permission answer is one of the options ghost offered.
//
// Permission answers:
//   once    ctx.permission.reply(decision "once")
//   always  a session-only rule for this exact action and resource (ctx.session.update with the session's
//           rules plus the new allow), then decision "once". OpenCode's own "always" would save an approval
//           for the whole project, so ghost never sends it.
//   deny    decision "reject". OpenCode rejects the session's other waiting requests with it, which is why
//           the option's label says so.

import { agentId, getJob } from "../../../packages/jobs/src/index.js"
import { redactDeep } from "../../../packages/session/src/index.js"
import { askRules, hardDenyAskRules, permissionRules } from "./permissions.js"

const idOf = (value) => value?.id ?? value?.data?.id

export function createOpenCodeEngine({ hub }) {
  const ctx = () => hub.ctx()
  const translator = hub.translator

  // OpenCode's plugin API has session.form (answer a question) from 2.4.5; on older builds a question can
  // only be answered at the machine.
  const canAnswerQuestions = () => typeof ctx()?.session?.form?.reply === "function"
  const noQuestions = () => Object.assign(new Error("this OpenCode cannot answer questions from a plugin (needs 2.4.5 or later); answer it at the machine"), { code: "unavailable" })

  const folderOf = async (session) => (await ctx().session.get({ sessionID: session }).catch(() => null))?.location?.directory ?? null

  return {
    info: () => ({ name: "opencode", version: ctx().app?.version ?? null, answers_questions: canAnswerQuestions() }),

    async owns(session) {
      if (translator.known.has(session)) return true
      // A session this process has not seen since it started: adopt it only if the ghost that ran it is gone.
      if (await hub.ownedElsewhere(session)) return false
      return Boolean(await ctx().session.get({ sessionID: session }).catch(() => null))
    },

    async startSession({ folder, job, lane, model, mode, text, title, jobName, hardDenies = "deny" }) {
      const key = agentId(job, lane)
      const row = hub.live().get(key)
      if (!row && !model) throw Object.assign(new Error(`the ${jobName} has no live model on this machine`), { code: "unavailable" })
      const policy = getJob(job).policy
      const asks = hardDenies === "ask" ? hardDenyAskRules(policy) : []
      const rules = [...(mode === "ask" ? askRules(permissionRules(policy, { delegateTool: hub.tool })) : []), ...asks]
      const permissions = rules.length ? rules : undefined
      const created = await ctx().session.create({
        agent: key,
        model: { providerID: hub.provider, id: model ?? row.model },
        title: (title ?? `${jobName}: ${text}`).slice(0, 80),
        location: { directory: folder },
        ...(permissions ? { permissions } : {}),
        metadata: { ghostShift: { job, lane: lane ?? null, mode, hardDenies: asks.length ? "ask" : "deny", startedBy: "remote" } },
      })
      const session = idOf(created)
      if (permissions) translator.rules.set(session, permissions)
      translator.expectMessage(session, text, "remote")
      await ctx().session.prompt({ sessionID: session, text })
      return { session, job, model: model ?? row.model, mode, hard_denies: asks.length ? "ask" : "deny" }
    },

    async steer(steer) {
      if (steer.kind === "message") translator.expectMessage(steer.session, steer.text, "remote")
      await hub.applySteer(steer)
    },

    async pendingPermission(session, requestId) {
      const pending = translator.permissions.get(requestId)
      if (!pending || pending.session !== session) return null
      const live = await ctx().permission.get({ sessionID: session, requestID: requestId }).catch(() => null)
      if (!live) {
        translator.permissions.delete(requestId)
        return null
      }
      return { ...pending.offered, request: pending.request }
    },

    async replyPermission({ session, request_id, option, message }) {
      const pending = translator.permissions.get(request_id)
      translator.answering(request_id, "remote", option)
      if (option === "always") {
        const current = translator.rules.get(session) ?? []
        const added = pending.request.resources.map((resource) => ({ action: pending.request.action, resource, effect: "allow" }))
        const next = [...current, ...added]
        await ctx().session.update({ sessionID: session, permissions: next })
        translator.rules.set(session, next)
      }
      const decision = option === "deny" ? "reject" : "once"
      await ctx().permission.reply({ sessionID: session, requestID: request_id, decision, ...(message ? { message } : {}) })
      return { option, reply: decision, ...(option === "always" ? { saved: "this session only" } : {}) }
    },

    async pendingQuestion(session, requestId) {
      const pending = translator.questions.get(requestId)
      return pending && pending.session === session ? pending.offered : null
    },

    async replyQuestion({ session, request_id, answers }) {
      if (!canAnswerQuestions()) throw noQuestions()
      const pending = translator.questions.get(request_id)
      const answer = Object.fromEntries(
        Object.entries(answers).map(([key, value]) => {
          const map = pending.values[key] ?? {}
          const pick = (label) => map[label] ?? label
          return [key, Array.isArray(value) ? value.map(pick) : pick(value)]
        }),
      )
      translator.answering(request_id, "remote")
      await ctx().session.form.reply({ sessionID: session, formID: request_id, answer })
      return { answered: request_id }
    },

    async cancelQuestion({ session, request_id, message }) {
      if (!canAnswerQuestions()) throw noQuestions()
      translator.answering(request_id, "remote")
      await ctx().session.form.cancel({ sessionID: session, formID: request_id, ...(message ? { message } : {}) })
      return { cancelled: request_id }
    },

    async diff(session) {
      const folder = await folderOf(session)
      const host = hub.ctxFor(folder)
      const diff = await host.vcs.diff({ mode: "working", context: 3 })
      return { session, folder, diff: redactDeep(diff?.data ?? diff, 200_000) }
    },

    async attachInfo(session) {
      const folder = await folderOf(session)
      const pane = process.env.HERDR_PANE_ID
      return {
        session,
        folder,
        pid: process.pid,
        herdr: pane ? { pane, tab: process.env.HERDR_TAB_ID ?? null, workspace: process.env.HERDR_WORKSPACE_ID ?? null } : null,
        // Without a pane the session runs headless in this ghost; open it in a terminal with this command.
        command: folder ? ["ghost", folder, "--session", session] : null,
      }
    },
  }
}
