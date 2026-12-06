// From a job's chain to the model it runs on now. Host-neutral: the caller says which gateway routes
// answer and which engines exist; nothing here talks to a network.

import { chainFor, getJob, JOBS, LAB_CODING, LAB_SHORT } from "./registry.js"

// "CC:opus-5.5" -> a Claude Code child; anything else -> a gateway route.
export function parseRung(rung) {
  if (rung.startsWith("CC:")) return { rung, engine: "claude-code", model: rung.slice(3) }
  return { rung, engine: "gateway", model: rung }
}

// The model family decides the prompt preset and the "other family" rule for review.
export function familyOf(rung) {
  const model = parseRung(rung).model.toLowerCase()
  if (rung.startsWith("CC:") || model.includes("claude") || /^(opus|fable|sonnet|haiku)-/.test(model)) return "claude"
  if (model.includes("gpt")) return "gpt"
  if (model.includes("gemini")) return "gemini"
  if (model === LAB_SHORT || model === LAB_CODING || /qwen|kimi|glm|deepseek|minimax|mimo|nemotron|llama/.test(model)) return "open"
  return "other"
}

export const isLab = (rung) => rung === LAB_SHORT || rung === LAB_CODING

// Pick the first rung this host can run now.
//   available: Set of gateway route names that answer, or null when unknown (then every gateway rung counts)
//   engines:   Set of child engines this host can start, e.g. new Set(["claude-code"])
// Returns { model, rung, engine, family, skipped: [{rung, why}], unavailable }.
export function resolve(jobId, { lane, writerFamily, available = null, engines = new Set() } = {}) {
  const entry = getJob(jobId)
  if (!entry) throw new Error(`unknown job: ${jobId}`)
  const chain = chainFor(jobId, { lane, writerFamily })
  const skipped = []
  for (const rung of chain) {
    const parsed = parseRung(rung)
    if (parsed.engine === "gateway") {
      if (available && !available.has(parsed.model)) {
        skipped.push({ rung, why: "route not served by the gateway" })
        continue
      }
    } else if (!engines.has(parsed.engine)) {
      skipped.push({ rung, why: `${parsed.engine} child jobs are not available on this host` })
      continue
    }
    return { ...parsed, family: familyOf(rung), chain, skipped, unavailable: false }
  }
  // A strict job stops here. A non-strict one also stops: its chain already ends on its weakest rung.
  return { rung: null, model: null, engine: null, family: null, chain, skipped, unavailable: true }
}

// Every job and lane with its live pick, for the doctor and for the adapter's agent list.
export function resolveAll(options = {}) {
  const rows = []
  for (const entry of JOBS) {
    if (entry.lanes) {
      for (const lane of Object.keys(entry.lanes)) rows.push(row(entry, lane, options))
    } else rows.push(row(entry, undefined, options))
  }
  return rows
}

function row(entry, lane, options) {
  const pick = resolve(entry.id, { ...options, lane })
  return {
    job: entry.id,
    lane: lane ?? null,
    address: lane && lane !== "standard" ? `@${entry.id}:${lane}` : `@${entry.id}`,
    name: entry.name,
    character: entry.character,
    strict: entry.strict,
    firstPass: entry.firstPass,
    policy: entry.policy,
    ...pick,
  }
}
