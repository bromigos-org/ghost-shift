"""A change's proof, as data: what a run stored to show its work, sorted into
before/after pairs, loops and demos (docs/media.md, "Proof").

A run stores pictures and clips with the media kit (`media render`, `media
frame --attach`, `media make`); each lands in `media.json` with its kind and,
for a picture, its place in a before/after pair and a one-line caption. The
publishing job lists them in the receipt and the Reviews ledger, and the tick
tells the session store `artifact.recorded` for each. This module turns that
same list (receipt.parse_media's entries, or artifact.recorded payloads) into
one object that anything showing the work can carry: a pull request's
receipt, a card, a channel or thread post, a work note, a Dossier, the
brief's reel.

    build(bucket, items)   {schema, bucket, pairs, stills, loops, demo, vertical, videos}
    summary(proof)         "1 before/after pair, a looping GIF and a narrated demo"
    lines(proof)           Markdown bullets: each pair's captions and storage keys

A pair is a before and an after of the same kind, in the order stored; framed
pictures (`media frame`, kind image, named frame-*) come before the design
judge's raw renders. A picture with no partner, or with state `other`, is a
still. Refs carry storage keys and checksums only, never a host name: a
public repository's receipt is public, and the proof edition (the session
store's) is what turns a key into a link.

Nothing here reads or writes anything; the items are checked again here,
since a post or a card may hand them over from elsewhere. Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["SCHEMA", "KINDS", "STATES", "build", "summary", "lines", "empty"]

SCHEMA = 1
KINDS = ("video", "loop", "thumbnail", "captions", "chapters", "image", "audio", "file", "render", "screenshot")
STATES = ("before", "after", "other")
PICTURES = ("image", "render", "screenshot")
MAX_PAIRS = 6
MAX_STILLS = 6
MAX_CAPTION = 120
_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,40}/[0-9]{1,20}-[0-9]{1,3}/[a-z0-9][a-z0-9_-]{0,63}(\.[a-z0-9_-]{1,10}){1,2}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")


def _ref(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    key, digest, kind, size = item.get("key"), item.get("sha256"), item.get("kind", "file"), item.get("bytes")
    if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        return None
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= 1 << 31:
        return None
    ref = {"key": key, "name": key.rsplit("/", 1)[1], "kind": kind if kind in KINDS else "file", "bytes": size, "sha256": digest}
    if item.get("state") in STATES:
        ref["state"] = item["state"]
    caption = item.get("caption")
    caption = " ".join(re.sub(r"[\x00-\x1f\x7f<>`]", " ", caption).split())[:MAX_CAPTION] if isinstance(caption, str) else ""
    if caption:
        ref["caption"] = caption
    return ref


def _framed(ref: dict) -> bool:
    return ref["kind"] == "image" and ref["name"].startswith("frame-")


def build(bucket: str, items) -> dict:
    """The proof of one run (or of a card's runs, items oldest first). Items
    of the wrong shape are left out; nothing that fits is an empty proof."""
    refs, seen = [], set()
    for item in items if isinstance(items, (list, tuple)) else ():
        ref = _ref(item)
        if ref and ref["key"] not in seen:
            seen.add(ref["key"])
            refs.append(ref)
    pairs, stills = [], []
    for group in ([r for r in refs if r["kind"] in PICTURES and _framed(r)], [r for r in refs if r["kind"] in PICTURES and not _framed(r)]):
        befores = [r for r in group if r.get("state") == "before"]
        afters = [r for r in group if r.get("state") == "after"]
        for n in range(max(len(befores), len(afters))):
            if n < len(befores) and n < len(afters):
                pairs.append({"before": befores[n], "after": afters[n]})
            else:
                stills.append(befores[n] if n < len(befores) else afters[n])
        stills += [r for r in group if r.get("state") not in ("before", "after")]
    loops = [r for r in refs if r["kind"] == "loop"]
    loops.sort(key=lambda r: (not r["name"].endswith(".gif"), refs.index(r)))
    videos = [r for r in refs if r["kind"] == "video"]
    demo = next((r for r in videos if r["name"].startswith("youtube-")), None)
    vertical = next((r for r in videos if r["name"].startswith("vertical-")), None)
    return {"schema": SCHEMA, "bucket": bucket if isinstance(bucket, str) and _BUCKET.fullmatch(bucket) else "",
            "pairs": pairs[:MAX_PAIRS], "stills": stills[:MAX_STILLS], "loops": loops[:2], "demo": demo, "vertical": vertical,
            "videos": [r for r in videos if r is not demo and r is not vertical][:4]}


def empty(proof: dict | None) -> bool:
    return not proof or not (proof.get("pairs") or proof.get("stills") or proof.get("loops") or proof.get("demo") or proof.get("vertical")
                             or proof.get("videos"))


def _count(n: int, one: str, many: str) -> str:
    return f"{'a' if n == 1 and one[0] not in 'aeiou' else 'an' if n == 1 else n} {one if n == 1 else many}"


def summary(proof: dict | None) -> str:
    """One plain line for a post or a card: what the proof holds."""
    if empty(proof):
        return ""
    parts = []
    if proof["pairs"]:
        parts.append(f"{len(proof['pairs'])} before/after pair" + ("s" if len(proof["pairs"]) > 1 else ""))
    if proof["stills"]:
        parts.append(_count(len(proof["stills"]), "picture", "pictures"))
    if proof["loops"]:
        parts.append("a looping GIF" if proof["loops"][0]["name"].endswith(".gif") else "a looping clip")
    if proof["demo"]:
        parts.append("a narrated demo")
    if proof["vertical"]:
        parts.append("a vertical cut")
    if proof["videos"]:
        parts.append(_count(len(proof["videos"]), "video", "videos"))
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _show(ref: dict) -> str:
    caption = f" {ref['caption']}" if ref.get("caption") else ""
    return f"`{ref['name']}`{caption.replace('`', chr(39))} (`{ref['key']}`)"


def lines(proof: dict | None) -> list[str]:
    """Markdown bullets, one per pair, still, loop and demo."""
    if empty(proof):
        return []
    out = []
    for n, pair in enumerate(proof["pairs"], 1):
        out.append(f"- Pair {n}: before {_show(pair['before'])}; after {_show(pair['after'])}")
    out += [f"- Picture: {_show(ref)}" for ref in proof["stills"]]
    out += [f"- Loop: {_show(ref)}" for ref in proof["loops"][:1]]
    if proof["demo"]:
        out.append(f"- Narrated demo: {_show(proof['demo'])}")
    if proof["vertical"]:
        out.append(f"- Vertical cut: {_show(proof['vertical'])}")
    out += [f"- Video: {_show(ref)}" for ref in proof["videos"]]
    return out
