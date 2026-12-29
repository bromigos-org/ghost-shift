"""Calls someone did not agree to have noted (docs/desk.md, "Consent";
docs/decisions, "VECTOR asks before it takes notes"): Google's own notes and
transcript of such a call are never read here, by any job, ghost or desk.

VECTOR's desk asks everyone in a call with a guest before it keeps anything.
It says here, as it happens (`POST /v1/session/desk/consent`), where that
stands, in one word:

  * `asking`  someone in the call has not answered yet;
  * `part`    everyone present has agreed, or whoever had not has left: VECTOR
              kept what was said while everyone present had agreed, and its
              own notes are the call's record;
  * `nothing` someone said no, or never answered, and VECTOR left. Final.
  * `company` it asked because Google was slow to say who was there, and
              everyone turned out to be the company's own: takes `asking` back.

Meet keeps its own notes and transcript of a call when someone in it turns
them on, whatever VECTOR does, and they hold every word, also from before
anyone agreed. So for a call in any of the three states the desk (google_desk.py)
says the call took place and reads none of what Meet wrote: not as a call's
record, and not as a file in Drive. Google's files stay where Google put them.
`asking` counts as a no, so a desk that dies mid-question leaves a no behind.

A call VECTOR's desk was not in has no word here and reads as before.

Kept in the broker's state directory (`call_consent.json`): the conference
record's id, the Meet code, the word, when, and the ids of the files withheld.
No name, no title, no word of a call. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import google_desk as gd
from callpeople import CODE_RE

__all__ = ["CallConsent", "WORDS", "TAKEN_BACK", "STATE_NAME"]

WORDS = ("asking", "part", "nothing")
TAKEN_BACK = "company"
STATE_NAME = "call_consent.json"
MAX_ENTRIES = 5000
LEARN_SECONDS = 3 * 86400
SLACK = timedelta(minutes=5)      # a word said this close outside a call's times is still about it
_FILE_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")


class CallConsent:
    def __init__(self, google, state_dir: str = "", clock=time.time, find=None):
        """`find(business, code)`: the id of the conference on now with that
        code, or None (callpeople.CallPeople.live_record)."""
        self.google, self.clock, self.find = google, clock, find
        self.path = os.path.join(state_dir, STATE_NAME) if state_dir else ""
        self._lock = threading.RLock()
        self.entries: list = []
        self.broken = False
        self._load()

    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            entries = data["calls"]
            if not all(isinstance(e, dict) and isinstance(e.get("business"), str) and e.get("word") in WORDS and isinstance(e.get("at"), (int, float))
                       for e in entries):
                raise ValueError("not the file's shape")
            self.entries = entries
        except (OSError, ValueError, KeyError, TypeError):
            # Whose no was in it is not known: until a person looks, no call's Google record is read.
            self.broken = True

    def _save(self) -> bool:
        if not self.path:
            return True
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "calls": self.entries}, handle)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            return False
        return True

    def say(self, business: str, code: str, word: str) -> bool:
        """The desk's word about its live call; whether it is kept. `nothing`
        is final: no later word of the same call changes it."""
        if word not in (*WORDS, TAKEN_BACK) or not CODE_RE.fullmatch(code or ""):
            raise ValueError("not a word about a call")
        now = self.clock()
        record = self.find(business, code) if self.find is not None else None
        with self._lock:
            if self.broken:
                return False
            mine = next((e for e in reversed(self.entries) if e["business"] == business and e["code"] == code
                         and (e["record"] == record if record and e["record"] else now - e["at"] < 12 * 3600)), None)
            if word == TAKEN_BACK:
                if mine is not None and mine["word"] == "asking":
                    self.entries = [e for e in self.entries if e is not mine]
                return self._save()
            if mine is None:
                mine = {"business": business, "code": code, "record": record, "from": now, "files": []}
                self.entries = (self.entries + [mine])[-MAX_ENTRIES:]
            if mine.get("word") != "nothing":
                mine["word"] = word
            mine["record"] = mine["record"] or record
            mine["at"] = now
            return self._save()

    def of(self, folder: str, record: dict) -> str:
        """The word about a call Meet lists (its conference record), or ''
        when VECTOR's desk said none. One said while Google did not answer
        has no record's id yet: it is matched by the call's times and code,
        and a code that cannot be read counts as the same."""
        if self.broken:
            return "nothing"
        business, name = folder.split("@", 1)[0], str(record.get("name") or "").split("/")[-1]
        with self._lock:
            mine = [e for e in self.entries if e["business"] == business]
        for entry in mine:
            if entry["record"] == name:
                return entry["word"]
        loose = [e for e in mine if not e["record"]]
        if not loose or not gd._TIME_RE.fullmatch(str(record.get("startTime") or "")):
            return ""
        begin = gd._moment(record["startTime"]) - SLACK
        end = (gd._moment(record["endTime"]) if gd._TIME_RE.fullmatch(str(record.get("endTime") or ""))
               else datetime.fromtimestamp(self.clock(), timezone.utc)) + SLACK
        near = [e for e in loose if begin <= datetime.fromtimestamp(e["at"], timezone.utc) and datetime.fromtimestamp(e["from"], timezone.utc) <= end]
        if not near:
            return ""
        try:
            code = self.google._space_code(folder, record.get("space"))
        except gd.GoogleError:
            code = None
        for entry in near:
            if code is None or entry["code"] == code:
                if code is not None:
                    with self._lock:
                        entry["record"] = name
                        self._save()
                return entry["word"]
        return ""

    def withhold(self, folder: str, record: dict, files) -> None:
        """The ids of the files Meet wrote of a call with a word here."""
        name = str(record.get("name") or "").split("/")[-1]
        with self._lock:
            entry = next((e for e in self.entries if e["business"] == folder.split("@", 1)[0] and e["record"] == name), None)
            new = [f for f in files if isinstance(f, str) and _FILE_RE.fullmatch(f) and f not in entry["files"]] if entry is not None else []
            if new:
                entry["files"] = (entry["files"] + new)[:20]
                self._save()

    def withheld(self, folder: str, file_id: str) -> bool:
        """Whether a Drive file is what Meet wrote of such a call."""
        if self.broken:
            return False     # a file says nothing of which call it is; calls' records are closed (`of`)
        business = folder.split("@", 1)[0]
        with self._lock:
            return any(file_id in e["files"] for e in self.entries if e["business"] == business)

    def unlearnt(self, folder: str) -> list:
        """The conference records of the last days with a word and no file
        known yet. Meet writes a call's files within minutes of its end, so a
        call older than LEARN_SECONDS has none to learn."""
        business, since = folder.split("@", 1)[0], self.clock() - LEARN_SECONDS
        with self._lock:
            return [e["record"] for e in self.entries if e["business"] == business and e["record"] and not e["files"] and e["at"] >= since][-10:]
