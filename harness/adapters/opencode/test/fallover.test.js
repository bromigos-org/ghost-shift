import assert from "node:assert/strict"
import { test } from "node:test"
import { createFallover, CONTINUE_TEXT } from "../lib/fallover.js"
import { createEventLog, memorySink } from "../../../packages/session/src/index.js"
import { LAB_SHORT } from "../../../packages/jobs/src/index.js"

const RESETS = Date.parse("2026-12-06T23:00:00Z")
const failed = (sessionID, error) => ({ type: "session.execution.failed", data: { sessionID, error } })
const QUOTA = { type: "provider.quota", status: 429, message: "The usage limit has been reached", response: { body: JSON.stringify({ error: { type: "usage_limit_reached", resets_at: RESETS / 1000 } }) } }

function rig({ agent = "lead", model = "chatgpt-main", start = Date.parse("2026-12-06T20:00:00Z") } = {}) {
  let clock = start
  const sink = memorySink()
  const log = createEventLog({ sinks: [sink] })
  const sessions = { s1: { id: "s1", agent, model: { providerID: "lab", id: model } } }
  const calls = []
  const ctx = {
    session: {
      get: async ({ sessionID }) => ({ data: sessions[sessionID] }),
      switchModel: async ({ sessionID, model }) => (calls.push(["switch", model.id]), (sessions[sessionID].model = model)),
      prompt: async ({ text }) => calls.push(["prompt", text]),
      interrupt: async () => calls.push(["interrupt"]),
    },
  }
  const fallover = createFallover({ ctx: () => ctx, provider: "lab", log, now: () => clock, options: { timeZone: "America/Los_Angeles" } })
  return { fallover, calls, sessions, events: () => sink.events, tick: (ms) => (clock += ms) }
}

test("a usage limit moves the session to the next model, says so, and carries on", async () => {
  const r = rig()
  await r.fallover.handle(failed("s1", QUOTA))
  assert.deepEqual(r.calls, [["switch", LAB_SHORT], ["prompt", CONTINUE_TEXT]])
  const switched = r.events().find((e) => e.type === "model.switched")
  assert.equal(switched.actor, "engine")
  assert.deepEqual(
    { ...switched.data, skipped: switched.data.skipped.length },
    { job: "lead", lane: null, from: "chatgpt-main", to: LAB_SHORT, reason: "plan_limit", plan: "chatgpt", provider: "openai", status: 429, resets_at: "2026-12-06T23:00:00.000Z", skipped: 2 },
  )
  r.fallover.close()
})

test("other failures leave the session where it is", async () => {
  const r = rig()
  await r.fallover.handle(failed("s1", { type: "provider.auth", status: 401, message: "bad key" }))
  await r.fallover.handle({ type: "session.retry.scheduled", data: { sessionID: "s1", error: { type: "provider.rate-limit", status: 429, message: "slow down", retryAfterMs: 2000 } } })
  assert.deepEqual(r.calls, [])
  assert.equal(r.events().length, 0)
})

test("a long rate-limit retry is interrupted and moved instead of waited out", async () => {
  const r = rig()
  const body = JSON.stringify({ type: "error", error: { type: "rate_limit_error", message: "This request would exceed your account's rate limit." } })
  await r.fallover.handle({ type: "session.retry.scheduled", data: { sessionID: "s1", error: { type: "provider.rate-limit", status: 429, message: "rate limit", response: { body }, retryAfterMs: 3600_000 } } })
  assert.deepEqual(r.calls.map((c) => c[0]), ["interrupt", "switch", "prompt"])
  assert.equal(r.events().find((e) => e.type === "model.switched").data.provider, "anthropic")
  r.fallover.close()
})

test("after the reset the session goes back to its first model", async () => {
  const r = rig()
  await r.fallover.handle(failed("s1", QUOTA))
  r.tick(RESETS - Date.parse("2026-12-06T20:00:00Z") + 1000)
  await r.fallover.handle({ type: "session.execution.succeeded", data: { sessionID: "s1" } })
  const back = r.events().filter((e) => e.type === "model.switched").at(-1)
  assert.deepEqual([back.data.from, back.data.to, back.data.reason], [LAB_SHORT, "chatgpt-main", "plan_reset"])
  assert.equal(r.fallover.moved.size, 0)
  r.fallover.close()
})

test("new work skips the plan that is out until it resets", async () => {
  const r = rig()
  await r.fallover.handle(failed("s1", QUOTA))
  const row = { job: "lead", lane: null, model: "chatgpt-main", skipped: [] }
  assert.equal(r.fallover.current("lead", undefined, row).model, LAB_SHORT)
  r.tick(4 * 3600_000)
  assert.equal(r.fallover.current("lead", undefined, row), row)
  r.fallover.close()
})

test("a strict job with every plan out is paused, with a plain note for the owner", async () => {
  const r = rig({ agent: "planner", model: "copilot-claude-deep" })
  await r.fallover.handle(failed("s1", { type: "provider.quota", status: 429, message: "You have exceeded your premium requests allowance.", response: { body: '{"error":{"code":"quota_exceeded"}}' }, retryAfterMs: 3600_000 }))
  assert.deepEqual(r.calls, [])
  const types = r.events().map((e) => [e.type, e.data.state ?? e.data.text])
  assert.deepEqual(types[0], ["state.changed", "blocked"])
  assert.match(types[1][1], /^Planner is paused: every plan in its chain hit its limit; the first resets 1:00 PM\.$/)
  assert.equal(r.events().some((e) => e.type === "model.switched"), false)
  r.fallover.close()
})

test("a session started on its agent runs on the agent's live model, and that is what it moves from", async () => {
  const sink = memorySink()
  const calls = []
  const ctx = {
    session: {
      get: async () => ({ data: { id: "s2", agent: "lead" } }),
      switchModel: async ({ model }) => calls.push(model.id),
      prompt: async () => {},
    },
  }
  const fallover = createFallover({ ctx: () => ctx, provider: "lab", log: createEventLog({ sinks: [sink] }), liveModel: (agent) => (agent === "lead" ? "chatgpt-main" : null), now: () => Date.parse("2026-12-06T20:00:00Z") })
  await fallover.handle(failed("s2", QUOTA))
  assert.deepEqual(calls, [LAB_SHORT])
  assert.equal(sink.events.find((e) => e.type === "model.switched").data.from, "chatgpt-main")
  fallover.close()
})
