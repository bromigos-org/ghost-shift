// The live view's page (deskview/static/view.js) on a stand-in document, for a desk whose screen is KasmVNC:
// the page embeds Kasm's own client in a frame (never noVNC), view-only to watch, the pilot's socket with its
// clipboard at the wheel, swapped without reloading. The frame's client is played by this script: it says what
// Kasm's client says to its parent (app/ui.js of kasmtech/noVNC at 402c0c59, the client KasmVNC 1.5.2 ships:
// `connection_state`, `clipboardrx`; it takes `clipboardsnd`). Prints what it saw as JSON, for
// deskview/tests/test_kasm_client.py, run with the page copied beside a stand-in ./novnc/core/rfb.js.
const ORIGIN = 'https://desk.example';
const els = {};
const frames = [];
function element(id, tag) {
  if (!els[id]) {
    const handlers = {};
    const attrs = {};
    els[id] = {
      id, tag, hidden: false, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0, children: [], attrs,
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      fire(kind, event) { return handlers[kind] && handlers[kind](event); },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k]; },
      appendChild(child) { this.children.push(child); child.parent = this; }, querySelector() { return null; },
      remove() { this.removed = true; if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); },
      requestSubmit() {}, focus() { this.focused = (this.focused || 0) + 1; },
      contains(node) { return node === this; },
    };
    if (tag === 'iframe') {
      const frame = els[id];
      frame.posted = [];
      frame.contentWindow = { postMessage(data, origin) { frame.posted.push([data, origin]); }, focus() {} };
      frames.push(frame);
    }
  }
  return els[id];
}
let made = 0;
const listeners = { message: [] };
globalThis.document = {
  getElementById: (id) => element(id),
  createElement: (tag) => element(tag + (made += 1), tag),
  body: { classList: { toggle() {} } },
  addEventListener() {},
};
globalThis.location = { protocol: 'https:', host: 'desk.example', origin: ORIGIN, search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
globalThis.sessionStorage = { getItem() { return '1'; }, setItem() {}, removeItem() {} };
globalThis.window = {
  open() { return null; }, focus() {},
  addEventListener(kind, fn) { (listeners[kind] = listeners[kind] || []).push(fn); },
  removeEventListener(kind, fn) { listeners[kind] = (listeners[kind] || []).filter((f) => f !== fn); },
};
const written = [];
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { clipboard: {
  async readText() { return 'from the clipboard'; }, async writeText(text) { written.push(text); },
} } });
globalThis.screens = [];   // noVNC's stand-in records each screen it makes here: none, on a KasmVNC desk
const realLog = console.log;
for (const level of ['log', 'info', 'warn', 'error', 'debug']) console[level] = () => {};
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) / 100, ...rest);
let ticket = 0;
const answers = {
  '/api/me': () => ({ sub: 'sub-owner', role: 'owner', tenant: 'bromigos', kind: 'token', name: 'owner' }),
  '/api/desk': () => ({ desk: { state: 'listening', service: true, repo: 'o/r', issue: 1 }, session: 'ses_x', screen: 'kasm' }),
  '/api/chat': () => ({ replies: [], messages: [], session: 'ses_x' }),
  '/api/wheel/take': () => ({ ok: true }),
  '/api/wheel/done': () => ({ ok: true }),
  '/api/wheel/ticket': () => ({ ticket: 'tk' + (ticket += 1), expires_in: 60 }),
};
globalThis.fetch = async (path) => {
  const key = Object.keys(answers).find((k) => path === k || path.startsWith(k + '?'));
  return { status: key ? 200 : 404, json: async () => (key ? answers[key]() : {}) };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));
// The frame's client speaks to the page, as Kasm's does (or a stranger, from elsewhere).
function says(frame, data, { origin = ORIGIN, source } = {}) {
  for (const fn of listeners.message.slice()) fn({ source: source || frame.contentWindow, origin, data });
}
const shown = () => !els.away || els.away.hidden;
const query = (frame) => Object.fromEntries(new URL('https://x' + frame.src).searchParams);
const live = () => frames.filter((f) => !f.removed);

await import(process.argv[2]);
await wait(150);
const seen = {};
const watch = frames[0];
seen.novnc_screens = globalThis.screens.length;
seen.watch_src_path = watch && watch.src.split('?')[0];
seen.watch = watch && query(watch);
seen.watch_allow = watch && (watch.attrs.allow || '');
seen.in_screen = Boolean(watch && els.screen.children.includes(watch));
seen.shown_before = shown();
says(watch, { action: 'connection_state', value: 'connected' }, { origin: 'https://elsewhere.example' });
seen.shown_after_stranger = shown();
says(watch, { action: 'connection_state', value: 'connected' }, { source: {} });
seen.shown_after_other_window = shown();
says(watch, { action: 'connection_state', value: 'connected' });
seen.shown_after_connected = shown();
says(watch, { action: 'clipboardrx', value: 'copied while watching' });
await wait(20);
seen.written_watching = written.slice();

// Take the wheel: a new frame on the pilot's socket with its own ticket, the watching one gone; no reload.
await els.wheel.click();
await wait(150);
const pilot = live().slice(-1)[0];
seen.frames_at_wheel = live().length;
seen.watch_removed = Boolean(watch.removed);
seen.pilot = pilot && query(pilot);
seen.pilot_allow = pilot && (pilot.attrs.allow || '');
says(pilot, { action: 'connection_state', value: 'connected' });
says(watch, { action: 'clipboardrx', value: 'from the old frame' });
says(pilot, { action: 'clipboardrx', value: 'copied on the desk' });
await wait(20);
seen.written_at_wheel = written.slice();
await els.paste.click();
await wait(20);
seen.pilot_posted = pilot.posted.slice();
seen.watch_posted = watch.posted.slice();

// The pilot's socket closes (the desk restarted its screen): the page loads a fresh frame, with a fresh ticket.
says(pilot, { action: 'connection_state', value: 'disconnected' });
await wait(200);
const again = live().slice(-1)[0];
seen.again = again && again !== pilot ? query(again) : null;

// Hand back: the watching client again, view-only, without a clipboard.
await els.wheel.click();
await wait(200);
const back = live().slice(-1)[0];
seen.frames_after = live().length;
seen.back = back && query(back);
seen.back_allow = back && (back.attrs.allow || '');
seen.novnc_screens_after = globalThis.screens.length;
realLog(JSON.stringify(seen));
process.exit(0);
