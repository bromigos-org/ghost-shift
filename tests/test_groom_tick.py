"""One tick of the lead's grooming, end to end, against stand-ins that behave
like the real ones (docs/lead.md, "Grooming the backlog"):

  * the tracker: the broker's tests' stand-in Plane (makeplane/plane 1.5.1's
    routes; broker/tests/test_groom_backlog.py), which keeps each item's
    description and lists work items without it, as Plane does;
  * the items document: made by the broker's own code (`PlaneDesk.items`)
    from the request the tick's own code builds (tickets_tick.items_request,
    parsed by broker.parse_plane_items_request), so it has exactly the
    keys, and lacks exactly what, the live broker serves: the text of at
    most MAX_PLANE_BACKLOG_TEXTS backlog items a tick, a different few each
    tick (`offset`);
  * the lead's requests: queued in the broker's own LeadQueue as its lead
    port queues them, carried across a restart by its state file
    (state.py), and served to the tick as its pending route serves them;
  * what the tick tells Plane: the plan's updates as tickets_tick sends
    them, parsed by the broker and carried out on the stand-in.

What hid the bug: the planner's unit tests (test_groom.py) gave every
backlog row its text. The real broker does not, so a "Done when" the lead
wrote for an item was decided only on a tick that happened to read that
item's text again, and the 7 waiting requests of 2026-12-01 waited."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# The broker fixture must not redirect later engine test imports to broker/tests.
with mock.patch.object(sys, "path", [
    os.path.join(ROOT, "broker", "tests"), os.path.join(ROOT, "broker"),
    os.path.join(ROOT, "scripts"), *sys.path,
]):
    import broker  # noqa: E402
    import state  # noqa: E402
    import test_groom_backlog as plane_standin  # noqa: E402
    import tickets_tick  # noqa: E402
    import lead_tick  # noqa: E402
    from fake_github import NOW  # noqa: E402

    from agentlib import planner, trackers  # noqa: E402

    import test_groom as tg  # noqa: E402
    import test_plane as tp  # noqa: E402

# What the live broker's items document holds (broker.py `PlaneDesk.items`),
# and each project in it, with the backlog asked for.
LIVE_KEYS = {"schema", "workspace", "web", "projects", "assignment", "renders", "triage", "lanes", "groom", "keep", "relations", "unlandable", "shipping", "modules", "add_labels", "order", "facts", "rescopes", "if_unchanged", "if_wanted", "refiles_left"}   # `rescopes`: takes an update's `rescope` (docs/lead.md, "One ticket stays one card"); `add_labels`: an update adds a handoff record's labels by name (docs/plane.md, "The handoff record"); `modules`: rows say their module and an update adds one; `shipping`: takes an update's shipping label (docs/plane.md, "Shipping"); `keep`: the card keeper (docs/lead.md, "Keeping the cards true")
LIVE_PROJECT_KEYS = {"identifier", "id", "label", "items", "more", "catalog", "backlog", "backlog_more", "parts_closed", "refiles", "by_bot", "unlisted", "missing"}
# More items than the broker reads in a tick, so the item asked about is not
# read on every tick: with 60 texts a tick, 90 items (in turn: 61-90 and 1-30,
# then 31-90, then 1-60, then 61-90 and 1-30 again).
N = broker.MAX_PLANE_BACKLOG_TEXTS * 3 // 2
TARGET = N - 3
NO_DONE = tg.GOOD.replace(" Done when: a test reads a file without a final newline and gets every line.", "")
LINE = "a test reads a file without a final newline and gets every line."


class OneTick(tp.Base):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(plane_standin.SHARED + "\n")
        self.plane = plane_standin.Plane()
        for n in range(1, N + 1):
            self.plane.add(n)
            self.plane.items[plane_standin.wid(n)].update(name=f"Stop the parser from dropping the last line of file kind {n}", description_html=NO_DONE)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": plane_standin.URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: plane_standin.NOW, monotonic=lambda: 0.0)
        self.policy = tg.pol()
        self.queue = broker.LeadQueue()

    # ------------------------------------------------------------ helpers

    def fetch(self, run: int) -> dict:
        """The step "Fetch the ready tracker items" of run number `run`."""
        source = trackers.by_kind("plane")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_NUMBER": str(run)}):
            body = tickets_tick.items_request(self.cfg, source, source.settings(self.cfg), self.policy.groom)
        projects, label, options = broker.parse_plane_items_request(json.dumps(body).encode())
        doc = self.desk.items("example", projects, label, **options)
        return json.loads(json.dumps(doc))

    def leave(self, request: dict) -> None:
        """The lead leaves a request on its port (LeadPort's queueing)."""
        data = broker.parse_lead_request(json.dumps(request).encode(), "acme")
        self.assertIsNotNone(data)
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
        self.assertEqual(self.queue.add("acme", data["request_id"], text, plane_standin.NOW), "queued")

    def restart_broker(self) -> None:
        """A new broker image: the old process writes its state, the new one
        reads it back."""
        path = os.path.join(self.dir.name, "state")
        old = state.StateFile(path, {"lead": self.queue}, clock=lambda: plane_standin.NOW)
        self.assertTrue(old.acquire())
        self.assertTrue(old.write_once())
        os.close(old._lock_handle)
        self.queue = broker.LeadQueue()
        new = state.StateFile(path, {"lead": self.queue}, clock=lambda: plane_standin.NOW + 60)
        self.assertTrue(new.acquire())
        self.addCleanup(lambda: os.close(new._lock_handle))
        self.assertEqual(new.load(), {"lead": 1})

    def tick(self, run: int) -> dict:
        doc = self.fetch(run)
        pending = json.loads(self.queue.pending("acme", plane_standin.NOW + 60))["requests"]
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            plan = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": self.policy, "autostart": True},
                                      lead={"requests": pending, "policy": self.policy, "autostart": True} if pending else None)
        # "Tell the lead what became of its requests" and "Tell the trackers what the ghosts did".
        self.queue.record("acme", lead_tick._results(plan), plane_standin.NOW + 60)
        updates = tickets_tick._updates(plan.get("plane_updates"))
        if updates:
            parsed = broker.parse_plane_updates(json.dumps({"updates": updates}).encode())
            self.assertIsNotNone(parsed, "the broker takes what the tick sends")
            self.results = self.desk.updates("example", parsed)
        return plan, doc

    def row(self, doc: dict, n: int) -> dict:
        return next(r for r in doc["projects"][0]["backlog"] if r["sequence_id"] == n)

    # -------------------------------------------------------------- tests

    def test_an_item_on_the_leads_lane_reaches_the_leads_queue(self):
        """Broker and planner together. 2026-12-17: the planner listed only
        items whose text the broker read, the broker read no `for:lead`
        item's, and each side's own tests passed."""
        item = self.plane.items[plane_standin.wid(N)]
        item.update(labels=[plane_standin.LEAD_LANE], external_source="ghosts", external_id="finding/0123456789abcdef/20261201")
        plan, _doc = self.tick(1)
        self.assertEqual([e["key"] for e in plan["lead_queue"]], [f"plane/{plane_standin.wid(N)}"])

    def test_the_document_has_the_live_brokers_shape(self):
        doc = self.fetch(3)
        self.assertEqual(set(doc), LIVE_KEYS | {"reopens"})     # it takes an update's `reopen` (docs/lead.md, "Taking a closed ticket back")
        project, unknown = doc["projects"]
        self.assertEqual(set(project), LIVE_PROJECT_KEYS)
        self.assertEqual(unknown, {"identifier": "OPS", "id": None, "label": False, "items": [], "more": 0}, "a project Plane does not have")
        read = [r for r in project["backlog"] if "description_html" in r]
        self.assertEqual((len(project["backlog"]), len(read)), (N, broker.MAX_PLANE_BACKLOG_TEXTS), "every open item listed, a few texts read")

    def test_a_missing_done_when_is_written_appended_and_the_ticket_then_promoted(self):
        # Run 1: the item's text is read; it says no "Done when", so the lead is asked.
        plan, doc = self.tick(1)
        self.assertIn("description_html", self.row(doc, TARGET))
        asked = [w["key"] for w in plan["groom_words"]]
        self.assertTrue(asked, "the lead is asked for some lines")
        self.assertTrue(any(line.startswith(f"Grooming: looked at {N} open item(s) ({broker.MAX_PLANE_BACKLOG_TEXTS} with their text read this tick); promoted 0")
                            for line in plan["groom_report"]), plan["groom_report"])
        closest = next(line for line in plan["groom_report"] if line.startswith("Closest to ready: "))
        self.assertEqual(closest.count("does not say when it is done"), 3, "each of the three named, with what it lacks")
        # The lead writes ACME-27's line and queues it; the broker is then replaced by a new image.
        self.leave(tg.Words.request(None, body=LINE, n=0, request_id="d" * 32) | {"key": f"plane/{plane_standin.wid(TARGET)}",
                                                                                     "title": f"Done when for ACME-{TARGET}: keep the last line"})
        self.restart_broker()
        # Run 3: the line is decided whether or not this tick read the item's text (the broker keeps the
        # texts it read before; an item unchanged since comes from that memory).
        plan, doc = self.tick(3)
        self.assertIn({"request_id": "d" * 32, "outcome": "never", "rule": "words.added", "repo": "", "issue": 0}, plan["lead_results"])
        self.assertIn(f'"Done when" lines of the lead: 1 decided: 1 added (ACME-{TARGET}).', plan["groom_report"])
        (result,) = [r for r in self.results if r.get("done_when")]
        self.assertEqual((result["result"], result["done_when"]), ("posted", "ok"))
        self.assertTrue(self.plane.items[plane_standin.wid(TARGET)]["description_html"].endswith(f"<p><strong>Done when:</strong> {LINE}</p>"))
        self.assertEqual(json.loads(self.queue.pending("acme", plane_standin.NOW + 60))["requests"], [], "answered: nothing waits")
        # The same line again (a resend): not appended twice.
        self.leave(tg.Words.request(None, body=LINE, n=0, request_id="e" * 32) | {"key": f"plane/{plane_standin.wid(TARGET)}"})
        plan, _doc = self.tick(3)
        self.assertEqual(self.plane.items[plane_standin.wid(TARGET)]["description_html"].count("Done when"), 1)
        # Run 4: its text is read again, now with its line: decision-ready, promoted through the take path.
        plan, doc = self.tick(4)
        self.assertIn("description_html", self.row(doc, TARGET))
        (filed,) = [a for a in plan["actions"] if a["type"] == "file_plane_ticket"]
        self.assertIn(f"Promoted: ACME-{TARGET} to app (decision-ready under policy.yml; best first: a live alarm, what was asked for first, a date that must start now, then priority, then age).",
                      plan["groom_report"])
        self.assertEqual((filed["item"]["ref"], filed["how"], filed["repo"]), (f"ACME-{TARGET}", "lead", "app"))
        self.assertTrue(any(line.startswith(f"Grooming: looked at {N} open item(s)") and "promoted 1" in line for line in plan["groom_report"]),
                        plan["groom_report"])

    def test_without_the_backlog_the_tick_says_why_grooming_did_not_run(self):
        doc = self.fetch(1)
        for project in doc["projects"]:
            project.pop("backlog", None)
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            plan = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": self.policy, "autostart": True})
        self.assertEqual(plan["groom_report"], ["Grooming did not run this tick: the account broker's answer holds no backlog (it was not asked for one, "
                                                "or listed none)."])
        plan = planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": tg.pol(extra=""), "autostart": True})
        self.assertEqual(plan["groom_report"], ["Grooming did not run this tick: policy.yml has no `groom:` with `enabled: true`."])


class ImportIsolation(unittest.TestCase):
    def test_importing_the_broker_fixture_preserves_engine_test_module_resolution(self) -> None:
        done = subprocess.run(
            [sys.executable, "-c", "import test_groom_tick; import test_linear; print(test_linear.__file__)"],
            cwd=HERE, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), os.path.join(HERE, "test_linear.py"))


if __name__ == "__main__":
    unittest.main()
