import assert from "node:assert/strict"
import { test } from "node:test"
import { renderBrief, validateBrief } from "../src/index.js"

const brief = {
  job: "scout",
  goal: "Find where the gateway key is read.",
  deliverable: "File paths with line numbers.",
  scope: "scripts/ only.",
  check: "Each path exists.",
  stopWhen: "After ten minutes or one full search.",
}

test("a complete brief from the Lead passes", () => {
  assert.deepEqual(validateBrief(brief, { depth: 0, callerJob: "lead" }), [])
  assert.deepEqual(validateBrief(brief, { depth: 0, callerJob: null }), [])
})

test("depth 1: a child cannot delegate, and only the Lead hands out work", () => {
  assert.match(validateBrief(brief, { depth: 1 }).join(), /one level deep/)
  assert.match(validateBrief(brief, { depth: 0, callerJob: "builder" }).join(), /cannot delegate/)
})

test("every brief field is required", () => {
  const { check, ...rest } = brief
  assert.match(validateBrief(rest).join(), /needs a check/)
})

test("one goal per call", () => {
  for (const goal of ["1. find x\n2. fix y", "- find x\n- fix y", "Find x and then fix y", "find x; fix y; test z"])
    assert.match(validateBrief({ ...brief, goal }).join(), /one goal per delegate call/, goal)
})

test("unknown jobs, the Lead itself and bad lanes are refused", () => {
  assert.match(validateBrief({ ...brief, job: "wizard" }).join(), /unknown job/)
  assert.match(validateBrief({ ...brief, job: "lead" }).join(), /own seat/)
  assert.match(validateBrief({ ...brief, lane: "deep" }).join(), /no lane/)
  assert.deepEqual(validateBrief({ ...brief, job: "builder", lane: "deep" }), [])
})

test("the brief text names every field", () => {
  const text = renderBrief({ ...brief, job: "builder", lane: "quick" })
  for (const label of ["Brief for the Builder (quick lane)", "Goal:", "Deliverable:", "Scope:", "Check:", "Stop when:"]) assert.ok(text.includes(label), label)
})
