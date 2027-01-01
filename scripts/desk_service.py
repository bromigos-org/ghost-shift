#!/usr/bin/env python3
"""The always-on desk's two trusted workflows (docs/desk-always-on.md, "A
call's page and memory" and "Where a call's outputs go"; the broker's
deskcalls.py). No model runs in either; each asks GitHub for one identity
token per broker call, made out to the broker, which checks it is that
workflow of this business's control repository.

  seal      desk-prepare.yml's prepare job, after scripts/desk_prepare.py made
            or found the call's page and wrote DESK_IN/calls/call.json: that
            file in the job's sealed file (agentlib/sealed.py) for the offer job.
  prepared  desk-prepare.yml's offer job, with the sealed call.json: the call's records
            for the dates it asked (the same reads as desk.yml's records job,
            scripts/desk_records.py), each as the desk reads it
            (`record_text`), then the page, the memory and the records to the
            broker (`POST /v1/desk/prepared`) for the offer DESK_OFFER. The
            broker shows the call to the desk only then. Records are never
            job outputs or log lines: the founders' words.
  finished  desk-finish.yml's fetch job: the call's outputs the desk handed
            back, fetched once (`POST /v1/desk/finished`, DESK_FINISHED: the
            broker's `dsf_` id), as the archive desk_finish.py reads, in the
            job's sealed file, with the call's date and page as outputs.
  unseal    desk-finish.yml's finish job: that archive at DESK_RESULT_TAR.
            The files are hostile data: only the names and sizes
            desk_finish.py reads are written; it reads them as such.

Reads: AGENTS_ENABLED, AGENT_BROKER_URL, DESK_IN (seal), DESK_OFFER and
SEALED_SHA256 (prepared), DESK_FINISHED (finished), SEALED_SHA256 and
DESK_RESULT_TAR (unseal). Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import sys
import tarfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, desk, meetingread, runtime, sealed  # noqa: E402
import desk_records  # noqa: E402 - beside this file

OFFER_RE = re.compile(r"ds[rj]_[0-9a-f]{24}")
FINISHED_ROUTE = "/v1/desk/finished"
FINISHED_RE = re.compile(r"dsf_[0-9a-f]{24}")
DATE_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
# desk_finish.py's WANTED and MAX_FILE_BYTES.
FINISHED_NAMES = ("media.json", "desk.json", "tickets.json", "call-notes.md", "live.json")
MAX_FILE_BYTES = 256 * 1024
MAX_ANSWER_BYTES = 5 * (MAX_FILE_BYTES * 4 // 3 + 8) + 4096
MAX_CALL_BYTES = 256 * 1024     # the broker's deskcalls.MAX_CALL_CHARS


def _identity(broker: str):
    """A fresh identity token made out to the broker's own address, each
    call (the one place this script asks GitHub for one)."""

    def mint(_audience=None) -> str:
        return brokerclient.identity_token(broker)
    return mint


def records(cfg, broker: str, asked: list, call_date: str, fetch=None, identity=None, answer=None) -> tuple[list, list]:
    """([{date, text}], lines): the records of the dates asked, newest
    first, as desk.yml's records job reads them, each at most once, none
    after the call's date, within desk_records.MAX_TOTAL_CHARS."""
    fetch = fetch or meetingread.fetch
    out, lines, total, seen = [], [], 0, set()
    for when in asked[: desk_records.MAX_RECORDS]:
        if not isinstance(when, str):
            continue
        record, problems = fetch(cfg, broker, identity, answer, when)
        lines += [f"{when or 'the newest call'}: {p}" for p in problems]
        if record is None:
            lines.append(f"{when or 'the newest call'}: no record in the business's tracker")
            continue
        if record["date"] in seen or record["date"] > call_date:
            continue
        text = desk_records.record_text(record)
        if total + len(text) > desk_records.MAX_TOTAL_CHARS:
            lines.append(f"{record['date']}: left out, the records together are larger than the desk takes")
            continue
        seen.add(record["date"])
        total += len(text)
        out.append({"date": record["date"], "text": text})
    return out, lines


def seal() -> int:
    """The prepare job's call.json in its sealed file, for the offer job."""
    path = os.path.join(runtime.env("DESK_IN") or os.path.join(runtime.env("RUNNER_TEMP", "/tmp"), "desk-in"), "calls", "call.json")
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read(MAX_CALL_BYTES + 1)
        call = json.loads(raw)
    except (OSError, ValueError):
        runtime.fail("the prepare step's call.json is not there")
    if len(raw) > MAX_CALL_BYTES or not isinstance(call, dict):
        runtime.fail("the call's page and memory are larger than the broker takes")
    sealed.put("DESK_CALL", json.dumps(call, separators=(",", ":")))
    sealed.announce()
    return 0


SETTINGS_FILES = ("desk.yml", "business.yml", "tracker.md")


def company_settings(root: str = "") -> dict:
    """This business's own files its always-on desk reads (broker/deskcalls.py SETTINGS_FILES), from this
    checkout: the desk's image is every company's, so it carries none of them."""
    found = {}
    for name in SETTINGS_FILES:
        try:
            with open(os.path.join(root or config.repo_root(), name), encoding="utf-8") as handle:
                found[name] = handle.read()
        except FileNotFoundError:
            continue
    return found


def offered_call() -> dict | None:
    """The call.json the step before wrote: the prepare job's, in its sealed file; on the lab's forge the same job's own."""
    if not runtime.env("SEALED_SHA256") and brokerclient.on_forge():
        with open(os.path.join(runtime.env("DESK_IN"), "calls", "call.json"), encoding="utf-8") as handle:
            return json.loads(handle.read(MAX_CALL_BYTES + 1))
    return json.loads(sealed.take("prepare", runtime.env("SEALED_SHA256")).get("DESK_CALL") or "null")


def prepared(post=None, fetch=None) -> int:
    cfg = config.load(need_timezone=False)
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    offer = runtime.env("DESK_OFFER")
    if not OFFER_RE.fullmatch(offer):
        runtime.fail("DESK_OFFER is not the broker's offer (an owner's start or a join by the calendar): the always-on desk is "
                     "prepared only for a call the lab offers it.")
    try:
        call = offered_call()
    except (sealed.SealError, OSError, ValueError) as error:
        runtime.fail(f"the prepare job's call page did not arrive: {error}")
    if not isinstance(call, dict) or call.get("mode") == "sign_in":
        runtime.fail("a seat's sign-in has no call's page: nothing to prepare")
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        runtime.fail("no account broker (AGENT_BROKER_URL): the always-on desk cannot be given its call")
    identity = _identity(broker)
    found, lines = records(cfg, broker, call.get("asked") or [], str(call.get("date") or ""), fetch=fetch,
                           identity=identity, answer=brokerclient.answer)
    page = {k: call.get(k) for k in ("date", "issue", "url", "anchor", "view", "earlier", "brief", "problems") if k in call}
    page["problems"] = (list(page.get("problems") or []) + lines)[:10]
    settings = company_settings()
    if not settings.get("desk.yml"):
        runtime.fail("this repository has no desk.yml (who directs VECTOR at the desk; docs/new-business.md)")
    body = {"schema": 1, "offer": offer, "call": page, "records": found, "settings": settings}
    post = post or brokerclient.post
    try:
        status, answered = post(broker, "/v1/desk/prepared", identity, body)
    except brokerclient.NoToken as error:
        runtime.fail(f"the account broker did not take the call's page: {error}")
    if status != 200:
        runtime.fail(f"the account broker refused the call's page ({status}: {str(answered.get('reason') or answered.get('error') or '')[:160]}). "
                     "The desk does not take this call; the owner's start says why.")
    runtime.summary(f"VECTOR's always-on desk is offered the call of {call.get('date')}: page #{call.get('issue')}, "
                    f"{len(call.get('earlier') or [])} earlier call page(s), {len(found)} record(s) "
                    f"({', '.join(r['date'] for r in found) or 'none'})."
                    + ("\n\n" + "\n".join(f"- {line}" for line in lines[:10]) if lines else ""))
    return 0


def pack(files: dict) -> bytes:
    """The archive desk_finish.py `unpack` reads: each known file at its top,
    at most MAX_FILE_BYTES; anything else left out."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as tar:
        for name in FINISHED_NAMES:
            value = files.get(name)
            if not isinstance(value, str):
                continue
            try:
                raw = base64.b64decode(value.encode("ascii"), validate=True)
            except (binascii.Error, ValueError, UnicodeEncodeError):
                continue
            if not 0 < len(raw) <= MAX_FILE_BYTES:
                continue
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(raw), 0o600, 0
            tar.addfile(info, io.BytesIO(raw))
    return buffer.getvalue()


def fetch(broker: str, post=None) -> dict:
    """What the desk handed back under DESK_FINISHED, once: {date, issue, stored, files}; the job fails without it."""
    fid = runtime.env("DESK_FINISHED")
    if not FINISHED_RE.fullmatch(fid):
        runtime.fail("DESK_FINISHED is not the broker's id of a call's outputs (dsf_...): this runs only when the lab starts it.")
    post = post or brokerclient.post
    try:
        status, answered = post(broker, FINISHED_ROUTE, _identity(broker), {"schema": 1, "id": fid},
                                max_bytes=MAX_ANSWER_BYTES)
    except brokerclient.NoToken as error:
        runtime.fail(f"the account broker did not hand the call's outputs: {error}")
    if status != 200:
        runtime.fail(f"the account broker has no outputs under {fid} ({status}): fetched already, or older than a day.")
    date, issue, files = answered.get("date"), answered.get("issue"), answered.get("files")
    if not isinstance(date, str) or not DATE_RE.fullmatch(date) or isinstance(issue, bool) or not isinstance(issue, int) or issue < 1 \
            or not isinstance(files, dict):
        runtime.fail("the account broker's answer is not a call's outputs")
    # Where the broker says this call stored its files: a number, never a word of the call.
    stored = answered.get("stored")
    runtime.summary(f"The always-on desk's call of {date} (#{issue}) handed back: {', '.join(n for n in FINISHED_NAMES if n in files) or 'nothing'}.")
    return {"date": date, "issue": issue, "stored": stored if isinstance(stored, str) and desk.STORED_RE.fullmatch(stored) else "", "files": files}


def finished(post=None) -> int:
    cfg = config.load(need_timezone=False)
    runtime.require_enabled()
    runtime.require_control_repo(cfg)
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        runtime.fail("no account broker (AGENT_BROKER_URL): the call's outputs cannot be fetched")
    found = fetch(broker, post)
    # The founders' words (the call's notes): in this job's sealed file, never an output.
    sealed.put("DESK_RESULT", base64.b64encode(pack(found["files"])).decode("ascii"))
    sealed.announce()
    for name in ("date", "issue", "stored"):
        runtime.set_output(name, found[name])
    return 0


def unseal() -> int:
    """The fetch job's archive, from its sealed file, at DESK_RESULT_TAR."""
    try:
        packed = sealed.take("fetch", runtime.env("SEALED_SHA256")).get("DESK_RESULT") or ""
        raw = base64.b64decode(packed.encode("ascii"), validate=True)
    except (sealed.SealError, binascii.Error, ValueError) as error:
        runtime.fail(f"the desk's result did not arrive: {error}")
    target = runtime.env("DESK_RESULT_TAR")
    if not target:
        runtime.fail("DESK_RESULT_TAR is not set")
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "wb") as handle:
        handle.write(raw)
    return 0


def main(argv=None) -> int:
    mode = (argv or sys.argv[1:] or [""])[0]
    commands = {"seal": seal, "prepared": prepared, "finished": finished, "unseal": unseal}
    if mode in commands:
        return commands[mode]()
    print("usage: desk_service.py seal|prepared|finished|unseal", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
