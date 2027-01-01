// Run the live renderer on a written document read through Deskview, and print each live number it drew in the
// words: the element around it (p, strong, em), its class, its text and its hover line. A `{{id}}` left as words
// is printed as `words in <element> | <its text>`. Each strong or em run is printed as
// `emphasis <tag> | <its words> | <the elements inside it, or none>`.
import { setTimeout as delay } from "node:timers/promises";

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.className = "";
    this.style = {};
    this.dataset = {};
    const self = this;
    this.classList = {
      add(...names) { self.className = [...new Set(self.className.split(" ").filter(Boolean).concat(names))].join(" "); },
      remove(...names) { self.className = self.className.split(" ").filter(n => !names.includes(n)).join(" "); },
      toggle(name, on) { if (on === undefined ? !this.contains(name) : on) this.add(name); else this.remove(name); },
      contains(name) { return self.className.split(" ").includes(name); },
    };
  }

  set textContent(value) { this.text = value; this.children = []; }
  get textContent() { return (this.text || "") + this.children.map(child => child.textContent).join(""); }
  set innerHTML(value) { this.html = value; }
  appendChild(child) { this.children.push(child); return child; }
  append(...nodes) { nodes.forEach(n => this.appendChild(typeof n === "string" ? Object.assign(new Element("#text"), { textContent: n }) : n)); }
  prepend(node) { this.children.unshift(node); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  remove() {}
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  addEventListener() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  closest() { return null; }
  *descendants() {
    for (const child of this.children) {
      child.parent = this;
      yield child;
      yield* child.descendants();
    }
  }
}

const [, , origin, pathname] = process.argv;
const root = new Element("main");
globalThis.document = {
  documentElement: new Element("html"), body: new Element("body"), title: "",
  createTextNode: value => Object.assign(new Element("#text"), { textContent: value }),
  createElement: tag => new Element(tag), getElementById: () => root,
  querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  createTreeWalker: () => ({ nextNode: () => null }),
};
globalThis.NodeFilter = { SHOW_TEXT: 4 };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) };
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
await delay(20);
const nodes = [...root.descendants()];
for (const node of nodes) {
  if (node.tag === "strong" || node.tag === "em") {
    // Each emphasised run: its words as drawn, and the elements inside it.
    console.log("emphasis " + node.tag + " | " + node.textContent + " | " + (node.children.map(c => c.tag + (c.className ? "." + c.className.split(" ")[0] : "")).join(",") || "none"));
  }
  if (node.className.split(" ").includes("live-number")) {
    console.log(node.parent.tag + " | " + node.className + " | " + node.textContent + " | " + (node.attributes["data-hint"] || ""));
  } else if (/\{\{[a-z]/.test(node.text || "")) {
    console.log("words in " + (node.tag === "#text" ? node.parent.tag : node.tag) + " | " + node.text);
  }
}
process.exit(0);
