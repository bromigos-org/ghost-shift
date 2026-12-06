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
//      open todo gets a reminder and finishes it.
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
import { agentId, resolveAll } from "../packages/jobs/src/index.js"
import { startFakeModel } from "./fake-model.mjs"
import { CACHE, HARNESS, installHost } from "./host.mjs"

const MODELS = [...new Set(resolveAll({}).flatMap((row) => row.chain).filter((rung) => !rung.startsWith("CC:")))]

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

  const model = await startFakeModel()
  const config = {
    update: "disable",
    share: "disabled",
    websearch: false,
    experimental: { todo: true },
    model: "lab/gpt-6.2-sol",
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
      { package: path.join(HARNESS, "adapters", "opencode"), options: { provider: "lab" } },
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
    const expected = resolveAll({ available: new Set(MODELS) }).filter((row) => !row.unavailable)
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
  if (!keep) fs.rmSync(sandbox, { recursive: true, force: true })
  else log(`sandbox kept at ${sandbox}`)
  log(`${report.ok ? "contract passed" : `contract FAILED (${failed.length} of ${results.length})`} on OpenCode ${host.version} (${channel})`)
  return report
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
