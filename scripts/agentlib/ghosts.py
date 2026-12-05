"""Which ghost wears a session: the resolver (docs/ghosts.md).

A ghost is a character of the public roster that a session borrows for its
face and voice. This is display data. Nothing decides by it: the planner
computes it only to write it down (the start lines in the `Runs` ledger
carry `ghost=<id>`), so the assignment is in the ledger and survives any
rebuild of the session store. The planner reads nothing of the store to do
it (tests/test_sessions_boundary.py): this module imports nothing of it.

Two files, both in this repository:

  * `ghosts/public-index.json`, the identity index, generated in the
    platform repository by `agents/tools/export_fleet_index.py` from the
    public roster only and committed here by a pull request:
    {identity_version, ghosts: [{id, callsign, role, specialties, voice_use}]}.
    Only ids in it are ever assigned. It is one of the four allowlists that
    keep anyone outside the public roster off every surface.
  * `ghosts.yml`, the business's mapping (agentlib/config.py
    `parse_ghosts`): roster, lead, pins, roles, kind_roles, pool, exclude.
    Optional; without it the public defaults apply.

The order, for one session: a pin for the job; the role map (the ids
`ghosts.yml` lists for the role); the registry (the ids whose role in the
index is the role); rotation over the rest of the pool. Within a step the
candidates are put in id order and the first is taken from the position
`SHA-256("ghost.assign.v1|" + business + "|" + session id) mod n`, going
round from there past any ghost that is already on another in-flight item
(`skip`). A step whose candidates are all busy gives way to the next; when
no step has a free one, the first step's choice stands. So every surface and
every rerun computes the same ghost from the same facts.

The session id is the store's anchored `ses_...` id. It is computed here
with the documented derivation (docs/sessions.md, "Ids") and not by
importing agentlib/sessionids.py, which the planner may not reach; a test
holds the two to the same answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

from . import config

__all__ = ["INDEX_FILE", "SETTINGS_FILE", "ASSIGNED_BY", "Registry", "RegistryError", "parse_index", "load", "session_ref", "tenant_slug",
           "fleet_anchor", "DEFAULT_ROLE", "REVIEW_ROLE", "SCHEDULE_ROLE"]

INDEX_FILE = os.path.join("ghosts", "public-index.json")
SETTINGS_FILE = "ghosts.yml"
ASSIGNED_BY = ("pin", "role", "registry", "rotation",
               # A ladder hand-off to a writer of another model family: a new ghost takes the ticket (agentlib/ladder.py).
               "handoff")
# A fleet task's role when the lead's task kind maps to none (`kind_roles`).
DEFAULT_ROLE = "coder"
REVIEW_ROLE = "reviewer"
SCHEDULE_ROLE = "ci_doctor"
MAX_INDEX_BYTES = 256 * 1024
_VERSION_RE = re.compile(r"^(?:[0-9a-f]{40}|unknown)$")
_CALLSIGN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'-]{0,39}$")
_WORD_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class RegistryError(config.ConfigError):
    """The identity index or ghosts.yml is not usable."""


# ------------------------------------------------------------------ ids

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def _anchored(kind: str, tenant: str, anchor: str) -> str:
    """The store's anchored id (docs/sessions.md "Ids"): the first 130 bits
    of SHA-256("<type>.v1|" + tenant + "|" + anchor), in lowercase
    Crockford base32. The same answer as agentlib/sessionids.anchored."""
    number = int.from_bytes(hashlib.sha256(f"{kind}.v1|{tenant}|{anchor}".encode("utf-8")).digest(), "big") >> (256 - 130)
    out = []
    for _ in range(26):
        out.append(_ALPHABET[number & 31])
        number >>= 5
    return f"{kind}_" + "".join(reversed(out))


def session_ref(slug: str, anchor: str) -> str:
    """The session's `ses_...` id for a tenant slug and an anchor."""
    return _anchored("ses", _anchored("tnt", "", slug), anchor)


def tenant_slug(business: str) -> str:
    """business.yml's `business` as the account broker names it, which is
    the store's tenant: lower case, every other character a hyphen (the
    same as scripts/session_tick.py `broker_name`)."""
    out = "".join(c if c.isalnum() and c.isascii() else "-" for c in business.lower()).strip("-")
    return out or "business"


def fleet_anchor(repo_id, issue, lead_request: str | None = None, plane_item: str | None = None) -> str | None:
    """A fleet task's session anchor, the first known of: the lead's request
    id, the Plane item, the issue under its repository's number (as
    agentlib/sessions.Context.anchor). None when none is known."""
    if lead_request:
        return f"lead:{lead_request}"
    if plane_item:
        return f"plane:{plane_item}"
    if isinstance(repo_id, int) and not isinstance(repo_id, bool) and repo_id > 0 and isinstance(issue, int) and issue > 0:
        return f"github:{repo_id}#{issue}"
    return None


def _position(business: str, session: str) -> int:
    return int.from_bytes(hashlib.sha256(f"ghost.assign.v1|{business}|{session}".encode("utf-8")).digest(), "big")


# ---------------------------------------------------------------- the index

def parse_index(text: str) -> dict:
    """The identity index: {identity_version, ghosts: {id: entry}}. Strict:
    anything out of shape refuses the whole file."""
    if len(text.encode("utf-8")) > MAX_INDEX_BYTES:
        raise RegistryError(f"{INDEX_FILE} is larger than {MAX_INDEX_BYTES} bytes")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise RegistryError(f"{INDEX_FILE} is not JSON ({error})") from error
    if not isinstance(data, dict) or set(data) != {"identity_version", "ghosts"}:
        raise RegistryError(f"{INDEX_FILE} must hold exactly `identity_version` and `ghosts`")
    version = data["identity_version"]
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise RegistryError(f"{INDEX_FILE}: `identity_version` must be a commit")
    ghosts = data["ghosts"]
    if not isinstance(ghosts, list) or not ghosts:
        raise RegistryError(f"{INDEX_FILE}: `ghosts` must be a list of ghosts")
    out: dict[str, dict] = {}
    for entry in ghosts:
        if not isinstance(entry, dict) or set(entry) != {"id", "callsign", "role", "specialties", "voice_use"}:
            raise RegistryError(f"{INDEX_FILE}: every ghost has exactly id, callsign, role, specialties and voice_use")
        ghost_id, callsign, role = entry["id"], entry["callsign"], entry["role"]
        if not isinstance(ghost_id, str) or not config.GHOST_ID_RE.match(ghost_id):
            raise RegistryError(f"{INDEX_FILE}: {ghost_id!r} is not a ghost id")
        if not isinstance(callsign, str) or not _CALLSIGN_RE.match(callsign):
            raise RegistryError(f"{INDEX_FILE}: the callsign of {ghost_id} is out of shape")
        if not isinstance(role, str) or not config.GHOST_ROLE_RE.match(role):
            raise RegistryError(f"{INDEX_FILE}: the role of {ghost_id} is out of shape")
        for key in ("specialties", "voice_use"):
            if not isinstance(entry[key], list) or not all(isinstance(v, str) and len(v) <= 60 for v in entry[key]):
                raise RegistryError(f"{INDEX_FILE}: `{key}` of {ghost_id} must be a list of short words")
        if ghost_id in out:
            raise RegistryError(f"{INDEX_FILE} names {ghost_id} twice")
        out[ghost_id] = {"id": ghost_id, "callsign": callsign, "role": role, "specialties": list(entry["specialties"]),
                         "voice_use": list(entry["voice_use"])}
    return {"identity_version": version, "ghosts": out}


class Registry:
    """The index and the business's mapping, and the resolver over them."""

    def __init__(self, index: dict, settings: config.GhostSettings):
        self.identity_version = index["identity_version"]
        self.ghosts: dict[str, dict] = index["ghosts"]
        self.settings = settings

    @property
    def lead(self) -> str:
        return self.settings.lead

    def known(self, ghost_id) -> bool:
        return isinstance(ghost_id, str) and ghost_id in self.ghosts

    def callsign(self, ghost_id) -> str:
        return self.ghosts[ghost_id]["callsign"] if self.known(ghost_id) else ""

    def record(self, ghost_id: str, assigned_by: str) -> dict:
        """The session's `ghost` as the store, the plan and the feed carry it."""
        if not self.known(ghost_id) or assigned_by not in ASSIGNED_BY:
            raise ValueError("not a ghost of the index, or not a way of assigning one")
        return {"id": ghost_id, "roster": self.settings.roster, "assigned_by": assigned_by, "identity_version": self.identity_version}

    def _eligible(self, ghost_id: str, never) -> bool:
        return self.known(ghost_id) and ghost_id != self.lead and ghost_id not in self.settings.exclude and ghost_id not in never

    def assign(self, business: str, session: str, role: str, pin: str | None = None, skip=(), never=()) -> dict | None:
        """The ghost for one session or seat, or None when the mapping leaves
        nobody. `pin` is the pin's key (`review/gate`, `schedule/<id>`).
        `skip`: ghosts on other in-flight items (passed over when another is
        free). `never`: ghosts this seat may not have at all (the lead, the
        excluded, the gate's ghost for the second seat, the session's own
        author for a reviewer)."""
        never = set(never)
        pinned = self.settings.pins.get(pin) if pin else None
        if pinned and self._eligible(pinned, never):
            return self.record(pinned, "pin")
        steps = [("role", self.settings.roles.get(role, ()))]
        if self.settings.pool == "rotate":
            steps.append(("registry", [g for g, entry in self.ghosts.items() if entry["role"] == role]))
            steps.append(("rotation", list(self.ghosts)))
        start = _position(business, session)
        fallback = None
        for assigned_by, candidates in steps:
            order = sorted({c for c in candidates if self._eligible(c, never)})
            if not order:
                continue
            first = start % len(order)
            ring = order[first:] + order[:first]
            if fallback is None:
                fallback = (ring[0], assigned_by)
            free = [c for c in ring if c not in skip]
            if free:
                return self.record(free[0], assigned_by)
        return self.record(*fallback) if fallback else None

    def works(self, ghost_id) -> bool:
        """Can this ghost be handed a ticket to write code for (an item
        assigned to it in the tracker, docs/plane.md)? A ghost of the index,
        not the lead, not excluded, whose role is one of ghosts.yml's
        `work_roles` (or one the lead's task kinds map to)."""
        return (self._eligible(ghost_id, ()) and self.ghosts[ghost_id]["role"] in self.settings.work_roles)

    def named(self, ghost_id: str) -> dict:
        """The session's `ghost` for one a person named in the tracker: kept
        as a pin (the store's word for a seat that always wears that
        ghost)."""
        return self.record(ghost_id, "pin")

    def role_for(self, kind: str | None) -> str:
        return self.settings.kind_roles.get(kind or "", DEFAULT_ROLE) if kind else DEFAULT_ROLE

    def fleet_task(self, business: str, anchor: str, kind: str | None = None, skip=()) -> dict | None:
        """A fleet task (new, fix, restart): the role for the lead's task
        kind, else `coder`. Kept for life: the planner reuses the ghost of
        the session's first start line, and calls this only for a session
        that has none."""
        return self.assign(business, session_ref(business, anchor), self.role_for(kind), skip=skip)

    def review(self, business: str, anchor: str, author: str | None = None) -> dict:
        """The two reviewer seats of a session: {gate, second}. The pin for
        the seat, else role `reviewer`. The second seat never has the gate's
        ghost, and no seat has the session's own ghost. The system's own
        checks (`checks`) never wear a face."""
        session = session_ref(business, anchor)
        never = {author} if author else set()
        gate = self.assign(business, session, REVIEW_ROLE, "review/gate", never=never)
        second = self.assign(business, session, REVIEW_ROLE, "review/second", never=never | ({gate["id"]} if gate else set()))
        return {"gate": gate, "second": second}

    def schedule(self, business: str, schedule_id: str, role: str | None = None) -> dict | None:
        """A schedule: its pin, else the schedule's `ghost_role`, else
        `ci_doctor`. A schedule always wears the same face: no skip."""
        key = f"schedule/{schedule_id}"
        return self.assign(business, key, role or SCHEDULE_ROLE, key)

    def assistant(self) -> dict:
        """VECTOR's own standing session: always the lead, never rotated."""
        return self.record(self.lead, "pin")


def load(root: str | None = None) -> Registry:
    """The index and ghosts.yml of the checkout at `root` (this one by
    default). The index must be there; ghosts.yml may not be."""
    root = root or config.repo_root()
    try:
        with open(os.path.join(root, INDEX_FILE), encoding="utf-8") as handle:
            index = parse_index(handle.read(MAX_INDEX_BYTES + 1))
    except OSError as error:
        raise RegistryError(f"{INDEX_FILE} could not be read ({type(error).__name__})") from error
    text = None
    try:
        with open(os.path.join(root, SETTINGS_FILE), encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        pass
    except OSError as error:
        raise RegistryError(f"{SETTINGS_FILE} could not be read ({type(error).__name__})") from error
    return Registry(index, config.parse_ghosts(text, index["ghosts"]))
