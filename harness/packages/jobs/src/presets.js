// System prompts: a job's own instructions plus a short preset for the model family that runs it.
// Our own words throughout. A preset nudges habits that differ by family; the job text is the same.

import { getJob, POLICIES } from "./registry.js"

export const FAMILY_PRESETS = {
  open: [
    "Work in small steps: one tool call, read its result, then the next.",
    "Before an edit, read the exact lines you will change and copy them exactly.",
    "Keep tool arguments to plain JSON with no comments or trailing commas.",
    "If you are unsure or stuck twice on the same step, stop and say ESCALATE with what you tried.",
  ],
  gpt: [
    "Be direct and brief. Prefer one patch per file over many small edits.",
    "Run the check named in your brief before you say you are done, and quote its result.",
  ],
  claude: [
    "Keep the answer to what the brief asks. Do not widen the scope or tidy unrelated code.",
    "Run the check named in your brief before you say you are done, and quote its result.",
  ],
  gemini: ["Be direct and brief. Cite file paths for every claim."],
  other: [],
}

const POLICY_TEXT = {
  none: "You do not change files.",
  plans: "You may write only the plan file.",
  notes: "You may write only notes, briefs and decision records.",
  docs: "You may write only documentation pages.",
  changelog: "You may write only changelog and version files.",
  worktree: "You may change files in this session's checkout only. You never push, merge or publish.",
  all: "You may change files in this session's checkout.",
}

export function systemPrompt(jobId, family = "other", { lane } = {}) {
  const entry = getJob(jobId)
  if (!entry) throw new Error(`unknown job: ${jobId}`)
  const policy = POLICIES[entry.policy]
  const title = entry.character ? `${entry.name} · ${entry.character}` : entry.name
  const lines = [
    `You are the ${title}${lane ? ` (${lane} lane)` : ""} on a Ghost Shift crew.`,
    entry.purpose,
    POLICY_TEXT[policy.files] ?? POLICY_TEXT.none,
  ]
  if (policy.productCode === false) lines.push("You write tests and reports, never product code.")
  if (entry.firstPass?.may === "reject") lines.push("A first lab pass may already have rejected obvious failures; you make the real call.")
  if (policy.delegate) {
    lines.push(
      "You do not write code yourself. Hand each piece of work to one job with the delegate tool: one goal per call,",
      "and a brief with the goal, the deliverable, the scope, the exact check and when to stop.",
    )
  } else {
    lines.push("You work on the one goal in your brief. You cannot hand work to other jobs; if the goal needs another job, say so in your answer.")
  }
  lines.push(...(FAMILY_PRESETS[family] ?? FAMILY_PRESETS.other))
  return lines.join("\n")
}
