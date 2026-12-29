// Run the live renderer on a minimal document with real HTTP reads from Deskview.
import { setTimeout as delay } from "node:timers/promises";

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.classList = { add() {} };
  }

  set textContent(value) { this.text = value; this.children = []; }
  get textContent() { return (this.text || "") + this.children.map(child => child.textContent).join(" "); }
  appendChild(child) { this.children.push(child); }
  setAttribute() {}
  addEventListener() {}
  *descendants() {
    for (const child of this.children) {
      yield child;
      yield* child.descendants();
    }
  }
}

const [, , origin, pathname] = process.argv;
const root = new Element("main");
globalThis.document = {
  documentElement: {}, body: new Element("body"),
  createTextNode: value => Object.assign(new Element("#text"), { textContent: value }),
  createElement: tag => new Element(tag), getElementById: () => root,
  querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  createTreeWalker: () => ({ nextNode: () => null }),
};
globalThis.NodeFilter = { SHOW_TEXT: 4 };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.window = { addEventListener() {} };
globalThis.location = { pathname, search: "" };
const nativeFetch = globalThis.fetch;
let pending = 0;
globalThis.fetch = async path => {
  pending++;
  try {
    const response = await nativeFetch(new URL(path, origin), { headers: { Cookie: process.env.TEST_DESKVIEW_COOKIE } });
    const body = await response.text();
    return { status: response.status, ok: response.ok, json: async () => JSON.parse(body), text: async () => body };
  } finally {
    pending--;
  }
};

await import("../../static/pages.js");
while (pending) await delay(10);
const links = [...root.descendants()].filter(node => node.tag === "a" && node.href?.startsWith("https://calendar.google.com/calendar/r/day/"));
console.log(links.map(link => link.textContent + " " + link.href).join("\n"));
process.exit(0);
