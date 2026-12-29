// The live view's page (deskview/static/view.js) on a stand-in document and stand-in noVNC: pasting into
// the desk while the owner holds the wheel. Prints what reached each screen, the clipboard and the server
// as JSON. Run by deskview/tests/test_view_paste.py with the page copied beside ./novnc/core/rfb.js.
const SECRET = 'Pa$$ wörd-7\n';
const BUTTON = 'from the button';
const BOX = 'typed in the box';
const DESK = 'copied on the desk';

const els = {};
function element(id) {
  if (!els[id]) {
    const handlers = {};
    els[id] = {
      id, hidden: false, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      fire(kind, event) { return handlers[kind] && handlers[kind](event); },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute() {}, appendChild() {}, querySelector() { return null; }, remove() {}, requestSubmit() {}, focus() {},
      contains(node) { return node === this; },
    };
  }
  return els[id];
}
const pageHandlers = { window: {}, document: {} };
globalThis.screens = [];
globalThis.document = {
  getElementById: element,
  createElement: () => element('x' + Math.random()),
  body: { classList: { toggle() {} } },
  addEventListener(kind, fn) { pageHandlers.document[kind] = fn; },
};
globalThis.location = { protocol: 'https:', host: 'desk.example', search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
const stored = [];
globalThis.sessionStorage = { getItem() { return '1'; }, setItem(k, v) { stored.push(String(k) + '=' + String(v)); }, removeItem() {} };
globalThis.window = { open() { return null; }, focus() {}, addEventListener(kind, fn, capture) { pageHandlers.window[kind] = { fn, capture }; } };
// The browser's clipboard: the button's read is allowed once, then refused; what the page writes is kept.
const written = [];
let reads = 0;
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { clipboard: {
  async readText() { reads += 1; if (reads === 1) return BUTTON; throw new Error('NotAllowedError'); },
  async writeText(text) { written.push(text); },
} } });
// Everything the page prints, anywhere.
const printed = [];
const realLog = console.log;
for (const level of ['log', 'info', 'warn', 'error', 'debug']) console[level] = (...args) => printed.push(args.map(String).join(' '));
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) / 100, ...rest);
const answers = {
  '/api/me': { sub: 'sub-owner', role: 'owner', tenant: 'northwind', kind: 'token', name: 'owner' },
  '/api/desk': { desk: { state: 'listening', date: '2026-12-08', business: 'NORTHWIND', repo: 'o/r', issue: 1 }, session: 'ses_x' },
  '/api/chat': { replies: [], messages: [], session: 'ses_x' },
};
const requests = [];
globalThis.fetch = async (path, options) => {
  requests.push(String(path) + ' ' + String((options && options.body) || ''));
  const key = Object.keys(answers).find((k) => path === k || path.startsWith(k + '?') || path.startsWith(k));
  return { status: key ? 200 : 404, json: async () => (key ? answers[key] : {}) };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));

function paste(target, text) {
  const event = { target, prevented: false, preventDefault() { this.prevented = true; },
                  clipboardData: { getData(kind) { return kind === 'text/plain' ? text : ''; } } };
  pageHandlers.document.paste(event);
  return event.prevented;
}
function ctrlV(target) {
  const event = { target, ctrlKey: true, metaKey: false, altKey: false, key: 'v', code: 'KeyV', stopped: false, stopPropagation() { this.stopped = true; } };
  pageHandlers.window.keydown.fn(event);
  return event.stopped;
}
const sentBy = (screen) => (screen ? screen.sent.slice() : []);
const openScreen = () => screens.filter((s) => s.open).slice(-1)[0];

await import(process.argv[2]);
await wait(150);
const seen = { keydown_capture: Boolean(pageHandlers.window.keydown && pageHandlers.window.keydown.capture) };

// Not at the wheel: nothing goes to the desk, the browser's own paste is left alone.
seen.view_ctrlv_stopped = ctrlV(element('screen'));
seen.view_prevented = paste(element('screen'), SECRET);
seen.view_sent = sentBy(openScreen());
seen.paste_button_hidden_before = element('paste').hidden;

element('wheel').click();                                   // take the wheel
await wait(100);
seen.paste_button_hidden_at_wheel = element('paste').hidden;
const control = openScreen();
seen.control_url = control.url.split('mode=')[1];

// Ctrl+V on the screen: let through to the browser, and its paste is typed into the desk.
seen.ctrlv_stopped = ctrlV(element('screen'));
seen.prevented = paste(element('screen'), SECRET);
seen.sent = sentBy(control);

// A paste in the chat box is the chat's own: nothing goes to the desk.
control.sent.length = 0;
seen.chat_ctrlv_stopped = ctrlV(element('chat'));
seen.chat_prevented = paste(element('chat'), SECRET);
seen.chat_sent = sentBy(control);

// The Paste button: the clipboard read on the click is typed.
await element('paste').click();
seen.button_sent = sentBy(control);
control.sent.length = 0;

// The read refused: the small box opens, and what is put in it is typed, then cleared.
await element('paste').click();
seen.box_shown = !element('paste-box').hidden;
seen.box_sent_before = sentBy(control);
element('paste-text').value = BOX;
element('paste-box').fire('submit', { preventDefault() {} });
seen.box_sent = sentBy(control);
seen.box_hidden_after = element('paste-box').hidden;
seen.box_value_after = element('paste-text').value;

// The desk to the owner: noVNC's clipboard event lands on this computer's clipboard.
control.dispatchEvent(Object.assign(new Event('clipboard'), { detail: { text: DESK } }));
await wait(20);
seen.written = written.slice();

// Handing the wheel back hides the button.
element('wheel').click();
await wait(100);
seen.paste_button_hidden_after = element('paste').hidden;

const secrets = [SECRET.trim(), BUTTON, BOX];
seen.secret_in_requests = requests.filter((r) => secrets.some((s) => r.includes(s)));
seen.secret_printed = printed.filter((p) => secrets.some((s) => p.includes(s)));
seen.secret_stored = stored.filter((p) => secrets.some((s) => p.includes(s)));
seen.requests = requests.length;
realLog(JSON.stringify(seen));
process.exit(0);
