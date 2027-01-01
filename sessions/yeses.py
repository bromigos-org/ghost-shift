"""Standing approvals (docs/sessions.md, "A yes that lasts"; docs/security.md,
"A yes for what goes outside"; migration 098).

The broker refuses an outward action without a person's yes. Its card offers
the owner three lengths: this once, for this task, until he takes it back.
The first is the answer itself. The other two are kept here, made in the same
transaction as his answer, and an owner may also give one directly (for a
scheduled job or the mail keeper, which can ask nothing). The broker reads it
at every outward action, so one taken back counts from the next action on.

A yes covers only whom it was given to (`holder`): one ticket, one scheduled
job, one ghost, or the mail keeper. An answer on a job's session is that job's,
and on a ticket's the ghost's who asked. `everyone`, the whole lab, is never
what an answer or a job's card gives: an owner chooses it apart, by name.

Only a person gives one: an owner, signed in as himself, never VECTOR's
account or his VECTOR by delegation (sessions.py `needs_person`). Anyone who
owns the company takes one back. What is money, a secret or a deletion the
broker asks every time, whatever is here (broker/acts.py `always_asks`).

The broker also says each outward action (`used`): which act in plain words,
whose it was, and the yes that covered it. So the owners' one list (`listed`)
shows what each yes covers and how often it was used, and what went or would
go outside with none (`wanted`); a job's card shows its own (`of`).

Standard library only.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta

WHAT_RE = re.compile(r"(?:act|google|mail):[a-z][a-z0-9_]{0,63}")
YES_RE = re.compile(r"yes_[0-9a-f]{24}")
JOB_RE = re.compile(r"schedule:[a-z0-9][a-z0-9-]{0,62}")
GHOST_RE = re.compile(r"ghost:[a-z0-9][a-z0-9_-]{0,62}")
# Who the broker says is asking: a job by its name, the mail keeper, or a ghost's run, whose ticket (`task`) says which ghost.
ASKER_RE = re.compile(JOB_RE.pattern + "|mail|ghost")
TICKET, MAIL, EVERYONE = "ticket", "mail", "everyone"
# The broker's own requests for a yes, by the key of the event that opened them
# (broker.py SessionPort._approval): `run/<run>.<attempt>/approve-<digest>`. The broker refuses a ghost's own question
# with such a key (`reserved_key`), so nothing a ghost words can become a yes.
ASKED_RE = r"^run/[0-9]+\.[0-9]+/approve-[0-9a-f]{40}$"
# The choices of such a request that last, and the request's `scope`, which names the act.
TASK, ALWAYS = "task", "always"
# A task's yes ends with the task: no run of a closed ticket asks for an act. This is for a ticket left open.
TASK_DAYS = 30
SHOWN_REVOKED_DAYS = 30
MAX_LIVE = 200
ASKS = ("", "money", "deletion", "secret", "each", "older")
ASKS_WORDS = {"money": "it costs money", "deletion": "it deletes or cancels something", "secret": "it touches a secret",
              "each": "the company's settings say so", "older": "it takes back something older, or that someone else published"}
WANTED_DAYS = 30


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def _bad(message: str) -> tuple:
    return 400, {"error": {"code": "bad_request", "message": message}}


def is_yes_request(conn, tenant_id: str, request_id: str) -> bool:
    """Whether the broker opened this request to ask for a yes."""
    return conn.execute("SELECT 1 FROM request r JOIN event e ON e.tenant_id = r.tenant_id AND e.session_id = r.session_id AND e.seq = r.opened_seq "
                        "WHERE r.tenant_id = %s AND r.id = %s AND e.type = 'request.opened' AND e.source_adapter = 'ghost' AND e.source_key ~ %s",
                        (tenant_id, request_id, ASKED_RE)).fetchone() is not None


def _ghost_of(conn, tenant_id: str, anchor: str) -> str:
    """`ghost:<cast id>` of the ghost whose session this is, or '' when the store does not know."""
    row = conn.execute("SELECT ghost->>'id' FROM session WHERE tenant_id = %s AND anchor = %s", (tenant_id, anchor)).fetchone() if anchor else None
    held = f"ghost:{row[0]}" if row and row[0] else ""
    return held if GHOST_RE.fullmatch(held) else ""


def answered(conn, tenant_id: str, request_id: str, scope, anchor: str, choice: str, sub: str, now: datetime) -> str | None:
    """The owner's answer to such a request: kept when it is one that lasts,
    for whom asked. `always` on a job's session is that job's, on a ticket's
    the ghost's who asked; when the store does not know which ghost, it is
    the ticket's alone, never wider than what he was shown. Returns the yes's
    id, or None for any other answer."""
    if choice not in (TASK, ALWAYS) or not isinstance(scope, str) or not WHAT_RE.fullmatch(scope):
        return None
    holder = TICKET if choice == TASK else anchor if JOB_RE.fullmatch(anchor) else _ghost_of(conn, tenant_id, anchor) or TICKET
    return _keep(conn, tenant_id, scope, holder, anchor if holder == TICKET else None, request_id, sub, now)


def _keep(conn, tenant_id: str, what: str, holder: str, task: str | None, request_id: str | None, sub: str, now: datetime) -> str:
    yes_id = "yes_" + secrets.token_hex(12)
    conn.execute("INSERT INTO outward_yes (tenant_id, id, what, holder, task, request_id, given_by, given_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, yes_id, what, holder, task, request_id, sub, now, now + timedelta(days=TASK_DAYS) if task else None))
    return yes_id


def give(conn, tenant_id: str, data, sub: str, now: datetime) -> tuple:
    """An owner's own standing yes for one act, with no card: (status,
    answer). Always for someone named (`for`): nothing is everyone's by
    leaving it out."""
    if not isinstance(data, dict) or set(data) - {"schema", "what", "for"} or not isinstance(data.get("what"), str) or not WHAT_RE.fullmatch(data["what"]):
        return _bad("`what` is the act: act:publish, google:share, mail:send")
    what, holder = data["what"], data.get("for")
    if not isinstance(holder, str) or not (holder in (MAIL, EVERYONE) or JOB_RE.fullmatch(holder) or GHOST_RE.fullmatch(holder)):
        return _bad("`for` is whom it covers: schedule:<job>, ghost:<id>, mail, or everyone for the whole lab")
    if JOB_RE.fullmatch(holder) and conn.execute("SELECT 1 FROM schedule WHERE tenant_id = %s AND id = %s UNION ALL "
                                                 "SELECT 1 FROM outward_want WHERE tenant_id = %s AND used_by = %s LIMIT 1",
                                                 (tenant_id, holder[9:], tenant_id, holder)).fetchone() is None:
        return 404, {"error": {"code": "not_found", "message": "no such job"}}
    asks = conn.execute("SELECT asks FROM outward_want WHERE tenant_id = %s AND what = %s AND asks <> '' LIMIT 1", (tenant_id, what)).fetchone()
    if asks:
        return 409, {"error": {"code": "asked_every_time", "message": f"this is asked every time, because {ASKS_WORDS[asks[0]]}: no yes lasts for it"}}
    held = conn.execute("SELECT id FROM outward_yes WHERE tenant_id = %s AND what = %s AND holder = %s AND revoked_at IS NULL", (tenant_id, what, holder)).fetchone()
    if held:
        return 200, {"status": "standing", "id": held[0], "again": True}
    if conn.execute("SELECT count(*) FROM outward_yes WHERE tenant_id = %s AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > %s)",
                    (tenant_id, now)).fetchone()[0] >= MAX_LIVE:
        return 409, {"error": {"code": "too_many", "message": f"{MAX_LIVE} are standing already: take one back first"}}
    return 200, {"status": "standing", "id": _keep(conn, tenant_id, what, holder, None, None, sub, now)}


def take_back(conn, tenant_id: str, yes_id: str, sub: str, now: datetime) -> tuple:
    row = conn.execute("UPDATE outward_yes SET revoked_by = %s, revoked_at = %s WHERE tenant_id = %s AND id = %s AND revoked_at IS NULL RETURNING id",
                       (sub, now, tenant_id, yes_id)).fetchone()
    if row is None and conn.execute("SELECT 1 FROM outward_yes WHERE tenant_id = %s AND id = %s", (tenant_id, yes_id)).fetchone() is None:
        return 404, {"error": {"code": "not_found", "message": "no such yes"}}
    return 200, {"status": "taken_back", "id": yes_id, **({"again": True} if row is None else {})}


def standing(conn, tenant_id: str, what: str, by: str, task: str, now: datetime) -> dict | None:
    """The yes that covers this act for this asker now, or None: the
    narrowest first (its ticket's, its own, then the whole lab's). `by` is
    whom the broker checked is asking (ASKER_RE), `task` a ghost's ticket."""
    own = (_ghost_of(conn, tenant_id, task) if by == "ghost" else by) or EVERYONE
    row = conn.execute("SELECT id, holder, given_at, expires_at FROM outward_yes WHERE tenant_id = %s AND what = %s AND revoked_at IS NULL "
                       "AND (holder IN (%s, 'everyone') OR (holder = 'ticket' AND task = %s AND expires_at > %s)) "
                       "ORDER BY holder = 'everyone', holder <> 'ticket', given_at DESC LIMIT 1", (tenant_id, what, own, task, now)).fetchone()
    return {"id": row[0], "lasts": TASK if row[1] == TICKET else ALWAYS, "given_at": _iso(row[2]), "expires_at": _iso(row[3])} if row else None


def used(conn, tenant_id: str, data, now: datetime) -> tuple:
    """One outward action the broker let through or refused: (status, answer)."""
    keys = {"schema", "what", "by", "task", "says", "asks", "yes", "refused", "at"}
    if (not isinstance(data, dict) or set(data) - keys or not isinstance(data.get("what"), str) or not WHAT_RE.fullmatch(data["what"])
            or not isinstance(data.get("by"), str) or not ASKER_RE.fullmatch(data["by"]) or not isinstance(data.get("says"), str)
            or not 1 <= len(data["says"]) <= 200 or re.search(r"[\x00-\x1f\x7f]", data["says"]) or data.get("asks") not in ASKS
            or not isinstance(data.get("task") or "", str) or not isinstance(data.get("refused"), bool)
            or (data.get("yes") is not None and not YES_RE.fullmatch(str(data["yes"])))):
        return _bad("not an outward action")
    by = (_ghost_of(conn, tenant_id, data.get("task") or "") or "ghost") if data["by"] == "ghost" else data["by"]
    if data.get("yes"):
        conn.execute("UPDATE outward_yes SET uses = uses + 1, last_used_at = %s, last_used_by = %s WHERE tenant_id = %s AND id = %s",
                     (now, by, tenant_id, data["yes"]))
    conn.execute("INSERT INTO outward_want (tenant_id, what, used_by, says, asks, times, refused, last_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id, what, used_by) DO UPDATE SET says = EXCLUDED.says, asks = EXCLUDED.asks, times = outward_want.times + EXCLUDED.times, "
                 "refused = outward_want.refused + EXCLUDED.refused, last_at = EXCLUDED.last_at",
                 (tenant_id, data["what"], by, data["says"], data["asks"], 0 if data["refused"] else 1, 1 if data["refused"] else 0, now))
    return 200, {"status": "counted"}


def _plain(what: str) -> str:
    """An act no broker has described yet, by its name."""
    via, _, act = what.partition(":")
    return act.replace("_", " ").capitalize() + (" in Google Workspace" if via == "google" else "")


class Names:
    """Whom a yes covers, in words: a job by its title, a ghost by its name."""

    def __init__(self, conn, tenant_id: str, ghost=None):
        self.jobs = {r[0]: r[1] for r in conn.execute("SELECT id, definition->>'title' FROM schedule WHERE tenant_id = %s", (tenant_id,)).fetchall() if r[1]}
        self.ghost = ghost or (lambda ghost_id: ghost_id)

    def __call__(self, holder: str) -> str:
        kind, _, name = holder.partition(":")
        if kind == "schedule":
            return f"the job {self.jobs.get(name) or name}"
        if kind == "ghost":
            return self.ghost(name) if name else "ghosts at work"
        return {MAIL: "the mail keeper", EVERYONE: "every job and ghost in the lab"}.get(holder, "one ticket's ghost")

    def covers(self, holder: str, ticket: str | None) -> str:
        """What a yes covers, in one sentence for its card."""
        if holder == TICKET:
            return f"Every time a ghost does this for one ticket{f' (“{ticket[:120]}”)' if ticket else ''}, until it ends or you take it back."
        if holder == EVERYONE:
            return "Every job and every ghost in the company's lab may do this, until you take it back."
        more = ", on any ticket" if holder.startswith("ghost:") else ""
        return f"Every time {self(holder)} does this{more}, until you take it back. No one else in the lab."


def _ask(holder: str, asks: str, covered: bool) -> dict:
    """Whether a yes can be given to this asker from its card: never to a
    ghost the store does not know by name (its own question asks)."""
    return {"asked_every_time": ASKS_WORDS.get(asks) if asks else None, "can_give": not asks and not covered and holder != "ghost"}


def of(conn, tenant_id: str, by: str, now: datetime) -> list:
    """What this job (`schedule:<id>`) or the mail keeper (`mail`) does
    outside the company, for its own card: each act in plain words, how
    often, and the yes that covers it now (`wide`: the whole lab's), or that
    it needs one, which is given to it alone (`for`)."""
    rows = conn.execute("SELECT what, says, asks, times, refused, last_at FROM outward_want WHERE tenant_id = %s AND used_by = %s AND last_at > %s "
                        "ORDER BY last_at DESC LIMIT 20", (tenant_id, by, now - timedelta(days=WANTED_DAYS))).fetchall()
    out = []
    for what, says, asks, times, refused, last_at in rows:
        yes = None if asks else standing(conn, tenant_id, what, by, "", now)
        wide = yes is not None and conn.execute("SELECT holder FROM outward_yes WHERE tenant_id = %s AND id = %s", (tenant_id, yes["id"])).fetchone()[0] == EVERYONE
        out.append({"what": what, "says": says, "for": by, "times": times, "refused": refused, "last_at": _iso(last_at), "yes": yes["id"] if yes else None,
                    "wide": wide, **_ask(by, asks, yes is not None)})
    return out


def listed(conn, tenant_id: str, now: datetime, name, ghost=None) -> dict:
    """The owners' one list. `yeses`: every one that stands, then those taken
    back or run out lately, newest first, each with whom it covers in plain
    words and how often it was used; `can_widen` where the whole lab could be
    given the same, apart. `wanted`: what went outside, or was refused, with
    none to cover it, by whom. `name(sub)`: a person's handle, never their
    account id; `ghost(id)`: a ghost's name."""
    rows = conn.execute("SELECT y.id, y.what, y.holder, r.short_id, y.given_by, y.given_at, y.expires_at, y.revoked_by, y.revoked_at, y.uses, y.last_used_at, "
                        "y.last_used_by, s.snapshot->>'title' FROM outward_yes y LEFT JOIN request r ON r.tenant_id = y.tenant_id AND r.id = y.request_id "
                        "LEFT JOIN session s ON s.tenant_id = y.tenant_id AND s.anchor = y.task WHERE y.tenant_id = %s "
                        "AND coalesce(y.revoked_at, y.expires_at, %s) > %s ORDER BY y.given_at DESC LIMIT 500",
                        (tenant_id, now, now - timedelta(days=SHOWN_REVOKED_DAYS))).fetchall()
    uses = conn.execute("SELECT what, used_by, says, asks, times, refused, last_at FROM outward_want WHERE tenant_id = %s AND last_at > %s ORDER BY last_at DESC LIMIT 500",
                        (tenant_id, now - timedelta(days=WANTED_DAYS))).fetchall()
    names = Names(conn, tenant_id, ghost)
    says: dict = {}
    for what, _by, words, *_rest in uses:
        says.setdefault(what, words)
    yeses = [{"id": r[0], "what": r[1], "says": says.get(r[1]) or _plain(r[1]), "covers": names.covers(r[2], r[12]), "for": r[2], "for_words": names(r[2]),
              "wide": r[2] == EVERYONE, "lasts": TASK if r[2] == TICKET else ALWAYS, "request": f"Q-{r[3]}" if r[3] else None, "given_by": name(r[4]),
              "given_at": _iso(r[5]), "expires_at": _iso(r[6]), "taken_back_by": name(r[7]) if r[7] else None, "taken_back_at": _iso(r[8]), "uses": r[9],
              "last_used_at": _iso(r[10]), "last_used_by": names(r[11]) if r[11] else None, "stands": r[8] is None and (r[6] is None or r[6] > now)} for r in rows]
    held = {(y["what"], y["for"]) for y in yeses if y["stands"]}
    for y in yeses:
        # The mail keeper's sends are its alone: there is no one else in the lab to give them to.
        y["can_widen"] = y["stands"] and not y["wide"] and not y["what"].startswith("mail:") and (y["what"], EVERYONE) not in held
    wanted = [{"what": what, "says": words, "for": by, "by_words": names(by), "times": times, "refused": refused, "last_at": _iso(at), **_ask(by, asks, False)}
              for what, by, words, asks, times, refused, at in uses if (what, by) not in held and (what, EVERYONE) not in held]
    return {"yeses": sorted(yeses, key=lambda y: not y["stands"]), "wanted": wanted}
