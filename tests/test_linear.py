"""Linear as a ticket source (docs/linear.md), the second source behind the
one interface (agentlib/trackers.py): business.yml's `tickets.linear`, the
issue filed for a ready Linear issue and its `Linear` ledger line, what the
planner takes and refuses, what flows back, act.py's order, the tick's
steps, the status feed; and Plane and Linear side by side, each on its own.

The broker's side (the Linear key, what it asks Linear, who may ask) is
tested in broker/tests/test_linear.py, against a fake Linear API."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
import plan as plan_script
import tickets_tick
from agentlib import config, feed, markers, planner, trackers
from agentlib.github import ACTIONS_BOT
from test_plane import IDENTITY, PLANE, REQUEST_URL, Broker
from test_plane import document as plane_document
from test_plane import item as plane_item

LINEAR = """
tickets:
  linear:
    workspace: acme
    open_at_once: 3
    per_tick: 2
    teams:
      ENG:
        default_repo: ""
      OPS:
        default_repo: app
        states:
          review: In Review
"""
BOTH = PLANE + LINEAR[len("\ntickets:\n"):].join(("\n", ""))
TEAM = "11111111-1111-4111-8111-111111111112"
MEMBER, GUEST = "55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552"
LINEAR_ISSUE = 96
SOURCE = trackers.LINEAR


def uid(n: int) -> str:
    return f"77777777-7777-4777-8777-{n:012d}"


def cfg(extra: str = LINEAR):
    return config.parse(fx.BUSINESS + extra)


def item(n=7, **changes) -> dict:
    base = {"id": uid(n), "sequence_id": n, "name": "Fix the parser", "description": "It crashes on **empty** input.\n\n- one\n- two",
            "truncated": False, "labels": ["ghost-ready", "repo:app"], "state": {"name": "Todo", "group": "unstarted"}, "created_at": fx.ago(hours=1),
            "ready_by": {"id": MEMBER, "name": "nick", "role": 15, "at": fx.ago(minutes=5)}}
    base.update(changes)
    return base


def document(*items, workspace="acme", label=True, identifier="ENG") -> dict:
    return {"schema": 1, "workspace": workspace, "web": "https://linear.app",
            "projects": [{"identifier": identifier, "id": TEAM, "label": label, "items": list(items), "more": 0}]}


def parsed(raw: dict, settings=None) -> dict:
    (one,), _warnings = SOURCE.parse_items(document(raw), settings or cfg().linear)
    return one


def ledger_line(repo="app", issue=501, n=7, run=fx.TICK_RUN, user=ACTIONS_BOT, at=None):
    return fx.comment(SOURCE.comment(repo, issue, uid(n), TEAM, f"ENG-{n}", run), user=user, at=at or fx.ago(hours=2))


class Config(unittest.TestCase):
    def test_the_block(self):
        linear = cfg().linear
        self.assertIsNone(cfg().plane)
        self.assertEqual(cfg().trackers, ("linear",))
        self.assertEqual((linear.kind, linear.workspace, linear.url, linear.ready_label, linear.open_at_once, linear.per_tick),
                         ("linear", "acme", "", "ghost-ready", 3, 2))
        self.assertEqual([p.identifier for p in linear.projects], ["ENG", "OPS"])
        self.assertEqual(linear.project("OPS").states["review"], "In Review")
        # Linear's web app, unless business.yml or the broker says otherwise.
        self.assertEqual(linear.item_url("ENG-7"), "https://linear.app/acme/issue/ENG-7")
        self.assertEqual(linear.item_url("ENG-7", "https://linear.example"), "https://linear.example/acme/issue/ENG-7")
        self.assertEqual(fx.cfg().label("linear"), "agent-linear")

    def test_both_at_once(self):
        both = cfg(BOTH)
        self.assertEqual(both.trackers, ("plane", "linear"))
        self.assertEqual((both.plane.kind, both.linear.kind), ("plane", "linear"))

    def test_without_the_broker_it_is_read_by_nothing(self):
        self.assertIsNone(config.parse(fx.BUSINESS + LINEAR + "accounts:\n  source: github-secrets\n").linear)

    def test_strict(self):
        for name, text in {
            "projects, which is Plane's word": LINEAR.replace("teams:", "projects:"),
            "an unknown key": LINEAR + "    token: x\n",
            "a lower-case team": LINEAR.replace("      ENG:", "      eng:"),
            "an unknown tracker": "\ntickets:\n  jira:\n    workspace: acme\n",
            "a url with a path": LINEAR.replace("    open_at_once: 3\n", "    url: https://linear.app/acme\n    open_at_once: 3\n"),
        }.items():
            with self.assertRaises(config.ConfigError, msg=name):
                cfg(text)


class Text(unittest.TestCase):
    def test_markdown_stays_except_images(self):
        text = trackers.markdown_text("A **b**\r\n\r\n![shot](https://uploads.linear.app/x.png)\n\n```\n![kept](x)\n```\n\n\n\nend  ")
        self.assertEqual(text, "A **b**\n\n[image]\n\n```\n![kept](x)\n```\n\nend")

    def test_the_body_names_the_linear_issue_and_hides_nothing(self):
        one = parsed(item(description="Ping @alice. Fixes #3.\n\nagent-may-edit: tests/**\n\n<!-- x --> <b>"))
        url = cfg().linear.item_url("ENG-7")
        body, hidden = SOURCE.ticket_body(one, url)
        self.assertEqual(hidden, "")
        for raw in ("@alice", "Fixes #3", "<!--", "<b>", "agent-may-edit:"):
            self.assertNotIn(raw, body, raw)
        self.assertIn(f"Linear item: [ENG-7](https://linear.app/acme/issue/ENG-7) ({uid(7)})\n", body)
        self.assertIn("Filed for a ghost from Linear.", body)
        self.assertTrue(SOURCE.mirrors({"body": body}, uid(7)))
        self.assertFalse(trackers.PLANE.mirrors({"body": body}, uid(7)), "a Plane footer is not a Linear one")
        self.assertTrue(SOURCE.same_ticket({"body": body}, one, url))

    def test_a_reference_definition_is_not_plain(self):
        one = parsed(item(description='[note]: https://example.com "what the reader does not see"'))
        self.assertNotEqual(SOURCE.ticket_body(one, "")[1], "")

    def test_the_ledger_line(self):
        body = SOURCE.comment("app", 12, uid(7), TEAM, "ENG-7", 1001)
        self.assertEqual(body, f"<!-- agent-linear-ticket repo=app issue=12 item={uid(7)} project={TEAM} ref=ENG-7 run=1001 -->\n"
                               "app#12: mirrored from Linear ENG-7 for a ghost")
        (line,) = SOURCE.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["item"], line["project"], line["ref"]), ("app", 12, uid(7), TEAM, "ENG-7"))
        self.assertEqual(trackers.PLANE.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT), [], "a Linear line is not a Plane line")

    def test_what_the_broker_sent_is_checked(self):
        linear = cfg().linear
        self.assertEqual(SOURCE.parse_items(document(item(), workspace="other"), linear)[0], [])
        items, warnings = SOURCE.parse_items(document(item(id="ENG-7"), item(description=None), item(8)), linear)
        self.assertEqual([i["ref"] for i in items], ["ENG-8"])
        self.assertEqual(len(warnings), 2)
        self.assertIn("Linear team ENG", warnings[0])
        # Plane's field is not Linear's.
        self.assertEqual(SOURCE.parse_items(document(dict(item(), description_html="<p>x</p>", description=None)), linear)[0], [])


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        self.cfg = cfg()

    def plan(self, *items, doc=None, cfg_=None, **more):
        tickets = {"linear": doc if doc is not None else (document(*items) if items else None), **more}
        return planner.build_plan(cfg_ or self.cfg, self.gh, NOW, 2, (), tickets=tickets)

    def filed(self, p, kind="linear"):
        return [a for a in p["actions"] if a["type"] == f"file_{kind}_ticket"]

    def keys(self, p):
        return [u["key"] for u in p["linear_updates"]]

    def ledger(self, *lines):
        self.gh.state_issue("Linear", LINEAR_ISSUE, lines)

    def mirror(self, number=501, labels=("agent-filed", "agent-linear", "agent-ready"), n=7):
        one = parsed(item(n))
        body = SOURCE.ticket_body(one, self.cfg.linear.item_url(f"ENG-{n}"))[0]
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, labels, user=BOT, title=trackers.ticket_title(one)), body=body,
                                                         created_at=fx.ago(hours=2)))
        self.gh.events[("app", number)] = [fx.labeled("agent-ready", actor=BOT, at=fx.ago(hours=2))] if "agent-ready" in labels else []


class Takes(Base):
    def test_nothing_without_tickets_linear(self):
        p = self.plan(item(), cfg_=fx.cfg())
        self.assertEqual((self.filed(p), p["linear_updates"], p["linear_notes"]), ([], [], []))

    def test_a_ready_issue_is_filed(self):
        p = self.plan(item())
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["issue"], action["recorded"], action["item"]), ("app", 0, False, {"id": uid(7), "project_id": TEAM, "ref": "ENG-7"}))
        self.assertEqual(action["title"], "Fix the parser (ENG-7)")
        self.assertTrue(action["body"].startswith("It crashes on **empty** input.\n\n- one\n- two\n\n---\nFiled for a ghost from Linear."))
        self.assertIn(f"Linear item: [ENG-7](https://linear.app/acme/issue/ENG-7) ({uid(7)})", action["body"])
        self.assertEqual((action["by"], action["state"]), ("nick", "group:started"))
        self.assertEqual(p["write_repos"], ["app"])
        self.assertEqual((p["linear_updates"], p["plane_updates"]), ([], []))
        self.assertIn("### Linear", plan_script.render_summary(self.plan(item(labels=["ghost-ready"]))))
        self.assertEqual(plan_script.describe(action), "file Linear's ticket for a ghost and start it")

    def test_refusals_are_said_on_the_issue(self):
        cases = {
            "ready-by-guest": item(ready_by={"id": GUEST, "name": "visitor", "role": 5, "at": fx.ago(minutes=5)}),
            "repo-missing": item(labels=["ghost-ready"]),
            "repo-ambiguous": item(labels=["ghost-ready", "repo:app", "repo:site"]),
            "repo-public": item(labels=["ghost-ready", "repo:site"]),
            "too-long": item(truncated=True),
            "not-plain": item(description='[note]: https://example.com "what the reader does not see"'),
        }
        for rule, raw in cases.items():
            p = self.plan(raw)
            self.assertEqual(self.filed(p), [], rule)
            (update,) = p["linear_updates"]
            self.assertEqual(update["key"], f"refused/{rule}/{parsed(raw)['fingerprint']}", rule)
            self.assertEqual((update["item"], update["project"]), (uid(7), TEAM), rule)
            self.assertTrue(update["text"].startswith("No ghost takes this"), rule)
        self.assertIn("for ENG in business.yml", self.plan(cases["repo-missing"])["linear_updates"][0]["text"])

    def test_an_issue_whose_only_repository_is_excluded_says_so(self):
        # NORTHWIND's tick, 2026-12-09: "1 refused: repo-missing" for an issue that names only a repository
        # business.yml leaves out (`exclude_repos`). Said as that, by name, when the issue names it outright.
        self.gh.add_repo("paused")
        for how, raw in (("its Repository: line", item(labels=["ghost-ready"], description="Repository: paused\n\nIt crashes.")),
                         ("a reference", item(labels=["ghost-ready"], description="Follows paused#12: it crashes."))):
            with self.subTest(how):
                p = self.plan(raw)
                self.assertEqual(self.filed(p), [])
                (update,) = p["linear_updates"]
                self.assertEqual(update["key"], f"refused/repo-excluded/{parsed(raw)['fingerprint']}")
                self.assertIn("ghosts do not work on `paused`", update["text"])
                self.assertIn("1 repo excluded: paused", p["ready_held"]["line"])
                self.assertNotIn("repo-missing", p["ready_held"]["line"])

    def test_a_phrase_never_names_an_excluded_repository(self):
        # ticket 2008, 2026-12-09: "the agents' event topic" was read as the control repository `agents`, and the
        # issue was told "ghosts do not work on `agents` (the control repo)". A word of the title names nothing.
        self.gh.add_repo("paused")
        self.gh.add_repo("control")
        for raw in (item(labels=["ghost-ready"], name="Fix the parser in paused"), item(labels=["ghost-ready"], name="Move the control's event topic"),
                    item(labels=["ghost-ready"])):
            p = self.plan(raw)
            (update,) = p["linear_updates"]
            self.assertEqual(update["key"], f"refused/repo-missing/{parsed(raw)['fingerprint']}", raw["name"])
            self.assertIn("1 which repo? (none set)", p["ready_held"]["line"])
            self.assertNotIn("repo excluded", p["ready_held"]["line"])

    def test_who_cannot_be_told_yet_waits(self):
        p = self.plan(item(ready_by=None))
        self.assertEqual((self.filed(p), p["linear_updates"]), ([], []))
        self.assertIn("Linear has not written its history", p["linear_notes"][0]["why"])

    def test_the_limits_are_linears_own(self):
        # Five ready, two work slots: three wait as ready issues, unstarted.
        self.ledger(*[ledger_line(issue=600 + n, n=10 + n) for n in range(5)])
        for n in range(5):
            self.mirror(600 + n, n=10 + n)
        p = self.plan(item(1))
        self.assertEqual(self.filed(p), [])
        waiting = [u for u in p["linear_updates"] if u["key"].startswith("waiting/")]
        self.assertIn("3 items from Linear already wait as ready issues no ghost has started (at most 3, tickets.linear.open_at_once)", waiting[0]["text"])


class Trust(Base):
    def test_the_bots_label_counts_with_its_linear_line(self):
        self.mirror()
        self.assertEqual([a for a in self.plan()["actions"] if a["type"] == "work"], [], "no line: the bot's label starts nothing")
        self.ledger(ledger_line())
        (action,) = [a for a in self.plan()["actions"] if a["type"] == "work"]
        self.assertEqual((action["repo"], action["issue"]), ("app", 501))

    def test_the_plan_names_each_ticket_the_ghosts_took_by_its_reference(self):
        self.mirror()
        self.ledger(ledger_line(), ledger_line(n=8, user="mallory"))
        self.assertEqual(self.plan()["linear_refs"], {uid(7): "ENG-7"}, "only the lines that count")

    def test_a_tick_that_died_before_the_label_is_finished(self):
        self.ledger(ledger_line(at=fx.ago(minutes=20)))
        self.mirror(labels=("agent-filed", "agent-linear"))
        (action,) = self.filed(self.plan())
        self.assertEqual((action["issue"], action["recorded"]), (501, True))


class FollowsBack(Base):
    def setUp(self):
        super().setUp()
        self.ledger(ledger_line())

    def test_picked_then_a_pull_request_then_merged(self):
        self.mirror()
        (update,) = self.plan()["linear_updates"]
        self.assertEqual((update["key"], update["state"], update["project"]), ("picked/app/501", "group:started", TEAM))
        self.gh.add_pull("app", 13, 501)["body"] = "**What was delivered**\n> The parser takes empty input.\n"
        self.gh.checks[("app", fx.SHA)] = [fx.check(status="in_progress")]
        (update,) = self.plan()["linear_updates"]
        self.assertEqual(update["key"], "pr/app/13")
        self.gh.items["app"] = []
        self.gh.closed_pull_map["app"] = [dict(fx.pull(13, 501), state="closed", merged_at=fx.ago(minutes=5))]
        (update,) = self.plan()["linear_updates"]
        self.assertEqual((update["key"], update["state"]), ("merged/app/13", ""))  # shipping, not done

    def test_the_ghost_on_each_followed_item_for_the_hub(self):
        self.mirror()
        self.assertEqual(self.plan()["linear_ghosts"], {}, "no start line yet: no ghost")
        line = markers.run_marker("start", "app", 501, fx.EPOCH, "new", 1, run=fx.TICK_RUN, ghost={"id": "deepwire", "assigned_by": "role"})
        self.gh.run_ledger(fx.comment(line + "\nnote", user=ACTIONS_BOT))
        self.assertEqual(self.plan()["linear_ghosts"], {uid(7): "deepwire"})

    def test_needs_a_person(self):
        self.mirror(labels=("agent-filed", "agent-linear", "agent-stuck"))
        self.gh.comment_map[("app", 501)] = [fx.comment("Needs a person: do it by hand.")]
        (update,) = self.plan()["linear_updates"]
        self.assertTrue(update["key"].startswith("needs/app/501/"))
        self.assertIn("needs a person", update["text"])


class SideBySide(Base):
    """Plane and Linear in one business: each its own ledger, label,
    limits and updates; neither sees the other's items."""

    def test_each_on_its_own(self):
        self.cfg = cfg(BOTH)
        p = self.plan(item(), plane=plane_document(plane_item()))
        (lin,), (pla,) = self.filed(p), self.filed(p, "plane")
        self.assertEqual((lin["item"]["ref"], pla["item"]["ref"]), ("ENG-7", "ACME-7"))
        self.assertIn("Linear item:", lin["body"])
        self.assertIn("Plane item:", pla["body"])
        # A Linear ledger line follows back to Linear only.
        self.ledger(ledger_line())
        self.mirror()
        p = self.plan()
        self.assertEqual(([u["key"] for u in p["linear_updates"]], p["plane_updates"]), (["picked/app/501"], []))

    def test_a_linear_mirror_is_not_a_plane_one(self):
        self.cfg = cfg(BOTH)
        self.mirror(labels=("agent-filed", "agent-linear"))
        p = self.plan(plane=plane_document(plane_item()))
        (action,) = self.filed(p, "plane")
        self.assertEqual(action["issue"], 0, "the Linear issue's body is not taken for the Plane item's")


class Feed(Base):
    def test_origin_linear_and_the_link(self):
        self.ledger(ledger_line())
        self.mirror()
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), facts=feed.collect)
        (seen,) = [s for s in p["status"]["items"] if s["number"] == 501]
        self.assertEqual(seen["linear_url"], "https://linear.app/acme/issue/ENG-7")
        built = feed._Feed(self.cfg, self.gh, p, (), NOW, True)
        entry = built.entry("app", 501, None)
        self.assertEqual((entry["origin"], entry["linear_url"]), ("linear", "https://linear.app/acme/issue/ENG-7"))
        self.assertNotIn("plane_url", entry)
        built.items[("app", 501)]["linear_url"] = "javascript:alert(1)"
        self.assertIsNone(built.entry("app", 501, None)["linear_url"])


class Files(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.actor = act.Actor(cfg(), self.gh, self.gh, "main")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_SERVER_URL": "https://github.com"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def action(self, **over):
        base = {"type": "file_linear_ticket", "repo": "app", "issue": 0, "recorded": False, "item": {"id": uid(7), "project_id": TEAM, "ref": "ENG-7"},
                "title": "Fix the parser (ENG-7)", "body": "Body.", "by": "nick", "state": "group:started", "why": "made ready"}
        base.update(over)
        return base

    def test_issue_then_ledger_line_then_label_then_linear_hears(self):
        self.actor.run({"actions": [self.action()]})
        kinds = [(e[0], e[1]) for e in self.gh.log if e[0] in ("create_issue", "comment", "add_labels")]
        self.assertEqual(kinds, [("create_issue", "control"), ("create_issue", "app"), ("comment", "control"), ("add_labels", "app")])
        self.assertTrue([e for e in self.gh.did("create_issue") if e[1] == "control"][0][2].startswith("Linear "))
        ticket = [e for e in self.gh.did("create_issue") if e[1] == "app"][0]
        self.assertEqual(ticket[4], ("agent-filed", "agent-linear"))
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = SOURCE.lines(comments, ACTIONS_BOT)
        self.assertEqual((line["issue"], line["ref"], line["project"]), (501, "ENG-7", TEAM))
        (update,) = self.actor.ticket_updates["linear"]
        self.assertEqual((update["key"], update["project"]), ("picked/app/501", TEAM))
        self.assertEqual(self.actor.plane_updates, [])
        self.assertEqual(self.actor.results[-1][0], "Linear ticket started")

    def test_the_results_files(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        plan_path, plane, linear = (os.path.join(folder, name) for name in ("plan.json", "plane-results.json", "linear-results.json"))
        with open(plan_path, "w", encoding="utf-8") as handle:
            json.dump({"actions": [self.action()]}, handle)
        with mock.patch.object(act.config, "load", lambda path=None: cfg()), mock.patch.object(act.runtime, "github_from_env", lambda name: self.gh), \
                mock.patch.object(act, "GitHub", lambda token, api=None: self.gh), mock.patch.object(act.runtime, "summary", lambda text: None), \
                mock.patch.dict(os.environ, {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": "acme/control", "WRITE_TOKEN": "x"}), mock.patch("sys.stdout"):
            self.assertEqual(act.main([plan_path, "--plane-results", plane, "--linear-results", linear]), 0)
        with open(linear, encoding="ascii") as handle:
            self.assertEqual([u["key"] for u in json.load(handle)["updates"]], ["picked/app/501"])
        with open(plane, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"updates": []})

    def test_the_plan_reads_the_fetched_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "linear.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(document(item()), handle)
            self.assertEqual(plan_script.tracker_inputs(cfg(), "linear", path), document(item()))
            self.assertIsNone(plan_script.tracker_inputs(fx.cfg(), "linear", path), "no tickets.linear: not read")
            self.assertIsNone(plan_script.tracker_inputs(cfg(), "jira", path))


class Steps(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.dir = self.enterContext(tempfile.TemporaryDirectory())

    def run_step(self, *arguments, business=None):
        variables = {"AGENT_BROKER_URL": self.broker.url, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL,
                     "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runner-request-token"}
        real = tickets_tick.brokerclient.answer

        def answer(request, max_bytes=tickets_tick.brokerclient.MAX_ANSWER_BYTES, **kwargs):
            if request.full_url.startswith("https://runner.example.invalid/"):
                return 200, {"value": IDENTITY}
            return real(request, max_bytes, **kwargs)

        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(tickets_tick.brokerclient, "answer", answer), \
                mock.patch.object(tickets_tick.config, "load", lambda *a, **k: business or cfg()), contextlib.redirect_stdout(out):
            self.assertEqual(tickets_tick.main(list(arguments)), 0, "never a failed tick")
        return out.getvalue()

    def test_fetch_one_source(self):
        self.broker.queue(200, document(item()))
        printed = self.run_step("fetch", "linear", os.path.join(self.dir, "linear.json"))
        self.assertIn("1 ready Linear item(s)", printed)
        (seen,) = self.broker.seen
        self.assertEqual((seen["path"], json.loads(seen["body"])), ("/v1/linear/items", {"projects": ["ENG", "OPS"], "label": "ghost-ready", "start": ["ghosts"],
                                                                                          "waiting": ["activation-gated", "money-alert", "needs-founder"]}))

    def test_a_broker_from_before_the_founders_labels_is_asked_for_the_changed_lately(self):
        self.broker.queue(400, {"error": "bad request"})
        self.broker.queue(200, document(item()))
        printed = self.run_step("fetch", "linear", os.path.join(self.dir, "linear.json"))
        self.assertIn("1 ready Linear item(s)", printed)
        self.assertEqual([json.loads(s["body"])["waiting"] for s in self.broker.seen], [["activation-gated", "money-alert", "needs-founder"], True])

    def test_the_tick_form_does_every_configured_source_into_its_file(self):
        self.broker.queue(200, plane_document(plane_item()))
        self.broker.queue(200, document(item()))
        self.broker.queue(200, {"schema": 1, "choices": [], "next": 0})
        self.broker.queue(200, {"schema": 1, "questions": []})
        self.broker.queue(200, {"schema": 1, "asks": []})
        printed = self.run_step("fetch", self.dir, business=cfg(BOTH))
        # The business's own `on: call` jobs add the calendar read for events (docs/schedules.md, "Before a call"): not this test's.
        self.assertEqual([s["path"] for s in self.broker.seen if s["path"] != "/v1/google/calendar"],
                         ["/v1/plane/items", "/v1/linear/items", "/v1/sessions/choices", "/v1/sessions/questions", "/v1/sessions/asks"], "and the choices people made on cards")
        self.assertIn("1 ready Plane item(s)", printed)
        self.assertIn("1 ready Linear item(s)", printed)
        with open(os.path.join(self.dir, "linear.json"), encoding="ascii") as handle:
            self.assertEqual(json.load(handle)["projects"][0]["identifier"], "ENG")
        # Only Linear configured: Plane is not asked, quietly.
        self.broker.seen.clear()
        self.broker.queue(200, document(item()))
        self.broker.queue(200, {"schema": 1, "choices": [], "next": 0})
        self.broker.queue(200, {"schema": 1, "questions": []})
        self.broker.queue(200, {"schema": 1, "asks": []})
        printed = self.run_step("fetch", self.dir)
        self.assertEqual([s["path"] for s in self.broker.seen if s["path"] != "/v1/google/calendar"],
                         ["/v1/linear/items", "/v1/sessions/choices", "/v1/sessions/questions", "/v1/sessions/asks"])
        self.assertIn("No Plane to ask", printed)
        self.assertNotIn("::warning::", printed)

    def test_report_reads_each_sources_results_and_one_failing_leaves_the_other(self):
        plan = os.path.join(self.dir, "plan.json")
        picked = trackers.update(uid(7), TEAM, "picked/app/501", "Builder · Max picked this up.")
        with open(plan, "w", encoding="utf-8") as handle:
            json.dump({"plane_updates": [trackers.update(uid(8), TEAM, "picked/app/9", "x")], "linear_updates": []}, handle)
        with open(os.path.join(self.dir, "linear-results.json"), "w", encoding="utf-8") as handle:
            json.dump({"updates": [picked]}, handle)
        self.broker.queue(404, {"error": "not found"})
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"}]})
        printed = self.run_step("report", plan, self.dir, business=cfg(BOTH))
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/plane/updates", "/v1/linear/updates"])
        self.assertIn("::warning::Plane: the account broker has no Plane", printed)
        self.assertIn("Linear: 1 update(s) posted", printed)
        self.assertEqual(json.loads(self.broker.seen[1]["body"]), {"updates": [picked]})


class OwnCopy(unittest.TestCase):
    """22 Dec 2026: an item handed over again after its first copy was closed
    without a merge got a second copy, which the size check called the same as
    the first and stopped. 4 of one company's tickets waited so since 11
    December; 18 of our own 80 "duplicates" were the item's own earlier copy."""

    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.gh.closed["app"] = [{"number": 9, "title": "Fix the parser (ENG-7)", "body": "", "state": "closed", "state_reason": "not_planned",
                                  "closed_at": fx.ago(days=3), "labels": []}]

    def plan(self, *, ready, events, split=(), first=7, handed=True, labels=(), request=None, open_first=False):
        from test_sizecheck import pol
        self.gh.items["app"] = []
        if open_first:
            self.gh.add_issue("app", 9, labels=("agent-working",))
            self.gh.items["app"][-1].update(title="Fix the parser (ENG-7)", body="")
        self.gh.add_issue("app", 12, labels=("agent-filed", "agent-linear", *(("agent-ready",) if ready else ()), *labels), user=fx.BOT)
        self.gh.items["app"][-1].update(title="Fix the parser (ENG-7)", body="It crashes on empty input.")
        self.gh.events[("app", 12)] = events
        self.gh.state_issue("Linear", 21, [ledger_line(issue=9, n=first), ledger_line(issue=12)])
        self.gh.state_issue("Split", 11, list(split))
        policy = pol()
        return planner.build_plan(cfg(), self.gh, fx.NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": [request] if request else [], "policy": policy, "autostart": True},
                                  tickets={"linear": document(*([item()] if handed else []))})

    ON = staticmethod(lambda **ago: fx.labeled("agent-ready", fx.BOT, fx.ago(**ago)))
    OFF = staticmethod(lambda who=fx.BOT, **ago: dict(fx.labeled("agent-ready", who, fx.ago(**ago)), event="unlabeled"))

    def line(self, of=9):
        from test_sizecheck import split_line
        return split_line("size/app/12/20261127T150000Z", outcome="duplicate", rule="duplicate.model", children=[], of=of, at=fx.ago(hours=4))

    def test_an_items_own_earlier_copy_is_not_offered_as_the_same_ticket(self):
        self.gh.closed["app"] = []
        p = self.plan(ready=True, events=[self.ON(minutes=5)], open_first=True)
        self.assertEqual([(e["issue"], e["candidates"]) for e in p["size_queue"]], [(12, [])])
        p = self.plan(ready=True, events=[self.ON(minutes=5)], first=8, open_first=True)
        self.assertEqual([[c["issue"] for c in e["candidates"]] for e in p["size_queue"]], [[9]], "another item's copy still is")

    def test_one_stopped_for_that_starts_again_once(self):
        off = [self.ON(hours=5), self.OFF(hours=4)]
        p = self.plan(ready=False, events=off, split=[self.line()], labels=("for:lead",))
        (again,) = [a for a in p["actions"] if a["type"] == "size_again"]
        self.assertEqual((again["repo"], again["number"], again["of"], again["lanes"]), ("app", 12, 9, ["for:lead"]))
        self.assertIn("app", p["write_repos"])
        writes = mock.Mock()
        doer = mock.Mock(cfg=cfg(), need_write=lambda: writes)
        act.Actor.size_again(doer, again)
        self.assertEqual([c[0] for c in writes.method_calls], ["remove_label", "add_labels", "comment"])
        self.assertEqual((writes.remove_label.call_args[0][3], writes.add_labels.call_args[0][3]), ("for:lead", ["agent-ready"]))
        # The label is back: it is not checked again, and starts whole.
        p = self.plan(ready=True, events=[*off, self.ON(minutes=5)], split=[self.line()])
        self.assertEqual((p["size_queue"], [a["type"] for a in p["actions"] if a["type"] in ("size", "size_again")]), ([], []))
        self.assertEqual([a["issue"] for a in p["actions"] if a["type"] == "work"], [12])

    def test_nothing_says_the_lead_grooms_a_tracker_it_does_not_groom(self):
        by_bot = item(8, ready_by={"id": MEMBER, "name": "ghosts", "role": 15, "bot": True, "at": fx.ago(minutes=5)})
        for groom, said in ((False, "a person hands it over: nothing grooms Linear here"), (True, "the lead grooms it instead")):
            with self.subTest(groom=groom):
                from test_groom import pol as groom_pol
                p = planner.build_plan(cfg(), self.gh, NOW, 2, (), tickets={"linear": {**document(by_bot), "groom": groom}},
                                       ghost_policy={"policy": groom_pol(), "autostart": True})
                self.assertIn(f"Linear ready items: 1 made ready by a bot ({said})", p["ready_held"]["line"])

    def test_it_stays_off_where_the_check_was_not_what_stopped_it(self):
        off = [self.ON(hours=5), self.OFF(hours=4)]
        for name, over in {
            "another item's copy": {"first": 8},
            "the item is not handed over any more": {"handed": False},
            "a person took the label off": {"events": [self.ON(hours=5), self.OFF("nick", hours=4)]},
            "it started again since, and was stopped": {"events": [*off, self.ON(hours=2), self.OFF(hours=1)]},
            "it is stuck": {"labels": ("agent-stuck",)},
            "it started again and stopped for a person's answer": {"events": [*off, self.ON(hours=2), self.OFF(hours=1)], "labels": ("agent-blocked",)},
            "the check never called it a duplicate": {"split": []},
        }.items():
            with self.subTest(name):
                p = self.plan(**{"ready": False, "events": off, "split": [self.line()], **over})
                self.assertEqual([a for a in p["actions"] if a["type"] == "size_again"], [])


if __name__ == "__main__":
    unittest.main()
