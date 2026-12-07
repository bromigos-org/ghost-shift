import assert from "node:assert/strict"
import { test } from "node:test"
import { createEventLog, memorySink } from "../../../packages/session/src/index.js"
import { createOpenCodeEngine } from "../lib/engine.js"
import { askRules, hardDenyAskRules, isHardDeny, permissionRules } from "../lib/permissions.js"
import { checkKind, createTranslator } from "../lib/translate.js"

const S = "ses_1"
const FAKE_KEY = ["sk", "abcdefghijklmnopqrstuvwx"].join("-")
const opencodeEvents = [
  { type: "session.created", data: { sessionID: S, agent: "builder", model: { id: "chatgpt-main", providerID: "lab" }, location: { directory: "/w" }, title: "fix", permissions: [] } },
  { type: "session.inbox.enqueued", data: { sessionID: S, item: { type: "user", payload: { text: "add a file" } } } },
  { type: "session.execution.started", data: { sessionID: S } },
  { type: "session.reasoning.ended", data: { sessionID: S, text: "private thinking" } },
  { type: "session.tool.input.started", data: { sessionID: S, id: "call_1", name: "write" } },
  { type: "session.tool.called", data: { sessionID: S, id: "call_1", input: { path: "a.txt", content: "a" } } },
  { type: "permission.asked", data: { id: "per_1", sessionID: S, action: "edit", resources: ["a.txt"], save: ["*"], source: { type: "tool", messageID: "m", id: "call_1" } } },
  { type: "permission.replied", data: { sessionID: S, requestID: "per_1", reply: "once" } },
  { type: "session.tool.success", data: { sessionID: S, id: "call_1", content: [{ type: "text", text: "Created a.txt" }] } },
  { type: "session.tool.input.started", data: { sessionID: S, id: "call_2", name: "shell" } },
  { type: "session.tool.called", data: { sessionID: S, id: "call_2", input: { command: "npm test" } } },
  { type: "session.tool.success", data: { sessionID: S, id: "call_2", content: [{ type: "text", text: "1 failing" }], metadata: { exit: 1 } } },
  { type: "form.created", data: { form: { id: "frm_1", sessionID: S, title: "Questions", metadata: { kind: "question" }, fields: [{ key: "q0", title: "Colour", description: "Which?", options: [{ value: "red", label: "Red" }], custom: true }] } } },
  { type: "form.replied", data: { id: "frm_1", sessionID: S, answer: { q0: "red" } } },
  { type: "session.text.ended", data: { sessionID: S, assistantMessageID: "m2", text: `Done. key ${FAKE_KEY}` } },
  { type: "session.execution.succeeded", data: { sessionID: S } },
]

test("OpenCode's events become the v1 stream: messages, tools, permission, question, diff, check, state", async () => {
  const memory = memorySink()
  const log = createEventLog({ sinks: [memory] })
  const translator = createTranslator({ log, engine: () => ({ name: "opencode", pid: 1, socket: "/run/x.sock" }) })
  for (const event of opencodeEvents) await translator.handle(event)
  const seen = memory.events.map((e) => `${e.type}${e.data.state ? `:${e.data.state}` : ""}`)
  assert.deepEqual(seen, [
    "session.started",
    "message.user",
    "run.started",
    "state.changed:working",
    "tool.started",
    "permission.asked",
    "state.changed:blocked",
    "permission.answered",
    "state.changed:working",
    "tool.finished",
    "diff.changed",
    "tool.started",
    "tool.finished",
    "check.finished",
    "question.asked",
    "state.changed:blocked",
    "question.answered",
    "state.changed:working",
    "message.assistant",
    "run.ended",
    "state.changed:idle",
  ])
  const by = (type) => memory.events.find((e) => e.type === type)
  assert.deepEqual(memory.events.map((e) => e.seq), memory.events.map((_, i) => i + 1))
  assert.deepEqual(by("session.started").data.engine, { name: "opencode", pid: 1, socket: "/run/x.sock" })
  assert.equal(by("session.started").data.job, "builder")
  assert.equal(by("message.user").actor, "person")
  assert.equal(by("permission.asked").data.request_id, "per_1")
  assert.equal(by("permission.asked").data.tool, "write")
  assert.deepEqual(by("permission.asked").data.options.map((o) => o.id), ["once", "always", "deny"])
  assert.deepEqual(by("diff.changed").data.files, ["a.txt"])
  assert.deepEqual([by("check.finished").data.kind, by("check.finished").data.ok, by("check.finished").data.exit_code], ["test", false, 1])
  assert.deepEqual(by("question.asked").data.questions[0], { key: "q0", header: "Colour", question: "Which?", options: ["Red"], multiple: false, custom: true })
  assert.doesNotMatch(JSON.stringify(memory.events), /private thinking|abcdefghijklmnop/, "no thinking, no secrets")
  assert.equal(translator.permissions.size, 0)
})

test("checks are recognised by their command", () => {
  assert.equal(checkKind("cd harness && npm test"), "test")
  assert.equal(checkKind("python3 -m pytest -q"), "test")
  assert.equal(checkKind("cargo build --release"), "build")
  assert.equal(checkKind("ruff check ."), "lint")
  assert.equal(checkKind("ls -la"), null)
})

test("ASK mode asks for every edit and command and never turns a deny into a question", () => {
  const last = (rules, action, resource) => rules.filter((r) => r.action === action && (r.resource === resource || r.resource === "*")).at(-1)?.effect
  const builder = [...permissionRules("worktree"), ...askRules(permissionRules("worktree"))]
  assert.equal(last(builder, "edit", "src/a.js"), "ask")
  assert.equal(last(builder, "shell", "ls"), "ask")
  assert.equal(last(builder, "shell", "git push*"), "deny")
  const scout = [...permissionRules("readOnly"), ...askRules(permissionRules("readOnly"))]
  assert.equal(last(scout, "edit", "src/a.js"), "deny")
  assert.equal(last(scout, "shell", "rm -rf x"), "deny")
})

test("hard_denies ask makes push and merge ask, only for jobs that may run commands, and never always", () => {
  const last = (rules, action, resource) => rules.filter((r) => r.action === action && (r.resource === resource || r.resource === "*")).at(-1)?.effect
  const builder = [...permissionRules("worktree"), ...askRules(permissionRules("worktree")), ...hardDenyAskRules("worktree")]
  assert.equal(last(builder, "shell", "git push*"), "ask")
  assert.equal(last(builder, "shell", "gh pr merge*"), "ask")
  const auto = [...permissionRules("worktree"), ...hardDenyAskRules("worktree")]
  assert.equal(last(auto, "shell", "git push*"), "ask")
  assert.deepEqual(hardDenyAskRules("readOnly"), [])
  assert.deepEqual(hardDenyAskRules("lead"), [])
  assert.ok(isHardDeny("git push origin HEAD") && isHardDeny("  gh pr merge 12 --squash") && isHardDeny("git reset --hard HEAD~1"))
  assert.ok(!isHardDeny("git status") && !isHardDeny("npm test") && !isHardDeny(""))
  const translator = createTranslator({ log: createEventLog({ sinks: [memorySink()] }) })
  return translator.handle({ type: "permission.asked", data: { id: "per_h", sessionID: S, action: "shell", resources: ["git push origin HEAD"], metadata: { command: "git push origin HEAD" } } }).then(() => {
    const offered = translator.permissions.get("per_h").offered
    assert.equal(offered.hard_deny, true)
    assert.deepEqual(offered.options.map((o) => o.id), ["once", "deny"])
  })
})

function engineWith() {
  const calls = []
  const memory = memorySink()
  const log = createEventLog({ sinks: [memory] })
  const translator = createTranslator({ log })
  const ctx = {
    app: { version: "2.4.5" },
    location: { directory: "/w" },
    permission: { get: async ({ requestID }) => (translator.permissions.has(requestID) ? { id: requestID } : null), reply: async (input) => void calls.push(["reply", input]) },
    session: {
      get: async () => ({ location: { directory: "/w" } }),
      update: async (input) => void calls.push(["update", input]),
      create: async (input) => (calls.push(["create", input]), { id: "ses_new" }),
      prompt: async (input) => void calls.push(["prompt", input]),
      form: { reply: async (input) => void calls.push(["form", input]) },
    },
    vcs: { diff: async () => ({ data: [{ file: "a.txt", patch: "+a" }] }) },
  }
  const hub = { translator, provider: "lab", tool: "delegate", ctx: () => ctx, ctxFor: () => ctx, live: () => new Map([["builder", { model: "chatgpt-main" }]]), ownedElsewhere: async () => false, applySteer: async () => {} }
  return { engine: createOpenCodeEngine({ hub }), translator, calls, memory }
}

test("always = a session-only rule for the exact resource, then once; deny = reject", async () => {
  const { engine, translator, calls } = engineWith()
  await translator.handle({ type: "session.created", data: { sessionID: S, permissions: [{ action: "edit", resource: "*", effect: "ask" }] } })
  await translator.handle({ type: "permission.asked", data: { id: "per_1", sessionID: S, action: "edit", resources: ["a.txt"], save: ["*"] } })
  const offered = await engine.pendingPermission(S, "per_1")
  assert.ok(offered)
  assert.equal(await engine.pendingPermission("ses_other", "per_1"), null, "a request belongs to its session")
  const result = await engine.replyPermission({ session: S, request_id: "per_1", option: "always" })
  assert.deepEqual(result, { option: "always", reply: "once", saved: "this session only" })
  assert.deepEqual(calls[0], ["update", { sessionID: S, permissions: [{ action: "edit", resource: "*", effect: "ask" }, { action: "edit", resource: "a.txt", effect: "allow" }] }])
  assert.deepEqual(calls[1], ["reply", { sessionID: S, requestID: "per_1", decision: "once" }])

  await translator.handle({ type: "permission.replied", data: { sessionID: S, requestID: "per_1", reply: "once" } })
  await translator.handle({ type: "permission.asked", data: { id: "per_2", sessionID: S, action: "shell", resources: ["rm -rf build"] } })
  await engine.replyPermission({ session: S, request_id: "per_2", option: "deny", message: "not that" })
  assert.deepEqual(calls.at(-1), ["reply", { sessionID: S, requestID: "per_2", decision: "reject", message: "not that" }])
  assert.ok(!calls.some((c) => c[1].decision === "always"), "ghost never sends OpenCode's project-wide always")
})

test("a remotely started session runs the job's agent in ASK mode, and its first message is marked remote", async () => {
  const { engine, translator, calls, memory } = engineWith()
  const started = await engine.startSession({ folder: "/w", job: "builder", jobName: "Builder", mode: "ask", text: "add a test" })
  assert.equal(started.session, "ses_new")
  const create = calls.find((c) => c[0] === "create")[1]
  assert.deepEqual([create.agent, create.model, create.location], ["builder", { providerID: "lab", id: "chatgpt-main" }, { directory: "/w" }])
  assert.equal(create.permissions[0].effect, "ask")
  assert.equal(create.metadata.ghostShift.startedBy, "remote")
  await translator.handle({ type: "session.inbox.enqueued", data: { sessionID: "ses_new", item: { type: "user", payload: { text: "add a test" } } } })
  assert.equal(memory.events.find((e) => e.type === "message.user").actor, "remote")
  assert.deepEqual((await engine.diff("ses_new")).diff, [{ file: "a.txt", patch: "+a" }])
})
