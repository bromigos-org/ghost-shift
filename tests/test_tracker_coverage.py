"""The ideas filer's tracker coverage (ticket 2030; agentlib/trackerread.py,
docs/schedules.md "What `tracker-read` gives the model"): every record the
broker's answer holds, from every project and tracker configured, reaches
the job, and what it could not read is an error line in the digest's notes
(`trackerread.dropped`, which schedule.py `plan_tickets` adds to them),
never a silent partial result: a tracker that could not be fetched, an
answer of another shape, a project asked for that the answer has no part
for, a project the tracker has not got, projects past the tenth, and a
project whose pages were not all read.

The broker stands in here as in tests/test_tracker_read.py; what it answers
is the shape `PlaneDesk.snapshot` builds (broker/broker.py `snapshot`: one
entry per project asked, in the order asked, `id` None when the workspace
has no such project; `listed_all` false when it stopped at
PLANE_SNAPSHOT_PAGES pages of 500). A page the broker cannot read raises
PlaneError (broker/broker.py `_results`, "not_a_list"; broker/linear.py
`_data`), so the whole tracker's answer is an error status, never a 200
with that page left out: the stand-in answers 502 for it, as the broker's
route does for a PlaneError."""

import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

from agentlib import config, trackerread
from scratch import tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

# The broker's own code and its Plane 1.5.1 stand-in (broker/tests/plane_routes.py,
# read from the image the lab runs), last on the path as tests/test_call_tracker.py does.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path += [os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")]
import broker  # noqa: E402
import test_broker as tb  # noqa: E402  (the module, so none of its tests run here)

BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    projects:
      ACME:
        default_repo: ""
      OPS:
        default_repo: ""
"""

ACME_ONLY = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    projects:
      ACME:
        default_repo: ""
"""

BOTH = BUSINESS + """  linear:
    workspace: acme
    teams:
      ENG:
        default_repo: ""
"""


def item(ref: str) -> dict:
    return {"ref": ref, "url": f"https://plane.example/acme/browse/{ref}/", "title": f"Item {ref}", "state": "Todo",
            "group": "unstarted", "assignees": [], "labels": [], "updated_at": "2026-12-10T10:00:00Z", "text": f"About {ref}.", "truncated": False}


def answer(projects: list, kind: str = "plane") -> dict:
    return {"schema": 1, "kind": kind, "workspace": "acme", "web": "https://plane.example", "documents": [], "documents_note": "",
            "bounds": {"open_items": 400, "closed_items": 300, "closed_days": 30, "closed_since": "2026-11-18T00:00:00Z", "text_chars": 1500},
            "projects": projects}


def project(identifier: str, items: list, found: bool = True, listed_all: bool = True) -> dict:
    # The broker's entry: `id` is the project's id, None when it was not found.
    return {"identifier": identifier, "id": "11111111-1111-4111-8111-111111111111" if found else None, "items": items, "more": 0,
            "listed_all": listed_all, "closed": [], "closed_more": 0}


class Broker:
    """One answer per tracker kind: (status, document), or an exception raised."""

    def __init__(self, **answers):
        self.answers = answers
        self.asked = []

    @staticmethod
    def identity(_audience):
        return "id-token"

    def answer(self, request, _max_bytes, _timeout):
        kind = request.full_url.split("/v1/", 1)[1].split("/", 1)[0]
        self.asked.append((kind, json.loads(request.data)))
        parsed = broker.parse_snapshot_request(request.data, asks=True)
        if parsed is None:
            return broker.BAD_FEED  # the route's own check of the request (broker.py `_snapshot`)
        found = self.answers[kind]
        if isinstance(found, Exception):
            raise found
        status, document = found
        if status == 200:
            # PlaneDesk.snapshot and LinearDesk.snapshot emit one entry per requested project.
            assert [p["identifier"] for p in document["projects"]] == list(parsed[0])
        return found


def fetch(broker: Broker, business: str = BUSINESS):
    return trackerread.fetch(config.parse(business), "http://broker:8080", broker.identity, broker.answer)


class EveryRecordReachesTheJob(unittest.TestCase):
    def test_every_record_of_every_project_and_tracker_is_returned_and_nothing_is_said_missing(self):
        # Fill Plane's 400-item budget across two projects. Linear has its own budget.
        acme = [item(f"ACME-{n}") for n in range(1, 400)]
        broker = Broker(plane=(200, answer([project("ACME", acme), project("OPS", [item("OPS-1")])])),
                        linear=(200, answer([project("ENG", [item("ENG-1"), item("ENG-2")])], kind="linear")))
        data, problems = fetch(broker, BOTH)
        self.assertEqual(problems, [])
        self.assertEqual([body["projects"] for _kind, body in broker.asked], [["ACME", "OPS"], ["ENG"]])
        data = trackerread.unpack(trackerread.pack(data))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        index = trackerread.write_into(tmp.name, data)
        with open(os.path.join(tmp.name, trackerread.FILE), encoding="utf-8") as handle:
            written = json.load(handle)
        refs = [i["ref"] for t in written["trackers"] for p in t["projects"] for i in p["items"]]
        self.assertEqual(refs, [f"ACME-{n}" for n in range(1, 400)] + ["OPS-1", "ENG-1", "ENG-2"])
        self.assertIn("- plane `acme`: 400 open item(s) of ACME, OPS", index)
        self.assertEqual(trackerread.dropped(data), [])


class AFailedFetchIsAnError(unittest.TestCase):
    def test_a_failed_fetch_beside_a_good_one_is_an_error_not_a_partial_success(self):
        # Linear's page could not be read: the broker raised, and its route answered 502.
        # Checked by what the job and the digest end up with, against the same fetch
        # with Linear healthy, not by the wording trackerread gives the problem.
        plane = (200, answer([project("ACME", [item("ACME-1")]), project("OPS", [])]))
        healthy, _ = fetch(Broker(plane=plane, linear=(200, answer([project("ENG", [item("ENG-1")])], kind="linear"))), BOTH)
        data, problems = fetch(Broker(plane=plane, linear=broker.LINEAR_FAILED), BOTH)
        data = trackerread.unpack(trackerread.pack(data))
        healthy = trackerread.unpack(trackerread.pack(healthy))

        # The good tracker still reaches the job whole; the failed one is absent,
        # never handed on as a tracker that answered with no items.
        self.assertEqual([t["kind"] for t in healthy["trackers"]], ["plane", "linear"])
        self.assertEqual([t["kind"] for t in data["trackers"]], ["plane"])
        self.assertEqual(data["trackers"][0], healthy["trackers"][0])

        # The failure is one problem, about Linear and the broker's status, and not about Plane.
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("linear:"), problems)
        self.assertIn(str(broker.LINEAR_FAILED[0]), problems[0])

        # The model's index says Linear could not be fetched, beside Plane's line.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        index = trackerread.write_into(tmp.name, data)
        self.assertIn("- plane `acme`: 1 open item(s) of ACME, OPS", index)
        unfetched = [line for line in index.splitlines() if line.startswith("- Could not be fetched:")]
        self.assertEqual(len(unfetched), 1, index)
        self.assertIn("linear", unfetched[0])

        # The digest's notes: nothing when every tracker answered, one note naming
        # Linear when it did not (on main before ticket 2030 this was [], a silent
        # partial result).
        self.assertEqual(trackerread.dropped(healthy), [])
        notes = trackerread.dropped(data)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("linear", notes[0])
        self.assertNotIn("plane", notes[0])

    def test_a_tracker_that_raised_is_said_with_the_error_name(self):
        data, problems = fetch(Broker(plane=TimeoutError("slow")))
        self.assertEqual(problems, ["plane: TimeoutError"])
        self.assertEqual(trackerread.dropped(trackerread.unpack(trackerread.pack(data))),
                         ["the tracker snapshot could not fetch plane: TimeoutError; none of its items were read"])

    def test_a_project_whose_pages_were_not_all_read_is_an_error_line(self):
        data, problems = fetch(Broker(plane=(200, answer([project("ACME", [item("ACME-1")], listed_all=False), project("OPS", [])]))))
        self.assertEqual(problems, [])
        self.assertEqual(trackerread.dropped(data), ["the tracker snapshot did not read every open item of plane ACME (more than the broker reads)"])


class MissingProjectsAreSaid(unittest.TestCase):
    def test_a_project_the_tracker_does_not_have(self):
        data, problems = fetch(Broker(plane=(200, answer([project("ACME", [item("ACME-1")]), project("OPS", [], found=False)]))))
        self.assertEqual(problems, [])
        self.assertEqual(trackerread.dropped(data), ["the tracker has no project plane OPS: none of its items were read"])


class AnswersOfAnotherShape(unittest.TestCase):
    """Inject malformed documents at the client transport boundary."""

    def fetch_document(self, document):
        return trackerread.fetch(config.parse(BUSINESS), "http://broker:8080", Broker.identity, lambda *_args: (200, document))

    def test_an_answer_of_another_shape_is_not_reported_as_a_status(self):
        _data, problems = self.fetch_document({"schema": 2, "kind": "plane"})
        self.assertEqual(problems, ["plane: the broker's answer was not a tracker snapshot"])

    def test_a_project_the_broker_left_out_of_its_answer(self):
        data, problems = self.fetch_document(answer([project("ACME", [item("ACME-1")])]))
        self.assertEqual(problems, ["plane: the snapshot has no part for project OPS"])
        self.assertEqual(trackerread.dropped(data),
                         ["the tracker snapshot could not fetch plane: the snapshot has no part for project OPS; none of its items were read"])

    def test_an_array_or_object_identifier_cannot_hide_a_missing_project(self):
        for identifier in (["OPS"], {"name": "OPS"}):
            with self.subTest(identifier=identifier):
                document = answer([project("ACME", [item("ACME-1")]), project(identifier, [])])
                data, problems = self.fetch_document(document)
                self.assertEqual(problems, ["plane: the snapshot has no part for project OPS"])
                self.assertEqual([p["identifier"] for p in data["trackers"][0]["projects"]], ["ACME"])
                self.assertEqual(trackerread.dropped(data),
                                 ["the tracker snapshot could not fetch plane: the snapshot has no part for project OPS; none of its items were read"])

    def test_a_project_part_whose_items_are_not_a_list_is_not_coverage(self):
        # The broker's part always carries `items` as a list (broker.py PlaneDesk.snapshot;
        # LinearDesk.snapshot): a part with anything else is not a project read empty.
        for bad in (False, None, "OPS-1", {"ref": "OPS-1"}, 0):
            with self.subTest(items=bad):
                ops = project("OPS", [])
                ops["items"] = bad
                data, problems = self.fetch_document(answer([project("ACME", [item("ACME-1")]), ops]))
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith("plane:") and "OPS" in problems[0] and "ACME" not in problems[0], problems)
                self.assertEqual([p["identifier"] for p in data["trackers"][0]["projects"]], ["ACME"],
                                 "OPS is not handed on as a project with no open items")
                notes = trackerread.dropped(data)
                self.assertEqual(len(notes), 1, notes)
                self.assertIn("OPS", notes[0])

    def test_a_missing_project_is_said_even_when_the_answer_also_overflows(self):
        # Outside the broker's contract on purpose (it answers one part per project
        # asked, at most ten asked): eleven parts, none of them OPS.
        data, problems = self.fetch_document(answer([project("ACME", [item("ACME-1")])] + [project(f"P{n}", []) for n in range(10)]))
        self.assertEqual(problems, ["plane: the snapshot has no part for project OPS"])
        self.assertIn("the tracker snapshot could not fetch plane: the snapshot has no part for project OPS; none of its items were read",
                      trackerread.dropped(data))
        self.assertIn("the tracker snapshot left out 1 project(s) of plane (more than it reads)", trackerread.dropped(data))


    def test_projects_past_the_tenth_are_said_in_the_index_and_the_digest_not_lost_unsaid(self):
        names = ["ACME", "OPS"] + [f"P{n}" for n in range(10)]
        shaped = trackerread.shape(answer([project(name, [item(f"{name}-1")]) for name in names]))
        data = trackerread.unpack(trackerread.pack({"schema": 1, "trackers": [shaped], "could_not_fetch": []}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        index = trackerread.write_into(tmp.name, data)
        with open(os.path.join(tmp.name, trackerread.FILE), encoding="utf-8") as handle:
            written = json.load(handle)
        refs = [i["ref"] for p in written["trackers"][0]["projects"] for i in p["items"]]
        self.assertEqual(refs, [f"{name}-1" for name in names[:10]])
        self.assertIn("- plane `acme`: 10 open item(s) of ACME, OPS, P0, P1, P2, P3, P4, P5, P6, P7 and 2 more project(s) not read", index)
        self.assertEqual(trackerread.dropped(data), ["the tracker snapshot left out 2 project(s) of plane (more than it reads)"])

    def test_a_snapshot_without_its_list_of_projects_is_an_error_not_an_empty_tracker(self):
        for projects in (None, "ACME", {"ACME": []}):
            document = answer([])
            if projects is None:
                del document["projects"]
            else:
                document["projects"] = projects
            self.assertIsNone(trackerread.shape(document), projects)
            data, problems = self.fetch_document(document)
            self.assertEqual(problems, ["plane: the broker's answer was not a tracker snapshot"])
            self.assertEqual(data["trackers"], [])
            self.assertEqual(trackerread.dropped(data),
                             ["the tracker snapshot could not fetch plane: the broker's answer was not a tracker snapshot; none of its items were read"])

    def test_a_snapshot_of_the_other_tracker_is_an_error(self):
        document = answer([project("ACME", [item("ACME-1")]), project("OPS", [])], kind="linear")
        data, problems = self.fetch_document(document)
        self.assertEqual(problems, ["plane: the broker's answer was a linear snapshot, not a plane one"])
        self.assertEqual(data["trackers"], [])
        self.assertEqual(trackerread.dropped(data),
                         ["the tracker snapshot could not fetch plane: the broker's answer was a linear snapshot, not a plane one; none of its items were read"])


def setUpModule():
    if "github" not in tb.KEYS:
        tb.setUpModule()


# Plane's cursor-paginated list envelope, as Plane publishes it in its own
# Python SDK: plane-sdk 0.4.0 (MIT, https://pypi.org/project/plane-sdk/0.4.0/,
# read 2026-12-18), plane/models/pagination.py `PaginatedResponse` (these
# fields required, `grouped_by`, `sub_grouped_by` and `extra_stats` optional)
# and plane/models/work_items.py `PaginatedWorkItemResponse` (`results`, a
# list). The cursor, plane/models/query_params.py: 'of the form
# "{per_page}:{page}:{offset}", e.g. 100:0:0. Use the response's next_cursor
# to fetch the next page'; plane/api/projects.py: 'follow
# response.next_cursor while response.next_page_results is True'.
PLANE_PAGE_FIELDS = ("total_count", "next_cursor", "prev_cursor", "next_page_results", "prev_page_results", "count", "total_pages",
                     "total_results", "results")
PLANE_CURSOR = r"[0-9]+:[0-9]+:[0-9]+"


class PagedPlane(tb.FakePlane):
    """test_broker's Plane 1.5.1 stand-in (its routes are the real image's,
    broker/tests/plane_routes.py), with a project's work-item list served over
    pages in the envelope above: `per_page` rows a page, every page but the
    last full, every field `PaginatedResponse` requires, and the next page
    asked for only by the `next_cursor` it handed out.

    It refuses what it cannot vouch for: a cursor not of the published form,
    one it did not hand out, or a page size that changes between pages, are a
    400 (the broker never sends them: `PlaneDesk._results` sends back
    `next_cursor` as it came). What the real server does with them was not
    checked here.

    What the real Plane 1.5.1 has shown for this call: broker/tests/plane_e2e.py
    ("the index and the snapshot of a project with items") runs
    PlaneDesk.snapshot, and so this work-items list through `_results`,
    against the lab's pinned plane-backend image in CI
    (.github/workflows/broker.yml). It does not check that a second page was
    read, so a later page from the real server is not exercised there; the
    live Plane was not called from this run. A page in `failing` answers 500, as a Plane whose
    database dropped the query does."""

    def __init__(self, now, pages, failing=()):
        super().__init__(now)
        self.pages, self.failing, self.served, self.handed = pages, set(failing), [], set()

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(tb.PLANE_URL + "/api/v1/workspaces/acme/"):]
        route, _, query = path.partition("?")
        if method == "GET" and route == f"projects/{tb.PROJECT}/work-items/":
            asked = urllib.parse.parse_qs(query)
            per_page = int(asked["per_page"][0])
            cursor = asked.get("cursor", [""])[0]
            if cursor and (not re.fullmatch(PLANE_CURSOR, cursor) or cursor not in self.handed or int(cursor.split(":")[0]) != per_page):
                return 400, b'{"error": "Invalid cursor parameter."}'
            page = int(cursor.split(":")[1]) if cursor else 0
            self.served.append(page)
            if page in self.failing:
                return 500, b'{"error": "internal error"}'
            rows = self.pages[page]
            assert len(rows) <= per_page and (page == len(self.pages) - 1 or len(rows) == per_page), "Plane fills every page but the last"
            later = page + 1 < len(self.pages)
            total = sum(len(rows) for rows in self.pages)
            next_cursor = f"{per_page}:{page + 1}:0"
            if later:
                self.handed.add(next_cursor)
            envelope = {"grouped_by": None, "sub_grouped_by": None, "total_count": total, "next_cursor": next_cursor,
                        "prev_cursor": f"{per_page}:{max(page - 1, 0)}:0", "next_page_results": later, "prev_page_results": page > 0,
                        "count": len(rows), "total_pages": len(self.pages), "total_results": total, "extra_stats": None, "results": rows}
            assert all(field in envelope for field in PLANE_PAGE_FIELDS)
            return 200, json.dumps(envelope).encode()
        return super().__call__(method, url, headers, body, timeout)


def work_item(n: int, state: str, updated: float, completed: float | None = None) -> dict:
    return {"id": f"77777777-7777-4777-8777-{n:012d}", "name": f"Item {n}", "sequence_id": n, "labels": [], "state": state, "assignees": [],
            "created_at": tb.stamp(updated), "updated_at": tb.stamp(updated), "completed_at": tb.stamp(completed) if completed else None,
            "description_html": f"<p>About {n}.</p>", "external_id": None, "external_source": None}


class ThroughTheBrokersOwnPaging(unittest.TestCase):
    """trackerread.fetch over the broker's real PlaneDesk.snapshot (its
    `_results` paging) and the route's answer for it: 200 with the document,
    or PLANE_FAILED (502) when Plane failed (broker.py `_snapshot`)."""

    def setUp(self):
        self.now = float(tb.NOW)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, "example"))
        with open(os.path.join(tmp.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(tb.PLANE_TOKEN + "\n")
        self.token_dir = tmp.name
        old = self.now - 90 * 86400
        # Page one: 500 rows, one open (ACME-1) and 499 done long before the closed window.
        first = [work_item(1, tb.TODO, old)] + [work_item(n, tb.DONE, old, old) for n in range(2, 501)]
        # Page two follows the requested descending update order.
        self.pages = [first, [work_item(501, tb.TODO, old - 60)]]

    def fetch(self, plane):
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": tb.PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        desk = broker.PlaneDesk(sites, self.token_dir, send=plane, clock=lambda: self.now, monotonic=lambda: 1000.0)

        def answer(request, _max_bytes, _timeout):
            parsed = broker.parse_snapshot_request(request.data, asks=True)
            if parsed is None:
                return broker.BAD_FEED
            projects, documents, asks, own = parsed
            try:
                document = desk.snapshot("example", projects, documents, asks=asks, own=own)
            except broker.PlaneError:
                return broker.PLANE_FAILED
            return 200, json.loads(json.dumps(document))

        return trackerread.fetch(config.parse(ACME_ONLY), "http://broker:8080", Broker.identity, answer)

    def test_a_record_on_a_later_page_reaches_the_job_and_nothing_is_said_missing(self):
        plane = PagedPlane(self.now, self.pages)
        data, problems = self.fetch(plane)
        self.assertEqual(plane.served, [0, 1], "both pages were read")
        self.assertEqual(problems, [])
        data = trackerread.unpack(trackerread.pack(data))
        self.assertEqual([i["ref"] for i in data["trackers"][0]["projects"][0]["items"]], ["ACME-1", "ACME-501"])
        self.assertEqual(trackerread.dropped(data), [])

    def test_a_later_page_that_fails_is_an_error_not_a_partial_snapshot(self):
        plane = PagedPlane(self.now, self.pages, failing={1})
        data, problems = self.fetch(plane)
        self.assertEqual(plane.served, [0, 1])
        self.assertEqual(problems, ["plane: the broker answered 502"])
        data = trackerread.unpack(trackerread.pack(data))
        self.assertEqual(data["trackers"], [], "page one's ACME-1 is not handed on as if it were the whole project")
        self.assertEqual(trackerread.dropped(data), ["the tracker snapshot could not fetch plane: the broker answered 502; none of its items were read"])

if __name__ == "__main__":
    unittest.main()
