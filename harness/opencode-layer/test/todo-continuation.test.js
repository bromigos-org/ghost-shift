import assert from "node:assert/strict"
import { test } from "node:test"
import plugin from "../server.js"
import { fakeHost, tempDir } from "./fake-host.js"

const todos = (...items) => ({ todos: items.map(([content, status]) => ({ content, status })) })
const todowrite = (input) => ({ output: input, content: "summary", metadata: { todos: input.todos } })

async function setup(options) {
  const host = fakeHost({ directory: tempDir(), options })
  await plugin.setup(host.ctx)
  return host
}

test("injects a continue message naming the open todos", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["write parser", "completed"], ["add tests", "in_progress"], ["update docs", "pending"]), todowrite)
  assert.equal(await host.idle(), true)
  const [message] = host.synthetic
  assert.equal(message.sessionID, "ses_1")
  assert.match(message.text, /^continue: these todos are still open:/)
  assert.match(message.text, /- \[in progress\] add tests/)
  assert.match(message.text, /- \[pending\] update docs/)
  assert.doesNotMatch(message.text, /write parser/)
})

test("nothing when every todo is done or cancelled, or there is no list", async () => {
  const host = await setup()
  assert.equal(await host.idle(), false)
  await host.call("todowrite", todos(["a", "completed"], ["b", "cancelled"]), todowrite)
  assert.equal(await host.idle(), false)
})

test("stops after 3 idles in a row with no tool call and no todo change", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["a", "pending"]), todowrite)
  let turns = 0
  // The model only ever answers in text: no progress after the first idle.
  while (await host.idle()) turns++
  assert.equal(turns, 3)
  assert.equal(host.synthetic.length, 3)
  assert.equal(await host.idle(), false, "stays stopped")
})

test("stops after 5 injections in total even while the model keeps making calls", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["a", "pending"]), todowrite)
  let turns = 0
  while (await host.idle()) {
    turns++
    await host.call("read", { path: "x" }, () => ({ content: "x" }))
    if (turns > 20) break
  }
  assert.equal(host.synthetic.length, 5)
})

test("limits are options", async () => {
  const host = await setup({ todoContinuation: { maxInjections: 2 } })
  await host.call("todowrite", todos(["a", "pending"]), todowrite)
  while (await host.idle()) await host.call("read", { path: "x" }, () => ({ content: "x" }))
  assert.equal(host.synthetic.length, 2)
})

test("waits while the session's own background work is still running", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["a", "pending"]), todowrite)
  const background = [{ kind: "shell", sessionID: "ses_1", shellID: "sh_1", command: "make test" }]
  assert.equal(await host.idle({ background }), false)
  assert.equal(await host.idle(), true)
})

test("todo progress resets the no-progress count", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["a", "pending"], ["b", "pending"]), todowrite)
  assert.equal(await host.idle(), true)
  assert.equal(await host.idle(), true)
  await host.call("todowrite", todos(["a", "completed"], ["b", "pending"]), todowrite)
  assert.equal(await host.idle(), true)
  assert.equal(await host.idle(), true)
  assert.equal(await host.idle(), true)
  assert.equal(await host.idle(), false)
  assert.equal(host.synthetic.length, 5)
})

test("sessions are tracked separately", async () => {
  const host = await setup()
  await host.call("todowrite", todos(["a", "pending"]), todowrite, { sessionID: "ses_A" })
  assert.equal(await host.idle({ sessionID: "ses_B" }), false)
  assert.equal(await host.idle({ sessionID: "ses_A" }), true)
})

test("switched off", async () => {
  const host = await setup({ todoContinuation: false })
  await host.call("todowrite", todos(["a", "pending"]), todowrite)
  assert.equal(await host.idle(), false)
})

test("the stop is said once in the run's output", async () => {
  const { createLayer } = await import("../lib/layer.js")
  const notices = []
  const sent = []
  const layer = createLayer({ root: tempDir(), synthetic: async (input) => sent.push(input), notice: (text) => notices.push(text) })
  const input = todos(["a", "pending"])
  await layer.toolAfter({ tool: "todowrite", sessionID: "s", id: "c1", status: "completed", input, result: todowrite(input) })
  for (let i = 0; i < 6; i++) await layer.idle({ sessionID: "s", background: [] })
  assert.equal(sent.length, 3)
  assert.equal(notices.length, 1)
  assert.match(notices[0], /stopped reminding about 1 open todo \(3 idles in a row with nothing done\)/)
})
