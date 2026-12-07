import assert from "node:assert/strict"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { test } from "node:test"
import { createEventLog, jsonlSink } from "../../session/src/index.js"
import {
  categorize,
  checkPermissionAnswer,
  checkQuestionAnswer,
  connect,
  controlPaths,
  createControl,
  describePermission,
  makeForwarder,
  request,
  startControlServer,
} from "../src/index.js"

// Unix socket paths are short (108 bytes), so the runtime folder lives directly under a short temp root.
const shortTmp = () => fs.mkdtempSync(path.join(os.tmpdir().length < 40 ? os.tmpdir() : "/tmp", "gs-"))

test("permission requests: categories, options, and DENY says what it also does", () => {
  assert.equal(categorize({ action: "shell", detail: "vault kv get secret/x" }), "secret")
  assert.equal(categorize({ action: "edit", resources: [".env"] }), "secret")
  assert.equal(categorize({ action: "shell", detail: "gh pr comment 4 --body hi" }), "send_as_person")
  assert.equal(categorize({ action: "shell", detail: "curl https://api.stripe.com/v1/refunds" }), "money")
  assert.equal(categorize({ action: "edit", resources: ["src/app.js"] }), "normal")

  const normal = describePermission({ id: "per_1", tool: "write", action: "edit", resources: ["src/app.js"] })
  assert.deepEqual(normal.options.map((o) => [o.id, o.widens]), [["once", false], ["always", true], ["deny", false]])
  assert.match(normal.options.at(-1).label, /also denies the session's other waiting requests/)
  assert.equal(normal.summary, "Wants to edit src/app.js")

  const reserved = describePermission({ id: "per_2", tool: "shell", action: "shell", resources: ["cat ~/.ssh/id_ed25519"], command: "cat ~/.ssh/id_ed25519" })
  assert.equal(reserved.category, "secret")
  assert.deepEqual(reserved.options.map((o) => o.id), ["once", "deny"], "no always for reserved categories")
  const pattern = describePermission({ id: "per_3", action: "edit", resources: ["src/*"] })
  assert.deepEqual(pattern.options.map((o) => o.id), ["once", "deny"], "no always for a resource that is a pattern")

  assert.deepEqual(checkPermissionAnswer(normal, "always"), [])
  assert.match(checkPermissionAnswer(reserved, "always").join(), /one ghost offered/)
  assert.match(checkPermissionAnswer(null, "once").join(), /not waiting/)
})

test("question answers must pick what was offered unless free text is allowed", () => {
  const offered = { questions: [{ key: "q0", options: ["Red", "Blue"], multiple: false, custom: false }, { key: "q1", options: ["A"], multiple: true, custom: true }] }
  assert.deepEqual(checkQuestionAnswer(offered, { q0: "Blue", q1: ["A", "my own"] }), [])
  assert.match(checkQuestionAnswer(offered, { q0: "Green" }).join(), /pick from Red, Blue/)
  assert.match(checkQuestionAnswer(offered, { q0: ["Red", "Blue"] }).join(), /pick one/)
  assert.match(checkQuestionAnswer(offered, { q9: "x" }).join(), /no question q9/)
})

function fakeEngine(eventsDir, log) {
  const acts = []
  const offered = describePermission({ id: "per_1", tool: "write", action: "edit", resources: ["a.txt"] })
  let pending = true
  return {
    acts,
    info: () => ({ name: "fake", version: "1" }),
    owns: async (session) => session === "ses_mine",
    startSession: async (spec) => (acts.push(["start", spec]), { session: "ses_new" }),
    steer: async (steer) => void acts.push(["steer", steer]),
    pendingPermission: async (session, id) => (pending && session === "ses_mine" && id === "per_1" ? offered : null),
    replyPermission: async (answer) => {
      pending = false
      acts.push(["permission", answer.option])
      await log.emit("ses_mine", "permission.answered", { request_id: answer.request_id, option: answer.option }, { actor: "remote" })
      return { option: answer.option }
    },
    pendingQuestion: async () => null,
    diff: async (session) => ({ session, diff: [] }),
    attachInfo: async (session) => ({ session, pid: 1 }),
  }
}

test("the control socket: private, typed requests, events after a seq, follow, and answers checked", async () => {
  const runtime = shortTmp()
  const eventsDir = path.join(runtime, "events")
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const log = createEventLog({ sinks: [jsonlSink(eventsDir)] })
  await log.emit("ses_mine", "session.started", { job: "builder", folder: runtime }, { actor: "engine" })
  await log.emit("ses_mine", "permission.asked", describePermission({ id: "per_1", tool: "write", action: "edit", resources: ["a.txt"] }), { actor: "engine" })
  const engine = fakeEngine(eventsDir, log)
  const server = await startControlServer({ paths, control: createControl({ engine, eventsDir, version: "t" }) })
  try {
    assert.equal(fs.statSync(paths.control).mode & 0o777, 0o600)
    assert.equal(fs.statSync(paths.dir).mode & 0o777, 0o700)
    assert.ok(server.isPrimary())

    const hello = await request(paths.control, "hello")
    assert.equal(hello.result.protocol, "ghost-shift.control/1")
    assert.equal(hello.result.schema, "ghost-shift.session-event/1")
    assert.equal(hello.result.account, null)

    const list = (await request(paths.control, "sessions.list")).result.sessions
    assert.equal(list[0].session, "ses_mine")
    assert.deepEqual(list[0].pending.permissions.map((p) => p.request_id), ["per_1"])
    assert.equal(list[0].state, "idle")

    const page = (await request(paths.control, "events.read", { session: "ses_mine", after: 1 })).result
    assert.deepEqual(page.events.map((e) => e.id), ["ses_mine/2"])
    assert.equal((await request(paths.control, "events.read", { session: "ses_x" })).error.code, "not_found")

    const client = await connect(paths.control)
    const seen = []
    client.onEvent((event) => seen.push(event.id))
    assert.equal((await client.call("events.follow", { session: "ses_mine", after: 1 })).ok, true)

    const bad = await request(paths.control, "permission.reply", { session: "ses_mine", request_id: "per_1", option: "always-for-everything" })
    assert.equal(bad.error.code, "not_offered")
    const unknown = await request(paths.control, "permission.reply", { session: "ses_mine", request_id: "per_9", option: "once" })
    assert.equal(unknown.error.code, "not_pending")
    const good = await request(paths.control, "permission.reply", { session: "ses_mine", request_id: "per_1", option: "always" })
    assert.equal(good.ok, true)
    const again = await request(paths.control, "permission.reply", { session: "ses_mine", request_id: "per_1", option: "once" })
    assert.equal(again.error.code, "not_pending", "a request is answered once")
    assert.deepEqual(engine.acts.filter((a) => a[0] === "permission"), [["permission", "always"]])

    for (let i = 0; i < 40 && !seen.includes("ses_mine/3"); i++) await new Promise((r) => setTimeout(r, 50))
    assert.deepEqual(seen, ["ses_mine/2", "ses_mine/3"], "follow sends what was missed, then new events")
    client.close()

    assert.equal((await request(paths.control, "steer", { session: "ses_mine", kind: "message", text: "use b.txt" })).ok, true)
    assert.equal(engine.acts.find((a) => a[0] === "steer")[1].from, "remote")
    assert.equal((await request(paths.control, "steer", { session: "ses_mine", kind: "fly" })).error.code, "bad_request")
    assert.equal((await request(paths.control, "steer", { session: "ses_other", kind: "stop" })).error.code, "not_found")

    assert.equal((await request(paths.control, "session.start", { folder: "relative", text: "x" })).error.code, "bad_request")
    assert.equal((await request(paths.control, "session.start", { folder: runtime, job: "wizard", text: "x" })).error.code, "bad_request")
    assert.equal((await request(paths.control, "session.start", { folder: runtime, job: "builder", text: "x", hard_denies: "allow" })).error.code, "bad_request")
    const started = await request(paths.control, "session.start", { folder: runtime, job: "builder", text: "add a test" })
    assert.equal(started.result.session, "ses_new")
    assert.equal(engine.acts.find((a) => a[0] === "start")[1].mode, "ask", "remote sessions start in ASK mode by default")
    assert.equal(engine.acts.find((a) => a[0] === "start")[1].hardDenies, "deny", "hard denies stay denied unless asked")
    assert.equal((await request(paths.control, "made.up")).error.code, "bad_request")
  } finally {
    await server.close()
  }
  assert.equal(fs.existsSync(paths.control), false)
  fs.rmSync(runtime, { recursive: true, force: true })
})

test("several ghost processes: one holds control.sock and forwards acts; the next takes over when it ends", async () => {
  const runtime = shortTmp()
  const eventsDir = path.join(runtime, "events")
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const log = createEventLog({ sinks: [jsonlSink(eventsDir)] })
  const theirs = { ...fakeEngine(eventsDir, log), owns: async (session) => session === "ses_theirs" }
  const mine = fakeEngine(eventsDir, log)
  const forwarders = {}
  const start = async (engine, pid) => {
    const server = await startControlServer({
      paths,
      pid,
      retryMs: 100,
      control: createControl({ engine, eventsDir, forward: (...args) => forwarders[pid](...args) }),
    })
    forwarders[pid] = makeForwarder({ eventsDir, enginesDir: paths.engines, ownSocket: server.engineSocket })
    return server
  }
  const first = await start(mine, 101)
  const second = await start(theirs, 102)
  try {
    assert.equal(first.isPrimary(), true)
    assert.equal(second.isPrimary(), false)
    await log.emit("ses_theirs", "session.started", { engine: { pid: 102, socket: second.engineSocket } }, { actor: "engine" })
    const steered = await request(paths.control, "steer", { session: "ses_theirs", kind: "stop" })
    assert.equal(steered.ok, true, JSON.stringify(steered))
    assert.equal(theirs.acts.filter((a) => a[0] === "steer").length, 1, "forwarded to the process that runs it")
    await first.close()
    for (let i = 0; i < 40 && !second.isPrimary(); i++) await new Promise((r) => setTimeout(r, 50))
    assert.equal(second.isPrimary(), true)
    assert.equal((await request(paths.control, "hello")).ok, true)
  } finally {
    await first.close()
    await second.close()
    fs.rmSync(runtime, { recursive: true, force: true })
  }
})
