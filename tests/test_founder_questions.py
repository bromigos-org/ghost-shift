"""Questions for the founders (docs/lead.md, "Questions for the founders"), the tick's part: which tracker items wait on a founder (Plane's
`needs-owner` backlog items, Linear's issues not handed over that name a
founder or a decision), what a founder's answer means (by code, from the
store's signed answer alone), and what it does to the item, in Plane and in
Linear. The broker's side is broker/tests/test_founder_questions.py; the
lead's, lead/tests/test_asking.py."""

import dataclasses
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import NOW

import tickets_tick
from agentlib import config, feed, founderq, planner, policy as policies
import test_groom as tg
import test_linear as tl
import test_plane as tp
from test_policy import SIG, resolution

OWNER_LABEL = "needs-owner"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def plane_row(n=31, **over) -> dict:
    return tg.row(n=n, **{"labels": [OWNER_LABEL, "repo:app"], "name": "Pick the launch markets",
                          "description_html": "<p>Which markets first? The US list is ready; the EU list needs a second look.</p>", **over})


def linear_row(n=41, **over) -> dict:
    base = {"id": tl.uid(n), "sequence_id": n, "ref": f"ENG-{n}", "url": f"https://linear.app/acme/issue/ENG-{n}", "name": "Pick the launch markets",
            "description": "Which markets first? The US list is ready.", "truncated": False, "labels": ["needs-founder", "repo:app"],
            "state": {"name": "Todo", "group": "unstarted"}, "assignee": None, "created_by": None, "created_at": fx.ago(days=3),
            "updated_at": fx.ago(days=1)}
    base.update(over)
    return base


def linear_doc(*rows, items=()) -> dict:
    doc = tl.document(*items)
    doc["projects"][0]["waiting"] = list(rows)
    doc["projects"][0]["waiting_more"] = 0
    return doc


def question(key: str, decision: str, choice: str, kind: str, choices=None, body="Nick chose: Launch in the US.", request_id="a" * 32, repo="") -> dict:
    answer = resolution(choice=choice, option_kind=kind, **({"choices": choices} if choices else {}))
    return {"request_id": request_id, "business": "acme", "kind": "question", "repo": repo, "title": "Nick answered Q-41 about ENG-41",
            "body": body, "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_question", "quote": "Q-41: Launch in the US"},
            "agreement": "agreed", "decided_at": "2026-12-08T20:00:00Z", "target": "question", "key": key, "decision": decision,
            "resolution": answer, "sig": SIG}


def asked_request(key: str, body: str, request_id="a" * 32) -> dict:
    """The lead's question, open in the store, for a comment on its item."""
    return {"request_id": request_id, "business": "acme", "kind": "question", "repo": "", "title": "Q-41 asked the founders about ENG-41",
            "body": body, "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_question", "quote": "Q-41: Which markets first?"},
            "agreement": "agreed", "decided_at": "2026-12-08T20:00:00Z", "target": "question", "key": key, "decision": "asked"}


def plan_module():
    import plan
    return plan


def lead_tick_module():
    import lead_tick
    return lead_tick


class Meaning(unittest.TestCase):
    def test_what_an_answer_means_is_read_from_the_signed_choice(self):
        self.assertEqual(founderq.decision(resolution(choice="go1", option_kind="choose")), "go")
        self.assertEqual(founderq.decision(resolution(choice="go2", option_kind="choose", choices=["go2", "note1"])), "go", "several, one of them a go")
        self.assertEqual(founderq.decision(resolution(choice="note1", option_kind="choose")), "other")
        self.assertEqual(founderq.decision(resolution(choice="own1", option_kind="owner_does_it")), "other")
        self.assertEqual(founderq.decision(resolution(choice="later", option_kind="decline")), "later")
        self.assertEqual(founderq.decision(resolution(choice="decline", option_kind="decline")), "decline")
        self.assertEqual(founderq.decision(resolution(choice="other", option_kind="alternative")), "other")
        for bad, why in ((resolution(choice="go1", option_kind="decline"), "a kind the id does not have"),
                         (resolution(choice="house", option_kind="choose"), "not an id of the lead's questions"),
                         (resolution(choice="go1", option_kind="choose", choices=["go1", "decline"]), "a decline beside another choice"),
                         (resolution(choice="go1", option_kind="choose", choices=["go2", "go1"]), "the first is not the choice")):
            self.assertEqual(founderq.decision(bad), "", why)

    def test_the_request_is_parsed_strictly(self):
        good = question(f"linear/{tl.uid(41)}", "go", "go1", "choose")
        self.assertEqual(policies.parse_request(good)["decision"], "go")
        for change, why in (({"key": "linear/ENG-41"}, "not an item's key"), ({"decision": "start"}, "not a meaning"),
                            ({"resolution": resolution(choice="go1", role="lead")}, "the lead's own answer"), ({"paths": ["a"]}, "paths"),
                            ({"source": {"intake_id": "e" * 32, "provenance": "request_answer_owner", "quote": "x"}}, "another provenance"),
                            ({"sig": "ed25519:short"}, "a signature of another shape")):
            with self.subTest(why=why), self.assertRaises(policies.RequestError):
                policies.parse_request({**good, **change})
        with self.assertRaises(policies.RequestError):
            policies.parse_request({k: v for k, v in good.items() if k != "resolution"})

    def test_the_keys_are_one_per_item(self):
        self.assertEqual(founderq.anchor("acme", "linear", tl.uid(41)), founderq.anchor("acme", "linear", tl.uid(41)))
        self.assertNotEqual(founderq.anchor("acme", "linear", tl.uid(41)), founderq.anchor("acme", "plane", tl.uid(41)))
        self.assertRegex(founderq.source_key("acme", "linear", tl.uid(41)), r"^ask/[0-9a-f]{32}$")
        self.assertNotEqual(founderq.source_key("acme", "linear", tl.uid(41), 2), founderq.source_key("acme", "linear", tl.uid(41)))


class Which(unittest.TestCase):
    def test_linear_by_its_labels_alone(self):
        kind = lambda **over: founderq.founder_kind("linear", linear_row(**over), ("needs-founder",), ("money-alert",), ("activation-gated",))  # noqa: E731
        for state in ({"name": "Backlog", "group": "backlog"}, {"name": "Todo", "group": "unstarted"}, {"name": "In Review", "group": "started"}):
            self.assertEqual(kind(state=state), "decision", state["name"])
        self.assertEqual(kind(labels=["Status:needs-founder"]), "decision", "a grouped label by its own name")
        self.assertEqual(kind(labels=["NEEDS-FOUNDER"]), "decision", "case aside")
        self.assertEqual(kind(labels=["money-alert", "needs-founder"]), "money")
        self.assertEqual(kind(labels=["activation-gated"]), "activation")
        self.assertEqual(kind(labels=["bug"], description="Blocked on the founders: we need a founder's decision."), "", "never by its wording")
        self.assertEqual(kind(labels=[], state={"name": "Needs decision", "group": "unstarted"}), "", "never by its state")
        self.assertEqual(kind(labels=["blocked"]), "", "`blocked` may be a third party: not by default")
        self.assertEqual(founderq.founder_kind("linear", linear_row(labels=["blocked"]), ("needs-founder", "blocked")), "decision", "unless listed")
        self.assertEqual(kind(state={"name": "Done", "group": "completed"}), "")

    def test_the_labels_are_the_businesss(self):
        settings = tl.cfg().linear
        self.assertEqual((settings.founder_labels, settings.money_labels, settings.activation_labels),
                         (("needs-founder",), ("money-alert",), ("activation-gated",)))
        own = tl.cfg(tl.LINEAR + "    founder_labels: [needs-founder, blocked]\n    money_labels: []\n").linear
        self.assertEqual((own.founder_labels, own.money_labels), (("needs-founder", "blocked"), ()))
        with self.assertRaises(config.ConfigError):
            tl.cfg(tl.LINEAR + "    founder_labels: needs-founder\n")
        with self.assertRaises(config.ConfigError):
            tp.cfg(tp.PLANE + "    founder_labels: [needs-owner]\n")

    def test_plane_by_the_owners_lane(self):
        self.assertEqual(founderq.founder_kind("plane", plane_row()), "decision")
        self.assertEqual(founderq.founder_kind("plane", plane_row(system=True)), "", "the system's proposals keep their own card")
        self.assertEqual(founderq.founder_kind("plane", plane_row(labels=["repo:app"])), "")

    def test_what_only_the_owner_decides(self):
        self.assertEqual(founderq.owner_category("Raise the price to $12"), "money")
        self.assertEqual(founderq.owner_category("Sign the reseller contract"), "legal")
        self.assertEqual(founderq.owner_category("Rotate the API keys"), "secret")
        self.assertEqual(founderq.owner_category("Send the newsletter"), "send_as_person")
        self.assertEqual(founderq.owner_category("Pick the launch markets"), "")


def store_max_request_seconds() -> int:
    """The session store's limit on a request's expiry, read from its source
    (sessions.py needs psycopg to import)."""
    with open(os.path.join(ROOT, "sessions", "sessions.py"), encoding="utf-8") as handle:
        found = re.search(r"^MAX_REQUEST_SECONDS = (\d+) \* 86400$", handle.read(), re.M)
    return int(found.group(1)) * 86400


def lead_asks(status_feed: dict, now: float, left: list | None = None, reading: str | None = None) -> list:
    """The lead's pass over the feed's `for_questions` (lead/asking.py), with
    stand-ins for its broker, models, outbox and log: the store events it
    records. The models do not answer, so the fixed words are used, unless
    `reading` is the frontier's answer. `left`: what it leaves the broker."""
    left = [] if left is None else left
    if os.path.join(ROOT, "lead") not in sys.path:
        sys.path.append(os.path.join(ROOT, "lead"))      # figures.py, beside asking.py in the lead's image
    spec = importlib.util.spec_from_file_location("lead_asking_for_tick_test", os.path.join(ROOT, "lead", "asking.py"))
    asking = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(asking)
    recorded = []
    with tempfile.TemporaryDirectory() as tmp:
        stub = SimpleNamespace(
            settings=SimpleNamespace(business="acme", log_path=os.path.join(tmp, "lead.log"), local_model="hive", model_seconds=1),
            broker=SimpleNamespace(feed=lambda: status_feed, admin_read=lambda *a: (404, None), leave=lambda request: left.append(request) or "queued"),
            gateway=SimpleNamespace(chat=lambda *a, **k: None, respond=lambda *a, **k: reading),
            sessions=SimpleNamespace(enabled=True, record=lambda events: recorded.extend(events) or True, wake=threading.Event(), refused_hooks=[]),
            log=SimpleNamespace(append=lambda **k: None, say=lambda **k: None), question_prompt="", new_id=lambda: "d" * 32,
            ruled=lambda prompt: prompt)      # Lead.ruled with no company rules in the feed
        helpers = {"block": lambda name, data, tag: data, "strict_object": lambda text, *a: json.loads(text) if text else None, "text_ok": lambda *a: True,
                   "one_line": lambda text, limit: " ".join(str(text).split())[:limit], "redact": lambda text: text,
                   "utc": lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        asking.Asking(stub, helpers, clock=lambda: now).pass_once()
    return recorded


class Linear(tl.Base):
    def plan(self, *rows, requests=(), items=()):
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc(*rows, items=items)},
                                  lead={"requests": list(requests), "policy": tg.pol(), "autostart": True})

    def ours(self, p):
        return [u for u in p["linear_updates"] if u["key"].startswith("question/")]

    def test_an_issue_that_waits_on_a_founder_is_listed_for_the_lead(self):
        p = self.plan(linear_row(), linear_row(42, labels=["bug"], description="It crashes."))
        (entry,) = p["founder_questions"]
        self.assertEqual((entry["key"], entry["ref"], entry["url"], entry["repo"], entry["ready_label"], entry["owner_only"]),
                         (f"linear/{tl.uid(41)}", "ENG-41", "https://linear.app/acme/issue/ENG-41", "app", "ghost-ready", ""))
        self.assertEqual(self.filed(p), [], "listed, never taken by itself")
        mirrored = feed._Feed(fx.cfg(), None, {"founder_questions": p["founder_questions"]}, (), NOW, True).for_questions()
        self.assertEqual([(q["key"], q["kind"], q["repos"]) for q in mirrored], [(entry["key"], "decision", [])])
        self.assertIn("for_questions", feed.MIRROR_ONLY, "the lead's only: never in the public feed")

    def test_the_feed_says_whether_the_list_is_whole(self):
        """The lead takes back a question whose item went missing only from a
        list the tick read whole (lead/asking.py `settle_open`)."""
        p = self.plan(linear_row())
        self.assertIs(p["founder_questions_whole"], True)
        doc = linear_doc(linear_row())
        doc["projects"][0]["waiting_more"] = 3
        cut = planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": doc}, lead={"requests": [], "policy": tg.pol(), "autostart": True})
        self.assertIs(cut["founder_questions_whole"], False, "items left out: not whole")
        # An item that waits on the founders, its text not read this time (ticket 1519, 2026-12-22): never taken as gone.
        unread = self.plan(linear_row(), linear_row(43, description=None))
        self.assertEqual([q["ref"] for q in unread["founder_questions"]], ["ENG-41"])
        self.assertIs(unread["founder_questions_whole"], False, "one of theirs not read: not whole")
        other = self.plan(linear_row(), linear_row(43, description=None, labels=["bug"]))
        self.assertIs(other["founder_questions_whole"], True, "an unread item that is not theirs changes nothing")
        self.assertIn("questions_whole", feed.MIRROR_ONLY, "the lead's only")

    def test_a_needs_founder_issue_reaches_the_leads_request(self):
        # NORTHWIND, 2026-12-09: needs-founder issues, none handed over, and no card in Needs you. A Linear snapshot
        # as the broker answers it, through the tick, the status feed's mirror and the lead's pass, to the
        # store's request, with an expiry the store takes. Since 2026-12-10 only for one a founder asked to
        # be asked (the `reask` label) or the founders' alone: a plain decision is VECTOR's (VectorDecides).
        p = self.plan(linear_row(labels=["needs-founder", "reask"], state={"name": "Backlog", "group": "backlog"}))
        self.assertEqual(p["founder_questions_line"], "Founder questions: 1 asked, waiting not read, 0 answered.")
        built = feed.build(self.cfg, self.gh, p, [], NOW)
        (entry,) = built["for_questions"]
        self.assertEqual((entry["key"], entry["kind"], entry["ref"], entry["labels"], entry["decides"]),
                         (f"linear/{tl.uid(41)}", "decision", "ENG-41", ["needs-founder", "reask"], "founders"))
        (event,) = lead_asks(built, NOW.timestamp())
        self.assertEqual((event["type"], event["source"]["key"], event["payload"]["ticket"]["ref"]),
                         ("request.opened", founderq.source_key("acme", "linear", tl.uid(41)), "ENG-41"))
        self.assertEqual(event["payload"]["eligible"], {"roles": ["owner"], "subs": []})
        ahead = datetime.strptime(event["payload"]["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() - NOW.timestamp()
        self.assertTrue(0 < ahead <= store_max_request_seconds() + 60, f"the store refuses an expiry {ahead / 86400:.1f} days ahead")

    def test_the_business_own_names_and_the_issue_comments_reach_the_lead(self):
        # A plan named like a person ("Studio Max"), and a figure a later comment moved on: both reach the lead's question.
        cfg = dataclasses.replace(self.cfg, own_names=("Studio Max", "Studio Min"))
        row = linear_row(name="Pricing check: $388 MRR against $675 COGS", description="Is a 3rd Studio Max sub worth it?",
                         created_at="2026-07-14T17:00:00Z", comments=[{"at": "2026-12-08T18:00:00Z", "text": "COGS is now above $1,000 a month."}])
        p = planner.build_plan(cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc(row)},
                               lead={"requests": [], "policy": tg.pol(), "autostart": True})
        built = feed.build(cfg, self.gh, p, [], NOW)
        self.assertEqual(built["question_words"], {"own_names": ["Studio Max", "Studio Min"], "figures": {}})
        self.assertIn("question_words", feed.MIRROR_ONLY)
        (entry,) = built["for_questions"]
        self.assertEqual((entry["created_at"], entry["comments"]), ("2026-07-14T17:00:00Z", [{"at": "2026-12-08T18:00:00Z",
                                                                                              "text": "COGS is now above $1,000 a month."}]))
        (event,) = lead_asks(built, NOW.timestamp())
        self.assertEqual(event["payload"]["own_names"], ["Studio Max", "Studio Min"])
        # COGS: the business configured no figure as one, so it is not available yet (never the comment's or title's number).
        self.assertIn("COGS: not available yet", event["payload"]["checked"])
        self.assertNotIn("$1,000", event["payload"]["checked"])

    def test_the_tick_says_its_line_on_them_every_tick(self):
        self.assertEqual(self.plan()["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 0 answered.", "zeros included")
        p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", "later", "later", "decline")])
        self.assertEqual(p["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 1 answered; 1 for VECTOR to decide.")
        waits = planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": None},
                                   lead={"requests": [question(f"linear/{tl.uid(41)}", "later", "later", "decline")], "policy": tg.pol(), "autostart": True})
        self.assertEqual(waits["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 0 answered; 1 answer(s) held for a later tick.",
                         "its items not fetched")

    def test_the_leads_open_question_goes_on_the_issue(self):
        # NORTHWIND, 2026-12-09: the questions were open only in the store, where NORTHWIND's founders did not look.
        body = "Question for the founders (Q-41): Which markets first?\n- The US (VECTOR recommends)\n- Not now\nAnswer it in BRODEC: Ghosts, Needs you, card Q-41."
        asked = asked_request(f"linear/{tl.uid(41)}", body)
        self.assertEqual(policies.parse_request(asked)["decision"], "asked")
        p = self.plan(linear_row(), requests=[asked])
        (update,) = [u for u in p["linear_updates"] if u["key"].startswith("asked/")]
        self.assertEqual((update["item"], update["text"], update.get("ready", ""), update.get("state", "")), (tl.uid(41), body, "", ""))
        self.assertEqual(update["replace"], "asked", "asked again, its earlier comment is edited in place (docs/lead.md, \"Asking again\")")
        self.assertIn({"request_id": "a" * 32, "outcome": "never", "rule": "question.asked", "repo": "", "issue": 0}, p["lead_results"])
        self.assertEqual(self.filed(p), [], "posting the question starts nothing")
        self.assertEqual(p["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 0 answered; 1 for VECTOR to decide; 1 posted on their tracker items.")
        gone = self.plan(linear_row(labels=["bug"]), requests=[asked])
        self.assertEqual([u for u in gone["linear_updates"] if u["key"].startswith("asked/")], [], "no longer waiting: not posted")
        with self.assertRaises(policies.RequestError):
            policies.parse_request({**asked, "repo": "app"})

    def test_a_reask_label_reaches_the_lead_and_comes_off_with_the_question(self):
        # docs/lead.md, "Asking again": a founder puts `reask` on the item; the lead writes the question again,
        # and the tick takes the label off with the comment it edits in place.
        row = linear_row(labels=["needs-founder", "Reask"])
        p = self.plan(row)
        (entry,) = p["founder_questions"]
        self.assertTrue(entry["reask"])
        (mirrored,) = feed.build(self.cfg, self.gh, p, [], NOW)["for_questions"]
        self.assertTrue(mirrored["reask"], "the lead reads it from the feed")
        self.assertFalse(self.plan(linear_row())["founder_questions"][0]["reask"])
        asked = asked_request(f"linear/{tl.uid(41)}", "Question for the founders (Q-43): a 3rd Studio Max sub?")
        (update,) = [u for u in self.plan(row, requests=[asked])["linear_updates"] if u["key"].startswith("asked/")]
        self.assertNotIn("unlabel", update, "a post from before the lead asked again (a day-on repost) never takes the label off")
        reasked = dict(asked, reask=True)
        self.assertIs(policies.parse_request(reasked)["reask"], True)
        with self.assertRaises(policies.RequestError):
            policies.parse_request(dict(asked, reask=False))
        (update,) = [u for u in self.plan(row, requests=[reasked])["linear_updates"] if u["key"].startswith("asked/")]
        self.assertEqual((update["replace"], update["unlabel"]), ("asked", ["Reask"]), "the post of the question asked again: as the item spells it")
        (update,) = [u for u in self.plan(linear_row(), requests=[reasked])["linear_updates"] if u["key"].startswith("asked/")]
        self.assertNotIn("unlabel", update, "no label, nothing taken off")
        self.assertIn("unlabel", tickets_tick.UPDATE_KEYS, "the tick sends it (tests/test_plane.py holds it equal to the broker's)")

    def test_a_title_a_system_account_wrote_is_rewritten_with_one_comment(self):
        # NORTHWIND, 2026-12-10: ticket 7, filed by its admin agent, still said "below COGS ($675/mo)" after the re-ask.
        was, title = "Studio Max is priced below COGS ($675/mo)", "Studio Max is priced below COGS (not available yet)"
        app = {"id": tl.uid(900), "name": "Admin Agent", "role": 0, "app": True}
        row = linear_row(name=was, created_by=app)
        (entry,) = self.plan(row)["founder_questions"]
        self.assertIs(entry["system_made"], True)
        (mirrored,) = feed.build(self.cfg, self.gh, self.plan(row), [], NOW)["for_questions"]
        self.assertIs(mirrored["system_made"], True, "the lead reads it from the feed")
        asked = dict(asked_request(f"linear/{tl.uid(41)}", "Question for the founders (Q-43): Raise the Studio Max price?"),
                     retitle={"was": was, "title": title})
        self.assertEqual(policies.parse_request(asked)["retitle"], {"was": was, "title": title})
        p = self.plan(row, requests=[asked, dict(asked, request_id="b" * 32)])
        (renamed,) = [u for u in p["linear_updates"] if u.get("title")]
        self.assertEqual(renamed["title"], title)
        self.assertTrue(renamed["key"].startswith("retitled/"))
        self.assertIn(f"It was:\n{was}\n", renamed["text"], "the old title, so the change can be seen and undone")
        self.assertEqual(len([u for u in p["linear_updates"] if u["key"].startswith("asked/")]), 1, "the question's comment as ever")
        # Sent again on a later tick (a retry): the same comment key, which the tracker keeps once.
        (again,) = [u for u in self.plan(row, requests=[asked])["linear_updates"] if u.get("title")]
        self.assertEqual(again["key"], renamed["key"])
        # Its title changed since (the new one, or a person's own): nothing.
        for now in (title, "Studio Max pricing"):
            self.assertEqual([u for u in self.plan(linear_row(name=now, created_by=app), requests=[asked])["linear_updates"] if u.get("title")], [])
        self.assertIn("title", tickets_tick.UPDATE_KEYS, "the tick sends it (tests/test_plane.py holds it equal to the broker's)")
        with self.assertRaises(policies.RequestError):
            policies.parse_request(dict(asked, retitle={"was": was, "title": was}))

    def test_a_title_a_person_wrote_is_kept(self):
        was = "Studio Max is priced below COGS ($675/mo)"
        asked = dict(asked_request(f"linear/{tl.uid(41)}", "Question for the founders (Q-43): Raise the Studio Max price?"),
                     retitle={"was": was, "title": "Studio Max is priced below COGS (not available yet)"})
        person = linear_row(name=was, created_by={"id": tl.uid(901), "name": "nick", "role": 2, "app": False})
        self.assertIs(self.plan(person)["founder_questions"][0]["system_made"], False)
        p = self.plan(person, requests=[asked])
        self.assertEqual([u for u in p["linear_updates"] if u.get("title") or u["key"].startswith("retitled/")], [], "a person's title is theirs")
        self.assertEqual(len([u for u in p["linear_updates"] if u["key"].startswith("asked/")]), 1)
        # A business's own system account named in business.yml `system_accounts` is no person.
        named = linear_row(name=was, created_by={"id": tl.uid(902), "name": "Admin Agent", "role": 2, "app": False})
        cfg = dataclasses.replace(self.cfg, system_accounts=(tl.uid(902),))
        p = planner.build_plan(cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc(named)},
                               lead={"requests": [asked], "policy": tg.pol(), "autostart": True})
        self.assertEqual([u["title"] for u in p["linear_updates"] if u.get("title")], ["Studio Max is priced below COGS (not available yet)"])

    def test_waiting_is_what_the_store_holds_open(self):
        # NORTHWIND, 2026-12-09: "40 asked, 0 waiting" while Q-9 to Q-28 were open. Waiting is the store's count of
        # questions asked and not answered (the lead posts the same ones), as the broker gave it to the tick.
        p = planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc(linear_row())},
                               lead={"requests": [], "policy": tg.pol(), "autostart": True}, founder_open=20)
        self.assertEqual(p["founder_questions_line"], "Founder questions: 0 asked, 20 waiting, 0 answered; 1 for VECTOR to decide.")
        zero = planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc()}, founder_open=0)
        self.assertEqual(zero["founder_questions_line"], "Founder questions: 0 asked, 0 waiting, 0 answered.")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "lead.json")
            for document, expected in (({"requests": [], "founder_questions": {"open": 20}}, 20), ({"requests": []}, None),
                                       ({"requests": [], "founder_questions": {"open": True}}, None), ({"requests": [], "founder_questions": {"open": -1}}, None)):
                with open(path, "w", encoding="ascii") as handle:
                    json.dump(document, handle)
                self.assertEqual(plan_module().founder_open(path), expected, document)
        self.assertEqual(lead_tick_module().founder_questions({"open": 20}), {"open": 20})
        for bad in ({"open": "20"}, {"open": 20, "words": "x"}, None, {"open": False}):
            self.assertIsNone(lead_tick_module().founder_questions(bad), bad)

    def test_every_open_question_is_posted_this_tick(self):
        # NORTHWIND, 2026-12-09: 10 posted a tick. The posts are not counted toward the requests decided a tick.
        rows = [linear_row(n) for n in range(41, 41 + 45)]
        asks = [asked_request(f"linear/{tl.uid(n)}", f"Question for the founders (Q-{n}): Which markets first?", request_id=f"{n:032x}")
                for n in range(41, 41 + 45)]
        p = self.plan(*rows, requests=asks)
        self.assertEqual(len([u for u in p["linear_updates"] if u["key"].startswith("asked/")]), 45)
        self.assertEqual(sum(1 for r in p["lead_results"] if r["rule"] == "question.asked"), 45)
        self.assertFalse([w for w in p["warnings"] if "wait for the next tick" in w])

    def test_a_question_not_posted_is_said_with_its_key_and_why(self):
        # NORTHWIND, 2026-12-09: Q-43 (ticket 7) was queued, the tick said "9 posted", and nothing about the tenth.
        def ask(n, body="Question for the founders (Q-%d): Go?"):
            return dict(asked_request(f"linear/{tl.uid(n)}", body % n if "%d" in body else body, request_id=f"{n:032x}"),
                        title=f"Q-{n} asked the founders about ENG-{n}")
        p = self.plan(linear_row(41), linear_row(42, labels=["bug"]), requests=[ask(41), ask(42), ask(43), ask(44, body="<>")])
        lines = [line for line in p["groom_report"] if line.startswith("Founder question ")]
        self.assertEqual(lines, [
            f"Founder question Q-42 not posted on linear/{tl.uid(42)}: its item no longer waits on a founder; not posted.",
            f"Founder question Q-43 not posted on linear/{tl.uid(43)}: item not found among Linear's items that wait on a founder this tick "
            "(handed over, closed, or outside the broker's list); the lead sends it again within a day.",
            f"Founder question Q-44 not posted on linear/{tl.uid(44)}: refused: no words left once cleaned; the lead sends it again when they change."])
        self.assertEqual(p["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 0 answered; 1 for VECTOR to decide; 1 posted on their tracker items; "
                         "3 not posted (each named in its own line).")
        unfetched = planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": None},
                                       lead={"requests": [ask(41)], "policy": tg.pol(), "autostart": True})
        self.assertIn(f"Founder question Q-41 not posted on linear/{tl.uid(41)}: Linear's items were not fetched this tick; "
                      "the broker serves it again next tick.", unfetched["groom_report"])

    def test_go_takes_the_issue_this_tick_and_labels_it(self):
        p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["how"], action["by"]), ("app", "founder", "Nick"))
        (update,) = self.ours(p)
        self.assertEqual((update["text"], update["ready"], update["repo"], update["state"]), ("Nick chose: Launch in the US.", "ghost-ready", "app", ""))
        self.assertEqual(update["drop"], ["needs-founder"], "taken off in the same change")
        self.assertNotIn("lane", update, "Linear has no lanes")
        self.assertIn({"request_id": "a" * 32, "outcome": "never", "rule": "question.go", "repo": "", "issue": 0}, p["lead_results"])

    def test_the_question_asks_which_repository_when_the_issue_names_none(self):
        (entry,) = self.plan(linear_row(labels=["needs-founder"]))["founder_questions"]
        self.assertEqual((entry["repo"], entry["repos"], entry["kind"], entry["drop"]), ("", ["app"], "decision", ["needs-founder"]),
                         "the private repositories ghosts work on (site is public)")
        p = self.plan(linear_row(labels=["needs-founder"]), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose", repo="app")])
        (action,) = self.filed(p)
        self.assertEqual(action["repo"], "app")
        (update,) = self.ours(p)
        self.assertEqual((update["repo"], update["drop"]), ("app", ["needs-founder"]))
        p = self.plan(linear_row(labels=["needs-founder"]), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose", repo="site")])
        self.assertEqual(self.filed(p), [], "never a public repository")

    def test_money_alert_stays_the_owners(self):
        (entry,) = self.plan(linear_row(labels=["money-alert", "needs-founder", "repo:app"]))["founder_questions"]
        self.assertEqual((entry["kind"], entry["owner_only"], entry["drop"]), ("money", "money", []))
        p = self.plan(linear_row(labels=["money-alert", "repo:app"]), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        self.assertEqual(self.filed(p), [])
        (update,) = self.ours(p)
        self.assertIn("This stays the owner's to do", update["text"])
        self.assertNotIn("ready", update)

    def test_activation_is_only_recorded(self):
        (entry,) = self.plan(linear_row(labels=["activation-gated", "repo:app"]))["founder_questions"]
        self.assertEqual(entry["kind"], "activation")
        for decision, choice, kind in (("other", "note1", "choose"), ("go", "go1", "choose"), ("later", "later", "decline")):
            p = self.plan(linear_row(labels=["activation-gated", "repo:app"]), requests=[question(f"linear/{tl.uid(41)}", decision, choice, kind)])
            (update,) = self.ours(p)
            self.assertEqual((update["state"], "ready" in update, self.filed(p)), ("", False, []), choice)
            self.assertIn("nothing is switched by the system", update["text"])
            self.assertIn("question.activation", [r["rule"] for r in p["lead_results"]])

    def test_a_go_that_waits_for_a_place_is_served_again(self):
        with mock.patch.object(planner._Planner, "unstarted_mirrors", return_value=3):
            p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        self.assertEqual((self.filed(p), self.ours(p)), ([], []))
        self.assertNotIn("a" * 32, [r["request_id"] for r in p["lead_results"]], "not answered: the broker serves it again")

    def test_a_go_on_an_issue_no_ghost_takes_says_why_and_records_the_choice(self):
        p = self.plan(linear_row(labels=["needs-founder"]), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        self.assertEqual(self.filed(p), [])
        self.assertTrue(any(u["key"].startswith("refused/repo-missing/") for u in p["linear_updates"]))
        (update,) = self.ours(p)
        self.assertNotIn("ready", update)
        self.assertIn("question.go-refused", [r["rule"] for r in p["lead_results"]])

    def test_not_now_decline_and_other(self):
        for decision, choice, kind, state in (("later", "later", "decline", "group:backlog"), ("decline", "decline", "decline", "group:cancelled"),
                                              ("other", "other", "alternative", ""), ("other", "note1", "choose", "")):
            p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", decision, choice, kind, body="Nick chose: Other.\nAsk Sam.")])
            (update,) = self.ours(p)
            self.assertEqual((update["state"], "ready" in update, update["text"]), (state, False, "Nick chose: Other.\nAsk Sam."), choice)
            self.assertEqual(self.filed(p), [], choice)
            self.assertIn(f"question.{decision}", [r["rule"] for r in p["lead_results"]], choice)

    def test_what_the_lead_says_is_checked_against_the_signed_answer(self):
        p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", "go", "decline", "decline")])
        self.assertEqual((self.ours(p), self.filed(p)), ([], []))
        self.assertIn("question.mismatch", [r["rule"] for r in p["lead_results"]])

    def test_an_owner_only_issue_is_never_handed_to_a_ghost(self):
        p = self.plan(linear_row(name="Raise the price to $12"), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        self.assertEqual(self.filed(p), [])
        (update,) = self.ours(p)
        self.assertIn("This stays the owner's to do", update["text"])
        self.assertNotIn("ready", update)

    def test_an_issue_that_moved_on_gets_the_words_alone(self):
        p = self.plan(linear_row(42, labels=["bug"]), requests=[question(f"linear/{tl.uid(41)}", "go", "go1", "choose")])
        (update,) = self.ours(p)
        self.assertEqual((update["item"], update["state"], "ready" in update), (tl.uid(41), "", False))
        self.assertIn("question.noted", [r["rule"] for r in p["lead_results"]])

    def test_each_answer_once(self):
        p = self.plan(linear_row(), requests=[question(f"linear/{tl.uid(41)}", "later", "later", "decline"),
                                              question(f"linear/{tl.uid(41)}", "later", "later", "decline", request_id="b" * 32)])
        self.assertEqual(len(self.ours(p)), 1)
        self.assertIn("question.duplicate", [r["rule"] for r in p["lead_results"]])


def vector_decided(key: str, decision: str, repo="", body="VECTOR decided: The US. A ghost starts the US launch work.\nWhy: The US list is ready.",
                   request_id="c" * 32) -> dict:
    """VECTOR's own decision on an item that waits on a founder (docs/lead.md, "Who decides"), as the lead sends it."""
    return {"request_id": request_id, "business": "acme", "kind": "question", "repo": repo, "title": "VECTOR decided ENG-41", "body": body,
            "paths": [], "size": 1, "source": {"intake_id": "e" * 32, "provenance": "lead_question", "quote": "ENG-41: The US"},
            "agreement": "agreed", "decided_at": "2026-12-10T20:00:00Z", "target": "question", "key": key, "decision": decision, "by": "lead"}


class VectorDecides(tl.Base):
    """The owner, 2026-12-10: "if it actually needs me, I really need it to actually need me." An item that waits
    on a founder but names no money, secret, legal terms or outward send is VECTOR's to decide, never a card in
    Needs you; the founders' alone stay theirs (docs/lead.md, "Who decides")."""

    def plan(self, *rows, requests=()):
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), tickets={"linear": linear_doc(*rows)},
                                  lead={"requests": list(requests), "policy": tg.pol(), "autostart": True})

    def ours(self, p):
        return [u for u in p["linear_updates"] if u["key"].startswith("decided/")]

    def test_who_decides(self):
        self.assertEqual(founderq.who_decides("decision", "", False, ""), founderq.LEAD, "product, design, engineering: VECTOR's")
        self.assertEqual(founderq.who_decides("decision", ""), founderq.FOUNDERS, "its text not read: unsure, so the founders'")
        for reserved in ("money", "arming", "legal", "secret", "send_as_person"):
            self.assertEqual(founderq.who_decides("decision", "", False, reserved), founderq.FOUNDERS, reserved)
            self.assertEqual(founderq.who_decides("decision", "", False, reserved, reserved), founderq.FOUNDERS, f"{reserved} in its title")
            # Q-148 (2026-12-15): only in its text, VECTOR's, whose own reading decides (lead/asking.py `decide`).
            self.assertEqual(founderq.who_decides("decision", "", False, reserved, ""), founderq.LEAD, f"{reserved} in its text only")
        for kind, owner, reask in (("decision", "money", False), ("decision", "secret", False), ("decision", "legal", False),
                                   ("decision", "send_as_person", False), ("money", "money", False), ("activation", "", False),
                                   ("decision", "", True)):
            self.assertEqual(founderq.who_decides(kind, owner, reask), founderq.FOUNDERS, (kind, owner, reask))
        self.assertEqual([founderq.lead_decision(i) for i in ("go1", "note2", "later", "decline", "own1", "other", "nope")],
                         ["go", "other", "later", "decline", "", "", ""], "VECTOR never acts as the owner, nor in its own words")
        # The reserved words of a title (the store's categories), with paying for something and tax now among them.
        for title, category in (("Should we pay for a confidential-GPU tier", "money"), ("Sell in the US only, with Stripe Tax", "legal"),
                                ("Raise GPU pricing to 1.5x cost", "money"), ("Rotate the leaked API key", "secret"),
                                ("Build the Take the wheel screens", ""), ("Let factions share a lab wallet and roles", ""),
                                ("Publish what stays free in bromigOS", "")):
            self.assertEqual(founderq.owner_category(title), category, title)

    # 2026-12-14: VECTOR decided all six on 2026-12-11; every one is the founders'.
    RESERVED_TITLES = (
        ("Pay lenders only from real job revenue, and show their power cost", "money"),          # lender payouts
        ("Let customers pause a lab for its storage cost", "money"),                             # storage-cost pauses
        ("Start a creator programme at 10-15% recurring, plus referrals", "money"),              # creator percentages
        ("Let factions share a lab wallet and pay faction-lab owners", "money"),                 # revenue share
        ("Set the recording-consent rule for VECTOR in calls, and publish it", "legal"),        # recording consent
        ("Set the launch policy for faces and voices", "legal"),                                 # faces and voices
    )

    def test_the_six_reserved_titles_are_the_founders(self):
        for title, kind in self.RESERVED_TITLES:
            with self.subTest(title=title):
                self.assertEqual(founderq.reserved_kind(title), kind)
                row = linear_row(name=title, description="A decision the team needs.")
                (entry,) = self.plan(row)["founder_questions"]
                self.assertEqual((entry["decides"], entry["reserved"]), (founderq.FOUNDERS, kind))

    def test_every_reserved_kind_and_its_words_anywhere(self):
        for words, kind in (("Arm the live trading account", "arming"), ("Flip the kill switch back on", "arming"),
                            ("Store the vendor's API key", "secret"), ("Use the owner's sign-in for the console", "secret"),
                            ("Email all customers about the change", "send_as_person"), ("Publish the free-forever promise", "send_as_person"),
                            ("Move the funds to the new account", "money"), ("Raise prices by 20%", "money"),
                            ("Accept the vendor's terms", "legal"), ("Clone a user's voice with consent", "legal")):
            self.assertEqual(founderq.reserved_kind(words), kind, words)
        # Words only in the item's text (2026-12-15, Q-148, SD-1: only money, secrets, sign-ins, legal and his-login steps reach
        # Needs you): the tick lists it for VECTOR, with the kind it found, and the lead's own reading decides. A reading that
        # names the fee makes it the founders' after all, asked in Needs you; one that names none is VECTOR's.
        built_from = self.plan(linear_row(name="Pick the launch order", description="Launching the EU first means paying the VAT filing fee."))
        (entry,) = built_from["founder_questions"]
        self.assertEqual((entry["decides"], entry["reserved"]), (founderq.LEAD, "money"))
        built = feed.build(self.cfg, self.gh, built_from, [], NOW)
        fee = json.dumps({"question": "Should we launch in the EU first and pay the VAT filing fee?", "why": "It waits on the launch order.",
                          "options": [{"label": "The EU first", "effect": "a ghost starts the EU launch work", "means": "go"},
                                      {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"}],
                          "multi": False, "pick_why": "The EU list is ready."})
        left: list = []
        (asked,) = lead_asks(built, NOW.timestamp(), left, fee)
        self.assertEqual((asked["type"], left), ("request.opened", []), "its reading names the fee: the founders', never VECTOR's")
        plain = fee.replace(" and pay the VAT filing fee", "")
        self.assertEqual(lead_asks(built, NOW.timestamp(), left, plain), [], "a reading that names none: no card")
        self.assertEqual([r["by"] for r in left], ["lead"], "VECTOR decides it")
        # Named in its title: the founders' as before.
        (entry,) = self.plan(linear_row(name="Pay the VAT filing fee for the EU launch", description="A decision."))["founder_questions"]
        self.assertEqual((entry["decides"], entry["reserved"]), (founderq.FOUNDERS, "money"))
        for title in ("Run a nightly review that proposes improvements, and changes nothing", "Run the real lock-screen parser checks in CI",
                      "Pick the launch markets"):
            self.assertEqual(founderq.reserved_kind(title), "", title)

    def test_vectors_decision_on_a_reserved_item_is_never_acted_on(self):
        for title, _kind in self.RESERVED_TITLES:
            p = self.plan(linear_row(name=title), requests=[vector_decided(f"linear/{tl.uid(41)}", "go", repo="app")])
            self.assertEqual((self.filed(p), self.ours(p)), ([], []), title)
            self.assertIn("question.vector-founders", [r["rule"] for r in p["lead_results"]])

    def test_a_plain_decision_is_vectors_and_never_asked(self):
        p = self.plan(linear_row(), linear_row(43, name="Raise the price to $12"), linear_row(44, labels=["money-alert", "repo:app"]),
                      linear_row(45, labels=["needs-founder", "reask", "repo:app"]), linear_row(46, labels=["activation-gated", "repo:app"]))
        self.assertEqual({e["ref"]: e["decides"] for e in p["founder_questions"]},
                         {"ENG-41": "lead", "ENG-43": "founders", "ENG-44": "founders", "ENG-45": "founders", "ENG-46": "founders"})
        self.assertEqual(p["founder_questions_line"], "Founder questions: 4 asked, waiting not read, 0 answered; 1 for VECTOR to decide.")
        built = feed.build(self.cfg, self.gh, p, [], NOW)
        self.assertEqual([e["decides"] for e in built["for_questions"]], ["lead", "founders", "founders", "founders", "founders"], "mirrored to the lead")
        # The lead's pass: VECTOR decides ENG-41 by its own recommendation and asks the founders only the other four.
        reading = json.dumps({"question": "Which markets should we launch in first?", "why": "It waits on the launch order.",
                              "options": [{"label": "The US", "effect": "a ghost starts the US launch work", "means": "go"},
                                          {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"}],
                              "multi": False, "pick_why": "The US list is ready."})
        left: list = []
        events = lead_asks({**built, "for_questions": built["for_questions"][:1]}, NOW.timestamp(), left, reading)
        self.assertEqual(events, [], "no card in Needs you")
        (decided,) = left
        self.assertEqual((decided["by"], decided["decision"], decided["repo"], decided["key"]), ("lead", "go", "app", f"linear/{tl.uid(41)}"))
        self.assertTrue(decided["body"].startswith("VECTOR decided: The US. a ghost starts the US launch work\nWhy: The US list is ready."))
        self.assertIn("put the reask label on this item", decided["body"])
        self.assertEqual(policies.parse_request(decided)["by"], "lead", "the tick takes it")
        # With no model reading, VECTOR decides nothing and asks nothing: it reads the item again on the next pass.
        left.clear()
        self.assertEqual((lead_asks({**built, "for_questions": built["for_questions"][:1]}, NOW.timestamp(), left), left), ([], []))
        # The founders' alone are still asked.
        self.assertEqual(len(lead_asks({**built, "for_questions": built["for_questions"][1:]}, NOW.timestamp())), 4)

    def test_vectors_go_takes_the_issue_as_a_founders_would(self):
        p = self.plan(linear_row(), requests=[vector_decided(f"linear/{tl.uid(41)}", "go", repo="app")])
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["how"], action["by"]), ("app", "founder", "VECTOR"))
        (update,) = self.ours(p)
        self.assertEqual((update["ready"], update["repo"], update["drop"]), ("ghost-ready", "app", ["needs-founder"]))
        self.assertTrue(update["text"].startswith("VECTOR decided: The US."))
        self.assertIn({"request_id": "c" * 32, "outcome": "never", "rule": "question.vector-go", "repo": "", "issue": 0}, p["lead_results"])
        self.assertEqual(p["founder_questions_line"], "Founder questions: 0 asked, waiting not read, 0 answered; 1 for VECTOR to decide; 1 decided by VECTOR.")

    def test_vectors_not_now_and_drop(self):
        for decision, state in (("later", "group:backlog"), ("decline", "group:cancelled"), ("other", "")):
            p = self.plan(linear_row(), requests=[vector_decided(f"linear/{tl.uid(41)}", decision)])
            (update,) = self.ours(p)
            self.assertEqual((update["state"], "ready" in update, self.filed(p)), (state, False, []), decision)
            self.assertIn(f"question.vector-{decision}", [r["rule"] for r in p["lead_results"]])
            self.assertIn(f"VECTOR's decisions on Linear's items that waited on a founder: 1 {decision}.", p["groom_report"])

    def test_never_on_the_founders_alone_whatever_the_lead_says(self):
        for row in (linear_row(name="Raise the price to $12"), linear_row(labels=["money-alert", "needs-founder", "repo:app"]),
                    linear_row(labels=["needs-founder", "reask", "repo:app"]), linear_row(labels=["activation-gated", "repo:app"])):
            p = self.plan(row, requests=[vector_decided(f"linear/{tl.uid(41)}", "go", repo="app")])
            self.assertEqual((self.filed(p), self.ours(p)), ([], []), row["labels"])
            self.assertIn("question.vector-founders", [r["rule"] for r in p["lead_results"]])
            self.assertTrue(any("is the founders' to decide" in w for w in p["warnings"]))
        p = self.plan(linear_row(42, labels=["bug"]), requests=[vector_decided(f"linear/{tl.uid(41)}", "go", repo="app")])
        self.assertEqual((self.filed(p), self.ours(p)), ([], []), "no longer waiting: nothing")
        self.assertIn("question.vector-gone", [r["rule"] for r in p["lead_results"]])

    def test_each_decision_once(self):
        p = self.plan(linear_row(), requests=[vector_decided(f"linear/{tl.uid(41)}", "later"), vector_decided(f"linear/{tl.uid(41)}", "later", request_id="b" * 32)])
        self.assertEqual(len(self.ours(p)), 1)
        self.assertIn("question.vector-duplicate", [r["rule"] for r in p["lead_results"]])

    def test_a_decision_needs_its_shape(self):
        good = vector_decided(f"linear/{tl.uid(41)}", "go")
        for bad in (dict(good, by="owner"), dict(good, decision="asked2"), {**good, "resolution": {}}, dict(good, paths=["x"])):
            with self.assertRaises(policies.RequestError):
                policies.parse_request(bad)


class Plane(tp.Base):
    def plan(self, *rows, requests=()):
        policy = tg.pol()
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=tg.document(*rows), ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def ours(self, p):
        return [u for u in p["plane_updates"] if u["key"].startswith("question/")]

    def test_a_needs_owner_item_is_listed_once_its_text_is_read(self):
        (entry,) = self.plan(plane_row())["founder_questions"]
        self.assertEqual((entry["key"], entry["ref"], entry["repo"], entry["tracker"]), (f"plane/{tp.uid(31)}", "ACME-31", "app", "plane"))
        self.assertIn("The US list is ready", entry["text"])
        self.assertEqual(self.plan(plane_row(description_html=None))["founder_questions"], [], "its text not read yet: next tick")
        self.assertEqual(self.plan(plane_row(system=True))["founder_questions"], [], "the system's proposal has its own card")

    def test_go_takes_it_and_clears_the_owners_lane(self):
        p = self.plan(plane_row(), requests=[question(f"plane/{tp.uid(31)}", "go", "go1", "choose")])
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["how"]), ("app", "founder"))
        (update,) = self.ours(p)
        self.assertEqual((update["ready"], update["lane"], update["repo"]), ("ghost-ready", "none", "app"))

    def test_vectors_go_takes_it_and_clears_the_owners_lane(self):
        (entry,) = self.plan(plane_row())["founder_questions"]
        self.assertEqual(entry["decides"], "lead", "a needs-owner item that names no money, secret, legal terms or send: VECTOR's")
        p = self.plan(plane_row(), requests=[vector_decided(f"plane/{tp.uid(31)}", "go")])
        (action,) = self.filed(p)
        self.assertEqual((action["repo"], action["how"]), ("app", "founder"))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("decided/")]
        self.assertEqual((update["ready"], update["lane"], update["repo"]), ("ghost-ready", "none", "app"))

    def test_an_answer_no_ghost_acts_on_gets_an_owner_and_a_next_step_at_once(self):
        """The owner's answers of 15 December: his words went on 17 items and nothing else happened."""
        for decision, choice, kind, name in (("other", "note1", "choose", None), ("other", "own1", "owner_does_it", None), ("other", "other", "alternative", None),
                                             ("go", "go1", "choose", "Raise the price to $12")):
            row = plane_row(**({"name": name} if name else {}))
            p = self.plan(row, requests=[question(f"plane/{tp.uid(31)}", decision, choice, kind, body="Nick chose: US only for now.")])
            (update,) = self.ours(p)
            self.assertEqual((update["lane"], update["state"], self.filed(p)), ("for:coordinator", "", []), choice)
            self.assertTrue(update["text"].startswith("Nick chose: US only for now."), "his words first, as given")
            self.assertIn("exactly as given and no wider", update["text"])

    def carried(self, p):
        return [u for u in p["plane_updates"] if u["key"].startswith("carried/")]

    def test_an_answer_left_on_his_lane_is_carried_on_by_the_next_tick(self):
        answer = {"at": fx.ago(hours=31), "id": "c1", "followed": False}
        p = self.plan(plane_row(founder_answer=answer))
        (update,) = self.carried(p)
        self.assertEqual((update["item"], update["lane"], update["state"]), (tp.uid(31), "for:coordinator", ""))
        self.assertIn(f"answered this on {answer['at'][:10]}", update["text"])
        self.assertEqual([(a["ref"], a["at"], a["lane"]) for a in p["owner_answers"]], [("ACME-31", answer["at"], "needs-owner")])
        self.assertEqual(len(self.carried(self.plan(plane_row(founder_answer=dict(answer, followed=True))))), 1, "written on since, and still on his lane")
        p = self.plan(plane_row(founder_answer=answer, labels=["for:coordinator"]))
        self.assertEqual((self.carried(p), len(p["owner_answers"])), ([], 1), "moved already; still listed while nothing is written on it")
        p = self.plan(plane_row(founder_answer=dict(answer, followed=True), labels=["for:coordinator"]))
        self.assertEqual((self.carried(p), p["owner_answers"]), ([], []))
        self.assertEqual(self.plan(plane_row())["owner_answers"], [], "not answered")
        p = self.plan(plane_row(founder_answer=answer), requests=[question(f"plane/{tp.uid(31)}", "later", "later", "decline")])
        self.assertEqual((self.carried(p), len(self.ours(p))), ([], 1), "his newer answer is being decided now")

    def test_not_now_goes_back_to_the_backlog_out_of_the_owners_lane(self):
        p = self.plan(plane_row(), requests=[question(f"plane/{tp.uid(31)}", "later", "later", "decline")])
        (update,) = self.ours(p)
        self.assertEqual((update["state"], update["lane"]), ("group:backlog", "none"))
        self.assertEqual(self.filed(p), [])


class Steps(unittest.TestCase):
    def test_a_founders_go_goes_in_a_batch_of_its_own(self):
        go = {"project": tl.TEAM, "item": tl.uid(41), "key": "question/" + "f" * 16, "text": "Nick chose: go.", "links": [], "state": "",
              "ready": "ghost-ready", "repo": "app"}
        self.assertEqual(tickets_tick._updates([go]), [go], "kept: the broker takes it")

    def test_a_question_asked_again_goes_in_a_batch_of_its_own(self):
        asked = {"project": tl.TEAM, "item": tl.uid(41), "key": "asked/" + "f" * 16, "text": "Question for the founders (Q-41): x?", "links": [],
                 "state": "", "replace": "asked"}
        self.assertEqual(tickets_tick._updates([asked]), [asked], "kept: the broker takes it")


if __name__ == "__main__":
    unittest.main()
