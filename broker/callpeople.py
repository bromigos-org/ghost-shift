"""Who in a live call is proven to be the company's (docs/desk.md, "Who is in
the call"): for VECTOR's desk, which keeps nothing of a call until everyone
in it has agreed, and asks nobody when only the company's own people are there.

Meet's page shows the desk display names, and a name proves nothing. Google's
own list of who is in a call (`conferenceRecords.participants`) names each
signed-in person by their Google account's id. The founders' Google
connections, which this broker holds, each belong to one account: the id of
that account (OpenID's `sub`) is the id Meet lists. So a person is the
company's when their id is that of one of the company's own connections, and
never by their name. Anyone else (a guest, a phone line, someone not signed
in, or one of the company's people who has not connected Google) is not proven.

    POST /v1/session/desk/people  {"schema": 1, "code": "abc-mnop-xyz"}
         -> {"schema": 1, "read": true, "people": [{"name", "company": bool}]}
          | {"schema": 1, "read": false, "why": "<one word>"}

The ids stay in this process's memory: never in an answer, a log line or a
file. A connection signed in again, by the same person or another, is read
again at once. What cannot be read is said (`read: false`), never guessed.

Standard library only.
"""

from __future__ import annotations

import hashlib
import re
import threading
from datetime import datetime, timedelta, timezone

import google_desk as gd

__all__ = ["CallPeople", "CODE_RE", "PHONE"]

CODE_RE = re.compile(r"[a-z]{3}-[a-z]{4}-[a-z]{3}")
USERINFO = gd.USERINFO
_SUB_RE = re.compile(r"[0-9]{1,40}")
PHONE = "a phone line"
NO_NAME = "someone Meet does not name"
CALL_HOURS = 24           # a live call started at most this long ago
KEEP_SECONDS = 3.0        # one answer serves every ask this close together


class CallPeople:
    """`read(business, code)`: who is in the live call with that Meet code."""

    def __init__(self, google, monotonic=None):
        self.google = google
        self.monotonic = monotonic or google.monotonic
        self._lock = threading.Lock()
        self._ids: dict = {}       # folder -> (digest of its sign-in, the account's id)
        self._kept: dict = {}      # (business, code) -> (when, answer)

    def account_id(self, business: str, account: str) -> str:
        """The Google account behind a connection, `users/<id>` as Meet names
        it. Read once for each sign-in: a connection signed in again is read
        again, with a new token. Raises GoogleError."""
        folder = gd.account_folder(business, account)
        creds = self.google.credentials(business, account)
        if creds is None:
            raise gd.GoogleError("not_signed_in")
        digest = hashlib.sha256("\n".join(creds).encode("ascii")).hexdigest()
        with self._lock:
            held = self._ids.get(folder)
        if held and held[0] == digest:
            return held[1]
        # The token held may be the earlier sign-in's: never learn who from it.
        self.google.forget_token(folder)
        answer = self.google._call(folder, "GET", USERINFO)
        sub = answer.get("sub") if isinstance(answer, dict) else None
        if not isinstance(sub, str) or not _SUB_RE.fullmatch(sub):
            raise gd.GoogleError("account_unknown")
        with self._lock:
            self._ids[folder] = (digest, f"users/{sub}")
        return f"users/{sub}"

    def company(self, business: str) -> tuple[set, list]:
        """(the ids of the company's own connections, the accounts whose id
        could not be read). An account not marked for customer data is not
        used for anything (google_desk.py `site_for`), so not here either."""
        ids, unread = set(), []
        for account in self.google.accounts(business):
            if not self.google.signed_in(business, account):
                continue
            try:
                self.google.site_for(business, account)
                ids.add(self.account_id(business, account))
            except gd.GoogleError:
                unread.append(account)
        return ids, unread

    def _record(self, folder: str, code: str) -> str | None:
        """The conference on now with that code, as this account sees it."""
        since = datetime.fromtimestamp(self.google.clock(), timezone.utc) - timedelta(hours=CALL_HOURS)
        answer = self.google._call(folder, "GET", f"{gd.MEET}/conferenceRecords", {
            "filter": f'space.meeting_code = "{code}" AND start_time>="{since.strftime("%Y-%m-%dT%H:%M:%SZ")}"', "pageSize": "100"})
        live = [r for r in answer.get("conferenceRecords") or [] if isinstance(r, dict) and not r.get("endTime")
                and gd._RECORD_NAME_RE.fullmatch(str(r.get("name") or "")) and gd._TIME_RE.fullmatch(str(r.get("startTime") or ""))]
        return max(live, key=lambda r: r["startTime"])["name"] if live else None

    def _present(self, folder: str, record: str) -> list:
        """Everyone Meet lists as in the conference now: those with no time they left."""
        return [p for p in self._listed(folder, record) if not p.get("latestEndTime")]

    def _listed(self, folder: str, record: str) -> list:
        """Everyone Meet lists for the conference."""
        out, token = [], None
        for _page in range(gd.MEET_PAGES):
            answer = self.google._call(folder, "GET", f"{gd.MEET}/{record}/participants",
                                       {"pageSize": "100", **({"pageToken": token} if token else {})})
            listed = answer.get("participants") if isinstance(answer, dict) else None
            if not isinstance(listed, list):
                raise gd.GoogleError("no_participants")
            # One it cannot read is someone it cannot name, never nobody.
            out += [p if isinstance(p, dict) else {} for p in listed]
            token = answer.get("nextPageToken")
            if not isinstance(token, str) or not token:
                return out
        raise gd.GoogleError("too_many_participants")

    def read(self, business: str, code: str) -> dict:
        now = self.monotonic()
        with self._lock:
            held = self._kept.get((business, code))
        if held and 0 <= now - held[0] < KEEP_SECONDS:
            return held[1]
        answer = self._read(business, code)
        with self._lock:
            self._kept = {k: v for k, v in self._kept.items() if now - v[0] < KEEP_SECONDS}
            self._kept[(business, code)] = (now, answer)
        return answer

    def _read(self, business: str, code: str) -> dict:
        if business not in self.google.sites:
            return {"read": False, "why": "google_off"}
        ids, _unread = self.company(business)
        why = "not_signed_in"
        # Only the call's organiser or someone in it may read its list: each connection in turn, until one can.
        for account in self.google.accounts(business):
            folder = gd.account_folder(business, account)
            if not self.google.signed_in(business, account):
                continue
            try:
                self.google.site_for(business, account)
                record = self._record(folder, code)
                if record is None:
                    why = "no_live_call"
                    continue
                people = [self._person(p, ids) for p in self._present(folder, record)]
            except gd.GoogleError as error:
                why = error.reason[:40]
                continue
            return {"read": True, "people": people}
        return {"read": False, "why": why}

    def live_record(self, business: str, code: str) -> str | None:
        """The id of the conference on now with that code, or None."""
        for account in self.google.accounts(business) if business in self.google.sites else []:
            try:
                if self.google.signed_in(business, account) and self.google.site_for(business, account):
                    found = self._record(gd.account_folder(business, account), code)
                    if found:
                        return found.split("/", 1)[1]
            except gd.GoogleError:
                continue
        return None

    def counts(self, business: str, record: str, accounts: tuple) -> dict:
        """How many who joined a finished call are proven the company's and
        how many are not: {company, others}, or {why}. For the log: it shows
        that the ids Google gives for the connections are the ones Meet lists."""
        why = "not_signed_in"
        try:
            ids, unread = self.company(business)
            for account in accounts:
                try:
                    people = [self._person(p, ids) for p in self._listed(gd.account_folder(business, account), f"conferenceRecords/{record}")]
                except gd.GoogleError as error:
                    why = error.reason[:40]
                    continue
                proven = sum(1 for p in people if p["company"])
                return {"company": proven, "others": len(people) - proven, "connections": len(ids), "unread": len(unread)}
        except Exception as error:  # noqa: BLE001 - a line in the log, never in the way of the record's read
            why = type(error).__name__
        return {"why": why}

    @staticmethod
    def _person(entry: dict, ids: set) -> dict:
        if isinstance(entry.get("phoneUser"), dict):
            return {"name": PHONE, "company": False}
        signed = entry.get("signedinUser") if isinstance(entry.get("signedinUser"), dict) else None
        who = signed or (entry.get("anonymousUser") if isinstance(entry.get("anonymousUser"), dict) else {})
        name = gd._line(who.get("displayName"), 80)
        if not name or gd._EMAILS_IN_TEXT.search(name):
            name = NO_NAME
        return {"name": name, "company": bool(signed) and signed.get("user") in ids}
