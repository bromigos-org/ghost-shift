"""`tracker-read` (agentlib/trackerread.py; docs/schedules.md): a scheduled
job's read-only snapshot of the company's tracker, fetched by the observe
job, written into the model's snapshot as `_tracker.json` with a section in
`index.md`; never with `auto_start` or `web`, and a run that read it files
nothing in a public repository."""

import base64
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)

import doctor as doctor_steps
import schedule
from agentlib import config, runtime, schedules, trackerread
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

PLANE_BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    projects:
      ACME:
        default_repo: ""
  linear:
    workspace: acme
    documents: Founders meetings
    teams:
      ENG:
        default_repo: ""
"""

PLANE_ANSWER = {"schema": 1, "kind": "plane", "workspace": "acme", "web": "https://plane.example", "documents": [], "documents_note": "",
                "projects": [{"identifier": "ACME", "id": "11111111-1111-4111-8111-111111111111", "more": 0, "items": [
                    {"ref": "ACME-7", "url": "https://plane.example/acme/browse/ACME-7/", "title": "Fix the parser", "state": "Todo", "group": "unstarted",
                     "assignees": ["nick"], "labels": ["meeting:2026-11-29"], "updated_at": "2026-11-29T10:00:00Z", "text": "It crashes.", "truncated": False,
                     "evil": "dropped"},
                    "not an item"]}]}
LINEAR_ANSWER = {"schema": 1, "kind": "linear", "workspace": "acme", "web": "https://linear.app", "documents_note": "",
                 "documents": [{"title": "Founders call 2026-11-29", "url": "https://linear.app/acme/document/x", "updated_at": "2026-11-29T20:00:00Z",
                                "text": "## Notes", "truncated": False}],
                 "projects": [{"identifier": "ENG", "id": "22222222-2222-4222-8222-222222222222", "more": 2, "items": [
                     {"ref": "ENG-1883", "url": "javascript:alert(1)", "title": "Pricing page", "state": "Todo", "group": "unstarted", "assignees": [],
                      "labels": [], "updated_at": None, "text": "0 clicks", "truncated": False}]}]}


def config_with_trackers():
    return config.parse(PLANE_BUSINESS)


class Broker:
    """Stands in for the broker's snapshot routes: one identity token each."""

    def __init__(self):
        self.asked = []
        self.tokens = 0
        self.status = {"plane": 200, "linear": 200}

    def identity(self, audience):
        self.tokens += 1
        return f"id-token-{self.tokens}"

    def answer(self, request, max_bytes, timeout):
        kind = request.full_url.split("/v1/", 1)[1].split("/", 1)[0]
        self.asked.append((request.full_url, request.get_header("Authorization"), json.loads(request.data)))
        return self.status[kind], {"plane": PLANE_ANSWER, "linear": LINEAR_ANSWER}[kind]


class Fetching(unittest.TestCase):
    def test_each_tracker_with_its_own_identity_token_and_checked_shapes(self):
        broker = Broker()
        data, problems = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        self.assertEqual(problems, [])
        self.assertEqual([url for url, _a, _b in broker.asked], ["http://broker:8080/v1/plane/snapshot", "http://broker:8080/v1/linear/snapshot"])
        self.assertEqual([auth for _u, auth, _b in broker.asked], ["Bearer id-token-1", "Bearer id-token-2"])
        self.assertEqual([body for _u, _a, body in broker.asked], [{"projects": ["ACME"], "documents": ""}, {"projects": ["ENG"], "documents": "Founders meetings"}])
        plane, linear = data["trackers"]
        self.assertEqual(len(plane["projects"][0]["items"]), 1, "an item of another shape is dropped")
        self.assertNotIn("evil", plane["projects"][0]["items"][0])
        self.assertIsNone(linear["projects"][0]["items"][0]["url"], "only an https address")
        self.assertEqual(linear["documents"][0]["title"], "Founders call 2026-11-29")

    def test_a_tracker_that_cannot_be_read_is_a_problem_line(self):
        broker = Broker()
        broker.status["linear"] = 502
        data, problems = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        self.assertEqual(problems, ["linear: the broker answered 502"])
        self.assertEqual([t["kind"] for t in data["trackers"]], ["plane"])
        self.assertEqual(data["could_not_fetch"], problems)

    def test_pack_and_unpack(self):
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        self.assertEqual(trackerread.unpack(trackerread.pack(data)), data)
        for bad in ("", "not base64!", base64.b64encode(b"[1]").decode(), base64.b64encode(b'{"schema": 2, "trackers": []}').decode()):
            self.assertIsNone(trackerread.unpack(bad), bad)

    def test_a_snapshot_too_large_drops_items_and_says_so(self):
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        item = data["trackers"][0]["projects"][0]["items"][0]
        # Titles that do not compress, so items must go for it to fit in one
        # environment string (Linux: 128 KiB each) even with no description.
        data["trackers"][0]["projects"][0]["items"] = [dict(item, title=os.urandom(120).hex(), text=os.urandom(700).hex()) for _ in range(1500)]
        packed = trackerread.pack(data)
        self.assertTrue(packed.startswith("z:"))
        self.assertLessEqual(len(packed), trackerread.MAX_PACKED_CHARS)
        back = trackerread.unpack(packed)
        project = back["trackers"][0]["projects"][0]
        self.assertGreater(project["more"], 0)
        self.assertEqual(len(project["items"]) + project["more"], 1500, "every item dropped is counted")
        self.assertEqual(back["trackers"][0]["bounds"]["text_chars"], 0)

    def test_descriptions_are_cut_before_any_item_is_dropped(self):
        """2026-12-11: 400 open items with long descriptions are past the
        sealed form's bound; every one stays listed, the cut is stated."""
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        item = data["trackers"][0]["projects"][0]["items"][0]
        project = data["trackers"][0]["projects"][0]
        project["items"] = [dict(item, ref=f"ACME-{n}", text=os.urandom(750).hex()) for n in range(1, 401)]
        project["closed"] = [dict(item, ref=f"ACME-{n}", group="completed", closed_at="2026-12-10T10:00:00Z", text="") for n in range(500, 800)]
        back = trackerread.unpack(trackerread.pack(data))
        project = back["trackers"][0]["projects"][0]
        self.assertEqual((len(project["items"]), project["more"], len(project["closed"]), project["closed_more"]), (400, 0, 300, 0))
        self.assertLess(back["trackers"][0]["bounds"]["text_chars"], 1500)
        self.assertTrue(all(len(i["text"]) <= back["trackers"][0]["bounds"]["text_chars"] for i in project["items"]))

    def test_the_closed_items_and_the_bounds_are_kept(self):
        broker = Broker()
        answer = json.loads(json.dumps(LINEAR_ANSWER))
        answer["bounds"] = {"open_items": 400, "closed_items": 300, "closed_days": 30, "closed_since": "2026-11-11T00:00:00Z", "text_chars": 1500, "x": 1}
        answer["projects"][0].update(listed_all=False, closed_more=4, closed=[
            {"ref": "ENG-90", "url": "https://linear.app/acme/issue/ENG-90/x", "title": "Shipped", "state": "Done", "group": "completed",
             "assignees": [], "labels": ["Bug"], "updated_at": "2026-12-10T10:00:00Z", "closed_at": "2026-12-10T09:00:00Z", "key": "meeting/2026-11-29/L0001"}])
        with mock.patch.dict(LINEAR_ANSWER, answer):
            data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        linear = data["trackers"][1]
        self.assertEqual(linear["bounds"], {"open_items": 400, "closed_items": 300, "closed_days": 30, "closed_since": "2026-11-11T00:00:00Z", "text_chars": 1500})
        [closed] = linear["projects"][0]["closed"]
        self.assertEqual((closed["ref"], closed["group"], closed["closed_at"], closed["labels"], closed["key"]),
                         ("ENG-90", "completed", "2026-12-10T09:00:00Z", ["Bug"], "meeting/2026-11-29/L0001"))
        self.assertEqual((linear["projects"][0]["closed_more"], linear["projects"][0]["listed_all"]), (4, False))
        self.assertEqual(trackerread.unpack(trackerread.pack(data)), data)
        self.assertIn("the tracker snapshot left out 4 recently closed item(s) of linear ENG", trackerread.dropped(data))
        self.assertIn("the tracker snapshot did not read every open item of linear ENG (more than the broker reads)", trackerread.dropped(data))
        named = trackerread.narrowed(data, ["ENG-90", "ENG-1883", "ENG-5"])["named"]
        self.assertEqual(named, {"open": ["ENG-1883"], "not_listed": ["ENG-5"], "closed": ["ENG-90"]})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        index = trackerread.write_into(tmp.name, data)
        self.assertIn("- linear `acme`: 1 open item(s) of ENG, 2 more not listed (not every open item of ENG was read); 1 closed in the last 30 days, "
                      "4 more not listed; 1 document(s) of the meetings' project", index)
        self.assertIn("Its bounds: at most 400 open and 300 closed item(s), closed since 2026-11-11T00:00:00Z", index)

    def test_what_was_left_out_is_said_by_project(self):
        data = {"schema": 1, "trackers": [{"kind": "plane", "projects": [{"identifier": "BROMI", "items": [], "more": 12},
                                                                         {"identifier": "OPS", "items": [], "more": 0}]}]}
        self.assertEqual(trackerread.dropped(data), ["the tracker snapshot left out 12 item(s) of plane BROMI (too large to hand on whole)"])
        self.assertEqual(trackerread.dropped(None), [])

    def test_the_file_form_is_read_only_when_its_hash_matches(self):
        import hashlib
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        whole = trackerread.pack(data, trackerread.MAX_FILE_CHARS)
        path = os.path.join(mkdtemp(), "tracker-snapshot.txt")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(whole)
        good = hashlib.sha256(whole.encode()).hexdigest()
        self.assertEqual(trackerread.load("", path, good), data)
        self.assertIsNone(trackerread.load("", path, "0" * 64), "a file whose hash does not match is not read")
        self.assertEqual(trackerread.load(trackerread.pack(data), path, "0" * 64), data, "then the environment form")

    def test_an_older_uncompressed_snapshot_still_reads(self):
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        import json
        plain = base64.b64encode(json.dumps(data).encode()).decode()
        self.assertEqual(trackerread.unpack(plain), data)
        self.assertIsNone(trackerread.unpack("z:" + base64.b64encode(b"not zlib").decode()))

    def test_written_into_the_snapshot_and_index(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, "index.md"), "w", encoding="utf-8") as handle:
            handle.write("# Snapshot\n")
        broker = Broker()
        data, _ = trackerread.fetch(config_with_trackers(), "http://broker:8080", broker.identity, broker.answer)
        trackerread.write_into(tmp.name, data)
        with open(os.path.join(tmp.name, "_tracker.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), data)
        with open(os.path.join(tmp.name, "index.md"), encoding="utf-8") as handle:
            index = handle.read()
        self.assertIn("## The tracker (`_tracker.json`)", index)
        self.assertIn("- plane `acme`: 1 open item(s) of ACME", index)
        self.assertIn("- linear `acme`: 1 open item(s) of ENG, 2 more not listed; 1 document(s) of the meetings' project", index)
        missing = tempfile.TemporaryDirectory()
        self.addCleanup(missing.cleanup)
        trackerread.write_into(missing.name, None)
        self.assertFalse(os.path.exists(os.path.join(missing.name, "_tracker.json")))
        with open(os.path.join(missing.name, "index.md"), encoding="utf-8") as handle:
            self.assertIn("Could not be fetched", handle.read())


class Loader(unittest.TestCase):
    BASE = "---\nname: Brief\nwhen: weekdays 07:00\ntools: [{tools}]\n{extra}---\nWrite the brief for the founders from the tracker.\n"

    def test_never_with_auto_start_web_or_as_a_doctor(self):
        self.assertIn("tracker-read", schedules.parse("brief", self.BASE.format(tools="github-read, tracker-read", extra="")).tools)
        self.assertIn("tracker-read", schedules.parse("brief", self.BASE.format(tools="tracker-read", extra="may_file: 2\n")).tools)
        for tools, extra in (("github-read, tracker-read", "may_file: 2\nauto_start: true\n"), ("web, tracker-read", ""),
                             ("github-read, lab-read, tracker-read", "kind: doctor\n")):
            with self.assertRaises(schedules.ScheduleError, msg=(tools, extra)):
                schedules.parse("brief", self.BASE.format(tools=tools, extra=extra))

    def test_a_run_that_read_the_tracker_files_nothing_in_a_public_repository(self):
        cfg = fx.cfg()
        repos = [fx.repo("app"), fx.repo("site", public=True)]
        plain = schedules.parse("brief", self.BASE.format(tools="web", extra="may_file: 2\nvisibility: public\n"))
        self.assertEqual(schedule.allowed_targets(cfg, plain, repos, repos, [], False, False), ["site"])
        tracked = schedules.parse("brief", self.BASE.format(tools="tracker-read", extra="may_file: 2\nvisibility: public\n"))
        self.assertEqual(schedule.allowed_targets(cfg, tracked, repos, repos, [], False, False), [])
        both = schedules.parse("brief", self.BASE.format(tools="github-read, tracker-read", extra="may_file: 2\nvisibility: public\n"))
        self.assertEqual(schedule.allowed_targets(cfg, both, repos, [repos[1]], [], True, False), [])

    def test_documents_is_linear_only(self):
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "\ntickets:\n  plane:\n    workspace: acme\n    documents: Meetings\n    projects:\n      ACME:\n        default_repo: \"\"\n")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "\ntickets:\n  linear:\n    workspace: acme\n    documents: \"<x>\"\n    teams:\n      ENG:\n        default_repo: \"\"\n")
        self.assertEqual(config_with_trackers().linear.documents, "Founders meetings")


class ObserveJob(unittest.TestCase):
    def test_the_observe_job_fetches_the_snapshot_and_skips_the_lab_when_not_asked(self):
        broker = Broker()
        outputs, posted = {}, []
        env = {"AGENT_BROKER_URL": "http://broker:8080", "TRACKER_READ": "true", "LAB_READ": "false"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "load", config_with_trackers), \
             mock.patch.object(runtime, "set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(doctor_steps, "hand_on", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch("agentlib.brokerclient.identity_token", broker.identity), mock.patch("agentlib.brokerclient.answer", broker.answer), \
             mock.patch("agentlib.brokerclient.post", lambda *a, **k: posted.append(a) or (200, {})), mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(doctor_steps.observe(), 0)
        # Only the company's capability card (docs/capabilities.md), never the lab's numbers.
        self.assertEqual([call[1] for call in posted], ["/v1/capabilities"], "no lab numbers asked for")
        self.assertNotIn("lab", outputs)
        self.assertEqual(len(trackerread.unpack(outputs["tracker"])["trackers"]), 2)


if __name__ == "__main__":
    unittest.main()
