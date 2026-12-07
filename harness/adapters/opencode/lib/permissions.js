// A job's host-neutral tool policy as OpenCode 2 permission rules (docs: agents.mdx "System" and
// permissions.mdx). The last matching rule wins, so broad rules come first and exceptions after.

import { FILE_SCOPES, POLICIES } from "../../../packages/jobs/src/index.js"

const SEARCH_COMMANDS = ["rg *", "grep *", "git grep *", "git log*", "git show *", "git diff*", "git status*", "ls*", "find *", "cat *", "head *", "tail *", "wc *"]
// Hard denies: no job may run these, and in either mode they never prompt, unless the session was
// started with `hard_denies: "ask"` (then they ask, and only "once" or "deny" is offered).
export const HARD_DENIES = ["git push*", "gh pr merge*", "git commit --amend*", "git reset --hard*"]
const NEVER = HARD_DENIES

// Whether a shell command is one of the hard denies (OpenCode's wildcard: a trailing `*` matches the rest).
export function isHardDeny(command) {
  const line = String(command ?? "").trim().replace(/\s+/g, " ")
  return HARD_DENIES.some((glob) => (glob.endsWith("*") ? line.startsWith(glob.slice(0, -1)) : line === glob))
}

export function permissionRules(policyName, { delegateTool = "delegate" } = {}) {
  const policy = POLICIES[policyName]
  if (!policy) throw new Error(`unknown policy ${policyName}`)
  const rule = (action, resource, effect) => ({ action, resource, effect })
  const rules = [rule("*", "*", "allow")]

  if (policy.files !== "worktree" && policy.files !== "all") {
    rules.push(rule("edit", "*", "deny"))
    for (const glob of FILE_SCOPES[policy.files] ?? []) rules.push(rule("edit", glob, "allow"))
  }

  if (policy.shell === "none") rules.push(rule("shell", "*", "deny"))
  if (policy.shell === "search") {
    rules.push(rule("shell", "*", "deny"))
    for (const command of SEARCH_COMMANDS) rules.push(rule("shell", command, "allow"))
  }
  for (const command of NEVER) rules.push(rule("shell", command, "deny"))

  if (!policy.web) rules.push(rule("webfetch", "*", "deny"), rule("websearch", "*", "deny"))

  // Work is handed out only through the delegate tool, which enforces the brief and depth 1.
  rules.push(rule("subagent", "*", "deny"))
  if (!policy.delegate) rules.push(rule(delegateTool, "*", "deny"))
  return rules
}

// ASK mode for a session started from the control socket: every edit and shell command the job could run
// waits for an answer, and nothing the job's own rules deny becomes askable. These are session rules, which
// OpenCode evaluates after the agent's rules (last match wins), so the job's edit and shell rules are
// repeated after the two "ask" rules with their allows turned into asks.
export function askRules(rules) {
  const out = [
    { action: "edit", resource: "*", effect: "ask" },
    { action: "shell", resource: "*", effect: "ask" },
  ]
  for (const rule of rules) {
    if (rule.action !== "edit" && rule.action !== "shell") continue
    out.push(rule.effect === "allow" ? { ...rule, effect: "ask" } : rule)
  }
  return out
}

// `hard_denies: "ask"` for a session started from the control socket: the hard denies ask instead, for a
// job that may run shell commands at all (a read-only job's are still denied). Session rules come after
// the agent's (last match wins), so these go last.
export function hardDenyAskRules(policyName) {
  if (POLICIES[policyName]?.shell !== "full") return []
  return HARD_DENIES.map((resource) => ({ action: "shell", resource, effect: "ask" }))
}
