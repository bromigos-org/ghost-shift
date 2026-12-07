// One hub per ghost process and events folder. OpenCode loads a plugin instance per location (folder), but
// the event stream, the session log and the control socket belong to the process: the hub subscribes to
// the event stream once, through one attached instance, and serves the control socket once.

import { createEventLog, jsonlSink } from "../../../packages/session/src/index.js"
import { controlPaths, createControl, isLive, makeForwarder, sessionInfo, startControlServer } from "../../../packages/control/src/index.js"
import { createOpenCodeEngine } from "./engine.js"
import { createFallover, FALLOVER_EVENTS } from "./fallover.js"
import { createGuardRunner } from "./guard.js"
import { createTranslator, SUBSCRIBED } from "./translate.js"

const HUBS = Symbol.for("ghost-shift.harness.hubs")
export const VERSION = "0.2.0"

export function hubFor(options, { applySteer, tool }) {
  const hubs = (globalThis[HUBS] ??= new Map())
  // Hubs are shared by events folder; an instance with no folder (tests, custom sinks) gets its own.
  const key = options.events ? `events:${options.events}` : Symbol("hub")
  if (!hubs.has(key)) hubs.set(key, createHub(options, { applySteer, tool, forget: () => hubs.delete(key) }))
  return hubs.get(key)
}

function createHub(options, { applySteer, tool, forget }) {
  const instances = [] // { ctx, live: () => Map }
  const provider = options.provider ?? "lab"
  const log = createEventLog({ sinks: [...(options.events ? [jsonlSink(options.events)] : []), ...(options.sinks ?? [])] })
  let control = null
  let subscription = null
  const hub = {
    log,
    provider,
    tool,
    ctx: () => instances[0]?.ctx,
    live: () => instances[0]?.live() ?? new Map(),
    ctxFor: (folder) => (instances.find((instance) => folder && instance.ctx.location?.directory === folder) ?? instances[0]).ctx,
    applySteer: (steer) => applySteer(hub.ctx(), steer, { provider, log }),
    engineSocket: () => control?.engineSocket ?? null,
    async ownedElsewhere(session) {
      const socket = options.events ? sessionInfo(options.events, session)?.engine?.socket : null
      return Boolean(socket && socket !== control?.engineSocket && (await isLive(socket)))
    },
  }
  hub.translator = createTranslator({
    log,
    sessionInfo: async (sessionID) => {
      const info = await hub.ctx()?.session.get({ sessionID })
      return info?.data ?? info
    },
    engine: () => ({ name: "opencode", version: hub.ctx()?.app?.version ?? null, pid: process.pid, socket: hub.engineSocket() }),
  })

  // A session whose plan runs out moves to the next model (lib/fallover.js); on unless `fallover: false`.
  const falloverOn = options.fallover !== false && options.fallover?.enabled !== false
  hub.fallover = falloverOn
    ? createFallover({
        ctx: hub.ctx,
        provider,
        log,
        translator: hub.translator,
        liveModel: (agent) => hub.live().get(agent)?.model ?? null,
        available: () => instances[0]?.routes?.() ?? null,
        engines: () => new Set(options.engines ?? []),
        models: options.models ?? {},
        options: typeof options.fallover === "object" ? options.fallover : {},
      })
    : null
  // The loop guard and claim checks (lib/guard.js); on unless `guard: false`.
  hub.guard =
    options.guard === false || options.guard?.enabled === false
      ? null
      : createGuardRunner({
          ctx: hub.ctx,
          provider,
          log,
          translator: hub.translator,
          fallover: hub.fallover,
          available: () => instances[0]?.routes?.() ?? null,
          engines: () => new Set(options.engines ?? []),
          models: options.models ?? {},
          options: typeof options.guard === "object" ? options.guard : {},
        })
  const types = [...new Set([...SUBSCRIBED, ...(hub.fallover ? FALLOVER_EVENTS : [])])]

  const subscribe = () => {
    subscription?.abort()
    const first = instances[0]
    if (!first || !(options.events || options.sinks || hub.fallover || hub.guard)) return
    const controller = new AbortController()
    subscription = controller
    ;(async () => {
      for await (const event of first.ctx.event.subscribe({ types, signal: controller.signal })) {
        if (SUBSCRIBED.includes(event.type)) await hub.translator.handle(event).catch(() => {})
        if (hub.fallover) await hub.fallover.handle(event).catch((error) => console.error(`ghost: plan fallover: ${error.message}`))
      }
    })().catch(() => {})
  }

  const startControl = async () => {
    const paths = options.control === false || !options.events ? null : controlPaths(options.controlEnv ?? process.env)
    if (!paths) return
    const engine = createOpenCodeEngine({ hub })
    let serving = null
    const forward = (...args) => serving.forward(...args)
    const protocol = createControl({ engine, eventsDir: options.events, version: VERSION, forward })
    try {
      control = await startControlServer({ paths, control: protocol })
      serving = { forward: makeForwarder({ eventsDir: options.events, enginesDir: paths.engines, ownSocket: control.engineSocket }) }
    } catch (error) {
      control = null
      console.error(`ghost: control socket off: ${error.message}`)
    }
  }
  let controlStarted = null

  hub.attach = async (instance) => {
    instances.push(instance)
    if (instances.length === 1) {
      controlStarted ??= startControl()
      await controlStarted
      subscribe()
    }
    return async () => {
      const index = instances.indexOf(instance)
      if (index >= 0) instances.splice(index, 1)
      if (index === 0) subscribe()
      if (instances.length === 0) {
        subscription?.abort()
        hub.fallover?.close()
        hub.guard?.close()
        await control?.close()
        control = null
        controlStarted = null
        forget()
      }
    }
  }
  return hub
}
