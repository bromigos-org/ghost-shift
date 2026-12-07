// The contract rig: runs the harness's plugins inside a real, unmodified OpenCode 2 and checks they work.
//
//   node contract/run.mjs [pin|latest|dev|<version>] [--keep] [--output <file>]  (default: pin)
//
// For the chosen build it installs OpenCode into $XDG_CACHE_HOME/ghost-shift/hosts/, starts a scripted fake model, and starts
// `opencode serve` in a throwaway home and project, with the OpenCode adapter and opencode-layer loaded
// and the fake model as the only provider. Then it checks, through OpenCode's own HTTP API:
//   1. every ghost job is an agent with its live model, the Lead is primary and the rest are subagents;
//   2. "@scout ..." to the Lead reaches the model with the address note, the Lead calls `delegate`, a child
//      session runs as the Scout on its own model, and its answer comes back to the Lead;
//      and "@builder ..." the same way, with the Builder writing a file from its child session;
//   3. the layer's keep-going behaviour fires from the documented event stream: a run that stops with an
//      open todo gets a reminder and finishes it;
//   4. the control socket: it is private to the user; a session started over it runs in ASK mode; its
//      permission requests and question reach the event stream typed, with the options ghost offers; an
//      answer that picks anything else is refused; "always" adds a session-only rule (nothing is saved for
//      the project) and the next edit of that file does not ask; DENY rejects; a reader that asks for the
//      events after a seq gets exactly the rest, with gapless ids.
//   5. a Codex session imported over the control socket continues in ghost from its brief, and goes out
//      again as a Claude Code session file with the brief and the whole history and no secret.
//   6. the loop guard: a Builder repeating the same shell call is told to change approach, and does; a
//      Builder saying the tests pass without running them is told so, runs them, and the claim is confirmed;
//   7. when a plan runs out: for ChatGPT's, Anthropic's and Copilot's real 429 answers, the session's next
//      turn runs on the next model of its chain with no human step, the switch is a `model.switched` event
//      with its reason and reset time, and after the reset the session is back on its first model.
// Prints one line per check, writes $XDG_CACHE_HOME/ghost-shift/contract/<channel>.json, and exits 1 on any
// failure. With --output, a pass also appends `version=<version>` to that file (a step's GITHUB_OUTPUT).
// "It typechecks" is not the bar; a real server running a real session is.

import { spawn } from "node:child_process"
import crypto from "node:crypto"
import fs from "node:fs"
import net from "node:net"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { connect, controlPaths, request } from "../packages/control/src/index.js"
import { agentId, parseRung, resolve, resolveAll, ROLES } from "../packages/jobs/src/index.js"
import { LIMIT_SHAPES, startFakeModel } from "./fake-model.mjs"
import { leftoverSecrets, makeBundle, readCodex, readGhost, toClaudeCode, toGhostText } from "../packages/transfer/src/index.js"
import { codexFixture, OPENAI_KEY } from "../packages/transfer/test/fixtures.js"
import { CACHE, HARNESS, installHost } from "./host.mjs"

// The fake gateway serves Ollama-style ids ("chatgpt-main:latest"), and the plugin's `models` map says
// which plays each role, so every check below also proves the map reaches OpenCode's requests.
const MODEL_MAP = Object.fromEntries(ROLES.map((role) => [role, `${role}:latest`]))
const MODELS = [...new Set(resolveAll({ models: MODEL_MAP }).flatMap((row) => row.chain).filter((rung) => !rung.startsWith("CC:")).map((rung) => parseRung(rung, MODEL_MAP).model))]

const freePort = () =>
  new Promise((resolve, reject) => {
    const server = net.createServer()
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address()
      server.close(() => resolve(port))
    })
    server.on("error", reject)
  })

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function until(what, fn, { timeout = 60_000, every = 500 } = {}) {
  const end = Date.now() + timeout
  let last
  while (Date.now() < end) {
    try {
      const value = await fn()
      if (value) return value
    } catch (error) {
      last = error
    }
    await sleep(every)
  }
  throw new Error(`timed out waiting for ${what}${last ? ` (${last.message})` : ""}`)
}

export async function runContract(channel = "pin", { keep = false, log = console.log } = {}) {
  const host = installHost(channel)
  const results = []
  const check = (name, ok, detail = "") => {
    results.push({ name, ok: Boolean(ok), detail })
    log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` — ${detail}` : ""}`)
  }
  log(`OpenCode ${host.version} (${channel}): ${host.reported}`)

  const sandbox = fs.mkdtempSync(path.join(process.env.CONTRACT_TMP ?? os.tmpdir(), "harness-contract-"))
  const home = path.join(sandbox, "home")
  const project = path.join(sandbox, "project")
  fs.mkdirSync(home, { recursive: true })
  fs.mkdirSync(project, { recursive: true })
  fs.writeFileSync(path.join(project, "fixture.txt"), "contract fixture marker\n")
  fs.writeFileSync(path.join(project, "package.json"), `${JSON.stringify({ name: "contract-project", private: true, scripts: { test: "node -e \"process.exit(0)\"" } })}\n`)
  // Unix socket paths are short, so the runtime folder sits directly under a short temp root.
  const runtime = fs.mkdtempSync(path.join(os.tmpdir().length < 40 ? os.tmpdir() : "/tmp", "gs-rt-"))
  const eventsDir = path.join(home, ".local", "state", "ghost-shift", "sessions")

  const model = await startFakeModel()
  const config = {
    update: "disable",
    share: "disabled",
    websearch: false,
    experimental: { todo: true },
    model: `lab/${MODEL_MAP["chatgpt-main"]}`,
    permissions: [{ action: "*", resource: "*", effect: "allow" }],
    policies: [
      { action: "provider.use", resource: "*", effect: "deny" },
      { action: "provider.use", resource: "lab", effect: "allow" },
    ],
    providers: {
      lab: {
        name: "contract fake gateway",
        settings: { baseURL: model.url, apiKey: "contract" },
        models: Object.fromEntries(
          MODELS.map((id) => [
            id,
            {
              name: id,
              package: "@opencode/ai/providers/openai-compatible",
              limit: { context: 128000, output: 8000 },
              cost: { input: 0, output: 0, cache: { read: 0, write: 0 } },
            },
          ]),
        ),
      },
    },
    plugins: [
      // A retry 5 s away counts as a plan limit here, so the rig need not wait an hour for a reset.
      { package: path.join(HARNESS, "adapters", "opencode"), options: { provider: "lab", events: eventsDir, models: MODEL_MAP, fallover: { minRetryMs: 5000 } } },
      { package: path.join(HARNESS, "opencode-layer"), options: {} },
    ],
  }
  fs.writeFileSync(path.join(project, "opencode.json"), JSON.stringify(config, null, 2))

  const port = await freePort()
  const password = crypto.randomBytes(18).toString("base64url")
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    XDG_CONFIG_HOME: path.join(home, ".config"),
    XDG_DATA_HOME: path.join(home, ".local", "share"),
    XDG_STATE_HOME: path.join(home, ".local", "state"),
    XDG_CACHE_HOME: path.join(home, ".cache"),
    XDG_RUNTIME_DIR: runtime,
    OPENCODE_PASSWORD: password,
  }
  const logFile = path.join(sandbox, "serve.log")
  const out = fs.openSync(logFile, "w")
  const server = spawn(host.binary, ["serve", "--hostname", "127.0.0.1", "--port", String(port), "--print-logs", "--log-level", "info"], {
    cwd: project,
    env,
    stdio: ["ignore", out, out],
  })
  const base = `http://127.0.0.1:${port}`
  const auth = { authorization: `Basic ${Buffer.from(`opencode:${password}`).toString("base64")}` }
  const api = async (method, route, body) => {
    const response = await fetch(base + route, {
      method,
      headers: { ...auth, ...(body ? { "content-type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    })
    const textBody = await response.text()
    if (!response.ok) throw new Error(`${method} ${route}: ${response.status} ${textBody.slice(0, 300)}`)
    return textBody ? JSON.parse(textBody) : null
  }
  const messagesText = async (sessionID) => JSON.stringify(await api("GET", `/api/session/${sessionID}/message`).catch(() => null))

  try {
    // 1. Agents.
    const expected = resolveAll({ available: new Set(MODELS), models: MODEL_MAP }).filter((row) => !row.unavailable)
    const agents = await until("the harness's agents", async () => {
      const list = (await api("GET", "/api/agent")).data
      return list.some((agent) => agent.id === "lead") ? list : null
    })
    const byId = new Map(agents.map((agent) => [agent.id, agent]))
    const missing = expected.filter((row) => !byId.has(agentId(row.job, row.lane))).map((row) => agentId(row.job, row.lane))
    check("every available job and lane is an agent", missing.length === 0, missing.length ? `missing: ${missing.join(", ")}` : `${expected.length} agents`)
    const wrongModel = expected.filter((row) => {
      const agent = byId.get(agentId(row.job, row.lane))
      return agent && (agent.model?.id !== row.model || agent.model?.providerID !== "lab")
    })
    check("each agent runs on its job's live model", wrongModel.length === 0, wrongModel.map((row) => row.job).join(", "))
    check(
      "the Lead is primary and every other job is a subagent",
      byId.get("lead")?.mode === "primary" && expected.every((row) => row.job === "lead" || byId.get(agentId(row.job, row.lane))?.mode === "subagent"),
    )

    // 2. @scout through the Lead and the delegate tool.
    const lead = await api("POST", "/api/session", { agent: "lead", title: "contract: delegate" })
    const leadID = lead.data?.id ?? lead.id
    await api("POST", `/api/session/${leadID}/prompt`, { text: "@scout where is the contract fixture marker?" })
    const leadAsked = await until("the Lead's model request", async () => model.requests.find((r) => JSON.stringify(r.body).includes("Addressed to @scout")), { timeout: 30_000 }).catch(() => null)
    check("@scout in a message reaches the Lead with the address note", leadAsked)
    const scoutReq = await until("the Scout's model request", async () => model.requests.find((r) => JSON.stringify(r.body.messages?.[0] ?? "").includes("You are the Scout")), { timeout: 30_000 }).catch(() => null)
    const scoutModel = expected.find((row) => row.job === "scout").model
    check("the delegate tool starts the Scout on its own model", scoutReq && scoutReq.model === scoutModel, scoutReq ? `model ${scoutReq.model}` : "no Scout request")
    const children = await until("the Scout's child session", async () => {
      const list = (await api("GET", `/api/session?parentID=${leadID}`)).data
      return list?.length ? list : null
    }, { timeout: 15_000 }).catch(() => [])
    check("the Scout runs as a child session of the Lead", children.length === 1 && children[0].agent === "scout", children.map((c) => c.agent).join(", "))
    const done = await until("the Lead's final answer", async () => ((await messagesText(leadID)) ?? "").includes("LEAD-DONE"), { timeout: 45_000 }).catch(() => false)
    check("the Scout's answer comes back to the Lead", done)

    // 2b. @builder: the Builder writes in the project from its own child session.
    const lead2 = await api("POST", "/api/session", { agent: "lead", title: "contract: builder" })
    const lead2ID = lead2.data?.id ?? lead2.id
    await api("POST", `/api/session/${lead2ID}/prompt`, { text: "@builder create built.txt" })
    const builderModel = expected.find((row) => row.job === "builder" && row.lane === "standard").model
    const builderReq = await until("the Builder's model request", async () => model.requests.find((r) => JSON.stringify(r.body.messages?.[0] ?? "").includes("You are the Builder")), { timeout: 30_000 }).catch(() => null)
    check("@builder starts the Builder on its own model", builderReq && builderReq.model === builderModel, builderReq ? `model ${builderReq.model}` : "no Builder request")
    const built = await until("the Lead's answer after the Builder", async () => ((await messagesText(lead2ID)) ?? "").includes("LEAD-BUILT"), { timeout: 45_000 }).catch(() => false)
    const file = path.join(project, "built.txt")
    check("the Builder's change lands and its answer comes back", built && fs.existsSync(file) && fs.readFileSync(file, "utf8").includes("built"))

    // 3. The layer's keep-going behaviour, from the event stream.
    const build = await api("POST", "/api/session", { agent: "build", title: "contract: keep going" })
    const buildID = build.data?.id ?? build.id
    await api("POST", `/api/session/${buildID}/prompt`, { text: "Start the contract work." })
    const finished = await until("the reminded run", async () => ((await messagesText(buildID)) ?? "").includes("ALL-DONE"), { timeout: 60_000 }).catch(() => false)
    check("a run that stops with an open todo is reminded and finishes it", finished)

    // 4. The control socket.
    await controlChecks({ check, project, eventsDir, runtime, api })

    // 5. A Codex session imported into ghost continues there, then goes out to Claude Code.
    await importChecks({ check, project, eventsDir, runtime, sandbox })

    // 6. The loop guard and claim checks.
    await guardChecks({ check, project, runtime })

    // 7. When a plan runs out (last: a plan that is out changes every later pick until it resets).
    await falloverChecks({ check, api, model, eventsDir, messagesText })
  } catch (error) {
    check("the contract ran to the end", false, error.message)
  } finally {
    server.kill("SIGTERM")
    await Promise.race([new Promise((resolve) => server.once("exit", resolve)), sleep(5000)])
    if (server.exitCode === null) server.kill("SIGKILL")
    await model.close()
  }

  const failed = results.filter((r) => !r.ok)
  const report = { channel, version: host.version, reported: host.reported, ok: failed.length === 0, results, at: new Date().toISOString() }
  const dir = path.join(CACHE, "contract")
  fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(path.join(dir, `${channel}.json`), JSON.stringify(report, null, 2))
  if (failed.length) {
    const tail = fs.readFileSync(logFile, "utf8").split("\n").filter((line) => !/password/i.test(line)).slice(-40).join("\n")
    log(`\nlast server log lines:\n${tail}`)
  }
  fs.writeFileSync(path.join(sandbox, "model-requests.json"), JSON.stringify(model.requests.map((r) => ({ model: r.model, answer: r.answer, messages: r.body.messages })), null, 1))
  fs.rmSync(runtime, { recursive: true, force: true })
  if (!keep) fs.rmSync(sandbox, { recursive: true, force: true })
  else log(`sandbox kept at ${sandbox}`)
  log(`${report.ok ? "contract passed" : `contract FAILED (${failed.length} of ${results.length})`} on OpenCode ${host.version} (${channel})`)
  return report
}

// For each provider's real usage-limit answer: the Lead's model answers it, the session's next turn runs on
// the next model of the Lead's chain with no human step, the stream records the switch with its reason and
// reset time, and once the reset passes the session is back on its first model.
async function guardChecks({ check, project, runtime }) {
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const call = (method, params) => request(paths.control, method, params)
  const events = async (session) => (await call("events.read", { session, after: 0, limit: 5000 })).result?.events ?? []
  const run = async (text, done) => {
    const session = (await call("session.start", { folder: project, job: "builder", mode: "auto", text })).result?.session
    const finished = await until(text, async () => (await events(session)).some((e) => e.type === "message.assistant" && e.data.text?.includes(done)), { timeout: 45_000 }).catch(() => false)
    return { session, finished, all: await events(session) }
  }
  const loop = await run("LOOP-PROBE: list the files", "LOOP-ESCAPED")
  const guarded = loop.all.filter((e) => e.type === "run.guarded").map((e) => e.data)
  const shells = loop.all.filter((e) => e.type === "tool.started" && e.data.tool === "shell").length
  check(
    "a run repeating the same shell call is redirected after 3, and changes approach",
    loop.finished && guarded.length === 1 && guarded[0].kind === "repeat_call" && guarded[0].action === "redirect" && guarded[0].count === 3 && shells === 3,
    `${shells} shell calls, ${JSON.stringify(guarded)}`,
  )
  const claim = await run("CLAIM-PROBE: add claim.txt and make sure the tests pass", "CLAIM-DONE")
  const verdicts = claim.all.filter((e) => e.type === "claim.checked").map((e) => e.data.verdict)
  const ran = claim.all.some((e) => e.type === "check.finished" && e.data.kind === "test" && e.data.ok)
  check("a claim that the tests pass with no test run is caught, the tests run, and the claim is then confirmed", claim.finished && ran && verdicts.join(",") === "unproven,confirmed", verdicts.join(","))
}

async function falloverChecks({ check, api, model, eventsDir, messagesText }) {
  const lead = resolve("lead", { available: new Set(MODELS), models: MODEL_MAP })
  const first = lead.model
  const next = resolve("lead", { available: new Set(MODELS), models: MODEL_MAP, exclude: new Map(lead.chain.filter((rung) => rung.startsWith("chatgpt-")).map((rung) => [rung, "plan limit"])) }).model
  const events = (session) => {
    const file = path.join(eventsDir, `${session}.jsonl`)
    return fs.existsSync(file) ? fs.readFileSync(file, "utf8").trim().split("\n").map((line) => JSON.parse(line)) : []
  }
  for (const [provider, shape] of Object.entries(LIMIT_SHAPES)) {
    const resetsAt = Math.ceil(Date.now() / 1000) + 12
    model.limit(first, shape(resetsAt))
    const session = await api("POST", "/api/session", { agent: "lead", title: `contract: fallover ${provider}` })
    const id = session.data?.id ?? session.id
    const asked = model.requests.length
    await api("POST", `/api/session/${id}/prompt`, { text: `FALLOVER-PROBE ${provider}` })
    const done = await until(`the ${provider} probe's answer`, async () => ((await messagesText(id)) ?? "").includes("FALLOVER-DONE"), { timeout: 45_000 }).catch(() => false)
    const after = model.requests.slice(asked).filter((r) => JSON.stringify(r.body.messages ?? "").includes(`FALLOVER-PROBE ${provider}`))
    const hit = after.findIndex((r) => r.limited)
    const ranOn = after.slice(hit + 1).find((r) => !r.limited)?.model
    check(`${provider}: after its usage limit the next turn runs on the next model, with no human step`, done && hit >= 0 && ranOn === next, `limited ${hit >= 0}, then ${ranOn ?? "nothing"}`)
    const switched = events(id).find((e) => e.type === "model.switched" && e.data.reason === "plan_limit")
    const want = new Date(resetsAt * 1000).toISOString()
    check(
      `${provider}: the timeline records the switch with its reason and reset time`,
      switched && switched.data.from === first && switched.data.to === next && switched.data.plan === "chatgpt" && Math.abs(Date.parse(switched.data.resets_at) - Date.parse(want)) <= 2000,
      switched ? `${switched.data.from} -> ${switched.data.to}, ${switched.data.reason}, resets ${switched.data.resets_at} (${switched.data.provider})` : "no model.switched",
    )
    model.limit(first, null)
    const back = await until(`the ${provider} plan's reset`, async () => events(id).find((e) => e.type === "model.switched" && e.data.reason === "plan_reset"), { timeout: 30_000 }).catch(() => null)
    const again = model.requests.length
    await api("POST", `/api/session/${id}/prompt`, { text: `FALLOVER-PROBE ${provider} again` })
    const returned = await until(`the ${provider} session's next turn`, async () => model.requests.slice(again).find((r) => JSON.stringify(r.body.messages ?? "").includes("again") && r.body.tools?.length), { timeout: 30_000 }).catch(() => null)
    check(`${provider}: when the plan resets the session moves back to its first model`, back?.data.to === first && returned?.model === first, `${back ? `back to ${back.data.to}` : "no plan_reset"}, next turn on ${returned?.model ?? "nothing"}`)
  }
}

async function importChecks({ check, project, eventsDir, runtime, sandbox }) {
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const bundle = makeBundle(readCodex(codexFixture(path.join(sandbox, "codex"))), { company: "contract" })
  const started = await request(paths.control, "session.start", { folder: project, job: "lead", mode: "ask", title: "Imported from codex", text: toGhostText(bundle) })
  const session = started.result?.session
  const answered = await until("the imported session's answer", async () => readGhost(eventsDir, session).turns.find((turn) => turn.role === "assistant" && turn.text.includes("IMPORT-CONTINUED")), { timeout: 30_000 }).catch(() => null)
  check("a Codex session imported into ghost continues there, in ASK mode, from its brief", session && answered, JSON.stringify(started.error ?? ""))
  if (!answered) return
  const out = toClaudeCode(makeBundle(readGhost(eventsDir, session), { company: "contract" }), { cwd: project, configDir: path.join(sandbox, "claude-config") })
  const body = fs.readFileSync(out.file, "utf8")
  check(
    "exported to Claude Code, it is a session file with the brief and the whole history, and no secret",
    body.includes("Brief for a session moved from ghost") && body.includes("Add a health check") && body.includes("IMPORT-CONTINUED") && !body.includes(OPENAI_KEY) && leftoverSecrets(JSON.parse(body.split("\n")[0])).length === 0,
    out.file.slice(sandbox.length),
  )
}

async function controlChecks({ check, project, eventsDir, runtime, api }) {
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const call = async (method, params) => request(paths.control, method, params)
  const hello = await until("the control socket", async () => (fs.existsSync(paths.control) ? (await call("hello")).result : null), { timeout: 30_000 }).catch(() => null)
  const mode = fs.existsSync(paths.control) ? fs.statSync(paths.control).mode & 0o777 : null
  check("the control socket answers and only this user can reach it", hello?.protocol === "ghost-shift.control/1" && mode === 0o600 && (fs.statSync(paths.dir).mode & 0o777) === 0o700, `mode ${mode?.toString(8)}`)
  if (!hello) return

  const events = async (session, after = 0) => (await call("events.read", { session, after, limit: 5000 })).result?.events ?? []
  const waitFor = (session, what, find, timeout = 30_000) => until(what, async () => (await events(session)).find(find), { timeout }).catch(() => null)

  const started = await call("session.start", { folder: project, job: "builder", mode: "ask", text: "CONTROL-PROBE: make ctl.txt" })
  const session = started.result?.session
  check("session.start runs a ghost job in ASK mode", Boolean(session), JSON.stringify(started.error ?? ""))
  if (!session) return

  const follower = await connect(paths.control)
  const followed = []
  follower.onEvent((event) => followed.push(event.seq))
  await follower.call("events.follow", { session, after: 0 })

  const asked = await waitFor(session, "the edit's permission request", (e) => e.type === "permission.asked")
  const options = asked?.data.options ?? []
  check(
    "a permission request reaches the stream typed, with ghost's options",
    asked && asked.data.tool && asked.data.category === "normal" && options.map((o) => o.id).join() === "once,always,deny" && /also denies the session's other waiting requests/.test(options[2].label),
    asked ? `${asked.data.summary}; ${options.map((o) => o.id).join(", ")}` : "no request",
  )
  if (!asked) return
  const refused = await call("permission.reply", { session, request_id: asked.data.request_id, option: "allow-everything" })
  check("an answer that picks an option ghost did not offer is refused", refused.error?.code === "not_offered", refused.error?.code)
  const always = await call("permission.reply", { session, request_id: asked.data.request_id, option: "always" })
  check("always answers once and saves a rule for this session only", always.ok && always.result.reply === "once", JSON.stringify(always.error ?? always.result))

  const shell = await waitFor(session, "the command's permission request", (e) => e.type === "permission.asked" && e.data.request_id !== asked.data.request_id)
  const editAsks = (await events(session)).filter((e) => e.type === "permission.asked" && e.data.action === "edit").length
  const saved = await api("GET", "/api/permission/saved").catch(() => null)
  const savedCount = Array.isArray(saved?.data) ? saved.data.length : Array.isArray(saved) ? saved.length : null
  check("after always, the next edit of that file does not ask, and nothing is saved for the project", editAsks === 1 && shell?.data.action === "shell" && savedCount === 0, `edit asks ${editAsks}, saved ${savedCount}, next ${shell?.data.action}`)
  if (shell) await call("permission.reply", { session, request_id: shell.data.request_id, option: "once" })

  const question = await waitFor(session, "the question", (e) => e.type === "question.asked")
  const wrong = question ? await call("question.reply", { session, request_id: question.data.request_id, answers: { q0: ["Red", "Blue"] } }) : null
  const answered = question ? await call("question.reply", { session, request_id: question.data.request_id, answers: { q0: "Blue" } }) : null
  const canAnswer = hello.engines?.[0]?.answers_questions === true
  // OpenCode before 2.4.5 has no plugin API for questions: the socket must say so, and the contract answers
  // through OpenCode's own API so the session can finish.
  if (question && !canAnswer) await api("POST", `/api/session/${session}/form/${question.data.request_id}/reply`, { answer: { q0: "Blue" } }).catch(() => null)
  check(
    "a question reaches the stream with its choices and takes a remote answer",
    question?.data.questions?.[0]?.options?.join() === "Red,Blue" && wrong?.error?.code === "not_offered" && (canAnswer ? answered?.ok : answered?.error?.code === "unavailable"),
    canAnswer ? JSON.stringify(answered?.error ?? "") : "this OpenCode answers questions only at the machine (needs 2.4.5)",
  )

  const done = await waitFor(session, "the session's last answer", (e) => e.type === "message.assistant" && e.data.text.includes("CONTROL-DONE"), 45_000)
  const all = await events(session)
  const types = new Set(all.map((e) => e.type))
  const wanted = ["session.started", "message.user", "run.started", "tool.started", "tool.finished", "permission.asked", "permission.answered", "question.asked", "question.answered", "diff.changed", "check.finished", "state.changed", "message.assistant"]
  const missing = wanted.filter((type) => !types.has(type))
  const remote = all.filter((e) => e.actor === "remote").map((e) => e.type)
  const ctl = fs.existsSync(path.join(project, "ctl.txt")) ? fs.readFileSync(path.join(project, "ctl.txt"), "utf8") : ""
  check(
    "the session's stream has every v1 event type, remote acts marked remote, and the work landed",
    done && missing.length === 0 && remote.includes("message.user") && remote.includes("permission.answered") && (!canAnswer || remote.includes("question.answered")) && ctl.includes("two") && all.find((e) => e.type === "check.finished")?.data.ok === true,
    missing.length ? `missing ${missing.join(", ")}` : `remote: ${[...new Set(remote)].join(", ")}`,
  )
  const gapless = all.every((e, i) => e.seq === i + 1 && e.id === `${session}/${i + 1}`)
  const tail = await events(session, 5)
  check("ids are gapless and a reader resuming after a seq gets exactly the rest", gapless && tail.length === all.length - 5 && tail[0]?.seq === 6 && followed.length >= all.length - 1 && followed[0] === 1, `${all.length} events, followed ${followed.length}`)
  follower.close()

  const deny = (await call("session.start", { folder: project, job: "builder", mode: "ask", text: "DENY-PROBE: make deny.txt" })).result?.session
  const denyAsk = deny ? await waitFor(deny, "the deny probe's request", (e) => e.type === "permission.asked") : null
  const denied = denyAsk ? await call("permission.reply", { session: deny, request_id: denyAsk.data.request_id, option: "deny" }) : null
  const answer = deny ? await waitFor(deny, "the deny answer", (e) => e.type === "permission.answered") : null
  await waitFor(deny, "the deny probe's end", (e) => e.type === "run.ended", 20_000)
  check("DENY rejects the request and the file is not written", denied?.result?.reply === "reject" && answer?.data.option === "deny" && !fs.existsSync(path.join(project, "deny.txt")), JSON.stringify(denied?.error ?? ""))

  // Hard denies: denied without a question by default; with hard_denies "ask" they ask, "once" or "deny" only.
  const plain = (await call("session.start", { folder: project, job: "builder", mode: "auto", text: "HARD-PROBE: push" })).result?.session
  await waitFor(plain, "the hard probe's end", (e) => e.type === "run.ended", 30_000)
  const plainEvents = plain ? await events(plain) : []
  check(
    "a hard deny (git push) is refused without asking by default",
    plain && !plainEvents.some((e) => e.type === "permission.asked") && plainEvents.some((e) => e.type === "tool.finished" && e.data.ok === false),
    plain ? plainEvents.map((e) => e.type).join(",") : "no session",
  )
  const hard = await call("session.start", { folder: project, job: "builder", mode: "auto", text: "HARD-PROBE: push", hard_denies: "ask" })
  const hardSession = hard.result?.session
  const hardAsk = hardSession ? await waitFor(hardSession, "the hard deny's request", (e) => e.type === "permission.asked") : null
  const hardDenied = hardAsk ? await call("permission.reply", { session: hardSession, request_id: hardAsk.data.request_id, option: "deny" }) : null
  const started2 = hardSession ? (await events(hardSession)).find((e) => e.type === "session.started") : null
  check(
    "with hard_denies ask, a push asks with only once or deny, and deny holds",
    hard.result?.hard_denies === "ask" && started2?.data.hard_denies === "ask" && hardAsk?.data.hard_deny === true && hardAsk.data.options.map((o) => o.id).join() === "once,deny" && hardDenied?.result?.reply === "reject",
    hardAsk ? `${hardAsk.data.summary}; ${hardAsk.data.options.map((o) => o.id).join(",")}` : JSON.stringify(hard.error ?? "no request"),
  )
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  const keep = args.includes("--keep")
  const outIndex = args.indexOf("--output")
  const output = outIndex >= 0 ? args[outIndex + 1] : null
  const channel = args.find((arg, i) => !arg.startsWith("--") && (outIndex < 0 || i !== outIndex + 1)) ?? "pin"
  const report = await runContract(channel, { keep })
  if (report.ok && output) fs.appendFileSync(output, `version=${report.version}\n`)
  process.exit(report.ok ? 0 : 1)
}
