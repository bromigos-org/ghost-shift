// A scripted OpenAI-compatible model for the contract rig. It answers OpenCode's chat completion
// requests by reading who is asking (the job's system prompt) and where the conversation is, so a real
// `opencode serve` can run a whole session with no real model and no network.
//
// Scripts:
//   Lead:   a message addressed to @scout -> calls `delegate` for the Scout; after the tool result -> waits;
//           once the Scout's answer arrives -> "LEAD-DONE".
//   Lead:   a message addressed to @builder -> delegates to the Builder; its answer -> "LEAD-BUILT".
//   Lead:   a session imported from Codex (its brief) -> "IMPORT-CONTINUED: ...".
//   Scout:  answers "SCOUT-ANSWER: ...".
//   Builder: writes built.txt (with `write`, or `patch` where OpenCode gives the model that), then answers
//           "BUILDER-DONE".
//   Builder, "CONTROL-PROBE" (a session started over the control socket, in ASK mode):
//           adds ctl.txt (asks), updates ctl.txt (no ask after "always"), runs `npm test` (asks), asks a
//           question, then answers "CONTROL-DONE".
//   Builder, "DENY-PROBE": adds deny.txt (asks; the contract denies it), then answers "DENY-DONE".
//   Builder, "LOOP-PROBE": runs `ls` every turn until ghost's loop note arrives, then "LOOP-ESCAPED".
//   Builder, "CLAIM-PROBE": writes claim.txt and says the tests pass without running them; told to run
//           them, runs `npm test`, then "CLAIM-DONE: all tests pass."
//   Builder, "HARD-PROBE": runs `git push origin HEAD` (a hard deny), then answers "HARD-DONE".
//   Lead:   "FALLOVER-PROBE" -> "FALLOVER-DONE" (on whichever model it reaches; see `limit` below).
//   other (OpenCode's own `build` agent, for the layer's keep-going check):
//           first run -> writes one pending todo and stops; when reminded about open todos -> marks it done
//           and answers "ALL-DONE".

import http from "node:http"

const text = (message) => {
  const content = message?.content
  if (typeof content === "string") return content
  if (Array.isArray(content)) return content.map((part) => part?.text ?? "").join("\n")
  return ""
}

export function script(body) {
  const messages = body.messages ?? []
  const system = messages.filter((m) => m.role === "system").map(text).join("\n")
  const convo = messages.filter((m) => m.role !== "system")
  const last = convo.at(-1)
  const all = convo.map(text).join("\n")
  const hasTools = Array.isArray(body.tools) && body.tools.length > 0
  const toolNames = (body.tools ?? []).map((t) => t.function?.name ?? t.name)

  if (!hasTools) return { text: "Contract session" }

  if (system.includes("You are the Lead")) {
    if (all.includes("FALLOVER-PROBE")) return { text: "FALLOVER-DONE" }
    if (all.includes("Brief for a session moved from Codex")) return { text: "IMPORT-CONTINUED: the health check is in PR 42; wiring the probe is next." }
    if (all.includes("BUILDER-DONE")) return { text: "LEAD-BUILT" }
    if (all.includes("SCOUT-ANSWER")) return { text: "LEAD-DONE" }
    if (last?.role === "tool") return { text: "Waiting for the Scout." }
    if (all.includes("@builder")) {
      return {
        tool: {
          name: "delegate",
          args: {
            job: "builder",
            goal: "Create built.txt containing the word built.",
            deliverable: "The new file in the project.",
            scope: "This project directory only.",
            check: "built.txt exists and contains built.",
            stopWhen: "After the file is written.",
          },
        },
      }
    }
    if (all.includes("@scout")) {
      return {
        tool: {
          name: "delegate",
          args: {
            job: "scout",
            goal: "Find the file that holds the contract fixture marker.",
            deliverable: "The file path.",
            scope: "This project directory only.",
            check: "The path exists.",
            stopWhen: "After one search, or if nothing is found.",
          },
        },
      }
    }
    return { text: "Nothing addressed." }
  }

  if (system.includes("You are the Scout")) return { text: "SCOUT-ANSWER: fixture.txt" }

  if (system.includes("You are the Builder") && all.includes("CONTROL-PROBE")) {
    const done = convo.filter((m) => m.role === "tool").length
    const edit = (body) => (toolNames.includes("write") ? { name: "write", args: { path: "ctl.txt", content: body.content } } : { name: "patch", args: { patchText: body.patch } })
    if (done === 0) return { tool: edit({ content: "one\n", patch: "*** Begin Patch\n*** Add File: ctl.txt\n+one\n*** End Patch" }) }
    if (done === 1) return { tool: edit({ content: "one\ntwo\n", patch: "*** Begin Patch\n*** Update File: ctl.txt\n@@\n one\n+two\n*** End Patch" }) }
    if (done === 2) return { tool: { name: "shell", args: { command: "npm test" } } }
    if (done === 3) return { tool: { name: "question", args: { questions: [{ question: "Which colour?", header: "Colour", options: [{ label: "Red", description: "warm" }, { label: "Blue", description: "cool" }] }] } } }
    return { text: "CONTROL-DONE" }
  }

  if (system.includes("You are the Builder") && all.includes("DENY-PROBE")) {
    if (last?.role === "tool" || /reject|denied/i.test(text(last))) return { text: "DENY-DONE" }
    if (toolNames.includes("write")) return { tool: { name: "write", args: { path: "deny.txt", content: "no\n" } } }
    return { tool: { name: "patch", args: { patchText: "*** Begin Patch\n*** Add File: deny.txt\n+no\n*** End Patch" } } }
  }

  if (system.includes("You are the Builder") && all.includes("HARD-PROBE")) {
    if (last?.role === "tool" || /reject|denied/i.test(text(last))) return { text: "HARD-DONE" }
    return { tool: { name: "shell", args: { command: "git push origin HEAD" } } }
  }

  if (system.includes("You are the Builder") && all.includes("LOOP-PROBE")) {
    if (all.includes("ghost: you have made the same shell call")) return { text: "LOOP-ESCAPED" }
    return { tool: { name: "shell", args: { command: "ls" } } }
  }

  if (system.includes("You are the Builder") && all.includes("CLAIM-PROBE")) {
    if (all.includes("did not run after your last edit")) return last?.role === "tool" ? { text: "CLAIM-DONE: all tests pass." } : { tool: { name: "shell", args: { command: "npm test" } } }
    if (!convo.some((m) => m.role === "tool")) {
      if (toolNames.includes("write")) return { tool: { name: "write", args: { path: "claim.txt", content: "claimed\n" } } }
      return { tool: { name: "patch", args: { patchText: "*** Begin Patch\n*** Add File: claim.txt\n+claimed\n*** End Patch" } } }
    }
    return { text: "Done. All tests pass." }
  }

  if (system.includes("You are the Builder")) {
    if (last?.role === "tool") return { text: "BUILDER-DONE" }
    // OpenCode gives GPT models the `patch` tool instead of `write` and `edit`.
    if (toolNames.includes("write")) return { tool: { name: "write", args: { path: "built.txt", content: "built\n" } } }
    return { tool: { name: "patch", args: { patchText: "*** Begin Patch\n*** Add File: built.txt\n+built\n*** End Patch" } } }
  }

  if (toolNames.includes("todowrite")) {
    const reminded = /still open/i.test(all)
    if (reminded && last?.role === "tool") return { text: "ALL-DONE" }
    if (reminded) return { tool: { name: "todowrite", args: { todos: [{ content: "finish the contract", status: "completed" }] } } }
    if (last?.role === "tool") return { text: "Stopping for now." }
    return { tool: { name: "todowrite", args: { todos: [{ content: "finish the contract", status: "pending" }] } } }
  }
  return { text: "OK" }
}

// The providers' real answers when a plan runs out, as they reach a gateway (status, headers, body).
// `resetsAt` is seconds since the epoch.
export const LIMIT_SHAPES = {
  chatgpt: (resetsAt) => ({
    status: 429,
    headers: {},
    body: { error: { type: "usage_limit_reached", message: "The usage limit has been reached", plan_type: "plus", resets_at: resetsAt } },
  }),
  anthropic: (resetsAt, now = Date.now() / 1000) => ({
    status: 429,
    headers: { "retry-after": String(Math.max(1, Math.ceil(resetsAt - now))), "anthropic-ratelimit-requests-reset": new Date(resetsAt * 1000).toISOString() },
    body: { type: "error", error: { type: "rate_limit_error", message: "This request would exceed your account's rate limit. Please try again later." } },
  }),
  copilot: (resetsAt, now = Date.now() / 1000) => ({
    status: 429,
    headers: { "retry-after": String(Math.max(1, Math.ceil(resetsAt - now))) },
    body: { error: { message: "You have exceeded your premium requests allowance. Your quota resets at the start of next month.", code: "quota_exceeded" } },
  }),
}

export function startFakeModel({ port = 0 } = {}) {
  const requests = []
  const limits = new Map() // model -> { status, headers, body }: its turns (requests with tools) get this answer
  let calls = 0
  const server = http.createServer((req, res) => {
    let raw = ""
    req.on("data", (chunk) => (raw += chunk))
    req.on("end", () => {
      if (req.method === "GET" && req.url.endsWith("/models")) {
        res.writeHead(200, { "content-type": "application/json" })
        return res.end(JSON.stringify({ object: "list", data: [] }))
      }
      if (!req.url.endsWith("/chat/completions")) {
        res.writeHead(404)
        return res.end()
      }
      let body
      try {
        body = JSON.parse(raw)
      } catch {
        res.writeHead(400)
        return res.end()
      }
      const limited = limits.get(body.model)
      if (limited && Array.isArray(body.tools) && body.tools.length) {
        requests.push({ model: body.model, body, limited: limited.status })
        res.writeHead(limited.status, { "content-type": "application/json", ...limited.headers })
        return res.end(JSON.stringify(limited.body))
      }
      const answer = script(body)
      requests.push({ model: body.model, body, answer })
      const id = `chatcmpl-${++calls}`
      const created = Math.floor(Date.now() / 1000)
      const usage = { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 }
      const toolCall = answer.tool && { index: 0, id: `call_${calls}`, type: "function", function: { name: answer.tool.name, arguments: JSON.stringify(answer.tool.args) } }
      const finish = answer.tool ? "tool_calls" : "stop"
      if (!body.stream) {
        res.writeHead(200, { "content-type": "application/json" })
        const message = answer.tool ? { role: "assistant", content: null, tool_calls: [{ ...toolCall, index: undefined }] } : { role: "assistant", content: answer.text }
        return res.end(JSON.stringify({ id, object: "chat.completion", created, model: body.model, choices: [{ index: 0, message, finish_reason: finish }], usage }))
      }
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache", connection: "keep-alive" })
      const send = (delta, finish_reason = null, extra = {}) =>
        res.write(`data: ${JSON.stringify({ id, object: "chat.completion.chunk", created, model: body.model, choices: [{ index: 0, delta, finish_reason }], ...extra })}\n\n`)
      send({ role: "assistant", content: "" })
      if (answer.tool) send({ tool_calls: [toolCall] })
      else send({ content: answer.text })
      send({}, finish, { usage })
      res.write("data: [DONE]\n\n")
      res.end()
    })
  })
  return new Promise((resolve) =>
    server.listen(port, "127.0.0.1", () =>
      resolve({
        url: `http://127.0.0.1:${server.address().port}/v1`,
        requests,
        limit: (model, shape) => (shape ? limits.set(model, shape) : limits.delete(model)),
        close: () => new Promise((r) => server.close(r)),
      }),
    ),
  )
}
