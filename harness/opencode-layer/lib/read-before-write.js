// Behaviour 3 (LAYER-SPEC A3): read before overwrite.
//
// A `write` (core/src/tool/plugin/write.ts:15-23: `{ path, content }`) to a file that already exists
// is refused unless this session has read that file since it last changed. New files are always
// allowed. Refusing works by throwing from tool `execute.before`: the Promise adapter turns the
// throw into a Tool.Error that fails that one call before it runs
// (packages/plugin/src/promise/adapter.ts:265-284; core/src/plugin/hooks.ts:23).
//
// "Since it last changed" is the file's size and mtime when the session last read it (tool `read`,
// core/src/tool/plugin/read.ts:18-21) or last changed it itself (write, edit, patch): any other
// change in between (a formatter, a shell command, another process) means the model's picture is stale.

import path from "node:path"
import { hasTool, MARK, patchSections, resolveToolPath, statFile } from "./util.js"

export function readBeforeWrite(_options, tools, host) {
  const base = (state) => state.cwd ?? host.root

  const remember = (state, file) => {
    const stat = statFile(file)
    if (stat) state.reads.set(file, stat)
  }

  return {
    before(event, state) {
      if (!hasTool(tools.write, event.tool)) return
      const file = resolveToolPath(event.input?.path, base(state))
      if (!file) return
      const now = statFile(file)
      if (!now) return
      const known = state.reads.get(file)
      if (known && known.mtimeMs === now.mtimeMs && known.size === now.size) return
      const shown = path.relative(host.root, file) || file
      throw new Error(
        `${MARK} Not written: ${shown} already exists and this session has not read it since it last changed. ` +
          `Read it with the read tool first, then write the complete new content; for a small change, use edit instead.`,
      )
    },

    after(event, state) {
      if (event.status !== "completed") return
      if (hasTool(tools.read, event.tool) || hasTool(tools.write, event.tool) || hasTool(tools.edit, event.tool)) {
        const file = resolveToolPath(event.input?.path, base(state))
        if (file) remember(state, file)
        return
      }
      if (hasTool(tools.patch, event.tool)) {
        for (const section of patchSections(event.input?.patchText)) {
          const file = resolveToolPath(section.path, base(state))
          if (!file) continue
          if (section.kind === "delete") state.reads.delete(file)
          else remember(state, file)
        }
      }
    },
  }
}
