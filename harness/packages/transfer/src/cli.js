// `ghost import`, `ghost export` and `ghost bundles`.
//
//   ghost import <session file> --company <name> [--from claude-code|codex] [--to ghost|claude-code|codex]
//                [--folder <dir>] [--ask <text>]
//       Reads a Claude Code or Codex session file, saves a scrubbed bundle for the company, and opens it in
//       the target: a new ghost session in ASK mode (default; needs a running ghost), or a session Claude
//       Code or Codex resumes.
//   ghost export <ghost session id | bundle id> --company <name> --to claude-code|codex [--folder <dir>]
//       The same out of ghost: its own event log (or a saved bundle) to a session the other tool resumes.
//   ghost bundles --company <name>       the company's saved bundles
//
// --codex-provider <id> names the model provider your Codex uses, when it is not "openai": Codex resumes a
// session only on the provider it started with.
//
// The company also comes from GHOST_COMPANY. Bundles live in $XDG_STATE_HOME/ghost-shift/bundles/<company>/.

import path from "node:path"
import { bundleStore, leftoverSecrets, makeBundle } from "./bundle.js"
import { readGhost, readSession, TOOLS } from "./read.js"
import { toClaudeCode, toCodex, toGhostText } from "./write.js"

export function parseArgs(args) {
  const positional = []
  const flags = {}
  for (let i = 0; i < args.length; i++) {
    if (args[i].startsWith("--")) flags[args[i].slice(2)] = args[i + 1]?.startsWith("--") || args[i + 1] === undefined ? true : args[++i]
    else positional.push(args[i])
  }
  return { positional, flags }
}

const OUT = { "claude-code": toClaudeCode, codex: toCodex }

// env: { stateHome, cwd, company, startSession(params) -> { session }, log, error }
export async function transfer(command, args, env) {
  const { positional, flags } = parseArgs(args)
  const company = flags.company ?? env.company
  const store = bundleStore(path.join(env.stateHome, "ghost-shift", "bundles"))
  const fail = (message) => (env.error(`ghost: ${message}`), 2)
  if (!company || company === true) return fail("name the company (--company or GHOST_COMPANY); each company's sessions stay separate")

  if (command === "bundles") {
    for (const id of store.list(company)) env.log(id)
    return 0
  }

  const target = flags.to ?? (command === "import" ? "ghost" : null)
  const folder = path.resolve(flags.folder && flags.folder !== true ? flags.folder : env.cwd)
  if (!positional[0]) return fail(`usage: ghost ${command} <${command === "import" ? "session file" : "session or bundle id"}> --company <name> --to <tool>`)
  if (!["ghost", ...Object.keys(OUT)].includes(target)) return fail(`--to is ${command === "import" ? "ghost, " : ""}claude-code or codex`)

  let bundle
  if (command === "import") {
    if (flags.from && !TOOLS.includes(flags.from)) return fail(`--from is ${TOOLS.join(", ")}`)
    bundle = makeBundle(readSession(path.resolve(positional[0]), flags.from), { company })
  } else if (command === "export") {
    bundle = positional[0].startsWith("bnd_")
      ? store.load(company, positional[0])
      : makeBundle(readGhost(path.join(env.stateHome, "ghost-shift", "sessions"), positional[0]), { company })
    if (target === "ghost") return fail("export goes to claude-code or codex")
  } else return fail(`unknown command ${command}`)

  const left = leftoverSecrets(bundle)
  if (left.length) return fail(`not written: ${left.join("; ")}`)
  const saved = store.save(bundle)
  env.log(`bundle ${bundle.id} (${bundle.trajectory.steps.length} steps from ${bundle.source.tool}) saved to ${saved}`)

  if (target === "ghost") {
    const started = await env.startSession({ folder, job: "lead", mode: "ask", title: `Imported from ${bundle.source.tool}`, text: toGhostText(bundle, flags.ask && flags.ask !== true ? flags.ask : undefined) })
    env.log(`ghost session ${started.session} started in ASK mode with the brief and the history`)
    return 0
  }
  const written = OUT[target](bundle, { cwd: folder, ...(typeof flags["codex-provider"] === "string" ? { modelProvider: flags["codex-provider"] } : {}) })
  env.log(`${written.file}\nresume with: cd ${folder} && ${written.resume}`)
  return 0
}
