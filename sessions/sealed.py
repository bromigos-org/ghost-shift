"""A page shared outside the company, drawn once to plain HTML and SVG
(docs/pages.md, "Shared outside"): the frozen copy of one page as it was
shown, and nothing else. No script, no source, no request to anything (its
Content-Security-Policy says so), no link back into the lab. A free-form
part (it runs a script) and an embedded page are left out and say so.

Standard library only; part of the store's image.
"""

from __future__ import annotations

import html
import math
import re

CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
MAX_POINTS = 400
# The company's own work (its items, tickets, pull requests) is listed by
# title and by who has it: never in a copy that leaves the company. Counts of
# it (numbers, bars, series) may go.
INTERNAL = ("page.items", "store.work", "store.tracker", "store.prs")
LISTS = ("list", "table", "checklist")


def _when(iso) -> str:
    text = str(iso or "")
    found = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(:\d{2})?Z", text)
    return f"{found.group(1)} {found.group(2)} UTC" if found else text

STYLE = """
:root{--bg:#060b06;--card:#0c1f0b;--ink:#e8ffe0;--ink2:#c4f5bb;--ink3:#7e927e;--accent:#39ff14;--amber:#dbcb72;--ring:rgba(156,255,138,.14)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 Geist,system-ui,sans-serif}
main{max-width:1200px;margin:0 auto;padding:20px 16px 40px}h1{font-size:26px;margin:0 0 6px}
.stamp{margin:0 0 18px;padding:10px 12px;border-radius:12px;background:#11240f;color:var(--ink2);font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.w{background:var(--card);border-radius:20px;padding:16px;min-width:0}.w.wide,.w.large{grid-column:span 2}
@media (max-width:700px){.w.wide,.w.large{grid-column:auto}}
.t{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--ink2);margin:0 0 10px;font-weight:600}
.big{font-size:40px;font-weight:700}.unit{font-size:16px;color:var(--ink3);margin-left:4px}.d{color:var(--ink3);font-size:12.5px}
.up{color:var(--accent)}.down{color:#ff766f}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:4px 6px;border-bottom:1px solid var(--ring)}
td.n{text-align:right;font-family:ui-monospace,monospace}ul{margin:0;padding-left:18px}li{margin:3px 0}.left{color:var(--amber);font-size:13px}
.read{margin-top:8px;color:var(--ink3);font-size:11.5px;font-family:ui-monospace,monospace}.why{color:var(--amber);font-size:12.5px;margin-top:6px}
footer{max-width:1200px;margin:0 auto;padding:0 16px 30px;color:var(--ink3);font-size:12px}
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _number(value, options: dict) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "–"
    if isinstance(value, str):
        return value
    fmt = options.get("format")
    if fmt == "percent":
        return f"{value:.1f}%"
    if fmt == "currency":
        return f"{options.get('currency') or ''} {value:,.2f}".strip()
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.2f}"
    return f"{int(value):,}"


def _inline(text: str) -> str:
    # **strong**, *em*, and a link's words and address as text: nothing to click.
    out = _e(text)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", out)
    return re.sub(r"\[([^\]]+)\]\((https://[^)\s]+)\)", r"\1 (\2)", out)


def _note(text: str) -> str:
    parts, items = [], []
    for line in str(text or "").split("\n"):
        if re.match(r"^\s*[-*] ", line):
            items.append(f"<li>{_inline(re.sub(r'^\s*[-*] ', '', line))}</li>")
            continue
        if items:
            parts.append("<ul>" + "".join(items) + "</ul>")
            items = []
        if line.strip():
            parts.append(f"<h3>{_inline(line.lstrip('#').strip())}</h3>" if re.match(r"^#{1,3} ", line) else f"<p>{_inline(line)}</p>")
    if items:
        parts.append("<ul>" + "".join(items) + "</ul>")
    return "".join(parts)


def _series(data: dict, title: str) -> str:
    points = (data.get("points") or [])[:MAX_POINTS]
    names = data.get("names") or []
    if not points:
        return '<div class="d">No points.</div>'
    ys = [y for p in points for y in (p.get("y") or []) if isinstance(y, (int, float))]
    low, high = (min(ys), max(ys)) if ys else (0, 1)
    if high == low:
        high = low + 1
    width, height, pad = 560, 180, 28
    colours = ["#39ff14", "#3fe0c5", "#d4af37", "#9cff8a"]
    lines = []
    for i, _name in enumerate(names or [""]):
        coords = []
        for n, p in enumerate(points):
            y = (p.get("y") or [None])[i] if i < len(p.get("y") or []) else None
            if isinstance(y, (int, float)):
                x = pad + (width - 2 * pad) * (n / max(1, len(points) - 1))
                coords.append(f"{x:.1f},{height - pad - (height - 2 * pad) * (y - low) / (high - low):.1f}")
        lines.append(f'<polyline fill="none" stroke="{colours[i % 4]}" stroke-width="2.5" points="{" ".join(coords)}"/>')
    first, last = _e(points[0].get("x")), _e(points[-1].get("x"))
    legend = " · ".join(_e(n) for n in names) if len(names) > 1 else ""
    # Its text alternative: what it is, of what, from when to when, and its range.
    said = (f"{title}: a line chart" + (f" of {', '.join(str(n) for n in names)}" if len(names) > 1 else "")
            + f", {points[0].get('x')} to {points[-1].get('x')}" + (f", from {_number(min(ys), {})} to {_number(max(ys), {})}" if ys else ""))
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{_e(said)}">'
            f'<line x1="{pad}" y1="{height - pad}" x2="{width - pad}" y2="{height - pad}" stroke="rgba(156,255,138,.25)"/>' + "".join(lines) +
            f'<text x="{pad}" y="{height - 8}" fill="#7e927e" font-size="11">{first}</text>'
            f'<text x="{width - pad}" y="{height - 8}" fill="#7e927e" font-size="11" text-anchor="end">{last}</text>'
            f'<text x="4" y="{pad}" fill="#7e927e" font-size="11">{_e(_number(high, {}))}</text>'
            f'<text x="4" y="{height - pad}" fill="#7e927e" font-size="11">{_e(_number(low, {}))}</text></svg>'
            + (f'<div class="d">{legend}</div>' if legend else ""))


def _bars(data: dict, options: dict, title: str) -> str:
    bars = sorted(data.get("bars") or [], key=lambda b: -(b.get("value") or 0))[:30]
    if not bars:
        return '<div class="d">No bars.</div>'
    top = max((b.get("value") or 0) for b in bars) or 1
    row, width = 24, 560
    # Its text alternative: each bar's label and value, as drawn.
    said = f"{title}: a bar chart, " + "; ".join(f"{str(b.get('label'))[:28]} {_number(b.get('value'), options)}" for b in bars)
    out = [f'<svg viewBox="0 0 {width} {row * len(bars) + 4}" width="100%" role="img" aria-label="{_e(said)}">']
    for n, b in enumerate(bars):
        length = (width - 220) * (b.get("value") or 0) / top
        y = n * row
        out.append(f'<text x="0" y="{y + 16}" fill="#c4f5bb" font-size="12">{_e(str(b.get("label"))[:28])}</text>'
                   f'<rect x="160" y="{y + 5}" width="{max(length, 1):.1f}" height="14" rx="6" fill="#39ff14"/>'
                   f'<text x="{166 + length:.1f}" y="{y + 16}" fill="#e8ffe0" font-size="11">{_e(_number(b.get("value"), options))}</text>')
    return "".join(out) + "</svg>"


def _widget(w: dict, capped: set) -> str:
    kind, options, reading = w["kind"], w.get("options") or {}, w.get("reading") or {}
    data = reading.get("data")
    body = ""
    if kind in LISTS and (w.get("source") or {}).get("name") in INTERNAL:
        body = "<div class=\"left\">Not in a shared copy: the company's own work is listed only inside the company.</div>"
    elif kind == "html":
        body = '<div class="left">Not in a shared copy: this part of the page runs a script.</div>'
    elif kind == "embed":
        body = '<div class="left">Another page of the company is shown here; it is not shared.</div>'
    elif kind in ("picture", "video"):
        # Not in a shared copy, but named by their own words: each caption and detail line.
        shots = (data or {}).get("pictures" if kind == "picture" else "clips") or options.get("items") or []
        what = "the pictures themselves" if kind == "picture" else "the clips themselves"
        body = (f'<div class="left">Not in a shared copy: {what}. What each shows:</div><ul>'
                + "".join(f"<li>{_e(s.get('caption'))}" + (f"<span class='d'> · {_e(s.get('detail'))}</span>" if s.get("detail") else "") + "</li>"
                          for s in shots) + "</ul>")
    elif kind == "diagram":
        caption = f"<p>{_e(options['caption'])}</p>" if options.get("caption") else ""
        body = f'<div class="left">Not in a shared copy: the drawing.</div>{caption}'
    elif kind == "note":
        body = _note(options.get("text"))
    elif kind == "decisions":
        body = "<ul>" + "".join(f"<li>{_e(i.get('what'))}<span class='d'> · {_e(' · '.join(x for x in (i.get('who'), i.get('when')) if x))}</span>"
                                + (f"<div class='d'>{_e(i.get('why'))}</div>" if i.get("why") else "") + "</li>" for i in options.get("items") or []) + "</ul>"
    elif kind == "checklist" and not w.get("source"):
        body = "<ul>" + "".join(f"<li>{'✓ ' if i.get('done') else ''}{_e(i.get('text'))}</li>" for i in options.get("items") or []) + "</ul>"
    elif kind == "table" and not w.get("source") and "rows" in options:
        # A written table: its rows are on the page, not read from a source.
        head = "".join(f"<th>{_e(c)}</th>" for c in options.get("columns") or [])
        rows = "".join("<tr>" + "".join(f"<td>{_e('–' if v is None else v)}</td>" for v in row) + "</tr>" for row in (options.get("rows") or [])[:200])
        body = f"<table><tr>{head}</tr>{rows}</table>"
    elif w["id"] in capped:
        body = '<div class="left">Its numbers were too large to keep in this copy.</div>'
    elif data is None:
        body = f'<div class="d">{"No reading then." if reading.get("state") in (None, "ok", "waiting") else _e(reading.get("why") or reading.get("state"))}</div>'
    elif kind == "number":
        delta = data.get("delta")
        change = ""
        if isinstance(delta, (int, float)) and delta:
            better = delta < 0 if options.get("lower_is_better") else delta > 0
            change = f'<div class="d {"up" if better else "down"}">{"▲" if delta > 0 else "▼"} {_e(_number(abs(delta), options))} from {_e(_number(data.get("previous"), options))}</div>'
        unit = f'<span class="unit">{_e(options["unit"])}</span>' if options.get("unit") else ""
        body = f'<div class="big">{_e(_number(data.get("value"), options))}{unit}</div>{change}'
    elif kind == "series":
        body = _series(data, w.get("title") or kind)
    elif kind == "bars":
        body = _bars(data, options, w.get("title") or kind)
    elif kind == "table":
        head = "".join(f"<th>{_e(c.split('.')[-1].replace('_', ' '))}</th>" for c in data.get("columns") or [])
        rows = "".join("<tr>" + "".join(f"<td class='n'>{_e(_number(v, options))}</td>" if isinstance(v, (int, float)) else f"<td>{_e('–' if v is None else v)}</td>"
                                        for v in row) + "</tr>" for row in (data.get("rows") or [])[:200])
        body = f"<table><tr>{head}</tr>{rows}</table>"
    else:
        items = data.get("items") or []
        body = "<ul>" + "".join(f"<li>{_e(i.get('title') or i.get('text') or '–')}"
                                + (f"<span class='d'> · {_e(str(i.get('state')).replace('_', ' '))}</span>" if i.get("state") else "")
                                + (f"<span class='d'> · {_e(' · '.join(str(x) for x in (i.get('who'), i.get('detail')) if x))}</span>" if i.get("who") or i.get("detail") else "")
                                + "</li>" for i in items[:100]) + "</ul>"
    read = f'<div class="read">read {_e(_when(reading.get("as_of")))}</div>' if w.get("source") and reading.get("as_of") and data is not None else ""
    # Each widget a region named by its title, a heading.
    label = f'w-{w["id"]}'
    return (f'<section class="w {_e(w.get("size") or "standard")}" aria-labelledby="{_e(label)}"><h2 class="t" id="{_e(label)}">{_e(w.get("title") or kind)}</h2>'
            f'{body}{read}</section>')


def render(copy: dict, company: str, shared_at: str) -> str:
    """The copy as one page: its title, a stamp that says what it is, the
    widgets as they were, and nothing that reaches anywhere."""
    page = copy["page"]
    shown = copy["shown"]
    capped = {c["widget"] for c in copy.get("capped") or []}
    stamp = (f"A copy of a page of {company}, as it was {_when(shown.get('at'))} (version {shown.get('version')}). It does not update, and it reads "
             f"nothing. Shared {_when(shared_at)}.")
    widgets = "".join(_widget(w, capped) for w in copy.get("widgets") or [])
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"{CSP}\"><meta name=\"robots\" content=\"noindex,nofollow,noarchive\">"
            f"<meta name=\"referrer\" content=\"no-referrer\"><title>{_e(page.get('title'))}</title><style>{STYLE}</style></head><body><main>"
            f"<h1>{_e(page.get('title'))}</h1><div class=\"stamp\">{_e(stamp)}</div><div class=\"grid\">{widgets}</div></main>"
            f"<footer>{_e(company)} · a frozen copy · version {_e(shown.get('version'))}</footer></body></html>")
