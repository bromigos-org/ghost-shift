// What one bench run did, from its session event log (v1) alone, never from the model's own words.
//
// Stuck (docs/head-to-head-opencode-pi.md, judged at the end of the run):
//   limit          the time or step limit was hit and the run changed no file
//   repeat_call    the run ended in a loop: its last 3 tool calls are one call, same input, and no answer
//                  came after them
//   no_progress    the run ended with 5 runs in a row that used no tool and changed no file
//   no_answer      the run's last answer is empty, or there is none
// A loop the run got out of is not stuck: it is counted in `loops` (any 3 identical calls in a row), so the
// two arms can be compared on both.

export const STUCK_KINDS = ["limit", "repeat_call", "no_progress", "no_answer"]

export function measure(events, { limitHit = false, changedFiles = 0 } = {}) {
  const sorted = [...events].sort((a, b) => a.seq - b.seq)
  const calls = sorted.filter((e) => e.type === "tool.started").map((e) => `${e.data.tool}\u0000${e.data.summary ?? ""}`)
  let loops = 0
  let streak = 1
  for (let i = 1; i < calls.length; i++) {
    streak = calls[i] === calls[i - 1] ? streak + 1 : 1
    if (streak === 3) loops += 1
  }
  // Ended in the loop: its last 3 calls are one call, and no answer came after them.
  const tail = calls.slice(-3)
  const lastCallSeq = sorted.filter((e) => e.type === "tool.started").at(-1)?.seq ?? 0
  const answeredAfter = sorted.some((e) => e.type === "message.assistant" && e.seq > lastCallSeq && e.data.text?.trim())
  const endsRepeating = tail.length === 3 && tail.every((call) => call === tail[0]) && !answeredAfter

  // Runs at the end with no tool use and no edit.
  let idleRunsAtEnd = 0
  let used = false
  for (const event of sorted) {
    if (event.type === "run.started") used = false
    if (event.type === "tool.started" || event.type === "diff.changed") used = true
    if (event.type === "run.ended" && event.data.outcome === "succeeded") idleRunsAtEnd = used ? 0 : idleRunsAtEnd + 1
  }
  const answers = sorted.filter((e) => e.type === "message.assistant")
  const last = answers.at(-1)?.data.text ?? ""

  const stuck = []
  if (limitHit && changedFiles === 0) stuck.push("limit")
  if (endsRepeating) stuck.push("repeat_call")
  if (idleRunsAtEnd >= 5) stuck.push("no_progress")
  if (!last.trim()) stuck.push("no_answer")

  return {
    stuck,
    loops,
    steps: calls.length,
    runs: sorted.filter((e) => e.type === "run.started").length,
    guarded: sorted.filter((e) => e.type === "run.guarded").map((e) => e.data.action),
    claims: sorted.filter((e) => e.type === "claim.checked").map((e) => e.data.verdict),
    checks: sorted.filter((e) => e.type === "check.finished").map((e) => ({ kind: e.data.kind, ok: e.data.ok })),
    changed_files: changedFiles,
    last_answer: last.slice(0, 500),
  }
}

const median = (values) => {
  const sorted = values.filter((v) => Number.isFinite(v)).sort((a, b) => a - b)
  if (!sorted.length) return null
  const mid = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

// One line per arm: runs, stuck, loops, tokens, time, and pass where rows carry a `pass`.
export function summarize(rows) {
  const arms = new Map()
  for (const row of rows) {
    if (!arms.has(row.arm)) arms.set(row.arm, [])
    arms.get(row.arm).push(row)
  }
  return [...arms].map(([arm, list]) => {
    const scored = list.filter((row) => typeof row.pass === "boolean")
    const tokens = list.map((row) => (row.tokens?.input ?? 0) + (row.tokens?.output ?? 0))
    return {
      arm,
      runs: list.length,
      stuck: list.filter((row) => row.stuck.length).length,
      stuck_by_kind: Object.fromEntries(STUCK_KINDS.map((kind) => [kind, list.filter((row) => row.stuck.includes(kind)).length])),
      loops: list.reduce((sum, row) => sum + row.loops, 0),
      tokens_total: tokens.reduce((a, b) => a + b, 0),
      tokens_median: median(tokens),
      seconds_median: median(list.map((row) => row.seconds)),
      passed: scored.length ? scored.filter((row) => row.pass).length : null,
      scored: scored.length,
    }
  })
}
