// Behaviour 1 (LAYER-SPEC A1): keep going while the model's own todo list has open items.
//
// The todo list is whatever the model last sent to `todowrite` (core/src/tool/plugin/todo.ts:12-22:
// `{ todos: [{ content, status }] }`, status pending | in_progress | completed | cancelled), seen in
// tool `execute.after`. When the session is about to go idle, OpenCode runs the session hook
// `experimental.idle` (packages/plugin/src/promise/session.ts:202-205, triggered at
// core/src/session/runner/llm.ts:188), and a synthetic message admitted there runs in the same
// execution instead of the session going idle (packages/plugin/src/README.md:126-133). That hook
// warns a plugin that always admits input must bound its own loop, so this one stops after
// `maxIdleWithoutProgress` idles in a row with nothing done, or `maxInjections` in total.

import { hasTool, MARK } from "./util.js"

const OPEN = new Set(["pending", "in_progress"])

export function todoContinuation(options, tools, host) {
  return {
    after(event, state) {
      // Any finished tool call is progress; a todowrite also replaces the list we watch.
      state.progress = true
      if (event.status !== "completed" || !hasTool(tools.todo, event.tool)) return
      const todos = todosOf(event)
      if (todos) state.todos = todos
    },

    async idle(event, state) {
      if (state.stopped) return
      // The session's own shells and subagents wake it when they finish, and this hook runs
      // again then (packages/plugin/src/promise/session.ts:190-201); nothing to add meanwhile.
      const waiting = (event.background ?? []).some((work) => work && work.sessionID === event.sessionID)
      if (waiting) return
      const open = state.todos.filter((todo) => OPEN.has(todo.status))
      if (open.length === 0) {
        state.idleWithoutProgress = 0
        state.progress = false
        return
      }
      state.idleWithoutProgress = state.progress ? 0 : state.idleWithoutProgress + 1
      state.progress = false
      if (state.idleWithoutProgress >= options.maxIdleWithoutProgress || state.injections >= options.maxInjections) {
        state.stopped = true
        const why =
          state.injections >= options.maxInjections
            ? `${state.injections} reminders sent, the most allowed`
            : `${state.idleWithoutProgress} idles in a row with nothing done`
        host.notice(
          `todo-stop:${event.sessionID}`,
          `stopped reminding about ${open.length} open todo${open.length === 1 ? "" : "s"} (${why}); the run may end with them open.`,
        )
        host.log("todo continuation stopped", {
          sessionID: event.sessionID,
          injections: state.injections,
          idleWithoutProgress: state.idleWithoutProgress,
        })
        return
      }
      state.injections += 1
      await host.synthetic({
        sessionID: event.sessionID,
        text: continuationText(open, options.maxListed),
        description: `${MARK} continue: ${open.length} open todo${open.length === 1 ? "" : "s"}`,
        metadata: { source: "opencode-layer", kind: "todo-continuation", injection: state.injections },
      })
    },
  }
}

function todosOf(event) {
  const candidates = [event.input?.todos, event.result?.metadata?.todos, event.result?.output?.todos]
  const list = candidates.find(Array.isArray)
  if (!list) return undefined
  return list
    .filter((todo) => todo && typeof todo === "object")
    .map((todo) => ({ content: String(todo.content ?? ""), status: String(todo.status ?? "pending") }))
}

export function continuationText(open, maxListed = 12) {
  const shown = open.slice(0, maxListed)
  const more = open.length - shown.length
  return [
    "continue: these todos are still open:",
    ...shown.map((todo) => `- [${todo.status.replace("_", " ")}] ${todo.content}`),
    ...(more > 0 ? [`- …and ${more} more`] : []),
    "Work on the next one now. Mark each one completed in the todo list as soon as it is done. If one cannot be done, mark it cancelled and say why.",
  ].join("\n")
}
