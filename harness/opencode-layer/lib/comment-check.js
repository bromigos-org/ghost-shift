// Behaviour 5 (LAYER-SPEC A5): flag new comments that narrate the change instead of explaining the code.
//
// LAYER-SPEC A5. After a completed edit, write or patch (tool `execute.after`, packages/plugin/src/promise/tool.ts:62-80),
// the lines the call added are scanned for comments. Comments that read like a change log
// ("added …", "now uses …", "was changed", "as requested") or that only restate the next line
// ("// return result" above `return result`) are listed in a note appended to the tool result, asking
// the model to remove them. The call itself is never blocked, and each comment is raised at most once
// per session, so a comment the model keeps on purpose is not nagged about again.
//
// Written for this layer; the idea of a comment checker comes from oh-my-openagent (ideas only, no code).

import path from "node:path"
import { appendText, hasTool, lines, MARK, newLines, patchSections, readSmall, resolveToolPath } from "./util.js"

const SLASH = new Set(
  "js mjs cjs jsx ts tsx mts cts c h cc cpp cxx hpp hh cs java kt kts go rs swift scala php dart zig proto groovy gradle css scss less vue svelte".split(
    " ",
  ),
)
const HASH = new Set("py pyi sh bash zsh fish rb pl pm r yaml yml toml ps1 nix tf hcl cmake mk ex exs jl coffee cr nim".split(" "))
const DASH = new Set("sql lua hs elm".split(" "))
const MARKUP = new Set("html htm xml svg".split(" "))

export function styleFor(file) {
  const base = path.basename(file).toLowerCase()
  if (base === "makefile" || base === "dockerfile" || base.endsWith(".dockerfile") || base === "cmakelists.txt") return "hash"
  const ext = path.extname(base).slice(1)
  if (SLASH.has(ext)) return "slash"
  if (HASH.has(ext)) return "hash"
  if (DASH.has(ext)) return "dash"
  if (MARKUP.has(ext)) return "markup"
  return undefined
}

function quotesBalanced(text) {
  for (const quote of ['"', "'", "`"]) {
    if ((text.split(quote).length - 1) % 2 !== 0) return false
  }
  return true
}

function trailing(line, token) {
  let from = 0
  while (true) {
    const at = line.indexOf(token, from)
    if (at <= 0) return undefined
    const before = line.slice(0, at)
    if (/\s$/.test(before) && before.trim() !== "" && quotesBalanced(before) && !line.slice(at - 1, at + token.length + 1).includes(":/")) {
      return { text: line.slice(at + token.length).trim(), code: before.trim() }
    }
    from = at + token.length
  }
}

/** The comment on a line, if any: `{ text, code }`, where `code` is what precedes a trailing comment. */
export function commentOf(line, style) {
  const trimmed = line.trim()
  if (!trimmed) return undefined
  if (style === "slash") {
    // Doc comments (/** … */ blocks and their * lines, /// and //!) document an API; LAYER-SPEC A5 leaves them alone.
    if (trimmed.startsWith("///") || trimmed.startsWith("//!") || trimmed.startsWith("/**") || trimmed.startsWith("*")) return undefined
    if (trimmed.startsWith("//")) return { text: trimmed.replace(/^\/\/+\s*/, ""), code: "" }
    if (trimmed.startsWith("/*")) return { text: trimmed.replace(/^\/\*+|\*+\/$/g, "").trim(), code: "" }
    return trailing(line, "//")
  }
  if (style === "hash") {
    if (trimmed.startsWith("#!")) return undefined
    if (trimmed.startsWith("#")) return { text: trimmed.replace(/^#+\s*/, ""), code: "" }
    return trailing(line, "#")
  }
  if (style === "dash") {
    if (trimmed.startsWith("--")) return { text: trimmed.replace(/^-+\s*/, ""), code: "" }
    return trailing(line, "--")
  }
  if (style === "markup") {
    const match = /<!--(.*?)(-->|$)/.exec(trimmed)
    if (match) return { text: match[1].trim(), code: trimmed.slice(0, match.index).trim() }
  }
  return undefined
}

// Tool and linter directives, licence headers and work markers are never narration.
const EXEMPT =
  /^(todo|fixme|hack|xxx|note|nb|warning|safety|invariant|eslint|prettier|biome|@ts-|ts-|istanbul|c8|noqa|type:|pylint|mypy|pyright|fmt:|isort|nolint|nosec|go:|#?region|#?endregion|spdx|copyright|\(c\)|©|@license|licen[cs]ed|all rights reserved|@flow|jshint|globals?\b|-\*-|@|<)/i
// A comment that gives a reason is doing its job, even if it opens like a change note.
const EXPLAINS =
  /\b(because|so that|otherwise|must|never|always|avoid|avoids|since|why|workaround|required|requires|needed|needs|ensures?|guarantees?|assumes?|is|are|unless|until|only|keep|keeps)\b/

const NARRATION = [
  {
    pattern:
      /^(added|changed|updated|modified|fixed|removed|deleted|replaced|refactored|renamed|moved|reworked|rewrote|rewritten|switched|tweaked|bumped|cleaned up|extracted|introduced|converted|migrated)\b/,
    reason: "narrates the change",
  },
  { pattern: /^new( (function|helper|method|class|code|logic|implementation|version|field|check|test))?\s*[:-]/, reason: "narrates the change" },
  {
    pattern:
      /(^now\b|\bnow (use|uses|return|returns|handle|handles|call|calls|check|checks|support|supports|accept|accepts|read|reads|write|writes|does|has|works|take|takes|pass|passes|send|sends|skip|skips|ignore|ignores|throw|throws|raise|raises|log|logs|include|includes)\b)/,
    reason: "describes what changed ('now …')",
  },
  { pattern: /\b(was|were|has been|have been|got) (added|changed|updated|modified|fixed|removed|moved|renamed|replaced|refactored)\b/, reason: "narrates the change" },
  {
    pattern: /^(this|the following) (function|method|class|helper|code|block|line|lines|loop|variable|constant|component|module)\b/,
    reason: "restates what the code is",
    short: true,
  },
]
const CHANGELOG = /(\bas requested\b|\bper (the |your )?(request|ticket|issue|instructions|review|feedback)\b|\b(old|new) code\b|^(change|fix|edit|step)\s*\d*\s*:)/

const STOP = new Set("a an the to of and or for in on at with from by it this that then here".split(" "))

function words(text) {
  return text
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean)
}

/** Why this comment text should go, or undefined if it may stay. */
export function classify(text, nextCode = "") {
  const clean = text.trim().replace(/^[-–—:*\s]+/, "")
  if (!clean || !/[a-z]/i.test(clean) || EXEMPT.test(clean)) return undefined
  const lower = clean.toLowerCase()
  if (CHANGELOG.test(lower)) return "narrates the change"
  const explains = EXPLAINS.test(lower)
  for (const rule of NARRATION) {
    if (!rule.pattern.test(lower)) continue
    if (explains) return undefined
    if (rule.short && lower.split(/\s+/).length > 10) continue
    return rule.reason
  }
  const said = words(clean).filter((word) => !STOP.has(word))
  if (nextCode && said.length > 0 && said.length <= 6 && !explains) {
    const code = new Set(words(nextCode))
    if (said.every((word) => code.has(word))) return "restates the next line"
  }
  return undefined
}

/** Flagged comments among `added` indexes of `after`: `[{ raw, text, reason }]`. */
export function findNarration(after, addedIndexes, style) {
  const found = []
  for (const index of addedIndexes) {
    const raw = after[index]
    if (typeof raw !== "string") continue
    const comment = commentOf(raw, style)
    if (!comment) continue
    let next = comment.code
    if (!next) {
      for (let at = index + 1; at < after.length; at++) {
        const line = after[at]
        if (line === null || line === undefined) break
        if (!line.trim()) continue
        if (commentOf(line, style) && !commentOf(line, style).code) continue
        next = line
        break
      }
    }
    const reason = classify(comment.text, next)
    if (reason) found.push({ raw, text: comment.text, reason })
  }
  return found
}

export function commentCheck(options, tools, host) {
  const base = (state) => state.cwd ?? host.root

  return {
    before(event, state) {
      if (!hasTool(tools.write, event.tool)) return
      const file = resolveToolPath(event.input?.path, base(state))
      if (!file || !styleFor(file)) return
      state.before.set(event.id, readSmall(file) ?? "")
      if (state.before.size > 64) state.before.delete(state.before.keys().next().value)
    },

    after(event, state) {
      const previous = state.before.get(event.id)
      state.before.delete(event.id)
      if (event.status !== "completed") return
      const changes = changesOf(event, previous, tools)
      const notes = []
      for (const change of changes) {
        const file = resolveToolPath(change.path, base(state))
        if (!file) continue
        const style = styleFor(file)
        if (!style) continue
        const flagged = findNarration(change.after, change.added, style).filter((item) => {
          const key = `${file}\0${item.text}`
          if (state.flaggedComments.has(key)) return false
          state.flaggedComments.add(key)
          return true
        })
        if (flagged.length === 0) continue
        notes.push(noteFor(path.relative(host.root, file) || file, flagged, lineNumbers(file, flagged), options.maxListed))
      }
      if (notes.length === 0) return
      for (const note of notes) event.result = appendText(event.result, note)
    },
  }
}

function changesOf(event, previous, tools) {
  const input = event.input ?? {}
  if (hasTool(tools.edit, event.tool)) {
    const after = lines(input.newString)
    return [{ path: input.path, after, added: newLines(lines(input.oldString), after) }]
  }
  if (hasTool(tools.write, event.tool)) {
    const after = lines(input.content)
    return [{ path: input.path, after, added: newLines(lines(previous ?? ""), after) }]
  }
  if (hasTool(tools.patch, event.tool)) {
    return patchSections(input.patchText)
      .filter((section) => section.kind !== "delete")
      .map((section) => {
        // Hunks are separated by null so a comment's "next line" never crosses into another hunk.
        const plain = section.after.map((line) => (line === null ? "" : line))
        const added = newLines(section.removed, plain).filter((index) => section.after[index] !== null)
        return { path: section.path, after: section.after, added }
      })
  }
  return []
}

function lineNumbers(file, flagged) {
  const content = readSmall(file)
  if (content === undefined) return flagged.map(() => undefined)
  const fileLines = lines(content)
  const used = new Set()
  return flagged.map((item) => {
    for (let index = 0; index < fileLines.length; index++) {
      if (!used.has(index) && fileLines[index] === item.raw) {
        used.add(index)
        return index + 1
      }
    }
    return undefined
  })
}

function noteFor(file, flagged, numbers, maxListed = 8) {
  const shown = flagged.slice(0, maxListed).map((item, index) => {
    const where = numbers[index] ? `line ${numbers[index]}: ` : ""
    return `- ${where}${item.raw.trim()}  (${item.reason})`
  })
  const more = flagged.length - shown.length
  return [
    `${MARK} Comment check for ${file}: these new comments describe the edit rather than the code. Remove them, or rewrite each to say why the code is this way. Asked once per comment.`,
    ...shown,
    ...(more > 0 ? [`- …and ${more} more like these`] : []),
  ].join("\n")
}
