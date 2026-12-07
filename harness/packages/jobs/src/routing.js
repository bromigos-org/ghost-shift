// From a job's chain to the model it runs on now. Host-neutral: the caller says which gateway routes
// answer and which engines exist; nothing here talks to a network.

import { chainFor, getJob, JOBS, LAB_CODING, LAB_SHORT } from "./registry.js"

// "CC:opus-5.5" -> a Claude Code child; anything else -> a gateway model: the id the `models` map gives
// the role, or the role's own name when the map has none.
export function parseRung(rung, models = {}) {
  if (rung.startsWith("CC:")) return { rung, engine: "claude-code", model: rung.slice(3) }
  const own = models?.[rung]
  return { rung, engine: "gateway", model: typeof own === "string" && own.trim() ? own.trim() : rung }
}

// Whether the gateway serves a model. Ollama lists every model with its tag ("qwen3:8b", "hive:latest")
// and answers a name without one as its ":latest", so "hive" counts as served when "hive:latest" is.
export function served(model, available) {
  if (!available) return true
  return available.has(model) || (!model.includes(":") && available.has(`${model}:latest`))
}

// The role a model id plays under the `models` map (for plans and the lab rule), or null.
export function roleOf(model, models = {}) {
  if (!model) return null
  const roles = Object.entries(models ?? {}).filter(([, id]) => id === model || `${id}:latest` === model || id === `${model}:latest`)
  if (!roles.length) return null
  // One model mapped to several roles is one model: if it is one of your own, it is on no plan.
  return (roles.find(([role]) => role === LAB_SHORT || role === LAB_CODING) ?? roles[0])[0]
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

export const isLab = (rung, models = {}) => {
  const role = roleOf(rung, models) ?? rung
  return role === LAB_SHORT || role === LAB_CODING
}

// Pick the first rung this host can run now.
//   available: Set of gateway route names that answer, or null when unknown (then every gateway rung counts)
//   engines:   Set of child engines this host can start, e.g. new Set(["claude-code"])
//   chains:    config's own chains, by "job" or "job:lane", read before the registry's
//   exclude:   Map of rung -> why to skip it now (a plan that ran out: plans.js)
//   models:    the config's map of role -> your own model id
// Returns { model, rung, engine, family, skipped: [{rung, why}], unavailable }.
export function resolve(jobId, { lane, writerFamily, available = null, engines = new Set(), chains = {}, exclude = null, models = {} } = {}) {
  const entry = getJob(jobId)
  if (!entry) throw new Error(`unknown job: ${jobId}`)
  const chain = chainOf(jobId, { lane, writerFamily, chains })
  const skipped = []
  for (const rung of chain) {
    if (exclude?.has(rung)) {
      skipped.push({ rung, why: exclude.get(rung) })
      continue
    }
    const parsed = parseRung(rung, models)
    if (parsed.engine === "gateway") {
      if (!served(parsed.model, available)) {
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

// A job's chain: config's own for "job:lane" or "job" when it gives one, else the registry's.
export function chainOf(jobId, { lane, writerFamily, chains = {} } = {}) {
  const own = chains[lane ? `${jobId}:${lane}` : jobId] ?? (lane ? undefined : chains[jobId])
  if (Array.isArray(own) && own.length && own.every((rung) => typeof rung === "string" && rung)) return own
  return chainFor(jobId, { lane, writerFamily })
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
