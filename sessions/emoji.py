"""A company's own emoji and emoji packs (docs/sessions.md, "Custom emoji").

A company adds its own emoji (a name and a small image) and installs packs
of them, each pack with its licence and attribution kept beside it and
shown in the picker. The shape is Matrix's image packs (MSC2545,
`m.image_pack`: images by shortcode, and `pack {display_name, attribution}`)
so one pack serves the company's channels and the messenger.

- **The image.** PNG, GIF or WebP, animated allowed (an animated GIF or
  WebP, or an animated PNG), square, at most `MAX_SIDE` pixels a side and
  `MAX_BYTES` bytes. It is kept in the store's own database under the
  company's row-level security and served only through the store, never as
  a web address.
- **The name.** Lowercase, `[a-z0-9_-]`, 1 to 32, inside MSC2545's
  shortcode rule; used in a reaction as `mark:<name>` and in words as
  `:name:`.
- **Who.** Owners and members add; the one who added an emoji removes it,
  and an owner removes anyone's. A removed emoji keeps its row: old
  reactions and words show its name.
- **How many.** At most `MAX_DEFAULT` live emoji a company, unless its
  settings say otherwise (`tenants.<slug>.emoji_max`).

Standard library only (psycopg is the caller's); part of the store's image.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import struct
from datetime import datetime

MAX_BYTES = 256 * 1024
MAX_SIDE = 512
MAX_DEFAULT = 200
MAX_PACK_IMAGES = 20          # one call installs at most this many; a larger pack comes in several
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
PACK_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
SOURCES = ("company", "bundled", "download", "import")
COMPANY_PACK = "company"
ANCHOR = "emoji:company"
TYPES = ("emoji.changed",)
MIMES = ("image/png", "image/gif", "image/webp")


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


# --------------------------------------------------------------- the image

def inspect(data: bytes) -> dict:
    """What an image is, read from its own bytes: {mime, width, height,
    animated}. Raises Refused for anything else, too big, or not square."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise Refused(400, "bad_request", "an image is needed")
    if len(data) > MAX_BYTES:
        raise Refused(413, "too_large", f"an emoji's image is at most {MAX_BYTES // 1024} KiB")
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        info = {"mime": "image/png", "width": width, "height": height, "animated": b"acTL" in data[:4096]}
    elif data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        info = {"mime": "image/gif", "width": width, "height": height, "animated": _gif_frames(data) > 1}
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 25:
        info = _webp(data)
    else:
        raise Refused(415, "unsupported", "an emoji's image is a PNG, a GIF or a WebP")
    if not (1 <= info["width"] <= MAX_SIDE and 1 <= info["height"] <= MAX_SIDE):
        raise Refused(400, "bad_size", f"an emoji's image is at most {MAX_SIDE} pixels a side")
    if info["width"] != info["height"]:
        raise Refused(400, "not_square", "an emoji's image is square")
    return info


def _gif_frames(data: bytes) -> int:
    """How many images a GIF holds (its image descriptors), counted by
    walking its blocks; 2 is as far as it needs to count."""
    if len(data) < 13:
        return 0
    at = 13
    flags = data[10]
    if flags & 0x80:
        at += 3 * (2 ** ((flags & 0x07) + 1))
    frames = 0
    while at < len(data) and frames < 2:
        block = data[at]
        if block == 0x3B:
            break
        if block == 0x21:                   # an extension: label, then sub-blocks
            at += 2
            at = _skip_blocks(data, at)
        elif block == 0x2C:                 # an image: descriptor, a local table, LZW size, sub-blocks
            frames += 1
            if at + 10 > len(data):
                break
            local = data[at + 9]
            at += 10
            if local & 0x80:
                at += 3 * (2 ** ((local & 0x07) + 1))
            at += 1
            at = _skip_blocks(data, at)
        else:
            break
    return frames


def _skip_blocks(data: bytes, at: int) -> int:
    while at < len(data):
        size = data[at]
        at += 1
        if size == 0:
            return at
        at += size
    return at


def _webp(data: bytes) -> dict:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        flags = data[20]
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return {"mime": "image/webp", "width": width, "height": height, "animated": bool(flags & 0x02)}
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return {"mime": "image/webp", "width": (bits & 0x3FFF) + 1, "height": ((bits >> 14) & 0x3FFF) + 1, "animated": False}
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", data[26:30])
        return {"mime": "image/webp", "width": width & 0x3FFF, "height": height & 0x3FFF, "animated": False}
    raise Refused(415, "unsupported", "this WebP could not be read")


def decode(raw) -> bytes:
    """An image sent as base64."""
    if not isinstance(raw, str) or len(raw) > (MAX_BYTES * 4) // 3 + 8:
        raise Refused(413 if isinstance(raw, str) else 400, "too_large" if isinstance(raw, str) else "bad_request",
                      f"an emoji's image is at most {MAX_BYTES // 1024} KiB, sent as base64")
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise Refused(400, "bad_request", "the image is not base64") from None


def check_name(name) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Refused(400, "bad_name", "an emoji's name is 1 to 32 of a-z, 0-9, _ and -, lowercase")
    return name


def _line(raw, most: int, what: str, needed: bool = False) -> str | None:
    if raw is None or raw == "":
        if needed:
            raise Refused(400, "bad_request", f"{what} is needed")
        return None
    if not isinstance(raw, str) or len(raw) > most or re.search(r"[\x00-\x1f\x7f]", raw):
        raise Refused(400, "bad_request", f"{what}: one line of at most {most} characters")
    return raw.strip()


# ---------------------------------------------------------------- the rows

def _as_tenant(conn, tenant_id: str) -> None:
    """sessions.as_tenant: the request role and the one tenant whose rows it may see."""
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


def _pack(conn, tenant_id: str, name: str):
    return conn.execute("SELECT id, name, display_name, attribution, licence, source FROM emoji_pack WHERE tenant_id = %s AND name = %s "
                        "AND removed_at IS NULL", (tenant_id, name)).fetchone()


def _ensure_company_pack(conn, tenant, by: dict, now: datetime) -> int:
    row = _pack(conn, tenant.id, COMPANY_PACK)
    if row is not None:
        return row[0]
    from psycopg.types.json import Jsonb

    return conn.execute("INSERT INTO emoji_pack (tenant_id, name, display_name, source, added_by, added_at) VALUES (%s, %s, %s, 'company', %s, %s) "
                        "RETURNING id", (tenant.id, COMPANY_PACK, tenant.name or "The company's own", Jsonb(by), now)).fetchone()[0]


def _live_count(conn, tenant_id: str) -> int:
    return conn.execute("SELECT count(*) FROM emoji WHERE tenant_id = %s AND removed_at IS NULL", (tenant_id,)).fetchone()[0]


def _insert(conn, tenant, pack_id: int, name: str, data: bytes, info: dict, by: dict, now: datetime, limit: int) -> None:
    if conn.execute("SELECT 1 FROM emoji WHERE tenant_id = %s AND name = %s AND removed_at IS NULL", (tenant.id, name)).fetchone():
        raise Refused(409, "name_taken", f":{name}: is taken in this company")
    if _live_count(conn, tenant.id) >= limit:
        raise Refused(409, "too_many", f"this company keeps at most {limit} emoji: remove one first")
    from psycopg.types.json import Jsonb

    conn.execute("INSERT INTO emoji (tenant_id, name, pack_id, mime, animated, side, image, sha256, added_by, added_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant.id, name, pack_id, info["mime"], info["animated"], info["width"], bytes(data), hashlib.sha256(data).hexdigest(), Jsonb(by), now))


def add(store, tenant, by: dict, name: str, data: bytes, now: datetime, limit: int) -> dict:
    """One of the company's own emoji (the `company` pack)."""
    name, info = check_name(name), inspect(data)
    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
        _insert(conn, tenant, _ensure_company_pack(conn, tenant, by, now), name, data, info, by, now, limit)
        store_event(store, conn, tenant, now, {"name": name, "action": "added", "pack": COMPANY_PACK}, by)
    return {"status": "added", "name": name, "animated": info["animated"], "side": info["width"]}


def remove(store, tenant, by: dict, role: str, name: str, now: datetime) -> dict:
    """Taken out of the picker: the one who added it, or an owner. Its row
    stays, so old reactions and words show its name."""
    name = check_name(name)
    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        row = conn.execute("SELECT id, added_by FROM emoji WHERE tenant_id = %s AND name = %s AND removed_at IS NULL FOR UPDATE",
                           (tenant.id, name)).fetchone()
        if row is None:
            raise Refused(404, "not_found", f"no :{name}: in this company")
        if role != "owner" and (row[1] or {}).get("id") != by.get("id"):
            raise Refused(403, "forbidden", "only the one who added it, or an owner, removes it")
        from psycopg.types.json import Jsonb

        conn.execute("UPDATE emoji SET removed_at = %s, removed_by = %s WHERE tenant_id = %s AND id = %s", (now, Jsonb(by), tenant.id, row[0]))
        store_event(store, conn, tenant, now, {"name": name, "action": "removed"}, by)
    return {"status": "removed", "name": name}


def install(store, tenant, by: dict, body: dict, now: datetime, limit: int) -> dict:
    """A pack, in MSC2545's shape: {pack: {name, display_name, attribution,
    licence, source}, images: {shortcode: {image: base64}}}. Its licence is
    required and kept with it; a pack already there gains the images it
    lacks (a large pack comes in several calls)."""
    if not isinstance(body, dict) or set(body) - {"schema", "pack", "images", "device"}:
        raise Refused(400, "bad_request", "a pack is {pack, images}")
    pack, images = body.get("pack"), body.get("images")
    if not isinstance(pack, dict) or set(pack) - {"name", "display_name", "attribution", "licence", "source"}:
        raise Refused(400, "bad_request", "pack: name, display_name, attribution, licence, source")
    name = pack.get("name")
    if not isinstance(name, str) or not PACK_RE.fullmatch(name) or name == COMPANY_PACK:
        raise Refused(400, "bad_name", "a pack's name is 1 to 40 of a-z, 0-9 and -, and not `company`")
    source = pack.get("source", "import")
    if source not in ("bundled", "download", "import"):
        raise Refused(400, "bad_request", "a pack's source is bundled, download or import")
    licence = _line(pack.get("licence"), 200, "the pack's licence", needed=True)
    attribution = _line(pack.get("attribution"), 1000, "the pack's attribution")
    display = _line(pack.get("display_name"), 80, "the pack's name to show") or name
    if not isinstance(images, dict) or not 1 <= len(images) <= MAX_PACK_IMAGES:
        raise Refused(400, "bad_request", f"images: 1 to {MAX_PACK_IMAGES} by shortcode a call")
    checked = []
    for shortcode, entry in images.items():
        check_name(shortcode)
        if not isinstance(entry, dict) or set(entry) - {"image", "body"}:
            raise Refused(400, "bad_request", f"images.{shortcode}: {{image}}")
        data = decode(entry.get("image"))
        checked.append((shortcode, data, inspect(data)))
    from psycopg.types.json import Jsonb

    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR UPDATE", (tenant.id,))
        row = _pack(conn, tenant.id, name)
        if row is None:
            pack_id = conn.execute("INSERT INTO emoji_pack (tenant_id, name, display_name, attribution, licence, source, added_by, added_at) "
                                   "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                                   (tenant.id, name, display, attribution, licence, source, Jsonb(by), now)).fetchone()[0]
        else:
            pack_id = row[0]
        added, skipped = [], []
        for shortcode, data, info in checked:
            if conn.execute("SELECT 1 FROM emoji WHERE tenant_id = %s AND name = %s AND removed_at IS NULL", (tenant.id, shortcode)).fetchone():
                skipped.append(shortcode)
                continue
            _insert(conn, tenant, pack_id, shortcode, data, info, by, now, limit)
            added.append(shortcode)
        if added:
            store_event(store, conn, tenant, now, {"name": None, "action": "installed", "pack": name, "count": len(added)}, by)
    return {"status": "installed", "pack": name, "added": added, "skipped": skipped}


def store_event(store, conn, tenant, now: datetime, payload: dict, by: dict) -> None:
    """`emoji.changed` (never an image) in the company's emoji session, so
    pickers reread."""
    session_id = store.ensure_session(conn, tenant, ANCHOR, "emoji", "Emoji", "emoji", now)
    seq = store._next_seq(conn, tenant, session_id)
    key = f"emoji/{payload.get('action')}/{payload.get('pack') or ''}/{payload.get('name') or ''}/{seq}"
    store._store_event(conn, tenant, session_id, seq, "emoji.changed", key[:200], payload, now, actor={"kind": by["kind"], "id": by["id"][:80]})


def picker(store, tenant, author_name) -> dict:
    """Every live pack with its emoji, its licence and attribution: what the
    picker shows. Names in words for who added each."""
    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        packs = conn.execute("SELECT id, name, display_name, attribution, licence, source FROM emoji_pack WHERE tenant_id = %s AND removed_at IS NULL "
                             "ORDER BY (name = 'company') DESC, name", (tenant.id,)).fetchall()
        rows = conn.execute("SELECT pack_id, name, animated, side, mime, added_by, added_at FROM emoji WHERE tenant_id = %s AND removed_at IS NULL "
                            "ORDER BY name", (tenant.id,)).fetchall()
    by_pack = {}
    for pack_id, name, animated, side, mime, added_by, added_at in rows:
        by_pack.setdefault(pack_id, []).append({"name": name, "animated": animated, "side": side, "mime": mime,
                                                "image": f"/v1/t/{tenant.slug}/emoji/{name}/image", "added_by": author_name(added_by or {}),
                                                "at": added_at.isoformat().replace("+00:00", "Z")})
    out = [{"name": p[1], "display_name": p[2], "attribution": p[3], "licence": p[4], "source": p[5], "emoji": by_pack.get(p[0], [])}
           for p in packs if by_pack.get(p[0]) or p[1] == COMPANY_PACK]
    return {"schema": 1, "packs": out, "count": len(rows)}


def image(store, tenant, name: str) -> tuple | None:
    """(mime, bytes, sha256) of a live emoji, or None."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return None
    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        row = conn.execute("SELECT mime, image, sha256 FROM emoji WHERE tenant_id = %s AND name = %s AND removed_at IS NULL", (tenant.id, name)).fetchone()
    return (row[0], bytes(row[1]), row[2]) if row else None


def export(store, tenant, pack_name: str) -> dict | None:
    """A pack as Matrix's `m.image_pack` content would carry it: the images
    by shortcode (each with where the store serves it, for the messenger to
    upload as its own media), and the pack with its attribution and licence."""
    with store.pool.connection() as conn, conn.transaction():
        _as_tenant(conn, tenant.id)
        pack = _pack(conn, tenant.id, pack_name)
        if pack is None:
            return None
        rows = conn.execute("SELECT name, mime, side FROM emoji WHERE tenant_id = %s AND pack_id = %s AND removed_at IS NULL ORDER BY name",
                            (tenant.id, pack[0])).fetchall()
    return {"images": {n: {"body": n, "info": {"mimetype": m, "w": s, "h": s}, "usage": ["emoticon"], "store_image": f"/v1/t/{tenant.slug}/emoji/{n}/image"}
                       for n, m, s in rows},
            "pack": {"display_name": pack[2], "usage": ["emoticon"], "attribution": pack[3], "licence": pack[4]}}


_IN_WORDS = re.compile(r":([a-z0-9][a-z0-9_-]{0,31}):")


def used(conn, tenant, texts: list, marks: list) -> dict:
    """The company's emoji the given words (`:name:`) and reactions
    (`mark:name`) use: each {image, animated} while it is live, or
    {removed: true}, so a removed one shows its name."""
    names = {m for t in texts if isinstance(t, str) for m in _IN_WORDS.findall(t)} | {m.split(":", 1)[1] for m in marks if m.startswith("mark:")}
    if not names:
        return {}
    rows = conn.execute("SELECT DISTINCT ON (name) name, animated, removed_at IS NULL FROM emoji WHERE tenant_id = %s AND name = ANY(%s) "
                        "ORDER BY name, removed_at IS NULL DESC, added_at DESC", (tenant.id, sorted(names))).fetchall()
    out = {}
    for name, animated, live in rows:
        out[name] = {"image": f"/v1/t/{tenant.slug}/emoji/{name}/image", "animated": animated} if live else {"removed": True}
    return out


def live(conn, tenant_id: str, name: str) -> bool:
    return conn.execute("SELECT 1 FROM emoji WHERE tenant_id = %s AND name = %s AND removed_at IS NULL", (tenant_id, name)).fetchone() is not None
