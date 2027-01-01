// Pages (docs/pages.md): draws one living page from the store's live answer
// (GET /v1/t/{tenant}/pages/{id}/live), on the live view (/pages/<id>) and on
// VECTOR's desk (made/<name>.html with <meta name="page-live">). Every text is
// set as text, never as HTML; charts are ECharts (Apache-2.0); a free-form
// part runs in a sandboxed frame that loads nothing.
(function () {
  // A ghost by name ("Builder · Max", the store's `name` on a ghost author: docs/ghosts.md), never a nameless one:
  // with no name the work's own job stands in, and the console says so.
  function ghostName(by) {
    if (by && typeof by.name === "string" && by.name) return by.name;
    if (by && by.kind === "ghost") console.warn("ghost_unnamed", by.id || "");
    return "Builder";
  }
  "use strict";
  const css = getComputedStyle(document.documentElement);
  const tok = (name, fallback) => (css.getPropertyValue(name) || fallback).trim();
  const C = { ink: tok("--ink", "#e8ffe0"), ink2: tok("--ink2", "#c4f5bb"), ink3: tok("--ink3", "#7e927e"), ring: "rgba(156,255,138,0.12)",
    series: [tok("--accent", "#39ff14"), tok("--info", "#3fe0c5"), tok("--amber", "#d4af37"), tok("--accent-text", "#9cff8a")],
    mono: tok("--mono", "monospace"), sans: tok("--sans", "sans-serif") };
  const ICONS = {
    ok: '<path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    waiting: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 4.5V8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    shield: '<path d="M8 1.5l5.5 2v4c0 3.4-2.4 5.8-5.5 7-3.1-1.2-5.5-3.6-5.5-7v-4z" fill="none" stroke="currentColor" stroke-width="1.6"/>',
    warn: '<path d="M8 2l6.5 11.5h-13z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M8 6.5v3.2M8 11.6v.1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    coin: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 4.8v6.4M6.2 6.4h2.8a1.3 1.3 0 010 2.6H7a1.3 1.3 0 000 2.6h2.8" fill="none" stroke="currentColor" stroke-width="1.3"/>',
    broken: '<path d="M6.5 9.5l-2 2a2.1 2.1 0 01-3-3l2-2M9.5 6.5l2-2a2.1 2.1 0 013 3l-2 2M5 3V1.5M3 5H1.5M11 13v1.5M13 11h1.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>',
    question: '<circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M6.3 6.2a1.8 1.8 0 013.4.7c0 1.2-1.7 1.4-1.7 2.6M8 11.5v.1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    page: '<path d="M4 1.5h5.5L12.5 4.5v10h-8.5z M9.5 1.5v3h3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    edit: '<path d="M10.5 2.5l3 3-8 8H2.5v-3z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    up: '<path d="M4 10l4-4 4 4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    down: '<path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
    x: '<path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    plus: '<path d="M8 3v10M3 8h10" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
    comment: '<path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    send: '<path d="M2 8l11-5-4 11-2-4.5z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    lock: '<rect x="3.5" y="7" width="9" height="6.5" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M5.5 7V5a2.5 2.5 0 015 0v2" fill="none" stroke="currentColor" stroke-width="1.5"/>',
    trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.7 9h5.6l.7-9" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    download: '<path d="M8 2.5v7.5M4.8 7l3.2 3.2L11.2 7M3 13.5h10" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
    calendar: '<rect x="2.5" y="3.5" width="11" height="10" rx="2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M2.5 6.5h11M5.5 2v3M10.5 2v3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>',
    eye: '<path d="M1.5 8s2.5-4.5 6.5-4.5S14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/>',
    share: '<circle cx="4" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="12" cy="3.5" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="12" cy="12.5" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M5.8 7l4.4-2.5M5.8 9l4.4 2.5" stroke="currentColor" stroke-width="1.5"/>',
    present: '<rect x="1.5" y="2.5" width="13" height="8.5" rx="1.2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 11v2.5M5 14h6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>',
    keep: '<path d="M4 1.8h8v12.4l-4-3-4 3z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
  };
  // Each state: its icon, its tone, and the hover line that says what it means.
  const STATES = {
    ok: ["ok", "ok", "Current"], waiting: ["waiting", "", "Not read yet: the lab reads it within a minute"],
    refused: ["shield", "bad", "Refused: the answer held something a page may not show"],
    not_allowed: ["shield", "bad", "Not shown: its answers could name people"],
    failed: ["warn", "warn", "The source did not answer; the last good reading stays"],
    slow: ["warn", "warn", "The source was slow; the last good reading stays"],
    over_budget: ["coin", "warn", "Today's reads for pages are spent; the last good reading stays"],
    not_listed: ["question", "warn", "This company has no such source"],
    broken: ["broken", "bad", "The source no longer answers what this widget reads"],
    unavailable: ["question", "warn", "The source says it has no such figure yet, and why"],
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function icon(name, tone, hint) {
    const box = el("span", "ico" + (tone ? " " + tone : ""));
    box.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true">' + ICONS[name] + "</svg>";  // fixed markup of this file
    box.setAttribute("data-hint", hint);
    box.setAttribute("aria-label", hint);
    return box;
  }
  function ago(seconds) {
    if (seconds === null || seconds === undefined) return "";
    if (seconds < 60) return "just now";
    if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.round(seconds / 3600) + " h ago";
    return Math.round(seconds / 86400) + " d ago";
  }
  function every(seconds) {
    if (!seconds) return "";
    return seconds < 3600 ? "every " + Math.round(seconds / 60) + " min" : "every " + Math.round(seconds / 3600) + " h";
  }
  // A read that counts money in cents (options.cents) is drawn in the currency's units.
  function scaled(value, options) { return options && options.cents && typeof value === "number" ? value / 100 : value; }
  function number(value, options) {
    if (value === null || value === undefined) return "–";
    const format = (options && options.format) || "number";
    if (format !== "percent") value = scaled(value, options);
    if (format === "percent") return (Math.abs(value) <= 1 ? value * 100 : value).toFixed(1) + "%";
    if (format === "money") {
      const small = Math.abs(value) < 10 && value !== Math.round(value);
      const digits = typeof options.decimals === "number" ? options.decimals : small ? 2 : 0;
      try { return new Intl.NumberFormat("en-US", { style: "currency", currency: options.currency || "USD", maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(value); }
      catch (e) { return String(value); }
    }
    if (format === "duration") {
      const h = value / 3600;
      return h >= 24 ? (h / 24).toFixed(1) + " d" : h >= 1 ? h.toFixed(1) + " h" : Math.round(value / 60) + " min";
    }
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: typeof (options || {}).decimals === "number" ? options.decimals : 2 }).format(value);
  }

  const charts = [];
  let versionBy = "person";
  let zone = "UTC";
  function when(iso) {
    if (!iso) return "–";
    try { return new Intl.DateTimeFormat("en-US", { timeZone: zone, dateStyle: "medium", timeStyle: "short" }).format(new Date(iso)); }
    catch (e) { return iso; }
  }
  function chart(box, option) {
    if (!window.echarts) { box.appendChild(el("div", "empty", "Charts are not loaded on this screen.")); return; }
    const node = el("div", "chart");
    box.appendChild(node);
    // Cards are built off-DOM. ECharts needs the mounted chart's dimensions.
    requestAnimationFrame(() => {
      if (!node.isConnected) return;
      const made = window.echarts.init(node, null, { renderer: "svg" });
      made.setOption(Object.assign({
        animation: false, backgroundColor: "transparent", color: C.series,
        textStyle: { color: C.ink2, fontFamily: C.sans },
        grid: { left: 8, right: 26, top: 22, bottom: 4, containLabel: true },
        tooltip: { trigger: "axis", backgroundColor: "#e8ffe0", borderWidth: 0, textStyle: { color: "#000500", fontFamily: C.sans } },
      }, option));
      charts.push(made);
    });
  }
  const axis = { axisLine: { lineStyle: { color: C.ring } }, axisTick: { show: false }, axisLabel: { color: C.ink3, fontFamily: C.mono, fontSize: 11 },
    splitLine: { lineStyle: { color: C.ring } } };

  // A small, fixed Markdown: headings, lists, paragraphs, **strong**, *em*,
  // [text](https://…). Built as elements; nothing is parsed as HTML.
  // A note's live numbers (docs/pages.md, "A written document"): `{{id}}` in its words, the number widget's value now.
  let liveInline = null;
  function liveNumber(parent, name) {
    const got = liveInline && liveInline[name];
    if (!got) { parent.appendChild(document.createTextNode("{{" + name + "}}")); return; }
    const span = el("span", "live-number" + (got.state && got.state !== "ok" ? " not-ok" : ""), got.value === null || got.value === undefined ? "–" : number(got.value, got.options || {}));
    if (got.options && got.options.unit) span.appendChild(el("span", "unit", " " + got.options.unit));
    span.setAttribute("data-hint", (got.title || name) + (got.source ? " · read from " + got.source : "") + (got.as_of ? " · " + when(got.as_of) : "")
      + (got.state && got.state !== "ok" ? " · " + String(got.state).replace(/_/g, " ") : ""));
    parent.appendChild(span);
  }
  function inline(parent, text) {
    const re = /(\{\{[a-z][a-z0-9_-]{0,31}\}\}|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\(https:\/\/[^)\s]+\))/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      const t = m[0];
      if (t.startsWith("{{")) liveNumber(parent, t.slice(2, -2));
      // Bold and italic words are read again for the links and live numbers inside them (they hold no `*`).
      else if (t.startsWith("**")) inline(parent.appendChild(el("strong")), t.slice(2, -2));
      else if (t.startsWith("*")) inline(parent.appendChild(el("em")), t.slice(1, -1));
      else if (versionBy !== "person") {
        // A link a model wrote stays inert: its words and address as text, never something to click or load.
        parent.appendChild(el("span", "inert-link", t.slice(1, t.indexOf("]")) + " (" + t.slice(t.indexOf("(") + 1, -1) + ")"));
      } else { const a = el("a", "", t.slice(1, t.indexOf("]"))); a.href = t.slice(t.indexOf("(") + 1, -1); a.target = "_blank"; a.rel = "noopener noreferrer"; parent.appendChild(a); }
      last = m.index + t.length;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }
  function note(box, text) {
    const root = el("div", "note");
    let list = null, pre = null;
    for (const line of String(text).split("\n")) {
      // A fenced block (``` on a line of its own): its lines as they are, in fixed-width text, for a diagram.
      if (/^\s*```/.test(line)) {
        if (pre) { pre = null; } else { pre = el("pre", "fenced"); root.appendChild(pre); }
        list = null;
        continue;
      }
      if (pre) { pre.appendChild(document.createTextNode((pre.childNodes.length ? "\n" : "") + line)); continue; }
      if (/^\s*[-*] /.test(line)) { if (!list) { list = el("ul"); root.appendChild(list); } const li = el("li"); inline(li, line.replace(/^\s*[-*] /, "")); list.appendChild(li); continue; }
      list = null;
      if (!line.trim()) continue;
      const head = /^#{1,3} /.test(line);
      const node = el(head ? "h3" : "p");
      inline(node, head ? line.replace(/^#{1,3} /, "") : line);
      root.appendChild(node);
    }
    box.appendChild(root);
  }

  // Interactive parts (docs/pages.md, "Interactive parts"): a part runs in a sandboxed frame with no network
  // and no origin, and reads only the page's own bound data. The frame lives across redraws while its HTML stays the
  // same: new readings reach it as a message (`PAGE.on`), so what someone typed into it is kept. It may ask the page to
  // open another page or to suggest a ticket to VECTOR (`PAGE.ask`); a person confirms, and the part never acts itself.
  const frames = new Map();   // widget id -> {node, html}
  const BRIDGE = "<script>(function(){var l=[];window.PAGE={data:window.PAGE_DATA,on:function(f){if(typeof f==='function')l.push(f);},"
    + "ask:function(o){parent.postMessage({type:'page-ask',ask:o},'*');}};window.addEventListener('message',function(e){if(e.source!==parent||!e.data"
    + "||e.data.type!=='page-data')return;window.PAGE_DATA=PAGE.data=e.data.data;l.forEach(function(f){try{f(PAGE.data);}catch(x){}});});})();</script>";
  function frame(box, html, data, wid) {
    // No network, no same origin: its script runs and can reach nothing but the page through the bridge.
    const kept = wid && frames.get(wid);
    if (kept && kept.html === html) {
      box.appendChild(kept.node);
      try { kept.node.contentWindow.postMessage({ type: "page-data", data: data === undefined ? null : data }, "*"); } catch (e) { /* gone */ }
      return;
    }
    const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:";
    const json = JSON.stringify(data === undefined ? null : data).replace(/</g, "\\u003c");
    const node = el("iframe", "frame");
    node.setAttribute("sandbox", "allow-scripts");
    node.setAttribute("referrerpolicy", "no-referrer");
    node.srcdoc = '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' + policy + '">'
      + "<script>window.PAGE_DATA = " + json + ";</script>" + BRIDGE + html;
    if (wid) frames.set(wid, { node, html });
    box.appendChild(node);
  }
  // What a part asks: only these two, each shown to a person, who confirms. Messages from anything but our own frames are ignored.
  window.addEventListener("message", event => {
    const found = [...frames.entries()].find(([, f]) => f.node.contentWindow === event.source);
    const ask = event.data && event.data.type === "page-ask" && event.data.ask;
    if (!found || !ask || typeof ask !== "object") return;
    const [wid, f] = found;
    const bar = el("div", "part-ask");
    if (ask.open_page && /^pg_[0-9a-hjkmnp-tv-z]{26}$/.test(String(ask.open_page))) {
      bar.appendChild(el("span", "", "This part asks to open another page."));
      const a = el("a", "chip ok", "Open it"); a.href = "pages/" + ask.open_page; bar.appendChild(a);
    } else if (typeof ask.ticket === "string" && ask.ticket.trim()) {
      const title = ask.ticket.trim().slice(0, 120);
      bar.appendChild(el("span", "", "This part suggests a ticket: “" + title + "”"));
      bar.appendChild(button("send", "Ask VECTOR to file it (as a comment on this widget)", async () => {
        await fetch("api/pages/" + id + "/comments", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ body: "Ticket suggested by this part: " + title, widget: wid, to_vector: true }) });
        bar.remove(); await loadComments(); last = ""; load();
      }, "ok"));
    } else {
      return;
    }
    bar.appendChild(button("x", "Dismiss", () => bar.remove()));
    const old = f.node.parentNode && f.node.parentNode.querySelector(".part-ask");
    if (old) old.remove();
    if (f.node.parentNode) f.node.parentNode.insertBefore(bar, f.node);
  });

  // A table: read from a source (its columns are field paths), or written (its columns are names).
  function table(box, d, o, written) {
    const wrap = el("div", "scroll"), t = el("table", "tbl"), head = el("tr");
    d.columns.forEach(c => head.appendChild(el("th", "", written ? String(c) : c.split(".").pop().replace(/_/g, " "))));
    t.appendChild(head);
    d.rows.forEach(row => { const tr = el("tr"); row.forEach(v => tr.appendChild(el("td", typeof v === "number" ? "n" : "", typeof v === "number" ? number(v, o) : v === null ? "–" : typeof v === "boolean" ? (v ? "yes" : "no") : v))); t.appendChild(tr); });
    wrap.appendChild(t); box.appendChild(wrap);
    if (!d.rows.length) box.appendChild(el("div", "empty", "No rows."));
  }

  // Email cards (docs/pages.md, "Email cards"): each message's picture, words, numbers, verdict and what we'd change.
  const EMAIL_NUMBERS = [["sent", "Sent", "Emails sent in the window"], ["delivered", "Delivered", "Reached an inbox"],
    ["converted", "Converted", "Did what the email asks, among those who got it"], ["held_out", "Held out", "Kept from this email to measure its lift"],
    ["clicks", "Clicks", "First-party clicks: our own links, counted by us"]];
  function emails(box, d) {
    const list = el("div", "emails");
    (d.cards || []).forEach(card => {
      const one = el("article", "email-card");
      const shot = el("div", "email-shot");
      if (card.picture) {
        const img = el("img");
        img.src = "/made/" + card.picture.split("/").map(encodeURIComponent).join("/");
        img.alt = "How the email looks: " + (card.subject || "");
        img.loading = "lazy";
        img.setAttribute("data-hint", "Drawn by the lab from the email's own HTML, with nothing loaded from outside");
        shot.appendChild(img);
      } else {
        shot.appendChild(el("div", "empty", "No picture yet"));
      }
      one.appendChild(shot);
      const words = el("div", "email-words");
      if (card.name || card.status) words.appendChild(el("div", "email-name", [card.name, card.status].filter(Boolean).join(" · ").replace(/_/g, " ")));
      words.appendChild(el("div", "email-subject", card.subject || "–"));
      if (card.preheader) words.appendChild(el("div", "email-pre", card.preheader));
      if (card.body) {
        const more = el("details", "email-body");
        more.appendChild(el("summary", "", "Body text"));
        more.appendChild(el("div", "email-text", card.body));
        words.appendChild(more);
      }
      const nums = el("div", "email-nums");
      EMAIL_NUMBERS.forEach(([key, label, hint]) => {
        const v = (card.numbers || {})[key];
        if (v === null || v === undefined) return;
        const chip = el("span", "email-num");
        chip.setAttribute("data-hint", hint);
        chip.appendChild(el("b", "", typeof v === "string" ? v : number(v, {})));
        if (typeof v === "string") chip.setAttribute("data-hint", hint + " (fewer than 3: too few to show exactly)");
        chip.appendChild(document.createTextNode(" " + label));
        nums.appendChild(chip);
      });
      const lift = (card.numbers || {}).lift;
      if (lift !== null && lift !== undefined) {
        const chip = el("span", "email-num lift " + (lift > 0 ? "up" : lift < 0 ? "down" : "flat"), (lift > 0 ? "+" : "") + number(lift, { format: "percent" }) + " lift");
        chip.setAttribute("data-hint", "Converted, against the held-out group that did not get it");
        nums.appendChild(chip);
      }
      if (card.verdict) {
        const v = el("span", "email-verdict", card.verdict.replace(/_/g, " "));
        v.setAttribute("data-hint", "What the held-out test says so far");
        nums.appendChild(v);
      }
      words.appendChild(nums);
      if (card.change) {
        const change = el("div", "email-change");
        change.appendChild(el("b", "", "What we'd change: "));
        change.appendChild(document.createTextNode(card.change));
        words.appendChild(change);
      }
      if (card.link) {
        const a = el("a", "chip ok", "Open in the console");
        a.href = card.link; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.setAttribute("data-hint", "This email's page in the business's own console");
        words.appendChild(a);
      }
      one.appendChild(words);
      list.appendChild(one);
    });
    // What the read says of itself: when it was read, its window, and why it has nothing yet (honestly, never as zero).
    const said = [d.window_days ? "the last " + d.window_days + " days" : "", d.as_of ? "read " + String(d.as_of).replace("T", " ").slice(0, 16) + " UTC" : ""]
      .filter(Boolean).join(" · ");
    if (said) box.appendChild(el("div", "email-asof", said));
    if (d.unavailable) {
      const code = d.unavailable.reason_code;
      box.appendChild(el("div", "why", code === "not_stored" ? "Not stored yet: the business keeps no copy of these emails yet."
        : (d.unavailable.reason || "Not available") + (code ? " (" + code.replace(/_/g, " ") + ")" : "")));
    }
    if (!(d.cards || []).length) return d.unavailable ? null : box.appendChild(el("div", "empty", "No emails to show."));
    box.appendChild(list);
  }

  // Progress toward a goal (docs/pages.md, "Progress toward a goal"): a meter or a stack of coins filling toward the
  // target, its milestones marked, one Spark when a milestone was crossed since this viewer last looked. Motion is
  // DRIFTGLASS's GLOW (inside the card, on a change); reduced motion and the Lite theme draw it still.
  function still() {
    const root = document.documentElement;
    try { if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return true; } catch (e) { /* none */ }
    return root.dataset.motion === "off" || root.dataset.theme === "lite";
  }
  function progress(box, d, o, w) {
    const target = d.target, fraction = typeof d.fraction === "number" ? Math.max(0, d.fraction) : null;
    const head = el("div", "goal-head");
    const big = el("div", "big", number(d.value, o));
    if (o.unit && typeof d.value === "number") big.appendChild(el("span", "unit", o.unit));
    head.appendChild(big);
    if (target !== null && target !== undefined) {
      const of = el("span", "goal-of", "of " + number(target, o) + (o.unit || ""));
      const how = o.target_hint || (d.target_how === "next_round" ? "No target is set: the next round milestone above the value now"
        : d.target_how === "read" ? "Worked out live from the business's own numbers" : "The target written on this page");
      of.setAttribute("data-hint", how);
      head.appendChild(of);
    }
    if (!d.agreed) {
      const chip = el("span", "goal-chip", "not agreed");
      chip.setAttribute("data-hint", "Nobody has agreed this target: it marks the next step, not a goal");
      head.appendChild(chip);
    }
    box.appendChild(head);
    if (o.goal) box.appendChild(el("div", "goal-line", o.goal));
    const moving = !still();
    if (fraction === null) box.appendChild(el("div", "goal-foot", "Progress unavailable"));
    else goalTrack(box, d, o, fraction, moving);
    // One celebration per crossing, per viewer: remembered here, never sent anywhere.
    const crossed = (d.crossed || []).slice(-1)[0];
    if (crossed !== undefined) {
      const key = "goal-crossed:" + location.pathname + ":" + w.id + ":" + crossed;
      let seen = false;
      try { seen = localStorage.getItem(key) === "1"; localStorage.setItem(key, "1"); } catch (e) { /* storage may be off */ }
      const badge = el("div", "goal-crossed", "Crossed " + number(crossed, o));
      if (moving && !seen) { badge.classList.add("spark"); box.classList.add("goal-spark"); }
      box.appendChild(badge);
    }
  }
  function goalTrack(box, d, o, fraction, moving) {
    const target = d.target;
    const before = typeof d.previous === "number" && target ? Math.max(0, Math.min(1, d.previous / target)) : 0;
    const now = Math.min(1, fraction);
    const shown = el("div", "goal-track " + (o.look === "coins" ? "coins" : "meter"));
    shown.setAttribute("role", "img");
    shown.setAttribute("aria-label", Math.round(fraction * 100) + "% of the target");
    if (o.look === "coins") {
      const slots = 10, full = Math.round(now * slots);
      for (let i = 0; i < slots; i++) {
        const coin = el("span", "coin" + (i < full ? " full" : ""));
        if (moving && i < full && i >= Math.round(before * slots)) { coin.classList.add("drop"); coin.style.animationDelay = ((i - Math.round(before * slots)) * 70) + "ms"; }
        shown.appendChild(coin);
      }
    } else {
      const fill = el("div", "goal-fill");
      fill.style.width = ((moving ? before : now) * 100) + "%";
      shown.appendChild(fill);
      if (moving) requestAnimationFrame(() => requestAnimationFrame(() => { fill.style.width = (now * 100) + "%"; }));
    }
    (d.milestones || []).forEach(m => {
      if (!target || m > target) return;
      const tick = el("span", "goal-tick" + ((d.reached || []).includes(m) ? " reached" : ""));
      tick.style.left = (m / target * 100) + "%";
      tick.setAttribute("data-hint", "Milestone " + number(m, o));
      shown.appendChild(tick);
    });
    box.appendChild(shown);
    const pct = el("div", "goal-foot", Math.round(fraction * 100) + "% of the way" + (d.next !== null && d.next !== undefined && d.next !== target ? " · next milestone " + number(d.next, o) : ""));
    box.appendChild(pct);
  }

  // Clips (docs/pages.md, "Clips"): each a poster first; the video loads and plays only when someone clicks it, never by
  // itself. Clips of one pair stand side by side with their captions and scores.
  function made(key) { return "/made/" + key.split("/").map(encodeURIComponent).join("/"); }
  function clips(box, d) {
    const groups = [];
    (d.clips || []).forEach(c => {
      const last = groups[groups.length - 1];
      if (c.pair && last && last.pair === c.pair) last.clips.push(c); else groups.push({ pair: c.pair || null, clips: [c] });
    });
    if (!groups.length) return box.appendChild(el("div", "empty", "No clips to show."));
    const all = el("div", "clips");
    groups.forEach(g => {
      const row = el("section", "clip-pair");
      if (g.pair) row.appendChild(el("div", "clip-pair-name", g.pair));
      const side = el("div", "clip-side");
      g.clips.forEach(c => {
        const one = el("figure", "clip");
        const stage = el("button", "clip-stage");
        stage.type = "button";
        stage.setAttribute("aria-label", "Play: " + c.caption);
        stage.setAttribute("data-hint", "Play this clip (it loads only now)");
        const poster = el("img"); poster.src = made(c.poster); poster.alt = c.caption; poster.loading = "lazy";
        stage.appendChild(poster);
        stage.appendChild(el("span", "clip-play", "▶"));
        stage.addEventListener("click", () => {
          const video = el("video");
          video.src = made(c.video); video.poster = made(c.poster); video.controls = true; video.playsInline = true; video.preload = "auto";
          stage.replaceWith(video);
          const p = video.play(); if (p && p.catch) p.catch(() => {});
        }, { once: true });
        one.appendChild(stage);
        const cap = el("figcaption", "clip-cap");
        cap.appendChild(el("span", "clip-caption", c.caption));
        if (typeof c.score === "number") { const sc = el("span", "clip-score", number(c.score, {})); sc.setAttribute("data-hint", "Its score"); cap.appendChild(sc); }
        if (c.detail) cap.appendChild(el("span", "clip-detail", c.detail));
        one.appendChild(cap);
        side.appendChild(one);
      });
      row.appendChild(side);
      all.appendChild(row);
    });
    box.appendChild(all);
  }

  // Pictures (docs/pages.md, "Pictures"): each a picture the page's own run made, from company storage, its caption and
  // detail under it.
  function pictures(box, d) {
    const list = d.pictures || [];
    if (!list.length) return box.appendChild(el("div", "empty", "No pictures to show."));
    const all = el("div", "pictures");
    list.forEach(p => {
      const one = el("figure", "picture");
      const img = el("img");
      const page = lastLive.page;
      img.src = "/api/pages/" + encodeURIComponent(page.page_id) + "/pictures/" + encodeURIComponent(p.picture_id)
        + "?version=" + encodeURIComponent(page.version);
      img.alt = p.caption; img.loading = "lazy";
      one.appendChild(img);
      const cap = el("figcaption", "picture-cap");
      cap.appendChild(el("span", "picture-caption", p.caption));
      if (p.detail) cap.appendChild(el("span", "picture-detail", p.detail));
      one.appendChild(cap);
      all.appendChild(one);
    });
    box.appendChild(all);
  }

  // A diagram (docs/pages.md, "Diagrams"): the store's drawing, in this viewer's look (remembered here), fit to the
  // widget, with zoom, pan, full screen, the source, and a hover line and link on each part. The drawing is the
  // store's own sanitised SVG; it is parsed as SVG and anything that is not a drawing is dropped before it is shown.
  const LOOK_KEY = "diagram-look";
  const LOOK_WORDS = { holo: "Holo", plain: "Plain" };
  function lookNow(d) {
    let saved = null;
    try { saved = localStorage.getItem(LOOK_KEY); } catch (e) { saved = null; }
    return (d.looks || []).includes(saved) ? saved : (d.default_look || "holo");
  }
  function cleanSvg(text) {
    const doc = new DOMParser().parseFromString(text, "image/svg+xml");
    const svg = doc.documentElement;
    if (!svg || svg.nodeName !== "svg" || doc.querySelector("parsererror")) return null;
    svg.querySelectorAll("script, foreignObject, iframe, a, use").forEach(n => n.remove());
    svg.querySelectorAll("*").forEach(n => [...n.attributes].forEach(at => {
      const v = at.value.trim().toLowerCase();
      if (at.name.startsWith("on") || ((at.name === "href" || at.name === "xlink:href") && !v.startsWith("#") && !v.startsWith("data:image/"))) n.removeAttribute(at.name);
    }));
    return document.importNode(svg, true);
  }
  function partLink(link) {
    if (!link) return null;
    if (link.kind === "url") return link.ref;
    if (link.kind === "page") return "pages/" + encodeURIComponent(link.ref);
    if (link.kind === "pr") { const m = /^([^/]+)\/([^#]+)#(\d+)$/.exec(link.ref); return m ? "https://github.com/" + m[1] + "/" + m[2] + "/pull/" + m[3] : null; }
    return null;
  }
  function diagram(box, w) {
    const r = w.reading || {}, d = r.data || {}, o = w.options || {};
    const wrap = el("div", "dg");
    const bar = el("div", "dg-bar");
    const stage = el("div", "dg-stage");
    const plane = el("div", "dg-plane");
    stage.appendChild(plane);
    const tip = el("div", "dg-tip");
    tip.hidden = true;
    stage.appendChild(tip);
    const src = el("pre", "dg-source", o.source || "");
    src.hidden = true;
    wrap.appendChild(bar); wrap.appendChild(stage); wrap.appendChild(src);
    if (o.caption) wrap.appendChild(el("div", "dg-caption", o.caption));
    box.appendChild(wrap);
    if (r.state === "failed") {
      stage.appendChild(el("div", "empty", "This diagram isn't drawn: " + (r.why || "the store could not lay it out") + ". Its source is below."));
      src.hidden = false;
      return;
    }
    let scale = 1, fitScale = 1, x = 0, y = 0, size = { w: d.width || 800, h: d.height || 600 };
    const pct = el("span", "dg-pct", "100%");
    const apply = () => { plane.style.transform = "translate(" + x + "px," + y + "px) scale(" + scale + ")"; pct.textContent = Math.round(scale / fitScale * 100) + "%"; };
    const fit = () => {
      const width = stage.clientWidth || 800;
      fitScale = Math.min(1.25, width / size.w);
      scale = fitScale; x = (width - size.w * scale) / 2; y = 0;
      // fit to the width, its whole height shown (the page scrolls); a very tall one is held to a tall stage and pans
      stage.style.height = Math.min(Math.max(size.h * scale, 160), document.fullscreenElement === wrap ? window.innerHeight - 90 : 1600) + "px";
      apply();
    };
    const zoom = (factor, cx, cy) => {
      const next = Math.min(fitScale * 6, Math.max(fitScale * 0.5, scale * factor));
      const px = cx === undefined ? stage.clientWidth / 2 : cx, py = cy === undefined ? stage.clientHeight / 2 : cy;
      x = px - (px - x) * next / scale; y = py - (py - y) * next / scale; scale = next; apply();
    };
    const tool = (name, hint, act, text) => { const b = button(name, hint, act, text ? "worded" : ""); if (text) b.appendChild(el("span", "", text)); bar.appendChild(b); return b; };
    tool("down", "Zoom out", () => zoom(1 / 1.25));
    bar.appendChild(pct);
    tool("up", "Zoom in", () => zoom(1.25));
    tool("eye", "Fit the whole diagram in the widget", fit, "Fit");
    const lookBox = el("span", "dg-looks");
    (d.looks || []).forEach(name => {
      const b = el("button", "dg-look", LOOK_WORDS[name] || name); b.type = "button";
      b.setAttribute("data-hint", name === "holo" ? "The holo look: glowing wireframe" : "The plain look: clean cards");
      b.addEventListener("click", () => { try { localStorage.setItem(LOOK_KEY, name); } catch (e) { /* this viewer only */ } draw(name); });
      lookBox.appendChild(b);
    });
    bar.appendChild(lookBox);
    // the route first (groups folded, explanations on hover); every part and its explanation on demand
    let detail = "route", look = lookNow(d);
    const detailBtn = tool("plus", "Show every part and what each does", () => { detail = detail === "route" ? "full" : "route"; draw(look); }, "All parts");
    tool("page", "Show the text this diagram is drawn from", () => { src.hidden = !src.hidden; });
    tool("share", "Full screen", () => { if (document.fullscreenElement) document.exitFullscreen(); else if (wrap.requestFullscreen) wrap.requestFullscreen(); });
    document.addEventListener("fullscreenchange", () => setTimeout(fit, 60));
    stage.addEventListener("wheel", ev => {
      if (!(ev.ctrlKey || ev.metaKey)) return;
      ev.preventDefault();
      const at = stage.getBoundingClientRect();
      zoom(ev.deltaY < 0 ? 1.12 : 1 / 1.12, ev.clientX - at.left, ev.clientY - at.top);
    }, { passive: false });
    let drag = null;
    stage.addEventListener("pointerdown", ev => { if (ev.target.closest("a")) return; drag = { sx: ev.clientX, sy: ev.clientY, x, y }; stage.setPointerCapture(ev.pointerId); stage.classList.add("dragging"); });
    stage.addEventListener("pointermove", ev => { if (!drag) return; x = drag.x + ev.clientX - drag.sx; y = drag.y + ev.clientY - drag.sy; apply(); });
    stage.addEventListener("pointerup", () => { drag = null; stage.classList.remove("dragging"); });
    stage.addEventListener("dblclick", fit);
    async function draw(chosen) {
      look = chosen;
      lookBox.querySelectorAll(".dg-look").forEach(b => b.classList.toggle("on", b.textContent === (LOOK_WORDS[look] || look)));
      detailBtn.querySelector("span").textContent = detail === "route" ? "All parts" : "The route";
      detailBtn.setAttribute("data-hint", detail === "route" ? "Show every part and what each does" : "Back to the route: the numbered steps, groups folded");
      let answer = null;
      try {
        const got = await fetch("api/pages/" + id + "/widgets/" + encodeURIComponent(w.id) + "/diagram?look=" + look + "&theme=dark&detail=" + detail, { credentials: "same-origin" });
        answer = got.ok ? await got.json() : null;
      } catch (e) { answer = null; }
      plane.textContent = "";
      if (!answer || answer.state !== "ok") {
        plane.appendChild(el("div", "empty", answer && answer.why ? "This diagram isn't drawn: " + answer.why + "." : "The drawing is on the live page; its source is below."));
        src.hidden = false;
        return;
      }
      const svg = cleanSvg(answer.svg);
      if (!svg) { plane.appendChild(el("div", "empty", "The drawing could not be read; its source is below.")); src.hidden = false; return; }
      size = { w: answer.width, h: answer.height };
      plane.style.width = size.w + "px"; plane.style.height = size.h + "px";
      plane.appendChild(svg);
      // every named part is reachable from the keyboard, in the route's order: a link opens its page, a folded group
      // unfolds, any other says what it is
      (answer.nodes || []).forEach(n => {
        const href = partLink(n.link);
        const folded = !!(n.members && n.members.length);
        const hit = el(href ? "a" : "button", "dg-hit" + (n.group ? " group" : "") + (n.link ? " linked" : "") + (folded ? " folded" : ""));
        if (!href) { hit.type = "button"; if (folded) hit.addEventListener("click", ev => { if (!ev.defaultPrevented) { detail = "full"; draw(look); } }); }
        const [bx, by, bw, bh] = n.box;
        Object.assign(hit.style, { left: bx + "px", top: by + "px", width: bw + "px", height: n.group ? "26px" : bh + "px" });
        const where = n.link ? (n.link.kind === "card" ? " · ticket " + n.link.ref : n.link.kind === "pr" ? " · opens " + n.link.ref : n.link.kind === "page" ? " · opens its page" : " · opens the link") : "";
        hit.dataset.tip = (n.step ? n.step + ". " : "") + (n.hint || n.title) + where + (folded ? " · its parts: " + n.members.join(", ") + " (open to show them)" : "");
        const show = () => { tip.textContent = hit.dataset.tip; tip.hidden = false; };
        hit.addEventListener("pointerenter", show);
        hit.addEventListener("focus", () => { show(); const at = stage.getBoundingClientRect(), r = hit.getBoundingClientRect(); tip.style.left = Math.min(r.left - at.left, at.width - 300) + "px"; tip.style.top = (r.bottom - at.top + 8) + "px"; });
        hit.addEventListener("blur", () => { tip.hidden = true; });
        hit.addEventListener("pointermove", ev => { const at = stage.getBoundingClientRect(); tip.style.left = Math.min(ev.clientX - at.left + 14, at.width - 300) + "px"; tip.style.top = (ev.clientY - at.top + 16) + "px"; });
        hit.addEventListener("pointerleave", () => { tip.hidden = true; });
        hit.setAttribute("aria-label", n.title + ": " + (n.hint || ""));
        if (href) { hit.href = href; if (n.link.kind !== "page") { hit.target = "_blank"; hit.rel = "noopener noreferrer"; } }
        plane.appendChild(hit);
      });
      fit();
    }
    draw(look);
    new ResizeObserver(() => fit()).observe(stage);
  }

  function body(box, w) {
    const r = w.reading || {};
    const d = r.data;
    const o = w.options || {};
    if (w.kind === "note") { liveInline = d && d.inline; try { return note(box, o.text || ""); } finally { liveInline = null; } }
    if (w.kind === "diagram") return diagram(box, w);
    if (w.kind === "decisions") {
      const ul = el("ul", "items decisions");
      (o.items || []).forEach(item => {
        const li = el("li", "decision");
        li.appendChild(el("span", "t", item.what));
        const said = [item.who, item.when].filter(Boolean).join(" · ");
        if (said) li.appendChild(el("span", "d", said));
        if (item.why) { const why = el("div", "d why-line", item.why); li.appendChild(why); }
        ul.appendChild(li);
      });
      if (!(o.items || []).length) return box.appendChild(el("div", "empty", "No decisions yet."));
      return box.appendChild(ul);
    }
    if (w.kind === "html") return frame(box, o.html || "", d ? d.json : null, w.id);
    if (w.kind === "embed") {
      const a = el("a", "", "Open the page"); a.href = "pages/" + encodeURIComponent(o.page || ""); a.className = "chip ok";
      return box.appendChild(a);
    }
    const items = w.kind === "checklist" && !w.source ? (o.items || []) : null;
    // A written table: its columns and rows are in its options, not read from a source.
    const written = w.kind === "table" && !w.source && Array.isArray(o.rows) ? { columns: o.columns || [], rows: o.rows } : null;
    if (written) return table(box, written, o, true);
    if (!d && !items) {
      box.appendChild(el("div", "empty", shownCopy && cappedIds.has(w.id) ? "Not kept in this copy: its numbers were too large to keep."
        : r.state === "waiting" ? "Reading…" : "Nothing to show yet."));
      return;
    }
    if (w.kind === "email") return emails(box, d);
    if (w.kind === "progress") return progress(box, d, o, w);
    if (w.kind === "board") return board(box, w, d, o);
    if (w.kind === "video") return clips(box, d);
    if (w.kind === "picture") {
      if (o.ticket && r.state === "waiting") return box.appendChild(el("div", "empty", "Waiting for a matching design render."));
      return pictures(box, d);
    }
    if (w.kind === "flow") {
      // A Sankey of work (docs/pages.md, "Flows, heatmaps and timelines"): every node a stage, every band a count.
      if (!d.links.length) return box.appendChild(el("div", "empty", "Nothing flowed yet."));
      return chart(box, {
        tooltip: { trigger: "item", backgroundColor: "#e8ffe0", borderWidth: 0, textStyle: { color: "#000500" } },
        series: [{ type: "sankey", left: 4, right: 90, top: 8, bottom: 8, nodeGap: 10, nodeWidth: 10, emphasis: { focus: "adjacency" },
          lineStyle: { color: "gradient", opacity: 0.35 }, label: { color: C.ink2, fontFamily: C.sans, fontSize: 12 },
          data: d.nodes.map(name => ({ name })), links: d.links.map(l => ({ source: l.from, target: l.to, value: scaled(l.value, o) })) }],
      });
    }
    if (w.kind === "heatmap") {
      if (!d.cells.length) return box.appendChild(el("div", "empty", "Nothing to show yet."));
      return chart(box, {
        tooltip: { trigger: "item", backgroundColor: "#e8ffe0", borderWidth: 0, textStyle: { color: "#000500" },
          formatter: p => d.y[p.value[1]] + " · " + d.x[p.value[0]] + ": " + number(p.value[2], o) },
        grid: { left: 8, right: 8, top: 8, bottom: 36, containLabel: true },
        xAxis: Object.assign({ type: "category", data: d.x.map(String), splitArea: { show: false } }, axis),
        yAxis: Object.assign({ type: "category", data: d.y.map(String), splitArea: { show: false } }, axis),
        visualMap: { min: 0, max: d.max || 1, calculable: false, orient: "horizontal", left: "center", bottom: 0, itemHeight: 90, itemWidth: 10,
          textStyle: { color: C.ink3, fontSize: 11 }, inRange: { color: [C.ring, C.series[0]] } },
        series: [{ type: "heatmap", data: d.cells, itemStyle: { borderColor: "transparent", borderWidth: 2, borderRadius: 3 } }],
      });
    }
    if (w.kind === "timeline") {
      if (!d.moments.length) return box.appendChild(el("div", "empty", "Nothing happened yet."));
      const ol = el("ol", "timeline"), wrap = el("div", "scroll");
      d.moments.slice().reverse().forEach(m => {
        const li = el("li", "moment");
        li.appendChild(el("span", "moment-at", typeof m.at === "string" && /^\d{4}-\d{2}-\d{2}T/.test(m.at) ? m.at.slice(5, 16).replace("T", " ") : String(m.at)));
        const t = el("span", "t", m.title);
        if (m.link) { const a = el("a"); a.href = m.link; a.target = "_blank"; a.rel = "noopener noreferrer"; a.appendChild(t); li.appendChild(a); }
        else li.appendChild(t);
        if (m.detail) li.appendChild(el("span", "d", m.detail));
        ol.appendChild(li);
      });
      wrap.appendChild(ol); return box.appendChild(wrap);
    }
    if (w.kind === "number") {
      const big = el("div", "big", number(d.value, o));
      if (o.unit) big.appendChild(el("span", "unit", o.unit));
      box.appendChild(big);
      if (d.delta !== null && d.delta !== undefined) {
        const better = o.lower_is_better ? d.delta < 0 : d.delta > 0;
        const cls = d.delta === 0 ? "flat" : better ? "up" : "down";
        box.appendChild(el("div", "delta " + cls, (d.delta > 0 ? "▲ " : d.delta < 0 ? "▼ " : "") + number(Math.abs(d.delta), o) + " from " + number(d.previous, o)));
      }
      return;
    }
    if (w.kind === "series") {
      const xs = d.points.map(p => p.x);
      const short = xs.map(x => typeof x === "string" && /^\d{4}-\d{2}-\d{2}/.test(x) ? x.slice(5, 10) : x);
      return chart(box, {
        legend: d.names.length > 1 ? { top: 0, right: 0, textStyle: { color: C.ink3 } } : undefined,
        xAxis: Object.assign({ type: "category", data: short, boundaryGap: false }, axis),
        yAxis: Object.assign({ type: "value" }, axis),
        series: d.names.map((name, i) => ({ name, type: "line", smooth: true, showSymbol: d.points.length < 20, symbolSize: 5,
          lineStyle: { width: 2.5 }, areaStyle: i === 0 ? { opacity: 0.12 } : undefined, data: d.points.map(p => scaled(p.y[i], o)) })),
      });
    }
    if (w.kind === "bars") {
      const bars = d.bars.slice().sort((a, b) => (b.value || 0) - (a.value || 0));
      return chart(box, {
        tooltip: { trigger: "item", backgroundColor: "#e8ffe0", borderWidth: 0, textStyle: { color: "#000500" } },
        xAxis: Object.assign({ type: "value" }, axis),
        yAxis: Object.assign({ type: "category", inverse: true, data: bars.map(b => String(b.label)) }, axis, { axisLabel: { color: C.ink2, fontSize: 12 } }),
        series: [{ type: "bar", barMaxWidth: 18, itemStyle: { borderRadius: [0, 6, 6, 0] },
          // Below zero loses money: drawn in red, never only by its sign.
          data: bars.map(b => ({ value: scaled(b.value, o), itemStyle: b.value < 0 ? { color: C.red || "#e5484d" } : undefined })),
          label: { show: true, position: "right", color: C.ink, fontFamily: C.mono, fontSize: 11, formatter: p => number(p.value, Object.assign({}, o, { cents: false })) } }],
      });
    }
    if (w.kind === "table") return table(box, d, o, false);
    const list = items || d.items;
    const ul = el("ul", "items"), wrap = el("div", "scroll");
    list.forEach(item => {
      const li = el("li", item.done ? "done" : "");
      if (w.kind === "checklist") {
        const box = el("span", "check" + (item.done ? " done" : ""));
        if (editable && !w.source && !(lastLive && lastLive.page.may && !lastLive.page.may.edit)) {
          box.classList.add("tick");
          box.setAttribute("data-hint", item.done ? "Mark as not done (a new version, under your name)" : "Mark as done (a new version, under your name)");
          box.addEventListener("click", () => tick(w.id, list.indexOf(item)));
        }
        li.appendChild(box);
      }
      const title = el("span", "t", item.title || item.text || "–");
      if (item.link) { const a = el("a"); a.href = item.link; a.target = "_blank"; a.rel = "noopener noreferrer"; a.appendChild(title); li.appendChild(a); }
      else li.appendChild(title);
      if (item.project) li.appendChild(el("span", "d", item.project));
      if (item.state) li.appendChild(el("span", "st st-" + String(item.state).replace(/[^a-z_]/g, ""), String(item.state).replace(/_/g, " ")));
      if (item.detail || item.who) li.appendChild(el("span", "d", [item.who, item.detail].filter(Boolean).join(" · ")));
      ul.appendChild(li);
    });
    if (!list.length) return box.appendChild(el("div", "empty", "Nothing here."));
    wrap.appendChild(ul); box.appendChild(wrap);
  }

  // -- what the store took out, and what VECTOR typed (docs/pages.md, "Names
  // are not kept", "Typed figures"). A marker the store left where a name was
  // becomes a chip that says why; a figure in a widget VECTOR wrote is shown
  // as typed, not read from a system.
  const MARKERS = { "[name taken out]": "a name", "[email taken out]": "an email address", "[phone number taken out]": "a phone number",
    "[handle taken out]": "a handle" };
  const WHY_TAKEN = "customers' names are not kept here";
  const MARKER_RE = /\[(?:name|email|phone number|handle) taken out\]/g;
  const FIGURE_RE = /\d{4}-\d{2}-\d{2}|(?:[$€£]\s?)?[-+]?\d[\d,]*(?:\.\d+)?(?:\s?(?:%|[kKmM]\b|bn\b))?/g;
  function rewrite(root, typed) {
    // Text nodes only, outside charts and the page's own furniture; built as elements, never parsed as HTML.
    const found = { taken: new Set(), typed: false };
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: n => n.parentNode.closest("svg, .w-foot, .work-panel, .chip, .screen-note, .typed-note")
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
    const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(node => {
      const text = node.nodeValue, parts = [];
      let last = 0, m;
      // Mark figures in authored prose, excluding live readings and item metadata.
      const re = new RegExp(MARKER_RE.source + (typed && !node.parentNode.closest(".d, .live-number") ? "|" + FIGURE_RE.source : ""), "g");
      while ((m = re.exec(text))) {
        if (!m[0]) { re.lastIndex++; continue; }
        if (/^\d{4}-\d{2}-\d{2}$/.test(m[0])) continue;
        if (m.index > last) parts.push(document.createTextNode(text.slice(last, m.index)));
        if (MARKERS[m[0]]) {
          found.taken.add(MARKERS[m[0]]);
          const chip = el("span", "taken", m[0].slice(1, -1)); chip.setAttribute("data-hint", MARKERS[m[0]][0].toUpperCase() + MARKERS[m[0]].slice(1) + " was taken out here: " + WHY_TAKEN);
          parts.push(chip);
        } else {
          found.typed = true;
          const fig = el("span", "typed", m[0]); fig.setAttribute("data-hint", "VECTOR typed this figure; it was not read from a system");
          parts.push(fig);
        }
        last = m.index + m[0].length;
      }
      if (!parts.length) return;
      if (last < text.length) parts.push(document.createTextNode(text.slice(last)));
      parts.forEach(part => node.parentNode.insertBefore(part, node));
      node.remove();
    });
    return found;
  }

  const openThreads = new Set();
  const openWork = new Set();

  function panelWork(w, reading) {
    const panel = el("dl", "work-panel");
    const source = w.source;
    const revision = w.revision;
    const rows = source ? [
      ["Source", source.name],
      ["Parameters", Object.entries(source.params || {}).map(([k, v]) => k + " " + JSON.stringify(v)).join(", ") || "None"],
      ["Read", every(w.every) || "When the page is read"],
      ["Last reading", reading.as_of ? when(reading.as_of) : "No recorded reading"],
      ["Last tried", reading.tried_at || reading.as_of ? when(reading.tried_at || reading.as_of) : "No recorded attempt"],
      ["State", reading.state + (reading.why ? ": " + reading.why : "")]
    ] : [
      ["Source", w.kind === "embed" ? "Embedded dossier" : "Page declaration"],
      ["Parameters", "None"],
      ["Last reading", "No source reading"]
    ];
    if (revision) {
      rows.push(["Panel version", String(revision.number)]);
      rows.push(["Last edited", when(revision.at)]);
      rows.push(["Edited by", revision.by === "person" ? "A person" : revision.by === "vector" ? "VECTOR" : revision.by === "ghost" ? ghostName({ kind: "ghost" }) : "Unknown"]);
    }
    rows.forEach(([k, v]) => { panel.appendChild(el("dt", "", k)); panel.appendChild(el("dd", "", v)); });
    return panel;
  }

  function widget(w) {
    const r = w.reading || { state: "ok" };
    const card = el("section", ["w", "k-" + w.kind, w.size || "standard", "state-" + r.state, r.stale ? "stale" : ""].join(" "));
    if (w.hint) card.title = w.hint;
    const head = el("div", "w-head");
    head.appendChild(el("div", "callsign", w.title));
    const state = STATES[r.state] || STATES.failed;
    const work = button(w.source ? state[0] : "eye", "Show the work" + (w.source ? " · " + state[2] : ""), () => {
      const open = card.querySelector(".work-panel");
      if (open) { open.remove(); openWork.delete(w.id); }
      else { card.insertBefore(panelWork(w, r), card.querySelector(".w-body")); openWork.add(w.id); }
      work.setAttribute("aria-expanded", String(openWork.has(w.id)));
    }, "work-toggle " + (w.source ? state[1] : ""));
    work.setAttribute("aria-expanded", String(openWork.has(w.id)));
    head.appendChild(work);
    if (editable) {
      const open = threads.filter(t => t.widget === w.id && t.anchor === "here" && t.state === "open").length;
      const toggle = button("comment", open ? open + " open comment" + (open > 1 ? "s" : "") + " on this widget" : "Comment on this widget, or ask VECTOR to change it",
        () => {
          const panel = card.querySelector(".comments");
          if (panel) { panel.remove(); openThreads.delete(w.id); }
          else { card.appendChild(commentPanel(w.id)); openThreads.add(w.id); }
          toggle.setAttribute("aria-expanded", String(openThreads.has(w.id)));
        }, open ? "has" : "");
      toggle.setAttribute("aria-expanded", String(openThreads.has(w.id)));
      if (open) toggle.appendChild(el("span", "count", String(open)));
      head.appendChild(toggle);
    }
    card.appendChild(head);
    if (openWork.has(w.id)) card.appendChild(panelWork(w, r));
    const box = el("div", "w-body");
    card.appendChild(box);
    body(box, w);
    const byAgent = w.wrote === "vector" || w.wrote === "ghost";
    const typedKinds = byAgent && !w.source && ["note", "decisions", "checklist"].includes(w.kind);
    const marked = rewrite(head, byAgent), inBody = rewrite(box, typedKinds);
    const taken = new Set([...marked.taken, ...inBody.taken]);
    if (taken.size) {
      const said = [...taken].join(" and ");
      card.appendChild(el("div", "screen-note", said[0].toUpperCase() + said.slice(1) + (taken.size > 1 ? " were" : " was") + " taken out: " + WHY_TAKEN + "."));
    }
    if (marked.typed || inBody.typed) {
      const n = el("div", "typed-note", "Figures in a dotted box were typed by " + (w.wrote === "ghost" ? ghostName(lastLive && lastLive.page && lastLive.page.made_by) : "VECTOR") + ", not read from a system.");
      card.appendChild(n);
    }
    if (w.lease) {
      // Someone is typing in this note now (docs/pages.md, "One editor at a time").
      const held = el("div", "lease", (w.lease.kind === "vector" ? "VECTOR" : w.lease.name || "Someone") + " is editing this note");
      held.setAttribute("data-hint", "One editor at a time: others wait until " + when(w.lease.until) + " or until they are done");
      card.appendChild(held);
    }
    if (w.set_aside && editable) {
      const author = w.set_aside.by && w.set_aside.by.kind === "ghost" ? ghostName(w.set_aside.by) : "VECTOR";
      const aside = el("button", "aside-chip", author + " proposed a change · See");
      aside.type = "button";
      aside.setAttribute("data-hint", "Your edit is still on this panel. See the proposed change.");
      aside.addEventListener("click", async () => {
        const answer = await fetch("api/pages/" + id, { cache: "no-store", credentials: "same-origin" });
        const page = answer.ok ? await answer.json() : null;
        const theirs = page && page.set_aside && page.set_aside[w.id] && page.set_aside[w.id].widget;
        const panel = el("div", "aside-panel");
        if (!theirs) panel.appendChild(el("div", "empty", author + " proposed removing this panel."));
        else {
          panel.appendChild(el("div", "callsign", theirs.title || w.title));
          const o = theirs.options || {};
          if (o.text) panel.appendChild(el("div", "note", o.text));
          (o.items || []).forEach(i => panel.appendChild(el("div", "d", (i.done ? "✓ " : "· ") + (i.text || i.what || ""))));
          if (theirs.source) panel.appendChild(el("div", "d", "Reads " + theirs.source.name));
        }
        aside.replaceWith(panel);
      });
      card.appendChild(aside);
    }
    if (r.why && r.state !== "ok") card.appendChild(el("div", "why", r.why));
    // What the source says of itself (docs/pages.md, "What a source says of itself"): why a figure is blank (never a
    // zero), a stale copy, which figures are estimates (on hover), and the source's own page.
    if (r.state === "ok" && (r.unavailable || []).length) {
      const why = el("div", "why source-why", r.unavailable.map(u => u.reason).join(" "));
      why.setAttribute("data-hint", "What the source says: " + r.unavailable.map(u => u.section.replace(/_/g, " ")).join(", "));
      card.appendChild(why);
    }
    if ((r.estimates || []).length || r.source_link) {
      const foot = el("div", "source-foot");
      if ((r.estimates || []).length) {
        const est = el("span", "chip estimate", "≈ estimate");
        est.setAttribute("data-hint", r.estimates.map(e => e.basis).join(" "));
        foot.appendChild(est);
      }
      if (r.source_link) {
        const a = el("a", "chip", "Open the source"); a.href = r.source_link; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.setAttribute("data-hint", "The business's own page these numbers come from");
        foot.appendChild(a);
      }
      card.appendChild(foot);
    }
    if (w.source && shownCopy) {
      // A copy as shown: the reading kept then, never read again.
      const foot = el("div", "w-foot");
      foot.appendChild(el("span", "", r.as_of ? "read " + when(r.as_of) : "no reading then"));
      foot.setAttribute("data-hint", "When this number was read, as it was shown");
      card.appendChild(foot);
    } else if (w.source) {
      const foot = el("div", "w-foot");
      foot.appendChild(el("span", "", [ago(r.age_s) || (r.state === "waiting" ? "waiting" : ""), every(w.every)].filter(Boolean).join(" · ")));
      foot.setAttribute("data-hint", "How old this reading is, and how often the lab reads it for this page");
      card.appendChild(foot);
    }
    if (editable && openThreads.has(w.id)) card.appendChild(commentPanel(w.id));
    return card;
  }

  // A deck (docs/pages.md, "A deck"): one widget a slide, full size, for a call. The arrows (and the keyboard's) move
  // between them; the slide stays where it was when the page's numbers refresh. Every slide's numbers are live.
  // Present mode (docs/pages.md, "Present mode") draws any page this way for a shared screen: big type, a
  // few numbers side by side or one other widget a slide, one page at a time, and none of the editing around it.
  let slide = 0;
  const MAX_NUMBERS_A_SLIDE = 3;
  function slidesOf(live) {
    if (live.layout === "deck" || !present) return live.widgets.map(w => [w]);
    const out = [];
    live.widgets.forEach(w => {
      const prev = out[out.length - 1];
      if (w.kind === "number" && prev && prev[0].kind === "number" && prev.length < MAX_NUMBERS_A_SLIDE) prev.push(w);
      else out.push([w]);
    });
    return out;
  }
  function deck(live) {
    const slides = slidesOf(live);
    const n = slides.length;
    // On the desk's shared screen VECTOR turns the slides (`slide`): the screen follows the one it names.
    if (desk && live.present && Number.isInteger(live.present.slide)) slide = live.present.slide;
    slide = Math.max(0, Math.min(slide, n - 1));
    const box = el("div", "deck");
    const stage = el("div", "deck-stage" + (slides[slide].length > 1 ? " several" : ""));
    slides[slide].forEach(w => { const card = widget(w); card.classList.add("slide"); stage.appendChild(card); });
    box.appendChild(stage);
    const names = slides.map(ws => ws.map(w => w.title).join(" · "));
    const bar = el("div", "deck-bar");
    const go = to => { slide = Math.max(0, Math.min(to, n - 1)); last = ""; draw(live); };
    if (!desk) {
      const prev = button("up", "The slide before (←)", () => go(slide - 1)); prev.disabled = slide === 0;
      bar.appendChild(prev);
    }
    const count = el("span", "deck-count", (slide + 1) + " / " + n);
    count.setAttribute("data-hint", names[slide]);
    bar.appendChild(count);
    if (!desk) {
      const next = button("down", "The next slide (→)", () => go(slide + 1)); next.disabled = slide === n - 1;
      bar.appendChild(next);
    }
    const dots = el("div", "deck-dots");
    slides.forEach((ws, i) => {
      const dot = el("button", "deck-dot" + (i === slide ? " on" : ""));
      dot.type = "button"; dot.setAttribute("aria-label", names[i]); dot.setAttribute("data-hint", names[i]);
      dot.addEventListener("click", () => go(i));
      dots.appendChild(dot);
    });
    bar.appendChild(dots);
    box.appendChild(bar);
    deckKeys = event => {
      if (event.target && /input|textarea/i.test(event.target.tagName)) return;
      if (event.key === "ArrowRight" || event.key === "PageDown" || (present && event.key === " ")) { event.preventDefault(); go(slide + 1); }
      if (event.key === "ArrowLeft" || event.key === "PageUp") go(slide - 1);
      if (event.key === "Escape" && present && !desk) setPresent(false);
    };
    return box;
  }
  let deckKeys = null;
  document.addEventListener("keydown", event => { if (deckKeys && lastLive && (lastLive.layout === "deck" || present)) deckKeys(event); });
  function setPresent(on) {
    present = on;
    document.body.classList.toggle("present", on);
    const url = new URL(location.href);
    if (on) url.searchParams.set("present", "1"); else url.searchParams.delete("present");
    history.replaceState(null, "", url);
    try {
      if (on && document.documentElement.requestFullscreen && !document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => {});
      if (!on && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    } catch (e) { /* a screen that has no full screen still presents */ }
    slide = 0; last = "";
    if (lastLive) draw(lastLive);
  }

  let meetingRow = null;
  let meetingLinks = [];
  let meetingsUnavailable = false;
  function drawMeetings() {
    meetingRow.textContent = "";
    meetingRow.hidden = !meetingsUnavailable && !meetingLinks.length;
    if (meetingRow.hidden) return;
    meetingRow.appendChild(el("h2", "", "Meetings"));
    if (meetingsUnavailable) {
      meetingRow.appendChild(el("span", "empty", "Meeting links could not be read. Trying again."));
      return;
    }
    for (const meeting of meetingLinks) {
      const day = new Intl.DateTimeFormat("sv-SE", { timeZone: zone, dateStyle: "short" }).format(new Date(meeting.start));
      const role = meeting.role === "agenda" ? "Agenda for " : "Outcome of ";
      const link = el("a", "chip", role + when(meeting.start));
      link.href = "https://calendar.google.com/calendar/r/day/" + day.replace(/-/g, "/");
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.setAttribute("data-hint", "Open this date in Google Calendar");
      link.setAttribute("aria-label", link.textContent + " (open date in Google Calendar)");
      meetingRow.appendChild(link);
    }
  }

  async function loadMeetings() {
    let links = [], unavailable = false;
    try {
      const answer = await fetch("api/pages/" + id + "/meetings", { cache: "no-store", credentials: "same-origin" });
      if (answer.ok) links = (await answer.json()).meetings;
      else unavailable = ![401, 403, 404, 410].includes(answer.status);
    } catch (e) {
      unavailable = true;
    }
    if (unavailable === meetingsUnavailable && JSON.stringify(links) === JSON.stringify(meetingLinks)) return;
    meetingLinks = links;
    meetingsUnavailable = unavailable;
    if (meetingRow) drawMeetings();
  }

  function draw(live) {
    charts.splice(0).forEach(c => c.dispose());
    const root = document.getElementById("page");
    root.textContent = "";
    meetingRow = null;
    const p = live.page;
    lastLive = live;
    versionBy = p.version_by || "vector";
    zone = live.time_zone || "UTC";
    document.title = p.title;
    const head = el("header", "page-head");
    if (p.made_by && p.made_by.kind === "vector") {
      const e = el("div", "emitter" + (p.state === "making" ? " working" : " ready"));
      const img = el("img"); img.src = (document.querySelector('meta[name="page-vector"]') || {}).content || "vector.webp"; img.alt = ""; e.appendChild(img); e.appendChild(el("span", "dot"));
      e.setAttribute("data-hint", p.state === "making" ? "VECTOR is making this page" : "Made by VECTOR");
      head.appendChild(e);
    }
    const h1 = el("h1", "", p.title); head.appendChild(h1); rewrite(h1, false);
    if (present && live.widgets.length) {
      // Present mode: the title, the slides, and a way out; nothing else competes for the room.
      if (!desk) { const out = el("div", "meta"); out.appendChild(button("x", "Leave present mode (Esc)", () => setPresent(false))); head.appendChild(out); }
      root.appendChild(head);
      root.appendChild(deck(live));
      return;
    }
    const meta = el("div", "meta");
    if (p.state === "making") meta.appendChild(el("span", "chip ok", "Making"));
    if (p.call) { const c = el("span", "chip", "Call " + p.call); c.setAttribute("data-hint", "Made in the founders' call of " + p.call); meta.appendChild(c); }
    const v = el("span", "chip mono", "v" + p.version); v.setAttribute("data-hint", "Version " + p.version + "; every version is kept"); meta.appendChild(v);
    const tz = el("span", "chip mono", zone.split("/").pop().replace(/_/g, " ")); tz.setAttribute("data-hint", "Times on this page are in " + zone); meta.appendChild(tz);
    if (p.review) {
      const r = el("span", "chip " + (p.review.due ? "warn" : ""), (p.review.due ? "Review due · " : "Review by ")
        + (p.review.why || p.review.by) + (p.review.owner ? " · " + p.review.owner : ""));
      r.setAttribute("data-hint", p.review.due ? "Its review date has come: check it still says what is true, then set the next date"
        : "When this page should be checked again, and who checks it");
      meta.appendChild(r);
    }
    if (p.reads && p.reads.slowed) {
      // Nobody has looked at this pinned page lately: its numbers are read once a day until someone does.
      const slow = el("span", "chip warn", "Read daily"); slow.setAttribute("data-hint", p.reads.why); meta.appendChild(slow);
    }
    if (editable) {
      meta.appendChild(button("share", "Share this page: with the company, a line of work or people inside it, or a frozen copy with people outside", openShare));
      meta.appendChild(button("calendar", "Set when this page is reviewed, and who reviews it (a later date marks it reviewed)", setReview));
      meta.appendChild(button("download", "Export this page as one file: the numbers as they read now, stamped with when and which version", () => {
        location.href = "api/pages/" + id + "/export"; }));
      const may = p.may || { edit: true, delete: true, audience: false };
      if (role === "owner") meta.appendChild(button("lock", "Who may edit this page, delete it, and change who may open it", setRights));
      if (may.delete) meta.appendChild(button("trash", "Delete this page: it can be restored for 30 days", deletePage, "warn"));
      meta.appendChild(button("keep", "Keep as shown now: this version with every number as it reads now, to open later as it was", keepShown));
      if (may.edit) meta.appendChild(button("edit", "Edit this page: its title, what it is about, its widgets, their order, its notes", startEdit));
      else { const ro = el("span", "chip", "Owners edit"); ro.setAttribute("data-hint", "Only the company's owners edit this page; comment to suggest a change"); meta.appendChild(ro); }
    }
    if (live.widgets.length && !exported) meta.appendChild(button("present", "Present this page on a shared screen: big type, a few numbers or one widget at a time (Esc leaves)", () => setPresent(true)));
    if (live.shown && !exported) {
      const open = el("a", "chip ok", "Open it live"); open.href = "pages/" + p.page_id;
      open.setAttribute("data-hint", "This is the page as it was shown; open it as it is now"); meta.appendChild(open);
    }
    head.appendChild(meta);
    root.appendChild(head);
    if (editable) {
      meetingRow = el("section", "page-meetings");
      root.appendChild(meetingRow);
      drawMeetings();
    }
    if (live.shown) root.appendChild(shownBanner(live));
    if (editable && copies.length) root.appendChild(copiesRow());
    if (notice) root.appendChild(screenNotice());
    if (live.layout === "deck" && live.widgets.length) { root.appendChild(deck(live)); if (editable) root.appendChild(pageComments()); return; }
    const grid = el("div", "grid layout-" + (live.layout || "grid"));
    live.widgets.forEach(w => grid.appendChild(widget(w)));
    root.appendChild(grid);
    if (editable) root.appendChild(pageComments());
  }

  // -- comments (docs/pages.md, "Comments"): on a widget, or the whole page; a
  // thread one reply deep, open or resolved; one whose widget left the page
  // says so. The way people review and steer VECTOR from the page.
  let threads = [];
  async function loadComments() {
    const got = await getJson("api/pages/" + id + "/comments").catch(() => null);
    if (!got) return false;
    const changed = JSON.stringify(got.comments) !== JSON.stringify(threads);
    threads = got.comments;
    return changed;
  }
  function who(by) { return by && by.kind === "person" ? (by.name || "a person") : by && by.kind === "vector" ? "VECTOR" : ghostName(by); }
  function thread(t) {
    const box = el("div", "thread" + (t.state === "resolved" ? " resolved" : ""));
    if (t.anchor === "gone") {
      const gone = el("div", "anchor-gone", "On " + (t.widget_title ? "“" + t.widget_title + "”" : "a widget") + ", no longer on the page (written on v" + t.version + ")");
      gone.setAttribute("data-hint", "The widget this was written on was taken off the page; the comment stays");
      box.appendChild(gone);
    }
    [t].concat(t.replies || []).forEach(c => {
      const line = el("div", "comment" + (c.by && c.by.kind === "vector" ? " vector" : ""));
      line.appendChild(el("span", "by", who(c.by) + (c.to_vector ? " → VECTOR" : "")));
      const words = el("span", "words", c.body); line.appendChild(words); rewrite(words, false);
      line.appendChild(el("span", "d", when(c.at)));
      box.appendChild(line);
    });
    const tools = el("div", "thread-tools");
    tools.appendChild(composer(t.widget, t.number, "Reply"));
    tools.appendChild(button(t.state === "open" ? "ok" : "up", t.state === "open" ? "Resolve this thread" : "Open this thread again", async () => {
      await fetch("api/pages/" + id + "/comments/" + t.number + "/state", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ state: t.state === "open" ? "resolved" : "open" }) });
      await loadComments(); last = ""; load();
    }));
    box.appendChild(tools);
    return box;
  }
  function composer(widgetId, parent, place) {
    const form = el("div", "composer");
    const text = el(parent ? "input" : "textarea", "edit-input comment-input"); text.placeholder = place || "Comment";
    if (!parent) text.rows = 2;
    form.appendChild(text);
    let ask = null;
    if (!parent) {
      const label = el("label", "ask"); ask = el("input"); ask.type = "checkbox";
      label.appendChild(ask); label.appendChild(document.createTextNode(" Ask VECTOR"));
      label.setAttribute("data-hint", "VECTOR reads it with the page and answers here; an owner's is also their direction to VECTOR");
      form.appendChild(label);
    }
    form.appendChild(button("send", parent ? "Send the reply" : "Post the comment", async () => {
      if (!text.value.trim()) return;
      const body = { body: text.value };
      if (parent) body.parent = parent; else if (widgetId) body.widget = widgetId;
      if (ask && ask.checked) body.to_vector = true;
      const answer = await fetch("api/pages/" + id + "/comments", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) });
      const said = await answer.json().catch(() => ({}));
      notice = said.screened || (!answer.ok ? { said: "Not posted: " + (said.error || answer.status), taken: [] } : null);
      if (answer.ok) {
        text.value = "";
        text.blur();
        last = "";
        load();
      } else {
        const error = form.querySelector(".comment-error") || form.appendChild(el("div", "comment-error"));
        error.setAttribute("role", "alert");
        error.textContent = notice.said;
      }
    }, "ok"));
    if (!parent) form.appendChild(el("div", "screen-rule", "Names are taken out where we can recognise them; a surname alone or a name in lower case is not caught."));
    return form;
  }
  function commentPanel(widgetId) {
    const panel = el("div", "comments");
    threads.filter(t => t.widget === widgetId && t.anchor === "here").forEach(t => panel.appendChild(thread(t)));
    panel.appendChild(composer(widgetId, null, "Comment on this widget"));
    return panel;
  }
  function pageComments() {
    const section = el("section", "page-comments");
    section.appendChild(el("div", "caption", "Comments on the page"));
    const here = threads.filter(t => t.anchor !== "here");
    here.forEach(t => section.appendChild(thread(t)));
    const elsewhere = threads.filter(t => t.anchor === "here" && t.state === "open").length;
    if (elsewhere) section.appendChild(el("div", "empty", elsewhere + " open on widgets above: the comment icon on each opens them."));
    section.appendChild(composer(null, null, "A comment on the whole page"));
    return section;
  }

  // -- as shown (docs/pages.md, "As shown"): a version with each reading as it
  // was when a call ended or a person kept it; drawn from what was kept.
  let shownCopy = null, copies = [], cappedIds = new Set();
  function shownBanner(live) {
    const s = live.shown, box = el("div", "shown-banner");
    const what = s.occasion === "call" && s.call ? "As shown on the call of " + s.call
      : s.occasion === "screen" ? "As shown on the shared screen, " + when(s.at) : "As kept " + when(s.at) + (s.by && s.by.kind === "person" ? " by a person" : "");
    box.appendChild(el("div", "callsign", what + " · v" + s.version + (s.label ? " · " + s.label : "")));
    (live.capped || []).forEach(c => {
      const kb = n => Math.round(n / 1024) + " KB";
      const why = c.bytes > live.cap.widget_bytes ? "its reading was " + kb(c.bytes) + ", over the " + kb(live.cap.widget_bytes) + " one widget keeps"
        : "the copy had reached the " + kb(live.cap.total_bytes) + " it keeps";
      box.appendChild(el("div", "d", "Not kept: " + (c.title || c.widget) + "'s numbers (" + why + ")."));
    });
    return box;
  }
  function copiesRow() {
    const row = el("div", "meta copies");
    row.appendChild(el("span", "empty", "As shown:"));
    copies.slice(0, 8).forEach(c => {
      const a = el("a", "chip", c.occasion === "call" && c.call ? "Call " + c.call : when(c.at)); a.href = "pages/" + id + "/shown/" + c.number;
      a.setAttribute("data-hint", "Open version " + c.version + " with its numbers as they were" + (c.label ? ": " + c.label : ""));
      row.appendChild(a);
    });
    return row;
  }
  // -- a page's life (docs/pages.md, "Life of a page"): deleted as a tombstone
  // that can be restored, a review-by date, a stamped export.
  const exported = !!document.querySelector('meta[name="page-export"]');
  async function post(path, body) {
    const answer = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    return [answer, await answer.json().catch(() => ({}))];
  }
  async function deletePage() {
    if (!confirm("Delete this page? It can be restored for 30 days; after that it is removed for good, unless it is pinned or has open work.")) return;
    const [answer, said] = await post("api/pages/" + id + "/delete");
    if (!answer.ok) { notice = { said: "Not deleted: " + (said.error || answer.status), taken: [] }; last = ""; load(); return; }
    last = ""; load();
  }
  function setReview() {
    const root = document.getElementById("page");
    if (root.querySelector(".review-form")) return;
    const form = el("div", "screened review-form");
    form.appendChild(el("div", "", "When should this page be checked again, and who checks it? (one of the company's people)"));
    const row = el("div", "meta");
    const date = el("input", "edit-input"); date.type = "date";
    const who = el("input", "edit-input"); who.placeholder = "Who reviews it";
    row.appendChild(date); row.appendChild(who);
    row.appendChild(button("ok", "Set the review", async () => {
      const [answer, said] = await post("api/pages/" + id + "/review", { by: date.value || null, owner: who.value.trim() || null });
      notice = answer.ok ? null : { said: "Not set: " + (said.error || answer.status), taken: [] };
      last = ""; load();
    }, "ok"));
    row.appendChild(button("x", "Close", () => form.remove()));
    form.appendChild(row);
    root.insertBefore(form, root.children[1] || null);
  }
  function setRights() {
    const root = document.getElementById("page");
    if (root.querySelector(".rights-form")) return;
    const current = (lastLive && lastLive.page.rights) || { edit: "members", delete: "members", audience: "owners" };
    const form = el("div", "screened rights-form");
    form.appendChild(el("div", "", "Who may do what to this page. An owner always may; VECTOR edits only when members may, and never deletes or widens it."));
    const row = el("div", "meta"), picks = {};
    [["edit", "Edit"], ["delete", "Delete"], ["audience", "Change who may open it"]].forEach(([k, label]) => {
      const pick = el("select", "edit-input"); pick.title = label;
      [["members", label + ": members"], ["owners", label + ": owners only"]].forEach(([v, t]) => { const o = el("option", "", t); o.value = v; o.selected = current[k] === v; pick.appendChild(o); });
      picks[k] = pick; row.appendChild(pick);
    });
    const open = el("select", "edit-input"); open.title = "The company's ghosts";
    [["closed", "Ghosts: members' pages only"], ["open", "Ghosts: open to them too"]].forEach(([v, t]) => { const o = el("option", "", t); o.value = v; o.selected = (current.ghosts || "closed") === v; open.appendChild(o); });
    open.setAttribute("data-hint", "An owners' page is closed to the company's ghosts unless you open it to them; a members' page is open to them already");
    if (lastLive && lastLive.page.audience === "owners") row.appendChild(open);
    row.appendChild(button("ok", "Save who may", async () => {
      const wanted = { edit: picks.edit.value, delete: picks.delete.value, audience: picks.audience.value };
      if (lastLive && lastLive.page.audience === "owners") wanted.ghosts = open.value;
      const [answer, said] = await post("api/pages/" + id + "/rights", wanted);
      notice = answer.ok ? null : { said: "Not changed: " + (said.error || answer.status), taken: [] };
      last = ""; load();
    }, "ok"));
    row.appendChild(button("x", "Close", () => form.remove()));
    form.appendChild(row);
    root.insertBefore(form, root.children[1] || null);
  }
  // -- sharing (docs/pages.md, "Sharing"): one control, two shapes.
  async function openShare() {
    const root = document.getElementById("page");
    const open = root.querySelector(".share-panel");
    if (open) { open.remove(); return; }
    const panel = el("div", "screened share-panel");
    const say = el("div", "share-said");
    panel.appendChild(button("x", "Close", () => panel.remove()));
    panel.appendChild(el("div", "callsign", "Inside the company"));
    const inside = el("div", "meta");
    const line = el("input", "edit-input"); line.placeholder = "A line of work";
    const people = el("input", "edit-input"); people.placeholder = "People, by name, comma separated";
    const share = async body => {
      const [answer, said] = await post("api/pages/" + id + "/share", body);
      say.textContent = answer.ok ? "Shared with " + said.people + (said.people === 1 ? " person" : " people") + ": it is in their Pages, and they were told."
        : "Not shared: " + (said.error || answer.status);
      drawLinks(links);
    };
    const all = el("button", "chip ok", "Everyone in the company"); all.type = "button"; all.addEventListener("click", () => share({ with: "company" }));
    all.setAttribute("data-hint", "Everyone who may open this page sees it in their Pages and is told");
    const byLine = el("button", "chip", "The people working on this line now"); byLine.type = "button"; byLine.addEventListener("click", () => share({ with: "line", line: line.value.trim() }));
    byLine.setAttribute("data-hint", "Lines of work have no member list yet: this reaches the people with open work in that line today, among those who may open this page");
    const byName = el("button", "chip", "These people"); byName.type = "button";
    byName.addEventListener("click", () => share({ with: "person", people: people.value.split(",").map(x => x.trim()).filter(Boolean) }));
    [all, line, byLine, people, byName].forEach(x => inside.appendChild(x));
    panel.appendChild(inside);
    const policy = await getJson("api/page-shares/policy").catch(() => null);
    panel.appendChild(el("div", "callsign", "Outside the company"));
    if (!policy || !policy.enabled) {
      panel.appendChild(el("div", "empty", "Sharing outside the company is off. An owner turns it on in the company's settings (the shelf)."));
    } else {
      panel.appendChild(el("div", "empty", "Each person outside gets their own link to a frozen copy of this page as it is now: no script, no way back in. "
        + (policy.lapse_by === "use" ? "It stays while it is opened, lapses after " + policy.lapse_days + " days unopened"
          : "It lapses " + policy.lapse_days + " days after it goes up (you are told three days before, and Keep gives it as many again)")
        + ", and you can revoke it any time. The owners are told."));
      const preview = button("eye", "Preview the exact copy that would leave", async () => {
        const [answer, said] = await post("api/pages/" + id + "/share", { with: "outside" });
        if (!answer.ok) { say.textContent = "Not shared: " + (said.error || answer.status); return; }
        const frame = el("iframe", "share-preview"); frame.setAttribute("sandbox", ""); frame.srcdoc = said.html;
        const rows = el("div", "invitees");
        const addRow = () => {
          const row = el("div", "invitee");
          const label = el("input", "edit-input"); label.placeholder = "Who it is for (optional)"; label.maxLength = 80;
          row.appendChild(label); row.appendChild(el("div", "hint", "A label so you can tell links apart. It stays private to you and the owners."));
          rows.appendChild(row);
        };
        addRow();
        const more = button("plus", "Another person: their own link", addRow);
        const go = button("ok", "Share this copy: one link for each person", async () => {
          const invitees = [...rows.querySelectorAll("input")].map(i => (i.value.trim() ? { label: i.value.trim() } : {}));
          const [a2, s2] = await post("api/page-shares/" + said.share_id + "/invite", { sha256: said.sha256, invitees });
          say.textContent = a2.ok ? "Shared. Each link appears below within minutes: copy it and send it yourself (nothing is emailed from the lab)."
            : "Not shared: " + (s2.error || a2.status);
          frame.remove(); rows.remove(); more.remove(); go.remove(); drawLinks(links);
        }, "ok");
        [frame, rows, more, go].forEach(x => panel.insertBefore(x, say));
      });
      panel.appendChild(preview);
    }
    panel.appendChild(say);
    const links = el("div", "share-links");
    panel.appendChild(links);
    drawLinks(links);
    root.insertBefore(panel, root.children[1] || null);
  }
  async function drawLinks(box) {
    const got = await getJson("api/pages/" + id + "/shares").catch(() => null);
    box.textContent = "";
    const list = ((got && got.shares) || []).filter(x => ["pending", "live", "shared", "revoking", "lapsing"].includes(x.state));
    if (!list.length) return;
    box.appendChild(el("div", "callsign", "Shared"));
    list.forEach(x => {
      const row = el("div", "share-row");
      const who = x.with === "outside" ? (x.label || "Someone outside") : x.with === "company" ? "Everyone in the company" : x.with === "line" ? "Line: " + x.line : "Named people";
      row.appendChild(el("span", "t", who));
      if (x.with === "outside") {
        row.appendChild(el("span", "d", x.state === "live" ? "opened " + (x.last_opened_at ? when(x.last_opened_at) : "not yet") + " · lapses " + when(x.lapses_at)
          : x.state === "pending" ? "going up" : x.state));
        if (x.url) {
          const copy = el("button", "chip ok", "Copy link"); copy.type = "button";
          copy.addEventListener("click", () => { navigator.clipboard && navigator.clipboard.writeText(x.url); copy.textContent = "Copied"; });
          row.appendChild(copy);
        }
        if (x.state === "live") row.appendChild(button("calendar", "Keep it: another " + ((lastLive && 30) || 30) + " days from now", async () => {
          await post("api/page-shares/" + x.share_id + "/keep"); drawLinks(box); }));
      }
      if (["pending", "live", "shared"].includes(x.state)) row.appendChild(button("x", x.with === "outside" ? "Revoke this link: removed within minutes" : "Stop sharing it",
        async () => { await post("api/page-shares/" + x.share_id + "/revoke"); drawLinks(box); }, "warn"));
      box.appendChild(row);
    });
  }
  function drawTombstone(stone) {
    const root = document.getElementById("page"); root.textContent = "";
    const box = el("div", "page-error tombstone");
    box.appendChild(el("h1", "", stone.title));
    box.appendChild(el("div", "", "This page was deleted " + when(stone.deleted_at) + ". It can be restored until " + when(stone.restore_until) + "."));
    if (editable) box.appendChild(button("up", "Restore this page", async () => { await post("api/pages/" + id + "/restore"); last = ""; load(); }, "ok"));
    root.appendChild(box);
  }

  async function keepShown() {
    const answer = await fetch("api/pages/" + id + "/keep", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: "{}" });
    const said = await answer.json().catch(() => ({}));
    notice = { said: answer.ok ? "Kept as shown now" + ((said.capped || []).length ? "; " + said.capped.length + " widget's numbers were too large to keep." : ".")
      : "Not kept: " + (said.error || answer.status), taken: [] };
    await loadCopies(); last = ""; load();
  }
  async function loadCopies() {
    const listed = await getJson("api/pages/" + id + "/shown").catch(() => null);
    copies = (listed && listed.shown) || [];
  }

  // What the screen took out of what this person just saved: said once, here,
  // never silently, with a way for an owner to say "that name is ours".
  let notice = null, role = null, lastLive = null;
  function screenNotice() {
    const box = el("div", "screened");
    box.appendChild(el("div", "", notice.said || ("Something was taken out: " + WHY_TAKEN + ".")));
    const words = [...new Set((notice.taken || []).filter(t => t.what === "name" && t.word).flatMap(t => t.word.replace(/^(Mr|Mrs|Ms|Mx|Dr|Miss|Mister|Madam|Sir|Dame)\.?\s+/, "").split(/\s+/)))];
    if (role === "owner" && words.length) {
      const row = el("div", "meta");
      row.appendChild(el("span", "empty", "One of the company's own? Keep it from now on:"));
      words.slice(0, 6).forEach(word => {
        const b = el("button", "chip ok", word); b.type = "button";
        b.setAttribute("data-hint", "Mark " + word + " as one of the company's own: it is no longer taken out of what anyone writes from now on");
        b.addEventListener("click", async () => {
          const answer = await fetch("api/pages/names", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: word.toLowerCase().replace(/['’]s$/, ""), allow: true }) });
          const said = await answer.json().catch(() => ({}));
          b.replaceWith(el("span", answer.ok ? "chip ok" : "chip warn", answer.ok ? word + " is kept from now on" : (said.error || "Not changed")));
        });
        row.appendChild(b);
      });
      box.appendChild(row);
    }
    const close = button("x", "Close", () => { notice = null; box.remove(); });
    box.appendChild(close);
    return box;
  }

  // -- editing (docs/pages.md, "Recall and edit"): a person changes the page's
  // title, about line, topics, widgets, their order and size, notes and
  // checklists; Save writes the next version under their own account. A
  // version saved meanwhile by someone else is never overwritten.
  let editing = null;
  function button(name, hint, onClick, cls) {
    const b = el("button", "ico btn" + (cls ? " " + cls : ""));
    b.type = "button";
    b.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true">' + ICONS[name] + "</svg>";  // fixed markup of this file
    b.setAttribute("data-hint", hint); b.setAttribute("aria-label", hint);
    b.addEventListener("click", onClick);
    return b;
  }
  function input(value, place, onInput, cls) {
    const i = el("input", "edit-input" + (cls ? " " + cls : "")); i.value = value || ""; i.placeholder = place; i.addEventListener("input", () => onInput(i.value));
    return i;
  }
  async function startEdit() {
    const answer = await fetch("api/pages/" + id, { cache: "no-store", credentials: "same-origin" });
    if (!answer.ok) return;
    const page = await answer.json();
    editing = { base: page.version, d: JSON.parse(JSON.stringify(page.declaration)), why: "", said: "" };
    drawEditor();
  }
  function drawEditor() {
    charts.splice(0).forEach(c => c.dispose());
    const root = document.getElementById("page"), d = editing.d;
    root.textContent = "";
    const head = el("header", "page-head editing");
    const titles = el("div", "edit-titles");
    titles.appendChild(input(d.title, "Title", v => { d.title = v; }, "big-input"));
    titles.appendChild(input(d.about, "What this page is about, in a line (so it is found again)", v => { d.about = v; }));
    titles.appendChild(input((d.topics || []).join(", "), "Topics, comma separated: signups, pricing", v => {
      d.topics = v.split(",").map(t => t.trim().toLowerCase()).filter(Boolean); }));
    head.appendChild(titles);
    const tools = el("div", "meta");
    tools.appendChild(input(editing.why, "What you changed, in a line", v => { editing.why = v; }, "why-input"));
    tools.appendChild(button("ok", "Save as the next version", saveEdit, "ok"));
    tools.appendChild(button("x", "Leave without saving", () => { releaseNotes(); editing = null; last = ""; load(); }));
    head.appendChild(tools);
    root.appendChild(head);
    if (editing.said) root.appendChild(el("div", "why", editing.said));
    root.appendChild(el("div", "screen-rule", "Names are taken out where we can recognise them: customers' names are not kept here. "
      + "A surname alone or a name in lower case is not caught, so leave them out."));
    const grid = el("div", "grid layout-" + (d.layout || "grid"));
    d.widgets.forEach((w, n) => grid.appendChild(editCard(w, n)));
    const add = el("section", "w compact add");
    add.appendChild(button("plus", "Add a note", () => { d.widgets.push({ id: freshId("note"), kind: "note", title: "Note", size: "wide", options: { text: "Write here." } }); drawEditor(); }));
    add.appendChild(button("plus", "Add a checklist", () => { d.widgets.push({ id: freshId("list"), kind: "checklist", title: "To do", size: "standard", options: { items: [] } }); drawEditor(); }));
    add.appendChild(el("span", "empty", "Add a note or a checklist"));
    grid.appendChild(add);
    root.appendChild(grid);
  }
  function freshId(stem) { let n = 1; while (editing.d.widgets.some(w => w.id === stem + n)) n++; return stem + n; }
  function editCard(w, n) {
    const d = editing.d, card = el("section", "w edit " + (w.size || "standard"));
    const head = el("div", "w-head");
    head.appendChild(input(w.title, "Title", v => { w.title = v; }));
    head.appendChild(button("up", "Move earlier", () => { if (n > 0) { d.widgets.splice(n - 1, 0, d.widgets.splice(n, 1)[0]); drawEditor(); } }));
    head.appendChild(button("down", "Move later", () => { if (n < d.widgets.length - 1) { d.widgets.splice(n + 1, 0, d.widgets.splice(n, 1)[0]); drawEditor(); } }));
    head.appendChild(button("x", "Take this widget off the page", () => { d.widgets.splice(n, 1); drawEditor(); }, "warn"));
    card.appendChild(head);
    const size = el("select", "edit-input");
    ["compact", "standard", "wide", "tall", "large"].forEach(s => { const o = el("option", "", s); o.value = s; o.selected = (w.size || "standard") === s; size.appendChild(o); });
    size.addEventListener("change", () => { w.size = size.value; drawEditor(); });
    size.title = "How much room it takes";
    card.appendChild(size);
    w.options = w.options || {};
    if (w.kind === "diagram" && !w.source) {
      const t = el("textarea", "edit-input note-input dg-edit"); t.value = w.options.source || ""; t.spellcheck = false;
      t.title = "The diagram's source (" + (w.options.lang === "mermaid" ? "Mermaid" : "D2") + "): the store draws it when you save";
      t.addEventListener("input", () => { w.options.source = t.value; });
      card.appendChild(t);
    } else if (w.kind === "note") {
      const t = el("textarea", "edit-input note-input"); t.value = w.options.text || ""; t.addEventListener("input", () => { w.options.text = t.value; });
      const said = el("div", "lease");
      t.addEventListener("focus", () => takeNote(w.id, t, said));
      t.addEventListener("input", () => takeNote(w.id, t, said));
      card.appendChild(t);
      card.appendChild(said);
    } else if (w.kind === "checklist" && !w.source) {
      const ul = el("ul", "items");
      (w.options.items = w.options.items || []).forEach((item, k) => {
        const li = el("li", item.done ? "done" : "");
        const box = el("input"); box.type = "checkbox"; box.checked = !!item.done; box.addEventListener("change", () => { item.done = box.checked; });
        li.appendChild(box);
        li.appendChild(input(item.text, "An item", v => { item.text = v; }));
        li.appendChild(button("x", "Remove this item", () => { w.options.items.splice(k, 1); drawEditor(); }));
        ul.appendChild(li);
      });
      card.appendChild(ul);
      card.appendChild(button("plus", "Add an item", () => { w.options.items.push({ text: "", done: false }); drawEditor(); }));
    } else {
      card.appendChild(el("div", "empty", w.source ? "Reads " + w.source.name + (w.every ? " · " + every(w.every) : "") : w.kind));
    }
    return card;
  }
  // One editor at a time on a note: the lease is taken on typing, renewed at most
  // every 30 seconds while typing, and let go on save or leave; a closed browser
  // stops renewing, so it lapses within 90 seconds.
  const notesHeld = {};
  async function takeNote(widgetId, area, said) {
    const now = Date.now();
    if (notesHeld[widgetId] && now - notesHeld[widgetId] < 30000) return;
    notesHeld[widgetId] = now;
    const [answer, got] = await post("api/pages/" + id + "/widgets/" + widgetId + "/lease", {});
    if (answer.status === 409) {
      delete notesHeld[widgetId];
      area.readOnly = true;
      said.textContent = ((got.holder || {}).kind === "vector" ? "VECTOR" : (got.holder || {}).name || "Someone") + " is editing this note; you can edit it when they are done.";
      setTimeout(() => { area.readOnly = false; said.textContent = ""; }, Math.max(5000, Date.parse(got.until || "") - Date.now() || 30000));
    } else if (answer.ok) { area.readOnly = false; said.textContent = ""; }
  }
  function releaseNotes() {
    Object.keys(notesHeld).forEach(widgetId => {
      fetch("api/pages/" + id + "/widgets/" + widgetId + "/lease", { method: "POST", keepalive: true, credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ release: true }) }).catch(() => {});
      delete notesHeld[widgetId];
    });
  }
  window.addEventListener("pagehide", releaseNotes);

  // A board (docs/pages.md, "A board"): columns of cards. Over a source it is what the source says; written on the page, a
  // person moves a card to the next or the previous column, and that is the page's next version under their name.
  function board(box, w, d, o) {
    const lanes = w.source ? ((d && d.lanes) || []) : (o.lanes || []);
    const wrap = el("div", "board");
    lanes.forEach((lane, li) => {
      const col = el("section", "board-lane");
      const head = el("div", "board-lane-head");
      head.appendChild(el("span", "", lane.name));
      head.appendChild(el("span", "board-count", String((lane.cards || []).length)));
      col.appendChild(head);
      (lane.cards || []).forEach((card, ci) => {
        const c = el("article", "board-card");
        const t = el("div", "t", card.text);
        if (card.link) { const a = el("a"); a.href = card.link; a.target = "_blank"; a.rel = "noopener noreferrer"; a.appendChild(t); c.appendChild(a); }
        else c.appendChild(t);
        if (card.detail || card.who) c.appendChild(el("div", "d", [card.who, card.detail].filter(Boolean).join(" · ")));
        if (!w.source && editable && !(lastLive && lastLive.page.may && !lastLive.page.may.edit)) {
          const moves = el("div", "board-moves");
          if (li > 0) moves.appendChild(button("up", "Move to " + lanes[li - 1].name + " (a new version, under your name)", () => moveCard(w.id, li, ci, -1)));
          if (li < lanes.length - 1) moves.appendChild(button("down", "Move to " + lanes[li + 1].name + " (a new version, under your name)", () => moveCard(w.id, li, ci, 1)));
          c.appendChild(moves);
        }
        col.appendChild(c);
      });
      if (!(lane.cards || []).length) col.appendChild(el("div", "empty", "Nothing here."));
      wrap.appendChild(col);
    });
    box.appendChild(wrap);
  }
  async function moveCard(widgetId, laneIndex, cardIndex, step) {
    const answer = await fetch("api/pages/" + id, { cache: "no-store", credentials: "same-origin" });
    if (!answer.ok) return;
    const page = await answer.json();
    const d = page.declaration, w = d.widgets.find(x => x.id === widgetId);
    const lanes = w && w.options && w.options.lanes;
    const from = lanes && lanes[laneIndex], to = lanes && lanes[laneIndex + step];
    const card = from && from.cards && from.cards[cardIndex];
    if (!card || !to) return;
    from.cards.splice(cardIndex, 1); (to.cards = to.cards || []).push(card);
    await fetch("api/pages/" + id + "/save", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: d.title, widgets: d.widgets, layout: d.layout, about: d.about, topics: d.topics, time_zone: d.time_zone, base: page.version,
                             why: "Moved: " + card.text + " → " + to.name }) });
    last = ""; load();
  }
  async function tick(widgetId, index) {
    // Ticking a checklist item is a small edit: the next version, from the one read.
    const answer = await fetch("api/pages/" + id, { cache: "no-store", credentials: "same-origin" });
    if (!answer.ok) return;
    const page = await answer.json();
    const d = page.declaration, w = d.widgets.find(x => x.id === widgetId);
    const item = w && w.options && w.options.items && w.options.items[index];
    if (!item) return;
    item.done = !item.done;
    await fetch("api/pages/" + id + "/save", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: d.title, widgets: d.widgets, layout: d.layout, about: d.about, topics: d.topics, time_zone: d.time_zone, base: page.version,
                             why: (item.done ? "Done: " : "Not done: ") + item.text }) });
    last = ""; load();
  }
  async function saveEdit() {
    const d = editing.d;
    d.widgets.forEach(w => { if (w.kind === "checklist" && w.options && w.options.items) w.options.items = w.options.items.filter(i => (i.text || "").trim()); });
    const body = { title: d.title, widgets: d.widgets, layout: d.layout, base: editing.base, why: editing.why || "Edited on the live view" };
    if (d.time_zone) body.time_zone = d.time_zone;
    if (d.about) body.about = d.about;
    if (d.topics && d.topics.length) body.topics = d.topics;
    const answer = await fetch("api/pages/" + id + "/save", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    const said = await answer.json().catch(() => ({}));
    if (answer.ok) { releaseNotes(); notice = said.screened || null; editing = null; last = ""; load(); return; }
    editing.said = said.held ? "Not saved: " + said.error + ". Your words are still here; save again when they are done."
      : answer.status === 409 ? "Someone else changed " + ((said.widgets || []).join(", ") || "the same part") + " while you were editing (version "
      + (said.current_version || "?") + "). Your other changes are not saved yet: leave, open it again and redo them."
      : "Not saved: " + (said.error || answer.status);
    drawEditor();
  }

  const meta = document.querySelector('meta[name="page-live"]');
  const id = (location.pathname.match(/\/pages\/(pg_[0-9a-hjkmnp-tv-z]{26})/) || [])[1];
  const shownNumber = (location.pathname.match(/\/shown\/([1-9][0-9]{0,2})$/) || [])[1];
  const editable = !meta && !!id && !shownNumber;
  const src = meta ? meta.content : id ? "api/pages/" + id + (shownNumber ? "/shown/" + shownNumber : "/live") : null;
  // The desk's shared screen always presents (docs/pages.md, "Present mode"); a person presents with the button or `?present`.
  const desk = !!document.querySelector('meta[name="page-desk"]');
  let present = desk || new URLSearchParams(location.search).has("present");
  if (desk) document.body.classList.add("desk");
  if (present) document.body.classList.add("present");
  if (editable) getJson("api/me").then(me => { role = me && me.role; }).catch(() => {});
  let last = "";
  async function load() {
    let wait = 30;
    try {
      const answer = await fetch(src, { cache: "no-store", credentials: "same-origin" });
      if (answer.status === 401) { location.href = "/?next=" + encodeURIComponent(location.pathname); return; }
      if (answer.status === 410) { const gone = await answer.json(); drawTombstone(gone.tombstone || {}); last = "gone"; return; }
      if (!answer.ok) throw new Error(String(answer.status));
      const text = await answer.text();
      const live = JSON.parse(text);
      if (live.hidden) {
        // The shared screen hides the page (an owners' page, or someone outside the company on the call).
        // Its title goes too (the tab strip is on the shared screen), and the desk's own shell says it is hidden, for this
        // concealment round, in its address (#hidden-<round>), which the desk reads from the browser's tabs before it
        // presents again (desk/deskd.py `concealed`): a mark left from an earlier round is never taken as this one.
        charts.splice(0).forEach(c => c.dispose());
        const root = document.getElementById("page"); root.textContent = ""; root.appendChild(el("div", "page-error", live.hidden));
        document.title = "Hidden";
        const mark = Number.isInteger(live.round) ? "#hidden-" + live.round : "#hidden";
        if (meta && location.hash !== mark) history.replaceState(null, "", location.pathname + location.search + mark);
        last = text; setTimeout(load, 2000); return;
      }
      if (meta && /^#hidden(-[0-9]+)?$/.test(location.hash)) history.replaceState(null, "", location.pathname + location.search);
      const commentsChanged = editable && await loadComments();
      // Never redraw under someone writing a comment.
      const typing = [...document.querySelectorAll(".comment-input")].some(t => t.value.trim() || t === document.activeElement);
      if (commentsChanged) last = "";
      if (text !== last && !editing && !typing) {
        last = text; shownCopy = live.shown || null; cappedIds = new Set((live.capped || []).map(c => c.widget)); draw(live);
      }
      if (shownNumber || shownCopy) return;  // a copy as shown (or an exported file) never changes
      if (editable && !present) await loadMeetings();
      wait = meta ? 2 : Math.max(5, Math.min(live.refresh_s || 60, 300));
    } catch (e) {
      if (!last) { const root = document.getElementById("page"); root.textContent = ""; root.appendChild(el("div", "page-error", "This page could not be read now. Trying again.")); }
    }
    setTimeout(load, wait * 1000);
  }
  // -- the shelf and groups (docs/pages.md, "Groups"): a company's pages and
  // groups as cards; a group opened shows its pages, named ones first.
  function pageCard(p) {
    const a = el("a", "w card-link " + (p.in_group === "named" ? "named" : ""));
    a.href = "pages/" + p.page_id;
    const head = el("div", "w-head"); head.appendChild(el("div", "callsign", p.title)); a.appendChild(head);
    if (p.about) a.appendChild(el("div", "note", p.about));
    const chips = el("div", "meta");
    if (p.deleted) {
      a.removeAttribute("href"); a.classList.add("deleted");
      chips.appendChild(el("span", "chip warn", "Deleted · restore until " + when(p.restore_until)));
      const back = button("up", "Restore this page", async e => { e.preventDefault(); await post("api/pages/" + p.page_id + "/restore"); location.reload(); }, "ok");
      chips.appendChild(back);
      a.appendChild(chips);
      return a;
    }
    if (p.pinned) chips.appendChild(el("span", "chip ok", "Pinned"));
    if (p.review && p.review.due) {
      const r = el("span", "chip warn", "Review due");
      r.setAttribute("data-hint", p.review.why ? "Nobody has opened it in a long while (" + p.review.why + "): is it still true?" : "Its review date (" + p.review.by + ") has come");
      chips.appendChild(r);
    }
    if (p.call) chips.appendChild(el("span", "chip", "Call " + p.call));
    if (p.version) { const v = el("span", "chip mono", "v" + p.version); v.setAttribute("data-hint", "Version " + p.version); chips.appendChild(v); }
    (p.topics || []).forEach(t => chips.appendChild(el("span", "chip topic", "#" + t)));
    a.appendChild(chips);
    return a;
  }
  function groupCard(g) {
    const a = el("a", "w card-link group"); a.href = "groups/" + g.group_id;
    const head = el("div", "w-head"); head.appendChild(el("div", "callsign", g.title)); a.appendChild(head);
    if (g.about) a.appendChild(el("div", "note", g.about));
    const chips = el("div", "meta");
    if (g.pinned) chips.appendChild(el("span", "chip ok", "Pinned"));
    const kind = el("span", "chip", { topic: "Topic", series: "Call series", set: "Set" }[g.kind] || g.kind);
    kind.setAttribute("data-hint", { topic: "Pages about the same topics", series: "Every call's pages", set: "Pages chosen by hand" }[g.kind] || "");
    chips.appendChild(kind);
    chips.appendChild(el("span", "chip mono", g.pages + (g.pages === 1 ? " page" : " pages")));
    a.appendChild(chips);
    return a;
  }
  async function getJson(url) {
    const answer = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (answer.status === 401) { location.href = "/?next=" + encodeURIComponent(location.pathname); return null; }
    return answer.ok ? answer.json() : null;
  }
  async function loadShelf() {
    const [groups, listed] = await Promise.all([getJson("api/groups"), getJson("api/pages")]);
    const root = document.getElementById("page"); root.textContent = "";
    document.title = "Pages";
    const head = el("header", "page-head"); head.appendChild(el("h1", "", "Pages")); root.appendChild(head);
    if (groups && groups.groups.length) {
      root.appendChild(el("div", "caption shelf-caption", "Groups"));
      const g = el("div", "grid shelf"); groups.groups.forEach(x => g.appendChild(groupCard(x))); root.appendChild(g);
    }
    root.appendChild(el("div", "caption shelf-caption", "Pages"));
    const p = el("div", "grid shelf"); ((listed && listed.pages) || []).forEach(x => p.appendChild(pageCard(x))); root.appendChild(p);
    if (!listed || !listed.pages.length) root.appendChild(el("div", "empty", "No pages yet. Ask VECTOR for one in the call."));
    const withMe = await getJson("api/pages/shared-with-me").catch(() => null);
    if (withMe && withMe.pages && withMe.pages.length) {
      const shared = el("div", "grid shelf");
      withMe.pages.forEach(x => shared.appendChild(pageCard({ ...x, about: x.with === "call" ? "From the call of " + x.call : x.with === "company" ? "Shared with everyone" : x.with === "line" ? "Shared with " + x.line : "Shared with you" })));
      root.insertBefore(shared, root.children[1] || null);
      root.insertBefore(el("div", "caption shelf-caption", "Shared with you"), shared);
    }
    const me = await getJson("api/me").catch(() => null);
    if (me && me.role === "owner") root.appendChild(await ownersSharing());
    const gone = await getJson("api/pages/deleted").catch(() => null);
    if (gone && gone.pages && gone.pages.length) {
      root.appendChild(el("div", "caption shelf-caption", "Recently deleted"));
      const d = el("div", "grid shelf"); gone.pages.forEach(x => d.appendChild(pageCard(x))); root.appendChild(d);
    }
  }
  async function ownersSharing() {
    // The owners' one list of live outside links, and the company's switch (docs/pages.md, "Sharing").
    const box = el("section", "page-comments owners-sharing");
    box.appendChild(el("div", "caption", "Sharing outside the company"));
    const policy = await getJson("api/page-shares/policy").catch(() => null) || { enabled: false, lapse_days: 30 };
    const row = el("div", "meta");
    const on = el("input"); on.type = "checkbox"; on.checked = !!policy.enabled;
    const label = el("label", "ask"); label.appendChild(on); label.appendChild(document.createTextNode(" Pages may be shared outside the company"));
    label.setAttribute("data-hint", "Off: nobody shares a page outside. On: owners and members share a frozen copy with named people, each with their own link");
    const byUse = policy.lapse_by === "use";
    const daysWords = byUse ? "days unopened before a link lapses" : "days before a link lapses (Keep gives it as many again)";
    const days = el("input", "edit-input"); days.type = "number"; days.min = "1"; days.max = "365"; days.value = policy.lapse_days; days.title = daysWords;
    row.appendChild(label); row.appendChild(days); row.appendChild(el("span", "empty", daysWords));
    row.appendChild(button("ok", "Save", async () => { await post("api/page-shares/policy", { enabled: on.checked, lapse_days: parseInt(days.value, 10) || 30 }); location.reload(); }, "ok"));
    box.appendChild(row);
    if (!byUse) {
      // The lab cannot read when a link was opened yet (docs/pages.md, "Sharing"): links lapse on their days alone.
      const note = el("div", "empty", "Openings are not counted yet, so a link lapses its days after it goes up or was last kept, opened or not. "
        + "Its sharer is told three days before and can keep it.");
      note.setAttribute("data-hint", "Counting needs the lab's Cloudflare token to read the public host's analytics; until then nothing lapses early, only on its days");
      box.appendChild(note);
    }
    const all = await getJson("api/page-shares").catch(() => null);
    const live = ((all && all.shares) || []).filter(x => x.with === "outside" && ["pending", "live"].includes(x.state));
    box.appendChild(el("div", "empty", live.length ? live.length + " live link" + (live.length > 1 ? "s" : "") : "No live links."));
    live.forEach(x => {
      const r = el("div", "share-row");
      r.appendChild(el("span", "t", x.title + " · " + (x.label || "someone outside")));
      r.appendChild(el("span", "d", (x.mine ? "yours" : "a member's") + " · opened " + (x.last_opened_at ? when(x.last_opened_at) : "not yet") + " · lapses " + when(x.lapses_at)));
      r.appendChild(button("x", "Revoke: removed within minutes", async () => { await post("api/page-shares/" + x.share_id + "/revoke"); location.reload(); }, "warn"));
      box.appendChild(r);
    });
    return box;
  }
  async function loadGroup(groupId) {
    const found = await getJson("api/groups/" + groupId);
    const root = document.getElementById("page"); root.textContent = "";
    if (!found) { root.appendChild(el("div", "page-error", "This group is not here.")); return; }
    document.title = found.group.title;
    const head = el("header", "page-head"); head.appendChild(el("h1", "", found.group.title));
    const back = el("a", "chip", "All pages"); back.href = "pages"; const meta = el("div", "meta"); meta.appendChild(back); head.appendChild(meta);
    root.appendChild(head);
    if (found.group.about) root.appendChild(el("div", "note", found.group.about));
    const grid = el("div", "grid shelf"); found.pages.forEach(x => grid.appendChild(pageCard(x))); root.appendChild(grid);
    if (!found.pages.length) root.appendChild(el("div", "empty", "No pages in this group yet."));
  }

  window.addEventListener("resize", () => charts.forEach(c => c.resize()));
  const groupId = (location.pathname.match(/\/groups\/(pgg_[0-9a-hjkmnp-tv-z]{26})/) || [])[1];
  if (groupId) loadGroup(groupId);
  else if (!meta && /\/pages\/?$/.test(location.pathname)) loadShelf();
  else if (src) { if (editable) loadCopies().then(load); else load(); }
})();
