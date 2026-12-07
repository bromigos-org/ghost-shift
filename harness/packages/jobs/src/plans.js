// When a plan runs out (BROMI-1534): read a usage limit from the engine's real error, keep which plans are
// out until when, and pick the next rung of the job's chain that is not on one of them. Host-neutral: the
// adapter hands in the error its host reported and does the switching; nothing here talks to a network.
//
// What counts as "out of plan" is read from the answer, never guessed:
//   - the host already classed it as a quota error (OpenCode 2: error.type "provider.quota");
//   - HTTP 402, or a body that names a quota or usage limit: OpenAI's `insufficient_quota`, ChatGPT's
//     `usage_limit_reached`, Copilot's `quota_exceeded` or "premium requests", "usage limit";
//   - a rate-limit answer (429, Anthropic's `rate_limit_error`, OpenAI's `rate_limit_exceeded`) whose retry
//     is at least `minRetryMs` away. A shorter one is a passing rate limit: the host retries it itself.

import { isLab, roleOf } from "./routing.js"

export const LIMIT_REASONS = ["plan_limit", "plan_reset"]
export const DEFAULTS = { minRetryMs: 5 * 60_000, holdMs: 60 * 60_000 }

const QUOTA = /insufficient_quota|usage_limit_reached|quota_exceeded|exceeded your (current |monthly )?quota|usage limit|premium requests?|out of (credits|quota)/i
const RATE = /rate_limit_error|rate_limit_exceeded|rate limit|too many requests/i

const text = (value) => (typeof value === "string" ? value : value == null ? "" : JSON.stringify(value))

function parsed(body) {
  if (body && typeof body === "object") return body
  try {
    return JSON.parse(body)
  } catch {
    return null
  }
}

// Which provider's answer it is, from its own shape. A gateway (LiteLLM) passes the provider's text through.
export function providerOf(body) {
  const raw = text(body)
  const data = parsed(body)
  if (/copilot|premium request|quota_exceeded/i.test(raw)) return "copilot"
  if (data?.type === "error" && data?.error?.type) return "anthropic"
  if (/anthropic|rate_limit_error|overloaded_error/i.test(raw)) return "anthropic"
  if (/insufficient_quota|usage_limit_reached|rate_limit_exceeded|openai|chatgpt/i.test(raw)) return "openai"
  return raw ? "gateway" : null
}

// When the plan is back, from the answer: `resets_at` (seconds since the epoch), `resets_in_seconds`, then
// the host's retry delay. null when the answer does not say.
export function resetFrom(error, now = Date.now()) {
  const data = parsed(error?.body)
  const found = data?.error ?? data ?? {}
  if (Number.isFinite(found.resets_at)) return new Date(found.resets_at * 1000).toISOString()
  if (Number.isFinite(found.resets_in_seconds)) return new Date(now + found.resets_in_seconds * 1000).toISOString()
  if (Number.isFinite(error?.retryAfterMs) && error.retryAfterMs > 0) return new Date(now + error.retryAfterMs).toISOString()
  return null
}

// error: { kind?, status?, message?, body?, retryAfterMs? } as the host reported it.
// Returns null (not a plan limit) or { provider, status, resets_at }.
export function limitFrom(error, { now = Date.now(), minRetryMs = DEFAULTS.minRetryMs } = {}) {
  if (!error) return null
  const raw = `${text(error.message)}\n${text(error.body)}`
  const status = Number.isInteger(error.status) ? error.status : null
  const quota = error.kind === "provider.quota" || status === 402 || QUOTA.test(raw)
  const rate = error.kind === "provider.rate-limit" || status === 429 || RATE.test(raw)
  if (!quota && !rate) return null
  if (!quota && !(Number.isFinite(error.retryAfterMs) && error.retryAfterMs >= minRetryMs)) return null
  return { provider: providerOf(error.body ?? error.message), status, resets_at: resetFrom(error, now) }
}

// Which plan a rung spends. Your own models are on no plan and never run out. `plans` (config) maps a
// rung, a model id, or a prefix ending in "*", to a plan id; it is read before the defaults. A model id
// from the `models` map counts as the role it plays.
export function planOf(rung, plans = {}, models = {}) {
  if (!rung) return null
  const role = roleOf(rung, models)
  for (const [pattern, plan] of Object.entries(plans ?? {})) {
    for (const name of role ? [rung, role] : [rung]) {
      if (pattern.endsWith("*") ? name.startsWith(pattern.slice(0, -1)) : name === pattern) return plan
    }
  }
  if (role) rung = role
  if (isLab(rung)) return null
  if (rung.startsWith("CC:")) return "claude"
  if (rung.startsWith("copilot-")) return "copilot"
  if (rung.startsWith("chatgpt-") || /^gpt-.*-(sol|astra|luna)$/.test(rung)) return "chatgpt"
  return `route:${rung}`
}

// The plans that are out, each until its reset (or `holdMs` from when it ran out, when the answer gave none).
export function createPlanBook({ holdMs = DEFAULTS.holdMs, plans = {}, models = {} } = {}) {
  const out = new Map() // plan -> { until: ms, resets_at: ISO | null }
  return {
    planOf: (rung) => planOf(rung, plans, models),
    markOut(plan, resetsAt, now = Date.now()) {
      if (!plan) return null
      const until = resetsAt ? Date.parse(resetsAt) : now + holdMs
      out.set(plan, { until, resets_at: resetsAt })
      return until
    },
    isOut(plan, now = Date.now()) {
      const entry = plan ? out.get(plan) : null
      if (!entry) return false
      if (entry.until > now) return true
      out.delete(plan)
      return false
    },
    resetOf: (plan) => out.get(plan)?.resets_at ?? null,
    // Rungs to skip now, for `resolve`'s `exclude`.
    excluded(chain, now = Date.now()) {
      const skip = new Map()
      for (const rung of chain) if (this.isOut(planOf(rung, plans, models), now)) skip.set(rung, "plan limit")
      return skip
    },
    nextReset(now = Date.now()) {
      let first = null
      for (const [plan, entry] of out) if (entry.until > now && (!first || entry.until < first.until)) first = { plan, ...entry }
      return first
    },
  }
}

// The owner-facing words for a job that is paused because every plan in its chain is out.
export function pausedNote(name, reset) {
  return `${name} is paused: every plan in its chain hit its limit${reset ? `; the first resets ${reset}` : ""}.`
}
