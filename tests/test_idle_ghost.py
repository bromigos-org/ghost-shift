"""A tracker item that still names a ghost nobody runs (agentlib/idleghost.py;
docs/lead.md, "A ghost that let go"). On 2026-12-22 383 open items sat in the
backlog with the ghost of a closed copy still on them, and the lead passes
over what a named ghost has."""

import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import test_assignment as ta
import test_groom as tg
import test_plane as tp
import test_plane_regroom as tr
import test_repos_unread as away
import test_triage_lead as tl
import test_unstick as tu
import tickets_tick
import plan as plan_step
from agentlib import doctor, heldcopies, idleghost, feed, markers, planner, policy as policies, stillfound, ticketlinks, trackeritems, triage, unstick
from agentlib.github import ACTIONS_BOT

FREE = tg.GROOM + "  free_idle: true\n"
IDLE = "still names a ghost that no longer works on it"


def on(ghost="builder", **over) -> dict:
    member = {"builder": ta.FANDROID, "ghosts": ta.SHARED, "vector": ta.VECTOR, "triage": ta.CHIMERA}[ghost]
    row = tg.row(7, **{"assignees": [{"id": member, "ghost": ghost, "bot": True}], "state": {"name": "Backlog", "group": "backlog"}, **over})
    if ghost != "ghosts" and "description_html" not in over:
        row.pop("description_html")            # the broker reads no such text of what a ghost holds
        row.setdefault("given_at", "")         # no person gave it to that ghost
    return row


class Plans(unittest.TestCase):
    """Whole plans, with the copy app#501 of ACME-7 closed."""
    looks_again = True          # the broker reads a replacement once more before the close (`if_wanted`)
    by_bot = ()                 # rows of the broker's list of that name, whole

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}
        self.copy = tr.closed(tr.SYSTEM, "not_planned", ["agent-filed", "agent-plane"])
        read = self.gh.issue
        self.gh.issue = lambda owner, name, number: dict(self.copy, number=number) if (name, number) not in self.shown() else read(owner, name, number)
        self.ledger(tp.ledger_line(at=fx.ago(days=3)))
        self.proved()

    def proved(self, evidence="tests/test_parser.py holds it since #77 (0a1b2c3).", closers=(77,), merged=(77,)):
        """What GitHub says about how app#501 was done: the ghost's evidence, and the pull requests that close it."""
        for number in {*closers, *merged}:
            self.gh.pulls[("app", number)] = {"number": number, "merged_at": fx.ago(days=4) if number in merged else None}
        self.gh.comment_map[("app", 501)] = [fx.comment(f"Already done: the agent found nothing to change. The agent's evidence:\n\n> {evidence}", fx.BOT)] if evidence else []
        self.gh.closers = {("app", 501): [{"number": n, "repo": "acme/app", "merged_at": self.gh.pulls[("app", n)]["merged_at"]} for n in closers]}

    def shown(self):
        return {(name, item["number"]) for name, items in self.gh.items.items() for item in items}

    def ledger(self, *lines):
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, list(lines))

    def plan(self, *rows, policy=FREE, open_pulls=(), keep=True, lab={}, refiles=(), more=0, searched=None, closed=(), told=True):
        """`searched`: the client that `groom_pulls` itself asks, in place of what a test says it found."""
        doc = dict(tg.document(*rows), accounts=ta.ACCOUNTS, assignment=True, if_unchanged=True, if_wanted=self.looks_again)
        if keep:
            doc["keep"] = True
            doc["projects"][0]["keep"] = {"cards": [], "closed": [{"id": tp.uid(9), "ref": "ACME-9", "key": key, "group": group, "updated_at": at} for key, group, at in (
                (*each, fx.ago(days=1))[:3] for each in closed)]}
        doc["refiles_left"] = told          # a broker whose `refiles` holds what a narrowing left over too
        doc["projects"][0]["backlog_more"] = more
        listed = doc["projects"][0]["backlog"]
        doc["projects"][0].update(backlog=[r for r in listed if not r.get("by_bot")], by_bot=[{k: v for k, v in r.items() if k not in ("by_bot", "description_html")} for r in listed if r.get("by_bot")] + list(self.by_bot))
        if refiles is not None:
            doc["projects"][0]["refiles"] = [dict(zip(("key", "ref", "group"), each)) for each in refiles]
        found = lambda _self, identifiers, state="merged": {"ACME": list(open_pulls)} if state == "open" and open_pulls is not None else \
            {} if state == "open" else {"ACME": []}
        with mock.patch.object(planner._Planner, "groom_pulls", planner._Planner.groom_pulls if searched else found):
            self.p = planner.build_plan(ta.cfg(), searched or self.gh, NOW, 2, (), plane=doc, ghosts=ta.registry(), lab_pulls=lab,
                                        ghost_policy={"policy": tg.pol(policy), "autostart": True})
        return [u for u in self.p["plane_updates"] if u["key"].startswith(idleghost.PREFIXES)]

    def note(self):
        return next(n["why"] for n in self.p["plane_notes"] if n["ref"] == "backlog")


class Tick(Plans):
    def test_the_ghost_comes_off_and_the_comment_keeps_who_had_it(self):
        (update,) = self.plan(on())
        self.assertEqual((update["item"], update["key"], update["assignee"], update["state"]), (tp.uid(7), f"idle/app/501/{NOW:%Y%m%d}", ta.SHARED, ""))
        self.assertIn("Builder · Max had this and no longer works on it: its GitHub copy app#501 was closed without a merge", update["text"])
        self.assertEqual([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"], [], "taking it off starts nothing")
        (sent,) = tickets_tick._updates([update])
        self.assertEqual(sent["assignee"], ta.SHARED, "the step that sends keeps it")

    def test_once_off_the_lead_grooms_it_like_any_other(self):
        self.assertEqual(self.plan(on("ghosts")), [])
        self.assertEqual(self.p["idle_ghosts"]["count"], 0)
        self.assertIn("ACME-7", " ".join(str(a) for a in self.p["actions"]), "promoted: a new copy is filed")

    def test_it_is_named_as_that_whoever_filed_it(self):
        for system in (False, True):
            self.plan(on(system=system, key="finding/ab12/20261220" if system else None))
            self.assertIn(f"1 {IDLE}", self.note(), system)
            self.assertNotIn("system's own proposal", self.note())

    def test_off_it_is_counted_and_nothing_is_written(self):
        self.assertEqual(self.plan(on(), policy=tg.GROOM), [])
        self.assertIn(f"1 {IDLE}", self.note())
        self.assertEqual((self.p["idle_ghosts"]["count"], self.p["idle_ghosts"]["long"], self.p["idle_ghosts"]["frees"]), (1, 1, False))
        self.assertFalse(tg.pol(tg.GROOM).groom.free_idle, "off unless a business turns it on")

    def test_what_is_not_idle(self):
        person = {"id": tp.MEMBER, "ghost": None, "bot": False}
        ghost = on()["assignees"][0]
        for name, row in {"a person is on it too": on(assignees=[ghost, person]), "a bot the tracker does not know": on(assignees=[ghost, {"id": "x", "ghost": None, "bot": True}]),
                          "the lead's own": on("vector"), "nobody": on(assignees=[]), "in review": on(state={"name": "In Review", "group": "started"})}.items():
            with self.subTest(name):
                self.assertEqual((self.plan(row), self.p["idle_ghosts"]["count"]), ([], 0))
        names = [{"number": 9, "title": "Keep the last line (ACME-7)", "body": "", "repo": "app", "created_at": fx.ago(hours=1)}]
        self.assertEqual(self.plan(on(), open_pulls=names), [], "a pull request that names it")
        self.assertEqual(self.plan(on(), open_pulls=[dict(names[0], title="Another", body="So the next brief can say it (ACME-7).")]), [], "or only mentions it")
        self.assertEqual(self.plan(on(), open_pulls=[dict(names[0], title="fix-acme-7")]), [], "however it is written")
        for branch, count in (("nick/fix-acme-7-parser", 0), ("nick/fix-acme-71", 1)):
            with mock.patch.object(self.gh, "open_pulls", lambda _o, _r: [{"number": 9, "title": "Another", "body": None, "head": {"ref": branch}}]):
                self.assertEqual(len(self.plan(on())), count, "a person's branch, which the search does not know")
        with mock.patch.object(self.gh, "open_pulls", side_effect=planner.GitHubError(502, "GET", "pulls", "no")):
            self.assertEqual((self.plan(on()), self.p["idle_ghosts"]["count"]), ([], 1), "not read: counted, not touched")
        self.assertEqual(len(self.plan(on(), open_pulls=[dict(names[0], title="Another (ACME-71)")])), 1)

    def test_a_ghost_that_left_the_cast(self):
        """Its copies may be older than the ledgers: no ledger says how the try ended, so it is not simply built a second time."""
        self.ledger(tp.ledger_line(at=fx.ago(days=3), ghost="static"))
        self.assertEqual((self.plan(on(), policy=tg.GROOM), self.p["idle_ways"]), ([], {"lead-ended": ["ACME-7"]}), "off, it is only counted")

    def test_an_account_the_register_does_not_know_is_nobodys(self):
        """The old cast's accounts left the register on 2026-12-09 with 129 items on them: nobody read those again."""
        stranger = lambda name="static": {"id": "ab" * 16, "ghost": None, "bot": True, "unknown": name}
        row = on(assignees=[stranger()])
        self.ledger(tp.ledger_line(at=fx.ago(days=3), ghost="static"))
        said = [fx.comment("<!-- a mark -->This ticket is split into ACME-20 and ACME-21.", user=fx.BOT, id=1),
                dict(fx.comment("Start it at once.", user="stranger", id=2), author_association="NONE")]
        read, unread = self.gh.comments, mock.Mock(side_effect=planner.GitHubError(502, "GET", "comments", "no"))
        asked = lambda answer: mock.patch.object(self.gh, "comments", lambda o, repo, n, since=None: answer() if (repo, n) == ("app", 501) else read(o, repo, n, since))
        with asked(lambda: said):
            (update,) = self.plan(row)
        # No ledger says how that try ended, so it is not simply built a second time: the lead decides, with what was said last.
        self.assertEqual((update["key"], update["lane"], update["state"], update.get("assignee")), (f"idlelead/app/501/{NOW:%Y%m%d}", "for:lead", "", None))
        self.assertIn('No ledger says how app#501 ended; its last comment: "This ticket is split into ACME-20 and ACME-21."', update["text"])
        self.assertIn("static had this and no longer works on it", update["text"])
        self.assertEqual(self.p["idle_ways"], {"lead-ended": ["ACME-7"]})
        # A person the business names is read, whatever GitHub tells the App of their membership.
        with asked(lambda: said + [dict(fx.comment("Built in ACME-22.", user=ta.cfg().allowed_actors[0], id=3), author_association="NONE")]):
            self.assertIn('its last comment: "Built in ACME-22."', self.plan(row)[0]["text"])
        with asked(unread):
            self.assertEqual((self.plan(row), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "not read: it waits")
        # On its list the account comes off.
        (update,) = self.plan(on(assignees=[stranger()], labels=["for:lead"]))
        self.assertEqual((update["key"], update["assignee"]), (f"idle/app/501/{NOW:%Y%m%d}", ta.SHARED))
        self.assertEqual([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"], [], "taking it off starts nothing")
        # Off: counted and named, nothing written or started, though a broker may send its text.
        for text in ({}, {"description_html": tg.GOOD}):
            self.assertEqual(self.plan(on(assignees=[stranger()], **text), policy=tg.GROOM), [], text)
            self.assertEqual([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"], [], text)
            self.assertIn(f"1 {IDLE}", self.note())
        said = [line for line in self.p["groom_report"] if "ghost register" in line]
        self.assertEqual(len(said), 1, "once a tick")
        self.assertIn("does not know: static (1). Such an account counts as nobody's: with `groom.free_idle` on", said[0])
        self.assertEqual(self.p["idle_ghosts"]["unknown"], {"count": 1, "accounts": [("static", 1)]})
        # A person beside it, one nobody named, or one a person has just given it to: as for any ghost.
        person = {"id": tp.MEMBER, "ghost": None, "bot": False}
        for name, other in (("a person", on(assignees=[stranger(), person])), ("no name for it", on(assignees=[stranger(""), ])), ("handed over", on(assignees=[stranger()], given_at=fx.ago(hours=1)))):
            self.assertEqual((self.plan(other), self.p["idle_ghosts"]["count"]), ([], 0), name)
        self.plan(on())
        self.assertEqual((self.p["idle_ghosts"]["unknown"]["count"], [line for line in self.p["groom_report"] if "ghost register" in line]), (0, []))

    def test_an_open_copy_a_run_or_a_pull_request_keeps_the_ghost_on(self):
        base = lambda: (self.plan(on()), self.p["idle_ghosts"]["count"])
        self.assertEqual(base()[1], 1)
        # A newer copy, older line last or first.
        self.gh.add_issue("app", 502, labels=("agent-ready",), actor=fx.BOT, user=fx.BOT)
        for lines in ((501, 502), (502, 501)):
            self.ledger(*[tp.ledger_line(issue=n, at=fx.ago(hours=9 - k)) for k, n in enumerate(lines)])
            self.assertEqual(base(), ([], 0), lines)
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 502]
        self.ledger(tp.ledger_line(at=fx.ago(days=3)))
        self.gh.add_pull("app", 12, 501)
        self.assertEqual(base(), ([], 0), "a pull request from the closed copy's branch")
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 12]
        self.gh.pulls.pop(("app", 12))
        self.assertEqual(base()[1], 1)

    def test_what_a_person_gave_to_the_ghost_since_its_last_try_stays(self):
        self.assertEqual((self.plan(on(given_at=fx.ago(hours=1))), self.p["idle_ghosts"]["count"]), ([], 0), "a new hand-over")
        self.assertEqual(len(self.plan(on(given_at=fx.ago(days=9)))), 1, "that one was tried, and its copy closed")
        row = on()
        del row["given_at"]
        self.assertEqual((self.plan(row), self.p["idle_ghosts"]["count"]), ([], 1), "not read this tick, or by a broker from before")
        self.assertIn("1 could not be read this tick", json.dumps(self.p))

    def test_what_a_bot_assigned_is_looked_at_here_alone(self):
        for by_bot in ({"by_bot": True}, {}):
            asked = []
            with mock.patch.object(planner._Planner, "idle_ghosts_feed", lambda p: asked.extend(p.lead_lane_items()) or {}):
                self.plan(on("ghosts", labels=["for:lead"], description_html=tg.GOOD, **by_bot), tg.row(30), policy=tg.GROOM)
            self.assertEqual(len(asked), 0 if by_bot else 1, "nor does the lead's own list hear of it")
        self.assertEqual((self.plan(on(by_bot=True), tg.row(30), policy=tg.GROOM), self.p["idle_ghosts"]["count"]), ([], 1), "counted all the same")
        self.assertEqual(len(self.plan(on(by_bot=True), tg.row(30))), 1, "and with it on, its ghost comes off")

    def test_once_its_ghost_is_off_it_is_groomed_though_a_bot_assigned_it(self):
        shared = dict(on("ghosts", priority="high"), blocked_by=[])
        for policy, row, groomed in ((FREE, shared, True), (tg.GROOM, shared, False), (FREE, {k: v for k, v in shared.items() if k != "blocked_by"}, False)):
            with mock.patch.object(Plans, "by_bot", [row]):
                self.plan(tg.row(30, priority="low"), policy=policy)
            self.assertEqual("ACME-7" in " ".join(str(a) for a in self.p["actions"]), groomed)
        for read, there in (({}, 0), ({"founder_answer_read": True}, 1)):
            asked = []
            with mock.patch.object(planner._Planner, "idle_ghosts_feed", lambda p: asked.extend(p.lead_lane_items()) or {}), \
                    mock.patch.object(Plans, "by_bot", [dict(shared, labels=["for:lead"], **read)]):
                self.plan(tg.row(30))
            self.assertEqual(len(asked), there, "on the lead's list only once the owner's answer on it was looked for")

    def test_a_list_of_assignees_that_may_be_cut_is_not_known(self):
        many = [{"id": ta.FANDROID, "ghost": "builder", "bot": True}] * idleghost.ASSIGNEES
        self.assertEqual((self.plan(on(assignees=many)), self.p["idle_ghosts"]["count"]), ([], 1), "a person may be on it too")

    def test_a_copy_whose_repository_was_not_read_is_not_known(self):
        self.ledger(tp.ledger_line(repo="elsewhere", at=fx.ago(days=3)))
        self.assertEqual((self.plan(on()), self.p["idle_ghosts"]["count"]), ([], 0))

    def test_one_that_never_had_a_copy_is_counted_and_left(self):
        self.ledger()
        self.assertEqual(self.plan(on()), [], "a person may have just handed it over")
        self.assertEqual((self.p["idle_ghosts"]["count"], self.p["idle_ghosts"]["items"][0]["copy"]), (1, ""))

    def test_the_most_wanted_first_and_all_of_them(self):
        rows, lines = [], []
        for n, priority in ((30, "none"), (31, "low"), (32, "urgent"), (33, "none"), (34, "high")):
            rows.append(dict(on(), id=tp.uid(n), sequence_id=n, priority=priority))
            lines.append(tp.ledger_line(issue=600 + n, n=n, at=fx.ago(days=2)))
        self.ledger(*lines)
        self.assertEqual([u["item"] for u in self.plan(*rows)], [tp.uid(n) for n in (32, 34, 31, 30, 33)])

    def test_with_the_trackers_list_cut_only_one_step_speaks(self):
        self.assertEqual([u["key"][:5] for u in self.plan(on(), keep=False)], ["idle/"])
        self.assertEqual([u for u in self.p["plane_updates"] if u["key"].startswith("lane/copyclosed/")], [])
        self.assertEqual(self.plan(on(), keep=False, policy=tg.GROOM), [])
        (lane,) = [u for u in self.p["plane_updates"] if u["key"] == "lane/copyclosed/app/501"]
        self.assertEqual((lane["lane"], lane.get("assignee")), ("for:lead", None), "off: as it was")

    def test_what_could_not_be_read_takes_no_ghost_off(self):
        many = [{"number": n, "title": "x", "body": "", "repo": "app", "created_at": fx.ago(hours=1)} for n in range(500)]
        for name, unread in {"the open pull requests": {"open_pulls": None}, "a cut list of them": {"open_pulls": many}, "the lab's": {"lab": None}}.items():
            self.plan(on(), policy=tg.GROOM, **unread)
            self.assertEqual(self.p["idle_ghosts"]["count"], 1, name)
            for state in (on(), on(state={"name": "In Progress", "group": "started"})):
                with self.subTest(name, state=state["state"]["name"]):
                    self.assertEqual(self.plan(state, **unread), [])
                    self.assertEqual([u for u in self.p["plane_updates"] if u.get("assignee")], [])
        self.plan(on(), lab=None)
        self.assertEqual(self.p["idle_ghosts"]["count"], 1, "still counted")

    def test_with_nothing_closed_from_pull_requests_they_are_still_looked_for(self):
        named = [{"number": 9, "title": "Keep the last line (ACME-7)", "body": "", "repo": "app", "created_at": fx.ago(hours=1)}]
        policy = FREE.replace("free_idle: true", "free_idle: true\n  close_done: false")
        self.assertEqual((self.plan(on(), policy=policy, open_pulls=named), self.p["idle_ghosts"]["count"]), ([], 0))
        self.assertEqual(len(self.plan(on(), policy=policy)), 1)

    def test_the_labs_feed_unread_is_not_an_empty_one(self):
        with mock.patch("builtins.open", mock.mock_open(read_data=json.dumps({"lab_pulls": {"complete": False, "events": []}}))):
            self.assertIsNone(plan_step.lab_pull_inputs("x"))
        with mock.patch("builtins.open", mock.mock_open(read_data=json.dumps({"lab_pulls": {"complete": True, "events": []}}))):
            self.assertEqual(plan_step.lab_pull_inputs("x"), {})
        self.assertIsNone(plan_step.lab_pull_inputs("/nonexistent/plan-bus-in.json"))

    def test_sending_an_item_back_leaves_a_ghost_that_still_works(self):
        line = tp.ledger_line(at=fx.ago(hours=3))
        self.ledger(line)
        self.gh.add_pull("app", 12, 501)
        self.plan(on(state={"name": "In Progress", "group": "started"}))
        self.assertEqual([u for u in self.p["plane_updates"] if u.get("assignee") == ta.SHARED], [])

    def test_the_step_that_sends_an_item_back_takes_the_ghost_off(self):
        for policy, who in ((FREE, ta.SHARED), (tg.GROOM, "")):
            line = tp.ledger_line(at=fx.ago(hours=3))
            line["body"] = line["body"].replace(" -->", " ghost=builder ghostby=registry -->", 1)
            self.ledger(line)
            self.assertEqual(self.plan(on(state={"name": "In Progress", "group": "started"}), policy=policy), [])
            (back,) = [u for u in self.p["plane_updates"] if u["key"] == "regroom/app/501"]
            self.assertEqual((back["state"], back.get("assignee", "")), ("group:backlog", who))
            self.assertEqual("Builder · Max had it, and the ghost comes off it." in back["text"], bool(who))
            self.assertEqual(back.get("if_unchanged", ""), on()["updated_at"] if who else "", "left alone when someone changed it since")

    def test_the_two_other_steps_that_change_such_an_item_check_it_too(self):
        """The return of what stood still, and the lead's decline."""
        asked = on(state={"name": "In Progress", "group": "started"}, updated_at=fx.ago(days=9), asked_at=fx.ago(days=9))
        declined = tg.row(7, labels=["for:lead"], system=True, key="finding/ab12/20261220")
        line = fx.comment(triage.comment(f"plane/{tp.uid(7)}", "decline", "a" * 32, fx.TICK_RUN, "Not needed any more."), user=ACTIONS_BOT, at=fx.ago(hours=1))
        for policy, live in ((FREE, True), (tg.GROOM, False)):
            with mock.patch.object(planner._Planner, "ghost_off", lambda p, source, row: (p.shared_account(source), "Max")):
                self.gh.state_issue("Triage", 10, [])
                self.ledger()
                self.plan(asked, policy=policy)
            (back,) = [u for u in self.p["plane_updates"] if u["key"].startswith("returned/")]
            self.assertEqual((back.get("assignee", ""), back.get("if_unchanged", "")), (ta.SHARED, asked["updated_at"]) if live else ("", ""))
            self.gh.state_issue("Triage", 10, [line])
            self.plan(declined, policy=policy)
            (said,) = [u for u in self.p["plane_updates"] if u["key"].startswith("triage/")]
            self.assertEqual((said["state"], said.get("if_unchanged", "")), ("group:cancelled", declined["updated_at"] if live else ""))


class HalfRead(away.Round, Plans):
    """GitHub gives the search no answer, so only the forge's pull requests are known. The item's own is open at GitHub, in `site`."""
    NAMED = {"number": 9, "title": "Keep the last line (ACME-7)", "body": "", "state": "open", "repository_url": "https://api.github.com/repos/acme/site", "created_at": fx.ago(hours=1)}

    def both(self, row, there=(), answers=False, policy=FREE):
        """[the tracker updates], in a round where `there` are the forge's open pull requests of `app`."""
        self.gh.searches = {"/search/issues": {"items": [self.NAMED]}}
        client = self.away(self.gh)
        self.gh._all_pulls = lambda _org, repo: [dict(self.NAMED, repository_url="", user={"login": fx.BOT}, **pull) for pull in there] if repo == "app" else []
        if answers:
            client._gh = self.gh
        self.plan(row, policy=policy, searched=client)
        return self.p["plane_updates"]

    def test_an_item_whose_pull_request_may_be_open_at_github_stays_with_its_ghost(self):
        for policy in (FREE, tg.GROOM):
            with self.subTest(switch=policy == FREE):
                self.assertEqual([u for u in self.both(on(), policy=policy) if u.get("assignee") or u["key"].startswith(idleghost.PREFIXES)], [])
                self.assertEqual(self.p["idle_ghosts"]["count"], 1)
                self.assertIn("1 could not be read this tick", json.dumps(self.p))
                self.assertTrue(any("open pull requests naming ACME could not be searched (0)" in w for w in self.p["warnings"]), self.p["warnings"])
        self.both(on(), answers=True)
        self.assertEqual(self.p["idle_ghosts"]["count"], 0, "GitHub answers: its pull request is seen")

    def test_a_hit_on_the_forge_counts(self):
        (review,) = [u for u in self.both(on(), there=[{"number": 100009}]) if u["item"] == on()["id"]]
        self.assertEqual((review["key"], self.p["idle_ghosts"]["count"]), ("review/app/100009", 0))

    def test_nobody_is_told_that_no_pull_request_is_open(self):
        """The question whether someone is on it, and the return to the queue: both say so."""
        for more in ({}, {"asked_at": fx.ago(days=9)}):
            row = on(assignees=[], state={"name": "In Progress", "group": "started"}, updated_at=fx.ago(days=9), **more)
            self.ledger()
            self.assertEqual([u["key"] for u in self.both(row) if u["key"].startswith(("stale/", "returned/"))], [])
            self.plan(row)
            self.assertEqual(len([u for u in self.p["plane_updates"] if u["key"].startswith(("stale/", "returned/"))]), 1, "read whole: as ever")


class Dropped(Plans):
    """VECTOR dropped the copy itself: grooming would start the item again beside what replaced it."""
    KEY = f"plane/{tp.uid(7)}"

    def setUp(self):
        super().setUp()
        self.drop()
        self.filed("schedule:ideas-scout")

    def filed(self, source, key="finding/ab12/20261220"):
        """The Tracker ledger's lines on who filed the item and what replaced it."""
        lines = [(source, key, "Keep the last line"), *(("lead:unstick", f"unstick/app/{n}", "Keep a file's last line") for n in (501, 502))]
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", source, fx.TICK_RUN, trackeritems.item(key, "ACME", title, "The parser loses the last line.", ["repo:app"]), "n"),
                                                      user=ACTIONS_BOT, at=fx.ago(days=5), id=n + 1) for n, (source, key, title) in enumerate(lines)])

    def drop(self, at=None, **fields):
        fields = {"why": "Too broad: the parser part comes first.", "done_when": "The parser test passes.", "title": "Keep a file's last line", "refile": "unstick/app/501", **fields}
        text = unstick.comment(("app", 501), "blocked", "drop", False, "issue", 0, "d" * 32, fx.TICK_RUN, fields, fields.pop("refile"))
        self.gh.state_issue("Unstick", 88, [fx.comment(text, user=ACTIONS_BOT, at=at or fx.ago(days=2), id=1)])

    def plan(self, *rows, policy=FREE, requests=(), triaged=(), **kw):
        self.gh.state_issue("Triage", 10, [fx.comment(triage.comment(self.KEY, said, digit * 32, fx.TICK_RUN, "Said."), user=ACTIONS_BOT, at=at) for said, digit, at in triaged])
        real = planner.build_plan

        def build(*args, **kwargs):
            pol = tu.pol(tu.UNSTICK + policy)
            kwargs["ghost_policy"] = {"policy": pol, "autostart": True}
            return real(*args, **kwargs, lead={"requests": list(requests), "policy": pol, "autostart": True})
        with mock.patch.object(planner, "build_plan", build):
            return super().plan(*rows, policy=policy, **kw)

    def replacement(self):
        return tg.row(9, system=True, key="unstick/app/501", name="Keep a file's last line")

    # The item has the title of what replaced it: code closes no other by itself.
    MACHINES = {"name": "Keep a file's last line", "system": True, "key": "finding/ab12/20261220", "held_html": "<p>The parser loses the last line.</p>"}
    WHY = "Two runs ended without a report. The parser is what fails, so a parser ticket replaces it."

    def one(self, row, *more, **kw):
        found = self.plan(row, *more, **kw)
        self.assertEqual(len(found), 1, (found, self.p["idle_ways"], self.p["groom_report"]))
        return found[0]

    def test_replaced_and_the_new_one_is_there_it_is_closed_with_a_link(self):
        self.drop(why=self.WHY)
        for group, words in (("open", "ACME-9, still open."), ("completed", "ACME-9, which is done.")):
            update = self.one(on(**self.MACHINES), refiles=[("unstick/app/501", "ACME-9", group)])
            self.assertEqual((update["key"], update["state"], update["assignee"], update.get("lane")), (f"replaced/app/501/{NOW:%Y%m%d}", "group:cancelled", ta.SHARED, None))
            for said in ("Closed as replaced by ACME-9: VECTOR closed app#501 on", self.WHY, words, "Builder · Max had this", "open this again"):
                self.assertIn(said, update["text"])
            self.assertEqual(update["links"][0]["title"], "ACME-9")
            self.assertEqual(update["if_unchanged"], on()["updated_at"], "left as it is when someone changed it since")
            self.assertEqual(update["if_wanted"], "ACME-9", "and when the new one was cancelled since")
        self.assertEqual(self.one(on(**self.MACHINES), self.replacement(), refiles=None)["state"], "group:cancelled", "an older broker lists the open ones")

    def test_one_replaced_by_another_title_is_the_leads_with_both(self):
        """ticket 2438, 2026-12-23: "Update desktop CI to run the tests" was replaced by "Document the desktop CI change"."""
        self.drop(why=self.WHY)
        for group in ("open", "completed"):
            update = self.one(on(**dict(self.MACHINES, name="Read a file's last line everywhere")), refiles=[("unstick/app/501", "ACME-9", group)])
            self.assertEqual((update["key"], update["lane"], update["state"]), (f"idlelead/app/501/{NOW:%Y%m%d}", "for:lead", ""))
            for said in ("Keep a file's last line", "The new one has another title", "accept what is left"):
                self.assertIn(said, update["text"])
            self.assertEqual((self.p["idle_ways"], self.p["idle_ghosts"]["replaced"]), ({"lead-other": ["ACME-7"]}, []))

    def test_the_same_title_is_word_for_word(self):
        same = idleghost.same_title
        for new in ("Keep a file's last line", "keep a file's last line.", "Keep a file's last line (ACME-7)", "ACME-7: Keep a file's last line", "ACME-7 (app): Keep a file's last line",
                    "app#12: Keep a file's last line", "acme/app: Keep a file's last line"):
            self.assertTrue(same("Keep a file's last line", new), new)
        for old, new in (("Fix it (part 1)", "Fix it (part 2)"), ("Phone: fix it", "Desktop: fix it"), ("Fix it", "Document: fix it"), ("Fix it in app", "Fix it"), ("Fix it (app repo)", "Fix it (site repo)"),
                         ("", ""), ("Fix it", ""), (None, None), ("(ACME-7)", "(ACME-7)")):
            self.assertFalse(same(old, new), (old, new))

    def test_a_broker_that_cannot_look_at_the_new_one_again_is_never_asked_to_close(self):
        self.drop(why=self.WHY)
        self.looks_again = False
        self.assertEqual(self.plan(on(**self.MACHINES), refiles=[("unstick/app/501", "ACME-9", "open")]), [])
        self.assertEqual(len(self.p["idle_ghosts"]["replaced"]), 1, "counted all the same")

    def test_a_part_left_for_later_goes_to_the_lead_and_is_named(self):
        self.drop(why="Two runs ended. The parser comes first; the screen needs its own ticket.")
        update = self.one(on(**self.MACHINES), refiles=[("unstick/app/501", "ACME-9", "open")])
        self.assertEqual((update["key"], update["lane"], update.get("assignee"), update["state"]), (f"idlelead/app/501/{NOW:%Y%m%d}", "for:lead", None, ""))
        self.assertIn('A part was left for later: "The parser comes first; the screen needs its own ticket."', update["text"])

    def test_cancelled_gone_or_given_up_goes_to_the_lead(self):
        self.drop(why=self.WHY)
        for refiles, words in (([("unstick/app/501", "ACME-9", "cancelled")], "ACME-9, which was cancelled."), ([], "which the tracker no longer has.")):
            update = self.one(on(**self.MACHINES), refiles=refiles)
            self.assertEqual((update["lane"], update["state"]), ("for:lead", ""))
            self.assertIn(words, update["text"])
        self.drop(refile=None)
        self.assertIn("It filed nothing in its place.", self.one(on(**self.MACHINES))["text"])

    def test_off_the_tick_says_what_it_would_do_and_writes_nothing(self):
        self.drop(why=self.WHY)
        self.assertEqual(self.plan(on(**self.MACHINES), policy=tg.GROOM, refiles=[("unstick/app/501", "ACME-9", "open")]), [])
        self.assertIn("`groom.free_idle` is off, nothing is written; it would be): 1 closed as replaced.", json.dumps(self.p))
        (pair,) = self.p["idle_ghosts"]["replaced"]
        self.assertEqual((pair["ref"], pair["by"], pair["by_title"]), ("ACME-7", "ACME-9", "Keep a file's last line"), "both titles, to read before it is turned on")
        self.assertTrue(pair["title"])
        self.plan(on(**self.MACHINES), policy=tg.GROOM, refiles=[("unstick/app/501", "ACME-9", "open")], triaged=[("accept", "a", fx.ago(days=4))])
        self.assertEqual(len(self.p["idle_ghosts"]["replaced"]), 1, "a yes from before the drop does not count once it is on, so not here either")
        self.assertEqual([u for u in self.p["plane_updates"] if u.get("assignee") or u.get("state")], [])

    def test_a_replacement_that_was_itself_replaced_is_followed(self):
        self.drop(why=self.WHY)
        lines = [tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=502, n=9, at=fx.ago(days=2))]
        self.ledger(*lines)
        fields = {"why": self.WHY, "done_when": "The parser test passes.", "title": "The parser alone"}
        text = lambda n: unstick.comment(("app", n), "blocked", "drop", False, "issue", 0, "e" * 32, fx.TICK_RUN, fields, f"unstick/app/{n}")
        self.gh.state_issue("Unstick", 88, [fx.comment(text(n), user=ACTIONS_BOT, at=fx.ago(days=1), id=n) for n in (501, 502)])
        first = ("unstick/app/501", "ACME-9", "cancelled")
        update = self.one(on(**self.MACHINES), refiles=[first, ("unstick/app/502", "ACME-10", "open")])
        self.assertEqual(update["state"], "group:cancelled")
        self.assertIn("Closed as replaced by ACME-10", update["text"])
        self.assertEqual(self.one(on(**self.MACHINES), refiles=[first, ("unstick/app/502", "ACME-10", "cancelled")])["lane"], "for:lead")

        fields["why"] = "Start with the parser; the screen follows as its own ticket."
        self.gh.state_issue("Unstick", 88, [fx.comment(text(n), user=ACTIONS_BOT, at=fx.ago(days=1), id=n) for n in (502,)]
                            + [fx.comment(unstick.comment(("app", 501), "blocked", "drop", False, "issue", 0, "f" * 32, fx.TICK_RUN, dict(fields, why=self.WHY), "unstick/app/501"),
                                          user=ACTIONS_BOT, at=fx.ago(days=1), id=501)])
        self.assertEqual(self.one(on(**self.MACHINES), refiles=[first, ("unstick/app/502", "ACME-10", "open")])["lane"], "for:lead", "a part was left on the way")

    def card(self, kind="close_not_planned", why="Duplicate of app#469 (open).", by="vector", at=None, issue=501):
        from agentlib import choices
        self.gh.state_issue("Unstick", 88, [])      # VECTOR dropped none of these
        text = choices.comment("cho_" + "a" * 26, kind, "app", issue, fx.TICK_RUN, None, why, "Closed.", by=by)
        self.gh.state_issue("Choices", 89, [fx.comment(text, user=ACTIONS_BOT, at=at or fx.ago(days=1), id=1)])

    def test_closed_from_a_card_it_is_the_leads_with_the_reason(self):
        """ticket 1946: its copy was closed as a duplicate of an open ticket, and it read as "groomed again"."""
        self.card()
        update = self.one(on(**self.MACHINES))
        self.assertEqual((update["lane"], update["state"], update.get("assignee")), ("for:lead", "", None))
        self.assertIn("app#501 was ended on", update["text"])
        self.assertIn("Closed as not planned by VECTOR from a card: Duplicate of app#469 (open).", update["text"])
        self.assertEqual(self.p["idle_ways"], {"lead-card": ["ACME-7"]}, "named by what becomes of it, to check by hand")
        self.assertEqual(self.one(on(**self.MACHINES), triaged=[("accept", "a", fx.ago(days=2))])["lane"], "for:lead", "a yes from before that close is not one now")
        self.assertEqual(self.one(on(**self.MACHINES), triaged=[("accept", "a", fx.ago(hours=2))])["assignee"], ta.SHARED, "one from after it is")
        self.card(issue=502)
        self.assertEqual(self.one(on(**self.MACHINES))["assignee"], ta.SHARED, "another ticket's card says nothing of this one")

    def test_the_lead_reads_why_a_card_closed_it(self):
        self.card(by="")
        self.plan(on("ghosts", labels=["for:lead"], **self.MACHINES))
        (entry,) = [e for e in self.p["lead_queue"] if e.get("key") == f"plane/{tp.uid(7)}"]
        self.assertIn("THIS WAS TRIED AND STOPPED. app#501 was ended on", json.dumps(entry))
        self.assertIn("Closed as not planned by an owner from a card: Duplicate of app#469 (open). Decline it when", json.dumps(entry))

    def test_the_lead_reads_what_was_said_last_where_no_ledger_knows_the_end(self):
        """ticket 359: split by hand into three tickets on 2026-12-01, which only the comment on its copy says."""
        self.gh.state_issue("Unstick", 88, [])
        read, said = self.gh.comments, [fx.comment("Split into ACME-20 and ACME-21.", user=fx.BOT, id=1)]
        with mock.patch.object(self.gh, "comments", lambda o, repo, n, since=None: said if (repo, n) == ("app", 501) else read(o, repo, n, since)):
            entry = lambda policy: next(e for e in (self.plan(on("ghosts", labels=["for:lead"], description_html=tg.GOOD), policy=policy), self.p["lead_queue"])[1] if e.get("key") == self.KEY)
            self.assertIn('THIS WAS TRIED BEFORE. No ledger says how app#501 ended; its last comment: \\"Split into ACME-20 and ACME-21.\\" Decline it when', json.dumps(entry(FREE)))
            self.assertNotIn("TRIED BEFORE", json.dumps(entry(tg.GROOM)), "off, the lead hears nothing new")

    def test_a_yes_from_before_the_lead_was_told_does_not_count(self):
        """ticket 359: split into three tickets, and the lead, who was not told, said yes to it three weeks later."""
        given = lambda policy, *said, **kw: (self.plan(on(), policy=policy, triaged=[(word, "a", fx.ago(hours=hours)) for word, hours in said], **kw), self.p["idle_ways"])[1]
        on_from = lambda hours: tg.GROOM + f"  free_idle: {fx.ago(hours=hours)}\n"
        self.drop(why="Left: the lexer, in its own ticket.")
        kw = {"refiles": [("unstick/app/501", "ACME-9", "open")]}
        self.assertEqual(given(FREE, ("accept", 5), **kw), {"free": ["ACME-7"]}, "no moment named: a yes since the drop stands")
        self.assertEqual(given(on_from(2), ("accept", 5), **kw), {"lead-part": ["ACME-7"]})
        self.assertEqual(given(on_from(2), ("accept", 1), **kw), {"free": ["ACME-7"]}, "it knew")
        self.assertEqual(given(on_from(2), ("decline", 5), **kw), {"left": ["ACME-7"]}, "a no stands")
        self.assertEqual(given(on_from(-9), ("accept", 5), **kw), {"lead-part": ["ACME-7"]}, "not on yet: counted as it will be")
        self.assertEqual([u for u in self.p["plane_updates"] if u["key"].startswith(idleghost.PREFIXES)], [], "and nothing written")
        # The same for a try no ledger knows the end of, once the account is off too: the lead is asked again.
        self.gh.state_issue("Unstick", 88, [])
        self.ledger(tp.ledger_line(at=fx.ago(days=3), ghost="static"))
        self.assertEqual(given(on_from(2), ("accept", 5)), {"lead-ended": ["ACME-7"]})
        for hours, asked in ((5, True), (1, False)):
            self.plan(on("ghosts", labels=["for:lead"], description_html=tg.GOOD), policy=on_from(2), triaged=[("accept", "a", fx.ago(hours=hours))])
            entries = [e for e in self.p["lead_queue"] if e.get("key") == self.KEY]
            self.assertEqual([e["since"] for e in entries], [fx.ago(hours=2)] if asked else [], "and not with the answer it gave before")
        self.plan(on("ghosts", labels=["for:lead"], description_html=tg.GOOD), policy=on_from(2), requests=[dict(tl.triage_request(self.KEY, "accept", "Yes."), decided_at=fx.ago(hours=5))])
        self.assertIn("triage-before-its-last-try", json.dumps(self.p["lead_results"]), "sent again, it is refused")
        self.ledger(tp.ledger_line(at=fx.ago(days=3)))
        self.assertEqual(given(on_from(2), ("accept", 5)), {"free": ["ACME-7"]}, "a ghost of the cast's: the ledgers know its ends")
        for bad in ("2026-12-26", "2026-12-26T14:00:00", "soon"):
            with self.assertRaises(policies.PolicyError):
                tg.pol(tg.GROOM + f"  free_idle: {bad}\n")

    def test_filed_again_from_the_pile_it_is_not_built_beside_that_one(self):
        """ticket 360: the lead filed its copy again as ticket 2220, and the item it came from read as "groomed again"."""
        self.gh.state_issue("Unstick", 88, [])
        made = trackeritems.item("pile/app/501", "ACME", "Item 7 (ACME-7)", "The parser loses the last line.", ["repo:app"])
        self.gh.state_issue("Tracker", 8, [fx.comment(trackeritems.comment("plane", "lead:pile", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(days=2), id=1)])
        for group, way in (("open", "waits"), ("completed", "lead-asked"), ("cancelled", "lead-gone")):
            self.plan(on(), refiles=[("pile/app/501", "ACME-9", group)])
            self.assertEqual(self.p["idle_ways"], {way: ["ACME-7"]}, "never started, whoever asked for it")
        update = self.one(on(), refiles=[("pile/app/501", "ACME-9", "completed")])
        self.assertIn("app#501 on", update["text"])
        self.assertIn("it had waited a day with nobody on it", update["text"])
        self.assertIn("in its place: ACME-9, which is done.", update["text"])

    def test_found_done_already_it_closes_as_done(self):
        """ticket 2152: finished on 11 December, and still in the backlog on the 23rd."""
        self.gh.state_issue("Unstick", 88, [])
        self.copy = tr.closed(tr.SYSTEM, "completed", ["agent-plane", "already-done"])
        update = self.one(on(), triaged=[("accept", "a", fx.ago(days=4))])
        self.assertEqual((update["key"], update["state"], update["assignee"]), (f"idledone/app/501/{NOW:%Y%m%d}", "group:completed", ta.SHARED))
        self.assertIn("Done already. A ghost found nothing left to change for app#501, the reviewer agreed, and the evidence names what did it: app#77, merged. Builder", update["text"])
        self.assertEqual(update["if_unchanged"], on()["updated_at"])
        self.assertEqual(self.one(on(labels=["for:lead"]))["state"], "group:completed", "on the lead's list too: it would be started again")
        self.assertEqual(self.one(on(labels=["needs-owner"]))["state"], "", "on the owner's it stays")
        for by in (tr.SYSTEM, "acme-merge-queue[bot]"):
            self.copy = tr.closed(by, "completed", ["agent-blocked"])
            self.assertEqual(self.one(on())["key"], f"idledone/app/501/{NOW:%Y%m%d}", "its change landed, or its hand-off card was done")
        self.assertIn("Done already. app#77 did app#501 and is merged.", self.one(on())["text"])
        for issue in (tr.closed("github-actions[bot]", "completed"), tr.closed("nick", "completed", ["already-done"]), tr.closed(tr.SYSTEM, "not_planned", ["already-done"])):
            self.copy = issue
            self.assertEqual(self.one(on())["key"], f"idle/app/501/{NOW:%Y%m%d}", "another end: groomed again")
        with mock.patch.object(idleghost, "DONE_READS", 0):
            self.assertEqual((self.plan(on()), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "not read this tick: it waits")
        self.copy = tr.closed(tr.SYSTEM, "completed", ["already-done"])
        reads, read = [], self.gh.issue
        with mock.patch.object(self.gh, "issue", lambda *a: reads.append(a) or read(*a)):
            self.assertEqual(self.plan(on(), policy=tg.GROOM), [])
        self.assertEqual([a for a in reads if a[1:] == ("app", 501)], [], "off: GitHub is not asked for it")

    def narrowed(self, *moves, labels=("already-done",)):
        """The copy closed as done after VECTOR narrowed it: `moves` = (title of what was left over, more fields)."""
        self.copy = tr.closed(tr.SYSTEM, "completed", list(labels))
        self.gh.state_issue("Unstick", 88, [fx.comment(unstick.comment(("app", more.pop("issue", 501)), "blocked", "narrow", False, "issue", 0, "e" * 32, fx.TICK_RUN, {
            "why": "The strips belong to another repository.", "done_when": "The table stores typed links.", "title": title, **more}, None),
            user=ACTIONS_BOT, at=fx.ago(days=2, hours=-n), id=60 + n) for n, (title, more) in enumerate(moves)])

    REST, ASKED = "unstick/app/501/follow", "<p>Why: the owner, 2026-12-02: \"it should all be linked\". Done when: a call, a ticket and a page show each other.</p>"
    WANTED = {"description_html": ASKED, "given_at": "", "created_at": fx.ago(hours=20)}        # younger than a "nobody started this" note

    def rest(self, n=9, **over):
        return dict(on("ghosts", system=True, key=self.REST), id=tp.uid(n), sequence_id=n, name="Desktop cards show Related links", **over)

    def test_a_part_that_is_done_does_not_close_the_whole(self):
        """ticket 738, "One link graph": its copy was narrowed to the link table, a ghost found that done, and on 2026-12-26 the owner's
        whole ask closed. ticket 1142, "Money Dossier per company": the same, and what was left had been cancelled."""
        self.narrowed(("Desktop cards show Related links", {}))
        update = next(u for u in self.plan(on(), self.rest()) if u["item"] == tp.uid(7))
        self.assertEqual((update["key"], update["state"], update.get("assignee"), update["blocked_by"]), ("idlepart/app/501/ACME-9", "", None, ["ACME-9"]))
        self.assertIn('VECTOR had narrowed it to: The table stores typed links. What is left: "Desktop cards show Related links". That is open as ACME-9', update["text"])
        self.assertEqual(self.p["idle_ways"], {"part": ["ACME-7"]})
        with mock.patch.object(idleghost, "too_early", lambda: [{"ref": "ACME-7", "item": tp.uid(7), "copy": "app#501", "behind": ["ACME-9"]}]):
            self.assertEqual(self.plan(on(), self.rest()), [], "put back after it closed too early: that comment said it")
        self.assertIn("1 stay open, as only a part of them was done", " ".join(self.p["groom_report"]))
        self.assertEqual([a for a in self.p["actions"] if "ACME-7" in str(a) and a["type"] == "file_plane_ticket"], [], "never started beside what is left")
        for group in ("cancelled", None):
            update = self.one(on(**self.WANTED), closed=[(self.REST, group)] if group else [])
            self.assertEqual((update["key"], update["state"], update["assignee"]), (f"idlepart/app/501/{NOW:%Y%m%d}", "", ta.SHARED), "cancelled, or nobody knows: groomed as a whole")
            self.assertIn("The lead reads this again", update["text"])
        update = self.one(on(**self.MACHINES), closed=[(self.REST, "cancelled")])
        self.assertEqual((update["key"], update["state"], update["lane"]), (f"idlelead/app/501/{NOW:%Y%m%d}", "", "for:lead"), "a machine's own finding: a rest nobody did is not done")
        self.assertIn('What is left: "Desktop cards show Related links". The lead decides', update["text"])
        self.assertEqual(self.one(on(labels=["for:lead"], **self.MACHINES), closed=[(self.REST, "cancelled")])["key"], f"idle/app/501/{NOW:%Y%m%d}", "on that list the ghost comes off")

    def test_an_item_whose_copy_was_opened_again_is_never_idle_whatever_became_of_the_rest(self):
        """Its copy is open, so its ghost may stay and nothing of this step touches it: only the rules for stopped tickets do."""
        self.narrowed(("Desktop cards show Related links", {}))
        for row in (self.MACHINES, self.WANTED):
            for labels in (("agent-plane",), ("agent-plane", "agent-stuck"), ("agent-plane", "already-done")):
                self.gh.items["app"] = [dict(fx.issue(501, labels, user=fx.BOT), state_reason="reopened")]
                self.assertEqual(([u["key"] for u in self.plan(on(**row), closed=[(self.REST, "cancelled")]) if u["item"] == tp.uid(7)], self.p["idle_ways"],
                                  self.p["idle_ghosts"]["count"]), ([], {}, 0), labels)
        self.gh.items["app"] = []
        self.assertEqual(self.one(on(**self.MACHINES), closed=[(self.REST, "cancelled")])["lane"], "for:lead", "closed: as before")

    def test_a_rest_nobody_can_say_anything_about_closes_nothing(self):
        """ticket 1968, 2026-12-26, closed a second time: its rest had ended weeks before, so the list of the newest 200 closed
        tickets no longer held it, and what that one had left over was open."""
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=509, n=9, at=fx.ago(days=2)))
        self.narrowed(("Desktop cards show Related links", {}), ("The phone shows them too", {"issue": 509}))
        for row in (self.MACHINES, self.WANTED):
            self.assertEqual((self.plan(on(**row), told=False), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "neither closed nor started again")
        phone, ended = dict(self.rest(11), key="unstick/app/509/follow"), {"refiles": [(self.REST, "ACME-9", "completed")]}
        update = next(u for u in self.plan(on(**self.MACHINES), phone, **ended) if u["item"] == tp.uid(7))
        self.assertEqual((update["state"], update["blocked_by"]), ("", ["ACME-11"]))
        self.assertEqual(self.one(on(**self.MACHINES), refiles=[(self.REST, "ACME-9", "cancelled")])["lane"], "for:lead")
        update = self.one(on(**self.MACHINES), refiles=[(self.REST, "ACME-9", "open")])
        self.assertEqual((update["state"], update["blocked_by"]), ("", ["ACME-9"]), "open, and on none of the other lists")

    def test_what_is_known_of_a_chain_of_rests_and_what_is_not(self):
        """Two narrowings deep, as ticket 1968 -> 2573 -> 4171: ACME-7 left ACME-9 over, that one ACME-11, and that one ACME-13.
        Each row: how each rest stands (`old`: over, and only `refiles` still has it), and what becomes of the machine's and of the owner's ask."""
        rests = {9: self.REST, 11: "unstick/app/509/follow", 13: "unstick/app/511/follow"}
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=509, n=9, at=fx.ago(days=2)), tp.ledger_line(issue=511, n=11, at=fx.ago(days=1)))
        self.narrowed(("Desktop cards show Related links", {}), ("The phone shows them too", {"issue": 509}), ("The watch shows them too", {"issue": 511}))
        for ends, told, machines, owners, waits in (
                (("old", "old", "open"), True, "part", "part", ["ACME-13"]),
                (("old", "open", None), True, "part", "part", ["ACME-11"]),
                (("old", "old", "old"), True, "done", "done", None),
                (("old", "old", "cancelled"), True, "lead-rest", "part", None),
                (("old", "cancelled", None), True, "lead-rest", "part", None),
                (("cancelled", None, None), True, "lead-rest", "part", None),
                (("old", "old", None), True, "lead-rest", "part", None),         # on no list of a broker that lists them all: deleted
                (("old", "old", None), False, "unread", "unread", None),    # the same from one that doesn't say so
                ((None, None, None), False, "unread", "unread", None)):
            open_ones = [dict(self.rest(n), key=rests[n], name=f"Rest {n}") for n, end in zip(rests, ends) if end == "open"]
            listed = [(rests[n], f"ACME-{n}", "completed" if end == "old" else end) for n, end in zip(rests, ends) if end in ("old", "cancelled")]
            for row, way in ((self.MACHINES, machines), (self.WANTED, owners)):
                with self.subTest(ends=ends, told=told, way=way):
                    self.copy = dict(self.copy, labels=[])          # a change that closes it landed: no question of a ghost's word alone
                    found = [u for u in self.plan(on(**row), *open_ones, refiles=listed, told=told) if u["item"] == tp.uid(7)]
                    self.assertIn("ACME-7", self.p["idle_ways"].get(way, []), self.p["idle_ways"])
                    self.assertEqual([(u["state"], u.get("blocked_by")) for u in found], [] if way == "unread" else [("group:completed" if way == "done" else "", waits)])

    def test_what_is_left_counts_through_its_own_narrowing_and_until_it_has_a_ticket(self):
        """ticket 1968: its rest was done, but narrowed too, and that one's rest was open."""
        self.narrowed(("Desktop cards show Related links", {}))
        self.assertEqual(self.one(on(**self.MACHINES), closed=[(self.REST, "completed")])["state"], "group:completed")
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=509, n=9, at=fx.ago(days=2)))
        self.narrowed(("Desktop cards show Related links", {}), ("The phone shows them too", {"issue": 509}))
        phone = dict(self.rest(11), key="unstick/app/509/follow")
        update = next(u for u in self.plan(on(**self.MACHINES), phone, closed=[(self.REST, "completed")]) if u["item"] == tp.uid(7))
        self.assertEqual(update["blocked_by"], ["ACME-11"])
        self.assertIn('What is left: "The phone shows them too"', update["text"])
        self.narrowed(("Desktop cards show Related links", {"rest": self.REST, "left": {"labels": [], "fields": {}, "asked": True}}))
        self.filed("schedule:ideas-scout")
        self.assertEqual((self.plan(on(**self.MACHINES)), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "it gets its own ticket this tick: the next one looks")
        self.narrowed(("", {}))
        self.assertEqual(self.one(on(**self.WANTED))["key"], f"idlepart/app/501/{NOW:%Y%m%d}", "narrowed, and nothing says what was left")
        self.assertEqual(self.one(on(**self.MACHINES))["lane"], "for:lead")

    def test_a_close_names_what_did_it_or_is_not_ordered(self):
        self.gh.state_issue("Unstick", 88, [])
        lead = f"idlelead/app/501/{NOW:%Y%m%d}"

        read = self.gh.pull

        def pull(owner, name, number):
            if (name, number) not in self.gh.pulls:
                raise planner.GitHubError(404, "GET", "pulls", "a ticket's number, or nobody's")
            return read(owner, name, number)
        self.gh.pull = pull

        def said():
            update = self.one(on(**self.MACHINES))
            return update["key"], update["text"]
        self.copy = tr.closed(tr.SYSTEM, "completed", ["already-done"])
        for evidence, merged in (("The default branch at f59f23ff does it (tests/test_parser.py:116-132).", ()), ("app#501 was narrowed to this.", (501,)),
                                 ("It comes from #78.", ()), ("See PR#79 or other/thing#80.", ()), ("", ())):
            with self.subTest(evidence):
                self.proved(evidence, (), merged)
                self.assertEqual(said()[0], lead, "a commit, a file, its own number, one that isn't merged, one nobody has")
                self.assertIn("nothing names the change or the ticket that did it", said()[1])
        self.gh.pulls[("app", 78)] = {"number": 78, "merged_at": None}
        self.proved("Since #78 and app#77.", ())
        self.assertIn("names what did it: app#77, merged.", said()[1])
        self.gh.comment_map[("app", 501)] = [fx.comment("Already done: #77", "nick")]
        self.assertEqual(said()[0], lead, "someone else's words")
        self.gh.comment_map[("app", 501)] = [fx.comment(heldcopies.landed_comment(9, 77, "agent-ready"), fx.BOT)]
        self.assertIn("Done already. app#501 asked for the same as app#9, and that one was closed as done.", said()[1])
        self.gh.closers[("app", 9)] = [{"number": 77, "repo": "acme/app", "state": "merged", "merged_at": fx.ago(days=4)}]
        self.gh.files[("app", 77)] = [{"filename": "src/app.py"}, {"filename": "tests/test_app.py"}]
        self.assertIn("app#501 asked for the same as app#9, and app#77, merged, did that one.", said()[1])
        self.gh.files[("app", 77)] = [{"filename": "tests/test_app.py"}, {"filename": "docs/app.md"}]
        self.assertEqual(said()[0], lead, "the other's change was tests and docs alone (agentlib/heldcopies.py `landed_as`)")
        self.assertIn("app#501 was closed as done, and it names app#9 as the one that did it, but app#77 was tests and docs alone, so this is not closed", said()[1])
        self.gh.files[("app", 77)] = [{"filename": "src/app.py"}]
        for name, why in (("moved", "that one did not land itself"), ("own_work", "this one has work of its own that an earlier run left")):
            with mock.patch.object(planner._Planner, name, lambda *_a: True):
                self.assertEqual(said()[0], lead, f"{name}: the other was only moved into the tracker, or this one has work of its own")
                self.assertIn(why, said()[1])
        for name in ("ticket_state", "landed_as"):
            with mock.patch.object(planner._Planner, name, lambda *_a, name=name: heldcopies.UNREAD if name == "ticket_state" else (None, 77)):
                self.assertEqual((self.plan(on(**self.MACHINES)), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "not read: the next tick")
        self.copy = tr.closed("acme-merge-queue[bot]", "completed")
        self.proved("", ())
        self.assertEqual(said()[0], lead, "no pull request closes it")
        self.proved("", (76, 77))
        self.assertIn("app#77 did app#501 and is merged.", said()[1])
        self.gh.fail["closing_pulls"] = planner.GitHubError(502, "POST", "graphql", "no")
        self.assertEqual((self.plan(on(**self.MACHINES)), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "no answer: the next tick")
        del self.gh.fail["closing_pulls"]
        with mock.patch.object(idleghost, "PROOF_READS", 0):
            self.assertEqual(self.plan(on(**self.MACHINES)), [])
        self.narrowed(("Desktop cards show Related links", {}))
        self.proved()
        self.assertIn("app#77, merged. What VECTOR had left over of it is done too: ACME-9.", self.one(on(**self.MACHINES), closed=[(self.REST, "completed")])["text"])

    def test_the_owners_ask_is_never_closed_on_a_ghosts_word(self):
        self.gh.state_issue("Unstick", 88, [])
        self.copy = tr.closed(tr.SYSTEM, "completed", ["already-done"])
        update = self.one(on(**self.WANTED))
        self.assertEqual((update["key"], update["state"], update.get("assignee")), ("idlelook/app/501", "", None), "no state for that: it stays with its ghost, and nothing starts it")
        reviewed = mock.patch.object(planner._Planner, "review_state", lambda *_a: "In Review")
        reviewed.start()
        self.addCleanup(reviewed.stop)
        update = self.one(on(**self.WANTED))
        self.assertEqual((update["key"], update["state"], update["assignee"]), ("idlelook/app/501", "In Review", ta.SHARED))
        self.assertIn("please look", update["text"])
        self.assertEqual([a for a in self.p["actions"] if "owner" in a["type"]], [], "no card and no question")
        self.copy = dict(self.copy, body=self.ASKED)
        self.assertEqual(self.one(on())["state"], "In Review", "the broker reads no text of what a ghost holds: as its copy was filed")
        self.copy = tr.closed(tr.SYSTEM, "completed", [])
        self.assertEqual(self.one(on(**self.WANTED))["state"], "group:completed", "a change that says it closes it landed: more than a word")

    def test_what_closed_too_early_goes_back_once(self):
        self.gh.state_issue("Unstick", 88, [])
        entry = {"ref": "ACME-9", "item": tp.uid(9), "project": tp.PROJECT, "copy": "app#501", "ghost": "builder", "at": fx.ago(hours=5), "until": fx.ago(hours=4),
                 "state": "group:backlog", "left": "the desktop's strip", "behind": ["ACME-8"]}

        def back(at, entry=entry, group="completed", policy=FREE):
            with mock.patch.object(idleghost, "too_early", lambda: [entry]):
                return [u for u in self.plan(on("ghosts"), policy=policy, closed=[("", group, at)]) if u["key"].startswith("tooearly/")]
        (update,) = back(fx.ago(hours=4.5))
        self.assertEqual((update["key"], update["item"], update["state"], update["assignee"], update["blocked_by"], update["if_unchanged"]),
                         ("tooearly/app/501", tp.uid(9), "group:backlog", ta.FANDROID, ["ACME-8"], fx.ago(hours=4.5)))
        self.assertEqual(update["text"], "Closed too early on Dec 26: only a part was done. What is left: the desktop's strip. That is open as ACME-8, and this waits for it.")
        self.assertIn("Opened again", " ".join(self.p["groom_report"]))
        self.assertEqual(back(fx.ago(hours=4.5), dict(entry, time=2))[0]["key"], "tooearly/app/501/2", "closed too early once more: a key of its own")
        (update,) = back(fx.ago(hours=4.5), dict(entry, behind=[]))
        self.assertEqual((update["assignee"], update.get("blocked_by")), (ta.SHARED, None), "nothing open holds what is left: groomed as a whole")
        self.assertEqual(back(fx.ago(hours=1)), [], "someone changed it since")
        self.assertIn("so left as they are: ACME-9", " ".join(self.p["groom_report"]))
        self.assertEqual(back(fx.ago(hours=4.5), group="cancelled"), [])
        self.assertEqual(back(fx.ago(hours=4.5), policy=tg.GROOM), [], "with the switch off nothing is written")

    def test_the_list_of_what_closed_too_early_reads(self):
        found = idleghost.too_early()
        for entry in found:
            self.assertRegex(entry["copy"], r"\A[A-Za-z0-9._-]+#[0-9]+\Z")
            self.assertLess(entry["at"], entry["until"])
            self.assertIn(entry["state"], ("group:backlog", "group:unstarted"))
            self.assertTrue(entry["left"])
        self.assertEqual(len({entry["item"] for entry in found}), len(found))
        with mock.patch.object(idleghost, "TOO_EARLY", "/nowhere.json"):
            self.assertEqual(idleghost.too_early(), [], "another business has none")

    def test_a_replacement_that_vector_stopped_too_is_the_leads(self):
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=502, n=9, at=fx.ago(days=2)))
        still = [("unstick/app/501", "ACME-9", "open"), ("unstick/app/502", "ACME-10", "open")]
        for why, refile, state in ((self.WHY, "unstick/app/502", "group:cancelled"), ("Start with the parser; the screen comes later.", "unstick/app/502", ""), (self.WHY, None, "")):
            made = lambda n, why, refile: fx.comment(unstick.comment(("app", n), "blocked", "drop", False, "issue", 0, "e" * 32, fx.TICK_RUN, {
                "why": why, "done_when": "The parser test passes.", "title": "The parser alone"}, refile), user=ACTIONS_BOT, at=fx.ago(days=1), id=n)
            self.gh.state_issue("Unstick", 88, [made(501, self.WHY, "unstick/app/501"), made(502, why, refile)])
            update = self.one(on(**self.MACHINES), refiles=still)
            self.assertEqual((update["state"], update.get("lane")), (state, None if state else "for:lead"), why)
            self.assertIn("ACME-10" if state else f"ACME-9, which it stopped too. Its reason for stopping that one: {why}", update["text"])
            if "later" in why:
                self.assertEqual(self.one(on(**self.MACHINES), refiles=[(*still[0][:2], "completed"), still[1]])["lane"], "for:lead", "done, but a part was left")
        real = planner._Planner.lead_line_ok
        with mock.patch.object(planner._Planner, "lead_line_ok", lambda p, line: line.get("issue") != 502 and real(p, line)):
            for refiles in (still, [("unstick/app/501", "ACME-9", "completed")]):
                self.assertEqual(self.plan(on(**self.MACHINES), refiles=refiles), [], "how the new one ended is not known")

    def test_the_decision_after_a_drop_holds_through_the_next_try(self):
        self.drop(refile=None)
        yes, no = ("accept", "a", fx.ago(days=3)), ("decline", "b", fx.ago(hours=30))
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(issue=502, at=fx.ago(hours=20)))
        for policy in (FREE, tg.GROOM):
            took = []
            with mock.patch.object(planner._Planner, "idle_ghosts_feed", lambda p: took.append(p.lead_took_item(tp.uid(7))) or {}):
                self.plan(on("ghosts"), policy=policy, triaged=[yes, no])
            self.assertEqual(took, [False], "a later copy hides no drop")
        # Dropped again after that no: with the switch off, the no still stands, not the yes before it.
        made = lambda n, at: fx.comment(unstick.comment(("app", n), "blocked", "drop", False, "issue", 0, "e" * 32, fx.TICK_RUN, {
            "why": self.WHY, "done_when": "It passes.", "title": "The parser alone"}, None), user=ACTIONS_BOT, at=at, id=n)
        self.gh.state_issue("Unstick", 88, [made(501, fx.ago(days=2)), made(502, fx.ago(hours=10))])
        took = []
        with mock.patch.object(planner._Planner, "idle_ghosts_feed", lambda p: took.append(p.lead_took_item(tp.uid(7))) or {}):
            self.plan(on("ghosts"), policy=tg.GROOM, triaged=[yes, no])
            self.plan(on("ghosts"), policy=tg.GROOM, triaged=[yes])
        self.assertEqual(took, [False, True])

    def test_a_replacements_drop_counts_though_its_repository_was_not_read(self):
        self.ledger(tp.ledger_line(at=fx.ago(days=3)), tp.ledger_line(repo="elsewhere", issue=502, n=9, at=fx.ago(days=2)))
        made = lambda repo, n, why: fx.comment(unstick.comment((repo, n), "blocked", "drop", False, "issue", 0, "e" * 32, fx.TICK_RUN, {
            "why": why, "done_when": "It passes.", "title": "The parser alone"}, f"unstick/{repo}/{n}"), user=ACTIONS_BOT, at=fx.ago(days=1), id=n)
        self.gh.state_issue("Unstick", 88, [made("app", 501, self.WHY), made("elsewhere", 502, "The screen comes later.")])
        for group in ("open", "completed"):
            self.assertEqual(self.one(on(**self.MACHINES), refiles=[("unstick/app/501", "ACME-9", group)])["lane"], "for:lead", group)

    def test_a_replacement_this_tick_closes_is_waited_for(self):
        self.drop(why=self.WHY)
        there = [("unstick/app/501", "ACME-9", "open")]
        nine = tg.row(9, system=True, key="unstick/app/501", labels=["for:lead"], name="Keep a file's last line")
        real = planner._Planner.free_idle
        for where in ("backlog", "items"):
            for state, closes, name in (("group:cancelled", 0, nine["id"]), ("group:completed", 0, nine["id"]), ("", 1, nine["id"]),
                                        ("group:cancelled", 0, "key:unstick/app/501"), ("group:cancelled", 0, "ref:ACME-9"), ("group:cancelled", 1, "ref:ACME-90")):
                def first(p, source, found, updates, lead):
                    project = p.docs["plane"]["projects"][0]
                    if where == "items":
                        # The ready list names no creation key: only `refiles` has it.
                        project["items"], project["backlog"] = [{k: v for k, v in nine.items() if k != "key"}], [row for row in project["backlog"] if row["id"] != nine["id"]]
                    updates.append({"item": name, "project": "p", "key": "x", "text": "x", "links": [], "state": state})
                    return real(p, source, found, updates, lead)
                with self.subTest(where, state=state, name=name), mock.patch.object(planner._Planner, "free_idle", first):
                    self.assertEqual(len(self.plan(on(**self.MACHINES), nine, refiles=there)), closes)

    def test_a_later_step_of_the_same_tick_that_closes_the_replacement_keeps_this_one(self):
        self.drop(why=self.WHY)
        there = [("unstick/app/501", "ACME-9", "open")]
        for name, closes in (("key:unstick/app/501", 0), ("ref:ACME-9", 0), ("ref:ACME-90", 1)):
            def late(p):
                p.ticket_updates["plane"].append({"item": name, "project": "p", "key": "choice/x", "text": "x", "links": [], "state": "group:cancelled"})
            with self.subTest(name), mock.patch.object(planner._Planner, "handle_keep", late):
                self.plan(on(**self.MACHINES), refiles=there)
                self.assertEqual(len([u for u in self.p["plane_updates"] if u["key"].startswith("replaced/")]), closes)

    def test_what_the_lead_decided_since_is_not_asked_again(self):
        """Its yes landed (the label is off), the step that takes the ghost off did not."""
        self.drop(refile=None)
        update = self.one(on(), triaged=[("accept", "a", fx.ago(hours=3))])
        self.assertEqual((update["key"][:5], update["assignee"], update.get("lane")), ("idle/", ta.SHARED, None))
        self.assertEqual(self.plan(on(), triaged=[("decline", "a", fx.ago(hours=40))]), [], "its no never landed: not groomed over it")

    def test_only_the_items_own_text_as_it_is_now_lets_code_close_it(self):
        self.drop(why=self.WHY)
        there = [("unstick/app/501", "ACME-9", "open")]
        without = {k: v for k, v in self.MACHINES.items() if k != "held_html"}
        self.assertEqual(self.plan(on(**without), refiles=there), [], "not read this tick; its copy may be from before someone wrote on it")
        self.assertEqual(self.plan(on(**self.MACHINES, held_cut=True), refiles=there), [], "read only in part")
        self.assertEqual(self.plan(on(**self.MACHINES), refiles=there, more=1), [], "an item the list left out may wait on it")

    def test_with_a_broker_from_before_it_waits(self):
        self.drop(why=self.WHY)
        self.assertEqual(self.plan(on(**self.MACHINES), refiles=None), [], "not open, and how it ended is not known")

    def test_what_someone_may_have_asked_for_is_never_closed_by_code(self):
        self.drop(why=self.WHY)
        there = [("unstick/app/501", "ACME-9", "open")]
        for name, row in {"no machine filed it": on(created_at=fx.ago(hours=2)), "it names the owner": on(**{**self.MACHINES, "held_html": "<p>The owner asked for this.</p>", "created_at": fx.ago(hours=2)}),
                          "a part of another": on(**self.MACHINES, parent=3)}.items():
            with self.subTest(name):
                self.assertEqual(self.plan(row, refiles=there), [], "it waits while the replacement is open")
                self.assertEqual((self.p["idle_ghosts"]["waits"], self.p["idle_ghosts"]["long"]), (1, 0))
                update = self.one(row, refiles=[(*there[0][:2], "completed")])
                self.assertEqual((update["lane"], update["state"]), ("for:lead", ""))
                self.assertIn("It is not closed by itself:", update["text"])

    def test_a_doctors_or_an_alerts_is_never_closed_as_replaced(self):
        """A replacement does not make the fault go away. None of these names a finding a check can be asked about."""
        self.drop(why=self.WHY)
        for source, row in (("schedule:shift-doctor", {}), ("schedule:ci-doctor-public", {}), ("ghost", {"key": "ghost/501/event/1"}), ("schedule:ideas-scout", {"key": "finding/cd34/20261220"}),
                            ("schedule:ideas-scout", {"held_html": "<p>The scheduled job \"Shift doctor\" found it.</p>"}), ("schedule:ideas-scout", {"name": "Shift doctor: jobs wait"})):
            with self.subTest(source=source, row=row):
                self.filed(source, row.get("key", "finding/ab12/20261220") if source != "schedule:ideas-scout" else "finding/ab12/20261220")
                for group in ("open", "completed"):
                    self.assertEqual(self.plan(on(**{**self.MACHINES, **row}), refiles=[("unstick/app/501", "ACME-9", group)]), [])
                    self.assertEqual((self.p["idle_ghosts"]["waits"], self.p["idle_ghosts"]["long"]), (1, 0), "left on purpose, and counted")
        self.assertIn("1 stay, as what a doctor or an alert filed them for still stands or is not known to be over", json.dumps(self.p))

    def test_one_a_check_filed_is_closed_as_replaced_only_when_its_finding_is_known_to_be_over(self):
        self.drop(why=self.WHY)
        fp = "784280748bd98925"
        key, there = f"finding/{fp}/20261119", [("unstick/app/501", "ACME-9", "open")]
        first = {("app", 400): {"body": f"It is down.\n\nFor the system: key {key}"}, ("app", 401): {"body": "The parser loses the last line."}, ("app", 402): None}
        reads = []

        def named(_self, repo, number):
            reads.append((repo, number))
            return first[(repo, number)]
        for row, source, over, stands in ((dict(key=key), "schedule:shift-doctor", 1, 0), (dict(key="ghost/501/event/1"), "ghost", 1, 0), (dict(key="unstick/app/400"), "lead:unstick", 1, 0),
                                          (dict(key="unstick/app/401"), "lead:unstick", 1, 1), (dict(key="unstick/app/402"), "lead:unstick", 0, 0)):
            for found, closes in ((False, over), (True, stands), (None, stands)):
                with self.subTest(row=row, found=found), mock.patch.object(planner._Planner, "named_issue", named), \
                        mock.patch.object(planner._Planner, "_open_now", lambda _self, _source, _text, found=found: found):
                    self.filed(source, row["key"])
                    updates = self.plan(on(**{**self.MACHINES, **row}), refiles=there)
                    self.assertEqual([u["key"].split("/")[0] for u in updates], ["replaced"] * closes)
                    self.assertEqual(self.p["idle_ghosts"]["waits"], 1 - closes)
        self.assertIn(("app", 400), reads)
        # A check that says its own finding is over settles it, whatever the new one is called. For what no check filed, the title does.
        with mock.patch.object(planner._Planner, "_open_now", lambda _self, _source, _text: False):
            for source, way in (("schedule:shift-doctor", "replaced"), ("schedule:ideas-scout", "idlelead")):
                self.filed(source, key)
                self.assertEqual(self.one(on(**dict(self.MACHINES, key=key, name="The parser is down")), refiles=there)["key"].split("/")[0], way)

    def test_the_first_tickets_it_reads_leave_the_stopped_tickets_their_number(self):
        asked = []

        class Reads(idleghost.IdleGhosts, stillfound.StillFound):
            tracker_lines, schedule_list, org = [], [], "acme"

            def __init__(self):
                self.gh, self._named_issues = self, {("app", 1): {}}

            def issue(self, _org, repo, number):
                asked.append(number)
                return {"body": "The parser loses the last line."}
        reads = Reads()
        said = [reads.still_checked({"key": f"unstick/app/{n}", "name": "x"}, "x") for n in range(100, 100 + idleghost.FOUND_READS + 2)]
        self.assertEqual((said.count(False), said[-2:], len(asked)), (idleghost.FOUND_READS, [None, None], idleghost.FOUND_READS))
        self.assertEqual(reads._named_issues, {("app", 1): {}})

    def test_the_label_goes_on_before_the_ghost_comes_off(self):
        self.drop(refile=None)
        self.assertEqual((self.one(on())["lane"], self.one(on()).get("assignee")), ("for:lead", None))
        update = self.one(on(labels=["for:lead"]))
        self.assertEqual((update["key"], update["assignee"], update.get("lane")), (f"idle/app/501/{NOW:%Y%m%d}", ta.SHARED, None))

    def test_a_move_whose_run_could_not_be_checked_leaves_it(self):
        self.drop(refile=None)
        real = planner._Planner.lead_line_ok
        with mock.patch.object(planner._Planner, "lead_line_ok", lambda p, line: False if "refile" in line else real(p, line)):
            self.assertEqual(self.plan(on()), [])
            self.plan(on("ghosts", labels=["for:lead"]), triaged=[("accept", "a", fx.ago(days=3))])
            self.assertEqual((self.p["lead_queue"], [u for u in self.p["plane_updates"] if u["key"].startswith("triage/")]), ([], []), "asked and told nothing")

    def test_a_yes_from_before_the_drop_starts_nothing(self):
        self.drop(refile=None)
        before, after = ("accept", "a", fx.ago(days=3)), ("accept", "b", fx.ago(hours=3))
        for key in (self.KEY, "ghost/7/schedule/1"):
            for said, yes in ((before, False), (after, True)):
                with self.subTest(key, at=said[2]), mock.patch.object(self, "KEY", key):
                    self.plan(on("ghosts", system=True, key="ghost/7/schedule/1"), triaged=[said])
                    self.assertEqual(bool([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"]), yes)

    def test_switched_off_again_the_last_decision_still_holds(self):
        self.drop(refile=None)
        yes, no = ("accept", "a", fx.ago(days=3)), ("decline", "b", fx.ago(hours=3))
        for said, took in (([yes], True), ([yes, no], False)):
            self.plan(on("ghosts"), policy=tg.GROOM, triaged=said)
            planned = []
            with mock.patch.object(planner._Planner, "idle_ghosts_feed", lambda p: planned.append(p.lead_took_item(tp.uid(7))) or {}):
                self.plan(on("ghosts"), policy=tg.GROOM, triaged=said)
            self.assertEqual(planned, [took], said)

    def test_the_words_that_leave_a_part_for_later(self):
        for why in ("The parser is covered; the screen fix is deferred.", "Start with the parser.", "The screen needs its own ticket.", "Do the rest once the API is there.",
                    "The screen is out of scope here.", "Only the parser is in this ticket.", "The screen fix is left for a future ticket.",
                    "Narrowed to the parser. The screen fix remains to be done.", "Narrowed to the parser; the screen fix must wait."):
            self.assertTrue(idleghost.left_for_later(why), why)
        self.assertEqual(idleghost.left_for_later("Two runs ended without a report. The work belongs in brodec, not agents."), "")

    def test_off_the_lead_hears_nothing_new(self):
        self.plan(on("ghosts", labels=["for:lead"]), policy=tg.GROOM)
        (entry,) = self.p["lead_queue"]
        self.assertFalse(entry["what"].startswith("THIS WAS TRIED") or "since" in entry)
        self.plan(on("ghosts", labels=["for:lead"]), policy=tg.GROOM, triaged=[("accept", "a", fx.ago(days=3))])
        self.assertEqual(self.p["lead_queue"], [], "decided once, as ever")

    def test_narrower_words_on_the_item_itself_are_groomed(self):
        self.drop(refile=None, home="ACME-7")
        (update,) = self.plan(on())
        self.assertNotIn("lane", update)

    def test_the_leads_list_takes_what_the_lead_can_read_and_the_rest_wait(self):
        waiting = [tg.row(100 + n, labels=["for:lead"], system=True, key=f"finding/{n}/x") for n in range(planner.idleghost.LEAD_READS)]
        self.drop(refile=None)
        self.assertEqual(self.plan(on(), *waiting), [])
        self.assertEqual(len(self.plan(on(), *waiting[1:])), 1)
        self.assertEqual(self.plan(on(), dict(waiting[0], by_bot=True), *waiting[1:]), [], "one the broker still lists apart counts too")
        self.assertEqual(self.plan(on(labels=["needs-owner"]), *waiting)[0].get("lane"), None, "on a lane already: only the ghost comes off")

    def test_what_vector_gave_up_comes_last_whatever_its_priority(self):
        class Four(idleghost.IdleGhosts):
            now, org, docs, links = NOW, "acme", {}, ticketlinks.Links("acme", None)
            shared_account = lambda self, source: self.account
            frees = lambda self: False
            aside_rows = lambda self: []
            lead_lane_items = lambda self, text: [{}] * (idleghost.LEAD_READS - 2)
            idle_way = lambda self, row, idle: (row["way"], None, "")
            ghosts_named = lambda self, ids: "Max"
            dropped_words = lambda self, copy: "Dropped."
        rows = [{"id": f"item{n}", "project_id": "p", "sequence_id": n, "priority": priority, "way": way, "updated_at": "", "labels": []}
                for n, (priority, way) in enumerate((("urgent", "lead-given"), ("low", "lead-part"), ("urgent", "free"), ("none", "lead-gone")))]
        for account, count, sent in (("shared", {"free": 1, "lead-part": 1, "lead-gone": 1, "later": 1}, ["item2", "item1", "item3"]),
                                     ("", {"free": 1, "lead-part": 1, "lead-gone": 1, "lead-given": 1}, [])):
            tick, updates = Four(), []
            tick.account = account
            found = [(row, {"started": False, "sure": True, "copy": {"repo": "app", "issue": 500 + n}, "ghosts": ["builder"], "since": NOW}) for n, row in enumerate(rows)]
            self.assertEqual((tick.free_idle(None, found, updates, "vector"), [u["item"] for u in updates]), (count, sent))
            self.assertEqual([idle["way"] for _row, idle in found][0], "later" if account else "lead-given", "each is said once")

    def test_the_step_that_sends_an_item_back_leaves_it_to_the_next_tick(self):
        for policy in (FREE, tg.GROOM):
            self.plan(on(state={"name": "In Progress", "group": "started"}), policy=policy)
            (back,) = [u for u in self.p["plane_updates"] if u["key"] == "regroom/app/501"]
            self.assertEqual((back["state"], back.get("assignee"), back.get("lane")), ("group:backlog", None, None))

    def test_the_lead_is_told_and_decides_again_after_a_new_try(self):
        row = on("ghosts", labels=["for:lead"])
        before, after = ("accept", "a", fx.ago(days=3)), ("decline", "b", fx.ago(hours=3))
        self.plan(row, triaged=[before])
        (entry,) = self.p["lead_queue"]
        self.assertTrue(entry["what"].startswith("THIS WAS TRIED AND STOPPED. VECTOR closed app#501"), entry["what"][:80])
        (shown,) = feed._Feed(fx.cfg(), None, {"lead_queue": [entry]}, (), NOW, True).for_lead()
        self.assertEqual(shown["since"], fx.ago(days=2))
        told = lambda: [(u["key"], u.get("state", "")) for u in self.p["plane_updates"] if u["key"].startswith("triage/")]
        self.assertEqual(told(), [])
        self.plan(row, triaged=[before, after])
        self.assertEqual((self.p["lead_queue"], len(told())), ([], 1))
        self.assertRegex(told()[0][0], r"^triage/decline/[0-9]{12}$", "the tracker has heard triage/... from the first")
        crossed = dict(row, founder_answer={"id": "x", "at": fx.ago(minutes=185), "said": "Alice chose: Not now."})
        self.plan(crossed, triaged=[before, after])
        self.assertRegex(told()[0][0], r"^triage/answered/[0-9]{12}$", "his answer crossed the second decision too")

    def test_an_answer_from_before_that_try_is_not_taken(self):
        row = on("ghosts", labels=["for:lead"])
        for made, rule, wrote in ((fx.ago(days=3), "triage-before-its-last-try", 0), (fx.ago(minutes=5), None, 1)):
            request = dict(tl.triage_request(self.KEY, "accept", "Yes."), decided_at=made)
            self.plan(row, requests=[request])
            self.assertEqual(len([a for a in self.p["actions"] if a["type"] == "triage"]), wrote, made)
            self.assertEqual("triage-before-its-last-try" in json.dumps(self.p["lead_results"]), bool(rule))


class Sent(unittest.TestCase):
    def test_they_go_after_everything_else(self):
        turn = lambda key: tickets_tick._turn({"key": key})
        self.assertLess(max(map(turn, ("choice/x", "regroom/app/1", "lane/x", "run/app/1/2", "done/app/1"))), min(map(turn, ("idle/app/1/20261222", "idlelead/app/1/20261222", "replaced/app/1"))))

    def test_no_batch_mixes_them_with_anything_else(self):
        lane = lambda n, key: {"item": tp.uid(n), "project": tp.uid(1), "key": key, "text": "x", "links": [], "state": "", "lane": "for:lead"}
        updates = [lane(n, f"idlelead/app/{n}/20261222") for n in range(1, 26)] + [lane(n, f"lane/{n}") for n in range(30, 33)]
        batches = [updates[i:i + tickets_tick.MAX_UPDATES] for i in range(0, len(updates), tickets_tick.MAX_UPDATES)]
        made = [b for group in tickets_tick._by_turn([(b, "lane") for b in batches]) for b, _k in group]
        self.assertEqual([len(b) for b in made], [3, 20, 5])
        self.assertTrue(all(len({u["key"].split("/")[0] for u in b}) == 1 for b in made))
        mixed = [lane(n, f"done/{n}") for n in range(1, 16)] + [lane(n, f"lane/{n}") for n in range(30, 40)]
        self.assertEqual([len(b) for group in tickets_tick._by_turn([(mixed[:20], "lane"), (mixed[20:], "lane")]) for b, _k in group], [20, 5], "the rest as before")


class Doctor(unittest.TestCase):
    def found(self, **block):
        return doctor.check_idle_ghost({"taken_at": markers.iso(NOW), "control_repo": "control", "schedule_filing": {"idle_ghosts": block}})

    def test_more_than_a_day_is_a_ticket(self):
        item = {"ref": "ACME-7", "ghost": "builder", "since": markers.iso(NOW - timedelta(days=9)), "copy": "app#501"}
        (one,) = self.found(count=3, long=2, frees=True, items=[item])
        self.assertEqual((one.check, one.action), ("idle_ghost", "ticket"))
        self.assertIn("2 tracker items still name a ghost", one.title)
        self.assertIn("ACME-7: builder, nothing ran on it for 9 days; its copy app#501 is closed.", one.ticket_body)
        (off,) = self.found(count=3, long=2, frees=False, items=[item])
        self.assertIn("`groom.free_idle` is off", off.ticket_body)

    def test_an_account_the_register_does_not_know_is_a_ticket_the_same_day(self):
        (one,) = self.found(count=3, long=0, frees=False, items=[], unknown={"count": 3, "accounts": [["static", 2], ["wick", 1]]})
        self.assertEqual((one.check, one.action), ("idle_ghost", "ticket"))
        self.assertEqual(one.title, "3 tracker items belong to an account the ghost register doesn't know")
        self.assertIn("- static: 2 open items.\n- wick: 1 open item.", one.ticket_body)
        self.assertEqual(len(self.found(count=3, long=2, frees=False, items=[], unknown={"count": 2, "accounts": [["static", 2]]})), 2, "beside the other")

    def test_nothing_long_or_nothing_read_says_nothing(self):
        self.assertEqual((self.found(count=3, long=0, frees=True, items=[]), self.found(), doctor.check_idle_ghost({})), ([], [], []))


if __name__ == "__main__":
    unittest.main()
