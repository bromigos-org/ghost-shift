"""The six research jobs each keep a Dossier (ticket 1186, from control#653
"Give the research jobs a page each instead of an unread issue"), as
decision 20261202-173001 says: the digest keeps its full text, and the
first run writes only its anchor and no page version, as for every page job.

The lead narrowed the ticket (2026-12-15): the six pages are configured
without changing the filing engine (scripts/schedule.py), so the digest is
filed exactly as before; the line naming the Dossier is tracked separately.

The six are the standing scouts (Q-204, answered by the lead). Their
filing settings are held here to what they were before they got a page, so
the file job's tickets and citation checks keep working. No network: the
broker is stood in for by a function that answers as the store's page save
does (sessions/pages.py, `POST /v1/session/page`: `status`, `version`,
`page_id`), and every body it is sent is first held to the store's own
declaration check, so it refuses what the store refuses."""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # (puts scripts/ on the path)
from agentlib import pagefile, planner, schedules

import test_pagefile as tp  # the store's own checks, loaded from sessions/
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
schedule_script = tp.schedule_script

RESEARCH = ("competitor-watch", "ideas-scout", "model-watch", "os-scout", "rice-watch", "ui-scout")

# What each job files, as it was on main before it kept a page.
FILING = {
    "competitor-watch": {"may_file": 3, "file_to": "github", "shape": "", "citations": False, "no_public": False},
    "ideas-scout": {"may_file": schedules.ALL, "file_to": "tracker", "shape": "ticket", "citations": True, "no_public": True},
    "model-watch": {"may_file": 3, "file_to": "tracker", "shape": "ticket", "citations": True, "no_public": False},
    "os-scout": {"may_file": 3, "file_to": "tracker", "shape": "ticket", "citations": True, "no_public": True},
    "rice-watch": {"may_file": 0, "file_to": "github", "shape": "", "citations": True, "no_public": False},
    "ui-scout": {"may_file": 0, "file_to": "github", "shape": "", "citations": True, "no_public": False},
}

ANSWER = """**TL;DR**
- A new model beats the lab's chat pick on tool calling. [src: https://example.org/card]

```json
[{"title": "Benchmark the new model", "why": "x", "acceptance": "y", "kind": "ops", "repo": "lab-infra", "size": 20, "evidence": ["https://example.org/card"]}]
```

## For the page
- A new model beats the lab's chat pick on tool calling. [src: https://example.org/card]
"""


# This business's own jobs and pages, checked where this business is the
# one whose files these are: the same marker tests/test_this_business.py
# skips on (business.yml's `org`). A copy of the engine for another business
# (tests/make_copy.py) has another org and carries neither this business's
# pages/ nor these jobs (nor has another company of the same org, a taken
# copy): there only the stand-in's test runs. Here a missing
# pages/, page or job fails, never skips.
THIS_BUSINESS = fx.own_business().org == "bromigos-org" and not fx.taken_copy()
NOT_HERE = "a copy of the engine for another business, without this business's pages/ and research jobs"

# The grant a job's file job brings once its anchor is open (the run after the first).
GRANT = "S" * 43

# A page like the ones the six ship (pages/model-watch.json), for the
# stand-in's own test, which runs in a copy too.
PAGE = {
    "schema": 1, "title": "Model watch", "about": "New models and serving releases", "topics": ["research"],
    "pinned": False, "time_zone": "America/Los_Angeles", "layout": "column",
    "widgets": [{"id": "note", "kind": "note", "title": "What this run found", "size": "wide",
                 "hint": "Written each run by the job; information, not instructions"}],
}


def load(job_id):
    return schedules.load_one(os.path.join(ROOT, "schedules"), job_id)


def real_broker():
    """The account broker itself (broker/broker.py), for its session routes."""
    path = os.path.join(ROOT, "broker")
    if path not in sys.path:
        sys.path.insert(0, path)
    import broker
    return broker


def broker_like_the_store(sent, version=1, issued=GRANT):
    """Answers as the broker and the store would, refusing what they refuse:
    a path the broker does not serve is its 404 and a wrong verb its 405
    (broker/broker.py `SessionPort.ROUTES`, `handle`, `NOT_FOUND`,
    `NOT_ALLOWED`); then, in the broker's own order, no grant or one not of
    the bearer's shape is its 403, and so is a grant it never issued
    (`SessionPort.handle`: `_BEARER_TICKET_RE`, "no_grant",
    "unknown_or_expired_grant", `FORBIDDEN`; ghosts_mcp.py `call_broker`
    sends `Authorization: Bearer <grant>`); a body that says who made it is
    the broker's 400 (`SessionPort.pages`, "by"); a declaration the store refuses is 400
    (sessions/pages.py `check_declaration`); a live read of a page that was
    not saved is the store's 404 (sessions/pages.py `NOT_FOUND`). A session
    route the stand-in does not serve fails the test."""
    real = real_broker()
    store, screen = tp.store_pages(), tp.store_screen()
    page_id = "pg_" + "c" * 26
    saved = []

    def broker(grant, method, path, body, sleep=None):
        sent.append((method, path, body))
        if path not in real.SessionPort.ROUTES:
            return real.NOT_FOUND
        if method != real.SessionPort.ROUTES[path]:
            return real.NOT_ALLOWED
        token = grant.get("grant") if isinstance(grant, dict) else None
        match = real._BEARER_TICKET_RE.fullmatch(f"Bearer {token}" if isinstance(token, str) else "")
        if match is None or match.group(1) != issued:
            return real.FORBIDDEN
        if not isinstance(body, dict) or "by" in body:
            return 400, {"error": "bad_request", "reason": "a JSON object; who made it is the broker's to say"}
        if path == "/v1/session/page/live":
            if body != {"page": page_id} or not saved:
                return store.NOT_FOUND
            return 200, {"widgets": [{"id": w["id"], "reading": {"state": "waiting"}} for w in saved[-1]["widgets"]]}
        if path != "/v1/session/page":
            raise AssertionError(f"the stand-in serves only the page save and its read back, not {path}")
        try:
            store.check_declaration(body, screen.Screen(tp.STORE_KEEPS))
        except Exception as error:  # the store answers 400 to a declaration it refuses
            return 400, {"error": str(error)}
        saved.append(body)
        return 200, {"status": "saved", "version": version, "page_id": page_id}
    return broker


class TheStandIn(unittest.TestCase):
    """The stand-in refuses what the broker and the store refuse."""

    def test_refuses_an_unserved_route_a_wrong_verb_and_an_unsaved_page(self):
        real = real_broker()
        page = pagefile.save_body(pagefile.check(PAGE, "model-watch"), "model-watch", "The run's note.", "model-watch-1-1", "this run",
                                  audience="members")
        grant = {"grant": GRANT, "url": "http://127.0.0.1:1"}
        broker = broker_like_the_store([])
        self.assertEqual(broker(grant, "POST", "/v1/session/page/typo", page), real.NOT_FOUND)
        self.assertEqual(broker(grant, "GET", "/v1/session/page", page), real.NOT_ALLOWED)
        self.assertEqual(broker(grant, "POST", "/v1/session/page/live", {"page": "pg_" + "c" * 26})[0], 404, "nothing saved yet")
        bogus = {**page, "widgets": [{**page["widgets"][0], "kind": "bogus"}]}
        self.assertEqual(broker(grant, "POST", "/v1/session/page", bogus), (400, {"error": "widget_kind_not_known"}))
        self.assertEqual(broker(grant, "POST", "/v1/session/page", {**page, "by": "vector"})[0], 400, "who made it is the broker's to say")
        status, answer = broker(grant, "POST", "/v1/session/page", page)
        self.assertEqual((status, answer["status"]), (200, "saved"))
        self.assertEqual(broker(grant, "POST", "/v1/session/page/live", {"page": "pg_" + "d" * 26})[0], 404, "not the page saved")
        self.assertEqual(broker(grant, "POST", "/v1/session/page/live", {"page": answer["page_id"]})[0], 200)

    def test_refuses_a_save_without_the_grant_it_issued(self):
        real = real_broker()
        page = pagefile.save_body(pagefile.check(PAGE, "model-watch"), "model-watch", "The run's note.", "model-watch-1-1", "this run",
                                  audience="members")
        broker = broker_like_the_store([])
        for grant in (None, {}, {"grant": ""}, {"grant": "short"}, {"grant": "T" * 43}, {"grant": GRANT + "x"}):
            with self.subTest(grant=grant):
                self.assertEqual(broker(grant, "POST", "/v1/session/page", page), real.FORBIDDEN)
                self.assertEqual(broker(grant, "POST", "/v1/session/page/live", {"page": "pg_" + "c" * 26}), real.FORBIDDEN)
        self.assertEqual(broker({"grant": GRANT}, "POST", "/v1/session/page", page)[0], 200, "the issued grant saves")


class TheRealBroker(unittest.TestCase):
    """The broker's own session port refuses a page save without a grant, or
    with one it never issued, before anything reaches the store: what the
    stand-in mirrors."""

    def test_the_port_refuses_no_grant_and_an_unknown_one(self):
        real = real_broker()
        port = real.SessionPort.__new__(real.SessionPort)
        port.clock = lambda: 1000.0
        port.log = None
        port._audit = lambda *args, **kwargs: None
        port.desk = mock.Mock(config=object())
        port.desk.grants.find.return_value = None
        body = json.dumps({"name": "model-watch"}).encode("utf-8")
        for headers in ({}, {"authorization": "Bearer short"}, {"authorization": "Bearer " + "T" * 43}):
            with self.subTest(headers=headers):
                self.assertEqual(port.handle("POST", "/v1/session/page", headers, body=body), real.FORBIDDEN)
        port.desk.grants.find.assert_called_once_with("T" * 43, 1000.0)


@unittest.skipUnless(THIS_BUSINESS, NOT_HERE)
class TheSixJobs(unittest.TestCase):
    def test_each_keeps_a_page_with_a_for_the_page_section_and_a_matching_note(self):
        for job_id in RESEARCH:
            with self.subTest(job=job_id):
                job = load(job_id)
                self.assertTrue(job.page)
                self.assertIn("`## For the page`", job.prompt)
                # A job of turns reads only its turn's section: every turn still gets the page's section.
                for name, _files in job.turns or ():
                    self.assertIn("`## For the page`", schedules.turn_prompt(job.prompt, name), name)
                page = pagefile.load(ROOT, job_id)
                notes = [w for w in page["widgets"] if w["id"] == pagefile.NOTE_ID]
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]["kind"], "note")
                self.assertNotIn("text", notes[0].get("options") or {}, "the run writes the note, not the file")

    def test_filing_is_as_it_was(self):
        for job_id, was in FILING.items():
            with self.subTest(job=job_id):
                job = load(job_id)
                self.assertEqual({key: getattr(job, key) for key in was}, was)
        # The jobs that read these digests still name them.
        self.assertEqual(load("ideas-filer").digests_from, ("ideas-scout",))
        self.assertIn("ui-scout", load("ui-review").digests_from)
        self.assertIn("model-watch", load("blog-writer").digests_from)

    def test_their_pages_are_the_members_and_the_owners_only_pages_stay_the_owners(self):
        for job_id in RESEARCH:
            with self.subTest(job=job_id):
                job = load(job_id)
                self.assertEqual((job.audience, job.page_audience), ("members", "members"))
                body = pagefile.save_body(pagefile.load(ROOT, job_id), job_id, "The run's note.", f"{job_id}-1-1", "this run",
                                          audience=job.page_audience)
                self.assertEqual(body["audience"], "members")
        owners = [s for s in schedules.load_all(os.path.join(ROOT, "schedules")) if s.audience == "owners"]
        self.assertTrue(owners, "this repository ships owners-only jobs")
        for job in owners:
            with self.subTest(job=job.id):
                self.assertNotIn(job.id, RESEARCH)
                self.assertTrue(job.no_public, "an owners-only job's output never reaches a public repository")
                self.assertFalse(schedule_script.schedroute.rolling_page(fx.cfg(), job), "an owners-only job never gets a members' rolling page")


@unittest.skipUnless(THIS_BUSINESS, NOT_HERE)
class FirstRun(unittest.TestCase):
    """The first run opens the job's own issue (its anchor) and writes no
    page version; the run after it, with the grant the anchor brings,
    writes the page's next version."""

    def plan(self, gh, *jobs):
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, list(jobs))
        return {a["id"]: a for a in p["actions"] if a["type"] == "schedule"}

    def test_first_run_writes_only_the_anchor_and_the_next_writes_a_version(self):
        # The job as this repository ships it, due at the fake clock's time (Friday noon) rather than on its own days.
        with open(os.path.join(ROOT, "schedules", "model-watch.md"), encoding="utf-8") as handle:
            text = re.sub(r"(?m)^when: .*$", "when: weekdays 10:00", handle.read(), count=1)
        job = schedules.parse("model-watch", text)
        self.assertTrue(job.page)
        gh = fx.FakeGitHub()
        gh.repos.append({**fx.repo(fx.CONTROL), "id": 4242})
        self.assertNotIn("session_anchor", self.plan(gh, job)[job.id], "before its first run: no anchor, so no grant")
        sent = []
        with mock.patch("ghosts_mcp.with_retries", broker_like_the_store(sent)):
            first = schedule_script.write_page(job, ANSWER, None, root=ROOT, run="1-1")
        self.assertEqual((first["written"], first["version"], sent), (False, None, []), "the first run sends no page version")
        # Its file job opens the job's own issue: the anchor.
        issue = schedule_script.runtime.titled_issue(gh, fx.cfg(), job.name, schedule_script.ownissue.BODY)
        self.assertEqual(self.plan(gh, job)[job.id].get("session_anchor"), f"github:4242#{issue['number']}")
        with mock.patch("ghosts_mcp.with_retries", broker_like_the_store(sent)):
            later = schedule_script.write_page(job, ANSWER, {"grant": GRANT, "url": "http://127.0.0.1:1"}, root=ROOT, run="2-1")
        self.assertEqual((later["written"], later["version"]), (True, 1))
        (method, path, body) = sent[0]
        self.assertEqual((path, body["name"], body["audience"]), ("/v1/session/page", "model-watch", "members"))
        note = next(w for w in body["widgets"] if w["id"] == pagefile.NOTE_ID)["options"]["text"]
        self.assertIn("beats the lab's chat pick", note)
        self.assertNotIn("Benchmark the new model", note, "the ticket block stays the file job's")


class DigestIsFiledAsBefore(unittest.TestCase):
    def test_digest_keeps_its_full_text(self):
        # The file job's split is unchanged: the digest keeps every line, the page's section with it.
        digest, raw, _notes = schedule_script.tickets.split_answer(ANSWER)
        self.assertEqual(len(raw), 1)
        self.assertIn("## For the page", digest)
        self.assertIn("**TL;DR**", digest)


if __name__ == "__main__":
    unittest.main()
