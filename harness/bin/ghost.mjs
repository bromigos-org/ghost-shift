#!/usr/bin/env node
// ghost: the Ghost Shift coding harness. A coding session in the current folder, run by the unmodified
// OpenCode 2 program with the ghost jobs loaded, plus a doctor. Works with no account.
//
//   ghost [folder] [opencode flags]     start a session (installs the pinned OpenCode on first use)
//   ghost doctor --models [--json]      every job and lane with the model it runs on now
//   ghost config                        print the OpenCode settings ghost runs with
//   ghost host [pin|latest|dev]         install an OpenCode build and print its path
//   ghost ctl <method> [json params]    call the control socket, e.g. `ghost ctl sessions.list`,
//                                       `ghost ctl events.follow '{"session":"ses_...","after":0}'`
//   ghost import <file> --company <c>   a Claude Code or Codex session into ghost (or --to claude-code|codex)
//   ghost export <session> --company <c> --to claude-code|codex   a ghost session out, resumable there
//   ghost bundles --company <c>         the company's saved session bundles
//
// Gateway: GHOST_GATEWAY_URL (an OpenAI-compatible base URL ending in /v1; LITELLM_BASE_URL also read) and
// GHOST_GATEWAY_KEY in the environment. The key is only ever referenced as {env:GHOST_GATEWAY_KEY} in the
// settings file, never written into it. Any OpenAI-compatible server works, Ollama's own included
// (http://localhost:11434/v1, any key).
//
// Your models: $XDG_CONFIG_HOME/ghost-shift/ghost.json says which of your models plays each job role, and
// may set the plugin's other options: { "models": { "local": "qwen3:8b", "chatgpt-main": "gpt-6.2-sol" },
// "fallover": {...}, "guard": {...} }. `ghost doctor --models` shows the roles and what each job runs on.
//
// Isolation: ghost keeps its own OpenCode settings and session database under $XDG_DATA_HOME/ghost-shift,
// so it never changes the settings of an OpenCode you already have. Every other folder of your config
// directory is linked into ghost's, so git, gh and other tools that read it work as usual.
//
// Control: while a session runs, ghost serves $XDG_RUNTIME_DIR/ghost-shift/control.sock (this user only):
// list sessions, read and follow their events, start, steer, answer permission requests and questions.
//
// System-wide install (bromigOS): when /usr/lib/ghost-shift/opencode/bin/opencode exists (or GHOST_OPENCODE
// names a binary), ghost runs that OpenCode instead of fetching one into the user's home.

import { spawn } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { connect, controlPaths } from "../packages/control/src/index.js"
import { transfer } from "../packages/transfer/src/cli.js"
import { doctorModels, formatDoctor, parseRung, resolve, resolveAll, served } from "../packages/jobs/src/index.js"
import { installHost } from "../contract/host.mjs"

const HARNESS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")
const home = os.homedir()
const dataHome = process.env.XDG_DATA_HOME || path.join(home, ".local", "share")
const configHome = process.env.XDG_CONFIG_HOME || path.join(home, ".config")
const stateHome = process.env.XDG_STATE_HOME || path.join(home, ".local", "state")
const ROOT = path.join(dataHome, "ghost-shift")

export const SYSTEM_OPENCODE = "/usr/lib/ghost-shift/opencode/bin/opencode"

// The OpenCode ghost runs: GHOST_OPENCODE, else a root-owned system install, else the pinned build fetched
// into ghost's own folder.
function opencodeHost() {
  const named = process.env.GHOST_OPENCODE || (fs.existsSync(SYSTEM_OPENCODE) ? SYSTEM_OPENCODE : null)
  if (named) return { version: "system", binary: named }
  return installHost("pin", { root: path.join(ROOT, "hosts") })
}

async function ctl(method, raw) {
  const paths = controlPaths()
  if (!method || !paths) {
    console.error(paths ? "usage: ghost ctl <method> [json params]" : "ghost: XDG_RUNTIME_DIR is not set, so there is no control socket")
    return 2
  }
  let params = {}
  try {
    params = raw ? JSON.parse(raw) : {}
  } catch {
    console.error("ghost: params are one JSON object")
    return 2
  }
  const client = await connect(paths.control).catch(() => null)
  if (!client) {
    console.error(`ghost: no ghost is running (${paths.control})`)
    return 1
  }
  client.onEvent((event) => console.log(JSON.stringify(event)))
  const response = await client.call(method, params)
  console.log(JSON.stringify(response, null, 2))
  if (method === "events.follow" && response.ok) return new Promise(() => {}) // until Ctrl-C
  client.close()
  return response.ok ? 0 : 1
}

const gatewayUrl = () => (process.env.GHOST_GATEWAY_URL || process.env.LITELLM_BASE_URL || "").replace(/\/+$/, "")

// Your ghost.json: which model plays each role, and the plugin's other options. Missing is fine.
export const userConfigPath = () => path.join(configHome, "ghost-shift", "ghost.json")
export function userConfig(file = userConfigPath()) {
  if (!fs.existsSync(file)) return {}
  let config
  try {
    config = JSON.parse(fs.readFileSync(file, "utf8"))
  } catch (error) {
    throw new Error(`${file} is not valid JSON: ${error.message}`)
  }
  if (!config || typeof config !== "object" || Array.isArray(config)) throw new Error(`${file} must hold one JSON object`)
  const models = config.models ?? {}
  if (typeof models !== "object" || Array.isArray(models) || Object.values(models).some((id) => typeof id !== "string" || !id.trim()))
    throw new Error(`${file}: "models" maps a role to a model id, e.g. { "local": "qwen3:8b" }`)
  return config
}

// The OpenCode settings. `live`: the model ids the gateway serves, when it was checked; then the provider
// lists only those, so no job is handed a model the gateway does not have.
export function settings({ gateway = gatewayUrl(), live = null, user = userConfig() } = {}) {
  const models = user.models ?? {}
  const chains = (typeof user.fallover === "object" && user.fallover?.chains) || {}
  const available = live ? new Set(live) : null
  const wanted = [...new Set(resolveAll({ models, chains }).flatMap((row) => row.chain).filter((rung) => !rung.startsWith("CC:")).map((rung) => parseRung(rung, models).model))]
  const routes = wanted.filter((id) => served(id, available))
  const own = Object.fromEntries(["fallover", "guard", "engines", "lead"].filter((key) => key in user).map((key) => [key, user[key]]))
  const options = { provider: "lab", events: path.join(stateHome, "ghost-shift", "sessions"), models, ...own, ...(live ? { available: routes } : {}) }
  const config = {
    update: "disable",
    share: "disabled",
    experimental: { todo: true },
    plugins: [
      { package: path.join(HARNESS, "adapters", "opencode"), options },
      { package: path.join(HARNESS, "opencode-layer"), options: {} },
    ],
  }
  if (gateway) {
    const lead = resolve("lead", { available: new Set(routes), models, chains })
    if (!lead.unavailable) config.model = `lab/${lead.model}`
    config.providers = {
      lab: {
        name: "Ghost Shift gateway",
        settings: { baseURL: gateway, apiKey: "{env:GHOST_GATEWAY_KEY}" },
        models: Object.fromEntries(
          routes.map((id) => [
            id,
            {
              name: id,
              package: "@opencode/ai/providers/openai-compatible",
              limit: { context: 128000, output: 32000 },
              cost: { input: 0, output: 0, cache: { read: 0, write: 0 } },
            },
          ]),
        ),
      },
    }
  }
  return config
}

async function gatewayModels() {
  const url = gatewayUrl()
  if (!url) return { checked: false, models: null }
  const key = process.env.GHOST_GATEWAY_KEY || process.env.LAB_GATEWAY_KEY
  try {
    const response = await fetch(`${url}/models`, { headers: key ? { authorization: `Bearer ${key}` } : {}, signal: AbortSignal.timeout(10_000) })
    if (!response.ok) return { checked: true, models: null, error: `HTTP ${response.status}${key ? "" : "; set GHOST_GATEWAY_KEY"}` }
    const body = await response.json()
    return { checked: true, models: (body.data ?? []).map((model) => model.id) }
  } catch (error) {
    return { checked: true, models: null, error: error.cause?.code ?? error.message }
  }
}

function prepareConfigHome(live) {
  const own = path.join(ROOT, "config")
  fs.mkdirSync(path.join(own, "opencode"), { recursive: true })
  if (fs.existsSync(configHome)) {
    for (const name of fs.readdirSync(configHome)) {
      if (name === "opencode") continue
      const link = path.join(own, name)
      if (!fs.existsSync(link)) fs.symlinkSync(path.join(configHome, name), link)
    }
  }
  fs.writeFileSync(path.join(own, "opencode", "opencode.json"), `${JSON.stringify(settings({ live }), null, 2)}\n`)
  return own
}

async function main(argv) {
  const [command, ...rest] = argv
  if (command === "doctor") {
    if (!rest.includes("--models")) {
      console.error("usage: ghost doctor --models [--json]")
      return 2
    }
    const user = userConfig()
    const report = doctorModels({ gateway: await gatewayModels(), engines: new Set(), models: user.models ?? {}, chains: (typeof user.fallover === "object" && user.fallover?.chains) || {} })
    console.log(rest.includes("--json") ? JSON.stringify(report, null, 2) : formatDoctor(report))
    return 0
  }
  if (command === "config") {
    const gateway = await gatewayModels()
    console.log(JSON.stringify(settings({ live: gateway.models }), null, 2))
    return 0
  }
  if (command === "host") {
    const host = installHost(rest[0] ?? "pin", { root: path.join(ROOT, "hosts") })
    console.log(`${host.version}\t${host.binary}`)
    return 0
  }
  if (command === "ctl") return ctl(rest[0], rest[1])
  if (command === "import" || command === "export" || command === "bundles") {
    return transfer(command, rest, {
      stateHome,
      cwd: process.cwd(),
      company: process.env.GHOST_COMPANY,
      log: (line) => console.log(line),
      error: (line) => console.error(line),
      async startSession(params) {
        const paths = controlPaths()
        const client = paths && (await connect(paths.control).catch(() => null))
        if (!client) throw new Error("no ghost is running here; start `ghost` first, then import into it")
        try {
          const response = await client.call("session.start", params)
          if (!response.ok) throw new Error(response.error?.message ?? "session.start failed")
          return response.result
        } finally {
          client.close()
        }
      },
    }).catch((error) => (console.error(`ghost: ${error.message}`), 1))
  }
  if (command === "--help" || command === "-h" || command === "help") {
    console.log(fs.readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(1, 33).map((l) => l.replace(/^\/\/ ?/, "")).join("\n"))
    return 0
  }
  const host = opencodeHost()
  if (!gatewayUrl()) console.error("ghost: no gateway set (GHOST_GATEWAY_URL); jobs on gateway models stay off until it is.")
  // Ask the gateway which models it has, so jobs only get models it serves; unreachable means list them all.
  const gateway = gatewayUrl() ? await gatewayModels() : { models: null }
  const env = { ...process.env, XDG_CONFIG_HOME: prepareConfigHome(gateway.models), OPENCODE_DB: path.join(ROOT, "ghost.db") }
  if (!env.GHOST_GATEWAY_KEY && env.LAB_GATEWAY_KEY) env.GHOST_GATEWAY_KEY = env.LAB_GATEWAY_KEY
  const child = spawn(host.binary, ["--standalone", ...argv], { stdio: "inherit", env })
  return new Promise((resolve) => child.on("exit", (code, signal) => resolve(code ?? (signal ? 1 : 0))))
}

process.exitCode = await main(process.argv.slice(2)).catch((error) => (console.error(`ghost: ${error.message}`), 1))
