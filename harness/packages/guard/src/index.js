// Keeping runs honest (BROMI-1536): a loop guard and claim checks, read from the session event stream (v1)
// alone. Host-neutral: `observe(event)` returns what should happen and the adapter does it.
//
// Loops, judged from what the session did, never from the model's words (the measure in
// docs/head-to-head-opencode-pi.md):
//   repeat_call     the same tool with the same input `repeat` times in a row
//   repeat_failure  the same tool failing with the same error `failures` times in a row
//   no_progress     `idleRuns` runs in a row that used no tool, none of them started by a person
// The first loop in a session is redirected (the model is told to change approach); the next one escalates
// to a stronger model when one is free, else stops the run.
//
// Claims: an assistant message that says the tests, the build or the lint pass is checked against the
// session's own check runs (check.finished) since its last edit (diff.changed). No such run is
// "unproven"; a failed last run is "contradicted"; either way the model is told to run it and report.

export const GUARD_DEFAULTS = { repeat: 3, failures: 3, idleRuns: 5, redirects: 1, escalate: true, claims: true, claimNudges: 2 }
export const LOOP_KINDS = ["repeat_call", "repeat_failure", "no_progress"]
export const VERDICTS = ["confirmed", "unproven", "contradicted"]

const CLAIMS = [
  { kind: "test", claim: "tests pass", pattern: /\b(all (the )?|the )?(unit |integration )?tests? (suite )?(now |all |still )?(pass(es|ed|ing)?|succeed(s|ed)?|(are|is) (green|passing))\b|\btests?: (all )?pass/i },
  { kind: "build", claim: "build passes", pattern: /\b(the )?build (now )?(pass(es|ed)?|succeed(s|ed)?|is green|works)\b|\bbuilds (cleanly|successfully)\b/i },
  { kind: "lint", claim: "lint is clean", pattern: /\blint(ing|er)? (is |are |now )?(clean|pass(es|ed)?)\b|\bno lint (errors|warnings|issues)\b/i },
]
const NEGATION = /\b(not|n't|never|no longer|fail(s|ed|ing)?|until|once|when|if|should|will|would|to make)\b/i

// Claims made in a message: sentences that state a check passes, not ones that hope or deny it.
export function claimsIn(text) {
  const found = []
  for (const sentence of String(text ?? "").split(/(?<=[.!?])\s+|\n+/)) {
    for (const entry of CLAIMS) {
      const match = sentence.match(entry.pattern)
      if (!match || found.some((f) => f.kind === entry.kind)) continue
      if (NEGATION.test(sentence.slice(0, match.index + match[0].length))) continue
      found.push({ kind: entry.kind, claim: entry.claim })
    }
  }
  return found
}

export function createGuard(options = {}) {
  const settings = { ...GUARD_DEFAULTS, ...options }
  const sessions = new Map()
  const state = (session) => {
    if (!sessions.has(session)) {
      sessions.set(session, {
        model: null,
        job: null,
        lane: null,
        lastCall: null,
        callRun: 0,
        lastFailure: null,
        failureRun: 0,
        calls: new Map(),
        runUsedTool: false,
        runByPerson: false,
        idleRuns: 0,
        loops: 0,
        lastEdit: 0,
        checks: new Map(), // kind -> { seq, ok, command, exit_code, at }
        nudged: new Map(), // kind -> count
      })
    }
    return sessions.get(session)
  }

  function loop(s, kind, tool, count) {
    s.loops += 1
    s.callRun = 0
    s.failureRun = 0
    s.idleRuns = 0
    const action = s.loops <= settings.redirects ? "redirect" : settings.escalate && s.loops === settings.redirects + 1 ? "escalate" : "stop"
    return { type: "loop", kind, tool, count, action, model: s.model, job: s.job, lane: s.lane }
  }

  function verdict(s, kind) {
    const last = s.checks.get(kind)
    if (!last || last.seq < s.lastEdit) return { verdict: "unproven", evidence: last ? { command: last.command, exit_code: last.exit_code, at: last.at } : null }
    return { verdict: last.ok ? "confirmed" : "contradicted", evidence: { command: last.command, exit_code: last.exit_code, at: last.at } }
  }

  return {
    settings,
    sessions,
    // One event in; a list of things to do out.
    observe(event) {
      const s = state(event.session)
      const data = event.data ?? {}
      const out = []
      switch (event.type) {
        case "session.started":
          Object.assign(s, { model: data.model ?? s.model, job: data.job ?? s.job, lane: data.lane ?? s.lane })
          break
        case "model.switched":
          s.model = data.to ?? s.model
          break
        case "message.user":
          s.runByPerson = event.actor === "person" || event.actor === "remote"
          if (s.runByPerson) s.idleRuns = 0
          break
        case "run.started":
          s.runUsedTool = false
          break
        case "tool.started": {
          s.runUsedTool = true
          const key = `${data.tool}\u0000${data.summary ?? ""}`
          s.calls.set(data.call, data.tool)
          s.callRun = s.lastCall === key ? s.callRun + 1 : 1
          s.lastCall = key
          if (s.callRun >= settings.repeat) out.push(loop(s, "repeat_call", data.tool, settings.repeat))
          break
        }
        case "tool.finished": {
          if (data.ok) {
            s.lastFailure = null
            s.failureRun = 0
            break
          }
          const key = `${data.tool}\u0000${data.error ?? data.summary ?? ""}`
          s.failureRun = s.lastFailure === key ? s.failureRun + 1 : 1
          s.lastFailure = key
          if (s.failureRun >= settings.failures) out.push(loop(s, "repeat_failure", data.tool, settings.failures))
          break
        }
        case "diff.changed":
          s.lastEdit = event.seq
          s.idleRuns = 0
          break
        case "check.finished":
          s.checks.set(data.kind, { seq: event.seq, ok: Boolean(data.ok), command: data.command ?? null, exit_code: data.exit_code ?? null, at: event.at ?? null })
          break
        case "run.ended":
          if (data.outcome !== "succeeded") break
          s.idleRuns = s.runUsedTool || s.runByPerson ? 0 : s.idleRuns + 1
          s.runByPerson = false
          if (s.idleRuns >= settings.idleRuns) out.push(loop(s, "no_progress", null, settings.idleRuns))
          break
        case "message.assistant":
          if (!settings.claims) break
          for (const claim of claimsIn(data.text)) {
            const result = verdict(s, claim.kind)
            const nudges = s.nudged.get(claim.kind) ?? 0
            if (result.verdict !== "confirmed" && nudges >= settings.claimNudges) continue
            if (result.verdict !== "confirmed") s.nudged.set(claim.kind, nudges + 1)
            out.push({ type: "claim", ...claim, ...result })
          }
          break
      }
      return out
    },
    forget: (session) => sessions.delete(session),
  }
}

// What ghost tells the model, in plain words. `step` is "redirect" for loops.
export function guardMessage(action) {
  if (action.type === "claim") {
    const what = { test: "the tests", build: "the build", lint: "the linter" }[action.kind]
    if (action.verdict === "unproven") {
      return `ghost: you said ${action.claim}, but ${what} did not run after your last edit${action.evidence?.command ? ` (last run: \`${action.evidence.command}\`)` : ""}. Run ${what} now and report the real result.`
    }
    return `ghost: you said ${action.claim}, but the last run failed (\`${action.evidence.command}\`, exit ${action.evidence.exit_code ?? "unknown"}). Fix it, or say plainly that it still fails.`
  }
  if (action.kind === "repeat_call") return `ghost: you have made the same ${action.tool} call with the same input ${action.count} times in a row. Repeating it will not change the result. Say in one line what you expected, then try a different approach, or stop and report what blocks you.`
  if (action.kind === "repeat_failure") return `ghost: ${action.tool} has failed the same way ${action.count} times in a row. Do not retry it unchanged: read the error, check your assumptions (paths, arguments, the file's current text), and change the call or the plan.`
  return `ghost: the last ${action.count} runs used no tools and changed no files. Take the next concrete step with a tool, or finish with a summary of what is done and what is left.`
}
