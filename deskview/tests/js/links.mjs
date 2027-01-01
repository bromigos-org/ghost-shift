// The live view's page (deskview/static/view.js) on a stand-in document and noVNC: an owner takes the wheel; the
// view answers its ticket ask with a ticket, or refuses it. Prints the screens and the notes, as JSON.
// Run by deskview/tests/test_view_links.py with the page copied beside ./novnc/core/rfb.js.
const mode = process.argv[3] || 'ticket';
const els = {};
const notes = [];
function element(id) {
  if (!els[id]) {
    const handlers = {};
    els[id] = {
      id, hidden: false, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute() {}, appendChild(child) { if (this.className === 'bubble' || child.className === 'bubble') notes.push(child.textContent); },
      querySelector() { return null; }, remove() {}, requestSubmit() {},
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
let tickets = 0;
globalThis.fetch = async (path) => {
  let status = 200;
  let body = {};
  if (path === '/api/me') body = { sub: 'sub-owner', role: 'owner', tenant: 'bromigos', kind: 'token' };
  else if (path === '/api/desk') body = { desk: { state: 'listening', date: '2026-12-09', business: 'Bromigos', repo: 'o/r', issue: 1 }, session: 's' };
  else if (path.startsWith('/api/chat')) body = { replies: [], messages: [] };
  else if (path === '/api/wheel/ticket') {
    tickets += 1;
    if (mode === 'ticket') body = { ticket: 'T-' + tickets, expires_in: 60 };
    else { status = 403; body = { error: 'your wheel has expired: ask for it again' }; }
  } else status = 404;
  return { status, json: async () => body };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));

await import(process.argv[2]);
await wait(150);
element('wheel').click();
await wait(300);
const open = screens.filter((s) => s.open).map((s) => s.url.split('mode=')[1]);
console.log(JSON.stringify({ open, tickets, notes: Object.values(els).map((e) => e.textContent).join(' | ') }));
process.exit(0);
