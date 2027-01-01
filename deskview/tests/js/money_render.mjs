import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Script } from "node:vm";

const page = JSON.parse(readFileSync(0, "utf8"));
const source = "data:application/json;base64," + Buffer.from(JSON.stringify(page)).toString("base64");
const renderer = new Script(readFileSync(new URL("../../static/pages.js", import.meta.url), "utf8"), { filename: "pages.js" });

class Element {
  children = [];
  attributes = {};
  className = "";
  classList = { add: name => { this.className += " " + name; } };
  style = {};
  constructor(tag) { this.tag = tag; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return (this.text || "") + this.children.map(child => child.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener() {}
  all(name) {
    return this.children.flatMap(child => child.className.split(" ").includes(name) ? [child, ...child.all(name)] : child.all(name));
  }
  one(name) {
    const found = this.all(name);
    assert.equal(found.length, 1, `expected one .${name} in ${this.textContent}`);
    return found[0];
  }
}

async function render({ reduced = false, storage = new Map() } = {}) {
  const root = new Element("main"), frames = [];
  const document = {
    documentElement: { dataset: {} }, addEventListener() {},
    createElement: tag => new Element(tag), createTextNode: text => Object.assign(new Element("#text"), { textContent: text }),
    getElementById: id => id === "page" ? root : null,
    querySelector: selector => selector === 'meta[name="page-live"]' ? { content: source } : null,
    querySelectorAll: () => [], createTreeWalker: () => ({ nextNode: () => null }),
  };
  // The page-live data URL is Deskview's export format (deskview.py:1444). Wait for load's
  // refresh timer, then drive the queued animation frames without any wall-clock sleeps.
  await new Promise(resolve => renderer.runInNewContext({
    document, NodeFilter: { SHOW_TEXT: 4 }, getComputedStyle: () => ({ getPropertyValue: () => "" }),
    window: { addEventListener() {}, matchMedia: query => ({ matches: reduced && query === "(prefers-reduced-motion: reduce)" }) },
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, String(value)) },
    location: { pathname: "/money.html", search: "" }, URLSearchParams, fetch,
    requestAnimationFrame: callback => frames.push(callback), setTimeout: () => resolve(),
  }));
  assert.equal(document.title, "Money");
  const cards = root.all("w");
  assert.equal(cards.length, page.widgets.length);
  const result = {};
  for (const [index, card] of cards.entries()) {
    const widget = page.widgets[index];
    assert.equal(card.one("callsign").textContent, widget.title);
    result[widget.id] = card;
    for (const fill of card.all("goal-fill")) fill.initialWidth = fill.style.width;
  }
  if (reduced) assert.equal(frames.length, 0);
  while (frames.length) frames.splice(0).forEach(callback => callback());
  return result;
}

const cases = {
  async profitability() {
    const cards = await render();
    for (const [id, expected] of Object.entries({ mrr: "$4,123", paying: "87", margin: "69.7%", net: "$4,012", "ai-cost": "$1,214" })) {
      assert.equal(cards[id].one("big").textContent, expected, id);
    }
    assert.equal(cards.margin.one("delta").textContent, "▲ 2.9 from 66.8");
    assert.equal(cards["ai-cost"].one("down").textContent, "▲ $31 from $1,183");
    const rows = cards.pnl.one("tbl").children.map(row => row.children.map(cell => cell.textContent));
    assert.deepEqual(rows[2], ["2026-11", "$3,890", "$120", "$1,420", "$210", "$49", "$2,091"]);
    assert.equal(cards["by-model"].one("tbl").children[1].children.at(-1).textContent, "yes");
  },
  async goals() {
    const cards = await render();
    const paying = cards["goal-paying"], mrr = cards["goal-mrr"], conversion = cards["goal-conversion"];
    assert.equal(paying.one("big").textContent, "41");
    assert.equal(paying.one("goal-of").textContent, "of 102.4");
    assert.equal(paying.one("coins").all("full").length, 4);
    assert.equal(paying.one("goal-foot").textContent, "40% of the way");
    assert.equal(mrr.one("big").textContent, "$4,123");
    assert.equal(mrr.one("goal-of").textContent, "of $5,000");
    assert.equal(mrr.one("goal-chip").textContent, "not agreed");
    assert.equal(mrr.one("goal-fill").style.width, "82.46%");
    assert.equal(conversion.one("big").textContent, "0.8%");
    assert.equal(conversion.one("goal-of").textContent, "of 2%");
    assert.equal(conversion.one("goal-fill").style.width, "40%");
    for (const card of [paying, mrr, conversion]) assert.equal(card.all("goal-crossed").length, 0);
  },
  async milestone() {
    const storage = new Map();
    const first = await render({ storage }), repeat = await render({ storage }), still = await render({ reduced: true });
    for (const cards of [first, repeat, still]) {
      assert.equal(cards["goal-paying"].one("goal-crossed").textContent, "Crossed 40");
      assert.equal(cards["goal-paying"].all("full").length, 10);
      assert.equal(cards["goal-conversion"].one("goal-crossed").textContent, "Crossed 2");
      assert.equal(cards["goal-conversion"].one("goal-fill").style.width, "100%");
    }
    for (const id of ["goal-paying", "goal-conversion"]) {
      assert.equal(first[id].one("spark"), first[id].one("goal-crossed"));
      assert.equal(repeat[id].all("spark").length, 0);
      assert.equal(still[id].all("spark").length, 0);
    }
    assert.equal(first["goal-conversion"].one("goal-fill").initialWidth, "36%");
    assert.equal(still["goal-conversion"].one("goal-fill").initialWidth, "100%");
    assert.deepEqual(first["goal-paying"].all("drop").map(coin => coin.style.animationDelay), ["0ms", "70ms"]);
    assert.equal(still["goal-paying"].all("drop").length, 0);
    const css = readFileSync(new URL("../../static/pages.css", import.meta.url), "utf8");
    assert.match(css, /\.goal-crossed\.spark\s*\{[^}]*animation:\s*goal-spark\b/);
    assert.match(css, /@keyframes\s+goal-spark\s*\{/);
    assert.match(css, /\.coin\.drop\s*\{[^}]*animation:\s*coin-drop\b/);
    assert.match(css, /\.goal-fill\s*\{[^}]*transition:\s*width\b/);
  },
  async partial() {
    const cards = await render();
    assert.equal(cards.cac.one("big").textContent, "–");
    assert.match(cards.cac.one("why").textContent, /No acquisition spend/);
    assert.match(cards["break-even"].one("why").textContent, /needs the net of at least 2 full months/);
    assert.equal(cards["break-even"].all("tbl").length, 0);
    assert.equal(cards.pnl.one("tbl").children[1].children[3].textContent, "–");
    assert.match(cards.pnl.one("why").textContent, /AI cost is stored/);
  },
  async zero() {
    const cards = await render();
    assert.equal(cards.net.one("big").textContent, "$0");
    assert.equal(cards["goal-paying"].one("coins").attributes["aria-label"], "0% of the target");
    assert.equal(cards["goal-conversion"].one("goal-fill").style.width, "0%");
  },
  async noTarget() {
    const cards = await render();
    const paying = cards["goal-paying"];
    assert.equal(paying.one("big").textContent, "41");
    assert.equal(paying.one("why").textContent, "Visitor count unavailable.");
    assert.equal(paying.all("goal-track").length, 0, "no visitor count to scale the target from");
    assert.equal(cards["goal-conversion"].one("goal-of").textContent, "of 2%");
    assert.equal(cards["goal-conversion"].all("goal-track").length, 0);
    assert.equal(cards["goal-mrr"].one("goal-fill").style.width, "82.46%");
  },
  async unavailable() {
    const cards = await render();
    for (const id of ["mrr", "paying", "net", "margin", "ai-cost", "goal-conversion", "goal-mrr", "goal-paying"]) {
      const card = cards[id];
      assert.match(card.one("why").textContent, /^stale:/);
      assert.match(card.one("big").textContent, /^–%?$/);
      assert.equal(card.all("delta").length, 0);
      assert.equal(card.all("goal-track").length, 0, `${id}: unknown progress must not draw a zero track`);
      assert.equal(card.all("goal-crossed").length, 0);
      if (id.startsWith("goal-")) {
        assert.equal(card.one("big").textContent, "–");
        assert.equal(card.one("goal-foot").textContent, "Progress unavailable");
      }
    }
  },
};

await cases[process.argv[2]]();
