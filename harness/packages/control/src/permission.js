// Typed permission requests and questions, engine-neutral. An adapter turns its host's request into
// `describePermission(...)` and puts the result in a `permission.asked` event; a remote answer is checked
// against exactly what was offered with `checkPermissionAnswer` before the adapter acts on it.
//
// Options ghost offers for a permission request:
//   once    allow this one request
//   always  allow this exact action and resource again for the rest of THIS session only. Ghost adds a
//           session rule for it and replies "once" to the host; it never saves an approval to the host's
//           project or global settings. Not offered for reserved categories.
//   deny    refuse. Where the host's refusal also refuses the session's other waiting requests (OpenCode's
//           "reject" does), the label says so, so the person knows before they tap.
// Hard denies (push, merge, reset --hard and the like) never prompt, so no answer can allow them.

export const CATEGORIES = ["normal", "money", "secret", "legal", "send_as_person"]
export const RESERVED = CATEGORIES.filter((category) => category !== "normal")

// What makes a request reserved. Matched against the action, its resources and any command text; a false
// positive only means the request needs the stronger confirmation on the phone.
const RESERVED_PATTERNS = {
  secret: [
    /\bvault\b/i,
    /(^|[/\s])\.env(\.|\b|$)/,
    /(^|[/\s])\.ssh\//,
    /\bid_(rsa|ed25519|ecdsa)\b/,
    /\bkubeconfig\b|(^|[/\s])\.kube\//i,
    /\bsecrets?\b/i,
    /\bcredentials?\b/i,
    /\bpass\s+(show|insert|edit|generate)\b/,
    /\bgpg\b.*--decrypt|\bsops\s+-d\b/,
    /\bprintenv\b/,
  ],
  money: [/\bstripe\b/i, /\b(payment|payout|invoice|refund|charge|billing|wire transfer)s?\b/i, /\b(buy|purchase)\b/i],
  legal: [/\b(contract|nda|agreement|terms of service|docusign|e-?sign)\b/i],
  send_as_person: [
    /\bgh\s+(pr|issue)\s+(comment|create|review|close|edit)\b/,
    /\bgh\s+api\b.*(-X|--method)\s*(POST|PATCH|PUT|DELETE)\b/,
    /\bgit\s+send-email\b|\bsendmail\b|\bmutt\b|\bmail\s+-s\b|\bmsmtp\b/,
    /hooks\.slack\.com|discord(app)?\.com\/api\/webhooks/i,
    /\b(tweet|post to|send (an )?email|send (a )?message)\b/i,
  ],
}

export function categorize({ action = "", resources = [], detail = "" } = {}) {
  const text = [action, ...resources, detail].join("\n")
  for (const category of RESERVED) if (RESERVED_PATTERNS[category].some((pattern) => pattern.test(text))) return category
  return "normal"
}

export function permissionOptions({ category = "normal", rejectsOthers = true, exact = true, hardDeny = false } = {}) {
  const options = [{ id: "once", label: "Allow once", widens: false }]
  // "always" saves the exact action and resource; a resource that is itself a pattern would save more. A
  // hard deny that asks (`hard_denies: "ask"`) is allowed one at a time, never for the rest of the session.
  if (category === "normal" && exact && !hardDeny) options.push({ id: "always", label: "Always allow this in this session", widens: true })
  options.push({
    id: "deny",
    label: rejectsOthers ? "Deny (this also denies the session's other waiting requests)" : "Deny",
    widens: false,
  })
  return options
}

// The `permission.asked` event data for one request. `request` is engine-neutral:
//   { id, tool, action, resources, command?, files? }
export function describePermission(request, { rejectsOthers = true, redact = (text) => text, hardDeny = false } = {}) {
  const resources = (request.resources ?? []).map(String)
  const detail = request.command ?? (resources.join("\n") || request.action)
  const category = categorize({ action: request.action, resources, detail })
  const what = request.command ? `run \`${firstLine(request.command)}\`` : resources.length ? `${request.action} ${resources.slice(0, 3).join(", ")}${resources.length > 3 ? ` and ${resources.length - 3} more` : ""}` : request.action
  return {
    request_id: request.id,
    tool: request.tool ?? request.action,
    action: request.action,
    summary: redact(`Wants to ${what}`, 300),
    detail: redact(detail, 2000),
    resources: resources.slice(0, 20).map((resource) => redact(resource, 300)),
    options: permissionOptions({ category, rejectsOthers, hardDeny, exact: resources.length > 0 && !resources.some((resource) => /[*?[\]{}]/.test(resource)) }),
    category,
    ...(hardDeny ? { hard_deny: true } : {}),
  }
}

const firstLine = (text) => String(text).split("\n")[0].slice(0, 200)

export function checkPermissionAnswer(offered, option) {
  if (!offered) return ["that request is not waiting for an answer (answered already, or never asked)"]
  if (typeof option !== "string" || !offered.options.some((item) => item.id === option)) {
    return [`option must be one ghost offered for this request: ${offered.options.map((item) => item.id).join(", ")}`]
  }
  return []
}

// Questions the model asks the person (multiple choice, optionally free text).
//   asked: { request_id, title, questions: [{ key, header, question, options: [label], multiple, custom }] }
//   answer: { <key>: "label" | ["label", ...] }
export function checkQuestionAnswer(offered, answers) {
  if (!offered) return ["that question is not waiting for an answer (answered already, or never asked)"]
  if (!answers || typeof answers !== "object" || Array.isArray(answers)) return ["answers is an object: { <question key>: answer }"]
  const problems = []
  const keys = new Set(offered.questions.map((question) => question.key))
  for (const key of Object.keys(answers)) if (!keys.has(key)) problems.push(`no question ${key}`)
  for (const question of offered.questions) {
    const value = answers[question.key]
    if (value === undefined) continue
    const values = Array.isArray(value) ? value : [value]
    if (!values.every((item) => typeof item === "string" && item.trim())) problems.push(`${question.key}: answers are text`)
    else if (values.length > 1 && !question.multiple) problems.push(`${question.key}: pick one`)
    else if (!question.custom && !values.every((item) => question.options.includes(item))) problems.push(`${question.key}: pick from ${question.options.join(", ")}`)
  }
  return problems
}
