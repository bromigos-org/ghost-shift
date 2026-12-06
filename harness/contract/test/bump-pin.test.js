import assert from "node:assert/strict"
import { test } from "node:test"
import { decide, newer } from "../bump-pin.mjs"
import { script } from "../fake-model.mjs"

test("the pin moves only to a newer stable version that passed", () => {
  const hosts = { pin: "2.4.3" }
  assert.equal(decide({ ok: true, channel: "latest", version: "2.4.5" }, hosts), "2.4.5")
  assert.equal(decide({ ok: false, channel: "latest", version: "2.4.5" }, hosts), null)
  assert.equal(decide({ ok: true, channel: "dev", version: "2.5.0" }, hosts), null)
  assert.equal(decide({ ok: true, channel: "latest", version: "2.4.3" }, hosts), null)
  assert.equal(decide({ ok: true, channel: "latest", version: "0.0.0-dev-1409" }, hosts), null)
  assert.equal(newer("2.10.0", "2.9.9"), true)
})

test("the fake model's Lead delegates on @scout and finishes on the Scout's answer", () => {
  const lead = (messages) => script({ tools: [{ function: { name: "delegate" } }], messages: [{ role: "system", content: "You are the Lead" }, ...messages] })
  assert.equal(lead([{ role: "user", content: "@scout where" }]).tool.name, "delegate")
  assert.equal(lead([{ role: "user", content: "@scout where" }, { role: "tool", content: "Started" }]).text, "Waiting for the Scout.")
  assert.equal(lead([{ role: "user", content: "SCOUT-ANSWER: x" }]).text, "LEAD-DONE")
})
