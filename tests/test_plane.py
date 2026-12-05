"""Plane as a ticket source (docs/plane.md): business.yml's `tickets.plane`,
the issue the system files for a ready work item and its ledger line, what
the planner takes and refuses, what flows back to Plane, act.py's order,
and scripts/tickets_tick.py's two steps for Plane.

The broker's side (the Plane token, what it asks Plane, who may ask it) is
tested in broker/tests."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import fake_github as fx
from fake_github import BOT, NOW, FakeGitHub

import act
import tickets_tick as plane_tick
import plan as plan_script
from agentlib import brokerclient, config, feed, markers, planetickets, planner, projects, protected, task as tasks, trackers
from agentlib.github import ACTIONS_BOT, GitHubError

PLANE = """
tickets:
  plane:
    workspace: acme
    url: https://plane.example
    open_at_once: 3
    per_tick: 2
    projects:
      ACME:
        default_repo: ""
      OPS:
        default_repo: app
        states:
          review: In Review
"""
PROJECT = "11111111-1111-4111-8111-111111111111"
MEMBER, GUEST = "55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552"
PLANE_ISSUE = 95


def uid(n: int) -> str:
    return f"66666666-6666-4666-8666-{n:012d}"


def cfg(extra: str = PLANE):
    return config.parse(fx.BUSINESS + extra)


def item(n=7, **changes) -> dict:
    base = {"id": uid(n), "sequence_id": n, "name": "Fix the parser", "description_html": "<p>It crashes on <b>empty</b> input.</p><ul><li>one</li><li>two</li></ul>",
            "truncated": False, "labels": ["ghost-ready", "repo:app"], "state": {"name": "Todo", "group": "unstarted"}, "created_at": fx.ago(hours=1),
            "ready_by": {"id": MEMBER, "name": "nick", "role": 20, "at": fx.ago(minutes=5)}}
    base.update(changes)
    return base


def document(*items, workspace="acme", label=True, identifier="ACME") -> dict:
    return {"schema": 1, "workspace": workspace, "projects": [{"identifier": identifier, "id": PROJECT, "label": label, "items": list(items), "more": 0}]}


def parsed(raw: dict) -> dict:
    """An item as the planner sees it, after parse_items."""
    (one,), _warnings = planetickets.parse_items(document(raw), cfg().plane)
    return one


def ledger_line(repo="app", issue=501, n=7, run=fx.TICK_RUN, user=ACTIONS_BOT, at=None, ref=None):
    return fx.comment(planetickets.comment(repo, issue, uid(n), PROJECT, ref or f"ACME-{n}", run), user=user, at=at or fx.ago(hours=2))


class Config(unittest.TestCase):
    def test_absent_is_none(self):
        self.assertIsNone(fx.cfg().plane)
        self.assertEqual(fx.cfg().label("plane"), "agent-plane")

    def test_the_block(self):
        plane = cfg().plane
        self.assertEqual((plane.workspace, plane.url, plane.ready_label, plane.open_at_once, plane.per_tick), ("acme", "https://plane.example", "ghost-ready", 3, 2))
        self.assertEqual([p.identifier for p in plane.projects], ["ACME", "OPS"])
        self.assertEqual(plane.project("ACME").default_repo, "")
        self.assertEqual(plane.project("OPS").states, {"working": "group:started", "review": "In Review", "done": "group:completed", "needs": "", "closed": "",
                                                       "shipping": "", "live": "group:completed"})
        self.assertEqual(plane.item_url("ACME-7"), "https://plane.example/acme/browse/ACME-7/")

    def test_the_web_address_is_optional(self):
        plane = cfg(PLANE.replace("    url: https://plane.example\n", "")).plane
        self.assertEqual(plane.url, "")
        self.assertEqual(plane.item_url("ACME-7"), "")
        self.assertEqual(plane.item_url("ACME-7", "https://plane.lab.example"), "https://plane.lab.example/acme/browse/ACME-7/")

    def test_without_the_broker_it_is_read_by_nothing(self):
        self.assertIsNone(config.parse(fx.BUSINESS + PLANE + "accounts:\n  source: github-secrets\n").plane)

    def test_strict(self):
        for name, text in {
            "an unknown key": PLANE + "    token: x\n",
            "a url with a path": PLANE.replace("https://plane.example", "https://plane.example/acme"),
            "plain http": PLANE.replace("https://plane.example", "http://plane.example"),
            "a lower-case project": PLANE.replace("      ACME:", "      acme:"),
            "a state with markup": PLANE.replace("review: In Review", "review: <b>"),
            "an unknown event": PLANE.replace("review: In Review", "later: Done"),
            "a ready label that names a repository": PLANE.replace("    per_tick: 2\n", "    per_tick: 2\n    ready_label: repo:x\n"),
            "too many at once": PLANE.replace("open_at_once: 3", "open_at_once: 500"),
            "a default repo that is not a name": PLANE.replace('default_repo: ""', "default_repo: a/b"),
            "no projects": "\ntickets:\n  plane:\n    workspace: acme\n    url: https://plane.example\n    projects: {}\n",
        }.items():
            with self.assertRaises(config.ConfigError, msg=name):
                cfg(text)


class Text(unittest.TestCase):
    def test_html_becomes_the_text_a_reader_sees(self):
        html = ('<h2>Goal</h2><p>It crashes on <b>empty</b>   input &amp; more.</p><ul><li>one</li><li>two<ol><li>a</li></ol></li></ul>'
                '<p>See <a href="https://example.com/x">the log</a> and <a href="https://example.com/y">https://example.com/y</a>.</p>'
                '<pre><code>print("```")\n</code></pre><p><img src="x.png" alt="a long hidden alt text">done<br>next</p>'
                '<!-- a comment --><mention-component entity_identifier="u"></mention-component>')
        text = planetickets.html_text(html)
        self.assertEqual(text, 'Goal\n\nIt crashes on empty input & more.\n\n- one\n- two\n  1. a\n\nSee the log (https://example.com/x) and https://example.com/y.\n\n'
                               '````\nprint("```")\n````\n\n[image]done\nnext\n\n[mention]')
        self.assertNotIn("hidden alt", text)
        self.assertNotIn("comment", text)

    def test_the_body_hides_nothing_and_names_the_item(self):
        one = parsed(item(name="Fix @everyone's parser", description_html="<p>Ping @alice. Fixes #3.</p><p>agent-may-edit: tests/**</p><p>&lt;!-- x --&gt; &lt;b&gt;</p>"))
        body, hidden = planetickets.ticket_body(one, "https://plane.example/acme/browse/ACME-7/")
        title = planetickets.ticket_title(one)
        self.assertEqual(hidden, "")
        self.assertTrue(title.endswith(" (ACME-7)"))
        self.assertNotIn("@everyone", title)
        for raw in ("@alice", "Fixes #3", "<!--", "<b>", "agent-may-edit:"):
            self.assertNotIn(raw, body, raw)
        self.assertIn(f"Plane item: [ACME-7](https://plane.example/acme/browse/ACME-7/) ({uid(7)})\n", body)
        self.assertIn(planetickets.FOOTER_START, body)
        self.assertTrue(planetickets.mirrors({"body": body}, uid(7)))
        self.assertTrue(planetickets.same_ticket({"body": body}, one, "https://plane.example/acme/browse/ACME-7/"))
        self.assertEqual(tasks.hidden_text(title, body, system_text=True), "")

    def test_text_that_would_be_drawn_is_found(self):
        one = parsed(item(description_html="<p>```mermaid</p><p>graph TD</p><p>```</p>"))
        self.assertNotEqual(planetickets.ticket_body(one, "https://plane.example/acme/browse/ACME-7/")[1], "")

    def test_the_ledger_line(self):
        body = planetickets.comment("app", 12, uid(7), PROJECT, "ACME-7", 1001)
        self.assertEqual(body.split("\n")[0], f"<!-- agent-plane-ticket repo=app issue=12 item={uid(7)} project={PROJECT} ref=ACME-7 run=1001 -->")
        (line,) = planetickets.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["item"], line["project"], line["ref"], line["run"]), ("app", 12, uid(7), PROJECT, "ACME-7", 1001))
        self.assertEqual(planetickets.lines([fx.comment(body, user="mallory")], ACTIONS_BOT), [])
        edited = dict(fx.comment(body, user=ACTIONS_BOT, at=fx.ago(hours=1)), updated_at=fx.ago(minutes=1))
        self.assertEqual(planetickets.lines([edited], ACTIONS_BOT), [], "an edited line is no line")
        for bad in (("a/b", 12, uid(7), PROJECT, "ACME-7"), ("app", 12, "x", PROJECT, "ACME-7"), ("app", 12, uid(7), PROJECT, "acme-7")):
            with self.assertRaises(ValueError):
                planetickets.marker(*bad, 1)

    def test_the_receipt_summary(self):
        body = "Text.\n\n### Receipt\n\n**What was delivered**\n> The parser takes empty input.\n> \\- and says so.\n\n**Why**\n> because"
        self.assertEqual(planetickets.receipt_summary(body), "The parser takes empty input. - and says so.")
        self.assertEqual(planetickets.receipt_summary("no receipt"), "")

    def test_the_repository(self):
        plane = cfg().plane
        self.assertEqual(planetickets.repo_choice(parsed(item()), plane.project("ACME")), ("app", ""))
        self.assertEqual(planetickets.repo_choice(parsed(item(labels=["ghost-ready"])), plane.project("ACME")), ("", "repo-missing"))
        self.assertEqual(planetickets.repo_choice(parsed(item(labels=["ghost-ready"])), plane.project("OPS")), ("app", ""))
        self.assertEqual(planetickets.repo_choice(parsed(item(labels=["repo:a", "repo:b"])), plane.project("ACME")), ("", "repo-ambiguous"))
        self.assertEqual(planetickets.repo_choice(parsed(item(labels=["repo:a/b"])), plane.project("ACME")), ("", "repo-unknown"))

    def test_what_the_broker_sent_is_checked(self):
        plane = cfg().plane
        self.assertEqual(planetickets.parse_items(document(item(), workspace="other"), plane)[0], [])
        self.assertEqual(planetickets.parse_items({"schema": 2}, plane)[0], [])
        items, warnings = planetickets.parse_items(document(item(id="x"), item(sequence_id=True), item(labels="ghost-ready"), item(state={"group": "x"}), item(8)), plane)
        self.assertEqual([i["ref"] for i in items], ["ACME-8"])
        self.assertEqual(len(warnings), 4)
        self.assertEqual(planetickets.parse_items(document(item(), identifier="NOPE"), plane), ([], []), "only configured projects")
        self.assertEqual(planetickets.parse_items(document(item(), label=False), plane)[0], [])
        self.assertTrue(parsed(item(truncated=None))["truncated"], "anything but false is cut")
        self.assertIsNone(parsed(item(ready_by={"id": "nobody"}))["ready_by"])


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        self.gh.add_repo("paused")
        self.cfg = cfg()

    def plan(self, *items, doc=None, cfg_=None):
        plane = doc if doc is not None else (document(*items) if items else None)
        return planner.build_plan(cfg_ or self.cfg, self.gh, NOW, 2, (), plane=plane)

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_plane_ticket"]

    def keys(self, p):
        return [u["key"] for u in p["plane_updates"]]

    def ledger(self, *lines):
        self.gh.state_issue("Plane", PLANE_ISSUE, lines)

    def mirror(self, number=501, labels=("agent-filed", "agent-plane", "agent-ready"), n=7, body=None):
        one = parsed(item(n))
        text = body if body is not None else planetickets.ticket_body(one, self.cfg.plane.item_url(f"ACME-{n}"))[0]
        self.gh.items.setdefault("app", []).append(dict(fx.issue(number, labels, user=BOT, title=planetickets.ticket_title(one)), body=text,
                                                         created_at=fx.ago(hours=2)))
        self.gh.events[("app", number)] = [fx.labeled("agent-ready", actor=BOT, at=fx.ago(hours=2))] if "agent-ready" in labels else []


class Takes(Base):
    def test_nothing_without_tickets_plane(self):
        p = self.plan(item(), cfg_=fx.cfg())
        self.assertEqual((self.filed(p), p["plane_updates"], p["plane_notes"]), ([], [], []))
        self.ledger(ledger_line())
        self.mirror()
        p = self.plan(item(), cfg_=fx.cfg())
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []), "nothing is followed back either")

    def test_a_ready_item_is_filed(self):
        p = self.plan(item())
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["issue"], action["recorded"], action["item"]), ("app", 0, False, {"id": uid(7), "project_id": PROJECT, "ref": "ACME-7"}))
        self.assertEqual(action["title"], "Fix the parser (ACME-7)")
        self.assertTrue(action["body"].startswith("It crashes on empty input.\n\n- one\n- two\n\n---\n" + planetickets.FOOTER_START))
        self.assertEqual((action["by"], action["state"]), ("nick", "group:started"))
        self.assertEqual(p["write_repos"], ["app"])
        self.assertEqual(p["plane_updates"], [])

    def test_who_cannot_be_told_yet_waits_and_says_nothing(self):
        p = self.plan(item(ready_by=None))
        self.assertEqual((self.filed(p), p["plane_updates"]), ([], []))
        self.assertIn("cannot be told yet", p["plane_notes"][0]["why"])

    def test_refusals_are_said_on_the_item_once_per_version(self):
        cases = {
            "ready-by-guest": item(ready_by={"id": GUEST, "name": "visitor", "role": 5, "at": fx.ago(minutes=5)}),
            "repo-missing": item(labels=["ghost-ready"]),
            "repo-ambiguous": item(labels=["ghost-ready", "repo:app", "repo:site"]),
            "repo-excluded": item(labels=["ghost-ready", "repo:paused"]),
            "repo-unknown": item(labels=["ghost-ready", "repo:nowhere"]),
            "repo-public": item(labels=["ghost-ready", "repo:site"]),
            "too-long": item(truncated=True),
            "not-plain": item(description_html="<p>[note]: https://example.com \"what the reader does not see\"</p>"),
        }
        for rule, raw in cases.items():
            p = self.plan(raw)
            self.assertEqual(self.filed(p), [], rule)
            (update,) = p["plane_updates"]
            self.assertEqual(update["key"], f"refused/{rule}/{parsed(raw)['fingerprint']}", rule)
            self.assertEqual((update["item"], update["project"], update["state"], update["links"]), (uid(7), PROJECT, "", []), rule)
            self.assertTrue(update["text"].startswith("No ghost takes this"), rule)
        self.assertIn("never filed in a public repository", self.plan(cases["repo-public"])["plane_updates"][0]["text"])
        # Another version of the item is another key: said again once.
        self.assertNotEqual(self.keys(self.plan(cases["repo-missing"]))[0],
                            self.keys(self.plan(item(labels=["ghost-ready"], name="Fix the parser now")))[0])

    def test_the_limits(self):
        p = self.plan(item(1), item(2), item(3))
        self.assertEqual(len(self.filed(p)), 2, "per_tick")
        self.assertIn("per_tick", p["plane_notes"][0]["why"])
        # Three ready and unstarted already (five ready, two work slots): the
        # next is told it waits.
        self.ledger(*[ledger_line(issue=600 + n, n=10 + n) for n in range(5)])
        for n in range(5):
            self.mirror(600 + n, n=10 + n)
        p = self.plan(item(1))
        self.assertEqual(self.filed(p), [])
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "work"]), 2)
        self.assertEqual([k for k in self.keys(p) if k.startswith("waiting/")], [f"waiting/{parsed(item(1))['fingerprint']}"])

    def test_open_issues_no_ghost_could_start_now_hold_no_place(self):
        # Stuck, blocked on a question, on a lane: open, but no place taken.
        held = (("agent-filed", "agent-plane", "agent-ready", "agent-stuck"), ("agent-filed", "agent-plane", "agent-ready", "agent-blocked"),
                ("agent-filed", "agent-plane", "for:lead"))
        self.ledger(*[ledger_line(issue=600 + n, n=10 + n) for n in range(len(held))])
        for n, labels in enumerate(held):
            self.mirror(600 + n, labels=labels, n=10 + n)
        self.assertEqual(len(self.filed(self.plan(item(1)))), 1)

    def test_an_item_with_an_open_issue_is_not_filed_again(self):
        self.ledger(ledger_line())
        self.mirror()
        p = self.plan(item())
        self.assertEqual(self.filed(p), [])
        self.assertEqual(self.keys(p), ["picked/app/501"])

    def test_an_issue_an_earlier_tick_filed_is_taken_up(self):
        self.mirror(labels=("agent-filed", "agent-plane"))
        (action,) = self.filed(self.plan(item()))
        self.assertEqual((action["issue"], action["recorded"]), (501, False))

    def test_an_earlier_issue_that_no_longer_matches_is_refused(self):
        self.mirror(labels=("agent-filed", "agent-plane"), body=f"Edited by someone.\n\n---\nPlane item: [ACME-7](x) ({uid(7)})\nmore")
        p = self.plan(item())
        self.assertEqual(self.filed(p), [])
        self.assertEqual(self.keys(p), [f"refused/earlier-issue/{parsed(item())['fingerprint']}"])

    def test_a_closed_issue_is_filed_again_only_if_made_ready_after(self):
        self.ledger(ledger_line())
        self.gh.items["app"] = []
        closed = {"number": 501, "state": "closed", "closed_at": fx.ago(minutes=30), "labels": [], "body": ""}
        with mock.patch.object(self.gh, "issue", lambda owner, name, number: closed):
            before = item(ready_by={"id": MEMBER, "name": "nick", "role": 20, "at": fx.ago(hours=1)})
            self.assertEqual(self.filed(self.plan(before)), [], "ready before it closed: leave it")
            again = item(ready_by={"id": MEMBER, "name": "nick", "role": 20, "at": fx.ago(minutes=10)})
            self.assertEqual(len(self.filed(self.plan(again))), 1)

    def test_a_workspace_the_broker_does_not_act_in_takes_nothing(self):
        p = self.plan(doc=document(item(), workspace="other"))
        self.assertEqual(self.filed(p), [])
        self.assertTrue(any("tickets.plane.workspace" in w for w in p["warnings"]))

    def test_the_summary_has_a_plane_section(self):
        p = self.plan(item(labels=["ghost-ready"]))
        self.assertIn("### Plane", plan_script.render_summary(p))
        self.assertIn("refused (repo-missing)", plan_script.render_summary(p))

    def test_the_plan_reads_the_fetched_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "plane.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(document(item()), handle)
            self.assertEqual(plan_script.plane_inputs(self.cfg, path), document(item()))
            self.assertIsNone(plan_script.plane_inputs(fx.cfg(), path), "no tickets.plane: not read")
            self.assertIsNone(plan_script.plane_inputs(self.cfg, os.path.join(folder, "missing.json")))
            with open(path, "w") as handle:
                handle.write("{broken")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertIsNone(plan_script.plane_inputs(self.cfg, path))


class WebAddress(Base):
    def test_from_the_broker_when_business_yml_has_none(self):
        self.cfg = cfg(PLANE.replace("    url: https://plane.example\n", ""))
        doc = dict(document(item()), web="https://plane.lab.example")
        (action,) = self.filed(self.plan(doc=doc))
        self.assertIn(f"Plane item: [ACME-7](https://plane.lab.example/acme/browse/ACME-7/) ({uid(7)})\n", action["body"])
        # Neither: the footer names the item without a link.
        (action,) = self.filed(self.plan(item()))
        self.assertIn(f"Plane item: ACME-7 ({uid(7)})\n", action["body"])
        self.assertTrue(planetickets.mirrors({"body": action["body"]}, uid(7)))
        # Anything but https://host is not taken from the broker.
        self.assertEqual(planetickets.web_of({"web": "javascript:x"}), "")
        self.assertEqual(planetickets.web_of({"web": "https://a.example/path"}), "")


class Trust(Base):
    def work(self):
        return [a for a in self.plan()["actions"] if a["type"] == "work"]

    def test_the_bots_label_counts_with_its_plane_line(self):
        self.mirror()
        self.assertEqual(self.work(), [], "no line: the bot's label starts nothing")
        self.ledger(ledger_line())
        (action,) = self.work()
        self.assertEqual((action["repo"], action["issue"], action["mode"]), ("app", 501, "new"))

    def test_a_line_that_does_not_count_starts_nothing(self):
        self.mirror()
        for label, line in {
            "written by someone else": ledger_line(user="mallory"),
            "for another issue": ledger_line(issue=502),
            "from a run that is not a tick": ledger_line(run=fx.work_run("app", 501)),
            "from a run on another branch": ledger_line(run=fx.register(1301, "tick.yml", "tick", branch="feature", event="schedule")),
        }.items():
            self.gh.control_issues.clear()
            self.ledger(line)
            self.assertEqual(self.work(), [], label)

    def test_a_person_opened_issue_with_a_line_is_not_the_bots(self):
        self.gh.items["app"] = [dict(fx.issue(501, ("agent-plane", "agent-ready"), user="mallory"), body="x")]
        self.gh.events[("app", 501)] = [fx.labeled("agent-ready", actor=BOT)]
        self.ledger(ledger_line())
        self.assertEqual(self.work(), [])

    def test_a_tick_that_died_before_the_label_is_finished(self):
        self.ledger(ledger_line(at=fx.ago(minutes=20)))
        self.mirror(labels=("agent-filed", "agent-plane"))
        (action,) = self.filed(self.plan())
        self.assertEqual((action["repo"], action["issue"], action["recorded"]), ("app", 501, True))
        # Someone took the label off since: that stays.
        self.gh.events[("app", 501)] = [fx.labeled("agent-ready", actor=BOT, at=fx.ago(minutes=15)),
                                        dict(fx.labeled("agent-ready", actor="alice", at=fx.ago(minutes=10)), event="unlabeled")]
        self.assertEqual(self.filed(self.plan()), [])
        # And an old line is somebody's decision.
        self.gh.control_issues.clear()
        self.gh.events[("app", 501)] = []
        self.ledger(ledger_line(at=fx.ago(hours=3)))
        self.assertEqual(self.filed(self.plan()), [])


class FollowsBack(Base):
    def setUp(self):
        super().setUp()
        self.ledger(ledger_line())

    def test_picked_up(self):
        self.mirror()
        (update,) = self.plan()["plane_updates"]
        self.assertEqual((update["key"], update["state"], update["links"]),
                         ("picked/app/501", "group:started", [{"title": "GitHub: app#501", "url": "https://github.com/acme/app/issues/501"}]))
        self.assertIn("A ghost picked this up", update["text"])

    def test_a_pull_request_with_what_it_delivered(self):
        self.mirror()
        pull = self.gh.add_pull("app", 13, 501)
        pull["body"] = "Change.\n\n### Receipt\n\n**What was delivered**\n> The parser takes empty input.\n"
        self.gh.checks[("app", fx.SHA)] = [fx.check(status="in_progress")]
        (update,) = self.plan()["plane_updates"]
        self.assertEqual((update["key"], update["links"][0]["url"]), ("pr/app/13", "https://github.com/acme/app/pull/13"))
        self.assertIn("What was delivered: The parser takes empty input.", update["text"])

    def merged_pull(self, repo="app", number=13, issue=501, body="Done when the founders like it."):
        """A ghost's merged pull request, and its issue's Done when."""
        pull = dict(fx.pull(number, issue, repo_name=repo), state="closed", merged_at=fx.ago(minutes=5), merge_commit_sha="d" * 40,
                    body="**What was delivered**\n> Done it.\n")
        self.gh.closed_pull_map[repo] = [pull]
        self.gh.pulls[(repo, number)] = pull
        read = self.gh.issue
        self.gh.issue = lambda owner, name, number: dict(read(owner, name, number), body=body) if (name, number) == (repo, issue) else read(owner, name, number)
        return pull

    def test_merged_is_not_done_until_it_is_live(self):
        # EXAMPLE-1233: a repository that runs from its default branch is live at the merge; its
        # Done when cannot be checked by the system, so liveness alone decides.
        self.merged_pull()
        merged, live = self.plan()["plane_updates"]
        self.assertEqual((merged["key"], merged["state"]), ("merged/app/13", ""))
        self.assertIn("Merged: the ghost's pull request app#13 was merged", merged["text"])
        self.assertIn("it is shipping until it runs", merged["text"])
        self.assertIn("Done it.", merged["text"])
        self.assertEqual((live["key"], live["state"]), ("live/app/13", "group:completed"))
        self.assertIn("Done when not checkable by the system", live["text"])
        self.assertNotIn("shipping", merged)          # the broker did not say it takes the label

    def test_merged_waits_for_the_publish(self):
        self.merged_pull()
        registry = projects.parse('projects:\n  app:\n    status: active\n    about: "The web app, released by tag."\n    visibility: private\n'
                                  '    healthy: [ci-green]\n    release_by: coordinator\n    release_flow: "A v* tag on main runs release.yml."\n    shipped_by: release\n')
        with mock.patch.object(projects, "load", return_value=registry):
            merged, step = self.plan(doc=dict(document(), shipping=True))["plane_updates"]
        self.assertEqual((merged["key"], merged["state"], merged["shipping"]), ("merged/app/13", "", "publish"))
        self.assertEqual((step["key"], step["state"], step["shipping"]), ("shipping/app/13/publish", "", "publish"))
        self.assertIn("Shipping, waiting for the publish", step["text"])

    def test_merged_and_live_with_a_named_test(self):
        self.merged_pull(body="Done when tests/test_parser.py passes.")
        self.gh.checks[("app", "d" * 40)] = [fx.check(status="completed", conclusion="failure")]
        merged, step = self.plan(doc=dict(document(), shipping=True))["plane_updates"]
        self.assertEqual((step["key"], step["shipping"]), ("shipping/app/13/check/failed", "check"))
        self.gh.checks[("app", "d" * 40)] = [fx.check(status="completed", conclusion="success")]
        merged, live = self.plan(doc=dict(document(), shipping=True))["plane_updates"]
        self.assertEqual((live["key"], live["state"], live["shipping"]), ("live/app/13", "group:completed", "none"))
        self.assertIn("its Done when passed there", live["text"])

    def test_closed_without_a_merge(self):
        self.gh.closed_pull_map["app"] = [dict(fx.pull(13, 501), state="closed", merged_at=None)]
        (update,) = self.plan()["plane_updates"]
        self.assertEqual((update["key"], update["state"]), ("closed/app/501", ""))
        self.assertIn("without a merge", update["text"])

    def test_needs_a_person_with_the_reason(self):
        self.mirror(labels=("agent-filed", "agent-plane", "agent-stuck"))
        self.gh.comment_map[("app", 501)] = [fx.comment("Agents have been started on this issue 4 times.\n\nNeeds a person: do it by hand.")]
        (update,) = self.plan()["plane_updates"]
        self.assertEqual(update["key"], "needs/app/501/0")
        self.assertIn("needs a person: Agents have been started on this issue 4 times.", update["text"])

    def test_a_stuck_pull_request_needs_a_person(self):
        self.mirror()
        self.gh.add_pull("app", 13, 501, labels=("agent", "agent-stuck"))
        self.gh.comment_map[("app", 13)] = [fx.comment("The agent has stopped on this pull request.\n\nNeeds a person: fix it by hand.")]
        (update,) = self.plan()["plane_updates"]
        self.assertEqual(update["key"], "needs/app/501/0")
        self.assertIn("The agent has stopped on this pull request.", update["text"])

    def test_an_old_line_is_not_followed(self):
        self.gh.control_issues.clear()
        self.ledger(ledger_line(at=fx.ago(days=40), run=fx.register(1302, "tick.yml", "tick", event="schedule", created=fx.ago(days=40), updated=fx.ago(days=40))))
        self.mirror()
        self.assertEqual(self.plan()["plane_updates"], [])

    def test_a_repository_that_could_not_be_listed_waits(self):
        self.mirror()
        self.gh.fail["open_items:app"] = GitHubError(502, "GET", "issues", "Bad Gateway")
        p = self.plan(item())
        self.assertEqual((p["plane_updates"], self.filed(p)), ([], []))


class Feed(Base):
    def test_origin_plane_and_the_link(self):
        self.ledger(ledger_line())
        self.mirror()
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), facts=feed.collect)
        (seen,) = [s for s in p["status"]["items"] if s["number"] == 501]
        self.assertEqual(seen["plane_url"], "https://plane.example/acme/browse/ACME-7/")
        built = feed._Feed(self.cfg, self.gh, p, (), NOW, True)
        entry = built.entry("app", 501, None)
        self.assertEqual((entry["origin"], entry["plane_url"]), ("plane", "https://plane.example/acme/browse/ACME-7/"))
        # Anything else for a link is dropped.
        built.items[("app", 501)]["plane_url"] = "javascript:alert(1)"
        self.assertIsNone(built.entry("app", 501, None)["plane_url"])
        # Other entries carry no such field.
        self.assertNotIn("plane_url", built.entry("app", 77, None))


class Files(unittest.TestCase):
    """act.py, against one fake that is both the write token and the control
    repository's, so the order of everything is one list."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.actor = act.Actor(cfg(), self.gh, self.gh, "main")
        patcher = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "GITHUB_SERVER_URL": "https://github.com"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def action(self, **over):
        base = {"type": "file_plane_ticket", "repo": "app", "issue": 0, "recorded": False, "item": {"id": uid(7), "project_id": PROJECT, "ref": "ACME-7"},
                "title": "Fix the parser (ACME-7)", "body": "Body.", "by": "nick", "state": "group:started", "why": "made ready"}
        base.update(over)
        return base

    def steps(self):
        out = []
        for entry in self.gh.log:
            if entry[0] == "create_issue":
                out.append(("issue", entry[1]))
            elif entry[0] == "comment":
                out.append(("line", entry[1]))
            elif entry[0] == "add_labels":
                out.append(("label", entry[1], entry[3]))
        return out

    def test_issue_then_ledger_line_then_label_then_plane_hears(self):
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.steps(), [("issue", "control"), ("issue", "app"), ("line", "control"), ("label", "app", ("agent-ready",))])
        ticket = [e for e in self.gh.did("create_issue") if e[1] == "app"][0]
        self.assertEqual((ticket[2], ticket[3], ticket[4]), ("Fix the parser (ACME-7)", "Body.", ("agent-filed", "agent-plane")))
        self.assertTrue([e for e in self.gh.did("create_issue") if e[1] == "control"][0][2].startswith("Plane "))
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = planetickets.lines(comments, ACTIONS_BOT)
        self.assertEqual((line["repo"], line["issue"], line["item"], line["project"], line["ref"], line["run"]), ("app", 501, uid(7), PROJECT, "ACME-7", fx.TICK_RUN))
        (update,) = self.actor.plane_updates
        self.assertEqual((update["key"], update["state"], update["links"]),
                         ("picked/app/501", "group:started", [{"title": "GitHub: app#501", "url": "https://github.com/acme/app/issues/501"}]))
        self.assertIn("Made ready by nick.", update["text"])

    def test_a_vouched_item_says_so_in_its_line(self):
        self.actor.run({"actions": [self.action(vouched=True)]})
        comments = [{"body": e[3], "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW)} for e in self.gh.did("comment")]
        (line,) = planetickets.lines(comments, ACTIONS_BOT)
        self.assertTrue(line["vouched"])

    def test_a_line_that_cannot_be_written_means_no_label(self):
        self.gh.fail["comment"] = GitHubError(502, "POST", "comment", "Bad Gateway")
        self.actor.run({"actions": [self.action()]})
        self.assertNotIn("label", [s[0] for s in self.steps()])
        self.assertEqual((self.actor.failed, self.actor.plane_updates), (1, []))

    def test_an_issue_an_earlier_tick_filed_and_a_recorded_one(self):
        self.actor.run({"actions": [self.action(issue=31)]})
        self.assertEqual(self.steps(), [("issue", "control"), ("line", "control"), ("label", "app", ("agent-ready",))])
        self.gh.log.clear()
        self.actor.plane_updates.clear()
        self.actor.run({"actions": [self.action(issue=31, recorded=True)]})
        self.assertEqual(self.steps(), [("label", "app", ("agent-ready",))])
        self.assertEqual(self.actor.plane_updates, [], "the next tick's follow says it")

    def test_a_ticket_github_will_not_file_is_said_on_the_item(self):
        self.gh.fail["create_issue"] = GitHubError(410, "POST", "issues", "Gone")
        self.actor._ledger_issues["plane"] = {"number": PLANE_ISSUE}
        self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.steps(), [])
        self.assertEqual(self.actor.plane_updates[0]["key"], "refused/cannot-file/app")

    def test_the_results_file(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        plan_path, lead, plane = (os.path.join(folder, name) for name in ("plan.json", "lead.json", "plane.json"))
        with open(plan_path, "w", encoding="utf-8") as handle:
            json.dump({"actions": [self.action()]}, handle)
        with mock.patch.object(act.config, "load", lambda path=None: cfg()), mock.patch.object(act.runtime, "github_from_env", lambda name: self.gh), \
                mock.patch.object(act, "GitHub", lambda token, api=None: self.gh), mock.patch.object(act.runtime, "summary", lambda text: None), \
                mock.patch.dict(os.environ, {"AGENTS_ENABLED": "true", "GITHUB_REPOSITORY": "acme/control", "WRITE_TOKEN": "x"}), mock.patch("sys.stdout"):
            self.assertEqual(act.main([plan_path, "--lead-results", lead, "--plane-results", plane]), 0)
            with open(plane, encoding="ascii") as handle:
                self.assertEqual([u["key"] for u in json.load(handle)["updates"]], ["picked/app/501"])
            self.assertEqual(act.main([plan_path, "--plane-results", plane, "--lead-results", lead]), 0)
            self.assertEqual(act.main([plan_path, "--plane-results", plane, "--plane-results", plane]), 2)
        with open(lead, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), {"results": []})


IDENTITY = "aGVhZGVy.Y2xhaW1z.c2lnbmF0dXJl"
REQUEST_URL = "https://runner.example.invalid/idtoken?api-version=2.0"


class Broker:
    def __init__(self, case):
        self.answers, self.seen = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append({"path": self.path, "authorization": self.headers.get("Authorization"), "body": body})
                status, payload = outer.answers.pop(0) if outer.answers else (200, b'{"schema":1,"results":[]}')
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def queue(self, status, body):
        self.answers.append((status, json.dumps(body).encode() if isinstance(body, (dict, list)) else body))


class Steps(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        self.file = os.path.join(self.dir, "plane.json")
        self.plan = os.path.join(self.dir, "plan.json")
        self.results = os.path.join(self.dir, "plane-results.json")
        self.identity_asked = 0

    def run_step(self, *arguments, business=None, **changes):
        business = business or cfg()
        variables = {"AGENT_BROKER_URL": self.broker.url, "GITHUB_REPOSITORY": f"{fx.ORG}/{fx.CONTROL}", "ACTIONS_ID_TOKEN_REQUEST_URL": REQUEST_URL,
                     "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runner-request-token"}
        variables.update(changes)
        real = brokerclient.answer

        def answer(request, max_bytes=brokerclient.MAX_ANSWER_BYTES, **kwargs):
            if request.full_url.startswith("https://runner.example.invalid/"):
                self.identity_asked += 1
                return 200, {"value": IDENTITY}
            return real(request, max_bytes, **kwargs)

        out = io.StringIO()
        with mock.patch.dict(os.environ, variables), mock.patch.object(brokerclient, "answer", answer), \
                mock.patch.object(plane_tick.config, "load", lambda *a, **k: business), contextlib.redirect_stdout(out):
            for name in list(variables):
                if not variables[name]:
                    os.environ.pop(name, None)
            code = plane_tick.main([arguments[0], "plane", *arguments[1:]])
        self.assertEqual(code, 0, "never a failed tick")
        return out.getvalue()

    def warned(self, printed, words):
        warnings = [line for line in printed.splitlines() if line.startswith("::warning::")]
        self.assertTrue(warnings, printed)
        self.assertIn(words, warnings[0])

    def write(self, path, document_):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(document_, handle)

    def test_fetch_asks_for_the_configured_projects_and_leaves_the_file(self):
        self.broker.queue(200, document(item()))
        with mock.patch.object(plane_tick.policies, "load", side_effect=OSError):   # no policy.yml grooming (tests/test_groom.py has it)
            printed = self.run_step("fetch", self.file)
        self.assertIn("1 ready Plane item(s)", printed)
        (seen,) = self.broker.seen
        self.assertEqual((seen["path"], seen["authorization"]), ("/v1/plane/items", f"Bearer {IDENTITY}"))
        self.assertEqual(json.loads(seen["body"]), {"projects": ["ACME", "OPS"], "label": "ghost-ready"})
        with open(self.file, encoding="ascii") as handle:
            self.assertEqual(json.load(handle), document(item()))
        self.assertEqual(oct(os.stat(self.file).st_mode & 0o777), "0o600")

    def test_without_tickets_plane_or_a_broker_nothing_is_asked(self):
        for printed in (self.run_step("fetch", self.file, business=fx.cfg()), self.run_step("fetch", self.file, AGENT_BROKER_URL=""),
                        self.run_step("report", self.plan, self.results, business=fx.cfg())):
            self.assertIn("No Plane to", printed)
            self.assertNotIn("::warning::", printed)
        self.assertEqual((self.broker.seen, self.identity_asked), ([], 0))

    def test_failures_are_one_warning_and_no_file(self):
        for status, words in ((404, "no Plane for this business, or is older"), (403, "refused this job's identity"), (502, "Plane did not answer"),
                              (503, "cannot verify")):
            self.broker.queue(status, {"error": "x"})
            self.warned(self.run_step("fetch", self.file), words)
        self.broker.queue(200, {"schema": 2})
        self.warned(self.run_step("fetch", self.file), "not a list of Plane's items")
        self.assertFalse(os.path.exists(self.file))
        self.warned(self.run_step("fetch", self.file, AGENT_BROKER_URL="http://127.0.0.1:1"), "did not answer")

    def test_report_sends_acts_updates_first_and_each_once(self):
        picked = planetickets.update(uid(7), PROJECT, "picked/app/501", "A ghost picked this up. Made ready by nick.", state="group:started")
        later = dict(picked, text="A ghost picked this up.")
        refusal = planetickets.update(uid(8), PROJECT, "refused/repo-missing/0123456789", "No ghost takes this.")
        self.write(self.plan, {"plane_updates": [later, refusal, {"bad": 1}, dict(refusal, item="x", key="refused/y")]})
        self.write(self.results, {"updates": [picked]})
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"},
                                                         {"item": uid(8), "key": "refused/repo-missing/0123456789", "result": "failed", "why": "comment_500"}]})
        printed = self.run_step("report", self.plan, self.results)
        self.assertIn("1 update(s) posted, 0 it had already, 1 failed", printed)
        self.assertIn("the next tick sends it again", printed)
        (seen,) = self.broker.seen
        self.assertEqual(seen["path"], "/v1/plane/updates")
        self.assertEqual(json.loads(seen["body"]), {"updates": [picked, refusal]})

    def test_many_updates_go_in_batches(self):
        self.write(self.plan, {"plane_updates": [planetickets.update(uid(n), PROJECT, f"picked/app/{n}", "x") for n in range(25)]})
        self.run_step("report", self.plan, self.results)
        self.assertEqual([len(json.loads(s["body"])["updates"]) for s in self.broker.seen], [20, 5])
        self.assertEqual(self.identity_asked, 2, "one identity token per request: the broker takes each once")

    def test_updates_by_creation_key_go_apart_and_an_older_broker_holds_back_only_them(self):
        plain = planetickets.update(uid(7), PROJECT, "picked/app/501", "A ghost picked this up.")
        keyed = planetickets.update("key:ghost/1/schedule/1", "ACME", "started/app/231", "Started by the system: https://github.com/acme/app/issues/231")
        self.write(self.plan, {"plane_updates": [keyed, plain]})
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"}]})
        self.broker.queue(400, {"error": "bad request"})
        printed = self.run_step("report", self.plan, self.results)
        self.assertEqual([json.loads(s["body"])["updates"] for s in self.broker.seen], [[plain], [keyed]])
        self.assertIn("does not take updates by creation key yet", printed)
        self.assertIn("1 update(s) posted", printed)

    def test_nothing_to_tell_asks_nothing(self):
        self.write(self.plan, {"plane_updates": []})
        self.assertIn("Nothing to tell Plane", self.run_step("report", self.plan, self.results))
        self.assertEqual(self.broker.seen, [])

    def test_the_steps_hold_no_github_token(self):
        with open(plane_tick.__file__, encoding="utf-8") as handle:
            code = handle.read().split('"""', 2)[2]
        for banned in ("GitHub(", "github_from_env", "GH_TOKEN", "WRITE_TOKEN", "CONTROL_TOKEN", "GITHUB_TOKEN", "subprocess", "X-Api-Key"):
            self.assertNotIn(banned, code, banned)




class Unlandable(unittest.TestCase):
    """An update the broker could not land (its item not found by the key it
    was created with) is reported once and dropped: the tick no longer sends
    it, and the status feed warns until it expires (broker.py `unlandable`)."""

    def test_dropped_and_warned(self):
        p = planner._Planner.__new__(planner._Planner)
        p.warnings = []
        p.docs = {"plane": {"unlandable": [{"item": "key:ghost/999/schedule/1", "key": "started/app/232", "why": "no_item_for_key", "since": "x"}]},
                  "linear": None}
        keep = trackers.update("key:ghost/1/schedule/1", "OPS", "started/app/1", "Started.", [], "group:started")
        gone = trackers.update("key:ghost/999/schedule/1", "OPS", "started/app/232", "Started.", [], "group:started")
        p.ticket_updates = {"plane": [keep, gone], "linear": []}
        p.drop_unlandable()
        self.assertEqual(p.ticket_updates["plane"], [keep])
        self.assertEqual(len(p.warnings), 1)
        self.assertIn("no longer sent", p.warnings[0])

if __name__ == "__main__":
    unittest.main()


class Vouched(Base):
    """Seen on a mirrored item: the bot mirrors a tracker item into a
    GitHub issue, so its body is the bot's and an `agent-may-edit:` line in
    it never counted. It counts now when the tracker's own records (the
    broker's `written_by`: the creator and every editor of the description,
    never the text) say everyone who wrote the description is a member or
    an admin, and a member made it ready."""

    LINE_HTML = "<p>Extend the suite.</p><p>agent-may-edit: test/marketing-comment-dm-db.test.ts</p>"
    WRITERS = [{"id": MEMBER, "name": "nick", "role": 20}]

    def vouched_item(self, writers=WRITERS, **over):
        return item(description_html=self.LINE_HTML, written_by=writers, **over)

    def test_who_wrote_it_decides_not_the_text(self):
        self.assertTrue(trackers.vouched(parsed(self.vouched_item())))
        for what, raw in {
            "the broker could not tell who wrote it": self.vouched_item(writers=None),
            "nobody listed": self.vouched_item(writers=[]),
            "a guest edited the description": self.vouched_item(writers=self.WRITERS + [{"id": GUEST, "name": "visitor", "role": 5}]),
            "someone who left": self.vouched_item(writers=[{"id": MEMBER, "role": 0}]),
            "a writer in another shape": self.vouched_item(writers=[{"id": "nobody", "role": 20}]),
            "a role that is not a number": self.vouched_item(writers=[{"id": MEMBER, "role": True}]),
            "made ready by a guest": self.vouched_item(ready_by={"id": GUEST, "name": "visitor", "role": 5, "at": fx.ago(minutes=5)}),
            "who made it ready is unknown": self.vouched_item(ready_by=None),
        }.items():
            self.assertFalse(trackers.vouched(parsed(raw)), what)

    def test_the_issue_keeps_the_lines_only_when_vouched(self):
        url = self.cfg.plane.item_url("ACME-7")
        kept, hidden = planetickets.ticket_body(parsed(self.vouched_item()), url, True)
        self.assertEqual(hidden, "")
        self.assertEqual(protected.opt_ins(kept), ["test/marketing-comment-dm-db.test.ts"])
        self.assertIn("Its `agent-may-edit:` lines count", kept)
        apart, _ = planetickets.ticket_body(parsed(self.vouched_item()), url)
        self.assertEqual(protected.opt_ins(apart), [], "otherwise taken apart, as in every issue the bot files")
        self.assertNotIn("lines count", apart)

    def test_the_planner_files_it_vouched_and_the_line_says_so(self):
        (action,) = self.filed(self.plan(self.vouched_item()))
        self.assertIs(action["vouched"], True)
        self.assertEqual(protected.opt_ins(action["body"]), ["test/marketing-comment-dm-db.test.ts"])
        (plain,) = self.filed(self.plan(self.vouched_item(writers=None)))
        self.assertIs(plain["vouched"], False)
        self.assertEqual(protected.opt_ins(plain["body"]), [])
        # The ledger line's second line, and only on a vouched line.
        comment = planetickets.comment("app", 501, uid(7), PROJECT, "ACME-7", fx.TICK_RUN, vouched=True)
        self.assertEqual(comment.split("\n")[1], "<!-- agent-plane-opens -->")
        lines = planetickets.lines([fx.comment(comment, user=ACTIONS_BOT), fx.comment(planetickets.comment("app", 502, uid(8), PROJECT, "ACME-8", 1), user=ACTIONS_BOT)],
                                   ACTIONS_BOT)
        self.assertEqual([(line["issue"], line["vouched"]) for line in lines], [(501, True), (502, False)])

    def vouched_issue(self, editors=()):
        one = parsed(self.vouched_item())
        body = planetickets.ticket_body(one, self.cfg.plane.item_url("ACME-7"), True)[0]
        self.mirror(body=body)
        self.gh.edits[("app", 501)] = [{"editor": editor, "at": fx.ago(hours=1)} for editor in editors]
        return self.gh.items["app"][-1]

    def test_the_lines_count_in_the_task_with_a_vouched_line(self):
        issue = self.vouched_issue()
        task = tasks.read(self.gh, self.cfg, "app", issue, fx.ago(hours=2), f"plane:{uid(7)}")
        self.assertEqual((task.opened, task.sources), (("test/marketing-comment-dm-db.test.ts",), (f"body:plane:{uid(7)}",)))
        self.assertNotEqual(task.fingerprint, tasks.read(self.gh, self.cfg, "app", issue, fx.ago(hours=2)).fingerprint)
        self.assertEqual(tasks.read(self.gh, self.cfg, "app", issue, fx.ago(hours=2)).opened, (), "no vouched line: nothing")
        self.assertEqual(tasks.read(self.gh, self.cfg, "app", issue, fx.ago(hours=2), "plane:not-an-item").opened, ())
        # The body edited by someone else since: nothing.
        edited = self.vouched_issue(editors=("mallory",))
        self.assertEqual(tasks.read(self.gh, self.cfg, "app", edited, fx.ago(hours=2), f"plane:{uid(7)}").opened, ())
        # An issue a person opened is never the bot's, whatever is passed.
        mine = dict(issue, user={"login": "mallory"})
        self.gh.items["app"][-1] = mine
        self.assertEqual(tasks.read(self.gh, self.cfg, "app", mine, fx.ago(hours=2), f"plane:{uid(7)}").opened, ())

    def test_the_planner_and_the_work_run_fingerprint_it_alike(self):
        issue = self.vouched_issue()
        line = fx.comment(planetickets.comment("app", 501, uid(7), PROJECT, "ACME-7", fx.TICK_RUN, vouched=True), user=ACTIONS_BOT, at=fx.ago(hours=2))
        self.ledger(line)
        (action,) = [a for a in self.plan()["actions"] if a["type"] == "work"]
        expected = tasks.read(self.gh, self.cfg, "app", issue, markers.parse_epoch(action["epoch"]), f"plane:{uid(7)}").fingerprint
        self.assertEqual(action["task_hash"], expected)
        self.gh.add_repo("control")
        self.assertEqual(trackers.trusted_vouch(self.gh, self.cfg, "app", 501, NOW), f"plane:{uid(7)}")
        # A line that does not count vouches for nothing.
        for label, bad in {
            "from a run that is not a tick": fx.comment(planetickets.comment("app", 501, uid(7), PROJECT, "ACME-7", fx.work_run("app", 501), vouched=True),
                                                        user=ACTIONS_BOT, at=fx.ago(hours=2)),
            "written by someone else": fx.comment(planetickets.comment("app", 501, uid(7), PROJECT, "ACME-7", fx.TICK_RUN, vouched=True), user="mallory",
                                                  at=fx.ago(hours=2)),
        }.items():
            self.gh.control_issues.clear()
            self.ledger(bad)
            self.assertEqual(trackers.trusted_vouch(self.gh, self.cfg, "app", 501, NOW), "", label)
        # The earliest line decides: a later vouched line does not widen an unvouched one.
        self.gh.control_issues.clear()
        self.ledger(fx.comment(planetickets.comment("app", 501, uid(7), PROJECT, "ACME-7", fx.TICK_RUN), user=ACTIONS_BOT, at=fx.ago(hours=3)), line)
        self.assertEqual(trackers.trusted_vouch(self.gh, self.cfg, "app", 501, NOW), "")

    def test_the_jobs_after_prepare_take_its_answer(self):
        import work
        issue = self.vouched_issue()
        inputs = {"repo": "app", "issue": 501}
        with mock.patch.dict(os.environ, {"VOUCHED": f"plane:{uid(7)}"}):
            self.assertEqual(work.vouched_for(self.cfg, inputs, issue), f"plane:{uid(7)}")
        for given in ("", "plane:nope", f"github:{uid(7)}", f"plane:{uid(7)} "):
            with mock.patch.dict(os.environ, {"VOUCHED": given}):
                self.assertEqual(work.vouched_for(self.cfg, inputs, issue), "", given)
        with mock.patch.dict(os.environ, {"VOUCHED": f"plane:{uid(7)}"}):
            self.assertEqual(work.vouched_for(self.cfg, inputs, dict(issue, user={"login": "alice"})), "", "only an issue the bot opened")
        # Linear's line says it the same way.
        comment = trackers.LINEAR.comment("app", 501, uid(7), PROJECT, "ENG-7", fx.TICK_RUN, vouched=True)
        self.assertEqual(comment.split("\n")[1], "<!-- agent-linear-opens -->")
        self.assertTrue(trackers.LINEAR.lines([fx.comment(comment, user=ACTIONS_BOT)], ACTIONS_BOT)[0]["vouched"])
