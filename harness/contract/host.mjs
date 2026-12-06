// Installs one OpenCode 2 build into the harness's own folder (never system-wide) and returns its binary.
//
//   node contract/host.mjs pin|latest|dev|<version>     prints the version and the binary's path
//
// Only the platform package (@opencode/cli-<os>-<arch>) is fetched, with install scripts off; npm checks
// the registry's integrity hash. Builds land in $XDG_CACHE_HOME/ghost-shift/hosts/<version>/ (outside the
// repository) and are reused.

import { execFileSync } from "node:child_process"
import fs from "node:fs"
import path from "node:path"
import os from "node:os"
import { fileURLToPath } from "node:url"

const here = path.dirname(fileURLToPath(import.meta.url))
export const HARNESS = path.resolve(here, "..")
export const CACHE = path.join(process.env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache"), "ghost-shift")
export const HOSTS = JSON.parse(fs.readFileSync(path.join(here, "hosts.json"), "utf8"))

export function platformPackage() {
  const os = { linux: "linux", darwin: "darwin", win32: "windows" }[process.platform]
  const arch = { x64: "x64", arm64: "arm64" }[process.arch]
  if (!os || !arch) throw new Error(`no OpenCode build for ${process.platform}/${process.arch}`)
  return `${HOSTS.package}-${os}-${arch}`
}

export function resolveVersion(channel) {
  if (channel === "pin") return HOSTS.pin
  if (/^\d+\.\d+\.\d+([-.].+)?$/.test(channel)) return channel
  return execFileSync("npm", ["view", `${HOSTS.package}@${channel}`, "version"], { encoding: "utf8" }).trim()
}

export function installHost(channel, { root = path.join(CACHE, "hosts") } = {}) {
  const version = resolveVersion(channel)
  const prefix = path.join(root, version)
  const pkg = platformPackage()
  const binary = path.join(prefix, "node_modules", ...pkg.split("/"), "bin", process.platform === "win32" ? "opencode.exe" : "opencode")
  if (!fs.existsSync(binary)) {
    fs.mkdirSync(prefix, { recursive: true })
    execFileSync("npm", ["install", "--prefix", prefix, "--ignore-scripts", "--no-audit", "--no-fund", "--no-save", "--loglevel=error", `${pkg}@${version}`], { stdio: "inherit" })
  }
  if (!fs.existsSync(binary)) throw new Error(`installed ${pkg}@${version} but found no binary at ${binary}`)
  const reported = execFileSync(binary, ["--version"], { encoding: "utf8" }).trim()
  return { channel, version, binary, reported }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const host = installHost(process.argv[2] ?? "pin")
  console.log(`${host.version}\t${host.binary}`)
}
