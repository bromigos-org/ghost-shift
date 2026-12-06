// `@job` addressing: "@builder", "@builder:deep", "@plan-reviewer". Unknown names are left alone, so an
// e-mail address or a package scope such as @types/node is never taken for a job.

import { getJob } from "./registry.js"

const MENTION = /(^|[\s([{"'`])@([a-z][a-z-]*[a-z])(?::([a-z]+))?(?=$|[\s.,;:!?)\]}"'`])/g

export function parseMentions(text) {
  const found = []
  for (const match of String(text ?? "").matchAll(MENTION)) {
    const [, lead, id, lane] = match
    const entry = getJob(id)
    if (!entry) continue
    if (lane && !entry.lanes?.[lane]) continue
    found.push({ job: id, lane: lane ?? null, index: match.index + lead.length, text: `@${id}${lane ? `:${lane}` : ""}` })
  }
  return found
}

// The agent id a host registers for a job and lane ("builder", "builder-deep").
export function agentId(job, lane) {
  return lane && lane !== "standard" ? `${job}-${lane}` : job
}

export function fromAgentId(id) {
  if (getJob(id)) return { job: id, lane: null }
  const cut = id.lastIndexOf("-")
  if (cut > 0) {
    const job = id.slice(0, cut)
    const lane = id.slice(cut + 1)
    if (getJob(job)?.lanes?.[lane]) return { job, lane }
  }
  return null
}
