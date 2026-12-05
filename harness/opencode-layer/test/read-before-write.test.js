import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { test } from "node:test"
import plugin from "../server.js"
import { fakeHost, tempDir, tools } from "./fake-host.js"

async function setup(options) {
  const root = tempDir()
  const host = fakeHost({ directory: root, options })
  await plugin.setup(host.ctx)
  return { root, host, run: tools(root) }
}

test("new files may be written without a read", async () => {
  const { root, host, run } = await setup()
  const after = await host.call("write", { path: "new/file.txt", content: "hello" }, run.write)
  assert.equal(after.status, "completed")
  assert.equal(fs.readFileSync(path.join(root, "new/file.txt"), "utf8"), "hello")
})

test("overwriting an unread file is refused before it runs, with a read-first message", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "keep.txt"), "original")
  const after = await host.call("write", { path: "keep.txt", content: "clobbered" }, run.write)
  assert.equal(after.status, "rejected")
  assert.match(after.error.message, /Not written: keep\.txt already exists .* Read it with the read tool first/)
  assert.equal(fs.readFileSync(path.join(root, "keep.txt"), "utf8"), "original")
})

test("after a read the write goes through, and a write after its own write too", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "a.txt"), "one")
  await host.call("read", { path: "a.txt" }, run.read)
  assert.equal((await host.call("write", { path: "a.txt", content: "two" }, run.write)).status, "completed")
  assert.equal((await host.call("write", { path: "a.txt", content: "three!" }, run.write)).status, "completed")
  assert.equal(fs.readFileSync(path.join(root, "a.txt"), "utf8"), "three!")
})

test("a change since the read (another process, a formatter) means read again", async () => {
  const { root, host, run } = await setup()
  const file = path.join(root, "b.txt")
  fs.writeFileSync(file, "one")
  await host.call("read", { path: "b.txt" }, run.read)
  fs.writeFileSync(file, "changed elsewhere")
  const later = new Date(Date.now() + 5_000)
  fs.utimesSync(file, later, later)
  assert.equal((await host.call("write", { path: "b.txt", content: "x" }, run.write)).status, "rejected")
  await host.call("read", { path: "b.txt" }, run.read)
  assert.equal((await host.call("write", { path: "b.txt", content: "x" }, run.write)).status, "completed")
})

test("an absolute path and a relative path are the same file; reads are per session", async () => {
  const { root, host, run } = await setup()
  fs.writeFileSync(path.join(root, "c.txt"), "c")
  await host.call("read", { path: path.join(root, "c.txt") }, run.read)
  assert.equal((await host.call("write", { path: "c.txt", content: "x" }, run.write)).status, "completed")
  assert.equal((await host.call("write", { path: "c.txt", content: "y" }, run.write, { sessionID: "other" })).status, "rejected")
})

test("relative paths follow cd", async () => {
  const { root, host, run } = await setup()
  fs.mkdirSync(path.join(root, "sub"))
  fs.writeFileSync(path.join(root, "sub", "d.txt"), "d")
  await host.call("cd", { path: "sub" }, () => ({ content: "ok" }))
  await host.call("read", { path: path.join(root, "sub", "d.txt") }, run.read)
  const after = await host.call("write", { path: "d.txt", content: "x" }, () => ({ content: "ok" }))
  assert.equal(after.status, "completed")
})

test("switched off", async () => {
  const { root, host, run } = await setup({ readBeforeWrite: false })
  fs.writeFileSync(path.join(root, "e.txt"), "e")
  assert.equal((await host.call("write", { path: "e.txt", content: "x" }, run.write)).status, "completed")
})
