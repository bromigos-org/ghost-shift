// Behaviour 4 (LAYER-SPEC A4): a cap on what one tool result puts in front of the model.
//
// Runs in tool `execute.after` on completed calls and replaces `event.result.content`
// (packages/plugin/src/promise/tool.ts:62-80; copied back at packages/plugin/src/promise/adapter.ts:285-296;
// core builds the model's content from it at core/src/tool.ts:224-230). Size is estimated from
// LAYER-SPEC A4: caps are in characters, per tool type. Head and tail are kept, cut at line
// boundaries, with one line between them saying how much was left out and how to see more. Core's own limit
// (core/src/tool-output.ts:13-14, 50 KiB / 2,000 lines) still applies after this one.

import { contentOf, MARK } from "./util.js"

export function limitsFor(options, tool) {
  const own = options.perTool?.[tool] ?? {}
  const maxChars = Math.max(256, Math.floor(Number(own.maxChars ?? options.maxChars) || 48_000))
  const tailShare = Math.min(0.9, Math.max(0, Number(own.tailShare ?? options.tailShare) || 0))
  return { maxChars, tailShare }
}

export function cut(text, maxChars, tailShare) {
  if (text.length <= maxChars) return text
  const tailBudget = Math.floor(maxChars * tailShare)
  const headBudget = maxChars - tailBudget
  let headEnd = headBudget
  const headBreak = text.lastIndexOf("\n", headEnd)
  if (headBreak > headBudget * 0.8) headEnd = headBreak
  let tailStart = text.length - tailBudget
  const tailBreak = text.indexOf("\n", tailStart)
  if (tailBreak !== -1 && tailBreak < tailStart + tailBudget * 0.2) tailStart = tailBreak + 1
  if (tailBudget === 0) tailStart = text.length
  const removed = text.slice(headEnd, tailStart)
  const removedLines = removed.split("\n").length - 1
  const marker =
    `\n${MARK} left out ${removed.length} characters (${removedLines} lines) from the middle of this output; ` +
    `to see them, narrow the search (a more specific pattern or path), read a range with offset/limit, ` +
    `or pipe the command through head, tail or grep.\n`
  return text.slice(0, headEnd) + marker + text.slice(tailStart)
}

export function outputCap(options) {
  return {
    after(event) {
      if (event.status !== "completed" || !event.result) return
      const content = contentOf(event.result)
      const texts = content.filter((part) => part && part.type === "text" && typeof part.text === "string")
      const total = texts.reduce((sum, part) => sum + part.text.length, 0)
      const { maxChars, tailShare } = limitsFor(options, event.tool)
      if (total <= maxChars) return
      const joined = texts.map((part) => part.text).join("\n")
      const others = content.filter((part) => !texts.includes(part))
      event.result = {
        ...event.result,
        content: [{ type: "text", text: cut(joined, maxChars, tailShare) }, ...others],
      }
    },
  }
}
