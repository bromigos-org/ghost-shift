import assert from "node:assert/strict"
import { test } from "node:test"
import { measure, summarize } from "../measure.js"
import { benchConfig, parseArgs } from "../run.mjs"

let seq = 0
const ev = (type, data = {}) => ({ seq: ++seq, type, data })
const call = (summary = "ls", tool = "shell") => ev("tool.started", { tool, summary })
const run = (...inner) => [ev("run.started"), ...inner, ev("run.ended", { outcome: "succeeded" })]

test("a run that ends repeating the same call, or at its limit with no change, or with no answer, is stuck", () => {
  const looping = measure([...run(call(), call(), call())], { changedFiles: 1 })
  assert.deepEqual(looping.stuck, ["repeat_call", "no_answer"])
  assert.deepEqual(measure([...run(call(), call(), call(), ev("message.assistant", { text: "Nothing more to list; done." }))]).stuck, [])
  assert.equal(looping.loops, 1)
  assert.deepEqual(measure([...run(call("a"), ev("message.assistant", { text: "" }))], { limitHit: true }).stuck, ["limit", "no_answer"])
})

test("a loop the run got out of counts as a loop, not as stuck", () => {
  const m = measure([...run(call(), call(), call(), ev("run.guarded", { action: "redirect" }), call("cat a"), ev("diff.changed", { files: ["a"] }), ev("message.assistant", { text: "Done." }))], { changedFiles: 1 })
  assert.deepEqual([m.stuck, m.loops, m.steps, m.guarded], [[], 1, 4, ["redirect"]])
})

test("five runs at the end with no tool and no change is no progress", () => {
  const idle = Array.from({ length: 5 }, () => run(ev("message.assistant", { text: "thinking" }))).flat()
  assert.deepEqual(measure([...run(call()), ...idle], { changedFiles: 0 }).stuck, ["no_progress"])
})

test("the summary per arm: stuck runs, loops, tokens and pass", () => {
  const rows = [
    { arm: "baseline", stuck: ["limit"], loops: 2, tokens: { input: 900, output: 100 }, seconds: 60, pass: false },
    { arm: "baseline", stuck: [], loops: 0, tokens: { input: 300, output: 100 }, seconds: 20, pass: true },
    { arm: "guard", stuck: [], loops: 1, tokens: { input: 200, output: 50 }, seconds: 30, pass: true },
  ]
  const [baseline, guard] = summarize(rows)
  assert.deepEqual([baseline.runs, baseline.stuck, baseline.loops, baseline.tokens_total, baseline.tokens_median, baseline.passed], [2, 1, 2, 1400, 700, 1])
  assert.deepEqual([guard.stuck, guard.tokens_total, guard.passed, guard.scored], [0, 250, 1, 1])
})

test("the bench's settings: one gateway model, the guard on or off with no escalation, the key by reference only", () => {
  const on = benchConfig({ gateway: "http://gw/v1", model: "hive", events: "/tmp/e", arm: "guard" })
  assert.deepEqual(Object.keys(on.providers.bench.models), ["hive"])
  assert.equal(on.providers.bench.settings.apiKey, "{env:GHOST_GATEWAY_KEY}")
  assert.deepEqual(on.plugins[0].options.guard, { escalate: false })
  assert.equal(on.plugins[0].options.fallover, false)
  assert.equal(benchConfig({ gateway: "g", model: "hive", events: "e", arm: "baseline" }).plugins[0].options.guard, false)
  assert.throws(() => parseArgs(["--dir", ".", "--task-file", "t", "--model", "hive", "--arm", "other"]), /guard or baseline/)
})
