"""Diagrams on pages (docs/pages.md, "Diagrams").

A `diagram` widget holds its source as text (D2 or Mermaid) and the store draws it: the language's own engine lays
it out (D2 with ELK; Mermaid is read by mmdflux and laid out the same way), and this module paints the result in
the house look, from the engine's geometry only. The engine's own drawing is never passed on: every element of the
answer is written here, its words escaped, and checked against an allow-list before it leaves (`safe`), so the SVG
carries no script, no foreignObject, no event attribute and no reference outside itself.

Looks: `holo` (the default: glowing wireframe panels, the house direction), `plain` (clean cards, the Lite
theme's and a per-viewer choice) and `sketch` (hand-drawn; kept, not offered). Each in `dark` and `light`.
A drawing is kept in memory by the SHA-256 of what made it (language, source, options, look, theme, painter).
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import os
import random
import re
import subprocess
import tempfile
import threading
from collections import OrderedDict
from xml.etree import ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
LANGS = ("d2", "mermaid")
LOOKS = ("holo", "plain", "sketch")
OFFERED = ("holo", "plain")
DEFAULT_LOOK = "holo"
THEMES = ("dark", "light")
# What a drawing shows: the route (the numbered path, groups folded to one card each, explanations on hover) or
# every part with its explanation; the route first.
DETAILS = ("route", "full")
PAINTER = 1                                 # bump when a look changes: every kept drawing is drawn again
MAX_SOURCE = 12000
MAX_NODES = 80
MAX_MAPPED = 60                             # links, hints, icons and tones: each at most this many nodes
LINK_KINDS = ("card", "pr", "page", "url")
TONES = ("lead", "warn", "info", "muted")
TIMEOUT = 8
KEEP = 256                                  # drawings kept in memory
NS = "{http://www.w3.org/2000/svg}"

ENGINE_D2 = os.environ.get("SESSIONS_D2", "/app/bin/d2")
ENGINE_MMDFLUX = os.environ.get("SESSIONS_MMDFLUX", "/app/bin/mmdflux")


class Unrenderable(Exception):
    """The source could not be drawn: `words` says why, plainly."""

    def __init__(self, words: str):
        super().__init__(words)
        self.words = words


def engines() -> dict:
    """Which languages this store can draw now."""
    return {"d2": os.access(ENGINE_D2, os.X_OK), "mermaid": os.access(ENGINE_D2, os.X_OK) and os.access(ENGINE_MMDFLUX, os.X_OK)}


# ============================================================================ checking the widget's options

NODE_RE = re.compile(r"[^\x00-\x1f\x7f]{1,120}")
CARD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,79}")
PR_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,6}")
# A D2 import (`x: @file`, `...@file`) reads a file beside the source: never.
D2_IMPORT_RE = re.compile(r"(?:^|[\s:{;])\.{0,3}@[A-Za-z0-9_./\"'-]")
OPTION_KEYS = {"lang", "source", "caption", "links", "hints", "icons", "tones", "numbered"}


def check(raw: dict, where: str, redact, text, line, invalid, page_id_re) -> dict:
    """A diagram widget's options, cleaned; `invalid(reason)` raises. `text`/`line` are the store's screened
    free-text readers (pages._text, pages._line), so a person's name never stays in a label."""
    lang = raw.get("lang")
    if lang not in LANGS:
        raise invalid(f"{where}_diagram_lang_not_known")
    source = raw.get("source")
    if not isinstance(source, str) or not source.strip() or len(source) > MAX_SOURCE or "\x00" in source:
        raise invalid(f"{where}_diagram_source_not_valid")
    source = text(source, MAX_SOURCE, f"{where}_diagram_source", redact)
    if lang == "d2" and D2_IMPORT_RE.search(source):
        raise invalid(f"{where}_diagram_imports_not_allowed")
    out = {"lang": lang, "source": source}
    caption = line(raw.get("caption"), 200, f"{where}_caption", redact)
    if caption:
        out["caption"] = caption
    links = raw.get("links")
    if links is not None:
        if not isinstance(links, dict) or len(links) > MAX_MAPPED:
            raise invalid(f"{where}_diagram_links_not_valid")
        out["links"] = {}
        for node, target in links.items():
            if not NODE_RE.fullmatch(node) or not isinstance(target, dict) or set(target) - {"kind", "ref"}:
                raise invalid(f"{where}_diagram_link_not_valid")
            kind, ref = target.get("kind"), target.get("ref")
            ok = isinstance(ref, str) and {
                "card": lambda r: CARD_RE.fullmatch(r), "pr": lambda r: PR_RE.fullmatch(r),
                "page": lambda r: page_id_re.fullmatch(r),
                "url": lambda r: r.startswith("https://") and len(r) <= 300 and not re.search(r"[\s<>\"]", r),
            }.get(kind, lambda r: False)(ref)
            if not ok:
                raise invalid(f"{where}_diagram_link_not_valid")
            out["links"][node] = {"kind": kind, "ref": ref}
    for name, limit in (("hints", 160),):
        value = raw.get(name)
        if value is not None:
            if not isinstance(value, dict) or len(value) > MAX_MAPPED:
                raise invalid(f"{where}_diagram_{name}_not_valid")
            out[name] = {}
            for node, words in value.items():
                if not NODE_RE.fullmatch(node):
                    raise invalid(f"{where}_diagram_{name}_not_valid")
                said = line(words, limit, f"{where}_diagram_hint", redact, required=True)
                out[name][node] = said
    icons = raw.get("icons")
    if icons is not None:
        if not isinstance(icons, dict) or len(icons) > MAX_MAPPED or any(not NODE_RE.fullmatch(k) or v not in ICONS for k, v in icons.items()):
            raise invalid(f"{where}_diagram_icons_not_valid")
        out["icons"] = dict(icons)
    tones = raw.get("tones")
    if tones is not None:
        if not isinstance(tones, dict) or len(tones) > MAX_MAPPED or any(not NODE_RE.fullmatch(k) or v not in TONES for k, v in tones.items()):
            raise invalid(f"{where}_diagram_tones_not_valid")
        out["tones"] = dict(tones)
    if raw.get("numbered") is not None:
        if not isinstance(raw["numbered"], bool):
            raise invalid(f"{where}_diagram_numbered_not_valid")
        out["numbered"] = raw["numbered"]
    # The engine must be able to lay it out: a source that doesn't draw is refused at the save, with the engine's
    # first words, so a ghost fixes it in the same run. Where this store has no engine, it is kept and drawn later.
    if engines()[lang]:
        try:
            first_pass(lang, source)
        except Unrenderable as why:
            raise invalid(f"{where}_diagram_does_not_draw: {why.words}"[:240]) from None
    return out


# ============================================================================ the engines

# An engine runs in an empty folder (nothing beside the source to import). The image ships one, since the store's
# root filesystem is read-only; elsewhere a temporary folder is made. One engine at a time: each takes ~40 MB.
EMPTY = os.environ.get("SESSIONS_DIAGRAM_CWD", "/app/diagram-empty")
_ENGINE_SLOT = threading.Semaphore(1)


def _run(argv: list, data: str) -> str:
    """One engine run: the source on stdin, the answer on stdout, in an empty folder, no network wanted, a time
    limit, one at a time."""
    made = None
    cwd = EMPTY if os.path.isdir(EMPTY) and not os.listdir(EMPTY) else None
    if cwd is None:
        made = tempfile.TemporaryDirectory(prefix="diagram-")
        cwd = made.name
    env = {"PATH": "/usr/bin:/bin", "HOME": cwd, "XDG_CACHE_HOME": cwd, "TMPDIR": cwd, "NO_COLOR": "1", "GOMEMLIMIT": "96MiB"}
    try:
        with _ENGINE_SLOT:
            done = subprocess.run(argv, input=data.encode("utf-8"), capture_output=True, cwd=cwd, env=env, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise Unrenderable("the layout took too long") from None
    except OSError:
        raise Unrenderable("this store has no diagram engine") from None
    finally:
        if made is not None:
            made.cleanup()
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace")
        said = re.sub(r"\x1b\[[0-9;]*m", "", said)
        words = next((ln.strip() for ln in said.splitlines() if "err" in ln.lower()), said.strip().splitlines()[-1] if said.strip() else "")
        words = re.sub(r"^(err(or)?:\s*)+", "", words, flags=re.I)
        words = re.sub(r"failed to compile -:\s*", "", words).replace("-:", "line ")
        raise Unrenderable(words[:200] or "the engine refused it")
    return done.stdout.decode("utf-8", "replace")


def d2_svg(source: str) -> str:
    return _run([ENGINE_D2, "--layout=elk", "--elk-nodeNodeBetweenLayers", "56", "--elk-nodeNode", "28", "--bundle=false", "--pad=0", "-", "-"],
                source)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def mermaid_to_d2(source: str) -> tuple[str, dict]:
    """Mermaid read by mmdflux (its MMDS: nodes, labels, groups, edges) and written as D2, so both languages are
    laid out and painted the same way. Answers the D2 text and {D2 path: Mermaid id}."""
    raw = _run([ENGINE_MMDFLUX, "--format", "mmds", "--quiet"], source)
    try:
        mmds = json.loads(raw)
    except ValueError:
        raise Unrenderable("the Mermaid reader gave no layout") from None
    kind = (mmds.get("metadata") or {}).get("diagram_type", "")
    if kind not in ("flowchart", "class", "state"):
        raise Unrenderable(f"Mermaid {kind or 'this kind of'} diagrams aren't drawn yet: flowcharts, class and state diagrams are")
    direction = {"TD": "down", "TB": "down", "BT": "up", "LR": "right", "RL": "left"}.get((mmds.get("metadata") or {}).get("direction", "TD"), "down")
    parents = {}
    for group in mmds.get("subgraphs") or []:
        for child in group.get("children") or []:
            parents[child] = group["id"]
        if group.get("parent"):
            parents[group["id"]] = group["parent"]

    def path(i: str) -> str:
        chain = [i]
        while chain[-1] in parents and len(chain) < 12:
            chain.append(parents[chain[-1]])
        return ".".join(_q(x) for x in reversed(chain))

    back = {}
    lines = [f"direction: {direction}"]
    for group in mmds.get("subgraphs") or []:
        lines.append(f"{path(group['id'])}: {_q(group.get('title') or group['id'])}")
        back[_plain(path(group["id"]))] = group["id"]
    for node in mmds.get("nodes") or []:
        p = path(node["id"])
        lines.append(f"{p}: {_q(node.get('label') or node['id'])}")
        if node.get("shape") == "cylinder":
            lines.append(f"{p}.shape: cylinder")
        back[_plain(p)] = node["id"]
    for edge in mmds.get("edges") or []:
        a = path(edge.get("from_subgraph") or edge["source"])
        b = path(edge.get("to_subgraph") or edge["target"])
        label = f": {_q(edge['label'])}" if edge.get("label") else ""
        lines.append(f"{a} -> {b}{label}")
        if edge.get("stroke") in ("dotted", "dashed"):
            lines.append(f"({a} -> {b})[0].style.stroke-dash: 4")
    return "\n".join(lines) + "\n", back


def _key(nid: str) -> str:
    """An id as D2 reads it back: quoted unless the engine already wrote it quoted."""
    return nid if nid.startswith('"') else _q(nid)


def _plain(d2_path: str) -> str:
    """A D2 path as the engine writes an id back (quotes kept only where a part needs them)."""
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', d2_path)
    return ".".join(p.replace('\\"', '"') if re.fullmatch(r"[^.\"]*", p) else f'"{p}"' for p in parts)


# ============================================================================ the engine's geometry

def geometry(svg: str) -> tuple[dict, list]:
    """Nodes {id: {x, y, w, h, lines, container, cylinder}} and edges [{a, b, d, pts, label, dashed}] from D2's SVG:
    each top-level group's first class is its id (base64), an edge's is "(a -> b)[n]"."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        raise Unrenderable("the engine's drawing could not be read") from None
    inner = root.find(NS + "svg")
    if inner is None:
        inner = root
    nodes, edges = {}, []
    for g in inner.findall(NS + "g"):
        cls = (g.get("class") or "").split()
        if not cls:
            continue
        try:
            name = html.unescape(base64.b64decode(cls[0], validate=True).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        m = re.fullmatch(r"\((.+) -> (.+)\)\[\d+\]", name)
        if m:
            p = g.find(NS + "path")
            if p is None:
                continue
            d = p.get("d") or ""
            label = None
            t = g.find(NS + "text")
            if t is not None and "".join(t.itertext()).strip():
                label = {"text": "".join(t.itertext()).strip(), "x": float(t.get("x", 0)), "y": float(t.get("y", 0))}
            edges.append({"a": m.group(1), "b": m.group(2), "d": d, "pts": points(d), "label": label,
                          "dashed": bool(p.get("stroke-dasharray"))})
            continue
        shape = g.find(NS + "g")
        box = None
        if shape is not None:
            for el in shape:
                tag = el.tag[len(NS):]
                if tag == "rect" and el.get("width"):
                    box = [float(el.get(k)) for k in ("x", "y", "width", "height")]
                    break
                if tag == "path" and box is None:
                    box = _path_box(el.get("d") or "")
        if box is None:
            continue
        t = g.find(NS + "text")
        lines = []
        if t is not None:
            spans = t.findall(NS + "tspan")
            lines = [("".join(s.itertext())).strip() for s in spans] if spans else [("".join(t.itertext())).strip()]
        nodes[name] = {"id": name, "x": box[0], "y": box[1], "w": box[2], "h": box[3], "lines": [ln for ln in lines if ln],
                       "container": False, "cylinder": "cylinder" in " ".join(cls)}
    for nid in nodes:
        nodes[nid]["container"] = any(o.startswith(nid + ".") for o in nodes)
        nodes[nid]["parent"] = max((o for o in nodes if nid.startswith(o + ".")), key=len, default=None)
    if not nodes:
        raise Unrenderable("the diagram has nothing to draw")
    if len(nodes) > MAX_NODES:
        raise Unrenderable(f"the diagram has {len(nodes)} parts; {MAX_NODES} is the most a widget draws")
    return nodes, edges


def points(d: str) -> list:
    """The end points of a path's segments (absolute commands; relative ones are taken from the last point)."""
    toks = re.findall(r"[A-Za-z]|-?\d*\.?\d+(?:e-?\d+)?", d)
    pts, i, cmd = [], 0, None
    size = {"M": 2, "L": 2, "T": 2, "S": 4, "Q": 4, "C": 6, "A": 7, "H": 1, "V": 1, "Z": 0}
    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
            if cmd.upper() == "Z":
                continue
            continue
        if cmd is None or cmd.upper() not in size or size[cmd.upper()] == 0:
            i += 1
            continue
        n = size[cmd.upper()]
        try:
            vals = [float(v) for v in toks[i:i + n]]
        except ValueError:
            break
        if len(vals) < n:
            break
        i += n
        last = pts[-1] if pts else (0.0, 0.0)
        rel = cmd.islower()
        if cmd.upper() == "H":
            pts.append((vals[0] + (last[0] if rel else 0), last[1]))
        elif cmd.upper() == "V":
            pts.append((last[0], vals[0] + (last[1] if rel else 0)))
        else:
            pts.append((vals[-2] + (last[0] if rel else 0), vals[-1] + (last[1] if rel else 0)))
    return pts


def _path_box(d: str):
    pts = points(d)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def first_pass(lang: str, source: str) -> tuple[str, dict, dict, list]:
    """Lay the source out once as written: the D2 text, its nodes, {D2 id: the writer's id} (Mermaid), its edges."""
    if lang == "mermaid":
        d2, back = mermaid_to_d2(source)
    else:
        d2, back = source, {}
    nodes, edges = geometry(d2_svg(d2))
    return d2, nodes, back, edges


def folded(d2: str, nodes: dict, edges: list) -> tuple[str, dict]:
    """The route: the same diagram with each group folded to one card ("4 parts"), every edge lifted to the cards
    it joins. Answers the D2 text and {card id: [its members' titles]}."""
    def top(nid):
        while nodes.get(nid, {}).get("parent"):
            nid = nodes[nid]["parent"]
        return nid
    m = re.search(r"(?m)^direction:\s*(up|down|left|right)\s*$", d2)
    lines = [f"direction: {m.group(1) if m else 'down'}"]
    members = {}
    for nid, n in nodes.items():
        if n.get("parent"):
            continue
        if n["container"]:
            inside = [x for x in nodes.values() if x.get("parent") and top(x["id"]) == nid and not x["container"]]
            members[nid] = [(x["lines"] or [x["id"].rsplit(".", 1)[-1]])[0] for x in sorted(inside, key=lambda x: (x["y"], x["x"]))]
            title = (n["lines"] or [nid])[0]
            lines.append(f"{_key(nid)}: {_q(title + chr(10) + str(len(members[nid])) + (' part' if len(members[nid]) == 1 else ' parts'))}")
        else:
            # the title alone: the route shows no explanation, and a label the engine finds taller than the card
            # would leave the arrows short of it
            lines.append(f"{_key(nid)}: {_q((n['lines'] or [nid.rsplit('.', 1)[-1]])[0])}")
    seen = set()
    for e in edges:
        a, b = top(e["a"]), top(e["b"])
        if a == b or (a, b) in seen or a not in nodes or b not in nodes:
            continue
        seen.add((a, b))
        label = f": {_q(e['label']['text'])}" if e.get("label") else ""
        lines.append(f"{_key(a)} -> {_key(b)}{label}")
        if e.get("dashed"):
            lines.append(f"({_key(a)} -> {_key(b)})[0].style.stroke-dash: 4")
    return "\n".join(lines) + "\n", members


# ============================================================================ text widths (no font files needed)

_METRICS = json.load(open(os.path.join(HERE, "diagram_fonts.json")))
_ADV = {k: dict(zip(v["widths"], v["adv"])) for k, v in _METRICS.items()}


def measure(text: str, face: str, size: float, spacing: float = 0.0, upper: bool = False) -> float:
    s = text.upper() if upper else text
    adv, fb = _ADV[face], _METRICS[face]["fallback"]
    return sum(adv.get(c, fb) for c in s) * size / 1000 + spacing * len(s)


def fit(text: str, face: str, size: float, width: float, spacing: float = 0.0, upper: bool = False) -> str:
    if measure(text, face, size, spacing, upper) <= width:
        return text
    while text and measure(text + "…", face, size, spacing, upper) > width:
        text = text[:-1]
    return text.rstrip() + "…"


# ============================================================================ what each part says and looks like

ICONS = {
    "inbox": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',
    "ticket": '<path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"/><path d="M13 5v2M13 17v2M13 11v2"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    "pr": '<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><path d="M13 6h3a2 2 0 0 1 2 2v7M6 9v12"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "spark": '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
    "ghost": '<path d="M9 10h.01M15 10h.01M12 2a8 8 0 0 0-8 8v12l3-3 2.5 2.5L12 19l2.5 2.5L17 19l3 3V10a8 8 0 0 0-8-8z"/>',
    "terminal": '<rect x="2" y="4" width="20" height="16" rx="3"/><path d="m7 9 3 3-3 3M13 15h4"/>',
    "cpu": '<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M19 9h3M19 15h3M2 9h3M2 15h3"/>',
    "route": '<circle cx="6" cy="19" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/><circle cx="18" cy="5" r="3"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "merge": '<circle cx="18" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><path d="M6 21V9a9 9 0 0 0 9 9"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/>',
    "monitor": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "orbit": '<circle cx="12" cy="12" r="3"/><path d="M3.5 9a9 9 0 0 1 17 0M20.5 15a9 9 0 0 1-17 0"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><circle cx="12" cy="10" r="2"/><path d="M12 12v3"/>',
    "wall": '<rect x="2" y="3" width="20" height="18" rx="2"/><path d="M2 9h20M2 15h20M12 3v6M7 9v6M17 9v6M12 15v6"/>',
    "pulse": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "wrench": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
    "mail": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 6L2 7"/>',
    "cloud": '<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9z"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
    "key": '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6M15.5 7.5l3 3L22 7l-3-3"/>',
    "phone": '<rect x="6" y="2" width="12" height="20" rx="2"/><path d="M11 18h2"/>',
    "box": '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="m3.3 7 8.7 5 8.7-5M12 22V12"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    "open": '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
}
# A part's icon from its words when the page names none (the first rule that matches).
GUESS = [
    (r"\bvector\b|\blead\b", "spark"), (r"\bghost", "ghost"), (r"founder|people|person|user|team|crew|customer", "users"),
    (r"tracker|ticket|plane\b|linear|jira|issue", "ticket"), (r"scout|search|find|index", "search"),
    (r"github|gitlab|\bgit\b|pull request|\bprs?\b|commit", "pr"), (r"tick|clock|cron|schedul|timer|every \d", "clock"),
    (r"claude code|codex|opencode|terminal|\bcli\b|shell|runner|harness", "terminal"), (r"model|gpu|cpu|\blab\b|llm\b|inference", "cpu"),
    (r"gateway|proxy|router|litellm|\bapi\b", "route"), (r"review|judge|check|audit", "eye"), (r"merge|release|ship|deploy", "merge"),
    (r"store|database|\bdb\b|postgres|sql|session|cache|bucket|storage", "database"),
    (r"desktop|desk\b|app\b|screen|brief|dashboard|site|web", "monitor"), (r"phone|mobile|watch", "phone"),
    (r"broker|secret|vault|grant|budget|kill switch|token", "shield"), (r"key\b|sign.?in|auth", "key"),
    (r"doctor|health|alert|monitor|watch", "pulse"), (r"coordinator|builder|build|fix", "wrench"), (r"mail|email|inbox", "mail"),
    (r"comes in|intake|queue|incoming", "inbox"), (r"around|support", "orbit"), (r"cloud|cluster|k8s|kubernetes", "cloud"),
    (r"internet|public|dns|domain", "globe"), (r"package|image|container|artifact", "box"),
]


def guess_icon(lines: list, cylinder: bool = False):
    """The title's words first, then the rest: "Review / by another model family" is a review, not a model."""
    for words in (lines[:1], lines):
        w = " ".join(words).lower()
        for pattern, name in GUESS:
            if w and re.search(pattern, w):
                return name
    return "database" if cylinder else None


def _mapped(table: dict, nid: str, writer_id: str):
    """A page's per-part setting, named by the part's full id, the writer's own id (Mermaid), or its last name."""
    for key in (writer_id, nid, nid.rsplit(".", 1)[-1]):
        if key in table:
            return table[key]
    return None


# ============================================================================ tokens (the Ghost UI's, docs/GHOST_UI.md in brodec)

DARK = dict(card="#111A13", s2="#17221A", ink="#E6F0E3", ink2="#A6B8A3", ink3="#7D917A", acc="#39FF14", atext="#9CFF8A", atint="#0F2A10",
            amber="#D4AF37", amtext="#E7CF7A", amtint="#1E1A0C", info="#9AD7FF", infotint="#10202A", ring="rgba(156,255,138,.13)",
            stage="#030703")
LIGHT = dict(card="#FFFFFF", s2="#F3F7F1", ink="#102010", ink2="#31452F", ink3="#4F624D", acc="#0C6B0C", atext="#0C6B0C", atint="#DCEFD6",
             amber="#A88412", amtext="#6E5300", amtint="#F6EDCD", info="#1F5F8B", infotint="#E1EEF7", ring="rgba(12,107,12,.16)",
             stage="#F6F9F5")
FONT = {"sans": "Geist, Inter, sans-serif", "mono": "'Geist Mono', ui-monospace, monospace", "hand": "'Shantell Sans', Geist, sans-serif"}
_VECTOR = None


def vector_art() -> str:
    global _VECTOR
    if _VECTOR is None:
        _VECTOR = "data:image/jpeg;base64," + base64.b64encode(open(os.path.join(HERE, "diagram_vector.jpg"), "rb").read()).decode()
    return _VECTOR


# per look: title (face, size, spacing, upper), sub (face, size), left inset with an icon, without, right inset, height
SPEC = {
    "plain": dict(t=("sans600", 15, 0, False), s=("sans", 12.5), l=64, l0=20, r=22, h=68, lt=("sans700", 17, 1.4, False), ll=84, lh=92),
    "holo": dict(t=("sans600", 15.5, 0, False), s=("sans", 13), l=52, l0=22, r=40, h=68, lt=("sans700", 19, 1.2, False), ll=96, lh=96),
    "sketch": dict(t=("hand", 18.2, 0, False), s=("hand", 13.5), l=52, l0=20, r=22, h=72, lt=("hand", 22.5, 1, False), ll=82, lh=96),
}
MAX_W = 340


def _say(lines: list, nid: str) -> tuple[str, str]:
    lines = lines or [nid.rsplit(".", 1)[-1]]
    return lines[0], " · ".join(lines[1:])


def _words(n: dict) -> tuple[str, str]:
    """A card's title and the line under it: on the route, only a folded group's count ("4 parts"); the
    explanations are on hover and in the full view."""
    title, sub = _say(n["lines"], n["id"])
    if n.get("detail") == "route" and "members" not in n:
        sub = ""
    return title, sub


def _sizes(look: str, nodes: dict, opts: dict, back: dict, detail: str = "full", members: dict | None = None) -> dict:
    sp = SPEC[look]
    out = {}
    for nid, n in nodes.items():
        if n["container"]:
            continue
        title, sub = _say(n["lines"], nid)
        if detail == "route" and nid not in (members or {}):
            sub = ""            # the explanation is on hover and in the full view
        lead = _mapped(opts.get("tones") or {}, nid, back.get(nid, nid)) == "lead"
        tf = sp["lt"] if lead else sp["t"]
        has_icon = lead or bool(_mapped(opts.get("icons") or {}, nid, back.get(nid, nid)) or guess_icon(n["lines"] or [nid], n["cylinder"]))
        w = max(measure(title, tf[0], tf[1], tf[2], tf[3]), measure(sub, sp["s"][0], sp["s"][1]) if sub else 0)
        w += (sp["ll"] if lead else sp["l"] if has_icon else sp["l0"]) + sp["r"]
        out[nid] = (min(MAX_W, max(150, math.ceil(w / 4) * 4)), sp["lh"] if lead else (sp["h"] if sub else sp["h"] - 14))
    return out


def lay_out(lang: str, source: str, look: str, opts: dict, detail: str = "full") -> tuple[dict, list, dict]:
    """The second pass: the source again (folded to its route, or whole) with each part sized for this look's words,
    laid out by ELK."""
    d2, nodes, back, edges = first_pass(lang, source)
    said = {nid: n["lines"] for nid, n in nodes.items()}
    members = {}
    if detail == "route" and any(n["container"] for n in nodes.values()):
        d2, members = folded(d2, nodes, edges)
        nodes, _ = geometry(d2_svg(d2))
        for nid, n in nodes.items():
            if nid in said and nid not in members:
                n["lines"] = said[nid]          # sized and hinted by its full words; the route shows the title
    sizes = _sizes(look, nodes, opts, back, detail, members)
    extra = "".join(f"\n{_key(nid) if members else nid}.width: {w}\n{_key(nid) if members else nid}.height: {h}" for nid, (w, h) in sizes.items())
    placed, edges = geometry(d2_svg(d2 + "\n" + extra + "\n"))
    for nid, n in placed.items():
        n["lines"] = said.get(nid) if nid in said and nid not in members else nodes.get(nid, n)["lines"] or n["lines"]
        n["writer_id"] = back.get(nid, nid)
        n["detail"] = detail
        if nid in members:
            n["members"] = members[nid]
    return placed, edges, back


# ============================================================================ painting

def _e(s: str) -> str:
    return html.escape(s, quote=True)


def _t(x, y, text, size, color, weight=400, family="sans", anchor="start", extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT[family]}" font-size="{size}" font-weight="{weight}" fill="{color}" '
            f'text-anchor="{anchor}"{" " + extra if extra else ""}>{_e(text)}</text>')


def _icon(name, x, y, size, color, width=2.0, extra=""):
    s = size / 24
    return (f'<g transform="translate({x:.1f},{y:.1f}) scale({s:.4f})" fill="none" stroke="{color}" stroke-width="{width:.2f}" '
            f'stroke-linecap="round" stroke-linejoin="round"{" " + extra if extra else ""}>{ICONS[name]}</g>')


def _arrow(pts, size, color, style="fill", grow=3.0, sw=1.6):
    if len(pts) < 2:
        return ""
    (x1, y1), (x2, y2) = pts[-2], pts[-1]
    a = math.atan2(y2 - y1, x2 - x1)
    tx, ty = x2 + grow * math.cos(a), y2 + grow * math.sin(a)
    l = (tx - size * math.cos(a - 0.45), ty - size * math.sin(a - 0.45))
    r = (tx - size * math.cos(a + 0.45), ty - size * math.sin(a + 0.45))
    if style == "fill":
        return (f'<path d="M{l[0]:.1f},{l[1]:.1f} L{tx:.1f},{ty:.1f} L{r[0]:.1f},{r[1]:.1f} Z" fill="{color}" stroke="{color}" '
                f'stroke-width="1" stroke-linejoin="round"/>')
    return (f'<path d="M{l[0]:.1f},{l[1]:.1f} L{tx:.1f},{ty:.1f} L{r[0]:.1f},{r[1]:.1f}" fill="none" stroke="{color}" '
            f'stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round"/>')


def _d(pts) -> str:
    """An edge from its points, corners rounded (the engine's own path is never passed on)."""
    if not pts:
        return ""
    out = [f"M{pts[0][0]:.1f},{pts[0][1]:.1f}"]
    for i in range(1, len(pts)):
        x, y = pts[i]
        if 0 < i < len(pts) - 1:
            px, py = pts[i - 1]
            nx, ny = pts[i + 1]
            r = min(8.0, math.hypot(x - px, y - py) / 2, math.hypot(nx - x, ny - y) / 2)
            a = math.atan2(y - py, x - px)
            b = math.atan2(ny - y, nx - x)
            out.append(f"L{x - r * math.cos(a):.1f},{y - r * math.sin(a):.1f} Q{x:.1f},{y:.1f} {x + r * math.cos(b):.1f},{y + r * math.sin(b):.1f}")
        else:
            out.append(f"L{x:.1f},{y:.1f}")
    return " ".join(out)


def _corners(pts):
    """D2 writes a rounded corner as S/C segments whose end points sit just past the corner; keep turning points only."""
    out = []
    for p in pts:
        if out and abs(p[0] - out[-1][0]) < 0.5 and abs(p[1] - out[-1][1]) < 0.5:
            continue
        out.append(p)
    keep = [out[0]] if out else []
    for i in range(1, len(out) - 1):
        (ax, ay), (bx, by), (cx, cy) = keep[-1], out[i], out[i + 1]
        if abs((bx - ax) * (cy - by) - (by - ay) * (cx - bx)) > 1.0:
            keep.append(out[i])
    if len(out) > 1:
        keep.append(out[-1])
    # a near-orthogonal elbow D2 rounded (x then y within 12 px) becomes one corner
    tidy = [keep[0]] if keep else []
    for i in range(1, len(keep)):
        x, y = keep[i]
        px, py = tidy[-1]
        if 0 < abs(x - px) < 12 and 0 < abs(y - py) < 12 and 0 < i < len(keep) - 1:
            nx, ny = keep[i + 1]
            tidy.append((x, py) if abs(nx - x) < abs(ny - y) else (px, y))
            continue
        tidy.append((x, y))
    return tidy


def _spine(nodes: dict, edges: list) -> list:
    """The longest path through the top-level parts: what `numbered` numbers and the holo look lights."""
    def top(nid):
        while nodes.get(nid, {}).get("parent"):
            nid = nodes[nid]["parent"]
        return nid
    out = {}
    for e in edges:
        a, b = top(e["a"]), top(e["b"])
        if a != b and a in nodes and b in nodes:
            out.setdefault(a, set()).add(b)
    best = {}

    def longest(n, seen):
        if n in best:
            return best[n]
        tails = [longest(m, seen | {n}) for m in sorted(out.get(n, ())) if m not in seen]
        best[n] = [n] + max(tails, key=len, default=[])
        return best[n]
    starts = [n for n in nodes if not nodes[n].get("parent")]
    return max((longest(n, frozenset()) for n in sorted(starts)), key=len, default=[]) if starts else []


class _Ctx:
    def __init__(self, nodes, edges, opts, theme):
        self.nodes, self.edges, self.opts = nodes, edges, opts
        self.T = DARK if theme == "dark" else LIGHT
        self.dark = theme == "dark"
        self.spine = _spine(nodes, edges)
        self.steps = {n: f"{i + 1:02d}" for i, n in enumerate(self.spine)} if opts.get("numbered") and len(self.spine) > 1 else {}
        xs = [n["x"] for n in nodes.values()] + [n["x"] + n["w"] for n in nodes.values()]
        ys = [n["y"] for n in nodes.values()] + [n["y"] + n["h"] for n in nodes.values()]
        for e in edges:
            xs += [p[0] for p in e["pts"]]
            ys += [p[1] for p in e["pts"]]
        self.box = (min(xs), min(ys), max(xs), max(ys))

    def tone(self, n):
        return _mapped(self.opts.get("tones") or {}, n["id"], n.get("writer_id", n["id"]))

    def icon(self, n):
        if self.tone(n) == "lead":
            return "spark"
        return _mapped(self.opts.get("icons") or {}, n["id"], n.get("writer_id", n["id"])) or guess_icon(n["lines"] or [n["id"]], n["cylinder"])

    def linked(self, n):
        return _mapped(self.opts.get("links") or {}, n["id"], n.get("writer_id", n["id"])) is not None

    def top(self, nid):
        while self.nodes.get(nid, {}).get("parent"):
            nid = self.nodes[nid]["parent"]
        return nid

    def on_spine(self, e):
        a, b = self.top(e["a"]), self.top(e["b"])
        return a in self.spine and b in self.spine and abs(self.spine.index(a) - self.spine.index(b)) == 1


def _frame(c: _Ctx, pad: float, extra_right: float = 0):
    x0, y0, x1, y1 = c.box
    x0, y0, W, H = x0 - pad, y0 - pad, (x1 - x0) + 2 * pad + extra_right, (y1 - y0) + 2 * pad
    return x0, y0, W, H


def _open(x0, y0, W, H, defs="", style=""):
    return [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:.0f} {H:.0f}" width="{W:.0f}" height="{H:.0f}">',
            f"<defs>{defs}</defs>" if defs else "", f"<style>{style}</style>" if style else "",
            f'<g transform="translate({-x0:.1f},{-y0:.1f})">']


def _edge_label(c, e, color, bg, family="sans", size=11.5):
    lab = e.get("label")
    if not lab:
        return ""
    w = measure(lab["text"], "mono" if family == "mono" else "sans", size) + 14
    return (f'<rect x="{lab["x"] - w / 2:.1f}" y="{lab["y"] - 13:.1f}" width="{w:.1f}" height="19" rx="9.5" fill="{bg}"/>'
            + _t(lab["x"], lab["y"] + 1, lab["text"], size, color, 500, family, "middle"))


# ---------------------------------------------------------------------------- plain: clean architecture cards

def paint_plain(c: _Ctx) -> tuple[str, tuple]:
    T, dark = c.T, c.dark
    x0, y0, W, H = _frame(c, 24)
    defs = (f'<pattern id="dots" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="{T["ink3"]}" '
            f'opacity="{.22 if dark else .28}"/></pattern>'
            f'<filter id="lift" filterUnits="userSpaceOnUse" x="{x0:.0f}" y="{y0:.0f}" width="{W:.0f}" height="{H:.0f}"><feDropShadow dx="0" dy="{2 if dark else 3}" '
            f'stdDeviation="{3 if dark else 5}" flood-color="{"#000" if dark else "#102010"}" flood-opacity="{.45 if dark else .10}"/></filter>'
            f'<filter id="glow" filterUnits="userSpaceOnUse" x="{x0:.0f}" y="{y0:.0f}" width="{W:.0f}" height="{H:.0f}"><feDropShadow dx="0" dy="0" stdDeviation="9" '
            f'flood-color="{T["acc"]}" flood-opacity="{.32 if dark else .18}"/></filter>'
            '<clipPath id="face"><circle cx="0" cy="0" r="24"/></clipPath>')
    o = _open(x0, y0, W, H, defs)
    o.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{W:.1f}" height="{H:.1f}" fill="url(#dots)"/>')
    for n in sorted((n for n in c.nodes.values() if n["container"]), key=lambda n: n["id"].count(".")):
        title, sub = _say(n["lines"], n["id"])
        o.append(f'<rect x="{n["x"]:.1f}" y="{n["y"]:.1f}" width="{n["w"]:.1f}" height="{n["h"]:.1f}" rx="18" fill="{T["ink"]}" '
                 f'fill-opacity="{.025 if dark else .02}" stroke="{T["ink3"]}" stroke-opacity="{.45 if dark else .5}" stroke-width="1.2" stroke-dasharray="5 5"/>')
        ic = c.icon(n)
        tx = n["x"] + (42 if ic else 18)
        if ic:
            o.append(_icon(ic, n["x"] + 18, n["y"] + 14, 16, T["ink3"]))
        o.append(_t(tx, n["y"] + 27, fit(title, "sans600", 12, n["w"] - 60, 1.1, True).upper(), 12, T["ink2"], 600, extra='letter-spacing="1.1"'))
        if sub:
            sx = tx + measure(title, "sans600", 12, 1.1, True) + 12
            o.append(_t(sx, n["y"] + 27, fit(sub, "sans", 12.5, n["x"] + n["w"] - sx - 16), 12.5, T["ink3"]))
    for e in c.edges:
        pts = _corners(e["pts"])
        dashed = e["dashed"] or not (c.on_spine(e) or not c.spine)
        o.append(f'<path d="{_d(pts)}" fill="none" stroke="{T["ink3"]}" stroke-opacity="{.6 if dashed else .85}" stroke-width="1.6"'
                 f'{" stroke-dasharray=\"4 4\"" if dashed else ""} stroke-linecap="round" stroke-linejoin="round"/>')
        o.append(_arrow(pts, 8, T["ink3"]))
        o.append(_edge_label(c, e, T["ink2"], T["card"]))
    for n in c.nodes.values():
        if n["container"]:
            continue
        title, sub = _words(n)
        tone = c.tone(n)
        lead = tone == "lead"
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        stroke = T["acc"] if lead else T["amber"] if tone == "warn" else T["ring"]
        o.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="14" fill="{T["s2"] if dark else T["card"]}" '
                 f'stroke="{stroke}" stroke-width="{1.6 if lead or tone == "warn" else 1.2}" filter="url(#{"glow" if lead else "lift"})"'
                 f'{" opacity=\".7\"" if tone == "muted" else ""}/>')
        cy = y + h / 2
        ic = c.icon(n)
        if lead:
            fx, fy = x + 42, cy
            o.append(f'<circle cx="{fx:.1f}" cy="{fy:.1f}" r="27" fill="none" stroke="{T["acc"]}" stroke-width="2"/>')
            o.append(f'<g transform="translate({fx:.1f},{fy:.1f})"><image href="{vector_art()}" x="-24" y="-24" width="48" height="48" '
                     f'clip-path="url(#face)" preserveAspectRatio="xMidYMid slice"/></g>')
            o.append(f'<circle cx="{fx + 19:.1f}" cy="{fy + 19:.1f}" r="5.5" fill="{T["acc"]}" stroke="{T["s2"] if dark else T["card"]}" stroke-width="2.5"/>')
            tx, tf = x + 84, ("sans700", 17, 1.4)
        else:
            if ic:
                bg, fg = ((T["amtint"], T["amtext"]) if tone == "warn" else (T["infotint"], T["info"]) if tone == "info" else (T["atint"], T["atext"]))
                o.append(f'<rect x="{x + 14:.1f}" y="{cy - 19:.1f}" width="38" height="38" rx="10" fill="{bg}"/>')
                o.append(_icon(ic, x + 23, cy - 10, 20, fg, 1.9))
            tx, tf = x + (64 if ic else 20), ("sans600", 15, 0)
        room = x + w - tx - 18
        title = fit(title, tf[0], tf[1], room, tf[2])
        if sub:
            o.append(_t(tx, cy - 3, title, tf[1], T["ink"], 700 if lead else 600, extra='letter-spacing="1.4"' if lead else ""))
            o.append(_t(tx, cy + 15, fit(sub, "sans", 12.5, room), 12.5, T["ink2"]))
        else:
            o.append(_t(tx, cy + 5, title, tf[1], T["ink"], 700 if lead else 600, extra='letter-spacing="1.4"' if lead else ""))
        if c.linked(n):
            o.append(_icon("link", x + w - 22, y + 9, 12, T["ink3"], 2.2))
        if n["id"] in c.steps:
            o.append(_t(x + w - 10, y + h - 9, c.steps[n["id"]], 10, T["ink3"], 600, "mono", "end"))
    o.append("</g></svg>")
    return "".join(o), (x0, y0, W, H)


# ---------------------------------------------------------------------------- holo: glowing wireframe

def _chamfer(x, y, w, h, k):
    return f"M{x + k:.1f},{y:.1f} L{x + w:.1f},{y:.1f} L{x + w:.1f},{y + h - k:.1f} L{x + w - k:.1f},{y + h:.1f} L{x:.1f},{y + h:.1f} L{x:.1f},{y + k:.1f} Z"


def paint_holo(c: _Ctx) -> tuple[str, tuple]:
    """The house look with A's restraint (the design judge's word): A's spacing and quiet arrows; labels and status
    at EMBER (no glow), the route's cards at GLOW (one soft pass), VECTOR's emitter the only FLARE; still; the
    numbered route first with its starting link marked; real links shown distinctly, nothing that only looks
    clickable; Geist labels, sized up, their contrast held in both themes (tests/test_diagram.py)."""
    T, dark = c.T, c.dark
    A = T["acc"]
    x0, y0, W, H = _frame(c, 32)
    U = f'filterUnits="userSpaceOnUse" x="{x0:.0f}" y="{y0:.0f}" width="{W:.0f}" height="{H:.0f}"'
    defs = (f'<pattern id="grid" width="28" height="28" patternUnits="userSpaceOnUse"><path d="M28 0H0V28" fill="none" stroke="{A}" stroke-opacity="{.05 if dark else .07}" stroke-width="1"/></pattern>'
            f'<radialGradient id="vig" cx="50%" cy="40%" r="75%"><stop offset="0" stop-color="{A}" stop-opacity="{.06 if dark else 0}"/><stop offset="1" stop-color="{T["stage"]}" stop-opacity="0"/></radialGradient>'
            f'<linearGradient id="panel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{A}" stop-opacity="{.09 if dark else .05}"/><stop offset="1" stop-color="{A}" stop-opacity="{.03 if dark else .015}"/></linearGradient>'
            '<pattern id="scan" width="4" height="3" patternUnits="userSpaceOnUse"><rect width="4" height="1" fill="#000" opacity=".25"/></pattern>'
            f'<filter id="glow" {U}><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>'
            f'<filter id="flare" {U}><feGaussianBlur stdDeviation="9" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>'
            '<clipPath id="face"><circle cx="0" cy="0" r="30"/></clipPath>')
    o = _open(x0, y0, W, H, defs)
    for fill in (T["stage"], "url(#grid)", "url(#vig)"):
        o.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{W:.1f}" height="{H:.1f}" fill="{fill}"/>')

    def layer(parts: list, flt: str) -> str:
        if not parts:
            return ""
        return (f'<g filter="url(#{flt})">' if dark else "<g>") + "".join(parts) + "</g>"

    # groups (the full view): a dashed hairline and a small-caps title; no tab, nothing that looks like a button
    for n in sorted((n for n in c.nodes.values() if n["container"]), key=lambda n: n["id"].count(".")):
        title, sub = _say(n["lines"], n["id"])
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        o.append(f'<path d="{_chamfer(x, y, w, h, 14)}" fill="{A}" fill-opacity="{.02 if dark else .015}" stroke="{T["ink3"]}" '
                 f'stroke-opacity=".45" stroke-width="1.2" stroke-dasharray="5 5"/>')
        o.append(_t(x + 18, y + 26, fit(title, "sans600", 12.5, w - 40, 1.2, True).upper(), 12.5, T["ink2"], 600, extra='letter-spacing="1.2"'))
        if sub:
            sx = x + 30 + measure(title, "sans600", 12.5, 1.2, True)
            o.append(_t(sx, y + 26, fit(sub, "sans", 13, x + w - sx - 16), 13, T["ink3"]))
        if n["id"] in c.steps:
            o.append(_step(x + w - 14, y + 12, c.steps[n["id"]], T, anchor="end"))
    # the arrows, quiet: the route's in the accent, the rest dashed and grey; the first step of the route marked
    first = c.spine[:2] if len(c.spine) > 1 else []
    for e in c.edges:
        pts = _corners(e["pts"])
        route = c.on_spine(e) or not c.spine
        a, b = c.nodes.get(e["a"], {}), c.nodes.get(e["b"], {})
        info = "info" in (c.tone(a) if a else None, c.tone(b) if b else None)
        col = T["info"] if info else A if route else T["ink3"]
        starting = bool(first) and c.top(e["a"]) == first[0] and c.top(e["b"]) == first[1]
        dashed = e["dashed"] or not route
        o.append(f'<path d="{_d(pts)}" fill="none" stroke="{col}" stroke-opacity="{.95 if starting else .7 if route else .55}" '
                 f'stroke-width="{2.4 if starting else 1.6}"{" stroke-dasharray=\"4 4\"" if dashed else ""} stroke-linecap="round" stroke-linejoin="round"/>')
        o.append(_arrow(pts, 9 if starting else 8, col, "fill", 3))
        o.append(_edge_label(c, e, T["ink2"], T["stage"], "sans", 12))
        if starting and len(pts) > 1:
            (sx, sy), (nx, ny) = pts[0], pts[1]
            o.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="4.5" fill="{A}" stroke="{T["stage"]}" stroke-width="2"/>')
            o.append(_chip((sx + nx) / 2 + 12, (sy + ny) / 2 + 5, "Start", T["atint"], T["atext"]))
    glowing, flare, words = [], [], []
    for n in c.nodes.values():
        if n["container"]:
            continue
        title, sub = _words(n)
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        tone = c.tone(n)
        lead, warn = tone == "lead", tone == "warn"
        route = c.top(n["id"]) in c.spine or not c.spine
        linked = c.linked(n)
        col = T["amber"] if warn else T["info"] if tone == "info" else A
        op = ' opacity=".6"' if tone == "muted" else ""
        shape = _chamfer(x, y, w, h, 10)
        words.append(f'<path d="{shape}" fill="{T["stage"]}"{op}/><path d="{shape}" fill="url(#panel)"{op}/>')
        stroke = f'<path d="{shape}" fill="none" stroke="{col}" stroke-opacity="{.95 if lead else .6 if route else .3}" stroke-width="{1.6 if lead else 1.2}"{op}/>'
        if lead:
            flare.append(stroke)
        elif route:
            glowing.append(stroke)
        else:
            words.append(stroke)
        cy = y + h / 2
        if lead:
            fx, fy = x + 46, cy
            flare.append(f'<circle cx="{fx:.1f}" cy="{fy:.1f}" r="31" fill="none" stroke="{A}" stroke-width="1.8"/>')
            words.append(f'<g transform="translate({fx:.1f},{fy:.1f})"><image href="{vector_art()}" x="-30" y="-30" width="60" height="60" '
                         f'clip-path="url(#face)" preserveAspectRatio="xMidYMid slice"/><circle r="30" fill="url(#scan)"/></g>')
            tx, size, weight = x + 96, 19, 700
        else:
            ic = c.icon(n)
            if ic:
                words.append(_icon(ic, x + 18, cy - 10, 20, T["amtext"] if warn else T["info"] if tone == "info" else T["atext"], 1.8, op.strip()))
            tx, size, weight = x + (52 if ic else 22), 15.5, 600
        room = x + w - tx - (40 if linked else 18)
        face = "sans700" if lead else "sans600"
        ink = T["atext"] if linked else T["ink"]
        tline = fit(title, face, size, room, 1.2 if lead else 0)
        extra = (f'letter-spacing="1.2"' if lead else "") + (" text-decoration=\"underline\"" if linked else "") + (op if op else "")
        ty = cy + (-3 if sub else 5.5)
        words.append(_t(tx, ty, tline, size, ink, weight, extra=extra.strip()))
        if sub:
            words.append(_t(tx, cy + 16, fit(sub, "sans", 13, room), 13, T["ink2"], extra=op.strip()))
        if linked:
            # a real link, said by its own mark: an open-in arrow in the accent
            words.append(_icon("open", x + w - 30, cy - 8, 16, T["atext"], 2))
        if c.steps.get(n["id"]):
            words.append(_step(x + 10, y - 9, c.steps[n["id"]], T))
    o.append(layer(glowing, "glow"))
    o.append(layer(flare, "flare"))
    o.extend(words)
    o.append("</g></svg>")
    return "".join(o), (x0, y0, W, H)


def _step(x, y, n, T, anchor="start"):
    """A route step's number, at EMBER: a small mono badge on the card's edge."""
    w = 26
    bx = x - w if anchor == "end" else x
    return (f'<rect x="{bx:.1f}" y="{y:.1f}" width="{w}" height="18" rx="9" fill="{T["stage"]}" stroke="{T["ink3"]}" stroke-opacity=".6"/>'
            + _t(bx + w / 2, y + 13, n, 11, T["ink2"], 600, "mono", "middle"))


def _chip(x, y, words, bg, fg):
    w = measure(words, "sans600", 12) + 16
    return (f'<rect x="{x:.1f}" y="{y - 13:.1f}" width="{w:.1f}" height="20" rx="10" fill="{bg}"/>'
            + _t(x + w / 2, y + 1, words, 12, fg, 600, anchor="middle"))


# ---------------------------------------------------------------------------- sketch: hand-drawn (kept, not offered)

class _Rough:
    def __init__(self, seed):
        self.r = random.Random(seed)

    def j(self, v):
        return self.r.uniform(-v, v)

    def line(self, x1, y1, x2, y2, rough=1.0, passes=2):
        ln = math.hypot(x2 - x1, y2 - y1) or 1
        off = min(2.6, ln * 0.014) * rough
        out = []
        for _ in range(passes):
            ax, ay, bx, by = x1 + self.j(off), y1 + self.j(off), x2 + self.j(off), y2 + self.j(off)
            nx, ny = -(by - ay) / ln, (bx - ax) / ln
            bow = self.j(ln * 0.012 * rough + 0.6)
            out.append(f"M{ax:.1f},{ay:.1f} Q{(ax + bx) / 2 + nx * bow:.1f},{(ay + by) / 2 + ny * bow:.1f} {bx:.1f},{by:.1f}")
        return " ".join(out)

    def rect(self, x, y, w, h, rough=1.6):
        o = 7
        return " ".join([self.line(x - o * self.r.random(), y, x + w + o * self.r.random(), y, rough),
                         self.line(x + w, y - o * self.r.random(), x + w, y + h + o * self.r.random(), rough),
                         self.line(x + w + o * self.r.random(), y + h, x - o * self.r.random(), y + h, rough),
                         self.line(x, y + h + o * self.r.random(), x, y - o * self.r.random(), rough)])

    def hachure(self, x, y, w, h, gap=9.0, angle=-41):
        a = math.radians(angle)
        dx, dy = math.cos(a), math.sin(a)
        out, k = [], -(w + h)
        while k < w + h:
            pts = []
            for (px, py, qx, qy) in ((x, y, x + w, y), (x + w, y, x + w, y + h), (x, y + h, x + w, y + h), (x, y, x, y + h)):
                f1 = (px - x) * dy - (py - y) * dx - k
                f2 = (qx - x) * dy - (qy - y) * dx - k
                if (f1 <= 0 <= f2) or (f2 <= 0 <= f1):
                    tt = f1 / (f1 - f2) if f1 != f2 else 0
                    pts.append((px + (qx - px) * tt, py + (qy - py) * tt))
            if len(pts) >= 2 and math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) > 4:
                out.append(self.line(pts[0][0] + 2 * dx, pts[0][1] + 2 * dy, pts[1][0] - 2 * dx, pts[1][1] - 2 * dy, 0.6, 1))
            k += gap
        return " ".join(out)

    def poly(self, pts, rough=1.0):
        return " ".join(self.line(*pts[i], *pts[i + 1], rough) for i in range(len(pts) - 1))

    def circle(self, cx, cy, r):
        out = []
        for _ in range(2):
            st = self.r.uniform(0, 6.28)
            ps = [(cx + (r + self.j(r * .05)) * math.cos(st + i * 6.283 / 18), cy + (r + self.j(r * .05)) * math.sin(st + i * 6.283 / 18)) for i in range(20)]
            out.append("M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in ps))
        return " ".join(out)


def paint_sketch(c: _Ctx) -> tuple[str, tuple]:
    R = _Rough(7)
    dark = c.dark
    x0, y0, W, H = _frame(c, 36)
    ink, ink2, paper = ("#E9EFE6", "#B9C7B5", "#0E1611") if dark else ("#1B2A1B", "#3D4F3B", "#FBFCF8")
    fills = {None: ("#39FF14" if dark else "#3FAF3A", .22 if dark else .34), "lead": ("#39FF14" if dark else "#3FAF3A", .3),
             "warn": ("#E8B930", .36), "info": ("#7CC8F5", .30), "muted": (ink2, .14)}
    halo = f'paint-order="stroke" stroke="{paper}" stroke-width="5" stroke-linejoin="round"'
    defs = '<clipPath id="face"><circle cx="0" cy="0" r="25"/></clipPath>'
    o = _open(x0, y0, W, H, defs)
    o.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{W:.1f}" height="{H:.1f}" fill="{paper}"/>')
    for n in sorted((n for n in c.nodes.values() if n["container"]), key=lambda n: n["id"].count(".")):
        title, sub = _say(n["lines"], n["id"])
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        o.append(f'<path d="{R.rect(x, y, w, h, 0.7)}" fill="none" stroke="{ink2}" stroke-width="1.3" stroke-dasharray="7 6" stroke-linecap="round"/>')
        tw = measure(title, "hand", 18.2)
        o.append(_t(x + 16, y + 26, title, 17, ink, 600, "hand", extra=halo))
        if sub:
            o.append(_t(x + 26 + tw, y + 26, fit(sub, "hand", 14, w - tw - 44), 14, ink2, 400, "hand", extra=halo))
        o.append(f'<path d="{R.line(x + 14, y + 33, x + 18 + tw, y + 32, 0.8, 1)}" stroke="{fills[None][0]}" stroke-width="2.2" fill="none" stroke-linecap="round" opacity=".8"/>')
    for e in c.edges:
        pts = _corners(e["pts"])
        if len(pts) < 2:
            continue
        (x1, y1), (x2, y2) = pts[-2], pts[-1]
        o.append(f'<path d="{R.poly(pts, 1.2)}" fill="none" stroke="{ink}" stroke-width="1.5" stroke-linecap="round"{" stroke-dasharray=\"5 5\"" if e["dashed"] else ""}/>')
        a = math.atan2(y2 - y1, x2 - x1)
        tx, ty = x2 + 3 * math.cos(a), y2 + 3 * math.sin(a)
        for s in (-0.5, 0.5):
            o.append(f'<path d="{R.line(tx - 13 * math.cos(a + s), ty - 13 * math.sin(a + s), tx, ty, 0.6, 2)}" fill="none" stroke="{ink}" stroke-width="1.5" stroke-linecap="round"/>')
        if e.get("label"):
            o.append(_t(e["label"]["x"], e["label"]["y"] + 1, e["label"]["text"], 14, ink2, 500, "hand", "middle", halo))
    for n in c.nodes.values():
        if n["container"]:
            continue
        title, sub = _words(n)
        x, y, w, h = n["x"], n["y"], n["w"], n["h"]
        tone = c.tone(n)
        col, op = fills.get(tone, fills[None])
        o.append(f'<path d="{R.hachure(x + 2, y + 2, w - 4, h - 4)}" fill="none" stroke="{col}" stroke-opacity="{op}" stroke-width="1.4" stroke-linecap="round"/>')
        o.append(f'<path d="{R.rect(x, y, w, h)}" fill="none" stroke="{ink}" stroke-width="1.7" stroke-linecap="round"/>')
        cy = y + h / 2
        if tone == "lead":
            fx, fy = x + 41, cy
            o.append(f'<circle cx="{fx:.1f}" cy="{fy:.1f}" r="25" fill="{paper}"/>')
            o.append(f'<g transform="translate({fx:.1f},{fy:.1f})"><image href="{vector_art()}" x="-25" y="-25" width="50" height="50" clip-path="url(#face)" preserveAspectRatio="xMidYMid slice"/></g>')
            o.append(f'<path d="{R.circle(fx, fy, 27)}" fill="none" stroke="{ink}" stroke-width="1.6"/>')
            tx, size = x + 80, 21
        else:
            ic = c.icon(n)
            if ic:
                o.append(_icon(ic, x + 16, cy - 11, 22, ink, 1.8))
            tx, size = x + (50 if ic else 20), 17
        room = x + w - tx - 18
        if sub:
            o.append(_t(tx, cy - 3, fit(title, "hand", size * 1.07, room), size, ink, 700 if tone == "lead" else 600, "hand", extra=halo))
            o.append(_t(tx, cy + 17, fit(sub, "hand", 13.5, room), 13.5, ink2, 400, "hand", extra=halo))
        else:
            o.append(_t(tx, cy + 6, fit(title, "hand", size * 1.07, room), size, ink, 600, "hand", extra=halo))
        if c.linked(n):
            o.append(_icon("link", x + w - 22, y + 8, 13, ink2, 2))
    o.append("</g></svg>")
    return "".join(o), (x0, y0, W, H)


PAINTERS = {"holo": paint_holo, "plain": paint_plain, "sketch": paint_sketch}


# ============================================================================ the safety check on every answer

ALLOWED = {"svg", "g", "defs", "rect", "path", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "pattern",
           "linearGradient", "radialGradient", "stop", "filter", "feGaussianBlur", "feMerge", "feMergeNode", "feDropShadow", "clipPath", "image"}
DATA_IMAGE_RE = re.compile(r"data:image/(?:jpeg|png);base64,[A-Za-z0-9+/=]+")


def safe(svg: str) -> str:
    """Raise unless every element is one this module writes, no attribute is an event, every reference is inside the
    drawing (`#id`) or an image we embedded; no style element, no motion: a drawing holds still."""
    root = ET.fromstring(svg)
    for el in root.iter():
        tag = el.tag[len(NS):] if el.tag.startswith(NS) else el.tag
        if tag not in ALLOWED:
            raise ValueError(f"element {tag}")
        for name, value in el.attrib.items():
            local = name.rsplit("}", 1)[-1].lower()
            if local.startswith("on"):
                raise ValueError(f"attribute {local}")
            if local == "href" and not (value.startswith("#") or (tag == "image" and DATA_IMAGE_RE.fullmatch(value))):
                raise ValueError("href")
            for ref in re.findall(r"url\(([^)]*)\)", value):
                if not ref.startswith("#"):
                    raise ValueError("url")
            if "javascript:" in value.lower():
                raise ValueError("javascript")
    return svg


# ============================================================================ drawing, kept by hash

_KEPT: OrderedDict = OrderedDict()
_LOCK = threading.Lock()


def fingerprint(opts: dict, look: str, theme: str, detail: str = "route") -> str:
    made_of = {k: opts.get(k) for k in ("lang", "source", "links", "hints", "icons", "tones", "numbered")}
    return hashlib.sha256(json.dumps([PAINTER, look, theme, detail, made_of], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def render(opts: dict, look: str = DEFAULT_LOOK, theme: str = "dark", detail: str = "route") -> dict:
    """The drawing in one look, theme and detail: {hash, svg, width, height, nodes}, or Unrenderable. `nodes` is the
    hit map, in the order a keyboard visits it (the route's steps first, then the rest top to bottom): each part's box
    in the SVG's own units, its words for the hover, its link, and a folded group's members, so a viewer never reads
    the SVG to find a part."""
    if look not in LOOKS or theme not in THEMES or detail not in DETAILS:
        raise Unrenderable("no such look")
    if not engines()[opts["lang"]]:
        raise Unrenderable("this store has no diagram engine yet; the source is kept and draws once it has")
    key = fingerprint(opts, look, theme, detail)
    with _LOCK:
        if key in _KEPT:
            _KEPT.move_to_end(key)
            return _KEPT[key]
    nodes, edges, _ = lay_out(opts["lang"], opts["source"], look, opts, detail)
    ctx = _Ctx(nodes, edges, opts, theme)
    svg, (x0, y0, W, H) = PAINTERS[look](ctx)
    safe(svg)
    hit = []
    order = {nid: i for i, nid in enumerate(ctx.spine)}
    for n in sorted(nodes.values(), key=lambda n: (order.get(n["id"], len(order)), n["container"], round(n["y"] / 8), n["x"], n["id"])):
        title, sub = _say(n["lines"], n["id"])
        wid = n.get("writer_id", n["id"])
        entry = {"id": wid, "title": title, "box": [round(n["x"] - x0, 1), round(n["y"] - y0, 1), round(n["w"], 1), round(n["h"], 1)],
                 "hint": _mapped(opts.get("hints") or {}, n["id"], wid) or " · ".join(n["lines"]) or title}
        if n["container"]:
            entry["group"] = True
        if "members" in n:
            entry["members"] = n["members"]
        if n["id"] in ctx.steps:
            entry["step"] = int(ctx.steps[n["id"]])
        link = _mapped(opts.get("links") or {}, n["id"], wid)
        if link:
            entry["link"] = link
        hit.append(entry)
    answer = {"hash": key, "look": look, "theme": theme, "detail": detail, "svg": svg, "width": round(W), "height": round(H), "nodes": hit}
    with _LOCK:
        _KEPT[key] = answer
        while len(_KEPT) > KEEP:
            _KEPT.popitem(last=False)
    return answer


def reading(opts: dict) -> dict:
    """What a page's live read says of a diagram widget: its state and the hit map of the default look, never the
    drawings themselves (those come from the widget's own route, by look and theme)."""
    try:
        drawn = render(opts, DEFAULT_LOOK, "dark")
    except Unrenderable as why:
        return {"state": "failed", "why": why.words, "as_of": None, "age_s": None, "stale": False,
                "data": {"lang": opts["lang"], "looks": list(OFFERED), "default_look": DEFAULT_LOOK}}
    return {"state": "ok", "as_of": None, "age_s": None, "stale": False,
            "data": {"lang": opts["lang"], "hash": drawn["hash"], "width": drawn["width"], "height": drawn["height"], "nodes": drawn["nodes"],
                     "looks": list(OFFERED), "default_look": DEFAULT_LOOK, "details": list(DETAILS)}}
