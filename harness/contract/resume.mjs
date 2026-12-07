// The resume check: a session bundle written out to Claude Code and to Codex is resumed by the real,
// unmodified programs. Each runs in a throwaway home against a local fake model server (no account, no
// sign-in, nothing leaves the machine), and the check reads what the program sent: the brief, the history
// and no secret.
//
//   node contract/resume.mjs        checks each of `claude` and `codex` found on PATH; skips one not installed
//
// Not part of `contract/run.mjs` (CI installs only OpenCode); run it when changing packages/transfer.

import { spawn, spawnSync } from "node:child_process"
import fs from "node:fs"
import http from "node:http"
import os from "node:os"
import path from "node:path"
import { makeBundle, readCodex, toClaudeCode, toCodex } from "../packages/transfer/src/index.js"
import { codexFixture, OPENAI_KEY } from "../packages/transfer/test/fixtures.js"

const ANSWER = "RESUMED-OK"

// One server for both: Anthropic's Messages stream and OpenAI's Responses stream, always answering ANSWER.
function fakeModels() {
  const requests = []
  const server = http.createServer((req, res) => {
    let raw = ""
    req.on("data", (chunk) => (raw += chunk))
    req.on("end", () => {
      let body = {}
      try {
        body = JSON.parse(raw)
      } catch {}
      requests.push({ url: req.url, body })
      const sse = (events) => {
        res.writeHead(200, { "content-type": "text/event-stream" })
        for (const data of events) res.write(`event: ${data.type}\ndata: ${JSON.stringify(data)}\n\n`)
        res.end()
      }
      if (req.url.startsWith("/v1/messages") && !req.url.includes("count_tokens")) {
        const message = { id: "msg_1", type: "message", role: "assistant", model: body.model, content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 1, output_tokens: 1 } }
        return sse([
          { type: "message_start", message },
          { type: "content_block_start", index: 0, content_block: { type: "text", text: "" } },
          { type: "content_block_delta", index: 0, delta: { type: "text_delta", text: ANSWER } },
          { type: "content_block_stop", index: 0 },
          { type: "message_delta", delta: { stop_reason: "end_turn", stop_sequence: null }, usage: { output_tokens: 1 } },
          { type: "message_stop" },
        ])
      }
      if (req.url.includes("/responses")) {
        const usage = { input_tokens: 1, input_tokens_details: null, output_tokens: 1, output_tokens_details: null, total_tokens: 2 }
        return sse([
          { type: "response.created", response: { id: "resp_1" } },
          { type: "response.output_item.done", output_index: 0, item: { type: "message", role: "assistant", id: "msg_1", content: [{ type: "output_text", text: ANSWER, annotations: [] }] } },
          { type: "response.completed", response: { id: "resp_1", usage } },
        ])
      }
      res.writeHead(200, { "content-type": "application/json" })
      res.end(req.url.includes("count_tokens") ? '{"input_tokens":1}' : '{"data":[],"models":[]}')
    })
  })
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve({ port: server.address().port, requests, close: () => server.close() })))
}

const run = (binary, args, options) =>
  new Promise((resolve) => {
    const child = spawn(binary, args, { ...options, stdio: ["ignore", "pipe", "pipe"] })
    let out = ""
    child.stdout.on("data", (data) => (out += data))
    child.stderr.on("data", (data) => (out += data))
    const timer = setTimeout(() => child.kill(), 120_000)
    child.on("exit", (code) => (clearTimeout(timer), resolve({ code, out })))
  })

const installed = (binary) => spawnSync(binary, ["--version"], { encoding: "utf8" }).status === 0

export async function resumeChecks({ log = console.log } = {}) {
  const results = []
  const check = (name, ok, detail = "") => (results.push({ name, ok: Boolean(ok) }), log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` — ${detail}` : ""}`))
  const fake = await fakeModels()
  const sandbox = fs.mkdtempSync(path.join(os.tmpdir(), "harness-resume-"))
  const work = path.join(sandbox, "work")
  fs.mkdirSync(work)
  const bundle = makeBundle(readCodex(codexFixture(path.join(sandbox, "codex-source"))), { company: "contract" })
  const ask = "What was the goal and where did it stop?"
  const sent = (from) => JSON.stringify(fake.requests.slice(from).map((r) => r.body))
  const proves = (text) => text.includes("Brief for a session moved from Codex") && text.includes("wire the check into the deploy probe") && text.includes(ask) && !text.includes(OPENAI_KEY)
  try {
    if (installed("claude")) {
      const configDir = path.join(sandbox, "claude")
      const out = toClaudeCode(bundle, { cwd: work, configDir })
      const from = fake.requests.length
      const env = { PATH: process.env.PATH, HOME: sandbox, CLAUDE_CONFIG_DIR: configDir, ANTHROPIC_BASE_URL: `http://127.0.0.1:${fake.port}`, ANTHROPIC_API_KEY: "contract-fake", DISABLE_AUTOUPDATER: "1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1" }
      const result = await run("claude", ["-p", "--resume", out.session, ask], { cwd: work, env })
      check("Claude Code resumes the exported session with the brief and the history, and no secret", result.out.includes(ANSWER) && proves(sent(from)), `exit ${result.code}`)
    } else log("SKIP  Claude Code is not installed")
    if (installed("codex")) {
      const codexHome = path.join(sandbox, "codex")
      fs.mkdirSync(codexHome)
      fs.writeFileSync(path.join(codexHome, "config.toml"), `model = "contract-model"\nmodel_provider = "contract"\n[model_providers.contract]\nname = "contract"\nbase_url = "http://127.0.0.1:${fake.port}/v1"\nenv_key = "CONTRACT_KEY"\nwire_api = "responses"\n`)
      const out = toCodex(bundle, { cwd: work, codexHome, modelProvider: "contract" })
      const from = fake.requests.length
      const env = { PATH: process.env.PATH, HOME: sandbox, CODEX_HOME: codexHome, CONTRACT_KEY: "contract-fake" }
      const result = await run("codex", ["exec", "--skip-git-repo-check", "resume", out.session, ask], { cwd: work, env })
      check("Codex resumes the exported session with the brief and the history, and no secret", result.out.includes(ANSWER) && proves(sent(from)), `exit ${result.code}`)
    } else log("SKIP  Codex is not installed")
  } finally {
    fake.close()
    fs.rmSync(sandbox, { recursive: true, force: true })
  }
  return results
}

if (process.argv[1] && path.resolve(process.argv[1]) === new URL(import.meta.url).pathname) {
  const results = await resumeChecks()
  process.exitCode = results.every((r) => r.ok) ? 0 : 1
}
