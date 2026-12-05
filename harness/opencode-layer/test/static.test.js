// The plugin's own code: no network use of any kind, child processes only in the diagnostics
// module, no git push or commit, no dependencies.

import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")

function sources() {
  const out = []
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        if (entry.name !== "test" && entry.name !== "node_modules") walk(full)
      } else if (/\.(c|m)?js$/.test(entry.name)) out.push(full)
    }
  }
  walk(root)
  return out
}

const NETWORK = [
  /\bfetch\s*\(/,
  /["'](node:)?(http|https|http2|net|tls|dgram|dns)["']/,
  /\b(WebSocket|XMLHttpRequest|EventSource)\b/,
  /\bBun\.(connect|listen|serve)\b/,
  /\brequire\s*\(/,
  /\bimport\s*\(/,
]
const PROCESS = [/["'](node:)?child_process["']/, /(?<![.\w])(spawn|spawnSync|exec|execSync|execFile|execFileSync|fork)\s*\(/, /\bBun\.spawn/]
const GIT = [/\bgit\b[^\n]*\b(push|commit)\b/i, /["'](push|commit)["']/]

test("the plugin's code is found", () => {
  const files = sources().map((file) => path.relative(root, file)).sort()
  assert.ok(files.includes("server.js"))
  assert.ok(files.includes(path.join("lib", "diagnostics.js")))
})

test("no fetch, http, https, net, tls, dgram, dns, sockets or dynamic loading anywhere", () => {
  for (const file of sources()) {
    const text = fs.readFileSync(file, "utf8")
    for (const pattern of NETWORK) assert.doesNotMatch(text, pattern, `${path.relative(root, file)} matches ${pattern}`)
  }
})

test("child processes only in lib/diagnostics.js, and only the local checkers", () => {
  for (const file of sources()) {
    const text = fs.readFileSync(file, "utf8")
    const rel = path.relative(root, file)
    if (rel === path.join("lib", "diagnostics.js")) continue
    for (const pattern of PROCESS) assert.doesNotMatch(text, pattern, `${rel} matches ${pattern}`)
  }
  const diagnostics = fs.readFileSync(path.join(root, "lib", "diagnostics.js"), "utf8")
  assert.equal((diagnostics.match(/\bspawn\(/g) ?? []).length, 1, "one spawn site")
  assert.match(diagnostics, /import \{ spawn \} from "node:child_process"/)
  assert.doesNotMatch(diagnostics, /shell:\s*true/)
  const commands = [...diagnostics.matchAll(/which\("([^"]+)"\)/g)].map((match) => match[1]).sort()
  assert.deepEqual(commands, ["node", "python3"])
  assert.match(diagnostics, /node_modules", "\.bin", "tsc"/)
})

test("no git push or commit, no pull requests", () => {
  for (const file of sources()) {
    const text = fs.readFileSync(file, "utf8")
    for (const pattern of GIT) assert.doesNotMatch(text, pattern, `${path.relative(root, file)} matches ${pattern}`)
    assert.doesNotMatch(text, /\bgh\s+pr\b|pull request/i, path.relative(root, file))
  }
})

test("only node built-ins are imported; package.json has no dependencies", () => {
  for (const file of sources()) {
    const text = fs.readFileSync(file, "utf8")
    for (const match of text.matchAll(/^import [^"']*["']([^"']+)["']/gm)) {
      const spec = match[1]
      assert.ok(spec.startsWith("node:") || spec.startsWith("./") || spec.startsWith("../"), `${path.relative(root, file)} imports ${spec}`)
    }
  }
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"))
  for (const key of ["dependencies", "devDependencies", "peerDependencies", "optionalDependencies"]) assert.equal(pkg[key], undefined, key)
})
