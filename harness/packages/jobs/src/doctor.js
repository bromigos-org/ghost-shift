// `doctor --models`: every job (and Builder lane) with the model it would run on right now.

import { resolveAll } from "./routing.js"

// gateway: { checked: boolean, models: string[] | null, error?: string }
// models: the config's role -> model id map; chains: the config's own chains
export function doctorModels({ gateway = { checked: false, models: null }, engines = new Set(), models = {}, chains = {} } = {}) {
  const available = gateway.checked && gateway.models ? new Set(gateway.models) : null
  const rows = resolveAll({ available, engines, models, chains })
  return { gateway, engines: [...engines], models, rows, unavailable: rows.filter((row) => row.unavailable).map((row) => row.address) }
}

export function formatDoctor(report) {
  const out = []
  const g = report.gateway
  out.push(
    g.checked
      ? g.error
        ? `gateway: not reachable (${g.error}); live picks below assume every route answers`
        : `gateway: ${g.models.length} ${g.models.length === 1 ? "model answers" : "models answer"}`
      : "gateway: not checked (set the gateway URL and key to check live routes)",
  )
  out.push(`child engines: ${report.engines.length ? report.engines.join(", ") : "none on this host (CC: rungs are skipped)"}`)
  out.push("")
  const header = ["JOB", "LIVE MODEL", "VIA", "STRICT", "CHAIN"]
  const body = report.rows.map((row) => [
    row.address,
    row.unavailable ? "unavailable" : row.model,
    row.unavailable ? "-" : row.engine,
    row.strict ? "yes" : "",
    row.chain.map((rung) => (report.models?.[rung] ? `${rung} (${report.models[rung]})` : rung)).join(" > ") + (row.firstPass ? `  (first pass: ${row.firstPass.model}, ${row.firstPass.may} only)` : ""),
  ])
  const widths = header.map((_, i) => Math.max(header[i].length, ...body.map((cells) => cells[i].length)))
  for (const cells of [header, ...body]) out.push(cells.map((cell, i) => (i === cells.length - 1 ? cell : cell.padEnd(widths[i]))).join("  "))
  if (report.unavailable.length) out.push("", `unavailable now: ${report.unavailable.join(", ")}`)
  return out.join("\n")
}
