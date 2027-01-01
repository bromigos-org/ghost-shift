import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Script } from "node:vm";

const page = JSON.parse(readFileSync(0, "utf8"));
const source = "data:application/json;base64," + Buffer.from(JSON.stringify(page)).toString("base64");
const renderer = new Script(readFileSync(new URL("../../static/pages.js", import.meta.url), "utf8"), { filename: "pages.js" });
const css = readFileSync(new URL("../../static/pages.css", import.meta.url), "utf8");

class Element {
  children = [];
  attributes = {};
  handlers = {};
  className = "";
  classList = { add: name => { this.className += " " + name; } };
  style = {};
  constructor(tag) { this.tag = tag; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return (this.text || "") + this.children.map(child => child.textContent).join(""); }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
  insertBefore(child, before) {
    child.parentNode = this;
    const at = this.children.indexOf(before);
    this.children.splice(at < 0 ? this.children.length : at, 0, child);
    return child;
  }
  remove() { const siblings = this.parentNode.children; siblings.splice(siblings.indexOf(this), 1); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(kind, handler) { this.handlers[kind] = handler; }
  click() { this.handlers.click(); }
  querySelector(selector) {
    assert.match(selector, /^\.[\w-]+$/, `only class selectors here, not ${selector}`);
    return this.all(selector.slice(1))[0] || null;
  }
  has(name) { return this.className.split(" ").includes(name); }
  all(name) {
    return this.children.flatMap(child => child.has(name) ? [child, ...child.all(name)] : child.all(name));
  }
  one(name) {
    const found = this.all(name);
    assert.equal(found.length, 1, `expected one .${name} in ${this.textContent}`);
    return found[0];
  }
}

async function render() {
  const root = new Element("main");
  const document = {
    documentElement: { dataset: {} }, addEventListener() {},
    createElement: tag => new Element(tag), createTextNode: text => Object.assign(new Element("#text"), { textContent: text }),
    getElementById: id => id === "page" ? root : null,
    querySelector: selector => selector === 'meta[name="page-live"]' ? { content: source } : null,
    querySelectorAll: () => [], createTreeWalker: () => ({ nextNode: () => null }),
  };
  // The page-live data URL is Deskview's export format (deskview.py:1444); load's refresh timer ends the first draw.
  await new Promise(resolve => renderer.runInNewContext({
    document, NodeFilter: { SHOW_TEXT: 4 }, getComputedStyle: () => ({ getPropertyValue: () => "" }),
    window: { addEventListener() {}, matchMedia: () => ({ matches: true }) },
    localStorage: { getItem: () => null, setItem() {} },
    location: { pathname: "/hub.html", search: "" }, URLSearchParams, fetch,
    requestAnimationFrame: () => {}, setTimeout: () => resolve(),
  }));
  assert.equal(document.title, "Company hub");
  const cards = root.all("w");
  assert.equal(cards.length, page.widgets.length);
  const result = {};
  for (const [index, card] of cards.entries()) {
    assert.equal(card.one("callsign").textContent, page.widgets[index].title);
    result[page.widgets[index].id] = card;
  }
  return result;
}

// The work panel a card opens (opened once, then read again): its rows as {Source: ..., State: ...}.
function work(card) {
  const toggle = card.one("work-toggle");
  if (!card.querySelector(".work-panel")) toggle.click();
  assert.equal(toggle.attributes["aria-expanded"], "true");
  const panel = card.one("work-panel");
  const rows = {};
  for (let i = 0; i < panel.children.length; i += 2) rows[panel.children[i].textContent] = panel.children[i + 1].textContent;
  return { hint: toggle.attributes["aria-label"], rows };
}

const cases = {
  async sources() {
    const cards = await render();
    assert.equal(cards.mrr.one("big").textContent, "$4,123");
    for (const widget of page.widgets) {
      const { hint, rows } = work(cards[widget.id]);
      assert.match(hint, /^Show the work · /, widget.id);
      assert.equal(rows.Source, widget.source.name, widget.id);
    }
    assert.equal(work(cards.paying).hint, "Show the work · Current");
    assert.equal(cards.mrr.one("w-foot").textContent, "2 min ago · every 1 h");
    assert.equal(cards.paying.one("w-foot").textContent, "2 min ago · every 10 min");
    for (const card of Object.values(cards)) assert.equal(card.has("stale"), false);
    // The store's own source answered a real zero (nothing waits in a new store): drawn as 0, read just now.
    assert.equal(cards.waiting.one("big").textContent, "0");
    assert.equal(cards.waiting.all("why").length, 0);
    assert.equal(cards.waiting.one("w-foot").textContent, "just now · every 1 min");
  },
  async stale() {
    const cards = await render();
    assert.equal(cards.mrr.has("stale"), false);
    assert.equal(cards.paying.has("stale"), true);
    assert.equal(cards.paying.one("w-foot").textContent, "25 min ago · every 10 min");
    assert.equal(cards.paying.one("big").textContent, "87", "a stale reading still shows its number");
    // pages.css draws a stale card with the amber outline.
    assert.match(css, /\.w\.stale\s*\{[^}]*var\(--amber\)/);
  },
  async fresh() {
    const cards = await render();
    assert.equal(cards.paying.has("stale"), false, "exactly twice its limit is not yet older than it");
  },
  async failed() {
    const cards = await render();
    // The broker's read failed now: the last good number stays, marked, and the card says why.
    for (const id of ["mrr", "paying"]) {
      const card = cards[id];
      assert.equal(card.has("state-failed"), true, id);
      assert.equal(card.one("why").textContent, "the admin route timed out");
      const { hint, rows } = work(card);
      assert.equal(hint, "Show the work · The source did not answer; the last good reading stays");
      assert.equal(rows.State, "failed: the admin route timed out");
      assert.equal(card.one("work-toggle").has("warn"), true);
    }
    assert.equal(cards.paying.one("big").textContent, "87");
    assert.equal(cards.paying.one("w-foot").textContent, "5 min ago · every 10 min");
    // With no reading at all a card says why and draws no number, never a zero.
    for (const [id, why] of [["waiting", "the store could not read it"], ["followers", "this company's broker lists no such source"]]) {
      const card = cards[id];
      assert.equal(card.one("why").textContent, why);
      assert.equal(card.all("big").length, 0, id);
      assert.doesNotMatch(card.one("w-body").textContent, /\d/, id);
    }
    assert.equal(cards.followers.has("state-not_listed"), true);
  },
  async zero() {
    const cards = await render();
    assert.equal(cards.paying.one("big").textContent, "0");
    assert.equal(cards.paying.all("why").length, 0);
  },
};

await cases[process.argv[2]]();
