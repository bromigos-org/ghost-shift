import assert from "node:assert/strict"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { test } from "node:test"
import { createEventLog, EVENT_SCHEMA, jsonlSink, memorySink, readEvents, readJsonl, redact, STEER_SCHEMA, toAtif, validateSteer } from "../src/index.js"

test("one ordered stream per session with stable ids, plain JSON", async () => {
  const memory = memorySink()
  const log = createEventLog({ sinks: [memory], now: () => "2026-12-06T00:00:00.000Z" })
  await log.emit("ses_a", "run.started")
  await log.emit("ses_b", "run.started")
  const delegated = await log.emit("ses_a", "job.delegated", { child: "ses_c", job: "scout", model: "hive" })
  assert.equal(delegated.id, "ses_a/2")
  assert.deepEqual(memory.events.map((e) => e.id), ["ses_a/1", "ses_b/1", "ses_a/2"])
  assert.deepEqual(JSON.parse(JSON.stringify(delegated)), delegated)
  await assert.rejects(log.emit("ses_a", "made.up"), /unknown session event type/)
})

test("a failing sink never stops the others", async () => {
  const memory = memorySink()
  const failures = []
  const log = createEventLog({ sinks: [{ write: () => { throw new Error("offline") } }, memory], onSinkError: (e) => failures.push(e.message) })
  await log.emit("s", "note", { text: "hi" })
  assert.equal(memory.events.length, 1)
  assert.deepEqual(failures, ["offline"])
})

test("the JSON Lines sink writes one file per session", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "events-"))
  const log = createEventLog({ sinks: [jsonlSink(dir)] })
  await log.emit("ses/1", "run.started")
  await log.emit("ses/1", "run.ended", { outcome: "succeeded" })
  const events = readJsonl(path.join(dir, "ses_1.jsonl"))
  assert.deepEqual(events.map((e) => e.type), ["run.started", "run.ended"])
  fs.rmSync(dir, { recursive: true, force: true })
})

test("steer messages are checked", () => {
  assert.deepEqual(validateSteer({ schema: STEER_SCHEMA, id: "st_1", session: "s", kind: "message", text: "use the other file" }), [])
  assert.deepEqual(validateSteer({ schema: STEER_SCHEMA, id: "st_2", session: "s", kind: "stop" }), [])
  assert.match(validateSteer({ schema: STEER_SCHEMA, id: "st_3", session: "s", kind: "message" }).join(), /has text/)
  assert.match(validateSteer({ id: "x", session: "s", kind: "fly" }).join(), /schema.*kind/s)
})

test("v1 envelope: actor, gapless seq that carries on after a restart, reads after a seq", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "events-"))
  const first = createEventLog({ sinks: [jsonlSink(dir)] })
  await Promise.all([first.emit("ses_a", "run.started", {}, { actor: "engine" }), first.emit("ses_a", "message.user", { text: "hi" }, { actor: "remote" })])
  const restarted = createEventLog({ sinks: [jsonlSink(dir)] })
  const third = await restarted.emit("ses_a", "state.changed", { state: "working" })
  assert.equal(third.id, "ses_a/3")
  assert.equal(third.schema, EVENT_SCHEMA)
  assert.equal(third.actor, "ghost")
  const page = readEvents(dir, "ses_a", { after: 1 })
  assert.deepEqual(page.events.map((e) => [e.seq, e.actor]), [[2, "remote"], [3, "ghost"]])
  assert.equal(page.last_seq, 3)
  assert.equal(readEvents(dir, "ses_none").found, false)
  await assert.rejects(first.emit("ses_a", "note", {}, { actor: "someone" }), /unknown actor/)
  fs.rmSync(dir, { recursive: true, force: true })
})

test("text is cut and secrets are masked", () => {
  const key = ["sk", "proj", "a".repeat(30)].join("-")
  const out = redact(`token=${"b".repeat(20)} and ${key} and https://bob:hunter22@example.com/x`)
  assert.doesNotMatch(out, /bbbbbbbbbb|aaaaaaaaaa|hunter22/)
  assert.match(out, /token=\[secret\]/)
  assert.match(out, /https:\/\/\[secret\]@example\.com/)
  assert.match(redact("x".repeat(50), 10), /^x{10}… \[40 more characters cut\]$/)
  assert.equal(redact("plain words stay"), "plain words stay")
})

test("ATIF export folds events into steps and keeps their ids", () => {
  const at = "2026-12-06T00:00:00.000Z"
  const ev = (seq, type, data, actor = "engine") => ({ schema: EVENT_SCHEMA, id: `s/${seq}`, session: "s", seq, at, type, actor, data })
  const atif = toAtif([
    ev(1, "session.started", { job: "builder", model: "gpt-6.2-sol" }),
    ev(2, "message.user", { text: "fix it" }, "person"),
    ev(3, "message.assistant", { text: "on it" }, "agent"),
    ev(4, "tool.started", { call: "c1", tool: "shell", summary: "npm test" }, "agent"),
    ev(5, "permission.asked", { request_id: "per_1" }),
    ev(6, "tool.finished", { call: "c1", tool: "shell", ok: true, summary: "pass" }),
  ])
  assert.equal(atif.schema_version, "ATIF-v1.8")
  assert.equal(atif.session_id, "s")
  assert.deepEqual(atif.steps.map((step) => [step.step_id, step.source]), [[1, "system"], [2, "user"], [3, "agent"], [4, "system"]])
  const agent = atif.steps[2]
  assert.deepEqual(agent.tool_calls, [{ tool_call_id: "c1", function_name: "shell", arguments: { summary: "npm test" } }])
  assert.deepEqual(agent.observation.results, [{ source_call_id: "c1", content: "pass" }])
  assert.deepEqual(agent.extra.events, ["s/3", "s/4", "s/6"])
})
