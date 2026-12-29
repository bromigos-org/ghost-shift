#!/usr/bin/env python3
"""The tick's steps for the incremental Plan's answers in the lab, when
`accounts.source` is `broker` (docs/how-it-works.md, "The incremental Plan";
docs/sessions.md, "The incremental Plan's answers"):

    python3 scripts/plan_answers.py fetch "$RUNNER_TEMP/plan-answers-in.json"
    python3 scripts/plan_answers.py keep "$RUNNER_TEMP/plan-answers.json"

Before the plan (`fetch`), in `shadow` and `on` (business.yml's
`plan.incremental`, or AGENTS_PLAN_INCREMENTAL over it): the engine
branches' pull request events of the last BUS_HOURS from the lab's event bus
(`POST /v1/sessions/bus/pull-requests`), every page, into `plan-bus-in.json`
beside the plan, which judge the pull request reads' shadow
(agentlib/prshadow.py), and into the same file, whatever the mode, how many
places each shell set offers and how many are taken (`POST /v1/shell-places`,
with `runners.shells` listed); and in `on` alone, every page of the answers the
tick before kept (`POST /v1/sessions/plan-answers/read`) into the file
named (also when `plan.incremental_pulls` or `plan.incremental_checks` is
`on`: the pull request and check reads' answers are kept beside them), which Plan takes an answer from only when the issue's `updated_at` is
still the same and the answer's digest is its own (agentlib/incremental.py). After the plan (`keep`, in shadow and on): sends
the answers Plan read this tick (`POST /v1/sessions/plan-answers`), in
batches, and removes the file.

These answers hold the company's issue text: they go to the lab and nowhere
else. Neither file is uploaded as an artifact, and the last step of the
tick removes both. Like the ledgers' fetch, this proves itself with an
identity token GitHub signs for this job (the broker takes the tick's job
alone) and holds no GitHub token. It never fails the tick: what cannot be
fetched is no file (Plan asks GitHub), and what cannot be kept is a warning.

Standard library only.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, incremental, prompts, prshadow, runtime  # noqa: E402

# An answer of the broker's at most, and a page of the kept answers (broker.py
# MAX_SESSIONS_ANSWER_BYTES and MAX_PLAN_ANSWERS_BYTES: one answer alone on
# its page is as large as a batch may be), pages at most, and a keep's batch:
# answers and bytes.
MAX_ANSWER_BYTES = 1024 * 1024
MAX_PAGE_BYTES = 4 * 1024 * 1024
MOST_PAGES = 200
BATCH_ANSWERS = 500
BATCH_BYTES = 3 * 1024 * 1024
# How many kept answers a page asks for (`limit`): the store reads `limit` + 1 rows to fill a page of its byte
# budget, so asking for 500 when about 30 fit made it read some sixteen times what it sent, a page after page
# (2026-12-22: 3,244 answers in 105 pages, 61 to 82 s). The first page asks FIRST_LIMIT, each next one about
# twice what the last held, never fewer than LEAST_LIMIT nor more than MOST_LIMIT (sessions.py
# MAX_PLAN_ANSWERS_READ).
FIRST_LIMIT = 64
LEAST_LIMIT = 16
MOST_LIMIT = 500
# The bus's events: how far back (a tick ten minutes before, and the margin,
# with room), and pages at most.
BUS_HOURS = 2
# The lab PRs' events reach further back (agentlib/labpulls.py): a change may sit in the lab for hours,
# and what is said of a lab PR needs its whole history since it opened.
LAB_BUS_HOURS = 48
BUS_PAGES = 20


class NotDone(Exception):
    pass


def _broker(cfg) -> str:
    if cfg.accounts_source != "broker":
        return ""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    here, expected = runtime.env("GITHUB_REPOSITORY"), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    return broker


def _post(broker: str, path: str, document: dict, most: int = MAX_ANSWER_BYTES, identity: str | None = None) -> dict:
    """One request with a fresh identity token (the broker takes each once): `identity` when one was asked
    for ahead, else one asked for now."""
    if identity is None:
        try:
            identity = brokerclient.identity_token(broker)
        except brokerclient.NoToken as error:
            raise NotDone(str(error)) from None
    request = urllib.request.Request(f"{broker}{path}", data=json.dumps(document, separators=(",", ":")).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-plan-answers"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=most, timeout=60)
    except OSError as error:
        raise NotDone(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status in (404, 405) or (status == 502 and "older" in str((answer or {}).get("error") or "")):
        raise NotDone(f"the account broker or the session store is older than this workflow, or not set up for it: no {path} (it answered {status})")
    if status == 413:
        raise NotDone(f"one page was larger than the account broker relays ({(answer or {}).get('error') or 413})")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise NotDone({403: "the account broker refused this job's identity"}.get(status, f"the account broker answered {status}"))
    return answer


def _stamp(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: str, document: dict) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(document, out, separators=(",", ":"))


def _page(broker: str, route: str, ask: dict, what: str, most: int = MAX_ANSWER_BYTES, identity: str | None = None) -> tuple:
    """One page: (its `what`, the cursor of the next, or None at the end). A
    page that does not say whether there is more, or whose cursor stands
    still, is never taken for the last one."""
    page = _post(broker, route, ask, most, identity)
    found, after, more = page.get(what), page.get("next"), page.get("more")
    if (not isinstance(found, list) or not isinstance(after, int) or isinstance(after, bool) or not isinstance(more, bool)
            or (more and after <= ask.get("after", 0))):
        raise NotDone("the store's answer was out of shape")
    return found, after if more else None


def _every(broker: str, route: str, since: float) -> tuple:
    """Every page of one bus read since `since`: (events, complete)."""
    every, ask = [], {"schema": 1, "since": _stamp(since)}
    for _number in range(BUS_PAGES):
        found, after = _page(broker, route, ask, "events")
        every += found
        if after is None:
            return every, True
        ask = {"schema": 1, "after": after}
    return every, False


def lab_part(broker: str, document: dict, now: float) -> str:
    """The lab forge's pull request events (control#2863, F4; agentlib/labpulls.py), into `document`
    (`lab_pulls`): where each change in the lab stands. Its words for the step's line."""
    try:
        since = now - LAB_BUS_HOURS * 3600
        lab, done = _every(broker, "/v1/sessions/bus/lab-pulls", since)
    except NotDone as error:
        return f"; no lab PR events ({prompts.one_line(str(error), 200)})"
    document["lab_pulls"] = {"from": _stamp(since), "fetched_at": _stamp(now), "complete": done, "events": lab}
    return f", {len(lab)} lab PR event(s)" + ("" if done else f" (more than {BUS_PAGES} pages: not used)")


def places_part(broker: str, document: dict) -> str:
    """How many places each shell set offers in the lab and how many are taken (docs/how-it-works.md, "Which
    shell set"), into `document` (`shell_places`). Its words for the step's line."""
    try:
        answer = _post(broker, "/v1/shell-places", {"schema": 1})
        if not isinstance(answer.get("sets"), dict) or not isinstance(answer.get("taken_at"), str):
            raise NotDone("the broker's answer was out of shape")
    except NotDone as error:
        return f"; no shell places, so the planner counts from business.yml ({prompts.one_line(str(error), 200)})"
    document["shell_places"] = {"taken_at": answer["taken_at"], "sets": answer["sets"]}
    return f", the places of {len(answer['sets'])} shell set(s)"


def fetch_lab_only(broker: str, path: str, places: bool = False) -> str:
    """The lab PRs (and with `places` the shell sets' places) alone, into the bus file beside `path` when
    they were read (the incremental Plan is off, or its own reads failed: these reads stand on their own)."""
    document: dict = {}
    said = lab_part(broker, document, time.time()) + (places_part(broker, document) if places else "")
    if document:
        _write(os.path.join(os.path.dirname(os.path.abspath(path)), prshadow.BUS_FILE), document)
    return "only the lab PRs fetched" + said.replace(", ", ": ", 1).replace("; ", ": ", 1) + "."


def fetch_bus(broker: str, path: str, now: float | None = None, places: bool = False) -> str:
    """The engine branches' pull request events since BUS_HOURS ago, and
    the check events that name their commit (`checks`), every page;
    `complete` only when the last page said there was no more. A broker or
    store with no check route leaves `checks` out; the pull requests' part
    stands."""
    now = time.time() if now is None else now
    since = now - BUS_HOURS * 3600
    every, complete = _every(broker, "/v1/sessions/bus/pull-requests", since)
    document = {"from": _stamp(since), "fetched_at": _stamp(now), "complete": complete, "events": every}
    said = f"{len(every)} pull request event(s) from the bus" + ("" if complete else f" (more than {BUS_PAGES} pages: not used)")
    try:
        checks, done = _every(broker, "/v1/sessions/bus/checks", since)
        document["checks"] = {"from": _stamp(since), "fetched_at": _stamp(now), "complete": done, "events": checks}
        said += f", {len(checks)} check event(s)" + ("" if done else f" (more than {BUS_PAGES} pages: not used)")
    except NotDone as error:
        said += f"; no check events ({prompts.one_line(str(error), 200)})"
    said += lab_part(broker, document, now)
    said += places_part(broker, document) if places else ""
    _write(path, document)
    return said + "."


def next_limit(limit: int, held: int) -> int:
    """What the next page of kept answers asks for, after one that asked `limit` and held `held` and said
    there was more: twice as many when it was full by count, else about twice what fitted its bytes."""
    if held >= limit:
        return min(MOST_LIMIT, limit * 2)
    return max(LEAST_LIMIT, min(MOST_LIMIT, 2 * held))


def read_answers(broker: str) -> tuple:
    """Every page of the kept answers: (answers, why it stopped short or '', pages, seconds waiting for identity
    tokens, seconds in all). Each page's identity token is asked of GitHub while the page before it is read."""
    every, after, why, limit, pages, waited = [], 0, f"more than {MOST_PAGES} pages of answers", FIRST_LIMIT, 0, 0.0
    began = time.monotonic()
    ahead = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="identity")
    try:
        token = ahead.submit(brokerclient.identity_token, broker)
        for _number in range(MOST_PAGES):
            asked = time.monotonic()
            try:
                identity = token.result()
            except brokerclient.NoToken as error:
                why = str(error)
                break
            waited += time.monotonic() - asked
            token = ahead.submit(brokerclient.identity_token, broker)
            try:
                found, next_after = _page(broker, "/v1/sessions/plan-answers/read", {"schema": 1, "after": after, "limit": limit}, "answers",
                                          MAX_PAGE_BYTES, identity)
            except NotDone as error:
                why = str(error)
                break
            pages += 1
            every += found
            if next_after is None:
                why = ""
                break
            after, limit = next_after, next_limit(limit, len(found))
    finally:
        ahead.shutdown(wait=False, cancel_futures=True)
    return every, why, pages, waited, time.monotonic() - began


def fetch(path: str) -> str:
    for left in (path, os.path.join(os.path.dirname(os.path.abspath(path)), prshadow.BUS_FILE)):
        with contextlib.suppress(FileNotFoundError):
            os.remove(left)     # what an earlier step left is never taken for this fetch's
    cfg = config.load()
    how = incremental.mode(cfg)
    broker = _broker(cfg)
    places = bool(cfg.shell_sets)
    if how == "off":
        if not broker:
            return "The incremental Plan is off: nothing to fetch."
        # The lab PRs are read whatever the incremental Plan's mode (agentlib/labpulls.py); nothing else is.
        return "The incremental Plan is off: " + fetch_lab_only(broker, path, places)
    if not broker:
        return "No account broker: nothing fetched."
    try:
        said = fetch_bus(broker, os.path.join(os.path.dirname(os.path.abspath(path)), prshadow.BUS_FILE), places=places)
    except NotDone as error:
        said = (f"::warning::the bus's pull request events were not fetched; no pull request read is judged: {prompts.one_line(str(error), 300)}"
                f"\n{fetch_lab_only(broker, path, places)}")
    if not incremental.answers_needed(cfg):
        return said
    every, why, pages, waited, seconds = read_answers(broker)
    if why and not every:
        raise NotDone(why)
    # Each answer stands on its own (its digest, its issue's updated_at), and
    # one that is not here is asked of GitHub: the pages read before one that
    # failed are used, and the tick says the rest is missing.
    _write(path, {"answers": every})
    if why:
        return (f"{said}\n::warning::only {len(every)} of the answers the last ticks kept were fetched from the lab; Plan asks GitHub for the rest: "
                f"{prompts.one_line(why, 300)}")
    return (f"{said}\n{len(every)} answer(s) the last ticks kept fetched from the lab: {pages} page(s) in {seconds:.1f} s, "
            f"{waited:.1f} s of it waiting for identity tokens.")


def batches(answers: list) -> list:
    out, part, size = [], [], 0
    for item in answers:
        length = len(json.dumps(item, separators=(",", ":")))
        if part and (len(part) >= BATCH_ANSWERS or size + length > BATCH_BYTES):
            out.append(part)
            part, size = [], 0
        if length > BATCH_BYTES:
            continue  # one answer too big for any batch: read from GitHub next time
        part.append(item)
        size += length
    if part:
        out.append(part)
    return out


def keep(path: str) -> str:
    cfg = config.load()
    broker = _broker(cfg)
    try:
        if not broker or not os.path.exists(path):
            return "Nothing to keep."
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        answers = [a for a in document.get("answers") or [] if isinstance(a, dict)]
        kept = refused = 0
        for part in batches(answers):
            result = _post(broker, "/v1/sessions/plan-answers", {"schema": 1, "answers": part})
            for one in result.get("results") or []:
                if isinstance(one, dict) and one.get("result") == "kept":
                    kept += 1
                else:
                    refused += 1
        return f"{kept} answer(s) kept in the lab for the next tick" + (f", {refused} refused" if refused else "") + "."
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        if len(arguments) != 2 or arguments[0] not in ("fetch", "keep"):
            raise NotDone("usage: plan_answers.py fetch|keep <file>")
        print((fetch if arguments[0] == "fetch" else keep)(arguments[1]))
    except BaseException as error:  # noqa: BLE001 - never a failed tick
        if isinstance(error, KeyboardInterrupt):
            raise
        if isinstance(error, runtime.Stop):
            return 0
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        what = "fetched from" if arguments[:1] == ["fetch"] else "kept in"
        print(f"::warning::the incremental Plan's answers were not {what} the lab; Plan asks GitHub: {prompts.one_line(words, 400)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
