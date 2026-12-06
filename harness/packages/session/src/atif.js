// Export a session's events as an ATIF trajectory (Agent Trajectory Interchange Format, Harbor RFC 0001).
// Each step keeps the ids of the events it came from in `extra.events`, so the export, the event stream
// and anything indexed from it share one set of ids. The session bundle (BROMI-1537) builds on this.
//
//   message.user          -> a "user" step
//   message.assistant     -> an "agent" step; the tool calls that follow it (tool.started) join that step
//   tool.finished         -> an observation result on the step that made the call
//   job.delegated         -> the call's observation names the child session (`subagent_trajectory_ref`)
//   everything else       -> a "system" step with the event in `extra` (permission asked and answered,
//                            questions, checks, state changes, handoffs, steers)
// Thinking is never in the stream, so it is never in the export.

export const ATIF_SCHEMA = "ATIF-v1.8"

const QUIET = new Set(["run.started", "model.picked"])

export function toAtif(events, { agent = { name: "ghost", version: "0" } } = {}) {
  const sorted = [...events].sort((a, b) => a.seq - b.seq)
  const session = sorted[0]?.session ?? null
  const started = sorted.find((event) => event.type === "session.started")
  const steps = []
  const byCall = new Map()
  let lastAgent = null
  const push = (step) => {
    step.step_id = steps.length + 1
    steps.push(step)
    return step
  }
  for (const event of sorted) {
    const base = { timestamp: event.at, extra: { events: [event.id], actor: event.actor ?? null } }
    if (event.type === "message.user") {
      push({ ...base, source: "user", message: event.data.text ?? "" })
      lastAgent = null
    } else if (event.type === "message.assistant") {
      lastAgent = push({ ...base, source: "agent", message: event.data.text ?? "", ...(started?.data?.model ? { model_name: started.data.model } : {}) })
    } else if (event.type === "tool.started") {
      if (!lastAgent) lastAgent = push({ ...base, source: "agent", message: "" })
      else lastAgent.extra.events.push(event.id)
      lastAgent.tool_calls ??= []
      lastAgent.tool_calls.push({ tool_call_id: event.data.call, function_name: event.data.tool, arguments: { summary: event.data.summary ?? "" } })
      byCall.set(event.data.call, lastAgent)
    } else if (event.type === "tool.finished" && byCall.has(event.data.call)) {
      const step = byCall.get(event.data.call)
      step.observation ??= { results: [] }
      step.observation.results.push({ source_call_id: event.data.call, content: event.data.ok ? event.data.summary ?? "" : `error: ${event.data.error ?? event.data.summary ?? ""}` })
      step.extra.events.push(event.id)
    } else if (event.type === "job.delegated" && lastAgent) {
      lastAgent.extra.events.push(event.id)
      lastAgent.extra.delegated ??= []
      lastAgent.extra.delegated.push({ child: event.data.child, job: event.data.job, model: event.data.model, subagent_trajectory_ref: event.data.child })
    } else if (!QUIET.has(event.type)) {
      push({ ...base, source: "system", message: event.type, extra: { ...base.extra, type: event.type, data: event.data } })
    }
  }
  return {
    schema_version: ATIF_SCHEMA,
    session_id: session,
    agent: { name: agent.name, version: agent.version, ...(started?.data?.model ? { model_name: started.data.model } : {}), extra: { job: started?.data?.job ?? null } },
    steps,
    extra: { source: "ghost-shift.session-event", last_event: sorted.at(-1)?.id ?? null },
  }
}
