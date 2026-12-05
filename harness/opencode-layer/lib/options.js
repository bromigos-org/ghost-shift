// Plugin options. OpenCode hands a plugin its config entry's `options` as `ctx.options`
// (core/src/plugin/module.ts:164, packages/plugin/src/promise/plugin.ts:30).
// Each behaviour takes `false` (off), `true` (on, defaults) or an object (on, with overrides).

export const DEFAULTS = Object.freeze({
  todoContinuation: { maxIdleWithoutProgress: 3, maxInjections: 5, maxListed: 12 },
  editRecovery: {},
  readBeforeWrite: {},
  // LAYER-SPEC A4: caps in characters by tool type; search and listing lowest, shell and reads higher.
  // 48,000 characters is about 12k tokens at ~4 characters a token.
  outputCap: {
    maxChars: 48_000,
    tailShare: 0.3,
    perTool: {
      grep: { maxChars: 12_000, tailShare: 0.1 },
      glob: { maxChars: 10_000, tailShare: 0.1 },
      shell: { maxChars: 24_000, tailShare: 0.6 },
      read: { tailShare: 0.2 },
    },
  },
  commentCheck: { maxListed: 8 },
  diagnostics: { timeoutMs: 10_000, tscTimeoutMs: 30_000, maxLines: 12, maxFiles: 5 },
  // Tool names as OpenCode 2.4.3 registers them (core/src/tool/plugin/*.ts `export const name`).
  tools: {
    read: ["read"],
    write: ["write"],
    edit: ["edit"],
    patch: ["patch"],
    todo: ["todowrite"],
    cd: ["cd"],
  },
})

const BEHAVIOURS = ["todoContinuation", "editRecovery", "readBeforeWrite", "outputCap", "commentCheck", "diagnostics"]

export function resolveOptions(raw) {
  const input = raw && typeof raw === "object" ? raw : {}
  const out = { tools: { ...DEFAULTS.tools } }
  if (input.tools && typeof input.tools === "object") {
    for (const [key, value] of Object.entries(input.tools)) {
      if (Array.isArray(value)) out.tools[key] = value.map(String)
    }
  }
  for (const name of BEHAVIOURS) {
    const given = input[name]
    const enabled = given !== false
    const overrides = given && typeof given === "object" ? given : {}
    const base = DEFAULTS[name]
    const merged = { ...base, ...overrides, enabled }
    if (name === "outputCap") {
      merged.perTool = { ...base.perTool }
      // A lower global cap from the config also lowers the built-in per-tool caps it does not name.
      if (overrides.maxChars !== undefined) {
        for (const [tool, value] of Object.entries(merged.perTool)) {
          if (value.maxChars !== undefined) merged.perTool[tool] = { ...value, maxChars: Math.min(value.maxChars, Number(overrides.maxChars)) }
        }
      }
      for (const [tool, value] of Object.entries(overrides.perTool ?? {})) {
        merged.perTool[tool] = { ...(base.perTool[tool] ?? {}), ...(value ?? {}) }
      }
    }
    out[name] = merged
  }
  out.debug = input.debug === true
  return out
}
