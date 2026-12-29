// The live view's page (deskview/static/view.js) on a stand-in document and noVNC: the desk doctor's panel is
// opened, read, then the test join asked for. Prints what the page showed, as JSON.
// Run by deskview/tests/test_view_doctor.py with the page copied beside ./novnc/core/rfb.js.
const els = {};
function element(id) {
  if (!els[id]) {
    const handlers = {};
    const node = {
      id, hidden: true, value: '', className: '', dataset: {}, scrollTop: 0, scrollHeight: 0, children: [], _text: '',
      get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); },
      set textContent(v) { this._text = v; this.children = []; },
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(kind, fn) { handlers[kind] = fn; },
      click() { return handlers.click && handlers.click({ preventDefault() {} }); },
      setAttribute() {}, appendChild(child) { this.children.push(child); }, querySelector() { return null; }, remove() {}, requestSubmit() {},
    };
    els[id] = node;
  }
  return els[id];
}
let made = 0;
globalThis.screens = [];
globalThis.document = { getElementById: element, createElement: () => element('made' + (made++)), body: { classList: { toggle() {} } }, addEventListener() {} };
globalThis.location = { protocol: 'https:', host: 'desk.example', search: '', hash: '', pathname: '/', href: '/' };
globalThis.history = { replaceState() {} };
globalThis.sessionStorage = { getItem() { return '1'; }, setItem() {}, removeItem() {} };
globalThis.window = { open() { return null; }, focus() {}, addEventListener() {} };
const realTimeout = globalThis.setTimeout;
// The page's polls run fast here; the doctor's 20 s re-read never comes within the test.
globalThis.setTimeout = (fn, ms, ...rest) => realTimeout(fn, (ms || 0) >= 10000 ? 1e7 : (ms || 0) / 100, ...rest);
const role = process.argv[3] || 'owner';
const asked = [];
globalThis.fetch = async (path) => {
  let body = {};
  if (path === '/api/me') body = { sub: 'sub-1', role, tenant: 'bromigos', kind: 'token' };
  else if (path === '/api/desk') body = { desk: { state: 'listening', mode: 'call', seat: 'signed_in' }, session: 's', seat: 'ghost@example.org' };
  else if (path.startsWith('/api/chat')) body = { replies: [], messages: [] };
  else if (path.startsWith('/api/doctor')) {
    asked.push(path);
    body = { schema: 1, ok: false, checks: [{ id: 'display', ok: true, line: "The desk's display is up (1920×1080)." },
                                            { id: 'seat', ok: false, line: "No Google account is signed in in the desk's Chrome.", fix: 'Sign the seat in.' }] };
  }
  return { status: 200, json: async () => body };
};
const wait = (ms) => new Promise((done) => realTimeout(done, ms));

await import(process.argv[2]);
await wait(100);
element('doctor-open').click();
await wait(100);
const meetHidden = element('doctor-meet').hidden;
if (!meetHidden) { element('doctor-meet').click(); await wait(100); }
element('doctor-close').click();
const rows = element('doctor-lines').children.map((row) => [row.className, ...row.children.map((c) => c.textContent)]);
console.log(JSON.stringify({ asked, title: element('doctor-title').textContent, rows, meet_hidden: meetHidden }));
process.exit(0);
