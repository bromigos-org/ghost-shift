import assert from "node:assert/strict"
import fs from "node:fs"
import { test } from "node:test"
import {
  agentId, chainFor, doctorModels, familyOf, formatDoctor, fromAgentId, JOB_IDS, JOBS, parseMentions,
  parseRung, resolve, resolveAll, ROLES, served, systemPrompt, validateRegistry,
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
  const bad = [{ id: "x", name: "X", character: null, chain: ["chatgpt-main", "local"], strict: true, policy: "lead" }]
  const problems = validateRegistry(bad)
  assert.ok(problems.some((p) => p.includes("strict chain ends on a lab model")))
  assert.ok(problems.some((p) => p.includes("only the Lead may delegate")))
})

test("first rungs follow the local-first table", () => {
  assert.equal(chainFor("scout")[0], "local")
  assert.equal(chainFor("builder", { lane: "quick" })[0], "local-coder")
  assert.equal(chainFor("builder", { lane: "deep" }).some((r) => r === "local" || r === "local-coder"), false)
  assert.equal(chainFor("lead")[0], "chatgpt-main")
  assert.deepEqual(chainFor("reviewer", { writerFamily: "gpt" })[0], "CC:opus-5.5")
  assert.throws(() => chainFor("scout", { lane: "deep" }), /no lanes/)
})

test("families", () => {
  assert.equal(familyOf("CC:opus-5.5"), "claude")
  assert.equal(familyOf("copilot-claude-main"), "claude")
  assert.equal(familyOf("chatgpt-main"), "gpt")
  assert.equal(familyOf("copilot-gemini"), "gemini")
  assert.equal(familyOf("local"), "open")
  assert.equal(familyOf("local-coder"), "open")
})

test("resolve skips what the host cannot run and stops strict jobs at the end", () => {
  const noClaude = resolve("planner", { available: new Set(["chatgpt-main"]) })
  assert.equal(noClaude.unavailable, true)
  assert.equal(noClaude.skipped.length, 3)
  const viaCopilot = resolve("planner", { available: new Set(["copilot-claude-deep"]) })
  assert.equal(viaCopilot.model, "copilot-claude-deep")
  const withEngine = resolve("planner", { engines: new Set(["claude-code"]) })
  assert.deepEqual([withEngine.engine, withEngine.model], ["claude-code", "opus-5.5"])
  const scoutDown = resolve("scout", { available: new Set(["chatgpt-small"]) })
  assert.equal(scoutDown.model, "chatgpt-small")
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
  const report = doctorModels({ gateway: { checked: true, models: ["local", "chatgpt-main", "chatgpt-small"] } })
  assert.equal(report.rows.length, 23)
  const text = formatDoctor(report)
  for (const row of resolveAll({})) assert.ok(text.includes(row.address), row.address)
  assert.match(text, /@scout\s+local/)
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

test("the models map puts your own model ids on the roles, plain Ollama ids included", () => {
  const models = { local: "hive:latest", "chatgpt-main": "gpt-6.2-sol" }
  const scout = resolve("scout", { available: new Set(["hive:latest"]), models })
  assert.equal(scout.model, "hive:latest")
  assert.equal(scout.rung, "local")
  assert.equal(scout.family, "open")
  // The Lead skips the ChatGPT roles the gateway does not serve and lands on your own model.
  const lead = resolve("lead", { available: new Set(["hive:latest"]), models })
  assert.equal(lead.model, "hive:latest")
  assert.deepEqual(lead.skipped.map((s) => s.rung), ["chatgpt-main", "chatgpt-previous"])
  // And takes the mapped frontier id when it is served.
  assert.equal(resolve("lead", { available: new Set(["gpt-6.2-sol", "hive:latest"]), models }).model, "gpt-6.2-sol")
})

test("a name without a tag counts as served when Ollama lists its :latest", () => {
  assert.equal(served("hive", new Set(["hive:latest"])), true)
  assert.equal(served("hive", new Set(["hive:8b"])), false)
  assert.equal(served("qwen3:8b", new Set(["qwen3:8b:latest"])), false)
  assert.equal(served("anything", null), true)
  assert.equal(resolve("scout", { available: new Set(["hive:latest"]), models: { local: "hive" } }).model, "hive")
})

test("with no map a role is asked for by its own name", () => {
  assert.equal(resolve("scout", { available: new Set(["local"]) }).model, "local")
  assert.equal(parseRung("local", { local: "  " }).model, "local")
})

test("every gateway rung in the registry is a role name, never a model or route of anyone's own", () => {
  for (const entry of JOBS) {
    const chains = [entry.chain, ...Object.values(entry.lanes ?? {}), ...Object.values(entry.byWriterFamily ?? {})]
    for (const rung of chains.flat()) if (!rung.startsWith("CC:")) assert.ok(ROLES.includes(rung), `${entry.id}: ${rung}`)
  }
  assert.deepEqual(validateRegistry([{ ...JOBS[0], chain: ["hive"] }]), [`${JOBS[0].id}: hive is not a role name`])
})
