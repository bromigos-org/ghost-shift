import assert from "node:assert/strict"
import { test } from "node:test"
import { createPlanBook, limitFrom, pausedNote, planOf, providerOf, resetFrom, resolve, LAB_CODING, LAB_SHORT } from "../src/index.js"

// The answers below are the providers' real 429 bodies, as OpenCode 2 hands them over
// (session.execution.failed / session.retry.scheduled: error.type, status, response.body, retryAfterMs).
const NOW = Date.parse("2026-12-06T20:00:00Z")
const OPENAI_QUOTA = { kind: "provider.quota", status: 429, message: "You exceeded your current quota, please check your plan and billing details.", body: JSON.stringify({ error: { message: "You exceeded your current quota, please check your plan and billing details.", type: "insufficient_quota", param: null, code: "insufficient_quota" } }) }
const CHATGPT_USAGE = { kind: "provider.quota", status: 429, message: "The usage limit has been reached", body: JSON.stringify({ error: { type: "usage_limit_reached", message: "The usage limit has been reached", plan_type: "plus", resets_at: Date.parse("2026-12-06T23:00:00Z") / 1000 } }) }
const ANTHROPIC_RATE = { kind: "provider.rate-limit", status: 429, message: "This request would exceed your account's rate limit. Please try again later.", body: JSON.stringify({ type: "error", error: { type: "rate_limit_error", message: "This request would exceed your account's rate limit. Please try again later." } }), retryAfterMs: 3 * 3600_000 }
const COPILOT_QUOTA = { status: 429, message: "You have exceeded your premium requests allowance.", body: JSON.stringify({ error: { message: "You have exceeded your premium requests allowance.", code: "quota_exceeded" } }) }
const OPENAI_TPM = { kind: "provider.rate-limit", status: 429, message: "Rate limit reached for gpt in organization org-x on tokens per min (TPM). Please try again in 2s.", body: JSON.stringify({ error: { type: "tokens", code: "rate_limit_exceeded", message: "Rate limit reached... Please try again in 2s." } }), retryAfterMs: 2000 }

test("a plan limit is read from each provider's real answer", () => {
  assert.deepEqual(limitFrom(OPENAI_QUOTA, { now: NOW }), { provider: "openai", status: 429, resets_at: null })
  assert.deepEqual(limitFrom(CHATGPT_USAGE, { now: NOW }), { provider: "openai", status: 429, resets_at: "2026-12-06T23:00:00.000Z" })
  assert.deepEqual(limitFrom(ANTHROPIC_RATE, { now: NOW }), { provider: "anthropic", status: 429, resets_at: "2026-12-06T23:00:00.000Z" })
  assert.equal(limitFrom(COPILOT_QUOTA, { now: NOW }).provider, "copilot")
})

test("a short rate limit, or any other failure, is not a plan limit", () => {
  assert.equal(limitFrom(OPENAI_TPM, { now: NOW }), null)
  assert.equal(limitFrom({ ...ANTHROPIC_RATE, retryAfterMs: undefined }, { now: NOW }), null)
  assert.equal(limitFrom({ status: 500, message: "Internal server error" }), null)
  assert.equal(limitFrom({ kind: "provider.auth", status: 401, message: "invalid x-api-key" }), null)
  assert.equal(limitFrom(null), null)
})

test("the reset time comes from the answer: resets_at, resets_in_seconds, then the retry delay", () => {
  assert.equal(resetFrom({ body: '{"error":{"resets_in_seconds":5400}}' }, NOW), "2026-12-06T21:30:00.000Z")
  assert.equal(resetFrom({ retryAfterMs: 60_000 }, NOW), "2026-12-06T20:01:00.000Z")
  assert.equal(resetFrom({ message: "no hint" }, NOW), null)
  assert.equal(providerOf(""), null)
})

test("each rung's plan; the lab's models are on none", () => {
  assert.equal(planOf("chatgpt-main"), "chatgpt")
  assert.equal(planOf("copilot-gpt-main"), "copilot")
  assert.equal(planOf("CC:opus-5.5"), "claude")
  assert.equal(planOf(LAB_SHORT), null)
  assert.equal(planOf(LAB_CODING), null)
  assert.equal(planOf("my-route"), "route:my-route")
  assert.equal(planOf("chatgpt-main", { "chatgpt-*": "team" }), "team")
})

test("a job moves past the plan that ran out, keeps its order, and comes back after the reset", () => {
  const book = createPlanBook()
  book.markOut("chatgpt", "2026-12-06T23:00:00.000Z", NOW)
  const chain = resolve("lead").chain
  const next = resolve("lead", { exclude: book.excluded(chain, NOW) })
  assert.equal(next.model, LAB_SHORT)
  assert.deepEqual(next.skipped.map((s) => s.why), ["plan limit", "plan limit"])
  assert.equal(book.nextReset(NOW).resets_at, "2026-12-06T23:00:00.000Z")
  const later = Date.parse("2026-12-06T23:00:01Z")
  assert.equal(resolve("lead", { exclude: book.excluded(chain, later) }).model, "chatgpt-main")
  assert.equal(book.isOut("chatgpt", later), false)
})

test("a plan that gave no reset time is held for holdMs", () => {
  const book = createPlanBook({ holdMs: 1000 })
  book.markOut("copilot", null, NOW)
  assert.equal(book.isOut("copilot", NOW + 999), true)
  assert.equal(book.isOut("copilot", NOW + 1001), false)
})

test("a strict job waits instead of dropping to the lab", () => {
  const book = createPlanBook()
  book.markOut("claude", null, NOW)
  book.markOut("copilot", null, NOW)
  const picked = resolve("planner", { engines: new Set(["claude-code"]), exclude: book.excluded(resolve("planner").chain, NOW) })
  assert.equal(picked.unavailable, true)
  assert.match(pausedNote("Planner", "3:00 PM"), /^Planner is paused: every plan in its chain hit its limit; the first resets 3:00 PM\.$/)
})

test("config chains replace the registry's, by job or job:lane", () => {
  assert.deepEqual(resolve("lead", { chains: { lead: ["a", "b"] } }).chain, ["a", "b"])
  assert.deepEqual(resolve("builder", { lane: "quick", chains: { "builder:quick": ["x"] } }).chain, ["x"])
  assert.notDeepEqual(resolve("builder", { lane: "deep", chains: { "builder:quick": ["x"] } }).chain, ["x"])
})

test("a mapped model id spends the plan of the role it plays", () => {
  const models = { local: "qwen3:8b", "chatgpt-main": "gpt-6.2-sol", "copilot-gpt-main": "gpt-6.2-sol-copilot" }
  assert.equal(planOf("qwen3:8b", {}, models), null)
  assert.equal(planOf("gpt-6.2-sol", {}, models), "chatgpt")
  assert.equal(planOf("gpt-6.2-sol-copilot", {}, models), "copilot")
  assert.equal(planOf("chatgpt-deep"), "chatgpt")
  // One of your own models on a plan role too is still your own: no plan.
  assert.equal(planOf("qwen3:8b", {}, { local: "qwen3:8b", "chatgpt-main": "qwen3:8b" }), null)
  // `plans` may name the model id or the role.
  assert.equal(planOf("gpt-6.2-sol", { "gpt-6.2-sol": "team" }, models), "team")
  assert.equal(planOf("gpt-6.2-sol", { "chatgpt-*": "team" }, models), "team")
  const book = createPlanBook({ models })
  book.markOut(book.planOf("gpt-6.2-sol"), "2099-01-01T00:00:00Z", 0)
  assert.deepEqual([...book.excluded(["chatgpt-main", "local", "copilot-gpt-main"], 0).keys()], ["chatgpt-main"])
})
