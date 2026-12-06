// The harness's OpenCode 2 adapter: a server plugin that puts the ghost jobs into an unmodified OpenCode.
//
// All the rules live in the core packages (packages/jobs, packages/delegate), which never import OpenCode.
// This file only translates them into OpenCode's documented plugin API (server plugin docs, 2.4.x):
//   ctx.agent.transform      one agent per job and Builder lane, with its live model, prompt and permissions
//   ctx.tool.transform       the `delegate` tool
//   ctx.session.create/prompt/get   a delegated job runs as a child session of the caller
//   ctx.session.hook("prompt")      `@job` in the person's message is turned into a delegate instruction
//   ctx.provider.get         which gateway routes this OpenCode is configured with
//   ctx.event.subscribe      runs starting and ending, written to the core's session event stream
// No experimental hooks.

import {
  agentId,
  fromAgentId,
  getJob,
  parseMentions,
  resolveAll,
  systemPrompt,
} from "../../packages/jobs/src/index.js"
import { DELEGATE_INPUT, renderBrief, validateBrief } from "../../packages/delegate/src/index.js"
import { createEventLog, jsonlSink, STEER_SCHEMA, validateSteer } from "../../packages/session/src/index.js"
import { permissionRules } from "./lib/permissions.js"

export const id = "ghost-shift.harness"
export const TOOL = "delegate"

// options:
//   provider:  OpenCode provider id of the lab gateway (default "lab", as the fleet configures it)
//   available: gateway route names to treat as live; default: the models that provider is configured with
//   engines:   child engines this host can start (CC: rungs need "claude-code"; none until that engine lands)
//   lead:      make the Lead the session's default agent (default true)
//   events:    a folder for the session event stream, one JSON Lines file per session (default: none)
export function liveRows(available, options = {}) {
  const rows = resolveAll({ available, engines: new Set(options.engines ?? []) })
  return new Map(rows.filter((row) => !row.unavailable).map((row) => [agentId(row.job, row.lane), row]))
}

// The gateway routes this OpenCode's provider is configured with. Read after setup: OpenCode is still
// loading plugins during setup, and asking for providers then waits on ourselves.
export async function configuredRoutes(ctx, provider) {
  const info = await ctx.provider.get({ providerID: provider })
  const models = info?.models ?? info?.data?.models
  if (!models) return null
  return new Set(models instanceof Map ? models.keys() : Array.isArray(models) ? models.map((m) => m.id ?? m) : Object.keys(models))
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
  let live = liveRows(Array.isArray(options.available) ? new Set(options.available) : null, options)
  const registrations = []
  const log = createEventLog({ sinks: [...(options.events ? [jsonlSink(options.events)] : []), ...(options.sinks ?? [])] })
  const controller = new AbortController()
  if (options.events || options.sinks) watchRuns(ctx, log, controller.signal)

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
        execute: (input, context) => delegate(ctx, live, provider, input, context, log),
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
        await new Promise((resolve) => setTimeout(resolve, 0))
        const routes = await configuredRoutes(ctx, provider).catch(() => null)
        if (closed || !routes || routes.size === 0) return
        live = liveRows(routes, options)
        await ctx.agent.reload()
      })().catch(() => {})

  return Object.assign(
    async () => {
      closed = true
      controller.abort()
      for (const registration of registrations.splice(0)) await registration.dispose()
    },
    { refreshed },
  )
}

// Runs as session events: OpenCode's documented event stream in, the core's event stream out.
const RUN_EVENTS = {
  "session.created": (data) => ["session.started", { agent: data.agent ?? null, model: data.model?.id ?? null, parent: data.parentID ?? null }],
  "session.execution.started": () => ["run.started", {}],
  "session.execution.succeeded": () => ["run.ended", { outcome: "succeeded" }],
  "session.execution.failed": (data) => ["run.ended", { outcome: "failed", error: data.error?.message ?? null }],
  "session.execution.interrupted": (data) => ["run.ended", { outcome: "interrupted", reason: data.reason ?? null }],
}

function watchRuns(ctx, log, signal) {
  ;(async () => {
    for await (const event of ctx.event.subscribe({ types: Object.keys(RUN_EVENTS), signal })) {
      const sessionID = event?.data?.sessionID
      if (!sessionID) continue
      const [type, data] = RUN_EVENTS[event.type](event.data)
      await log.emit(sessionID, type, data).catch(() => {})
    }
  })().catch(() => {})
}

// An inbound steer (core/session's message) applied to a live session. Nothing calls this from outside
// yet: the transport (another window, an account sync) is its own piece of work.
export async function applySteer(ctx, steer, { provider = "lab", log } = {}) {
  const problems = validateSteer(steer)
  if (problems.length) throw new Error(`bad steer: ${problems.join("; ")}`)
  await log?.emit(steer.session, "steer.received", { steer })
  if (steer.kind === "message") return ctx.session.prompt({ sessionID: steer.session, text: steer.text, delivery: "steer" })
  if (steer.kind === "stop") return ctx.session.interrupt({ sessionID: steer.session })
  if (steer.kind === "model") return ctx.session.switchModel({ sessionID: steer.session, model: { providerID: provider, id: steer.model } })
}

export { STEER_SCHEMA }

export async function delegate(ctx, live, provider, input, context, log) {
  const caller = await ctx.session.get({ sessionID: context.sessionID })
  const depth = caller?.parentID ? 1 : 0
  const callerJob = fromAgentId(String(context.agent ?? ""))?.job ?? null
  const problems = validateBrief(input, { depth, callerJob })
  if (problems.length) return { content: `Not delegated:\n- ${problems.join("\n- ")}` }

  const key = agentId(input.job, input.lane)
  const row = live.get(key)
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
  await ctx.session.prompt({ sessionID: childID, text: renderBrief(input) })
  return {
    content: `Started the ${entry.name} on ${row.model} (session ${childID}). Its answer comes back to this session when it finishes; carry on meanwhile or end your turn.`,
  }
}

export default { id, setup }
