// bromigos opencode-layer: an OpenCode 2.4.3 server plugin for unattended runs on local open models.
//
// Loading. OpenCode resolves a configured local plugin directory to its `server` (else `index`) file
// (packages/plugin/src/host.ts:25-65, core/src/plugin/module.ts:107-129) and accepts a default export
// `{ id, setup }` with no import of @opencode/plugin needed (core/src/plugin/module.ts:81-94, 176-185;
// packages/plugin/src/promise/plugin.ts:66-73). Configure it with the v2 `plugins` key
// (packages/schema/src/config.ts:110, packages/schema/src/config/plugin.ts:6-14); an absolute or ./ path
// must be a directory (core/src/config/plugin/source.ts:117-160).
//
// Hooks used (all registered through the Promise API, packages/plugin/src/promise/registration.ts:10-19):
//   ctx.tool.hook("execute.before")         packages/plugin/src/promise/tool.ts:52-61   read before overwrite; remembers a file's old text for the comment check
//   ctx.tool.hook("execute.after")          packages/plugin/src/promise/tool.ts:62-80   every other tool-side behaviour
//   ctx.session.hook("context")             packages/plugin/src/promise/session.ts:40-43, 210   notes on tool calls whose JSON did not parse
//   ctx.event.subscribe({ types })          documented "Events" API (server plugin docs)        keep going while todos remain:
//                                           session.execution.succeeded marks idle (lib/idle-watch.js); this replaced
//                                           the undocumented session hook "experimental.idle"
//   ctx.session.synthetic(...)              packages/plugin/src/promise/session.ts:225-245 (protocol/src/groups/session.ts:458-488)

import { createLayer } from "./lib/layer.js"
import { createIdleWatch, runIdleWatch } from "./lib/idle-watch.js"

export const id = "bromigos.opencode-layer"

export default {
  id,
  setup: async (ctx) => {
    const layer = createLayer({
      options: ctx.options,
      root: ctx.location?.directory,
      synthetic: (input) => ctx.session.synthetic(input),
    })
    const registrations = []
    if (layer.hooks.toolBefore) registrations.push(await ctx.tool.hook("execute.before", (event) => layer.toolBefore(event)))
    if (layer.hooks.toolAfter) registrations.push(await ctx.tool.hook("execute.after", (event) => layer.toolAfter(event)))
    if (layer.hooks.context) registrations.push(await ctx.session.hook("context", (event) => layer.context(event)))
    const controller = new AbortController()
    if (layer.hooks.idle) {
      const watch = createIdleWatch({ onIdle: (event) => layer.idle(event) })
      runIdleWatch((input) => ctx.event.subscribe(input), watch, { signal: controller.signal })
    }
    return async () => {
      controller.abort()
      for (const registration of registrations.splice(0)) await registration.dispose()
    }
  },
}
