// What the live view's page (deskview/static/view.js) says while it shows no picture, on a stand-in document and
// noVNC. Run by deskview/tests/test_view_screen.py: the page's address, then the steps as JSON, each
// {desk, rfb, wait} (`desk`: what /api/desk says, null: it fails; `wait`: seconds). Prints what is on the page after each.
const els = {};
function element(id) {
  if (!els[id]) {
    els[id] = {
      id, hidden: false, textContent: '', value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0,
      classList: { add() {}, remove() {}, toggle() {} }, addEventListener() {}, setAttribute() {}, appendChild() {},
      querySelector() { return null; }, remove() {}, requestSubmit() {}, focus() {}, contains(node) { return node === this; },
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
// The page's timers and its clock, a hundred times faster.
const realTimeout = globalThis.setTimeout, realNow = Date.now, began = realNow();
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) / 100, ...rest);
Date.now = () => began + (realNow() - began) * 100;
let step = null;
const answers = {
  '/api/me': () => ({ sub: 'sub-owner', role: 'owner', tenant: 'acme', kind: 'token', name: 'owner' }),
  '/api/desk': () => (step.desk ? { desk: step.desk, session: null } : null),
  '/api/chat': () => ({ replies: [], messages: [], session: null }),
};
globalThis.fetch = async (path) => {
  const key = Object.keys(answers).find((k) => path === k || path.startsWith(k + '?'));
  const body = key ? answers[key]() : null;
  return { status: body ? 200 : 502, json: async () => body || {} };
};
const steps = JSON.parse(process.argv[3]);
const seen = [];
for (const [n, next] of steps.entries()) {
  step = next;
  globalThis.rfbSays = step.rfb || 'connect';
  if (step.drop) for (const s of screens.filter((one) => one.open)) { s.open = false; s.dispatchEvent(new Event('disconnect')); }
  if (n === 0) await import(process.argv[2]);
  await new Promise((done) => realTimeout(done, step.wait * 10));
  seen.push({ shown: !element('away').hidden, title: element('away-title').textContent, text: element('away-text').textContent,
              call: element('call').textContent, made: screens.length, open: screens.filter((s) => s.open).length });
}
console.log(JSON.stringify(seen));
process.exit(0);
