// One bench run: a task in a checkout, run headless by the unmodified OpenCode with the ghost plugins on a
// gateway model, with the loop guard on or off, measured from the session's own events.
//
//   GHOST_GATEWAY_URL=… GHOST_GATEWAY_KEY=… node bench/run.mjs --dir <checkout> --task-file <file>
//       --model <gateway route> --arm guard|baseline [--minutes 30] [--steps 60] [--out row.json]
//       [--host pin|latest|dev|<version>] [--tag <run tag>]
//
// Writes one JSON row: { arm, model, tag, seconds, tokens, limit_hit, stuck, loops, steps, … } (measure.js)
// and leaves the run's changes in the checkout for the caller's checks to score. Settings, sign-ins and the
// session database live in a throwaway home; nothing is written into the checkout but the run's own work.
// The Builder runs in AUTO mode on its quick lane with the model pinned to --model, escalation off, so a
// run never reaches a model it was not given. The caller sandboxes the machine (a lab shell).

import { execFileSync, spawn } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { controlPaths, request } from "../packages/control/src/index.js"
import { installHost } from "../contract/host.mjs"
import { measure } from "./measure.js"

const HARNESS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export function parseArgs(argv) {
  const args = { minutes: 30, steps: 60, host: "pin", tag: null, out: null }
  for (let i = 0; i < argv.length; i += 2) args[argv[i].replace(/^--/, "").replace(/-(\w)/g, (_, c) => c.toUpperCase())] = argv[i + 1]
  for (const need of ["dir", "taskFile", "model", "arm"]) if (!args[need]) throw new Error(`--${need.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)} is needed`)
  if (!["guard", "baseline"].includes(args.arm)) throw new Error("--arm is guard or baseline")
  return { ...args, minutes: Number(args.minutes), steps: Number(args.steps), dir: path.resolve(args.dir) }
}

export function benchConfig({ gateway, model, events, arm }) {
  return {
    update: "disable",
    share: "disabled",
    websearch: false,
    model: `bench/${model}`,
    permissions: [{ action: "*", resource: "*", effect: "allow" }],
    policies: [
      { action: "provider.use", resource: "*", effect: "deny" },
      { action: "provider.use", resource: "bench", effect: "allow" },
    ],
    providers: {
      bench: {
        name: "gateway",
        settings: { baseURL: gateway, apiKey: "{env:GHOST_GATEWAY_KEY}" },
        models: { [model]: { name: model, package: "@opencode/ai/providers/openai-compatible", limit: { context: 128000, output: 16000 }, cost: { input: 0, output: 0, cache: { read: 0, write: 0 } } } },
      },
    },
    plugins: [
      {
        package: path.join(HARNESS, "adapters", "opencode"),
        options: { provider: "bench", events, fallover: false, guard: arm === "guard" ? { escalate: false } : false },
      },
      { package: path.join(HARNESS, "opencode-layer"), options: {} },
    ],
  }
}

const changedFiles = (dir) => {
  try {
    return execFileSync("git", ["status", "--porcelain"], { cwd: dir, encoding: "utf8" }).split("\n").filter(Boolean).length
  } catch {
    return 0
  }
}

export async function runBench(args, { log = (line) => console.error(line) } = {}) {
  const gateway = process.env.GHOST_GATEWAY_URL
  if (!gateway || !process.env.GHOST_GATEWAY_KEY) throw new Error("set GHOST_GATEWAY_URL and GHOST_GATEWAY_KEY")
  const task = fs.readFileSync(args.taskFile, "utf8")
  const host = installHost(args.host)
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "ghost-bench-"))
  const runtime = fs.mkdtempSync("/tmp/gb-")
  const events = path.join(home, "events")
  const config = path.join(home, ".config")
  fs.mkdirSync(path.join(config, "opencode"), { recursive: true })
  fs.writeFileSync(path.join(config, "opencode", "opencode.json"), JSON.stringify(benchConfig({ gateway, model: args.model, events, arm: args.arm }), null, 2))
  const password = Math.random().toString(36).slice(2)
  const port = 20000 + Math.floor(Math.random() * 20000)
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    XDG_CONFIG_HOME: config,
    XDG_DATA_HOME: path.join(home, ".local", "share"),
    XDG_STATE_HOME: path.join(home, ".local", "state"),
    XDG_CACHE_HOME: path.join(home, ".cache"),
    XDG_RUNTIME_DIR: runtime,
    OPENCODE_PASSWORD: password,
    GHOST_GATEWAY_KEY: process.env.GHOST_GATEWAY_KEY,
  }
  const server = spawn(host.binary, ["serve", "--hostname", "127.0.0.1", "--port", String(port)], { cwd: args.dir, env, stdio: ["ignore", "ignore", "ignore"] })
  const auth = { authorization: `Basic ${Buffer.from(`opencode:${password}`).toString("base64")}` }
  const api = async (route) => (await fetch(`http://127.0.0.1:${port}${route}`, { headers: auth })).json()
  const paths = controlPaths({ XDG_RUNTIME_DIR: runtime })
  const call = (method, params) => request(paths.control, method, params)
  const started = Date.now()
  let session = null
  let limitHit = false
  try {
    for (let i = 0; i < 120 && !fs.existsSync(paths.control); i++) {
      await api("/api/agent").catch(() => null)
      await sleep(500)
    }
    const start = await call("session.start", { folder: args.dir, job: "builder", lane: "quick", model: args.model, mode: "auto", title: `bench ${args.tag ?? ""}`.trim(), text: task })
    session = start.result?.session
    if (!session) throw new Error(`session.start: ${JSON.stringify(start.error)}`)
    log(`bench: ${args.arm} on ${args.model}, session ${session}`)
    const read = async () => {
      const all = []
      for (;;) {
        const page = (await call("events.read", { session, after: all.at(-1)?.seq ?? 0, limit: 1000 })).result?.events ?? []
        all.push(...page)
        if (page.length < 1000) return all
      }
    }
    let idleSince = null
    for (;;) {
      await sleep(2000)
      const all = await read()
      const steps = all.filter((e) => e.type === "tool.started").length
      const state = all.filter((e) => e.type === "state.changed").at(-1)?.data.state
      if (Date.now() - started > args.minutes * 60_000 || steps >= args.steps) {
        limitHit = true
        await call("steer", { session, kind: "stop" }).catch(() => null)
        break
      }
      // Done when idle or blocked and nothing restarted it for 20 seconds (the layer may continue a run).
      if (state === "idle" || state === "blocked") {
        idleSince ??= Date.now()
        if (Date.now() - idleSince > 20_000) break
      } else idleSince = null
    }
    const all = await read()
    const info = await api(`/api/session/${session}`).catch(() => null)
    const tokens = info?.data?.tokens ?? info?.tokens ?? null
    return { arm: args.arm, model: args.model, tag: args.tag, host: host.version, seconds: Math.round((Date.now() - started) / 1000), limit_hit: limitHit, tokens, ...measure(all, { limitHit, changedFiles: changedFiles(args.dir) }) }
  } finally {
    server.kill("SIGTERM")
    await sleep(1000)
    fs.rmSync(runtime, { recursive: true, force: true })
    fs.rmSync(home, { recursive: true, force: true })
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = parseArgs(process.argv.slice(2))
  const row = await runBench(args)
  const text = `${JSON.stringify(row)}\n`
  if (args.out) fs.writeFileSync(args.out, text)
  process.stdout.write(text)
}
