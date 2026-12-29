"""The always-on desk's calls on GitHub's side, for the account broker
(docs/desk-always-on.md, "A call's page and memory" and "Where a call's
outputs go").

The workflow's desk gets its call's page, the earlier calls' memory and the
call's records from desk.yml's prepare and records jobs, and hands what it
made to that run's finish job. The always-on desk has no run, and the broker
may not write an issue (the events App reads issues only), so two small
trusted workflows of the control repository do that GitHub side, and this
module holds what passes between them and the desk:

  * before a call: for an offer to a service desk (deskstarter.py), the
    broker dispatches `desk-prepare.yml` with the offer's own inputs (an
    owner's signed start, or a join by the calendar). Its one job runs no
    model: scripts/desk_prepare.py makes or finds the call's page and reads
    the earlier calls' pages, exactly as desk.yml's prepare job, the call's
    records are read through the broker as desk.yml's records job reads
    them, and scripts/desk_service.py hands both to the broker
    (`POST /v1/desk/prepared`, the job's identity token). Only then is the
    offer shown to the desk; `desk_call` gives the call its page (the session
    grant's anchor), its records, its earlier calls and its brief pages;
  * after a call: the desk hands its outputs on the call's session grant
    (`POST /v1/session/desk/finished`, deskd `hand_back`); they are held here
    under a one-time id (`dsf_...`), on disk when the broker has a state
    directory, and the broker dispatches `desk-finish.yml` with that id, the
    call's date and its page. Its one job fetches them once
    (`POST /v1/desk/finished`, its identity token) and runs desk.yml's
    finish steps on them.

Everything the desk or a job sends is held to its shape here; the files are
hostile data that only scripts/desk_finish.py reads. Nothing here is a
credential. Standard library only.

On the lab's forge the same two files run as one job each (docs/desk-always-on.md,
"On the lab's forge"). Every job there can read a run's inputs, so such a run
is told the offer's id alone and asks for the rest (`POST /v1/desk/offered`).
On GitHub the fetched outputs are an artifact of the run for a day, so a finish
that failed can be run again. The forge's run has none, so the broker keeps
them until that run says it is done, and starts it again when it failed
(deskstarter.py `finish_again`).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import threading
import time

__all__ = ["DeskCalls", "parse_prepared", "parse_finished", "FINISHED_NAMES", "PREPARE_WORKFLOW", "FINISH_WORKFLOW",
           "MAX_PREPARED_BYTES", "MAX_FINISHED_BYTES", "FINISHED_ID_RE"]

PREPARE_WORKFLOW = "desk-prepare.yml"
FINISH_WORKFLOW = "desk-finish.yml"
# What desk_finish.py reads (its WANTED, MAX_FILE_BYTES): deskd's FINISHED_FILES.
FINISHED_NAMES = ("media.json", "desk.json", "tickets.json", "call-notes.md", "live.json")
MAX_FILE_BYTES = 256 * 1024
# Five files of 256 KiB in base64, and the JSON around them.
MAX_FINISHED_BYTES = 5 * (MAX_FILE_BYTES * 4 // 3 + 8) + 4096
MAX_RECORDS = 7
MAX_RECORD_CHARS = 400_000            # what deskd writes of one record (call_files)
MAX_RECORDS_CHARS = 900 * 1024        # desk_records.py MAX_TOTAL_CHARS
MAX_CALL_CHARS = 256 * 1024           # the call's page and memory, without its records
# The company's own files the desk reads, which its image does not carry (one image serves every company):
# who directs VECTOR and how it speaks, the lab's model and gateway, how the company files tickets.
SETTINGS_FILES = ("desk.yml", "business.yml", "tracker.md")
MAX_SETTINGS_CHARS = 256 * 1024
MAX_PREPARED_BYTES = (MAX_RECORDS_CHARS + MAX_SETTINGS_CHARS) * 2 + MAX_CALL_CHARS + 16384   # JSON escapes, at worst about double
HOLD_SECONDS = 24 * 3600              # held outputs the finish job did not fetch are dropped after a day
CALL_SECONDS = 8 * 3600               # a call's page is remembered past its cap (5 h) for its outputs
PREPARED_SECONDS = 6 * 3600           # a prepared offer not taken is dropped
MAX_HELD = 32
FINISHED_ID_RE = re.compile(r"dsf_[0-9a-f]{24}")
OFFER_RE = re.compile(r"ds[rj]_[0-9a-f]{24}")
DATE_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
VIEW_RE = re.compile(r"https://[a-z0-9.-]{1,200}(:[0-9]{1,5})?")
_FILE_NAME = "desk-calls.json"
_OPEN_NAME = "desk-open.json"
_HELD_DIR = "desk-finished"


def _plain(value, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def parse_prepared(data, repository: str, repository_id: str, forge: str = "") -> tuple:
    """The prepare job's body held to its shape: ({offer, call, records, settings}, None)
    or (None, why). `call` is what deskd's `call_files` reads: the page
    (issue, url, anchor, which must be the business's own control
    repository's), the live view, the earlier calls, the brief pages and
    the prepare job's problems; `records` each {date, text}; `settings`
    the company's own SETTINGS_FILES as text, desk.yml always among them.
    `forge`: the address of the lab's forge when the job ran there. Such a
    job can't know the repository's id on GitHub, by which the sessions know
    it, so the anchor and the address are put together here, never taken
    from it; `place` then says where the page is, for the finish job."""
    if not isinstance(data, dict) or set(data) - {"schema", "offer", "call", "records", "settings"} or data.get("schema") != 1:
        return None, "shape"
    settings = data.get("settings")
    if (not isinstance(settings, dict) or set(settings) - set(SETTINGS_FILES) or not settings.get("desk.yml")
            or not all(isinstance(t, str) for t in settings.values()) or sum(map(len, settings.values())) > MAX_SETTINGS_CHARS):
        return None, "settings"
    offer, call, records = data.get("offer"), data.get("call"), data.get("records", [])
    if not isinstance(offer, str) or not OFFER_RE.fullmatch(offer):
        return None, "offer"
    if not isinstance(call, dict):
        return None, "call"
    date, issue = call.get("date"), call.get("issue")
    if not isinstance(date, str) or not DATE_RE.fullmatch(date):
        return None, "date"
    if isinstance(issue, bool) or not isinstance(issue, int) or not 1 <= issue < 10 ** 10:
        return None, "issue"
    anchor = f"github:{repository_id}#{issue}"
    if call.get("anchor") not in (("", None) if forge else (anchor,)):
        return None, "anchor"
    url = f"{forge or 'https://github.com'}/{repository}/issues/{issue}"
    if not forge and call.get("url") not in (url, "", None):
        return None, "url"
    view = call.get("view") if isinstance(call.get("view"), str) and VIEW_RE.fullmatch(call["view"]) else ""
    earlier = []
    for item in call.get("earlier") or []:
        if not isinstance(item, dict) or not isinstance(item.get("date"), str) or not DATE_RE.fullmatch(item["date"]):
            continue
        number = item.get("issue")
        earlier.append({"date": item["date"], **({"issue": number} if isinstance(number, int) and not isinstance(number, bool) else {}),
                        "items": [i for i in item.get("items") or [] if isinstance(i, dict)][:60],
                        "decisions": [_plain(d, 400) for d in item.get("decisions") or [] if isinstance(d, str) and d.strip()][:50]})
    brief = []
    for page in call.get("brief") or []:
        if isinstance(page, dict) and isinstance(page.get("file"), str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", page["file"]) \
                and isinstance(page.get("title"), str) and page["title"].strip():
            order = page.get("order") if isinstance(page.get("order"), int) and not isinstance(page.get("order"), bool) else 99
            brief.append({"file": page["file"], "title": _plain(page["title"], 120), "demo": page.get("demo") is True, "order": order})
    problems = [_plain(p, 300) for p in call.get("problems") or [] if isinstance(p, str) and p.strip()][:10]
    held = {"date": date, "issue": issue, "url": url, "anchor": anchor, "repo": repository, "view": view, **({"place": "forge"} if forge else {}),
            "earlier": earlier[:12], "brief": brief[:6], "problems": problems}
    if len(json.dumps(held)) > MAX_CALL_CHARS:
        return None, "too_large"
    if not isinstance(records, list) or len(records) > MAX_RECORDS:
        return None, "records"
    kept, total, seen = [], 0, set()
    for record in records:
        if not isinstance(record, dict) or set(record) - {"date", "text"}:
            return None, "records"
        when, text = record.get("date"), record.get("text")
        if not isinstance(when, str) or not DATE_RE.fullmatch(when) or not isinstance(text, str) or not text.strip():
            return None, "records"
        if when > date or when in seen:
            continue
        text = text[:MAX_RECORD_CHARS]
        if total + len(text) > MAX_RECORDS_CHARS:
            continue
        seen.add(when)
        total += len(text)
        kept.append({"date": when, "text": text})
    kept.sort(key=lambda r: r["date"], reverse=True)
    return {"offer": offer, "call": held, "records": kept, "settings": dict(settings)}, None


def parse_finished(data) -> tuple:
    """The desk's outputs (deskd `hand_back`: {"schema": 1, "files": {name:
    base64}}) held to the names and sizes desk_finish.py reads: (files as
    {name: base64}, None) or (None, why). A file it does not know is dropped,
    never refused, so a newer desk's extra file costs nothing."""
    if not isinstance(data, dict) or set(data) - {"schema", "files"} or data.get("schema") != 1 or not isinstance(data.get("files"), dict):
        return None, "shape"
    files = {}
    for name, value in data["files"].items():
        if name not in FINISHED_NAMES:
            continue
        if not isinstance(value, str) or len(value) > MAX_FILE_BYTES * 4 // 3 + 8:
            return None, f"too_large:{name}"
        try:
            raw = base64.b64decode(value.encode("ascii"), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            return None, f"not_base64:{name}"
        if not 0 < len(raw) <= MAX_FILE_BYTES:
            continue
        files[name] = base64.b64encode(raw).decode("ascii")
    return files, None


class DeskCalls:
    """What passes between the always-on desk and its two workflows: the
    prepared offers (memory), the calls taken (business, run, attempt ->
    their page and date) and the outputs held for the finish job (both on
    disk under `state_dir` when there is one, so a broker restart in the
    middle of a call or before the finish job keeps them)."""

    def __init__(self, state_dir: str = "", clock=time.time, log=None):
        self.clock = clock
        self.log = log or (lambda **fields: None)
        self.lock = threading.Lock()
        self.prepared: dict = {}     # offer id -> {business, call, records, at}
        self.calls: dict = {}        # "business/run/attempt" -> {date, issue, at, held?, handed?}
        self.held: dict = {}         # dsf_ id -> {business, key, date, issue, files, at, place?, run?, started?, tries?}
        self.open: dict = {}         # the owners' starts a broker before this one had offered (deskstarter.py `_keep`): request id -> business
        self.directory = os.path.join(state_dir, _HELD_DIR) if state_dir else ""
        if self.directory:
            self._load()

    # ---- before the call

    def prepare(self, business: str, prepared: dict) -> None:
        with self.lock:
            self._expire()
            self.prepared[prepared["offer"]] = {"business": business, "call": prepared["call"], "records": prepared["records"],
                                                "settings": prepared["settings"], "at": self.clock()}

    def take_prepared(self, business: str, offer: str) -> dict | None:
        """The offer's page and memory, once, for the business that prepared it."""
        with self.lock:
            found = self.prepared.get(offer)
            if found is None or found["business"] != business:
                return None
            del self.prepared[offer]
            return found

    # ---- the call

    def started(self, business: str, run_id: str, attempt: str, date: str, issue: int, place: str = "") -> None:
        """`place`: `forge` when the call's page is on the lab's forge: its finish job has to run where the page is."""
        with self.lock:
            self._expire()
            self.calls[f"{business}/{run_id}/{attempt}"] = {"date": date, "issue": issue, "at": self.clock(), **({"place": place} if place else {})}
            self._save_calls()

    def call_of(self, business: str, run_id: str, attempt: str) -> dict | None:
        with self.lock:
            found = self.calls.get(f"{business}/{run_id}/{attempt}")
            return dict(found) if found else None

    # ---- after the call

    def hold(self, business: str, run_id: str, attempt: str, files: dict) -> tuple:
        """Keep the call's outputs for its finish job: (id, call) or (None,
        why). The same call handing again before the finish job fetched them
        (a retry) gets the same id with the newer files; after it fetched
        them, `handed`."""
        key = f"{business}/{run_id}/{attempt}"
        with self.lock:
            self._expire()
            call = self.calls.get(key)
            if call is None:
                return None, "not_a_call"
            if call.get("handed"):
                return None, "handed"
            fid = call.get("held") if call.get("held") in self.held else None
            if fid is None:
                if len(self.held) >= MAX_HELD:
                    return None, "full"
                fid = "dsf_" + secrets.token_hex(12)
            entry = {"business": business, "key": key, "date": call["date"], "issue": call["issue"], "files": files, "at": self.clock(),
                     **({"place": call["place"]} if call.get("place") else {})}
            self.held[fid] = entry
            call["held"] = fid
            self._write_held(fid, entry)
            self._save_calls()
            return fid, dict(call)

    def take_held(self, business: str, fid: str, forge_run: int = 0) -> dict | None:
        """The held outputs for the business's own finish job: once, on GitHub.
        `forge_run`: a run on the lab's forge, for a call whose page is there.
        They stay until it says it is done (`done`), and go to the run started
        last alone, so two never write one call down side by side."""
        with self.lock:
            found = self.held.get(fid)
            if found is None or found["business"] != business or not self._its(found, forge_run):
                return None
            if forge_run and not found.get("run"):
                found["run"] = forge_run            # the forge gave no number at its start: this is it
                self._write_held(fid, found)
            call = self.calls.get(found["key"])
            if call is not None:
                call["handed"] = True
                if not forge_run:
                    call.pop("held", None)
            if not forge_run:
                del self.held[fid]
                self._remove_held(fid)
            self._save_calls()
            return dict(found)

    @staticmethod
    def _its(found: dict, forge_run: int) -> bool:
        return found.get("run") in (None, 0, forge_run) if forge_run and found.get("place") == "forge" else not forge_run and found.get("place") != "forge"

    def running(self, fid: str, run: int, again: bool = False) -> None:
        """Its finish was started on the lab's forge as this run (0: about to be, or its number isn't known)."""
        with self.lock:
            entry = self.held.get(fid)
            if entry is not None:
                entry.update(run=run, started=self.clock(), tries=int(entry.get("tries") or 0) + (1 if again else 0))
                self._write_held(fid, entry)

    def unfinished(self, business: str) -> list:
        """What the forge's finish runs of this business haven't said they are done with: [(id, {date, issue, run, started, tries})].
        `run` 0: started, but the forge gave no number and no run has asked for it yet."""
        with self.lock:
            self._expire()
            return [(fid, {k: e.get(k) or 0 for k in ("date", "issue", "run", "started", "tries")}) for fid, e in self.held.items()
                    if e["business"] == business and e.get("place") == "forge" and (e.get("run") or e.get("tries"))]

    def done(self, business: str, fid: str, forge_run: int) -> bool:
        """The forge's finish run wrote the call down: its outputs go."""
        with self.lock:
            found = self.held.get(fid)
            if not forge_run or found is None or found["business"] != business or not self._its(found, forge_run):
                return False
            del self.held[fid]
            self._remove_held(fid)
            call = self.calls.get(found["key"])
            if call is not None:
                call["handed"] = True
                call.pop("held", None)
            self._save_calls()
            return True

    # ---- keeping

    def _expire(self) -> None:
        now = self.clock()
        for offer in [o for o, p in self.prepared.items() if now - p["at"] > PREPARED_SECONDS]:
            del self.prepared[offer]
        for fid in [f for f, h in self.held.items() if now - h["at"] > HOLD_SECONDS]:
            self.log(event="desk_calls", result="dropped", business=self.held[fid]["business"], finished=fid, reason="not_fetched")
            del self.held[fid]
            self._remove_held(fid)
        for key in [k for k, c in self.calls.items() if now - c["at"] > CALL_SECONDS + HOLD_SECONDS]:
            del self.calls[key]

    def _path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    def _write(self, name: str, data: dict) -> None:
        if not self.directory:
            return
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            tmp = self._path(name + ".tmp")
            descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"))
            os.replace(tmp, self._path(name))
        except OSError as error:
            self.log(event="desk_calls", result="not_kept", reason=type(error).__name__)

    def keep_open(self, offers: dict) -> None:
        with self.lock:
            if offers != self.open:
                self.open = dict(offers)
                self._write(_OPEN_NAME, {"schema": 1, "open": self.open})

    def _save_calls(self) -> None:
        self._write(_FILE_NAME, {"schema": 1, "calls": self.calls})

    def _write_held(self, fid: str, entry: dict) -> None:
        self._write(f"{fid}.json", entry)

    def _remove_held(self, fid: str) -> None:
        if self.directory:
            try:
                os.remove(self._path(f"{fid}.json"))
            except OSError:
                pass

    def _load(self) -> None:
        try:
            names = os.listdir(self.directory)
        except OSError:
            return
        for name in names:
            try:
                with open(self._path(name), encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            if name == _FILE_NAME and isinstance(data, dict) and isinstance(data.get("calls"), dict):
                for key, call in data["calls"].items():
                    if isinstance(call, dict) and isinstance(call.get("date"), str) and isinstance(call.get("issue"), int) \
                            and isinstance(call.get("at"), (int, float)):
                        self.calls[key] = call
            elif name == _OPEN_NAME and isinstance(data, dict) and isinstance(data.get("open"), dict):
                self.open = {rid: business for rid, business in data["open"].items() if OFFER_RE.fullmatch(rid) and isinstance(business, str)}
            elif FINISHED_ID_RE.fullmatch(name[:-5] if name.endswith(".json") else "") and isinstance(data, dict):
                files, _why = parse_finished({"schema": 1, "files": data.get("files")})
                if files is not None and isinstance(data.get("business"), str) and isinstance(data.get("issue"), int) \
                        and isinstance(data.get("date"), str) and isinstance(data.get("at"), (int, float)):
                    self.held[name[:-5]] = {"business": data["business"], "key": str(data.get("key") or ""), "date": data["date"],
                                            "issue": data["issue"], "files": files, "at": data["at"],
                                            **({"place": "forge"} if data.get("place") == "forge" else {}),
                                            **{k: data[k] for k in ("run", "started", "tries") if isinstance(data.get(k), (int, float)) and not isinstance(data[k], bool)}}
        with self.lock:
            self._expire()
