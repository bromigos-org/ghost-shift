// The live view's page (deskview/static/view.js) on a stand-in document and noVNC: an owner is signed in, the
// desk says its Google seat is signed out; they take over and sign in, the seat is signed in, they press Done.
// Prints what the page did, as JSON.
// Run by deskview/tests/test_view_seat.py with the page copied beside ./novnc/core/rfb.js.
const els = {};
function element(id) {
  if (!els[id]) {
    const handlers = {};
    els[id] = {
      id, hidden: true, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute() {}, appendChild() {}, querySelector() { return null; }, remove() {}, requestSubmit() {}, focus() {},
      contains(node) { return node === this; },
    };
  }
  return els[id];
}
globalThis.screens = [];
globalThis.document = { getElementById: element, createElement: () => element('x' + Math.random()), body: { classList: { toggle() {} } }, addEventListener() {} };
globalThis.location = { protocol: 'https:', host: 'desk.example', search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
globalThis.sessionStorage = { getItem() { return '1'; }, setItem() {}, removeItem() {} };
globalThis.window = { open() { return null; }, focus() {}, addEventListener() {} };
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) / 100, ...rest);
const role = process.argv[3] || 'owner';
let seat = 'signed_out';
const asked = [];
const titles = [];
const wheelAsks = [];
let doctorReads = 0;
globalThis.fetch = async (path, options = {}) => {
  let body = {};
  if (path === '/api/me') body = { sub: 'sub-1', role, tenant: 'northwind', kind: 'token' };
  else if (path === '/api/desk') body = { desk: { state: 'listening', mode: 'call', seat, date: '2026-12-08', business: 'NORTHWIND', repo: 'o/r', issue: 1 }, session: 's', seat: 'ghost@example.org' };
  else if (path.startsWith('/api/chat')) body = { replies: [], messages: [] };
  else if (path === '/api/seat/open') { asked.push(options.method); seat = 'signing_in'; body = { ok: true }; }
  else if (path === '/api/wheel/ticket') body = { ticket: 'T-1', expires_in: 60 };   // links: tests of their own
  else if (path.startsWith('/api/wheel/')) { wheelAsks.push([path, JSON.parse(options.body || '{}')]); body = { ok: true }; }
  else if (path === '/api/doctor') { doctorReads += 1; body = { checks: [{ id: 'seat', ok: seat !== 'signed_in', line: 'seat' }] }; }
  return { status: 200, json: async () => body };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));
const modes = () => screens.filter((s) => s.open).map((s) => s.url.split('mode=')[1].split('&')[0]);

await import(process.argv[2]);
await wait(200);
const before = { asked: asked.length, screens: modes(), title: element('seat-title').textContent, shown: !element('seat').hidden,
                 go: !element('seat-go').hidden, text: element('seat-text').textContent, wheel: wheelAsks.length };
if (!element('seat-go').hidden) await element('seat-go').click();
await wait(200);
const during = { asked: asked.length, screens: modes(), title: element('seat-title').textContent, shown: !element('seat').hidden,
                 text: element('seat-text').textContent, handback: !element('handback').hidden, wheel: wheelAsks.map((w) => w[0]) };
seat = 'signed_in';
await wait(200);
const signed = { screens: modes(), title: element('seat-title').textContent, text: element('seat-text').textContent, asked: asked.length };
const reads = doctorReads;
element('handback-done').click();
await wait(200);
const after = { screens: modes(), handback: !element('handback').hidden, wheel: wheelAsks, rechecked: doctorReads > reads };
console.log(JSON.stringify({ before, during, signed, after }));
process.exit(0);
