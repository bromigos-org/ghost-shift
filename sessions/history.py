"""A person's own sessions' full history, the store's side (docs/sessions.md,
"Your own sessions' history"): compressed parts their ghost sends from one
computer and reads back on another, whole: every turn, its tool calls and
its subagents' transcripts.

The parts are objects in a bucket of the store's own (`history` in its
configuration); Postgres holds whose they are and where. One account writes
and reads a session's history: the one that sent its first part. Nobody
else's read finds it, not an owner's, not a service reader's, not a VECTOR
acting for the person.

A session has streams (`main`, and `sub-<id>` for each subagent), each a
row of parts 1, 2, 3…. Only a stream's last part may change (it is still
being written to); the ones before it are settled. A stream that was
rewritten at its source starts again under the next `epoch`, which drops
the parts of the one before.

A part is gzip of JSON Lines. Ghost masks secrets on the computer with the
full set of patterns; the store looks again for the shapes of real
credentials and masks those (`SHAPES`), fast enough for hundreds of
megabytes. It reads nothing else of a part but the label on its first line.

Imported by sessions.py; standard library and psycopg only.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import zlib
from datetime import datetime, timedelta, timezone

import objstore
from agentlib import scrub
from agentlib import sessionids as ids

MAX_PART_BYTES = 8 * 1024 * 1024        # compressed, per part
MAX_RAW_BYTES = 48 * 1024 * 1024        # the same part unpacked
MAX_PARTS = 2000                        # per stream
MAX_STREAMS = 10000                     # per session
DEFAULT_SESSION_BYTES = 1024 ** 3       # compressed, per session
DEFAULT_ACCOUNT_BYTES = 10 * 1024 ** 3  # compressed, per person and company
DEFAULT_DAYS = 90                       # kept this long after its last part (`retention.history_days`)
LIST_LIMIT = 200

STREAM_RE = re.compile(r"main|sub-[A-Za-z0-9][A-Za-z0-9_-]{0,90}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
ENGINES = ("ghost", "claude", "codex")

# Every credential shape of scrub.PATTERNS that is told by the value itself,
# with the words one of which must be there at all: looking for a word is a
# thousand times faster than running the pattern. None of them can match a
# quote or a backslash, so masking one keeps the JSON around it whole (a
# private key block can, so it is refused instead, below).
_WORDS = {"[REDACTED_GITHUB_TOKEN]": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"), "[REDACTED_ANTHROPIC_KEY]": ("sk-ant-",),
          "[REDACTED_API_KEY]": ("sk-",), "[REDACTED_STRIPE_KEY]": ("sk_live_", "sk_test_", "rk_live_", "rk_test_"), "[REDACTED_GOOGLE_KEY]": ("AIza",),
          "[REDACTED_NPM_TOKEN]": ("npm_",), "[REDACTED_AWS_KEY_ID]": ("AKIA", "ASIA"), "[REDACTED_SLACK_TOKEN]": ("xox",), "[REDACTED_JWT]": ("eyJ",)}
SHAPES = tuple((pattern, mask, _WORDS[mask]) for pattern, mask in scrub.PATTERNS if mask in _WORDS)
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\\[nr]|\s)*[A-Za-z0-9+/=]{32}")


class Refused(Exception):
    kept: int | None = None  # the turn the store's own, longer part ends before; for the log

    def __init__(self, status: int, code: str, message: str, **more):
        super().__init__(code)
        self.status, self.code, self.message, self.more = status, code, message, more

    def answer(self) -> tuple:
        return self.status, {"error": {"code": self.code, "message": self.message, **self.more}}


def unpack(body: bytes) -> bytes:
    """A part's bytes unpacked, never past MAX_RAW_BYTES (a small body can
    claim to be a huge one)."""
    reader = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        raw = reader.decompress(body, MAX_RAW_BYTES + 1)
    except zlib.error:
        raise Refused(400, "not_a_part", "a part is gzip of JSON lines") from None
    if len(raw) > MAX_RAW_BYTES:
        raise Refused(413, "part_too_large", "a part unpacks to at most 48 MB")
    if not reader.eof or reader.unused_data or not raw:
        raise Refused(400, "not_a_part", "a part is gzip of JSON lines")
    return raw


def masked(raw: bytes) -> tuple[bytes, int]:
    """(the part with every credential shape masked, how many there were)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(400, "not_a_part", "a part is UTF-8 JSON lines") from None
    if "PRIVATE KEY-----" in text and _KEY_BLOCK.search(text):
        raise Refused(422, "holds_a_private_key", "a part holds a private key: it is not kept")
    found = 0
    for pattern, mask, words in SHAPES:
        if any(word in text for word in words):
            text, n = pattern.subn(mask, text)
            found += n
    return (text.encode("utf-8") if found else raw), found


def label_of(raw: bytes) -> str | None:
    """What the first line calls the session (`{"history": 1, "label": …}`), one plain line."""
    line = raw[:65536].partition(b"\n")[0]
    try:
        head = json.loads(line)
    except (ValueError, RecursionError):
        return None
    label = head.get("label") if isinstance(head, dict) and head.get("history") == 1 else None
    return (" ".join(scrub.clean(label).split())[:160] or None) if isinstance(label, str) else None


def _number(value, low: int, high: int) -> int | None:
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value) and low <= int(value) <= high else None


def check_place(query: dict) -> dict:
    """Where a part goes, from the request's query."""
    out = {"anchor": query.get("anchor"), "stream": query.get("stream"), "sha256": query.get("sha256"), "epoch": _number(query.get("epoch"), 1, 10 ** 6),
           "part": _number(query.get("part"), 1, MAX_PARTS), "first_turn": _number(query.get("first_turn"), 0, 10 ** 9),
           "turns": _number(query.get("turns"), 0, 10 ** 7)}
    anchor = out["anchor"]
    if (None in out.values() or not ids.valid_anchor(anchor) or anchor.partition(":")[0] not in ENGINES or not STREAM_RE.fullmatch(out["stream"])
            or not SHA_RE.fullmatch(out["sha256"])):
        raise Refused(400, "bad_request", "anchor, stream, epoch, part, first_turn, turns and sha256 say where a part goes")
    return out


def told(query: dict, refused: Refused) -> dict:
    """What the log says of a part that was not taken: the kind of session,
    main or a subagent, the part, the turn it ends before and, where the store
    has a longer one, that one's. Never the session, the subagent or a word."""
    try:
        place = check_place(query)
    except Refused:
        return {}
    return {"kind": place["anchor"].partition(":")[0], "stream": place["stream"].partition("-")[0], "epoch": place["epoch"], "part": place["part"],
            "turns": place["first_turn"] + place["turns"], **({"kept_turns": refused.kept} if refused.kept is not None else {})}


class History:
    """The store's histories. `scope(tenant_id)` is a transaction with the
    tenant set: never held while the object storage is asked."""

    def __init__(self, scope, bucket, session_bytes: int = DEFAULT_SESSION_BYTES, account_bytes: int = DEFAULT_ACCOUNT_BYTES, log=lambda **_: None):
        self.scope, self.bucket, self.session_bytes, self.account_bytes, self.log = scope, bucket, session_bytes, account_bytes, log

    @staticmethod
    def _mine(conn, tenant_id: str, session_id: str, sub: str, lock: bool = False):
        """The history's row when it is this account's; None when there is
        none; a 404 when it, or the session it would be of, is another's."""
        row = conn.execute("SELECT sub, bytes FROM own_history WHERE tenant_id = %s AND session_id = %s" + (" FOR UPDATE" if lock else ""),
                           (tenant_id, session_id)).fetchone()
        opened = conn.execute("SELECT opened_by FROM session WHERE tenant_id = %s AND id = %s", (tenant_id, session_id)).fetchone()
        if (row is not None and row[0] != sub) or (opened is not None and opened[0] is not None and opened[0] != sub):
            raise Refused(404, "not_found", "no such session of yours")
        return row

    def _room(self, conn, tenant_id: str, session_id: str, sub: str, place: dict, size: int):
        """Whether the part fits where it says: None when the very same part
        is there, else the rows it takes the place of."""
        row = self._mine(conn, tenant_id, session_id, sub, lock=True)
        there = conn.execute("SELECT epoch, part, sha256, object, bytes, first_turn + turns FROM own_history_part "
                             "WHERE tenant_id = %s AND session_id = %s AND stream = %s ORDER BY part", (tenant_id, session_id, place["stream"])).fetchall()
        epoch = there[0][0] if there else 0
        if place["epoch"] < epoch:
            raise Refused(409, "older_epoch", "this stream was started again since", epoch=epoch, next=len(there) + 1)
        if place["epoch"] > epoch:
            if place["part"] != 1:
                raise Refused(409, "part_missing", "a stream starts with part 1", epoch=epoch, next=1)
            gone = there
        else:
            if place["part"] > len(there) + 1:
                raise Refused(409, "part_missing", "the part before this one is not here", epoch=epoch, next=len(there) + 1)
            at = there[place["part"] - 1] if place["part"] <= len(there) else None
            if at is not None and at[2] == place["sha256"]:
                return None
            if at is not None and place["part"] != len(there):
                raise Refused(409, "part_settled", "only a stream's last part changes", epoch=epoch, next=len(there) + 1)
            if at is not None and place["first_turn"] + place["turns"] < at[5]:
                behind = Refused(409, "part_behind", "a longer version of this part is here", epoch=epoch, next=len(there) + 1)
                behind.kept = at[5]
                raise behind
            gone = [at] if at is not None else []
        freed = sum(entry[4] for entry in gone)
        if not there and conn.execute("SELECT count(DISTINCT stream) FROM own_history_part WHERE tenant_id = %s AND session_id = %s",
                                      (tenant_id, session_id)).fetchone()[0] >= MAX_STREAMS:
            raise Refused(409, "history_full", "a session keeps at most 10,000 streams")
        if (row[1] if row else 0) - freed + size > self.session_bytes:
            raise Refused(409, "history_full", "this session's history reached the most the store keeps of one")
        total = conn.execute("SELECT coalesce(sum(bytes), 0) FROM own_history WHERE tenant_id = %s AND sub = %s", (tenant_id, sub)).fetchone()[0]
        if total - freed + size > self.account_bytes:
            raise Refused(409, "history_full", "your histories reached the most the store keeps for one person")
        return gone

    def put(self, tenant_id: str, sub: str, query: dict, body: bytes) -> tuple:
        """One part: checked, masked, kept as an object, then written down."""
        place = check_place(query)
        if hashlib.sha256(body).hexdigest() != place["sha256"]:
            raise Refused(400, "sha256_differs", "the part did not arrive whole: send it again")
        session_id = ids.session_id(tenant_id, place["anchor"])
        here = {"schema": 1, "session_id": session_id, "stream": place["stream"], "epoch": place["epoch"], "part": place["part"]}
        with self.scope(tenant_id) as conn:
            if self._room(conn, tenant_id, session_id, sub, place, len(body)) is None:
                return 200, {**here, "status": "present"}
        raw = unpack(body)
        clean, found = masked(raw)
        kept = gzip.compress(clean, 6, mtime=0) if found else body
        name = f"{tenant_id}/{session_id}/{place['stream']}/{place['epoch']}-{place['part']}-{place['sha256'][:24]}.jsonl.gz"
        try:
            self.bucket.put(name, kept, "application/gzip")
        except objstore.StorageError as failure:
            self.log(event="own_history", result="unavailable", reason=str(failure)[:40])
            raise Refused(503, "unavailable", "the history's storage did not answer; send the part again") from None
        label = label_of(clean) if place["stream"] == "main" and place["part"] == 1 else None
        now = datetime.now(timezone.utc)
        with self.scope(tenant_id) as conn:
            conn.execute("INSERT INTO own_history (tenant_id, session_id, sub, anchor) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                         (tenant_id, session_id, sub, place["anchor"]))
            gone = self._room(conn, tenant_id, session_id, sub, place, len(kept))
            if gone is None:
                return 200, {**here, "status": "present"}
            for entry in gone:
                conn.execute("DELETE FROM own_history_part WHERE tenant_id = %s AND session_id = %s AND stream = %s AND part = %s",
                             (tenant_id, session_id, place["stream"], entry[1]))
            conn.execute("INSERT INTO own_history_part (tenant_id, session_id, stream, epoch, part, sha256, kept_sha, object, bytes, raw_bytes, first_turn, turns, at) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant_id, session_id, place["stream"], place["epoch"], place["part"], place["sha256"],
                          hashlib.sha256(kept).hexdigest() if found else place["sha256"], name, len(kept), len(clean),
                          place["first_turn"], place["turns"], now))
            conn.execute("UPDATE own_history h SET updated_at = %s, label = coalesce(%s, h.label), "
                         "bytes = h.bytes + %s, turns = CASE WHEN %s THEN %s ELSE h.turns END WHERE h.tenant_id = %s AND h.session_id = %s",
                         (now, label, len(kept) - sum(entry[4] for entry in gone), place["stream"] == "main", place["first_turn"] + place["turns"],
                          tenant_id, session_id))
        self._drop([entry[3] for entry in gone if entry[3] != name])
        return 200, {**here, "status": "kept", "bytes": len(kept), "masked": found}

    def _drop(self, names: list) -> int:
        """Objects no row names any more; one the storage would not delete is
        only wasted room, so it is logged and passed over."""
        failed = 0
        for name in names:
            try:
                self.bucket.delete(name)
            except objstore.StorageError:
                failed += 1
        if failed:
            self.log(event="own_history", result="objects_left", objects=failed)
        return failed

    def mine(self, tenant_id: str, sub: str) -> dict:
        """The account's histories, newest first."""
        with self.scope(tenant_id) as conn:
            rows = conn.execute(
                "SELECT h.session_id, h.anchor, h.label, h.turns, h.bytes, h.updated_at, s.short_id, "
                "(SELECT count(DISTINCT p.stream) FROM own_history_part p WHERE p.tenant_id = h.tenant_id AND p.session_id = h.session_id AND p.stream <> 'main') "
                "FROM own_history h LEFT JOIN session s ON s.tenant_id = h.tenant_id AND s.id = h.session_id "
                "WHERE h.tenant_id = %s AND h.sub = %s ORDER BY h.updated_at DESC LIMIT %s", (tenant_id, sub, LIST_LIMIT)).fetchall()
        return {"schema": 1, "histories": [
            {"session_id": r[0], "short_id": f"GS-{r[6]}" if r[6] is not None else None, "engine": r[1].partition(":")[0], "anchor": r[1], "label": r[2],
             "turns": r[3], "bytes": r[4], "updated_at": r[5].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "subagents": r[7]} for r in rows]}

    def manifest(self, tenant_id: str, sub: str, session_id: str) -> dict:
        """Every part there is, by stream. `sha256` is of the part as it was
        sent, so a computer that still has it knows it is here; `kept_sha256`
        of what is served, where the store masked something in it."""
        with self.scope(tenant_id) as conn:
            if self._mine(conn, tenant_id, session_id, sub) is None:
                raise Refused(404, "not_found", "no such session of yours")
            head = conn.execute("SELECT anchor, label, turns, bytes FROM own_history WHERE tenant_id = %s AND session_id = %s",
                                (tenant_id, session_id)).fetchone()
            rows = conn.execute("SELECT stream, epoch, part, sha256, kept_sha, bytes, raw_bytes, first_turn, turns FROM own_history_part "
                                "WHERE tenant_id = %s AND session_id = %s ORDER BY stream, part", (tenant_id, session_id)).fetchall()
        streams: dict = {}
        for stream, epoch, part, sha, kept, size, raw, first, turns in rows:
            streams.setdefault(stream, {"epoch": epoch, "parts": []})["parts"].append(
                {"part": part, "sha256": sha, **({"kept_sha256": kept} if kept != sha else {}), "bytes": size, "raw_bytes": raw, "first_turn": first, "turns": turns})
        return {"schema": 1, "session_id": session_id, "anchor": head[0], "label": head[1], "turns": head[2], "bytes": head[3], "streams": streams}

    def open(self, tenant_id: str, sub: str, session_id: str, stream: str, part: int):
        """(connection, response) of one part's object."""
        with self.scope(tenant_id) as conn:
            if self._mine(conn, tenant_id, session_id, sub) is None:
                raise Refused(404, "not_found", "no such session of yours")
            row = conn.execute("SELECT object FROM own_history_part WHERE tenant_id = %s AND session_id = %s AND stream = %s AND part = %s",
                               (tenant_id, session_id, stream, part)).fetchone()
        if row is None:
            raise Refused(404, "not_found", "no such part")
        try:
            connection, response = self.bucket.get(row[0])
        except objstore.StorageError as failure:
            self.log(event="own_history", result="unavailable", reason=str(failure)[:40])
            raise Refused(503, "unavailable", "the history's storage did not answer; ask again") from None
        if response.status != 200:
            connection.close()
            self.log(event="own_history", result="unavailable", reason=f"storage_{response.status}")
            raise Refused(503, "unavailable", "the history's storage did not answer; ask again")
        return connection, response

    def forget(self, tenant_id: str, sub: str, session_id: str) -> tuple:
        """The person takes a session's history off the store."""
        with self.scope(tenant_id) as conn:
            if self._mine(conn, tenant_id, session_id, sub, lock=True) is None:
                raise Refused(404, "not_found", "no such session of yours")
            names = self._delete(conn, tenant_id, session_id)
        self._drop(names)
        return 200, {"schema": 1, "session_id": session_id, "status": "forgotten", "parts": len(names)}

    @staticmethod
    def _delete(conn, tenant_id: str, session_id: str) -> list:
        names = [row[0] for row in conn.execute("DELETE FROM own_history_part WHERE tenant_id = %s AND session_id = %s RETURNING object",
                                                (tenant_id, session_id)).fetchall()]
        conn.execute("DELETE FROM own_history WHERE tenant_id = %s AND session_id = %s", (tenant_id, session_id))
        return names

    def expire(self, tenant_id: str, now: datetime, days: int, limit: int = 5) -> int:
        """Histories with no new part in `days`, a few at a time."""
        names, gone = [], 0
        with self.scope(tenant_id) as conn:
            rows = conn.execute("SELECT session_id FROM own_history WHERE tenant_id = %s AND updated_at < %s ORDER BY updated_at LIMIT %s FOR UPDATE",
                                (tenant_id, now - timedelta(days=days), limit)).fetchall()
            for (session_id,) in rows:
                names += self._delete(conn, tenant_id, session_id)
                gone += 1
        self._drop(names)
        return gone
