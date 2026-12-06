// Text leaves ghost cut to size and with secrets masked. Every text field an adapter puts into a session
// event goes through `redact`; whole objects (a tool's input) go through `redactDeep`.
//
// The masks are pattern-based: well-known token shapes, private key blocks, and the value after words like
// "password" or "token" in an assignment. They are a last line of defence for what a model or a tool
// printed, not a reason to let secrets near a session: ghost's tools never get Vault, kube or cloud keys.

export const TEXT_LIMITS = { message: 4000, summary: 300, detail: 2000, output: 1000 }

const MASK = "[secret]"
const PATTERNS = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)/g,
  /\b(?:sk|rk|pk)-(?:[A-Za-z0-9_-]{2,}-)?[A-Za-z0-9_-]{16,}\b/g, // OpenAI/Anthropic/Stripe-style keys
  /\bgh[pousr]_[A-Za-z0-9]{30,}\b/g, // GitHub tokens
  /\bgithub_pat_[A-Za-z0-9_]{40,}\b/g,
  /\bglpat-[A-Za-z0-9_-]{20,}\b/g, // GitLab
  /\bxox[abposr]-[A-Za-z0-9-]{10,}\b/g, // Slack
  /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/g, // AWS access key ids
  /\bAIza[A-Za-z0-9_-]{35}\b/g, // Google API keys
  /\bhv[sbr]\.[A-Za-z0-9_-]{20,}\b/g, // Vault tokens
  /\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g, // JWTs
  /\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}/g,
  /\b[a-z][a-z0-9+.-]*:\/\/[^\s:/@]+:[^\s@/]+@/g, // credentials in a URL
]
// `password=...`, `"api_key": "..."`, `TOKEN: ...`, `--password ...`: keep the name, mask the value.
const ASSIGNMENT = /((?:pass(?:word|wd|phrase)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|auth)[A-Za-z0-9_-]*["']?\s*(?:[:=]|\s)\s*["']?)([^\s"',;]{6,})/gi

export function redact(text, max = TEXT_LIMITS.message) {
  if (text === undefined || text === null) return text
  let out = String(text)
  for (const pattern of PATTERNS) out = out.replace(pattern, (match) => (match.includes("://") ? `${match.split("://")[0]}://${MASK}@` : MASK))
  out = out.replace(ASSIGNMENT, (_, name) => `${name}${MASK}`)
  if (out.length > max) out = `${out.slice(0, max)}… [${out.length - max} more characters cut]`
  return out
}

export function redactDeep(value, max = TEXT_LIMITS.detail, depth = 0) {
  if (typeof value === "string") return redact(value, max)
  if (Array.isArray(value)) return value.slice(0, 50).map((item) => redactDeep(item, max, depth + 1))
  if (value && typeof value === "object") {
    if (depth > 6) return "[nested]"
    return Object.fromEntries(Object.entries(value).slice(0, 50).map(([key, item]) => [key, redactDeep(item, max, depth + 1)]))
  }
  return value
}
