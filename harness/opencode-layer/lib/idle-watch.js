// When a session goes idle, from OpenCode's documented public event stream.
//
// The layer used to wait on the session hook `experimental.idle`, which is not in OpenCode's documented
// hook list and may change shape. The documented event stream (server plugin docs, "Events":
// ctx.event.subscribe({ types })) reports `session.execution.succeeded` when a session finishes a run with
// no error or stop. A synthetic message sent after it starts the agent again (`session.synthetic`: "Starts
// the agent unless resume is false"), so the continuation still works, one run later.
//
// The hook also listed the session's own background work. Here that list is rebuilt from the same stream:
// a child session (from `session.created` with a parentID) that is executing, and a shell between
// `session.shell.started` and `session.shell.ended`. When that work finishes it wakes the session, whose
// next `succeeded` brings us back here.

export const IDLE_EVENT_TYPES = [
  "session.created",
  "session.deleted",
  "session.execution.started",
  "session.execution.succeeded",
  "session.execution.failed",
  "session.execution.interrupted",
  "session.shell.started",
  "session.shell.ended",
]

export function createIdleWatch({ onIdle }) {
  const parentOf = new Map() // child session -> parent session
  const running = new Set() // sessions executing now
  const shells = new Map() // shell key -> { sessionID, shellID, command }

  const shellKey = (data) => `${data.sessionID}:${data.shell?.id ?? data.shell?.shellID ?? JSON.stringify(data.shell ?? null)}`

  function background(sessionID) {
    const work = []
    for (const [child, parent] of parentOf) if (parent === sessionID && running.has(child)) work.push({ kind: "subagent", sessionID, childID: child })
    for (const shell of shells.values()) if (shell.sessionID === sessionID) work.push({ kind: "shell", ...shell })
    return work
  }

  async function handle(event) {
    const data = event?.data ?? {}
    const sessionID = data.sessionID
    if (!sessionID) return
    switch (event.type) {
      case "session.created":
        if (data.parentID) parentOf.set(sessionID, data.parentID)
        return
      case "session.deleted":
        parentOf.delete(sessionID)
        running.delete(sessionID)
        return
      case "session.execution.started":
        running.add(sessionID)
        return
      case "session.execution.failed":
      case "session.execution.interrupted":
        running.delete(sessionID)
        return
      case "session.shell.started":
        shells.set(shellKey(data), { sessionID, shellID: data.shell?.id, command: data.shell?.command })
        return
      case "session.shell.ended":
        shells.delete(shellKey(data))
        return
      case "session.execution.succeeded":
        running.delete(sessionID)
        await onIdle({ sessionID, background: background(sessionID) })
        return
    }
  }

  return { types: IDLE_EVENT_TYPES, handle }
}

// Runs the watch on a host's event stream until `signal` aborts. Errors in one event never end the loop.
export function runIdleWatch(subscribe, watch, { signal, log = () => {} } = {}) {
  return (async () => {
    try {
      for await (const event of subscribe({ types: watch.types, signal })) {
        try {
          await watch.handle(event)
        } catch (error) {
          log("idle watch: event failed", { type: event?.type, error: String(error?.message ?? error) })
        }
      }
    } catch (error) {
      if (!signal?.aborted) log("idle watch: event stream ended", { error: String(error?.message ?? error) })
    }
  })()
}
