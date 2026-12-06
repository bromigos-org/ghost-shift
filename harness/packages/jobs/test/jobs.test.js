import assert from "node:assert/strict"
import fs from "node:fs"
import { test } from "node:test"
import {
  agentId, chainFor, doctorModels, familyOf, formatDoctor, fromAgentId, JOB_IDS, JOBS, parseMentions,
  resolve, resolveAll, systemPrompt, validateRegistry,
} from "../src/index.js"

test("the registry is sound and has the 21 jobs of the roster", () => {
  assert.deepEqual(validateRegistry(), [])
  assert.equal(JOBS.length, 21)
  for (const id of ["lead", "planner", "plan-reviewer", "architect", "scout", "researcher", "builder", "designer", "writer", "tester",
    "reviewer", "risk-reviewer", "verifier", "judge", "ci-doctor", "security", "archivist", "triage", "ops", "release", "analyst"])
    assert.ok(JOB_IDS.includes(id), id)
  assert.ok(JOBS.every((job) => job.character === null), "characters are not cast yet")
})

test("registry rules catch a strict chain ending on the lab model and a delegating child", () => {
  const bad = [{ id: "x", name: "X", character: null, chain: ["gpt-6.2-sol", "hive"], strict: true, policy: "lead" }]
  const problems = validateRegistry(bad)
  assert.ok(problems.some((p) => p.includes("strict chain ends on a lab model")))
  assert.ok(problems.some((p) => p.includes("only the Lead may delegate")))
})

test("first rungs follow the local-first table", () => {
  assert.equal(chainFor("scout")[0], "hive")
  assert.equal(chainFor("builder", { lane: "quick" })[0], "qwen3.8-flash-next")
  assert.equal(chainFor("builder", { lane: "deep" }).some((r) => r === "hive" || r === "qwen3.8-flash-next"), false)
  assert.equal(chainFor("lead")[0], "gpt-6.2-sol")
  assert.deepEqual(chainFor("reviewer", { writerFamily: "gpt" })[0], "CC:opus-5.5")
  assert.throws(() => chainFor("scout", { lane: "deep" }), /no lanes/)
})

test("families", () => {
  assert.equal(familyOf("CC:opus-5.5"), "claude")
  assert.equal(familyOf("copilot-claude-sonnet-5.5"), "claude")
  assert.equal(familyOf("gpt-6.2-sol"), "gpt")
  assert.equal(familyOf("copilot-gemini-4-argon"), "gemini")
  assert.equal(familyOf("hive"), "open")
  assert.equal(familyOf("qwen3.8-flash-next"), "open")
})

test("resolve skips what the host cannot run and stops strict jobs at the end", () => {
  const noClaude = resolve("planner", { available: new Set(["gpt-6.2-sol"]) })
  assert.equal(noClaude.unavailable, true)
  assert.equal(noClaude.skipped.length, 3)
  const viaCopilot = resolve("planner", { available: new Set(["copilot-claude-opus-5.5"]) })
  assert.equal(viaCopilot.model, "copilot-claude-opus-5.5")
  const withEngine = resolve("planner", { engines: new Set(["claude-code"]) })
  assert.deepEqual([withEngine.engine, withEngine.model], ["claude-code", "opus-5.5"])
  const scoutDown = resolve("scout", { available: new Set(["gpt-6-luna"]) })
  assert.equal(scoutDown.model, "gpt-6-luna")
})

test("@job addressing finds jobs and lanes and ignores everything else", () => {
  const found = parseMentions("@scout find it, then @builder:deep and @plan-reviewer. mail a@b.org, @types/node, @nobody, @scout:deep")
  assert.deepEqual(found.map((m) => m.text), ["@scout", "@builder:deep", "@plan-reviewer"])
  assert.equal(agentId("builder", "deep"), "builder-deep")
  assert.equal(agentId("builder", "standard"), "builder")
  assert.deepEqual(fromAgentId("builder-quick"), { job: "builder", lane: "quick" })
  assert.deepEqual(fromAgentId("plan-reviewer"), { job: "plan-reviewer", lane: null })
  assert.equal(fromAgentId("build"), null)
})

test("prompts: the job's own text plus its family preset", () => {
  const lead = systemPrompt("lead", "gpt")
  assert.match(lead, /You are the Lead/)
  assert.match(lead, /delegate tool/)
  const quick = systemPrompt("builder", "open", { lane: "quick" })
  assert.match(quick, /Builder \(quick lane\)/)
  assert.match(quick, /ESCALATE/)
  assert.match(systemPrompt("tester", "open"), /never product code/)
})

test("doctor lists every job and lane with its live model", () => {
  const report = doctorModels({ gateway: { checked: true, models: ["hive", "gpt-6.2-sol", "gpt-6-luna"] } })
  assert.equal(report.rows.length, 23)
  const text = formatDoctor(report)
  for (const row of resolveAll({})) assert.ok(text.includes(row.address), row.address)
  assert.match(text, /@scout\s+hive/)
  assert.match(text, /@planner\s+unavailable/)
})

test("the core packages never import a host program", () => {
  for (const dir of ["../src", "../../delegate/src", "../../session/src", "../../control/src"]) {
    const base = new URL(`${dir}/`, import.meta.url)
    for (const name of fs.readdirSync(base)) {
      const source = fs.readFileSync(new URL(name, base), "utf8")
      assert.doesNotMatch(source, /from\s+["'](@opencode|opencode|node:child_process|node:http)/, name)
    }
  }
})
