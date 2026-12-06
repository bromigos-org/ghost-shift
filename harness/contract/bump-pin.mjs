// After the contract passed on `latest`: if that version is newer than the pin, move the pin.
//   node contract/bump-pin.mjs [--dry-run] <version that passed on latest>
// Prints the new version when the pin should move, and rewrites hosts.json unless --dry-run; prints
// nothing otherwise.

import fs from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

const hostsFile = path.join(path.dirname(fileURLToPath(import.meta.url)), "hosts.json")

export function newer(a, b) {
  const pa = a.split(/[.-]/).map(Number)
  const pb = b.split(/[.-]/).map(Number)
  for (let i = 0; i < 3; i++) if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) > (pb[i] || 0)
  return false
}

export function decide(report, hosts) {
  if (!report?.ok || report.channel !== "latest") return null
  if (!/^\d+\.\d+\.\d+$/.test(report.version)) return null
  return newer(report.version, hosts.pin) ? report.version : null
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  const dryRun = args.includes("--dry-run")
  const report = { ok: true, channel: "latest", version: String(args.find((arg) => arg !== "--dry-run") ?? "").trim() }
  const hosts = JSON.parse(fs.readFileSync(hostsFile, "utf8"))
  const version = decide(report, hosts)
  if (version) {
    if (!dryRun) fs.writeFileSync(hostsFile, `${JSON.stringify({ ...hosts, pin: version }, null, 2)}\n`)
    console.log(version)
  }
}
