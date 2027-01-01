"""Draw a hub-shaped page offline: each widget its own source and read time.

The company hub is a page of number widgets, each reading its
own source. Its Done when, on the renderer's side: every number names its
source and how old its reading is, a widget older than its limit turns
amber, and a widget whose source failed says so instead of showing zero.
The hub's template and its page-level read time land in later parts; this
test pins what deskview/static/pages.js draws for such readings.

What the renderer is given is the store's own answer, not one built here:
hub_live_recorded.json holds what `pages.live` (sessions/pages.py:2380)
answered for this page, one answer a case. It was recorded with
`SESSIONS_TEST_DSN=... python3 deskview/tests/test_pages_hub_view.py --record`
against a real Postgres (16.16, a fresh database migrated by the store's own
code, as sessions/tests/test_sessions.py `DatabaseCase` makes it), on
2026-12-27. The page was made through the reader's POST /v1/t/<company>/pages.
The broker's money readings (the Money samples, sessions/tests/money_stand_in.json)
went through the writer's POST /v1/pages/readings with a registry that does not
list `admin.follower_counts`. The store sources were read by the reader's own
`_page_compute`.

`HubLive` makes the same answers again whenever a Postgres is given
(SESSIONS_TEST_DSN, as sessions.yml sets it) and holds the recording to them,
so a change in the store's answer fails there until the recording is made again.
Only one input is not real: in the "failed" case the overview's code is made
to raise, because that is the one way the store's own source fails, and
`pages.live` takes any exception as that widget's failure (sessions/pages.py:2497-2498).
The cards are checked in js/hub_page.mjs.
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RECORDED = HERE / "hub_live_recorded.json"
DSN = os.environ.get("SESSIONS_TEST_DSN", "")
COUNTS = json.loads((ROOT / "sessions/tests/money_stand_in.json").read_text())["money_counts"]

MONEY = {"name": "admin.money_counts"}
HUB = {
    "schema": 1, "name": "hub", "title": "Company hub", "audience": "owners", "layout": "grid",
    "widgets": [
        {"id": "mrr", "kind": "number", "title": "MRR", "size": "compact", "source": MONEY,
         "map": {"value": "mrr", "previous": "mrr_bridge.start"}, "every": 3600,
         "options": {"format": "money", "currency": "USD", "cents": True}},
        {"id": "paying", "kind": "number", "title": "Paying customers", "size": "compact", "source": MONEY,
         "map": {"value": "paying_total"}, "every": 600},
        {"id": "waiting", "kind": "number", "title": "Waiting on a founder", "size": "compact",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"value": "waiting_on_you.count"}, "every": 60},
        {"id": "followers", "kind": "number", "title": "Followers", "size": "compact",
         "source": {"name": "admin.follower_counts"}, "map": {"value": "followers"}, "every": 3600},
    ],
}
# The broker lists the money read for owners, as the store's Money test registers it (sessions/tests/test_money_page.py).
REGISTRY = [{"name": "admin.money_counts", "about": "Money", "params": {}, "keys": ["mrr"], "every": 3600, "audience": "owners", "min_group": 3}]

# Each case: when the page is read, how long before that the money was read, whether
# the read failed at that moment (its last good reading kept), and what it counted.
# Each case is read an hour after the one before, so the store never takes a reading as older than its last.
START = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
CASES = {
    "sources": {"age_s": 120},
    "stale": {"age_s": 1500},    # within twice MRR's hourly limit, past twice the 10-minute one of Paying customers
    "fresh": {"age_s": 1200},    # exactly twice Paying customers' limit: not yet older than it
    "failed": {"age_s": 300, "failed": True},
    "zero": {"age_s": 120, "counts": {**COUNTS, "paying_total": 0}},
}


def stamp(at):
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def comparable(answer):
    """The store's answer without what differs from one database to the next:
    the page's id and dates, and when each panel was last written."""
    page = {k: answer["page"][k] for k in ("title", "version", "state", "audience")}
    widgets = [{k: v for k, v in w.items() if k != "revision"} for w in answer["widgets"]]
    return {"schema": answer["schema"], "page": page, "layout": answer["layout"], "widgets": widgets,
            "generated_at": answer["generated_at"]}


def record_answers(case_class):
    """Each case's live answer from the real store (a sessions DatabaseCase)."""
    sys.path.insert(0, str(ROOT / "sessions" / "tests"))
    sys.path.insert(0, str(ROOT / "sessions"))
    import pages  # noqa: E402
    from test_sessions import KEYS  # noqa: E402

    token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
    status, made = case_class.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                            json.dumps({**HUB, "key": "a" * 32}).encode())[:2]
    if status != 200:
        raise AssertionError(made)
    tenant = case_class.config.tenants["bromigos"]
    real = case_class.reader._page_compute(tenant, "owner", None)

    def unreachable(route, params):
        raise RuntimeError("the overview's code did not answer")

    answers = {}
    for index, (case, spec) in enumerate(CASES.items()):
        now = START + timedelta(hours=index)
        read = [{"source": MONEY["name"], "params": {}, "state": "ok", "data": spec.get("counts", COUNTS),
                 "as_of": stamp(now - timedelta(seconds=spec["age_s"]))}]
        if spec.get("failed"):
            read.append({"source": MONEY["name"], "params": {}, "state": "failed", "why": "the admin route timed out", "as_of": stamp(now)})
        for reading in read:
            status, taken = case_class.writer.handle(
                "POST", "/v1/pages/readings", {"authorization": f"Bearer {case_class.tokens['writer_broker']}", "session-tenant": "bromigos"},
                "192.0.2.5", json.dumps({"schema": 1, "registry": REGISTRY, "readings": [reading]}).encode())[:2]
            if status != 200 or taken["results"][0]["result"] in ("refused", "older"):
                raise AssertionError((case, taken))
        status, answer = pages.live(case_class.store, tenant, "owner", made["page_id"], unreachable if spec.get("failed") else real, now)
        if status != 200:
            raise AssertionError((case, answer))
        answers[case] = comparable(answer)
    return answers


def draw(case, page):
    return subprocess.run(["node", HERE / "js" / "hub_page.mjs", case], input=json.dumps(page), text=True, capture_output=True, timeout=15)


class HubView(unittest.TestCase):
    """The recorded answers, drawn by pages.js. Needs no database."""

    def setUp(self):
        self.recorded = json.loads(RECORDED.read_text())

    def draw(self, case):
        page = self.recorded[case]
        result = draw(case, page)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {widget["id"]: widget["reading"] for widget in page["widgets"]}

    def test_the_recording_is_of_this_page(self):
        self.assertEqual(sorted(self.recorded), sorted(CASES))
        for case, page in self.recorded.items():
            self.assertEqual([w["id"] for w in page["widgets"]], [w["id"] for w in HUB["widgets"]], case)
            self.assertEqual([w["source"]["name"] for w in page["widgets"]], [w["source"]["name"] for w in HUB["widgets"]], case)

    def test_every_number_names_its_source_and_age(self):
        readings = self.draw("sources")
        self.assertEqual(readings["mrr"]["data"]["value"], COUNTS["mrr"])
        self.assertEqual(readings["mrr"]["age_s"], 120)
        self.assertEqual((readings["waiting"]["state"], readings["waiting"]["age_s"]), ("ok", 0))

    def test_older_than_its_limit_turns_amber(self):
        readings = self.draw("stale")
        self.assertFalse(readings["mrr"]["stale"])
        self.assertTrue(readings["paying"]["stale"])
        self.assertFalse(self.draw("fresh")["paying"]["stale"])

    def test_failed_source_says_so_never_zero(self):
        readings = self.draw("failed")
        self.assertEqual(readings["paying"]["data"]["value"], COUNTS["paying_total"])
        self.assertEqual((readings["waiting"]["state"], readings["waiting"]["data"]), ("failed", None))
        self.assertEqual((readings["followers"]["state"], readings["followers"]["data"]), ("not_listed", None))
        self.assertEqual(self.draw("zero")["paying"]["data"]["value"], 0)


def database_case():
    sys.path.insert(0, str(ROOT / "sessions" / "tests"))
    sys.path.insert(0, str(ROOT / "sessions"))
    import test_sessions as T  # noqa: E402
    return T.DatabaseCase


if DSN:
    class HubLive(database_case()):
        """The store answers today what was recorded, and pages.js draws its answers."""

        def test_the_store_answers_as_recorded(self):
            answers = record_answers(type(self))
            self.assertEqual(answers, json.loads(RECORDED.read_text()),
                             "the store's answer changed: record it again (see this file's docstring) and check the cards still hold")
            for case, page in answers.items():
                result = draw(case, page)
                self.assertEqual(result.returncode, 0, result.stderr)
else:
    @unittest.skip("SESSIONS_TEST_DSN is not set: the recorded answers are drawn by HubView")
    class HubLive(unittest.TestCase):
        def test_the_store_answers_as_recorded(self):
            pass


def record():
    case = database_case()
    case.setUpClass()
    try:
        answers = record_answers(case)
    finally:
        case.tearDownClass()
    RECORDED.write_text(json.dumps(answers, indent=1, sort_keys=True) + "\n")
    print(f"recorded {len(answers)} answers in {RECORDED}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        if not DSN:
            sys.exit("SESSIONS_TEST_DSN names the Postgres the store's answers are recorded from")
        record()
    else:
        unittest.main()
