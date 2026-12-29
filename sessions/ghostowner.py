"""The owner's own ghost asks for a builder (docs/sessions.md, "From the owner's ghost").

The owner decided on 21 December 2026 that the ghost he is signed in to on his own computer coordinates as he
does. `ghost login` makes that computer a key and registers its public half for the signed-in account (an
owner, in person: `POST /v1/t/{t}/own/ghost-owner-keys`). ghost's own code, never the model, signs each of its
Lead's builder calls with it. VECTOR's seat (bromigOS `bromigos mcp`) carries the signature as the header

    Ghost-Owner: <base64url(payload)>.<base64url(signature)>

and the store takes the call as the owner's ask (`by` and `via`: `ghost-owner`). The signature is Ed25519 over
DOMAIN followed by the payload's bytes exactly as sent, so there is no canonical form to agree on. The payload
is one JSON object with exactly these fields:

    v: 1, sub, company, op, key, machine, session, turn, iat, exp, jti
    and, as the ask has them: card, kind, builder, pr
    and, on a start alone: on, when the Lead worked on a message that wasn't the owner's (below)

`machine` is the registered key (`ed25519:<base64>`); `key` is the ask's own key; `session` and `turn` are the
ghost session and the message the call came in; `iat` and `exp` are Unix seconds, at most MAX_LIFE apart; `jti`
is used once. The ask's words (`text`, `why`) are not signed: the owner chose that his ghost speaks for him. Nor is
the head a `queue_pr` may name (`sha`): it only narrows what may merge.

What this trusts, and why it is the owner's choice: whatever can drive the owner's ghost session, or run as his
user on that computer (where the key is), can start builders in his name. He chose that so his ghost
coordinates as his Claude Code coordinator does today. What still holds: only his account's registered keys,
each call once and for two minutes, at most `builders.ghost_starts_per_hour` starts an hour, the store's own
checks (a founders' card, reserved matters, one builder a card, the caps), and builders never merge.

**The Lead's own start** (the owner, 27 December 2026: "Yes, ghosts can do whatever they need to do."). The Lead may start a
builder by its own judgement, also while it works on a message of another program, of VECTOR or of a ghost. Then `on`
says whose: `<session|vector|ghost|script>:<name>`, set by ghost's code. The record says who decided (`by_words`): "the
Lead", or "the Lead, on a message of VECTOR", never the owner. The message itself brings nothing: an ask has room for a
card, a kind and the Lead's own brief, never for a command, a right or a folder. And what stays the owner's
(OWN_RESERVED, wider than for an ask on their own word) is never started this way.

Three more acts, off unless the company turns them on (docs/sessions.md, "The owner's ghost acts as them"), are at the
end of this file: they are signed under a domain of their own, so neither signature ever passes for the other.

Standard library, `cryptography` and builders.py beside it; the store hands in a connection inside a transaction.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

import builders as builders_mod

DOMAIN = b"bromigos.ghost-owner:v1\n"
VIA = "ghost-owner"
KEY_RE = re.compile(r"ed25519:[A-Za-z0-9+/]{43}=")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}")
JTI_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
REF_RE = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
SUB_RE = re.compile(r"[!-~]{1,128}")                  # an account id, as the store's own _SUB_RE
WORD_RE = re.compile(r"[\x21-\x7e]{1,255}")              # printable ASCII: the ask's own key, card, builder and pr
B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")
MAX_HEADER = 4096
MAX_TIME = 10 ** 10                 # Unix seconds past any real call (year 2286): larger is no call of ours
MAX_LIFE = 120                      # seconds a signed call lives, from iat to exp
SKEW = timedelta(seconds=60)        # how far the computer's clock may be from the store's
KEPT = timedelta(hours=1)           # a use is kept this long (past any exp), then deleted
MAX_KEYS = 16                       # live keys an account has in a company
PER_HOUR = 20                       # `builders.ghost_starts_per_hour` when it is left out
PER_HOUR_MAX = 500
FIELDS = {"v", "sub", "company", "op", "key", "machine", "session", "turn", "iat", "exp", "jti"}
ASK_FIELDS = ("card", "kind", "builder", "pr")
ON = "on"
ON_RE = re.compile(r"(session|vector|ghost|script):([^\W_][\w .\u00b7-]{0,39})")
# Beyond the words no builder is started on (builders.RESERVED_WORDS): sign-ins, who may approve, the owner's private space
# and deleting their data. Read in the card's title and description and the Lead's brief, only for a start on somebody else's message:
# on the owner's own word the narrower list holds, since the engine's cards name sign-ins and approvals as plain work.
OWN_RESERVED = (
    re.compile(r"(?i)\b(?:owners?|founders?|their|his|her)(?:['\u2019]s?)?\s+(?:own\s+)?(?:\w+\s+)?(?:sign[ -]?ins?|log[ -]?ins?|passwords?|passkeys?|credentials?|accounts?|2fa)\b"
               r"|\b(?:sign|log)(?:s|ged|ging|ing)?[ -]?in\s+as\b|\b(?:reset|chang\w*|new)\b.{0,20}\b(?:passwords?|passkeys?|2fa)\b"),
    re.compile(r"(?i)\bwho\s+(?:may|can|must)\s+(?:approve|merge|review)\b|\b(?:approval|approver|merge|review(?:er)?)\s+(?:rules?|rights?|polic(?:y|ies))\b"
               r"|\bbranch protections?\b|\bcodeowners\b|\b(?:bypass|skip|waive|disable|turn(?:ing)? off)\w*\b.{0,30}\b(?:reviews?|approvals?|merge queue|checks?)\b"),
    re.compile(r"(?i)\b(?:private|personal)\s+(?:space|mail|e-?mails?|messages?|chats?|calendar|notes|files|photos|documents?)\b"),
    re.compile(r"(?i)\b(?:delet|eras|wip|purg|destroy|drop)\w*\b.{0,40}\b(?:data|databases?|backups?|histor(?:y|ies)|mail|messages?|photos|documents?|recordings?|volumes?|buckets?)\b"),
)


def refused(code: str, message: str, say: str, status: int = 403) -> tuple:
    return status, {"error": {"code": code, "message": message}, "say": say}


BAD_PROOF = refused("ghost_owner_bad", "the Ghost-Owner header is not one signed call of this shape",
                    "Not done: ghost's signature on this call isn't one the store reads. Update ghost, or ask for it yourself, signed in.", 400)
NOT_SEAT = refused("ghost_owner_not_seat", "only VECTOR's seat carries a Ghost-Owner signature",
                   "Not done: only VECTOR's builder tools carry ghost's signature.")
NO_KEY = refused("ghost_owner_no_key", "no live ghost key of the builders' owner signed this",
                 "Not done: this computer's ghost isn't registered for you here, or its key was removed. Run `ghost login` on it again.")
BAD_SIGNATURE = refused("ghost_owner_signature", "the signature does not verify",
                        "Not done: ghost's signature on this call doesn't verify.")
NOT_THIS_ASK = refused("ghost_owner_mismatch", "the signed call is not this ask (company, op, key, card, kind, builder or pr)",
                       "Not done: what ghost signed isn't what was asked.")
EXPIRED = refused("ghost_owner_expired", "the signed call is out of its time (two minutes at most)",
                  "Not done: ghost's signature on this call ran out of time. Ask again.")
USED = refused("ghost_owner_used", "that signed call was used already", "Not done: that signed call was used already. Ask again.", 409)
NOT_ON_A_MESSAGE = refused("ghost_owner_own_start", "`on` goes with a start alone",
                           "Not done: on somebody else's message the Lead may start a builder, and nothing else.")
OWN_KINDS = ("money", "arming", "legal", "secrets", "sending as a person", "sign-ins", "who may approve", "their private space", "deleting data")


def own_matter_refusal(where: str, kind: str, words: str) -> tuple:
    return refused("reserved", f"{where} speaks of a matter of the owner's own ({kind})",
                   f"No builder: {where} speaks of {kind} (\u201c{words}\u201d). That is the owner's own matter, so the Lead doesn't start it by itself on "
                   "somebody else's message. The owner can ask for it.")


# Never an answer to anybody: the store reads the ticket's description first (sessions.py `builder_ask`), then takes the ask again.
READ_FIRST = (0, {"status": "read_the_ticket_first"})
CONFLICT = refused("ghost_owner_conflict", "Session-Asked-By names another person than ghost's signature",
                   "Not done: this call names two different people as the one who asked.", 400)
OFF = refused("ghost_owner_off", "this company takes no builder asks from the owner's ghost (builders.ghost_starts_per_hour: 0)",
              "Not done: this company has turned off builder asks from your ghost. Ask for it yourself, signed in.")


RESERVED = (403, {"error": {"code": "reserved", "message": "the words are in the founders' words"},
                  "say": "Not sent: what the builder would be told is a reserved matter (money, arming, funds, legal terms, secrets or sending as a person)."})


def too_many(cap: int) -> tuple:
    return 429, {"error": {"code": "too_many", "message": f"{cap} builders were started from the owner's ghost in the last hour"},
                 "say": f"Not now: your ghost started {cap} builders in the last hour (builders.ghost_starts_per_hour). The next one waits."}


def canonical_key(key) -> bool:
    """Whether `key` is one Ed25519 public key in its one standard spelling: 32 bytes, base64 with its padding,
    exactly as encoding them again gives (so one key never has two names)."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        return False
    try:
        raw = base64.b64decode(key[8:], validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(raw) == 32 and base64.b64encode(raw).decode("ascii") == key[8:]


def _b64url(text: str) -> bytes | None:
    if not B64URL_RE.fullmatch(text):
        return None
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None


def parse(header, optional: tuple = (*ASK_FIELDS, ON), needed: tuple = ()) -> dict | None:
    """The header as {payload (dict), signed (bytes), sig (bytes)}, or None for any other shape. `optional` and `needed`:
    the fields beside FIELDS that a builder ask may have, or that an act must have."""
    if not isinstance(header, str) or not 0 < len(header) <= MAX_HEADER or header.count(".") != 1:
        return None
    body, sig_text = header.split(".")
    signed, sig = _b64url(body), _b64url(sig_text)
    if signed is None or sig is None or len(sig) != 64:
        return None
    try:
        payload = json.loads(signed.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    more = (*optional, *needed)
    if not isinstance(payload, dict) or not FIELDS | set(needed) <= set(payload) or set(payload) - FIELDS - set(more):
        return None
    if payload["v"] != 1 or isinstance(payload["v"], bool):
        return None
    for name in ("iat", "exp"):
        if not isinstance(payload[name], int) or isinstance(payload[name], bool) or not 0 < payload[name] < MAX_TIME:
            return None
    strings = ("sub", "company", "op", "key", "machine", "session", "turn", "jti", *[f for f in more if f in payload])
    if not all(isinstance(payload[name], str) for name in strings):
        return None
    if any(not WORD_RE.fullmatch(payload[name]) for name in ("company", "op", "key", *[f for f in more if f in payload and f != ON])):
        return None
    if ON in payload and not ON_RE.fullmatch(payload[ON]):
        return None
    if (not SUB_RE.fullmatch(payload["sub"]) or not canonical_key(payload["machine"]) or not JTI_RE.fullmatch(payload["jti"])
            or not REF_RE.fullmatch(payload["session"]) or not REF_RE.fullmatch(payload["turn"])
            or not 0 < payload["exp"] - payload["iat"] <= MAX_LIFE):
        return None
    return {"payload": payload, "signed": signed, "sig": sig}


def verifies(machine: str, signed: bytes, sig: bytes, domain: bytes = DOMAIN) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(machine[8:], validate=True)).verify(sig, domain + signed)
        return True
    except (InvalidSignature, ValueError, binascii.Error):
        return False


def matches(payload: dict, company: str, asked: dict) -> bool:
    """Whether the signed call is this ask: its company, op, key, and each of card, kind, builder and pr exactly as
    the ask has them (none more, none fewer)."""
    if payload["company"] != company or payload["op"] != asked["op"] or payload["key"] != asked["key"]:
        return False
    return all(payload.get(name) == asked.get(name) for name in ASK_FIELDS)


def in_time(payload: dict, now: datetime) -> bool:
    issued = datetime.fromtimestamp(payload["iat"], timezone.utc)
    expires = datetime.fromtimestamp(payload["exp"], timezone.utc)
    return issued - SKEW <= now <= expires + SKEW


def check(conn, tenant_id: str, company: str, proof: dict, asked: dict, owner: str) -> tuple | None:
    """None when the signed call is the owner's ask; else its refusal. The key is the owner's, live in this company,
    and its row stays locked to the end of the transaction, so a removal waits for this ask or comes first. The time
    is read once every lock is held, so an ask that waited is judged by when it is taken."""
    payload = proof["payload"]
    if payload["sub"] != owner:
        return NO_KEY
    row = conn.execute("SELECT sub, generation FROM ghost_owner_key WHERE tenant_id = %s AND key = %s AND removed_at IS NULL FOR UPDATE",
                       (tenant_id, payload["machine"])).fetchone()
    if row is None or row[0] != owner:
        return NO_KEY
    proof["generation"] = row[1]
    if not verifies(payload["machine"], proof["signed"], proof["sig"]):
        return BAD_SIGNATURE
    if not matches(payload, company, asked):
        return NOT_THIS_ASK
    if not in_time(payload, datetime.now(timezone.utc)):
        return EXPIRED
    if ON in payload and asked["op"] != "start":
        return NOT_ON_A_MESSAGE
    if asked["op"] == "steer" and builders_mod.reserved_words(asked.get("text") or ""):
        return RESERVED
    return None


def used(conn, tenant_id: str, jti: str):
    """(ask_id, op) the call made, or None."""
    return conn.execute("SELECT ask_id, op FROM ghost_owner_use WHERE tenant_id = %s AND jti = %s", (tenant_id, jti)).fetchone()


def use(conn, tenant_id: str, proof: dict, ask_id: str, op: str, now: datetime) -> None:
    payload = proof["payload"]
    conn.execute("DELETE FROM ghost_owner_use WHERE tenant_id = %s AND used_at < %s", (tenant_id, now - KEPT))
    conn.execute("INSERT INTO ghost_owner_use (tenant_id, jti, used_at, ask_id, op) VALUES (%s, %s, %s, %s, %s)",
                 (tenant_id, payload["jti"], now, ask_id, op))
    conn.execute("UPDATE ghost_owner_key SET used_at = %s WHERE tenant_id = %s AND key = %s", (now, tenant_id, payload["machine"]))


GONE_LINE = "Refused at the host's take: the ghost's computer key was removed, or this company turned off asks from the owner's ghost."


def still_live(conn, tenant_id: str, ask_id: str, sub: str | None, per_hour: int) -> bool:
    """At the host's take: whether a ghost ask's computer key is still the asker's and live, and the path still on. The
    key's row is share-locked to the end of the take, so a removal comes wholly before it or wholly after; and it must be
    the registration the ask was made under (its `generation`), so removing a key and registering it again drops what
    was queued."""
    if per_hour == 0 or not sub:
        return False
    return conn.execute("SELECT 1 FROM builder_ask a JOIN ghost_owner_key k ON k.tenant_id = a.tenant_id AND k.key = a.evidence->>'machine' "
                        "WHERE a.tenant_id = %s AND a.id = %s AND k.sub = %s AND k.removed_at IS NULL AND k.generation = a.evidence->>'generation' "
                        "FOR SHARE OF k",
                        (tenant_id, ask_id, sub)).fetchone() is not None


def starts_last_hour(conn, tenant_id: str, now: datetime) -> int:
    return conn.execute("SELECT count(*) FROM builder WHERE tenant_id = %s AND by = %s AND asked_at >= %s",
                        (tenant_id, VIA, now - timedelta(hours=1))).fetchone()[0]


def evidence(proof: dict) -> dict:
    """What the ask keeps of the signed call: where it came from, never the signature."""
    payload = proof["payload"]
    return {"session": payload["session"], "turn": payload["turn"], "machine": payload["machine"], "jti": payload["jti"],
            "generation": proof["generation"], **({ON: payload[ON]} if ON in payload else {})}


def own_matter(proof: dict, *texts) -> tuple | None:
    """What of the owner's own a start speaks of that the Lead decided on somebody else's message: (which kind, the words
    that say so), or None. None for a start on the owner's own word."""
    if ON not in proof["payload"]:
        return None
    joined = "\n".join(t for t in texts if isinstance(t, str))
    for kind, pattern in zip(OWN_KINDS, (*builders_mod.RESERVED_WORDS, *OWN_RESERVED), strict=True):
        found = pattern.search(joined)
        if found:
            return kind, " ".join(found.group(0).split())[:60]
    return None


# ------------------------------------------------- the keys (`own/ghost-owner-keys`)

def check_key(data) -> dict | None:
    """{key, name} to register, or {key, remove: true}; None when it is neither."""
    if not isinstance(data, dict) or not canonical_key(data.get("key")):
        return None
    if set(data) == {"key", "remove"} and data["remove"] is True:
        return {"key": data["key"], "remove": True}
    if set(data) == {"key", "name"} and isinstance(data["name"], str) and NAME_RE.fullmatch(data["name"]):
        return {"key": data["key"], "name": data["name"], "remove": False}
    return None


def live(conn, tenant_id: str, sub: str) -> list:
    rows = conn.execute("SELECT key, name, added_at, used_at FROM ghost_owner_key WHERE tenant_id = %s AND sub = %s AND removed_at IS NULL "
                        "ORDER BY added_at, key", (tenant_id, sub)).fetchall()
    return [{"key": key, "name": name, "added_at": added, "used_at": used_at} for key, name, added, used_at in rows]


def change(conn, tenant_id: str, sub: str, wanted: dict, now: datetime) -> str:
    """Registers or removes one of this account's keys: "registered", "kept", "removed", "absent" or "full". A key
    another account registered (even one it removed since) is "taken": one computer's key is one person's. One change
    of a company's keys at a time, so two accounts registering one key never both pass the check."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"ghost_owner_key:{tenant_id}",))
    held = {row["key"]: row["name"] for row in live(conn, tenant_id, sub)}
    if wanted["remove"]:
        if wanted["key"] not in held:
            return "absent"
        conn.execute("UPDATE ghost_owner_key SET removed_by = %s, removed_at = %s WHERE tenant_id = %s AND key = %s", (sub, now, tenant_id, wanted["key"]))
        return "removed"
    if wanted["key"] in held:
        if held[wanted["key"]] != wanted["name"]:
            conn.execute("UPDATE ghost_owner_key SET name = %s WHERE tenant_id = %s AND key = %s", (wanted["name"], tenant_id, wanted["key"]))
        return "kept"
    other = conn.execute("SELECT sub FROM ghost_owner_key WHERE tenant_id = %s AND key = %s", (tenant_id, wanted["key"])).fetchone()
    if other is not None and other[0] != sub:
        return "taken"
    if len(held) >= MAX_KEYS:
        return "full"
    conn.execute("INSERT INTO ghost_owner_key (tenant_id, key, sub, name, generation, added_at) VALUES (%s, %s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id, key) DO UPDATE SET name = EXCLUDED.name, generation = EXCLUDED.generation, added_at = EXCLUDED.added_at, "
                 "used_at = NULL, removed_by = NULL, removed_at = NULL",
                 (tenant_id, wanted["key"], sub, wanted["name"], secrets.token_urlsafe(16), now))
    return "registered"


# ------------------------------------------------- three more acts (docs/sessions.md, "The owner's ghost acts as them")
#
# Stop, pause or resume a ghost's work; "this first" on a ticket; the person's own words to the lead. The payload has
# FIELDS and exactly ACT_FIELDS: `target` (GS-12, ABC-12, or `lead`), `word` (the order, `this-first` or `say`) and
# `text_sha256`, of the reason or the words exactly as sent. The words are signed here, unlike a builder ask's: ghost
# signs only what the person typed (its own rule, packages/account in the ghost repository), and the store can tell
# that they are the words ghost signed. It can't tell that a person typed them.

ACT_DOMAIN = b"bromigos.ghost-owner-act:v1\n"
ACT_FIELDS = ("target", "word", "text_sha256")
ACT_WORDS = {"order": ("stop", "pause", "resume"), "first": ("this-first",), "say": ("say",)}
ACT_KEY_RE = re.compile(r"[0-9a-f]{32}")
ACT_SESSION_RE = re.compile(r"GS-[1-9][0-9]{0,8}")
LEAD = "lead"
ACTS_PER_HOUR = 30
ACT_KEPT = timedelta(days=90)

# Beside the builders' reserved words: who may sign in, what opens a door, who is what, and what an owner's yes is.
# Wide on purpose: a refusal costs the owner one message sent by themselves.
ACT_RESERVED = (
    re.compile(r"(?i)\b(sign(?:ed|ing)?[ -]?(?:in|on)s?|log(?:ged|ging)?[ -]?ins?|2fa|passkeys?|passwords?|credentials?|secrets?|tokens?|vault|(?:api|private|ssh|signing) ?keys?)\b"),
    re.compile(r"(?i)\b(roles?|permissions?|admins?|access rights?|branch protection)\b|\b(give|grant|let|get)\w*\b.{0,40}\baccess\b"),
    re.compile(r"(?i)\b(add|make|remove|invite|promote|demote)\w*\b.{0,40}\b(owners?|founders?|members?|people|person)\b"),
    re.compile(r"(?i)\b(approv\w*|waiv\w*|bypass\w*|(?:without|skip\w*|no) (?:a |any |the )?(?:reviews?|checks?|tests?))\b"),
)

ACTS_OFF = refused("ghost_acts_off", "this company takes no acts from its people's ghosts beyond builders (ghost_owner_acts)",
                   "Not done as you: this company hasn't turned that on for your ghost.")
ACT_BAD = refused("ghost_owner_bad", "the Ghost-Owner header is not one signed act of this shape, or the request is not one ghost signs",
                  "Not done: ghost's signature on this isn't one the store reads. Update ghost, or do it yourself, signed in.", 400)
ACT_NOT_HERE = refused("ghost_owner_not_here", "no Ghost-Owner signature is taken on this route",
                       "Not done: your ghost can't do that in your name. Do it yourself, signed in.")
ACT_MISMATCH = refused("ghost_owner_mismatch", "the signed act is not this request (company, op, key, target, word or text)",
                       "Not done: what ghost signed isn't what was asked.")
ACT_RESERVED_WORDS = refused("reserved", "the words are about a reserved matter",
                             "Not done as you: it touches a reserved matter (money, legal, secrets, sign-ins, roles or an approval). Do it yourself, signed in.")
ACT_NO_KEY = refused("ghost_owner_no_key", "no live ghost key of this person signed this",
                     "Not done: this computer's ghost isn't registered for you here, or its key was removed. Run `ghost login` on it again.")
ACT_TOO_MANY = refused("too_many", f"{ACTS_PER_HOUR} acts came from this person's ghost in the last hour",
                       f"Not now: your ghost did {ACTS_PER_HOUR} things in your name in the last hour. The next one waits, or do it yourself.", 429)


def act_card_reserved(why: str) -> tuple:
    return refused("reserved", why, f"Not done as you: {why}. Do it yourself, signed in.")


def act_no_card(status: int, code: str) -> tuple:
    """What a ghost names is no open work or ticket of the company: nothing was read of it, so nothing is done with it."""
    if code == "closed":
        return refused(code, "that work or ticket is closed", "Not done: it is closed already.", status)
    return refused(code, "no such work or ticket here", "Not done: that is no work or ticket of this company that your ghost can act on.", status)


def reserved_act(text: str) -> bool:
    return builders_mod.reserved_words(text) or any(pattern.search(text) for pattern in ACT_RESERVED)


def parse_act(header) -> dict | None:
    """One signed act, or None. Its op, its word and its key's shape are checked here."""
    proof = parse(header, (), ACT_FIELDS)
    if proof is None:
        return None
    payload = proof["payload"]
    fits = (payload["word"] in ACT_WORDS.get(payload["op"], ()) and ACT_KEY_RE.fullmatch(payload["key"])
            and re.fullmatch(r"[0-9a-f]{64}", payload["text_sha256"]) and len(payload["target"]) <= 80)
    return proof if fits else None


def act_asked(rest: list, data) -> dict | None:
    """What a request asks for, in the signature's words: {op, key, target, word, text}, or None for a request no
    signature is taken with (another route, or one that says more than ghost signs: links, a goal, a ghost's name)."""
    if not isinstance(data, dict) or not isinstance(data.get("key"), str):
        return None
    if rest == ["direction"]:
        if (data.get("target") != {"kind": "company"} or data.get("to") is not None or data.get("links") or "carry_to" in data or data.get("voice")
                or not isinstance(data.get("text"), str)):
            return None
        return {"op": "say", "key": data["key"], "target": LEAD, "word": "say", "text": data["text"]}
    text = data.get("reason")
    if len(rest) != 3 or rest[2] != "order" + ("s" if rest[0] == "sessions" else "") or rest[0] not in ("sessions", "tickets") \
            or not isinstance(data.get("order"), str) or not isinstance(text or "", str):
        return None
    return {"op": "order" if rest[0] == "sessions" else "first", "key": data["key"], "target": rest[1], "word": data["order"], "text": text or ""}


def check_act(conn, tenant_id: str, company: str, proof: dict, asked: dict) -> tuple:
    """(None, whether this very act was taken before) when the signed act is this request, by a live key of the person it
    names, in time; else (its refusal, False). The key's row stays locked to the end of the transaction, as in `check`."""
    payload = proof["payload"]
    row = conn.execute("SELECT sub FROM ghost_owner_key WHERE tenant_id = %s AND key = %s AND removed_at IS NULL FOR UPDATE",
                       (tenant_id, payload["machine"])).fetchone()
    if row is None or row[0] != payload["sub"]:
        return ACT_NO_KEY, False
    if not verifies(payload["machine"], proof["signed"], proof["sig"], ACT_DOMAIN):
        return BAD_SIGNATURE, False
    digest = hashlib.sha256(asked["text"].encode("utf-8", "surrogatepass")).hexdigest()
    if payload["company"] != company or payload["text_sha256"] != digest or any(payload[name] != asked[name] for name in ("op", "key", "target", "word")):
        return ACT_MISMATCH, False
    if not in_time(payload, datetime.now(timezone.utc)):
        return EXPIRED, False
    if reserved_act(asked["text"]):
        return ACT_RESERVED_WORDS, False
    # Used once. The same signed bytes again are the same act (an answer that got lost): the routes below know the key.
    before = conn.execute("SELECT sub, op, act_key, target, word, text_sha256 FROM ghost_owner_act WHERE tenant_id = %s AND jti = %s",
                          (tenant_id, payload["jti"])).fetchone()
    if before is None:
        return None, False
    same = before == (payload["sub"], payload["op"], payload["key"], payload["target"], payload["word"], payload["text_sha256"])
    return (None, True) if same else (USED, False)


def record_act(conn, tenant_id: str, proof: dict, now: datetime) -> tuple | None:
    """Keeps the act before it is carried out; None, or the hour's refusal. `text_sha256` is of the words as they were
    signed; the message or reason itself is kept cleaned and screened, so the two may differ."""
    payload = proof["payload"]
    count = conn.execute("SELECT count(*) FROM ghost_owner_act WHERE tenant_id = %s AND sub = %s AND acted_at >= %s",
                         (tenant_id, payload["sub"], now - timedelta(hours=1))).fetchone()[0]
    if count >= ACTS_PER_HOUR:
        return ACT_TOO_MANY
    conn.execute("DELETE FROM ghost_owner_act WHERE tenant_id = %s AND acted_at < %s", (tenant_id, now - ACT_KEPT))
    conn.execute("INSERT INTO ghost_owner_act (tenant_id, jti, sub, op, act_key, target, word, text_sha256, session, turn, machine, acted_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, payload["jti"], payload["sub"], payload["op"], payload["key"], payload["target"], payload["word"],
                  payload["text_sha256"], payload["session"], payload["turn"], payload["machine"], now))
    conn.execute("UPDATE ghost_owner_key SET used_at = %s WHERE tenant_id = %s AND key = %s", (now, tenant_id, payload["machine"]))
    return None


def act_answered(conn, tenant_id: str, jti: str, status: int) -> None:
    conn.execute("UPDATE ghost_owner_act SET answer = %s WHERE tenant_id = %s AND jti = %s", (status, tenant_id, jti))


def act_evidence(proof: dict) -> dict:
    """What a signed record keeps of the act: that their ghost did it, and where; never the signature."""
    payload = proof["payload"]
    return {"session": payload["session"], "turn": payload["turn"], "machine": payload["machine"], "jti": payload["jti"]}
