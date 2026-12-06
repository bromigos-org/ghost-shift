import assert from "node:assert/strict"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { test } from "node:test"
import { createEventLog, jsonlSink, memorySink, readJsonl, STEER_SCHEMA, validateSteer } from "../src/index.js"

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
