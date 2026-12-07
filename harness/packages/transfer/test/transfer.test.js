import assert from "node:assert/strict"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { test } from "node:test"
import { bundleStore, claudeProjectDir, conversation, detectTool, fromTrajectory, HISTORY_NOTE, leftoverSecrets, makeBundle, readClaudeCode, readCodex, readGhost, toClaudeCode, toCodex, toGhostText } from "../src/index.js"
import { transfer } from "../src/cli.js"
import { createEventLog, jsonlSink } from "../../session/src/index.js"
import { codexFixture, GH_TOKEN, OPENAI_KEY } from "./fixtures.js"

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), "transfer-"))
import { jsonl } from "./fixtures.js"

function claudeFixture(dir) {
  const base = { sessionId: "6f0c0000-0000-4000-8000-000000000002", cwd: "/work/site", version: "2.1.0", isSidechain: false, userType: "external" }
  return jsonl(path.join(dir, "6f0c0000-0000-4000-8000-000000000002.jsonl"), [
    { ...base, type: "user", uuid: "u1", parentUuid: null, timestamp: "2026-12-06T17:00:00Z", message: { role: "user", content: "Fix the footer link." } },
    { ...base, type: "assistant", uuid: "a1", parentUuid: "u1", message: { role: "assistant", model: "claude-opus-5-5", content: [{ type: "thinking", thinking: "private chain of thought" }, { type: "tool_use", id: "tu1", name: "Edit", input: { file_path: "/work/site/footer.html", old_string: "a", new_string: "b" } }] } },
    { ...base, type: "user", uuid: "u2", parentUuid: "a1", message: { role: "user", content: [{ type: "tool_result", tool_use_id: "tu1", content: "ok" }] } },
    { ...base, type: "assistant", uuid: "a2", parentUuid: "u2", message: { role: "assistant", content: [{ type: "text", text: "Fixed the link." }] } },
    { ...base, type: "assistant", isSidechain: true, uuid: "s1", parentUuid: "a2", message: { role: "assistant", content: [{ type: "text", text: "SIDECHAIN" }] } },
  ])
}

test("Codex: history, tool calls and results read; its instructions, context and encrypted reasoning are not", () => {
  const dir = tmp()
  const file = codexFixture(dir)
  assert.equal(detectTool(file), "codex")
  const h = readCodex(file)
  assert.deepEqual([h.source.tool, h.source.id, h.source.cwd, h.source.model], ["codex", "0193f0a0-0000-7000-8000-000000000001", "/work/app", "gpt-6.2-sol"])
  assert.deepEqual(h.turns.map((t) => t.role), ["user", "assistant", "assistant"])
  assert.deepEqual(h.turns[1].tools.map((t) => [t.name, t.output]), [["apply_patch", "Done"], ["shell", "https://github.com/acme/app/pull/42"]])
  const raw = JSON.stringify(h)
  assert.ok(!raw.includes("You are Codex") && !raw.includes("secret-reasoning") && !raw.includes("environment_context"))
})

test("Claude Code: the main thread only, with no thinking", () => {
  const file = claudeFixture(tmp())
  assert.equal(detectTool(file), "claude-code")
  const h = readClaudeCode(file)
  assert.deepEqual(h.turns.map((t) => [t.role, t.text]), [["user", "Fix the footer link."], ["assistant", ""], ["assistant", "Fixed the link."]])
  assert.equal(h.turns[1].tools[0].output, "ok")
  assert.ok(!JSON.stringify(h).includes("chain of thought") && !JSON.stringify(h).includes("SIDECHAIN"))
})

test("the bundle is scrubbed, has a brief and no permissions, and round-trips through ATIF", () => {
  const bundle = makeBundle(readCodex(codexFixture(tmp())), { company: "acme" })
  const raw = JSON.stringify(bundle)
  assert.ok(!raw.includes(OPENAI_KEY) && !raw.includes(GH_TOKEN), "no secret in the bundle")
  assert.deepEqual(leftoverSecrets(bundle), [])
  assert.deepEqual(bundle.permissions, [])
  assert.equal(bundle.trajectory.schema_version, "ATIF-v1.8")
  assert.match(bundle.brief.goal, /^Add a health check/)
  assert.deepEqual(bundle.brief.files, ["src/health.js"])
  assert.deepEqual(bundle.brief.prs, ["https://github.com/acme/app/pull/42"])
  assert.equal(bundle.brief.decisions.length, 1)
  assert.match(bundle.brief.next, /wire the check into the deploy probe/)
  assert.ok(bundle.brief.text.includes(HISTORY_NOTE))
  assert.equal(fromTrajectory(bundle.trajectory).turns.length, 3)
  assert.throws(() => makeBundle({ source: { tool: "codex" }, turns: [] }, {}), /one company/)
})

test("into Claude Code: a session file it resumes, the brief first, turns alternating, linked by parent", () => {
  const bundle = makeBundle(readCodex(codexFixture(tmp())), { company: "acme" })
  const configDir = tmp()
  const out = toClaudeCode(bundle, { cwd: "/work/app", configDir })
  assert.equal(path.dirname(out.file), path.join(configDir, "projects", "-work-app"))
  assert.equal(claudeProjectDir("/home/me/github.com/x"), "-home-me-github-com-x")
  const records = fs.readFileSync(out.file, "utf8").trim().split("\n").map((l) => JSON.parse(l))
  assert.ok(records[0].message.content.startsWith("Brief for a session moved from Codex"))
  assert.deepEqual(records.map((r) => r.type), ["user", "assistant"])
  assert.ok(records.every((r, i) => r.sessionId === out.session && r.parentUuid === (records[i - 1]?.uuid ?? null)))
  assert.equal((fs.statSync(out.file).mode & 0o777).toString(8), "600")
  assert.ok(!fs.readFileSync(out.file, "utf8").includes(OPENAI_KEY))
})

test("into Codex: a rollout it resumes, and ghost's own text with the history fenced as data", () => {
  const bundle = makeBundle(readClaudeCode(claudeFixture(tmp())), { company: "acme" })
  const codexHome = tmp()
  const out = toCodex(bundle, { cwd: "/work/site", codexHome, now: new Date("2026-12-06T19:00:00Z") })
  assert.match(out.file, /sessions\/2026\/12\/06\/rollout-2026-12-06T19-00-00-[0-9a-f-]{36}\.jsonl$/)
  const records = fs.readFileSync(out.file, "utf8").trim().split("\n").map((l) => JSON.parse(l))
  assert.equal(records[0].type, "session_meta")
  assert.equal(records[0].payload.id, out.session)
  assert.deepEqual(records.slice(1).map((r) => [r.payload.role, r.payload.content[0].type]), [["user", "input_text"], ["assistant", "output_text"]])
  const text = toGhostText(bundle)
  const tag = text.match(/<(imported-history-[0-9a-f]{8})>/)[1]
  assert.ok(text.includes(`</${tag}>`) && text.indexOf(HISTORY_NOTE) < text.indexOf(`<${tag}>`))
  assert.match(text, /Assistant: \[Edit\]/)
  assert.ok(text.trim().endsWith("then wait for me before changing anything."))
  assert.ok(conversation(bundle)[0].text.startsWith(bundle.brief.text))
  assert.match(text, /Person: Fix the footer link\./)
})

test("a masked value followed by a new line is not flagged again; an unmasked one is", () => {
  const bundle = makeBundle({ source: { tool: "codex" }, turns: [{ role: "assistant", text: "", at: null, tools: [{ call: "c1", name: "exec", input: "tools.exec({cmd, max_output_tokens: 400000\n})", output: null, ok: null }] }] }, { company: "acme" })
  assert.match(bundle.trajectory.steps[0].tool_calls[0].arguments.input, /max_output_tokens: \[secret\]\n/)
  assert.deepEqual(leftoverSecrets(bundle), [])
  bundle.brief.goal = `use ${OPENAI_KEY}`
  assert.deepEqual(leftoverSecrets(bundle), ["a secret-shaped value is still in brief.goal"])
})

test("each company's bundles stay its own", () => {
  const store = bundleStore(tmp())
  const bundle = makeBundle(readCodex(codexFixture(tmp())), { company: "acme" })
  store.save(bundle)
  assert.equal(store.load("acme", bundle.id).id, bundle.id)
  assert.throws(() => store.load("other", bundle.id), /no bundle/)
  assert.throws(() => store.load("acme", "../acme/x"), /bad bundle id/)
  assert.deepEqual(store.list("other"), [])
})

test("ghost import and export: Codex into ghost (ASK mode), then ghost out to Claude Code", async () => {
  const stateHome = tmp()
  const lines = []
  const started = []
  const env = { stateHome, cwd: "/work/app", company: undefined, log: (l) => lines.push(l), error: (l) => lines.push(l), startSession: async (p) => (started.push(p), { session: "ses_1" }) }
  assert.equal(await transfer("import", [codexFixture(tmp())], env), 2)
  assert.match(lines.at(-1), /name the company/)
  assert.equal(await transfer("import", [codexFixture(tmp()), "--company", "acme"], env), 0)
  assert.equal(started[0].mode, "ask")
  assert.ok(started[0].text.includes("Brief for a session moved from Codex") && !started[0].text.includes(OPENAI_KEY))

  // The continued session, as ghost's event log has it, goes out to Claude Code.
  const events = path.join(stateHome, "ghost-shift", "sessions")
  const log = createEventLog({ sinks: [jsonlSink(events)] })
  await log.emit("ses_1", "session.started", { job: "lead", model: "hive", folder: "/work/app", engine: { name: "opencode", version: "2.4.5" } })
  await log.emit("ses_1", "message.user", { text: started[0].text })
  await log.emit("ses_1", "message.assistant", { text: "The health check is in PR 42; wiring the probe is next." })
  const configDir = tmp()
  process.env.CLAUDE_CONFIG_DIR = configDir
  try {
    assert.equal(await transfer("export", ["ses_1", "--company", "acme", "--to", "claude-code", "--folder", "/work/app"], env), 0)
  } finally {
    delete process.env.CLAUDE_CONFIG_DIR
  }
  const [file] = fs.readdirSync(path.join(configDir, "projects", "-work-app"))
  const body = fs.readFileSync(path.join(configDir, "projects", "-work-app", file), "utf8")
  assert.ok(body.includes("Brief for a session moved from ghost") && body.includes("wiring the probe is next"))
  assert.ok(lines.some((l) => /resume with: cd \/work\/app && claude --resume [0-9a-f-]{36}/.test(l)))
  assert.equal(fs.readdirSync(path.join(stateHome, "ghost-shift", "bundles", "acme")).length, 2)
  assert.deepEqual(readGhost(events, "ses_1").turns.map((t) => t.role), ["user", "assistant"])
})
