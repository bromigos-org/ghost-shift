// The delegate rules, host-neutral: a brief has a goal, a deliverable, a scope, an exact check and a
// stop-when; one goal per child; children cannot delegate again (depth 1).

import { getJob, POLICIES } from "../../jobs/src/index.js"

export const BRIEF_FIELDS = ["goal", "deliverable", "scope", "check", "stopWhen"]
export const MAX_DEPTH = 1

const LABELS = { goal: "Goal", deliverable: "Deliverable", scope: "Scope", check: "Check", stopWhen: "Stop when" }

// JSON Schema for the tool's input, shared by every adapter.
export const DELEGATE_INPUT = {
  type: "object",
  properties: {
    job: { type: "string", description: "The job to hand the work to, e.g. scout, builder, tester." },
    lane: { type: "string", enum: ["quick", "standard", "deep"], description: "Builder only: the lane. Default standard." },
    goal: { type: "string", description: "One goal, in one sentence: what must be true when the job is done." },
    deliverable: { type: "string", description: "What the job hands back: a list of paths, a diff in its worktree, a verdict, a report." },
    scope: { type: "string", description: "Where it may look and change things, and what is out of bounds." },
    check: { type: "string", description: "The exact check that proves the goal: a command, a test name, a file that must exist." },
    stopWhen: { type: "string", description: "When to stop even if not done: a time or turn limit, a blocker, or ESCALATE." },
  },
  required: ["job", "goal", "deliverable", "scope", "check", "stopWhen"],
  additionalProperties: false,
}

// Signs that a "goal" is really several: a numbered or bulleted list, or several sentences joined by "and then".
const SEVERAL = [/(^|\n)\s*(\d+[.)]|[-*•])\s+\S/, /\b(and then|after that|also,? then)\b/i, /;\s*\S+.*;\s*\S+/]

export function validateBrief(input, { depth = 0, callerJob = null } = {}) {
  const problems = []
  const brief = input ?? {}
  if (depth >= MAX_DEPTH) problems.push(`delegation goes one level deep: a job started by delegate cannot delegate again`)
  if (callerJob && !POLICIES[getJob(callerJob)?.policy]?.delegate)
    problems.push(`${getJob(callerJob)?.name ?? callerJob} cannot delegate; only the Lead hands out work`)
  const entry = getJob(brief.job)
  if (!entry) problems.push(`unknown job "${brief.job}"`)
  else if (entry.primary) problems.push(`the ${entry.name} is the session's own seat; delegate to another job`)
  if (brief.lane && !entry?.lanes?.[brief.lane]) problems.push(`${entry?.name ?? brief.job} has no lane "${brief.lane}"`)
  for (const field of BRIEF_FIELDS) {
    if (typeof brief[field] !== "string" || brief[field].trim().length < 3) problems.push(`the brief needs a ${LABELS[field].toLowerCase()}`)
  }
  if (typeof brief.goal === "string" && SEVERAL.some((pattern) => pattern.test(brief.goal.trim())))
    problems.push("one goal per delegate call: split this into separate calls")
  return problems
}

export function renderBrief(brief) {
  const entry = getJob(brief.job)
  const head = `Brief for the ${entry.name}${brief.lane ? ` (${brief.lane} lane)` : ""}`
  return [head, "", ...BRIEF_FIELDS.map((field) => `${LABELS[field]}: ${brief[field].trim()}`), "", "Answer with the deliverable and the check's actual result. If you stop early, say why."].join("\n")
}
