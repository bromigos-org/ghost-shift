// The harness's OpenCode 2 adapter: a server plugin that puts the ghost jobs into an unmodified OpenCode.
//
// All the rules live in the core packages (packages/jobs, packages/delegate), which never import OpenCode.
// This file only translates them into OpenCode's documented plugin API (server plugin docs, 2.4.x):
//   ctx.agent.transform      one agent per job and Builder lane, with its live model, prompt and permissions
//   ctx.tool.transform       the `delegate` tool
//   ctx.session.create/prompt/get   a delegated job runs as a child session of the caller
//   ctx.session.hook("prompt")      `@job` in the person's message is turned into a delegate instruction
//   ctx.provider.get         which gateway routes this OpenCode is configured with
//   ctx.event.subscribe      the session's happenings, written to the core's session event stream (lib/translate.js)
//   ctx.permission.get/reply, ctx.session.update/form, ctx.vcs.diff
//                            the control socket's acts (lib/engine.js): answer a permission request or a
//                            question, add a session-only rule, read the working diff
// No experimental hooks. The control socket itself lives in packages/control; lib/hub.js serves it once
// per ghost process.

import {
  agentId,
  fromAgentId,
  getJob,
  parseMentions,
  resolveAll,
  systemPrompt,
} from "../../packages/jobs/src/index.js"
import { DELEGATE_INPUT, renderBrief, validateBrief } from "../../packages/delegate/src/index.js"
import { STEER_SCHEMA, validateSteer } from "../../packages/session/src/index.js"
import { hubFor } from "./lib/hub.js"
import { permissionRules } from "./lib/permissions.js"

export const id = "ghost-shift.harness"
export const TOOL = "delegate"

// options:
//   provider:  OpenCode provider id of the lab gateway (default "lab", as the fleet configures it)
//   available: gateway route names to treat as live; default: the models that provider is configured with
//   engines:   child engines this host can start (CC: rungs need "claude-code"; none until that engine lands)
//   lead:      make the Lead the session's default agent (default true)
//   events:    a folder for the session event stream, one JSON Lines file per session (default: none)
//   control:   serve the control socket at $XDG_RUNTIME_DIR/ghost-shift/control.sock (default: on when
//              `events` is set; false turns it off)
//   sinks:     extra event sinks (tests, a later account sync)
//   models:    which of your models plays each role: { "<role>": "<model id>" } (packages/jobs/src/registry.js
//              lists the roles); a role with no entry is asked for by its own name
//   fallover:  when a plan runs out, move the session to the next model of its job's chain (default on;
//              false turns it off): { minRetryMs, holdMs, plans: { "<rung or prefix*>": plan }, chains:
//              { "<job>" or "<job>:<lane>": [rungs] } } (lib/fallover.js, packages/jobs/src/plans.js)
export function liveRows(available, options = {}) {
  const rows = resolveAll({ available, engines: new Set(options.engines ?? []), chains: (typeof options.fallover === "object" && options.fallover?.chains) || {}, models: options.models ?? {} })
  return new Map(rows.filter((row) => !row.unavailable).map((row) => [agentId(row.job, row.lane), row]))
}

// The gateway routes this OpenCode's provider is configured with. Read after setup: OpenCode is still
// loading plugins during setup, and asking for providers then waits on ourselves.
// OpenCode 2.4 lists a provider's models through ctx.model.list, not on the provider; older builds put them
// on the provider. Null until the provider is loaded.
export async function configuredRoutes(ctx, provider) {
  const info = await ctx.provider.get({ providerID: provider })
  const models = info?.models ?? info?.data?.models
  if (models) return new Set(models instanceof Map ? models.keys() : Array.isArray(models) ? models.map((m) => m.id ?? m) : Object.keys(models))
  const listed = await ctx.model?.list?.()
  const all = listed?.data ?? listed
  if (!Array.isArray(all)) return null
  const mine = all.filter((m) => (m.providerID ?? m.provider ?? m.model?.providerID) === provider).map((m) => m.id ?? m.modelID ?? m.model?.id).filter(Boolean)
  return mine.length ? new Set(mine) : null
}

export function agentFor(row, provider) {
  const entry = getJob(row.job)
  return {
    id: agentId(row.job, row.lane),
    name: row.lane && row.lane !== "standard" ? `${entry.name} · ${row.lane}` : entry.name,
    description: `${entry.purpose} When: ${entry.when}`,
    mode: entry.primary ? "primary" : "subagent",
    model: { providerID: provider, id: row.model },
    system: systemPrompt(row.job, row.family, { lane: row.lane && row.lane !== "standard" ? row.lane : undefined }),
    permissions: permissionRules(entry.policy, { delegateTool: TOOL }),
  }
}

export function addressNote(mentions) {
  const names = [...new Set(mentions.map((mention) => mention.text))]
  return `\n\n(Addressed to ${names.join(", ")}: hand that part to the job with the ${TOOL} tool, one goal per call, with a full brief.)`
}

export async function setup(ctx) {
  const options = ctx.options ?? {}
  const provider = options.provider ?? "lab"
  let routes = Array.isArray(options.available) ? new Set(options.available) : null
  let live = liveRows(routes, options)
  const registrations = []
  const hub = hubFor(options, { applySteer, tool: TOOL })
  const log = hub.log
  const detach = await hub.attach({ ctx, live: () => live, routes: () => routes })

  registrations.push(
    await ctx.agent.transform((editor) => {
      for (const row of live.values()) {
        const agent = agentFor(row, provider)
        editor.update(agent.id, (target) => {
          target.name = agent.name
          target.description = agent.description
          target.mode = agent.mode
          target.model = agent.model
          target.system = agent.system
          target.permissions = agent.permissions
        })
      }
      if (options.lead !== false && live.has("lead")) editor.default("lead")
    }),
  )

  registrations.push(
    await ctx.tool.transform((editor) => {
      editor.add({
        name: TOOL,
        description:
          "Hand one goal to one ghost job (scout, researcher, planner, builder, tester, reviewer, ...). The job runs in a child session on its own model and its answer comes back to you when it finishes. Give a full brief: goal, deliverable, scope, check, stopWhen. One goal per call; start several calls for several goals.",
        input: DELEGATE_INPUT,
        options: { codemode: false },
        execute: (input, context) => delegate(ctx, live, provider, input, context, log, hub.translator, hub.fallover),
      })
    }),
  )

  registrations.push(
    await ctx.session.hook("prompt", (event) => {
      const mentions = parseMentions(event.prompt?.text)
      if (mentions.length && typeof event.prompt.text === "string") event.prompt.text += addressNote(mentions)
    }),
  )

  // Narrow the live picks to the routes the provider really has, then rebuild the agent list.
  let closed = false
  const refreshed = Array.isArray(options.available)
    ? Promise.resolve()
    : (async () => {
        // The provider loads after the plugins: ask again for up to 30 seconds.
        let found = null
        for (let attempt = 0; attempt < 60 && !closed && !found; attempt++) {
          await new Promise((resolve) => setTimeout(resolve, attempt ? 500 : 0))
          found = await configuredRoutes(ctx, provider).catch(() => null)
        }
        if (closed || !found || found.size === 0) return
        routes = found
        live = liveRows(routes, options)
        await ctx.agent.reload()
      })().catch(() => {})

  return Object.assign(
    async () => {
      closed = true
      await detach()
      for (const registration of registrations.splice(0)) await registration.dispose()
    },
    { refreshed },
  )
}

// An inbound steer (core/session's message) applied to a live session. The control socket's `steer`
// method calls this; a later account sync will too.
export async function applySteer(ctx, steer, { provider = "lab", log } = {}) {
  const problems = validateSteer(steer)
  if (problems.length) throw new Error(`bad steer: ${problems.join("; ")}`)
  await log?.emit(steer.session, "steer.received", { steer }, { actor: steer.from === "remote" ? "remote" : "person" })
  if (steer.kind === "message") return ctx.session.prompt({ sessionID: steer.session, text: steer.text, delivery: "steer" })
  if (steer.kind === "stop") return ctx.session.interrupt({ sessionID: steer.session })
  if (steer.kind === "model") return ctx.session.switchModel({ sessionID: steer.session, model: { providerID: provider, id: steer.model } })
}

export { STEER_SCHEMA }

export async function delegate(ctx, live, provider, input, context, log, translator, fallover = null) {
  const caller = await ctx.session.get({ sessionID: context.sessionID })
  const depth = caller?.parentID ? 1 : 0
  const callerJob = fromAgentId(String(context.agent ?? ""))?.job ?? null
  const problems = validateBrief(input, { depth, callerJob })
  if (problems.length) return { content: `Not delegated:\n- ${problems.join("\n- ")}` }

  const key = agentId(input.job, input.lane)
  // A plan that ran out is skipped for new work too, until it resets.
  const row = fallover ? fallover.current(input.job, input.lane, live.get(key)) : live.get(key)
  const entry = getJob(input.job)
  if (!row) {
    const all = resolveAll({}).find((r) => agentId(r.job, r.lane) === key)
    return { content: `Not delegated: the ${entry.name} is unavailable on this host (chain: ${all?.chain.join(" > ")}).${entry.strict ? " It is strict, so it does not fall back to a weaker model." : ""}` }
  }
  const child = await ctx.session.create({
    parentID: context.sessionID,
    agent: key,
    model: { providerID: provider, id: row.model },
    title: `${entry.name}: ${input.goal}`.slice(0, 80),
    metadata: { ghostShift: { job: input.job, lane: input.lane ?? null, depth: 1, model: row.model } },
  })
  const childID = child?.id ?? child?.data?.id
  await log?.emit(context.sessionID, "job.delegated", { child: childID, job: input.job, lane: input.lane ?? null, model: row.model, skipped: row.skipped, brief: input }).catch(() => {})
  const text = renderBrief(input)
  translator?.expectMessage(childID, text, "ghost")
  await ctx.session.prompt({ sessionID: childID, text })
  return {
    content: `Started the ${entry.name} on ${row.model} (session ${childID}). Its answer comes back to this session when it finishes; carry on meanwhile or end your turn.`,
  }
}

export default { id, setup }
