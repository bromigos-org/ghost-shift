// The live view's page (deskview/static/view.js) on a stand-in document and stand-in noVNC: an
// owner signs in, the desk is up, they take the wheel. Prints what happened to the screens as JSON.
// Run by deskview/tests/test_view_screen.py with the page copied beside ./novnc/core/rfb.js.
const els = {};
function element(id) {
  if (!els[id]) {
    const handlers = {};
    els[id] = {
      id, hidden: false, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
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
globalThis.document = {
  getElementById: element,
  createElement: () => element('x' + Math.random()),
  body: { classList: { toggle() {} } },
  addEventListener() {},
};
globalThis.location = { protocol: 'https:', host: 'desk.example', search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
globalThis.sessionStorage = { getItem() { return '1'; }, setItem() {}, removeItem() {} };
globalThis.window = { open() { return null; }, focus() {}, addEventListener() {} };
// The page's timers, a hundred times faster: its 2.5 s poll is 25 ms here.
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) / 100, ...rest);
const answers = {
  '/api/me': { sub: 'sub-owner', role: 'owner', tenant: 'northwind', kind: 'token', name: 'owner' },
  '/api/desk': { desk: { state: 'listening', date: '2026-12-08', business: 'NORTHWIND', repo: 'o/r', issue: 1 }, session: 'ses_x' },
  '/api/chat': { replies: [], messages: [], session: 'ses_x' },
};
globalThis.fetch = async (path) => {
  const key = Object.keys(answers).find((k) => path === k || path.startsWith(k + '?') || path.startsWith(k));
  return { status: key ? 200 : 404, json: async () => (key ? answers[key] : {}) };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));

await import(process.argv[2]);
await wait(150);                       // signed in, the desk is up: the view's screen is open
const before = screens.length;
element('wheel').click();              // take the wheel
await wait(600);                       // two dozen of the page's polls
const open = screens.filter((s) => s.open);
const seen = { before, made: screens.length, open: open.map((s) => s.url.split('mode=')[1]), away_shown: !element('away').hidden };
// Then the desk really drops the screen: the page says so, and connects again by itself (4 s, 40 ms here).
const current = open[open.length - 1];
if (current) { current.open = false; current.dispatchEvent(new Event('disconnect')); }
seen.dropped_away_shown = !element('away').hidden;
await wait(300);
seen.after_drop_open = screens.filter((s) => s.open).map((s) => s.url.split('mode=')[1]);
seen.after_drop_away_shown = !element('away').hidden;
console.log(JSON.stringify(seen));
process.exit(0);
