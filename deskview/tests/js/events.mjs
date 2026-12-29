import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { setImmediate as settle } from 'node:timers/promises';

const frames = JSON.parse(readFileSync(0, 'utf8'));
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, children: [],
    addEventListener() {}, setAttribute() {}, appendChild(child) { this.children.push(child); }, querySelector() { return null; },
  });
  return elements.get(id);
}
globalThis.document = { getElementById: element, createElement: () => element(Symbol()), body: element('body'), addEventListener() {} };
globalThis.window = new EventTarget();
globalThis.location = new URL('https://desk.example/');
globalThis.sessionStorage = { removeItem() {} };
globalThis.screens = [];
const timers = new Set();
globalThis.setTimeout = (callback, delay) => {
  const timer = { callback, delay };
  timers.add(timer);
  return timer;
};
globalThis.clearTimeout = timer => timers.delete(timer);
async function advance() {
  for (const timer of [...timers]) if (timer.delay < 15000 && timers.delete(timer)) timer.callback();
  await settle();
}
let stream;
globalThis.EventSource = class {
  static CLOSED = 2;
  constructor(path) {
    assert.equal(path, '/api/desk/events');
    assert.ok(!stream || stream.readyState === EventSource.CLOSED);
    stream = this;
  }
  close() { this.readyState = EventSource.CLOSED; }
};

const reads = [];
let changed = false;
globalThis.fetch = async (path, options) => {
  assert.deepEqual(options, { credentials: 'same-origin', cache: 'no-store' });
  reads.push(path);
  const data = new Map([
    ['/api/doctor', frames.doctor],
    ['/api/me', frames.me], ['/api/desk', changed ? frames.changed : frames.initial],
    ['/api/chat?reply=0&message=0', changed ? frames.replies : frames.empty],
    ['/api/chat?reply=1&message=0', frames.caughtUp],
  ]).get(path);
  assert.ok(data, path);
  return Response.json(data);
};

await import(process.argv[2]);
await settle();
assert.ok(stream, 'a signed-in viewer should subscribe');
const signal = () => stream.onmessage({ data: 'changed' });
const stalled = stream;
await advance();
assert.equal(element('state').textContent, 'Listening', 'a stalled first event must not leave the desk blank');
assert.equal(stalled.readyState, EventSource.CLOSED);
await advance();
assert.notEqual(stream, stalled);
const unavailable = stream;
const beforeError = reads.length;
unavailable.close();
unavailable.onerror();
await settle();
assert.deepEqual(reads.slice(beforeError), ['/api/desk', '/api/chat?reply=0&message=0']);
assert.equal(reads.at(-1), '/api/chat?reply=0&message=0');
await advance();
assert.notEqual(stream, unavailable);
const beforeSignal = reads.length;
signal();
await settle();
assert.deepEqual(reads.slice(beforeSignal), ['/api/desk', '/api/chat?reply=0&message=0']);
assert.equal(element('state').textContent, 'Listening');
const idle = reads.slice();
await advance();
assert.deepEqual(reads, idle, 'no idle status or chat polling');
changed = true;
signal();
signal();
await settle();
assert.equal(element('state').textContent, 'Working');
assert.equal(element('feed').children.length, 1);
assert.equal(reads.at(-1), '/api/chat?reply=1&message=0');
const dropped = stream;
dropped.close();
dropped.onerror();
await advance();
assert.notEqual(stream, dropped);
signal();
await settle();
assert.equal(reads.at(-1), '/api/chat?reply=1&message=0');
assert.equal(element('feed').children.length, 1);
window.dispatchEvent(new Event('pagehide'));
assert.equal(stream.readyState, EventSource.CLOSED);
const stopped = reads.length;
await advance();
assert.equal(reads.length, stopped);
