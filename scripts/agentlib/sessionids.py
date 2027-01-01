"""The session store's ids (docs/sessions.md, "Ids"), one implementation.

Shared by the session store (sessions/sessions.py, whose image carries this
file beside it) and the writers that compute ids with no round trip: the
tick's session step and the lead. So: the standard library only, and no
import of anything else in agentlib.

Every id is a type prefix and 26 characters of lowercase Crockford base32.
An *anchored* id is the first 130 bits of

    SHA-256("<type>.v1|" + tenant_id + "|" + anchor)

so any writer computes the same id, and the whole fleet projection can be
rebuilt from the ledgers. A tenant's own id is anchored on its slug with an
empty tenant. The `v1` lives inside the hash: changing a derivation means a
new version, never an edit (a changed derivation would split sessions).

The planner, policy.py and start_check.py never import this module or
anything of the store (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import hashlib
import re
import secrets

__all__ = ["ALPHABET", "ID_RE", "ANCHOR_RE", "anchored", "random_id", "tenant_id", "work_id", "session_id", "attempt_id", "event_id", "request_id",
           "message_id", "edition_id", "artifact_id", "feedback_id", "direction_id", "valid_anchor"]

ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
TYPES = ("tnt", "wrk", "ses", "att", "evt", "req", "msg", "edn", "art", "fbk", "dir", "cho", "prd", "lsn", "pst")
ID_RE = re.compile(r"(tnt|wrk|ses|att|evt|req|msg|edn|art|fbk|dir|cho|prd|lsn|pst)_[0-9a-hjkmnp-tv-z]{26}")

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_MACHINE = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
# Anchor precedence (the first a writer knows wins): lead:<request id>, then
# plane:<work item uuid>, then github:<numeric repo id>#<issue>, then
# brodec:<machine>/<job id>, then claude:<machine>/<session uuid> (or
# codex:<machine>/<session uuid>, since slice 2b; ghost:<machine>/<session
# uuid> for a session of ghost, the coding harness, since GS-650). Numbers, not names: a
# renamed repository keeps its sessions. `assistant:vector` is a tenant's one
# standing session for VECTOR; `schedule:<job id>` a scheduled job's standing
# session, where the job catalog logs it (the file's name in schedules/);
# `tracker:<kind>/<PROJECT>` a tracker project's, where its index is logged;
# `calendar:google` the business's own calendar's (docs/google.md);
# `accounts:<engine>` where the model accounts' usage is logged, and
# `release:<repository number>` where a project's releases and deploys are;
# `connections:lab` where the account broker logs the business's connections;
# `keeper:cards` where the card keeper's verdicts on tracker cards are logged;
# `wakes:engine` where what wakes the system is logged; `goals:company` where
# the company's goals (its goals.md's objectives) are; `events:<source>`
# where the event bus logs what happened at one outside source (docs/events.md);
# `mail:<account>` where the account broker logs what the lead's mail keeper did in that mailbox;
# `documents:lab` where the account broker logs each Google account's recently
# changed files for the documents index (docs/sessions.md, "Documents").
ANCHOR_RE = re.compile(
    rf"lead:[0-9a-f]{{32}}|plane:{_UUID}|github:[1-9][0-9]{{0,18}}#[1-9][0-9]{{0,9}}"
    rf"|brodec:{_MACHINE}/{_UUID}|claude:{_MACHINE}/{_UUID}|codex:{_MACHINE}/{_UUID}|ghost:{_MACHINE}/{_UUID}|assistant:vector"
    r"|schedule:[a-z0-9][a-z0-9-]{0,62}|tracker:(?:plane|linear)/[A-Z0-9]{1,12}|calendar:google"
    r"|accounts:(?:claude|codex|copilot|lab)|release:[1-9][0-9]{0,18}|connections:lab|call:20[0-9]{2}-[0-9]{2}-[0-9]{2}|keeper:cards|wakes:engine|goals:company"
    r"|events:[a-z][a-z0-9-]{0,30}|documents:lab|mail:[a-z][a-z0-9-]{0,30}"
)


def _base32(number: int) -> str:
    """26 characters, most significant first, of a number below 2**130."""
    out = []
    for _ in range(26):
        out.append(ALPHABET[number & 31])
        number >>= 5
    return "".join(reversed(out))


def anchored(kind: str, tenant: str, anchor: str) -> str:
    if kind not in TYPES:
        raise ValueError("unknown id type")
    digest = hashlib.sha256(f"{kind}.v1|{tenant}|{anchor}".encode("utf-8")).digest()
    return f"{kind}_{_base32(int.from_bytes(digest, 'big') >> (256 - 130))}"


def random_id(kind: str) -> str:
    """For a session with no native anchor: 128 random bits."""
    if kind not in TYPES:
        raise ValueError("unknown id type")
    return f"{kind}_{_base32(secrets.randbits(128))}"


def tenant_id(slug: str) -> str:
    return anchored("tnt", "", slug)


def work_id(tenant: str, anchor: str) -> str:
    """A work item is anchored as its first session is."""
    return anchored("wrk", tenant, anchor)


def session_id(tenant: str, anchor: str) -> str:
    return anchored("ses", tenant, anchor)


def attempt_id(tenant: str, session: str, native: str) -> str:
    """`native`: ghrun:<run id>, brodec:<job id>:turn<n>, herdr:<pane>:<generation>."""
    return anchored("att", tenant, f"{session}|{native}")


def event_id(tenant: str, adapter: str, key: str) -> str:
    """An event is anchored on its idempotency key, so a repeat has the same id."""
    return anchored("evt", tenant, f"{adapter}|{key}")


def request_id(tenant: str, session: str, requester_key: str) -> str:
    """A request is anchored on its session and the key of the event that
    opened it (`<adapter>|<key>`), so a repeated ask is the same request."""
    return anchored("req", tenant, f"{session}|{requester_key}")


def message_id(tenant: str, sender: str, key: str) -> str:
    """A message (slice 2b) is anchored on who sent it (`ses_…` of the
    sending session, or `person:<sub>`) and the sender's key, so a resend
    is the same message."""
    return anchored("msg", tenant, f"{sender}|{key}")


def edition_id(tenant: str, session: str, sub: str, key: str) -> str:
    """A proof edition (slice 2b): its session, who cut it and their key."""
    return anchored("edn", tenant, f"{session}|{sub}|{key}")


def artifact_id(tenant: str, bucket: str, key: str) -> str:
    """A stored file (slice 2b), anchored by where it is stored."""
    return anchored("art", tenant, f"{bucket}/{key}")


def feedback_id(tenant: str, sub: str, key: str) -> str:
    """The owner's feedback: who gave it and their key, so a resend is the
    same feedback."""
    return anchored("fbk", tenant, f"{sub}|{key}")


def direction_id(tenant: str, sub: str, key: str) -> str:
    """What the owner told VECTOR from the direction bar: who and their key."""
    return anchored("dir", tenant, f"{sub}|{key}")


def choice_id(tenant: str, sub: str, key: str) -> str:
    """A person's choice on a card (try again, narrower, hand off, drop):
    who and their key."""
    return anchored("cho", tenant, f"{sub}|{key}")


def post_id(tenant: str, author: str, key: str) -> str:
    """A post in a channel (the lead, a ghost or a job, unasked): who and their key."""
    return anchored("pst", tenant, f"{author}|{key}")


def valid_anchor(anchor) -> bool:
    return isinstance(anchor, str) and ANCHOR_RE.fullmatch(anchor) is not None
