import assert from "node:assert/strict"
import { test } from "node:test"
import { createGuardRunner } from "../lib/guard.js"
import { createEventLog, memorySink } from "../../../packages/session/src/index.js"

function rig(options = {}) {
  const sink = memorySink()
  const log = createEventLog({ sinks: [sink] })
  const calls = []
  const ctx = {
    session: {
      prompt: async ({ text }) => calls.push(["prompt", text]),
      switchModel: async ({ model }) => calls.push(["switch", model.id]),
      interrupt: async () => calls.push(["interrupt"]),
    },
  }
  const runner = createGuardRunner({ ctx: () => ctx, provider: "lab", log, options })
  const emit = (type, data, actor = "engine") => log.emit("s1", type, data, { actor })
  const loop = async () => {
    for (let i = 0; i < 3; i++) await emit("tool.started", { call: `c${i}`, tool: "shell", summary: "npm test" }, "agent")
    await runner.idle()
  }
  return { runner, calls, emit, loop, events: (type) => sink.events.filter((e) => e.type === type) }
}

test("a loop is redirected, then escalated to a stronger model of the job's chain, then stopped", async () => {
  const r = rig()
  await r.emit("session.started", { job: "builder", lane: "quick", model: "local" })
  await r.loop()
  assert.equal(r.calls[0][0], "prompt")
  assert.match(r.calls[0][1], /same shell call/)
  await r.loop()
  await r.runner.idle()
  assert.deepEqual(r.calls.slice(1, 2), [["switch", "chatgpt-small"]])
  const stuck = r.events("model.switched")[0].data
  assert.deepEqual([stuck.from, stuck.to, stuck.reason], ["local", "chatgpt-small", "stuck"])
  await r.loop()
  await r.runner.idle()
  assert.deepEqual(r.events("run.guarded").map((e) => [e.data.kind, e.data.tool, e.data.count, e.data.action, e.data.to]), [
    ["repeat_call", "shell", 3, "redirect", null],
    ["repeat_call", "shell", 3, "escalate", "chatgpt-small"],
    ["repeat_call", "shell", 3, "stop", null],
  ])
  assert.ok(r.calls.some((c) => c[0] === "interrupt"))
  assert.deepEqual(r.events("state.changed").at(-1).data, { state: "blocked", why: "loop" })
  assert.match(r.events("note").at(-1).data.text, /^Builder is paused: it kept making the same shell call/)
})

test("with no stronger model the escalation is a stop", async () => {
  const r = rig()
  await r.emit("session.started", { job: null, model: "local" })
  await r.loop()
  await r.loop()
  await r.runner.idle()
  assert.deepEqual(r.events("run.guarded").map((e) => e.data.action), ["redirect", "stop"])
})

test("an unproven claim is recorded and the model is told to run the check; a confirmed one is quiet", async () => {
  const r = rig()
  await r.emit("session.started", { job: "builder", model: "local" })
  await r.emit("diff.changed", { call: "e1", files: ["a.js"] })
  await r.emit("message.assistant", { text: "All tests pass." }, "agent")
  await r.runner.idle()
  assert.deepEqual(r.events("claim.checked").map((e) => [e.data.claim, e.data.verdict]), [["tests pass", "unproven"]])
  assert.match(r.calls.at(-1)[1], /did not run after your last edit/)
  await r.emit("check.finished", { call: "k", kind: "test", command: "npm test", ok: true, exit_code: 0 })
  await r.emit("message.assistant", { text: "All tests pass." }, "agent")
  await r.runner.idle()
  assert.equal(r.events("claim.checked").at(-1).data.verdict, "confirmed")
  assert.equal(r.calls.length, 1)
})

test("guard options turn parts off", async () => {
  const r = rig({ claims: false, escalate: false })
  await r.emit("session.started", { job: "builder", lane: "quick", model: "local" })
  await r.emit("message.assistant", { text: "All tests pass." }, "agent")
  await r.loop()
  await r.loop()
  await r.runner.idle()
  assert.deepEqual(r.events("run.guarded").map((e) => e.data.action), ["redirect", "stop"])
  assert.equal(r.events("claim.checked").length, 0)
})
