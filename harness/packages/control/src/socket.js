// The control socket's transport: a Unix socket only the same user can reach, speaking newline-delimited
// JSON (one request or response per line, like Herdr's socket).
//
//   $XDG_RUNTIME_DIR/ghost-shift/control.sock        the one address clients use
//   $XDG_RUNTIME_DIR/ghost-shift/engines/<pid>.sock  each running ghost process's own socket
//
// Who can connect: the folder is 0700 and each socket 0600, both checked to belong to this user, so the
// kernel refuses any other user's connect(2) (root excepted, as for every file of the user). Node has no
// SO_PEERCRED, so the check is the file's owner and mode rather than the peer's uid; a client such as
// brodec-machine can check the same from its side (owner uid of the socket and of its folder).
//
// Several ghost processes can run at once (a TUI in each folder). The first one holds control.sock; it
// answers list and event requests for every session from the durable log, and hands acts on a session it
// does not run to the process that does, through that process's own socket. When the holder exits, the
// next process takes control.sock over within a few seconds.

import fs from "node:fs"
import net from "node:net"
import path from "node:path"
import { ControlError } from "./protocol.js"
import { sessionInfo } from "./store.js"

const MAX_LINE = 1 << 20
const MAX_SOCKET_PATH = 107

export function controlPaths(env = process.env) {
  const runtime = env.XDG_RUNTIME_DIR
  if (!runtime) return null
  const dir = path.join(runtime, "ghost-shift")
  return { dir, control: path.join(dir, "control.sock"), engines: path.join(dir, "engines") }
}

const ownedByMe = (stat) => typeof process.getuid !== "function" || stat.uid === process.getuid()

export function privateDir(dir) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
  const stat = fs.lstatSync(dir)
  if (!stat.isDirectory()) throw new Error(`${dir} is not a plain folder`)
  if (!ownedByMe(stat)) throw new Error(`${dir} belongs to another user`)
  if (stat.mode & 0o077) fs.chmodSync(dir, 0o700)
}

export function isLive(file, timeout = 1000) {
  return new Promise((resolve) => {
    const socket = net.connect(file)
    const done = (live) => {
      socket.destroy()
      resolve(live)
    }
    socket.setTimeout(timeout, () => done(true)) // something holds it, even if slow
    socket.once("connect", () => done(true))
    socket.once("error", () => done(false))
  })
}

async function bindUnix(file, onConnection) {
  if (Buffer.byteLength(file) > MAX_SOCKET_PATH) throw new Error(`socket path is too long for a Unix socket: ${file}`)
  const attempt = () =>
    new Promise((resolve, reject) => {
      const server = net.createServer(onConnection)
      server.once("error", reject)
      server.listen(file, () => {
        server.removeListener("error", reject)
        resolve(server)
      })
    })
  let server
  try {
    server = await attempt()
  } catch (error) {
    if (error.code !== "EADDRINUSE") throw error
    if (await isLive(file)) {
      const busy = new Error(`${file} is held by another ghost process`)
      busy.code = "GHOST_BUSY"
      throw busy
    }
    fs.unlinkSync(file) // left behind by a process that ended without cleaning up
    server = await attempt()
  }
  fs.chmodSync(file, 0o600)
  const stat = fs.lstatSync(file)
  if (!ownedByMe(stat) || (stat.mode & 0o077) !== 0) {
    server.close()
    throw new Error(`${file} is not private to this user`)
  }
  return { server, file, ino: stat.ino }
}

function unlinkIfOurs(bound) {
  try {
    if (fs.lstatSync(bound.file).ino === bound.ino) fs.unlinkSync(bound.file)
  } catch {}
}

// One connection: lines in, lines out. Requests run concurrently; each response carries its request id.
export function serveConnection(socket, handle) {
  const controller = new AbortController()
  let buffer = ""
  const send = (message) => {
    if (!socket.destroyed && socket.writable) socket.write(`${JSON.stringify(message)}\n`)
  }
  socket.setEncoding("utf8")
  socket.on("data", (chunk) => {
    buffer += chunk
    if (buffer.length > MAX_LINE && !buffer.includes("\n")) {
      send({ id: null, ok: false, error: { code: "bad_request", message: "line too long" } })
      socket.destroy()
      return
    }
    let newline
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim()
      buffer = buffer.slice(newline + 1)
      if (!line) continue
      let request
      try {
        request = JSON.parse(line)
      } catch {
        send({ id: null, ok: false, error: { code: "bad_request", message: "each line is one JSON request" } })
        continue
      }
      handle(request, { push: send, signal: controller.signal }).then(send, (error) =>
        send({ id: request?.id ?? null, ok: false, error: { code: "failed", message: String(error?.message ?? error) } }),
      )
    }
  })
  const end = () => controller.abort()
  socket.on("close", end)
  socket.on("error", end)
}

// Hands a request for a session another ghost process runs to that process's own socket.
export function makeForwarder({ eventsDir, enginesDir, ownSocket }) {
  return async (session, method, params) => {
    const target = sessionInfo(eventsDir, session)?.engine?.socket
    if (!target || target === ownSocket || path.dirname(target) !== enginesDir) throw new ControlError("not_found", `no running ghost has session ${session}`)
    const response = await request(target, method, { ...params, forwarded: true }).catch(() => null)
    if (!response) throw new ControlError("not_found", `the ghost that ran session ${session} is not running`)
    if (!response.ok) throw new ControlError(response.error?.code ?? "failed", response.error?.message ?? "failed")
    return response.result
  }
}

// Serve `control` (from createControl) on this process's own socket, and on control.sock when no other
// live ghost holds it. Returns { engineSocket, isPrimary(), close() }.
export async function startControlServer({ paths, control, pid = process.pid, retryMs = 3000, onError = () => {} }) {
  privateDir(paths.dir)
  privateDir(paths.engines)
  const onConnection = (socket) => serveConnection(socket, control.handle)
  const own = await bindUnix(path.join(paths.engines, `${pid}.sock`), onConnection)
  let primary = null
  let closed = false
  const tryPrimary = async () => {
    if (closed || primary) return
    try {
      const bound = await bindUnix(paths.control, onConnection)
      if (closed) {
        bound.server.close()
        unlinkIfOurs(bound)
        return
      }
      primary = bound
    } catch (error) {
      if (error.code !== "GHOST_BUSY") onError(error)
    }
  }
  await tryPrimary()
  const timer = setInterval(tryPrimary, retryMs)
  timer.unref?.()
  return {
    engineSocket: own.file,
    isPrimary: () => Boolean(primary),
    async close() {
      closed = true
      clearInterval(timer)
      for (const bound of [primary, own].filter(Boolean)) {
        unlinkIfOurs(bound)
        await new Promise((resolve) => bound.server.close(() => resolve()))
      }
      primary = null
    },
  }
}

// A client: connect, send requests, receive responses and pushed events.
export function connect(file) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(file)
    const waiting = new Map()
    const listeners = new Set()
    let buffer = ""
    let next = 1
    socket.setEncoding("utf8")
    socket.on("data", (chunk) => {
      buffer += chunk
      let newline
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, newline)
        buffer = buffer.slice(newline + 1)
        if (!line.trim()) continue
        let message
        try {
          message = JSON.parse(line)
        } catch {
          continue
        }
        if (message.event) for (const listener of listeners) listener(message.event, message.id)
        else if (waiting.has(message.id)) {
          waiting.get(message.id)(message)
          waiting.delete(message.id)
        }
      }
    })
    const fail = (error) => {
      for (const resolveWaiting of waiting.values()) resolveWaiting({ ok: false, error: { code: "closed", message: String(error?.message ?? "connection closed") } })
      waiting.clear()
    }
    socket.once("error", (error) => {
      fail(error)
      reject(error)
    })
    socket.on("close", () => fail())
    socket.once("connect", () =>
      resolve({
        call(method, params = {}) {
          const id = next++
          return new Promise((done) => {
            waiting.set(id, done)
            socket.write(`${JSON.stringify({ id, method, params })}\n`)
          })
        },
        onEvent(listener) {
          listeners.add(listener)
          return () => listeners.delete(listener)
        },
        close: () => socket.end(),
      }),
    )
  })
}

// One request on a fresh connection; resolves with the response.
export async function request(file, method, params = {}, { timeout = 15_000 } = {}) {
  const client = await connect(file)
  const timer = setTimeout(() => client.close(), timeout)
  try {
    return await client.call(method, params)
  } finally {
    clearTimeout(timer)
    client.close()
  }
}
