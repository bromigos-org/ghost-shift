// The Pages script (deskview/static/pages.js) drawing a page's live answer read through Deskview, as the live view at
// /pages/<id> does: it fetches api/pages/<id>/live from the Deskview at argv[2] with the signed-in person's session
// cookie (TEST_DESKVIEW_COOKIE), and Deskview reads the store with that person's own token (deskview.py, PAGE_LIVE).
// Every note widget's body is printed as JSON: each node's tag, class, text and address. Run by
// deskview/tests/test_note_inline.py.
import { setTimeout as delay } from "node:timers/promises";

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.className = "";
    this.attrs = {};
    this.classList = { add: name => { this.className += " " + name; }, remove() {}, toggle() {}, contains: () => false };
  }

  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return (this.text || "") + this.children.map(child => child.textContent).join(""); }
  set innerHTML(value) { this.html = value; }
  appendChild(child) { this.children.push(child); return child; }
  insertBefore(child) { this.children.push(child); return child; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  *descendants() {
    for (const child of this.children) {
      yield child;
      yield* child.descendants();
    }
  }
  shape() {
    if (this.tag === "#text") return this.text;
    const out = { tag: this.tag };
    if (this.className) out.class = this.className;
    if (this.href !== undefined) out.href = this.href;
    if (this.text) out.text = this.text;
    if (this.children.length) out.children = this.children.map(child => child.shape());
    return out;
  }
}

const [, , origin, pathname] = process.argv;
const root = new Element("main");
globalThis.document = {
  documentElement: {}, body: new Element("body"), title: "",
  createTextNode: value => Object.assign(new Element("#text"), { text: String(value) }),
  createElement: tag => new Element(tag), getElementById: () => root,
  querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  createTreeWalker: () => ({ nextNode: () => null }),
};
globalThis.NodeFilter = { SHOW_TEXT: 4 };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
globalThis.location = { pathname, search: "" };
globalThis.requestAnimationFrame = () => 0;
globalThis.ResizeObserver = class { observe() {} };
// Every request goes to the real Deskview, which answers it as it would the browser: no stand-in answers here.
const nativeFetch = globalThis.fetch;
let pending = 0, drawn = false;
const realTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...rest) => (ms > 1000 ? 0 : realTimeout(fn, ms, ...rest));
globalThis.fetch = async path => {
  pending++;
  try {
    const response = await nativeFetch(new URL(path, origin), { headers: { Cookie: process.env.TEST_DESKVIEW_COOKIE || "" } });
    const body = await response.text();
    if (String(path).endsWith("/live")) drawn = true;
    return { status: response.status, ok: response.ok, json: async () => JSON.parse(body), text: async () => body };
  } finally {
    pending--;
  }
};

await import("../../static/pages.js");
while (!drawn || pending) await delay(10);
await delay(20);
const notes = [...root.descendants()].filter(node => node.tag === "div" && node.className === "note");
console.log(JSON.stringify(notes.map(node => node.children.map(child => child.shape()))));
process.exit(0);
