"""What the lead's mail keeper did, into the session store, and the
founders' Undo back out (docs/mail.md, "In the store"; mail slices 3 and 6).

The account broker writes, as the relay writer, in each mailbox's own
standing session `mail:<account>` (sessions/mailstore.py):

- `mail.acted` for every reversible act the mail desk did (the act's id, the
  thread's id, its reverse, why in the keeper's fixed words), and for each
  act a dry run only would have done (`dry_run`), from the keeper's report;
- `mail.triaged` for each pass's counts, from the keeper's report.

- `mail.acted` for each reply draft the desk made (`draft_create`), so the
  founder sees on the mailbox page which thread has a draft waiting;
- `mail.asked` for each send waiting on the founder's tap (the founder's
  send switch is `ask`, or `auto` with no rule holding), and `mail.sent` for
  each send, by the founder's tap or by `auto` under a rule he listed.

And it takes the founders' Undo requests from the store (GET /v1/mail/undo,
every UNDO_EVERY_SECONDS), runs each act's stored reverse on the mail desk
(`undo`), writes that as a `mail.acted` of its own (`by: undo`, `undoes`)
and tells the store how it went (POST /v1/mail/undo/{id}/done); and the
founders' Send or Not now on an ask (GET /v1/mail/sends), which it carries
out on the desk (`answer_ask`), writes as `mail.sent`, and reports (POST
/v1/mail/sends/{id}/done). The store
executes nothing. Never a subject, a body, a name or an address: ids, codes
and counts. Standard library only.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone

__all__ = ["MailLedger", "check_why", "UNDO_EVERY_SECONDS", "MAX_WOULD"]

UNDO_EVERY_SECONDS = 30.0
MAX_WOULD = 50
TIMEOUT = 20.0
_WHY_RE = re.compile(r"[A-Za-z0-9 ,.;:'()&/+-]{1,160}")
_ACCOUNT_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
_THREAD_RE = re.compile(r"[0-9a-f]{8,32}")
_PASS_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_HISTORY_RE = re.compile(r"[0-9]{1,20}")
_PROPOSAL_RE = re.compile(r"p[0-9a-f]{16}")
_DECISION_RE = re.compile(r"mpr_[0-9a-f]{24}")
_SEND_ID_RE = re.compile(r"msa_[0-9a-f]{24}")
_LABEL_RE = re.compile(r"Ghosts/[A-Za-z0-9][A-Za-z0-9 _.&-]{0,49}")
FILTERED = ("fyi", "receipt", "notification", "newsletter")
MAX_PROPOSALS = 20


def check_why(value) -> str:
    """The keeper's reason for an act, in its fixed words: '' for none, else
    plain words of at most 160 characters, never a control or an address."""
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not _WHY_RE.fullmatch(value) or "@" in value:
        raise ValueError("why: plain words, at most 160 characters")
    return value


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class MailLedger:
    """The mail keeper's record in the store, through the broker's relay
    writer (`relay`: broker.SessionsRelay), and the Undo pickup."""

    def __init__(self, relay, desk, log=lambda **f: None, clock=time.time):
        self.relay, self.desk, self.log, self.clock = relay, desk, log, clock
        self._stop = threading.Event()

    # -- out to the store

    def _session(self, account: str) -> dict:
        return {"anchor": f"mail:{account}", "kind": "mail", "title": f"Mailbox {account}"}

    def _append(self, business: str, events: list) -> str:
        """The store's receipts' words for `events`, or the reason none came."""
        if not self.relay.url or not events:
            return "no_relay" if not self.relay.url else "nothing"
        token = self.relay.token()
        if token is None:
            return "no_writer_token"
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "agent-broker"}
        body = json.dumps({"schema": 1, "events": events}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = self.relay.send(self.relay.url, headers, body, TIMEOUT)
        except Exception as error:   # noqa: BLE001 - a store that is away is a log line, never a failed act
            return type(error).__name__[:40]
        try:
            receipts = json.loads(raw).get("receipts") or [] if status in (200, 409) else []
        except (ValueError, AttributeError):
            return "store_answer_not_json"
        return ",".join(sorted({str(r.get("status")) + (":" + str(r.get("reason"))[:40] if r.get("status") == "refused" else "")
                                for r in receipts if isinstance(r, dict)})) or f"http_{status}"

    def _acted(self, account: str, act_id: str, op: str, thread, reverse: str, why: str, by: str, dry_run: bool = False, undoes: str = "") -> dict:
        payload = {"account": account, "act_id": act_id, "op": op, "thread": thread, "reverse": reverse, "why": why or None, "by": by,
                   "dry_run": dry_run, "undoes": undoes or None}
        return {"type": "mail.acted", "session": self._session(account), "occurred_at": _iso(self.clock()), "actor": {"kind": "system", "id": "broker"},
                "source": {"adapter": "mail", "key": f"mail/{account}/acted/{act_id}"}, "class": "index",
                "payload": {k: v for k, v in payload.items() if v is not None}}

    def acted(self, business: str, answer: dict, op: str, why: str = "") -> str:
        """A reversible act the desk did, as its answer says (act id, account,
        thread, reverse): one `mail.acted` by the keeper."""
        return self._append(business, [self._acted(answer["account"], answer["act_id"], op, answer.get("thread_id"), answer["reverse"], why, "keeper")])

    def _event(self, kind: str, account: str, key: str, payload: dict) -> dict:
        return {"type": kind, "session": self._session(account), "occurred_at": _iso(self.clock()), "actor": {"kind": "system", "id": "broker"},
                "source": {"adapter": "mail", "key": f"mail/{account}/{key}"}, "class": "index",
                "payload": {"account": account, **{k: v for k, v in payload.items() if v is not None}}}

    def drafted(self, business: str, answer: dict, why: str = "") -> str:
        """A reply draft the desk made: one `mail.acted` (`draft_create`), so
        the mailbox page shows the thread with a draft waiting."""
        act_id = "a" + secrets.token_hex(8)
        return self._append(business, [self._event("mail.acted", answer["account"], f"acted/{act_id}", {
            "act_id": act_id, "op": "draft_create", "thread": answer.get("thread_id"), "reverse": "draft_delete", "why": why or None,
            "by": "keeper", "dry_run": False})])

    def send_requested(self, business: str, answer: dict) -> str:
        """The desk's answer to the keeper's `send_request`: an ask waiting on
        the founder (`mail.asked`), or a send `auto` made (`mail.sent`)."""
        account = answer["account"]
        if answer.get("asked"):
            return self._append(business, [self._event("mail.asked", account, f"asked/{answer['ask_id']}", {
                "ask_id": answer["ask_id"], "draft": answer["draft_id"], "thread": answer["thread_id"], "kind": answer["kind"],
                "recipients": answer["recipients"], "why": answer.get("why")})])
        if answer.get("sent"):
            return self.sent(business, answer)
        return "nothing"

    def sent(self, business: str, answer: dict) -> str:
        account = answer["account"]
        return self._append(business, [self._event("mail.sent", account, f"sent/{answer['draft_id']}", {
            "ask_id": answer.get("ask_id"), "draft": answer["draft_id"], "thread": answer["thread_id"], "kind": answer["kind"],
            "recipients": answer.get("recipients"), "by": answer["by"], "rule": answer.get("rule")})])

    def sends_once(self, business: str) -> list:
        """The founders' answers to asks (Send or Not now), carried out on the
        desk and told back to the store: [result words]."""
        out = []
        status, answer = self._store("GET", "/v1/mail/sends", business)
        if status != 200 or not isinstance(answer, dict):
            return out
        for request in (answer.get("sends") or [])[:50]:
            send_id, ask_id, account, choice = (request.get(k) for k in ("send_id", "ask_id", "account", "choice"))
            if not isinstance(send_id, str) or not _SEND_ID_RE.fullmatch(send_id) or not all(isinstance(v, str) for v in (ask_id, account, choice)):
                continue
            try:
                done = self.desk.answer_ask(business, account, ask_id, choice)
                if done.get("sent"):
                    self.sent(business, done)
                result, why = "done", "sent" if done.get("sent") else "not now: the draft stays in Gmail"
            except Exception as error:   # noqa: BLE001 - one refusal never stops the others; the store hears why
                result, why = "refused", (str(getattr(error, "why", "") or getattr(error, "reason", "") or type(error).__name__))[:200]
            self._store("POST", f"/v1/mail/sends/{send_id}/done", business, {"result": result, "why": why or result})
            self.log(time=_iso(self.clock()), event="mail_send", result=result, business=business, account=account, ask=ask_id, choice=choice)
            out.append(result)
        return out

    def corrected(self, business: str, answer: dict) -> str:
        """The founder's own moves in Gmail that took back a keeper's act, as
        `mail_changes` found them (mail_desk.py `_corrections`): one
        `mail.corrected` each, keyed by its history record and thread."""
        events = []
        for box in answer.get("mailboxes") or [answer]:
            account = box.get("account") if isinstance(box, dict) else None
            if not isinstance(account, str) or not _ACCOUNT_RE.fullmatch(account):
                continue
            for item in box.get("corrections") or []:
                thread, did, history = item.get("thread_id"), item.get("did"), item.get("history")
                if not (isinstance(thread, str) and _THREAD_RE.fullmatch(thread) and isinstance(history, str) and _HISTORY_RE.fullmatch(history)
                        and isinstance(did, str)):
                    continue
                events.append({"type": "mail.corrected", "session": self._session(account), "occurred_at": _iso(self.clock()),
                               "actor": {"kind": "system", "id": "broker"}, "source": {"adapter": "mail", "key": f"mail/{account}/corrected/{history}/{thread}"},
                               "class": "index", "payload": {"account": account, "thread": thread, "did": did}})
        return self._append(business, events) if events else "nothing"

    def report(self, business: str, data: dict) -> tuple:
        """The keeper's report of one pass: its counts (`mail.triaged`) and
        the acts a dry run would have done (`mail.acted`, `dry_run`), each on
        a thread handed to the keeper. (status, answer)."""
        account, stamp, counts, would = data.get("account"), data.get("pass"), data.get("counts"), data.get("would", [])
        proposals = data.get("proposals", [])
        if not isinstance(account, str) or not _ACCOUNT_RE.fullmatch(account) or not isinstance(stamp, str) or not _PASS_RE.fullmatch(stamp) \
                or not isinstance(counts, dict) or set(counts) - {"seen", "acted", "would", "needs_you"} \
                or not all(isinstance(counts.get(k), int) and not isinstance(counts.get(k), bool) and 0 <= counts[k] < 100000
                           for k in ("seen", "acted", "would", "needs_you")) \
                or not isinstance(would, list) or len(would) > MAX_WOULD or not isinstance(data.get("dry_run"), bool) \
                or not isinstance(proposals, list) or len(proposals) > MAX_PROPOSALS:
            return 400, {"error": "bad_request", "reason": "{schema: 1, account, pass, dry_run, counts: {seen, acted, would, needs_you}, would: []}"}
        if account not in self.desk.mailboxes(business):
            return 422, {"error": "refused", "why": "account: not a mailbox this business reads"}
        events = [{"type": "mail.triaged", "session": self._session(account), "occurred_at": _iso(self.clock()), "actor": {"kind": "system", "id": "broker"},
                   "source": {"adapter": "mail", "key": f"mail/{account}/triaged/{stamp}"}, "class": "index",
                   "payload": {"account": account, "pass": stamp, "dry_run": data["dry_run"], **counts}}]
        for item in would:
            op, thread = item.get("op") if isinstance(item, dict) else None, item.get("thread_id") if isinstance(item, dict) else None
            if op not in self.desk.REVERSE_OPS or not isinstance(thread, str) or not _THREAD_RE.fullmatch(thread) or not self.desk.handed(business, account, thread):
                return 422, {"error": "refused", "why": "would: an act of the desk on a thread handed to the keeper"}
            try:
                why = check_why(item.get("why"))
            except ValueError as problem:
                return 422, {"error": "refused", "why": str(problem)}
            act_id = "a" + secrets.token_hex(8)
            events.append(self._acted(account, act_id, op, thread, self.desk.REVERSE_OPS[op], why, "keeper", dry_run=True))
        for item in proposals:
            # The keeper's "Make this a filter?": the thread it came from, never the sender's address.
            item = item if isinstance(item, dict) else {}
            if set(item) - {"proposal_id", "thread_id", "category", "label", "archive", "cases", "why"} \
                    or not _PROPOSAL_RE.fullmatch(str(item.get("proposal_id"))) or item.get("category") not in FILTERED \
                    or not _LABEL_RE.fullmatch(str(item.get("label"))) or not isinstance(item.get("archive"), bool) \
                    or not isinstance(item.get("cases"), int) or isinstance(item.get("cases"), bool) or not 1 <= item["cases"] < 1000 \
                    or not isinstance(item.get("thread_id"), str) or not _THREAD_RE.fullmatch(item["thread_id"]) \
                    or not self.desk.handed(business, account, item["thread_id"]):
                return 422, {"error": "refused", "why": "proposals: a filter for a thread handed to the keeper, its category, Ghosts/ label and cases"}
            try:
                why = check_why(item.get("why"))
            except ValueError as problem:
                return 422, {"error": "refused", "why": str(problem)}
            events.append({"type": "mail.proposed", "session": self._session(account), "occurred_at": _iso(self.clock()),
                           "actor": {"kind": "system", "id": "broker"}, "source": {"adapter": "mail", "key": f"mail/{account}/proposed/{item['proposal_id']}"},
                           "class": "index", "payload": {"account": account, "proposal_id": item["proposal_id"], "thread": item["thread_id"],
                                                         "category": item["category"], "label": item["label"], "archive": item["archive"],
                                                         "cases": item["cases"], **({"why": why} if why else {})}})
        words = self._append(business, events)
        return 200, {"schema": 1, "store": words, "events": len(events)}

    # -- Undo, from the store

    def _store(self, method: str, path: str, business: str, body: dict | None = None) -> tuple:
        token = self.relay.token()
        if not self.relay.url or token is None:
            return 0, None
        base = self.relay.url.rsplit("/v1/", 1)[0]
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "application/json", "User-Agent": "agent-broker"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("ascii")
        try:
            status, raw = self.relay.send(base + path, headers, data, TIMEOUT, method=method)
        except Exception:   # noqa: BLE001
            return 0, None
        try:
            return status, json.loads(raw)
        except (ValueError, TypeError):
            return status, None

    def decisions(self, business: str, done: list) -> tuple:
        """The owners' answers to the keeper's proposals: first how the ones
        it took went (`done`: {decision_id, result, why}, to the store), then
        the ones not taken yet, for this business's mailboxes. (status, answer)."""
        if not isinstance(done, list) or len(done) > 50:
            return 400, {"error": "bad_request", "reason": "{schema: 1, done: [{decision_id, result: done|refused, why}]}"}
        told = 0
        for item in done:
            decision_id = item.get("decision_id") if isinstance(item, dict) else None
            result, why = (item.get("result"), item.get("why")) if isinstance(item, dict) else (None, None)
            if not isinstance(decision_id, str) or not _DECISION_RE.fullmatch(decision_id) or result not in ("done", "refused"):
                return 400, {"error": "bad_request", "reason": "done: {decision_id, result: done|refused, why}"}
            try:
                why = check_why(why) or result
            except ValueError as problem:
                return 422, {"error": "refused", "why": str(problem)}
            status, _answer = self._store("POST", f"/v1/mail/decisions/{decision_id}/done", business, {"result": result, "why": why})
            told += 1 if status == 200 else 0
        status, answer = self._store("GET", "/v1/mail/decisions", business)
        if status != 200 or not isinstance(answer, dict):
            return 502, {"error": "unavailable", "reason": "store", "told": told}
        boxes = set(self.desk.mailboxes(business))
        keep = ("decision_id", "proposal_id", "account", "choice", "thread", "category", "label", "archive")
        found = [{k: d.get(k) for k in keep} for d in (answer.get("decisions") or [])[:50]
                 if isinstance(d, dict) and d.get("account") in boxes and d.get("choice") in ("make", "not_now")]
        return 200, {"schema": 1, "decisions": found, "told": told}

    def undo_once(self, businesses) -> dict:
        """Each business's Undo requests run: {business: [result words]}."""
        out = {}
        for business in businesses:
            if not self.desk.on(business):
                continue
            status, answer = self._store("GET", "/v1/mail/undo", business)
            if status != 200 or not isinstance(answer, dict):
                continue
            for request in (answer.get("undo") or [])[:50]:
                undo_id, act_id, account = request.get("undo_id"), request.get("act_id"), request.get("account")
                if not all(isinstance(v, str) for v in (undo_id, act_id, account)):
                    continue
                try:
                    done = self.desk.act(business, "undo", {"act_id": act_id, "account": account, "key": f"undo/{undo_id}"})
                    record = self._acted(account, "a" + secrets.token_hex(8), self.desk.REVERSE_OPS[done["undone"]], done.get("thread_id"),
                                         done["undone"], "undone by its owner", "undo", undoes=act_id)
                    self._append(business, [record])
                    result, why = "done", f"undone: {done['undone']}"
                except Exception as error:   # noqa: BLE001 - one refusal never stops the others; the store hears why
                    result, why = "refused", (str(getattr(error, "why", "") or getattr(error, "reason", "") or type(error).__name__))[:200]
                self._store("POST", f"/v1/mail/undo/{undo_id}/done", business, {"result": result, "why": why or result})
                out.setdefault(business, []).append(result)
            # The founder's Send or Not now on an ask: carried out here, never by the keeper.
            sends = self.sends_once(business)
            if sends:
                out.setdefault(business, []).extend(sends)
            # An owner answered a proposal: the waiting keeper looks now (it takes them itself).
            status, answer = self._store("GET", "/v1/mail/decisions", business)
            if status == 200 and isinstance(answer, dict) and answer.get("decisions"):
                self.desk.nudge(business)
        return out

    def _loop(self, businesses) -> None:
        while True:
            try:
                result = self.undo_once(businesses)
                if result:
                    self.log(time=_iso(self.clock()), event="mail_undo", result="ran", businesses=result)
            except Exception as error:   # noqa: BLE001 - the loop keeps going
                self.log(time=_iso(self.clock()), event="mail_undo", result="failed", reason=type(error).__name__)
            if self._stop.wait(UNDO_EVERY_SECONDS):
                return

    def start(self, businesses) -> None:
        threading.Thread(target=self._loop, args=(tuple(businesses),), name="mail-undo", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
