import fs from "node:fs"
import path from "node:path"

// Made-up keys in real shapes: a bundle must never carry them.
export const OPENAI_KEY = "sk-proj-" + "Q".repeat(40)
export const GH_TOKEN = "ghp_" + "Z".repeat(36)
export const jsonl = (file, records) => (fs.mkdirSync(path.dirname(file), { recursive: true }), fs.writeFileSync(file, records.map((r) => JSON.stringify(r)).join("\n") + "\n"), file)

// A Codex rollout in its own shape: session_meta, turn_context, response items (with encrypted reasoning).
export function codexFixture(dir) {
  const at = "2026-12-06T18:00:00.000Z"
  const item = (payload) => ({ timestamp: at, type: "response_item", payload })
  return jsonl(path.join(dir, "rollout-2026-12-06T18-00-00-0193f0a0-0000-7000-8000-000000000001.jsonl"), [
    { timestamp: at, type: "session_meta", payload: { id: "0193f0a0-0000-7000-8000-000000000001", timestamp: at, cwd: "/work/app", cli_version: "0.174.0", originator: "codex_cli_rs", base_instructions: { text: "You are Codex." } } },
    { timestamp: at, type: "turn_context", payload: { cwd: "/work/app", model: "gpt-6.2-sol", approval_policy: "on-request" } },
    item({ type: "message", role: "user", content: [{ type: "input_text", text: "<environment_context>cwd /work/app</environment_context>" }] }),
    item({ type: "message", role: "user", content: [{ type: "input_text", text: `Add a health check to the server. My key is ${OPENAI_KEY} if you need it.` }] }),
    item({ type: "reasoning", summary: [], encrypted_content: "gAAAAA-secret-reasoning" }),
    item({ type: "message", role: "assistant", content: [{ type: "output_text", text: "I decided to add /healthz instead of /status, since the load balancer expects it." }] }),
    item({ type: "custom_tool_call", call_id: "call_1", name: "apply_patch", input: "*** Begin Patch\n*** Add File: src/health.js\n+export const ok = true\n*** End Patch" }),
    item({ type: "custom_tool_call_output", call_id: "call_1", output: "Done" }),
    item({ type: "function_call", call_id: "call_2", name: "shell", arguments: JSON.stringify({ command: ["bash", "-lc", `GITHUB_TOKEN=${GH_TOKEN} gh pr create`] }) }),
    item({ type: "function_call_output", call_id: "call_2", output: "https://github.com/acme/app/pull/42" }),
    item({ type: "message", role: "assistant", content: [{ type: "output_text", text: "Opened https://github.com/acme/app/pull/42. Next: wire the check into the deploy probe." }] }),
  ])
}

