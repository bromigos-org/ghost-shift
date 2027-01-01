"""The mailbox in the store (docs/sessions.md, "The mailbox"; mail slice 3).

The account broker writes, as the relay writer, what the lead's mail keeper
did in each mailbox, in the mailbox's own standing session `mail:<account>`
(kind and origin `mail`, adapter `mail`, and nothing else there):

- `mail.triaged`: one pass's counts (seen, acted, would have acted on a dry
  run, needs the founder);
- `mail.acted`: one act (broker/mail_desk.py REVERSIBLE): its id, the
  thread's id, its reverse, why in the keeper's fixed words, and who did it
  (the keeper, an Undo, the founder himself);
- `mail.corrected`: the founder moved a message himself in Gmail (the
  broker's history poll), what he did, by code;
- `mail.proposed`: the keeper's "Make this a filter?" for one sender, before
  its evidence would make the filter by itself: the thread it came from, the
  category, the `Ghosts/` label, whether it archives and how many cases.
- `mail.asked`: a send waiting on the founder's tap (his send switch for
  the mailbox is `ask`, or `auto` and no rule of his held): the ask's id,
  the draft's and the thread's ids, reply or follow-up, how many recipients;
- `mail.sent`: a draft sent, by the founder's tap or by `auto` under the
  rule he listed.

The session is the company's owners' alone (a founder's own mailbox). The
store keeps an owner's Undo of an act (`mail_undo`, migration 073) until the
broker runs the act's reverse (it asks `GET /v1/mail/undo` and answers
`POST /v1/mail/undo/{id}/done`), and an owner's answer to a proposal
(`mail_proposal`, migration 076: make or not now) until the broker takes it
(`GET /v1/mail/decisions`, `POST /v1/mail/decisions/{id}/done`), and an
owner's Send or Not now on an ask (`mail_send_ask`, migration 080) until the
broker carries it out (`GET /v1/mail/sends`, `POST /v1/mail/sends/{id}/done`);
the pages' `store.mail` source reads it all back. Never a subject, a body, a name or an address: ids, codes, counts.
No decision reads it. Standard library only, like documents.py.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta

TYPES = ("mail.triaged", "mail.acted", "mail.corrected", "mail.proposed", "mail.asked", "mail.sent")
ADAPTER = "mail"
KIND = "mail"
ANCHOR_PREFIX = "mail:"
ACCOUNT_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
ACT_ID_RE = re.compile(r"a[0-9a-f]{16}")
THREAD_RE = re.compile(r"[0-9a-f]{8,32}")
PASS_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
UNDO_ID_RE = re.compile(r"mud_[0-9a-f]{24}")
PROPOSAL_ID_RE = re.compile(r"p[0-9a-f]{16}")
DECISION_ID_RE = re.compile(r"mpr_[0-9a-f]{24}")
ASK_ID_RE = re.compile(r"k[0-9a-f]{16}")
SEND_ID_RE = re.compile(r"msa_[0-9a-f]{24}")
DRAFT_RE = re.compile(r"r-?[0-9]{1,25}|[0-9a-f]{8,32}")
LABEL_RE = re.compile(r"Ghosts/[A-Za-z0-9][A-Za-z0-9 _.&-]{0,49}")
# `mail/<account>/triaged/<pass>`, `mail/<account>/acted/<act id>`,
# `mail/<account>/corrected/<history id>/<thread>`, `mail/<account>/proposed/<proposal id>`,
# `mail/<account>/asked/<ask id>`, `mail/<account>/sent/<draft id>`.
KEY_RE = re.compile(r"mail/([a-z][a-z0-9-]{0,30})/(?:triaged/([0-9]{8}T[0-9]{6}Z)|acted/(a[0-9a-f]{16})|corrected/([0-9]{1,20})/([0-9a-f]{8,32})"
                    r"|proposed/(p[0-9a-f]{16})|asked/(k[0-9a-f]{16})|sent/(r-?[0-9]{1,25}|[0-9a-f]{8,32}))")
OPS = ("label_create", "label_add", "label_remove", "archive", "unarchive", "mark_read", "mark_unread", "star", "unstar", "label_delete",
       "filter_create", "filter_delete", "trash", "untrash",
       "draft_create", "draft_delete")
BY = ("keeper", "undo", "founder")
CORRECTIONS = ("unarchived", "archived", "label_removed", "label_added", "marked_unread", "marked_read", "unstarred", "starred")
MAX_ACTS_SHOWN = 50
MAX_PENDING = 50
UNDO_DAYS = 30
PROPOSAL_DAYS = 14                 # a proposal not answered by then is no longer offered
MAX_PROPOSALS_SHOWN = 20
CHOICES = ("make", "not_now")
SEND_CHOICES = ("send", "not_now")
SEND_KINDS = ("reply", "follow_up")
SENT_BY = ("founder", "auto")
AUTO_RULES = ("follow_ups", "known_contacts")
ASK_DAYS = 14                      # an ask not answered by then is no longer offered (the broker drops it too)
MAX_ASKS_SHOWN = 30
FILTERED = ("fyi", "receipt", "notification", "newsletter")

_L = lambda n: ("line", n)  # noqa: E731
_T, _B, _I = ("time",), ("bool",), ("int",)
PAYLOADS = {
    "mail.triaged": {"account": _L(31), "pass": _L(16), "dry_run": _B, "seen": _I, "acted": _I, "would": _I, "needs_you": _I},
    "mail.acted": {"account": _L(31), "act_id": _L(17), "op": ("one", OPS), "thread": _L(32), "reverse": ("one", OPS), "why": _L(160),
                   "by": ("one", BY), "undoes": _L(17), "dry_run": _B},
    "mail.corrected": {"account": _L(31), "thread": _L(32), "did": ("one", CORRECTIONS)},
    "mail.proposed": {"account": _L(31), "proposal_id": _L(17), "thread": _L(32), "category": ("one", FILTERED), "label": _L(57), "archive": _B,
                      "cases": _I, "why": _L(160)},
    "mail.asked": {"account": _L(31), "ask_id": _L(17), "draft": _L(32), "thread": _L(32), "kind": ("one", SEND_KINDS), "recipients": _I,
                   "why": _L(160)},
    "mail.sent": {"account": _L(31), "ask_id": _L(17), "draft": _L(32), "thread": _L(32), "kind": ("one", SEND_KINDS), "recipients": _I,
                  "by": ("one", SENT_BY), "rule": ("one", AUTO_RULES)},
}


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str | None:
    """What a mail event must hold beyond the payload allowlist: its key,
    anchor and payload name the same mailbox and the same act, pass or
    thread. The reason it is refused, in fixed words, or None."""
    found = KEY_RE.fullmatch(key or "")
    account = payload.get("account")
    if found is None or anchor != f"{ANCHOR_PREFIX}{found.group(1)}" or account != found.group(1):
        return "mail_key_names_another_mailbox"
    if kind == "mail.triaged":
        if found.group(2) is None or payload.get("pass") != found.group(2):
            return "mail_key_names_another_pass"
        if any(not isinstance(payload.get(k), int) or not 0 <= payload[k] < 100000 for k in ("seen", "acted", "would", "needs_you")):
            return "mail_counts_not_valid"
        return None
    if kind == "mail.acted":
        if found.group(3) is None or payload.get("act_id") != found.group(3):
            return "mail_key_names_another_act"
        if payload.get("thread") is not None and not THREAD_RE.fullmatch(str(payload["thread"])):
            return "mail_thread_not_an_id"
        if payload.get("undoes") is not None and not ACT_ID_RE.fullmatch(str(payload["undoes"])):
            return "mail_undoes_not_an_act"
        return None
    if kind == "mail.proposed":
        if found.group(6) is None or payload.get("proposal_id") != found.group(6):
            return "mail_key_names_another_proposal"
        if not THREAD_RE.fullmatch(str(payload.get("thread") or "")) or not LABEL_RE.fullmatch(str(payload.get("label") or "")):
            return "mail_proposal_not_valid"
        if not isinstance(payload.get("cases"), int) or not 1 <= payload["cases"] < 1000:
            return "mail_counts_not_valid"
        return None
    if kind in ("mail.asked", "mail.sent"):
        if kind == "mail.asked" and (found.group(7) is None or payload.get("ask_id") != found.group(7)):
            return "mail_key_names_another_ask"
        if kind == "mail.sent" and (found.group(8) is None or payload.get("draft") != found.group(8)):
            return "mail_key_names_another_draft"
        if not THREAD_RE.fullmatch(str(payload.get("thread") or "")) or not DRAFT_RE.fullmatch(str(payload.get("draft") or "")) \
                or (payload.get("ask_id") is not None and not ASK_ID_RE.fullmatch(str(payload["ask_id"]))):
            return "mail_send_not_valid"
        if payload.get("recipients") is not None and (not isinstance(payload["recipients"], int) or not 0 <= payload["recipients"] <= 100):
            return "mail_counts_not_valid"
        return None
    if found.group(5) is None or payload.get("thread") != found.group(5):
        return "mail_key_names_another_thread"
    return None


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def acted(conn, tenant_id: str, act_id: str) -> dict | None:
    """The `mail.acted` event of this act, as written: its payload, or None."""
    row = conn.execute("SELECT payload FROM event WHERE tenant_id = %s AND type = 'mail.acted' AND payload->>'act_id' = %s "
                       "ORDER BY occurred_at LIMIT 1", (tenant_id, act_id)).fetchone()
    return row[0] if row else None


def request_undo(conn, tenant_id: str, act_id: str, sub: str, now: datetime) -> tuple:
    """An owner's Undo of one act: (status, answer). Refused for an act the
    store has no record of, one on a dry run, one that is itself an undo,
    one older than UNDO_DAYS, or one already asked (the same request again)."""
    if not isinstance(act_id, str) or not ACT_ID_RE.fullmatch(act_id):
        return 400, {"error": "bad_request", "reason": "act_id"}
    found = acted(conn, tenant_id, act_id)
    if found is None:
        return 404, {"error": "not_found", "reason": "no such act"}
    if found.get("dry_run") or found.get("by") == "undo" or found.get("op") in ("label_delete", "filter_delete", "draft_create", "draft_delete"):
        return 409, {"error": "refused", "reason": "this act has no undo here"}
    held = conn.execute("SELECT id, result FROM mail_undo WHERE tenant_id = %s AND act_id = %s", (tenant_id, act_id)).fetchone()
    if held:
        return 200, {"status": held[1] or "queued", "undo_id": held[0], "again": True}
    at = conn.execute("SELECT min(occurred_at) FROM event WHERE tenant_id = %s AND type = 'mail.acted' AND payload->>'act_id' = %s",
                      (tenant_id, act_id)).fetchone()[0]
    if at is not None and now - at > timedelta(days=UNDO_DAYS):
        return 409, {"error": "refused", "reason": f"older than {UNDO_DAYS} days"}
    undo_id = "mud_" + secrets.token_hex(12)
    conn.execute("INSERT INTO mail_undo (tenant_id, id, act_id, account, requested_by, requested_at) VALUES (%s, %s, %s, %s, %s, %s)",
                 (tenant_id, undo_id, act_id, found["account"], sub, now))
    return 200, {"status": "queued", "undo_id": undo_id}


def pending(conn, tenant_id: str) -> list:
    """The Undo requests the broker has not run yet, oldest first."""
    rows = conn.execute("SELECT id, act_id, account, requested_at FROM mail_undo WHERE tenant_id = %s AND result IS NULL "
                        "ORDER BY requested_at LIMIT %s", (tenant_id, MAX_PENDING)).fetchall()
    return [{"undo_id": r[0], "act_id": r[1], "account": r[2], "requested_at": _iso(r[3])} for r in rows]


def done(conn, tenant_id: str, undo_id: str, result: str, why: str, now: datetime) -> tuple:
    if not isinstance(undo_id, str) or not UNDO_ID_RE.fullmatch(undo_id) or result not in ("done", "refused") \
            or not isinstance(why, str) or not 1 <= len(why) <= 200 or re.search(r"[\x00-\x1f\x7f]", why):
        return 400, {"error": "bad_request", "reason": "{result: done|refused, why: 1 to 200 characters}"}
    row = conn.execute("UPDATE mail_undo SET result = %s, why = %s, done_at = %s WHERE tenant_id = %s AND id = %s AND result IS NULL RETURNING id",
                       (result, why, now, tenant_id, undo_id)).fetchone()
    if row is None:
        held = conn.execute("SELECT result FROM mail_undo WHERE tenant_id = %s AND id = %s", (tenant_id, undo_id)).fetchone()
        return (404, {"error": "not_found"}) if held is None else (200, {"status": held[0], "again": True})
    return 200, {"status": result}


def proposed(conn, tenant_id: str, proposal_id: str) -> tuple:
    """The `mail.proposed` event of this proposal: (payload, when), or (None, None)."""
    row = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.proposed' AND payload->>'proposal_id' = %s "
                       "ORDER BY occurred_at LIMIT 1", (tenant_id, proposal_id)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def decide(conn, tenant_id: str, proposal_id: str, choice: str, sub: str, now: datetime) -> tuple:
    """An owner's answer to a proposal, `make` or `not_now`: (status,
    answer). Refused for a proposal the store has no record of, one older
    than PROPOSAL_DAYS, or one answered the other way already; the same
    answer again answers it again."""
    if not isinstance(proposal_id, str) or not PROPOSAL_ID_RE.fullmatch(proposal_id) or choice not in CHOICES:
        return 400, {"error": "bad_request", "reason": "{proposal_id, choice: make|not_now}"}
    found, at = proposed(conn, tenant_id, proposal_id)
    if found is None:
        return 404, {"error": "not_found", "reason": "no such proposal"}
    held = conn.execute("SELECT id, choice, result FROM mail_proposal WHERE tenant_id = %s AND proposal_id = %s", (tenant_id, proposal_id)).fetchone()
    if held:
        if held[1] != choice:
            return 409, {"error": "refused", "reason": "answered already"}
        return 200, {"status": held[2] or "queued", "decision_id": held[0], "again": True}
    if now - at > timedelta(days=PROPOSAL_DAYS):
        return 409, {"error": "refused", "reason": f"older than {PROPOSAL_DAYS} days"}
    decision_id = "mpr_" + secrets.token_hex(12)
    conn.execute("INSERT INTO mail_proposal (tenant_id, id, proposal_id, account, choice, decided_by, decided_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, decision_id, proposal_id, found["account"], choice, sub, now))
    return 200, {"status": "queued", "decision_id": decision_id}


def decisions(conn, tenant_id: str) -> list:
    """The answers to proposals the broker has not taken yet, oldest first,
    each with its proposal's thread, category, label and archive."""
    rows = conn.execute("SELECT d.id, d.proposal_id, d.account, d.choice, d.decided_at, e.payload FROM mail_proposal d "
                        "JOIN LATERAL (SELECT payload FROM event WHERE tenant_id = d.tenant_id AND type = 'mail.proposed' "
                        "AND payload->>'proposal_id' = d.proposal_id ORDER BY occurred_at LIMIT 1) e ON true "
                        "WHERE d.tenant_id = %s AND d.result IS NULL ORDER BY d.decided_at LIMIT %s", (tenant_id, MAX_PENDING)).fetchall()
    return [{"decision_id": r[0], "proposal_id": r[1], "account": r[2], "choice": r[3], "decided_at": _iso(r[4]),
             **{k: r[5].get(k) for k in ("thread", "category", "label", "archive")}} for r in rows]


def decision_done(conn, tenant_id: str, decision_id: str, result: str, why: str, now: datetime) -> tuple:
    if not isinstance(decision_id, str) or not DECISION_ID_RE.fullmatch(decision_id) or result not in ("done", "refused") \
            or not isinstance(why, str) or not 1 <= len(why) <= 200 or re.search(r"[\x00-\x1f\x7f]", why):
        return 400, {"error": "bad_request", "reason": "{result: done|refused, why: 1 to 200 characters}"}
    row = conn.execute("UPDATE mail_proposal SET result = %s, why = %s, done_at = %s WHERE tenant_id = %s AND id = %s AND result IS NULL RETURNING id",
                       (result, why, now, tenant_id, decision_id)).fetchone()
    if row is None:
        held = conn.execute("SELECT result FROM mail_proposal WHERE tenant_id = %s AND id = %s", (tenant_id, decision_id)).fetchone()
        return (404, {"error": "not_found"}) if held is None else (200, {"status": held[0], "again": True})
    return 200, {"status": result}


def asked(conn, tenant_id: str, ask_id: str) -> tuple:
    """The `mail.asked` event of this ask: (payload, when), or (None, None)."""
    row = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.asked' AND payload->>'ask_id' = %s "
                       "ORDER BY occurred_at LIMIT 1", (tenant_id, ask_id)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def ask_of_draft(conn, tenant_id: str, draft: str) -> str | None:
    """The newest ask for this draft, by the draft's id (what Gmail and the CLI show)."""
    row = conn.execute("SELECT payload->>'ask_id' FROM event WHERE tenant_id = %s AND type = 'mail.asked' AND payload->>'draft' = %s "
                       "ORDER BY occurred_at DESC LIMIT 1", (tenant_id, draft)).fetchone()
    return row[0] if row else None


def answer_send(conn, tenant_id: str, ask_id, draft, choice: str, sub: str, now: datetime) -> tuple:
    """An owner's Send or Not now on an ask, by the ask's id or the draft's:
    (status, answer). Refused for an ask the store has no record of, one
    older than ASK_DAYS, one sent already, or one answered the other way;
    the same answer again answers it again. The broker sends it, only if
    the founder's own switch for the mailbox still allows a send."""
    if choice not in SEND_CHOICES or (ask_id is None) == (draft is None) \
            or (ask_id is not None and (not isinstance(ask_id, str) or not ASK_ID_RE.fullmatch(ask_id))) \
            or (draft is not None and (not isinstance(draft, str) or not DRAFT_RE.fullmatch(draft))):
        return 400, {"error": "bad_request", "reason": "{ask_id or draft, choice: send|not_now}"}
    if draft is not None:
        ask_id = ask_of_draft(conn, tenant_id, draft)
        if ask_id is None:
            return 404, {"error": "not_found", "reason": "no ask for that draft"}
    found, at = asked(conn, tenant_id, ask_id)
    if found is None:
        return 404, {"error": "not_found", "reason": "no such ask"}
    held = conn.execute("SELECT id, choice, result FROM mail_send_ask WHERE tenant_id = %s AND ask_id = %s", (tenant_id, ask_id)).fetchone()
    if held:
        if held[1] != choice:
            return 409, {"error": "refused", "reason": "answered already"}
        return 200, {"status": held[2] or "queued", "send_id": held[0], "ask_id": ask_id, "again": True}
    if conn.execute("SELECT 1 FROM event WHERE tenant_id = %s AND type = 'mail.sent' AND payload->>'draft' = %s LIMIT 1",
                    (tenant_id, found.get("draft"))).fetchone():
        return 409, {"error": "refused", "reason": "sent already"}
    if now - at > timedelta(days=ASK_DAYS):
        return 409, {"error": "refused", "reason": f"older than {ASK_DAYS} days"}
    send_id = "msa_" + secrets.token_hex(12)
    conn.execute("INSERT INTO mail_send_ask (tenant_id, id, ask_id, account, choice, decided_by, decided_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, send_id, ask_id, found["account"], choice, sub, now))
    return 200, {"status": "queued", "send_id": send_id, "ask_id": ask_id}


def sends(conn, tenant_id: str) -> list:
    """The owners' answers to asks the broker has not carried out yet, oldest first."""
    rows = conn.execute("SELECT id, ask_id, account, choice, decided_at FROM mail_send_ask WHERE tenant_id = %s AND result IS NULL "
                        "ORDER BY decided_at LIMIT %s", (tenant_id, MAX_PENDING)).fetchall()
    return [{"send_id": r[0], "ask_id": r[1], "account": r[2], "choice": r[3], "decided_at": _iso(r[4])} for r in rows]


def send_done(conn, tenant_id: str, send_id: str, result: str, why: str, now: datetime) -> tuple:
    if not isinstance(send_id, str) or not SEND_ID_RE.fullmatch(send_id) or result not in ("done", "refused") \
            or not isinstance(why, str) or not 1 <= len(why) <= 200 or re.search(r"[\x00-\x1f\x7f]", why):
        return 400, {"error": "bad_request", "reason": "{result: done|refused, why: 1 to 200 characters}"}
    row = conn.execute("UPDATE mail_send_ask SET result = %s, why = %s, done_at = %s WHERE tenant_id = %s AND id = %s AND result IS NULL RETURNING id",
                       (result, why, now, tenant_id, send_id)).fetchone()
    if row is None:
        held = conn.execute("SELECT result FROM mail_send_ask WHERE tenant_id = %s AND id = %s", (tenant_id, send_id)).fetchone()
        return (404, {"error": "not_found"}) if held is None else (200, {"status": held[0], "again": True})
    return 200, {"status": result}


def open_asks(conn, tenant_id: str) -> list:
    """The asks of the last ASK_DAYS, newest first, each with its answer
    (`answer`: the choice and how it went) and whether it was sent."""
    offered = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.asked' "
                           "AND occurred_at > now() - make_interval(days => %s) ORDER BY occurred_at DESC LIMIT %s",
                           (tenant_id, ASK_DAYS, MAX_ASKS_SHOWN)).fetchall()
    answered = {r[0]: {"choice": r[1], "result": r[2] or "queued", "why": r[3]} for r in conn.execute(
        "SELECT ask_id, choice, result, why FROM mail_send_ask WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    sent = {r[0] for r in conn.execute("SELECT payload->>'draft' FROM event WHERE tenant_id = %s AND type = 'mail.sent' "
                                       "AND occurred_at > now() - make_interval(days => %s)", (tenant_id, ASK_DAYS + 1)).fetchall()}
    return [{"ask_id": p.get("ask_id"), "account": p.get("account"), "draft": p.get("draft"), "thread": p.get("thread"), "kind": p.get("kind"),
             "recipients": p.get("recipients"), "why": p.get("why"), "at": _iso(at), "link": f"https://mail.google.com/mail/u/0/#all/{p.get('thread')}",
             "answer": answered.get(p.get("ask_id")), "sent": p.get("draft") in sent,
             "can_send": p.get("ask_id") not in answered and p.get("draft") not in sent}
            for p, at in offered]


def view(conn, tenant_id: str) -> dict:
    """The pages' `store.mail` source: each mailbox's last pass, its acts
    newest first with whether each was undone or asked to be, and the
    founder's own corrections. Ids, codes and counts only."""
    passes = conn.execute(
        "SELECT DISTINCT ON (payload->>'account') payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.triaged' "
        "ORDER BY payload->>'account', occurred_at DESC", (tenant_id,)).fetchall()
    acts = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.acted' ORDER BY occurred_at DESC LIMIT %s",
                        (tenant_id, MAX_ACTS_SHOWN * 2)).fetchall()
    undone = {p.get("undoes") for p, _at in acts if p.get("by") == "undo" and p.get("undoes")}
    asked = {r[0]: r[1] for r in conn.execute("SELECT act_id, coalesce(result, 'queued') FROM mail_undo WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    corrected = conn.execute("SELECT count(*) FROM event WHERE tenant_id = %s AND type = 'mail.corrected' AND occurred_at > now() - interval '7 days'",
                             (tenant_id,)).fetchone()[0]
    shown = [{"act_id": p.get("act_id"), "account": p.get("account"), "op": p.get("op"), "thread": p.get("thread"), "why": p.get("why"),
              "by": p.get("by"), "dry_run": bool(p.get("dry_run")), "at": _iso(at),
              "undo": "done" if p.get("act_id") in undone else asked.get(p.get("act_id")),
              "can_undo": not p.get("dry_run") and p.get("by") != "undo" and p.get("op") not in ("label_delete", "draft_create", "draft_delete")
              and p.get("act_id") not in undone and p.get("act_id") not in asked}
             for p, at in acts if p.get("by") != "undo"][:MAX_ACTS_SHOWN]
    boxes = [{"account": p.get("account"), "at": _iso(at), "dry_run": bool(p.get("dry_run")),
              **{k: p.get(k) for k in ("seen", "acted", "would", "needs_you")}} for p, at in passes]
    offered = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.proposed' "
                           "AND occurred_at > now() - make_interval(days => %s) ORDER BY occurred_at DESC LIMIT %s",
                           (tenant_id, PROPOSAL_DAYS, MAX_PROPOSALS_SHOWN)).fetchall()
    answered = {r[0]: {"choice": r[1], "result": r[2] or "queued"} for r in conn.execute(
        "SELECT proposal_id, choice, result FROM mail_proposal WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    proposals = [{"proposal_id": p.get("proposal_id"), "account": p.get("account"), "thread": p.get("thread"), "category": p.get("category"),
                  "label": p.get("label"), "archive": bool(p.get("archive")), "cases": p.get("cases"), "why": p.get("why"), "at": _iso(at),
                  "answer": answered.get(p.get("proposal_id")), "can_decide": p.get("proposal_id") not in answered}
                 for p, at in offered]
    open_ones = sum(1 for p in proposals if p["can_decide"])
    asks = open_asks(conn, tenant_id)
    open_ones += sum(1 for a in asks if a["can_send"])
    sent_rows = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'mail.sent' ORDER BY occurred_at DESC LIMIT %s",
                             (tenant_id, MAX_ACTS_SHOWN)).fetchall()
    sent = [{"account": p.get("account"), "draft": p.get("draft"), "thread": p.get("thread"), "kind": p.get("kind"), "recipients": p.get("recipients"),
             "by": p.get("by"), "rule": p.get("rule"), "at": _iso(at)} for p, at in sent_rows]
    return {"mailboxes": boxes, "acts": shown, "count": len(shown), "needs_you": sum(b.get("needs_you") or 0 for b in boxes) + open_ones,
            "corrected_7d": corrected, "proposals": proposals, "asks": asks, "sent": sent}
