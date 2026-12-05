// Behaviour 6 (LAYER-SPEC A6): run the project's own fast checker on a file the model just changed and append the
// first errors to the tool result (tool `execute.after`, packages/plugin/src/promise/tool.ts:62-80).
//
// This is the only module that starts processes, and only these, with arguments as an array (no shell),
// cwd inside the working tree, a hard timeout that kills the process group it started, and nothing installed
// or fetched:
//   .py                     python3 -I -B -c <compile in memory> <file>   (py_compile's check without writing a .pyc)
//   .js .mjs .cjs           node --check <file>
//   .ts .tsx .mts .cts      <dir>/node_modules/.bin/tsc --noEmit -p <dir>, only when that local tsc and a
//                           tsconfig.json already exist in a folder between the file and the working tree root
// A checker that is not installed is skipped. A clean check adds nothing; a timeout adds nothing to the
// result and is said once on the run's stderr; an error list identical to the last one for that file is not repeated.

import { spawn } from "node:child_process"
import fs from "node:fs"
import path from "node:path"
import { appendText, hasTool, isInside, MARK, patchSections, resolveToolPath } from "./util.js"

const PY_CHECK = [
  "import sys",
  "p = sys.argv[1]",
  "try:",
  "    compile(open(p, 'rb').read(), p, 'exec', dont_inherit=True)",
  "except SyntaxError as e:",
  "    print(f'{e.filename}:{e.lineno}:{e.offset}: {type(e).__name__}: {e.msg}')",
  "    if e.text: print('    ' + e.text.rstrip())",
  "    sys.exit(1)",
  "except ValueError as e:",
  "    print(f'{p}: {type(e).__name__}: {e}')",
  "    sys.exit(1)",
].join("\n")
const JS = new Set([".js", ".mjs", ".cjs"])
const TS = new Set([".ts", ".tsx", ".mts", ".cts"])

export function findOnPath(name, envPath = process.env.PATH ?? "") {
  for (const dir of envPath.split(path.delimiter)) {
    if (!dir) continue
    const candidate = path.join(dir, name)
    try {
      fs.accessSync(candidate, fs.constants.X_OK)
      if (fs.statSync(candidate).isFile()) return candidate
    } catch {
      // Not here.
    }
  }
  return undefined
}

function executable(file) {
  try {
    fs.accessSync(file, fs.constants.X_OK)
    return true
  } catch {
    return false
  }
}

/** The nearest folder from the file up to the root with both a local tsc and a tsconfig.json. */
export function findTsProject(file, root) {
  let dir = path.dirname(file)
  while (isInside(root, dir)) {
    const tsc = path.join(dir, "node_modules", ".bin", "tsc")
    if (executable(tsc) && fs.existsSync(path.join(dir, "tsconfig.json"))) return { dir, tsc }
    if (dir === root) break
    const up = path.dirname(dir)
    if (up === dir) break
    dir = up
  }
  return undefined
}

// The child gets its own process group so a timeout can stop it and anything it started (a tsc wrapper
// script starts node), by that group's id only: never by name or pattern.
export function run(command, args, { cwd, timeoutMs }) {
  return new Promise((resolve) => {
    const group = process.platform !== "win32"
    let child
    try {
      child = spawn(command, args, {
        cwd,
        stdio: ["ignore", "pipe", "pipe"],
        detached: group,
        windowsHide: true,
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", NO_COLOR: "1", FORCE_COLOR: "0", CI: "1" },
      })
    } catch (error) {
      resolve({ code: 1, timedOut: false, missing: error?.code === "ENOENT", output: "" })
      return
    }
    let output = ""
    let timedOut = false
    let done = false
    const collect = (chunk) => {
      if (output.length < 1024 * 1024) output += chunk
    }
    const stop = () => {
      try {
        if (group) process.kill(-child.pid, "SIGKILL")
        else child.kill("SIGKILL")
      } catch {
        // Already gone.
      }
    }
    const finish = (result) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(result)
    }
    const timer = setTimeout(() => {
      timedOut = true
      stop()
      finish({ code: 1, timedOut: true, missing: false, output })
    }, timeoutMs)
    child.stdout.setEncoding("utf8").on("data", collect)
    child.stderr.setEncoding("utf8").on("data", collect)
    child.on("error", (error) => finish({ code: 1, timedOut, missing: error?.code === "ENOENT", output }))
    child.on("close", (code) => finish({ code: code ?? 1, timedOut, missing: false, output }))
    child.on("exit", (code) => {
      // Leave nothing of the check running once it has answered; its pipes then close.
      stop()
      setTimeout(() => finish({ code: code ?? 1, timedOut, missing: false, output }), 500)
    })
  })
}

export function checksFor(files, root, options, env = {}) {
  const which = env.findOnPath ?? findOnPath
  const checks = []
  const tsProjects = new Map()
  for (const file of files) {
    const ext = path.extname(file).toLowerCase()
    if (ext === ".py") {
      const python = which("python3")
      if (python) checks.push({ label: "python3 compile", command: python, args: ["-I", "-B", "-c", PY_CHECK, file], cwd: root, timeoutMs: options.timeoutMs, files: [file] })
    } else if (JS.has(ext)) {
      const node = which("node")
      if (node) checks.push({ label: "node --check", command: node, args: ["--check", file], cwd: root, timeoutMs: options.timeoutMs, files: [file] })
    } else if (TS.has(ext)) {
      const project = findTsProject(file, root)
      if (!project) continue
      const existing = tsProjects.get(project.dir)
      if (existing) existing.files.push(file)
      else {
        const check = { label: "tsc --noEmit", command: project.tsc, args: ["--noEmit", "-p", project.dir], cwd: project.dir, timeoutMs: options.tscTimeoutMs, files: [file] }
        tsProjects.set(project.dir, check)
        checks.push(check)
      }
    }
  }
  return checks
}

/** The first error lines worth showing. For tsc, only lines about the files just changed. */
export function firstErrors(check, output, root, maxLines) {
  let rows = output.split(/\r?\n/).filter((line) => line.trim() !== "")
  if (check.label.startsWith("tsc")) {
    const names = check.files.flatMap((file) => [path.relative(check.cwd, file), path.relative(root, file), file])
    const start = rows.findIndex((line) => names.some((name) => line.startsWith(name)))
    if (start === -1) return []
    rows = rows.slice(start).filter((line, index) => index === 0 || names.some((name) => line.startsWith(name)) || /^\s/.test(line))
  }
  return rows.slice(0, maxLines)
}

export function diagnostics(options, tools, host) {
  const base = (state) => state.cwd ?? host.root
  const runCheck = host.run ?? run

  return {
    async after(event, state) {
      if (event.status !== "completed") return
      const named = []
      if (hasTool(tools.edit, event.tool) || hasTool(tools.write, event.tool)) named.push(event.input?.path)
      else if (hasTool(tools.patch, event.tool)) {
        for (const section of patchSections(event.input?.patchText)) if (section.kind !== "delete") named.push(section.path)
      } else return
      const files = [
        ...new Set(
          named
            .map((name) => resolveToolPath(name, base(state)))
            .filter((file) => file && isInside(host.root, file) && fs.existsSync(file)),
        ),
      ].slice(0, options.maxFiles)
      const notes = []
      for (const check of checksFor(files, host.root, options, host)) {
        const outcome = await runCheck(check.command, check.args, { cwd: check.cwd, timeoutMs: check.timeoutMs })
        const key = `${check.label}\0${check.files.join("\0")}`
        if (outcome.timedOut) {
          host.notice(`diagnostics-timeout:${check.label}`, `${check.label} took longer than ${check.timeoutMs} ms and was stopped; its result is not shown.`)
          continue
        }
        if (outcome.missing) continue
        const errors = outcome.code === 0 ? [] : firstErrors(check, outcome.output, host.root, options.maxLines)
        // LAYER-SPEC A6: the same unchanged error list is not repeated.
        const seen = state.diagnostics ?? (state.diagnostics = new Map())
        if (errors.length === 0) {
          seen.delete(key)
          continue
        }
        if (seen.get(key) === errors.join("\n")) continue
        seen.set(key, errors.join("\n"))
        const shown = check.files.map((file) => path.relative(host.root, file) || file).join(", ")
        notes.push(`${MARK} ${check.label} found errors in ${shown}; fix them before moving on:\n${errors.join("\n")}`)
      }
      for (const note of notes) event.result = appendText(event.result, note)
    },
  }
}
