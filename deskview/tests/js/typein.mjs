// The live view's page (deskview/static/view.js) on a stand-in document and noVNC: an owner takes the wheel,
// types a secret into the desk's password box and presses Enter, types a code with the button, hands the wheel
// back. Prints what the page did, as JSON. Run by deskview/tests/test_view_typein.py.
const secret = process.argv[3];
const els = {};
function element(id) {
  if (!els[id]) {
    const handlers = {};
    els[id] = {
      id, hidden: id !== 'wheel', textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      fire(kind, event) { return handlers[kind] && handlers[kind](event); },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute() {}, appendChild() {}, querySelector() { return null; }, remove() {}, requestSubmit() {},
    };
  }
  return els[id];
}
globalThis.screens = [];
globalThis.document = { getElementById: element, createElement: () => element('x' + Math.random()), body: { classList: { toggle() {} } }, addEventListener() {} };
globalThis.location = { protocol: 'https:', host: 'desk.example', search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
const stored = [];
globalThis.sessionStorage = { getItem() { return '1'; }, setItem(k, v) { stored.push(k + '=' + v); }, removeItem() {} };
globalThis.window = { open() { return null; }, focus() {}, addEventListener() {} };
const logged = [];
for (const k of ['log', 'info', 'warn', 'error', 'debug']) { const real = console[k]; console[k] = (...a) => { logged.push(a.join(' ')); if (k === 'log') real(...a); }; }
const realTimeout = globalThis.setTimeout;
// The page's polls a hundred times faster; the 6 s that clears what the box said never comes within the test.
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) >= 5000 ? 1e7 : (ms || 0) / 100, ...rest);
const sent = [];
let boxWhenSent = null;
globalThis.fetch = async (path, options = {}) => {
  let body = {};
  if (path === '/api/me') body = { sub: 'sub-1', role: 'owner', tenant: 'bromigos', kind: 'token' };
  else if (path === '/api/desk') body = { desk: { state: 'listening', mode: 'call', date: '2026-12-09', business: 'Bromigos', repo: 'o/r', issue: 1 }, session: 's' };
  else if (path.startsWith('/api/chat')) body = { replies: [], messages: [] };
  else if (path === '/api/type') { sent.push([path, JSON.parse(options.body)]); boxWhenSent = boxWhenSent ?? element('typein-text').value; body = { ok: true, via: 'devtools' }; }
  return { status: 200, json: async () => body };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));

await import(process.argv[2]);
await wait(100);
const seen = { hidden_watching: element('typein').hidden };
element('wheel').click();
await wait(50);
seen.hidden_at_wheel = element('typein').hidden;
element('typein-text').value = secret;
element('typein-text').fire('keydown', { key: 'Enter', preventDefault() {} });
await wait(30);
element('typein-text').value = '654321';
element('typein-go').click();
await wait(30);
seen.said = element('typein-said').textContent;
element('wheel').click();
await wait(50);
seen.hidden_after = element('typein').hidden;
seen.sent = sent;
seen.box_when_sent = boxWhenSent;
seen.leaked = Object.values(els).some((e) => String(e.textContent).includes(secret) || String(e.value).includes(secret))
  || stored.some((s) => s.includes(secret)) || logged.some((l) => l.includes(secret));
console.log(JSON.stringify(seen));
process.exit(0);
