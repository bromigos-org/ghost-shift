import assert from "node:assert/strict"
import { test } from "node:test"
import plugin, { addressNote, agentFor } from "../server.js"
import { permissionRules } from "../lib/permissions.js"
import { applySteer, STEER_SCHEMA } from "../server.js"
import { parseMentions, resolve } from "../../../packages/jobs/src/index.js"
import { createEventLog, memorySink } from "../../../packages/session/src/index.js"

// A small fake of OpenCode 2's documented plugin context (server plugin docs: Agent, Tools, Sessions, Hooks).
function fakeHost({ options = {}, sessions = {} } = {}) {
  const agents = new Map()
  const tools = new Map()
  const hooks = []
  const created = []
  const prompts = []
  let transforms = []
  let defaultAgent
  const reg = (list, item) => (list.push(item), { dispose: async () => list.splice(list.indexOf(item), 1) })
  const runAgents = () => {
    agents.clear()
    for (const fn of transforms)
      fn({
        update: (id, cb) => {
          const agent = agents.get(id) ?? { id }
          cb(agent)
          agents.set(id, agent)
        },
        default: (id) => (defaultAgent = id),
        list: () => [...agents.values()],
        get: (id) => agents.get(id),
        remove: (id) => agents.delete(id),
      })
  }
  const ctx = {
    options,
    agent: {
      transform: async (fn) => {
        transforms.push(fn)
        runAgents()
        return { dispose: async () => (transforms = transforms.filter((f) => f !== fn)) }
      },
      reload: async () => runAgents(),
    },
    tool: { transform: async (fn) => (fn({ add: (tool) => tools.set(tool.name, tool) }), { dispose: async () => tools.clear() }) },
    provider: { get: async () => ({ models: { local: {}, "chatgpt-main": {}, "copilot-gpt-main": {} } }) },
    session: {
      hook: async (name, cb) => reg(hooks, { name, cb }),
      get: async ({ sessionID }) => sessions[sessionID] ?? { id: sessionID },
      create: async (input) => (created.push(input), { id: `child_${created.length}` }),
      prompt: async (input) => (prompts.push(input), { id: "msg" }),
      interrupt: async (input) => (prompts.push({ interrupt: input }), { interrupted: true }),
      switchModel: async (input) => void prompts.push({ switchModel: input }),
    },
    event: {
      subscribe: ({ signal }) => ({
        [Symbol.asyncIterator]() {
          let sent = false
          return {
            next: async () => {
              if (!sent) {
                sent = true
                return { done: false, value: { type: "session.execution.started", data: { sessionID: "ses_lead" } } }
              }
              await new Promise((resolve) => signal.addEventListener("abort", resolve))
              return { done: true }
            },
          }
        },
      }),
    },
  }
  return { ctx, agents, tools, hooks, created, prompts, default: () => defaultAgent }
}

const brief = { job: "scout", goal: "Find the config loader.", deliverable: "Paths.", scope: "src/ only.", check: "Paths exist.", stopWhen: "One search." }

test("registers every job as an agent, the Lead as default, and narrows to the provider's routes", async () => {
  const host = fakeHost()
  const cleanup = await plugin.setup(host.ctx)
  assert.equal(host.agents.size, 23)
  assert.equal(host.default(), "lead")
  assert.equal(host.agents.get("lead").mode, "primary")
  assert.equal(host.agents.get("scout").mode, "subagent")
  await cleanup.refreshed
  // Only local, chatgpt-main and copilot-gpt-main exist: strict jobs with no live rung drop out.
  assert.equal(host.agents.get("scout").model.id, "local")
  assert.equal(host.agents.has("planner"), false)
  assert.equal(host.agents.get("builder").model.id, "chatgpt-main")
  assert.equal(host.agents.get("builder-quick").model.id, "local")
  await cleanup()
})

test("delegate starts a child session with the job's agent, model and brief", async () => {
  const host = fakeHost({ options: { available: ["local", "chatgpt-main"] } })
  await plugin.setup(host.ctx)
  const result = await host.tools.get("delegate").execute(brief, { sessionID: "ses_lead", agent: "lead" })
  assert.match(result.content, /Started the Scout on local/)
  assert.deepEqual(
    [host.created[0].parentID, host.created[0].agent, host.created[0].model],
    ["ses_lead", "scout", { providerID: "lab", id: "local" }],
  )
  assert.match(host.prompts[0].text, /Goal: Find the config loader/)
})

test("delegate refuses depth 2, non-Lead callers, bad briefs and unavailable strict jobs", async () => {
  const host = fakeHost({ options: { available: ["local"] }, sessions: { ses_child: { id: "ses_child", parentID: "ses_lead" } } })
  await plugin.setup(host.ctx)
  const run = (input, context) => host.tools.get("delegate").execute(input, context)
  assert.match((await run(brief, { sessionID: "ses_child", agent: "scout" })).content, /one level deep/)
  assert.match((await run(brief, { sessionID: "ses_x", agent: "builder" })).content, /cannot delegate/)
  assert.match((await run({ ...brief, goal: "1. a\n2. b" }, { sessionID: "ses_x", agent: "lead" })).content, /one goal/)
  assert.match((await run({ ...brief, job: "planner" }, { sessionID: "ses_x", agent: "lead" })).content, /unavailable.*strict/)
  assert.equal(host.created.length, 0)
})

test("@job in the person's message gets a delegate note", async () => {
  const host = fakeHost()
  await plugin.setup(host.ctx)
  const event = { prompt: { text: "@builder:deep fix the parser, @types/node stays" } }
  for (const hook of host.hooks.filter((h) => h.name === "prompt")) await hook.cb(event)
  assert.match(event.prompt.text, /Addressed to @builder:deep: hand that part to the job with the delegate tool/)
  assert.equal(addressNote(parseMentions("@scout @scout")).match(/@scout/g).length, 1)
})

test("permissions: read-only jobs cannot edit, only search, and nobody pushes or uses the built-in subagent", () => {
  const last = (rules, action, resource) => rules.filter((r) => (r.action === action || r.action === "*") && (r.resource === resource || r.resource === "*")).at(-1)?.effect
  const scout = permissionRules("readOnly")
  assert.equal(last(scout, "edit", "*"), "deny")
  assert.equal(last(scout, "shell", "*"), "deny")
  assert.equal(last(scout, "delegate", "*"), "deny")
  assert.equal(last(scout, "subagent", "*"), "deny")
  const builder = permissionRules("worktree")
  assert.equal(last(builder, "edit", "*"), "allow")
  assert.equal(last(builder, "shell", "git push*"), "deny")
  const lead = permissionRules("lead")
  assert.equal(last(lead, "delegate", "*"), "allow")
  assert.equal(last(lead, "edit", "*"), "deny")
})

test("agentFor gives the job's prompt for the model family that runs it", () => {
  const row = { job: "builder", lane: "quick", ...resolve("builder", { lane: "quick" }) }
  const agent = agentFor(row, "lab")
  assert.equal(agent.id, "builder-quick")
  assert.equal(agent.name, "Builder · quick")
  assert.match(agent.system, /ESCALATE/)
})

test("session events: delegation and runs go to the core's stream; steer is applied", async () => {
  const memory = memorySink()
  const host = fakeHost({ options: { available: ["local"], sinks: [memory] } })
  const cleanup = await plugin.setup(host.ctx)
  await host.tools.get("delegate").execute(brief, { sessionID: "ses_lead", agent: "lead" })
  await new Promise((resolve) => setImmediate(resolve))
  const types = memory.events.map((e) => `${e.id} ${e.type}`)
  assert.ok(types.some((line) => / run\.started$/.test(line)), types.join())
  const lead = memory.events.filter((e) => e.session === "ses_lead")
  assert.deepEqual(lead.map((e) => e.seq), lead.map((_, i) => i + 1), "gapless seq")
  assert.equal(lead[0].type, "session.started")
  const delegated = memory.events.find((e) => e.type === "job.delegated")
  assert.deepEqual([delegated.data.child, delegated.data.job, delegated.data.model], ["child_1", "scout", "local"])
  const log = createEventLog({ sinks: [memory] })
  await applySteer(host.ctx, { schema: STEER_SCHEMA, id: "st_1", session: "ses_lead", kind: "message", text: "use the other file" }, { log })
  await applySteer(host.ctx, { schema: STEER_SCHEMA, id: "st_2", session: "ses_lead", kind: "stop" }, { log })
  assert.equal(host.prompts.at(-2).text, "use the other file")
  assert.deepEqual(host.prompts.at(-1), { interrupt: { sessionID: "ses_lead" } })
  await assert.rejects(applySteer(host.ctx, { kind: "stop" }), /bad steer/)
  await cleanup()
})

test("routes come from ctx.model.list when the provider carries no models (OpenCode 2.4), once it has loaded", async () => {
  const { configuredRoutes } = await import("../server.js")
  let loaded = false
  const ctx = {
    provider: { get: async () => { if (!loaded) throw new Error("Provider not found: lab"); return { data: { id: "lab", settings: {} } } } },
    model: { list: async () => ({ data: [{ id: "local", providerID: "lab" }, { id: "chatgpt-main", providerID: "other" }] }) },
  }
  await assert.rejects(configuredRoutes(ctx, "lab"), /not found/)
  loaded = true
  assert.deepEqual([...(await configuredRoutes(ctx, "lab"))], ["local"])
  assert.equal(await configuredRoutes({ provider: { get: async () => ({}) }, model: { list: async () => [] } }, "lab"), null)
})
