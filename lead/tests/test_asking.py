"""The lead asks the founders about a tracker item that waits on them
(lead/asking.py; docs/lead.md, "Questions for the founders"):
items from the feed's `for_questions`, one question each in the session
store (opened, revised when the item's words change, never duplicated), the
recommended choice first and "Other" always last, an owner's item with no
choice a ghost acts on, the fixed words when no reading can be had; and a
founder's answer handed to the broker as a `question` request in the shape
the tick takes. Stand-ins as in test_lead.py and test_resolutions.py."""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import asking  # noqa: E402
import figures  # noqa: E402
import lead  # noqa: E402
import test_lead as T  # noqa: E402
from test_resolutions import Answers, answer  # noqa: E402
from agentlib import founderq, policy, sessionids  # noqa: E402

ITEM = "77777777-7777-4777-8777-000000000041"
KEY = f"linear/{ITEM}"


def entry(**changes) -> dict:
    base = {"key": KEY, "tracker": "linear", "item": ITEM, "project": "ENG", "ref": "ENG-41", "url": "https://linear.app/acme/issue/ENG-41",
            "title": "Pick the launch markets", "text": "Which markets first? The US list is ready; the EU list needs a second look.", "truncated": False,
            "labels": ["needs-founder", "repo:app"], "state": "Todo", "repo": "app", "owner_only": "", "ready_label": "ghost-ready",
            "updated_at": "2027-01-14T08:00:00Z", "kind": "decision", "repos": []}
    base.update(changes)
    return base


def written(**changes) -> str:
    base = {"question": "Which markets should we launch in first?", "why": "ENG-41 waits on a founder's decision about the launch order.",
            "options": [{"label": "The US", "effect": "a ghost starts the US launch work", "means": "go"},
                        {"label": "The EU", "effect": "a ghost starts the EU launch work, after a second look", "means": "go"},
                        {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"}],
            "multi": True, "pick_why": "The US list is ready today."}
    base.update(changes)
    return json.dumps(base)


def lead_utc_seconds(text: str) -> float:
    import calendar
    import time
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))


def store_max_request_seconds() -> int:
    """The store's own limit, read from its source (sessions.py needs psycopg to import)."""
    import re
    with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions", "sessions.py"), encoding="utf-8") as handle:
        found = re.search(r"^MAX_REQUEST_SECONDS = (\d+) \* 86400$", handle.read(), re.M)
    return int(found.group(1)) * 86400


def store_reserved() -> tuple:
    """The store's reserved categories, read from its source (sessions.py RESERVED)."""
    import ast
    import re
    with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions", "sessions.py"), encoding="utf-8") as handle:
        found = re.search(r"^RESERVED = (\(.*\))$", handle.read(), re.M)
    return ast.literal_eval(found.group(1))


class Receipts:
    """The store's answer to an append, as the outbox's opener returns it."""

    def __init__(self, receipts):
        self.status, self.body = 200, json.dumps({"schema": 1, "receipts": receipts}).encode()

    def read(self, _limit=None):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Store(T.Base):
    def setUp(self):
        self.for_questions = [entry()]
        super().setUp()
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("writer-token-" + "w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url="http://127.0.0.1:9",
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.local = lambda body: (200, written(pick_why="the lab's words"))
        self.frontier = lambda model, body: (200, written())
        self.lead = self.make()

    question_words = None
    admin_answer = None
    questions_whole = False

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/admin/read" and method == "POST":
            self.admin_asked = json.loads(body)
            if self.admin_answer is None:
                return 404, b'{"error":"not found"}', "application/json"
            return 200, json.dumps(self.admin_answer).encode(), "application/json"
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_questions": self.for_questions, "questions_whole": self.questions_whole,
                    **({"question_words": self.question_words} if self.question_words is not None else {})}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def events(self):
        try:
            with open(self.settings.outbox_path, encoding="ascii") as handle:
                return [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []


class Questions(Store):
    def test_what_the_lead_would_not_do_is_asked_once_in_fixed_words(self):
        """A person asked for it, so they decide: no model, no standing decision, and no answer is no reason to ask again."""
        self.local = self.frontier = lambda *_a: self.fail("no model reads it")
        self.for_questions = [entry(asked_back="It repeats the parser work.", decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        payload = self.events()[0]["payload"]
        self.assertEqual((payload["question"], payload["why"]),
                         ('You asked for "Pick the launch markets". Do it anyway?', "VECTOR would leave it: It repeats the parser work."))
        self.assertEqual([(o["id"], o["label"]) for o in payload["options"]], [("decline", "Leave it"), ("go1", "Do it anyway"), ("other", "Other")])
        self.for_questions = [entry(asked_back="Another reason.", title="Pick the markets", decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 0)
        now = self.lead.asking.clock()
        self.lead.asking.clock = lambda: now + 30 * 86400
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual(len(self.events()), 1)

    def test_one_question_per_item_as_claude_code_asks(self):
        self.assertEqual(self.lead.asking.pass_once(), 1)
        (event,) = self.events()
        payload = event["payload"]
        self.assertEqual((event["type"], event["actor"]["kind"], event["session"]["anchor"], event["source"]["key"]),
                         ("request.opened", "lead", founderq.anchor("example-co", "linear", ITEM), founderq.source_key("example-co", "linear", ITEM)))
        self.assertEqual([(o["id"], o["kind"]) for o in payload["options"]],
                         [("go1", "choose"), ("go2", "choose"), ("later", "decline"), ("other", "alternative")], "the recommended first, Other last")
        self.assertEqual((payload["recommendation"], payload["multi"], payload["continue"], payload["eligible"], payload["category"]),
                         ("go1", True, False, {"roles": ["owner"], "subs": []}, "direction"))
        self.assertEqual(payload["ticket"], {"tracker": "linear", "item": ITEM, "ref": "ENG-41", "title": "Pick the launch markets",
                                             "url": "https://linear.app/acme/issue/ENG-41"})
        self.assertEqual(payload["pick_why"], "The US list is ready today.", "the frontier's words when both can be read")
        self.assertIn("BEGIN ITEM", json.dumps(self.frontier_calls()[0]), "the item's words travel as data in a marked block")
        self.assertEqual(self.lead.asking.pass_once(), 0, "asked once")
        self.assertEqual(self.make().asking.pass_once(), 0, "a restart remembers it from the log")

    def test_the_expiry_is_one_the_store_takes(self):
        # The store refuses an expiry more than 7 days ahead (sessions.py MAX_REQUEST_SECONDS, request_expiry_not_valid):
        # the lead's 14 days had every NORTHWIND question refused on 2026-12-09.
        self.lead.asking.pass_once()
        (event,) = self.events()
        ahead = lead_utc_seconds(event["payload"]["expires_at"]) - 1800000000.0
        self.assertGreater(ahead, 0)
        self.assertLessEqual(ahead, store_max_request_seconds() + 60, "within the store's limit")

    def test_a_question_the_store_refuses_is_asked_again(self):
        self.assertEqual(self.lead.asking.pass_once(), 1)
        (event,) = self.events()
        self.assertEqual(self.lead.asking.pass_once(), 0)
        refused = [event]
        self.lead.sessions.opener = lambda request, timeout: Receipts([{"status": "refused", "reason": "request_expiry_not_valid"}])
        os.remove(self.settings.outbox_path)
        self.lead.sessions.record(refused)
        self.assertEqual(self.lead.sessions.flush(), "sent")
        self.assertNotIn(KEY, self.lead.asking._asked, "not asked after all")
        self.assertEqual([e["reason"] for e in self.log_entries() if e["event"] == "question_refused"], ["request_expiry_not_valid"])
        self.assertEqual(self.lead.asking.pass_once(), 0, "not on every pass")
        self.assertEqual(self.make().asking.pass_once(), 1, "a restart asks it again")
        self.lead.asking.clock = lambda: 1800000000.0 + asking.REFUSED_AGAIN_SECONDS
        self.assertEqual(self.lead.asking.pass_once(), 1, "and so does a pass an hour on")

    def test_a_refused_revision_goes_back_to_what_the_store_holds(self):
        self.lead.asking.pass_once()
        held = dict(self.lead.asking._asked[KEY])
        self.for_questions = [entry(text="Which markets first? Both lists are ready now.")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        revised = self.events()[-1]
        self.lead.asking.refused(revised, "request_not_yours")
        self.assertEqual(self.lead.asking._asked[KEY], held)
        self.assertEqual(self.make().asking._asked[KEY]["request_id"], held["request_id"], "the log says the same after a restart")

    def test_question_lines_from_before_the_store_took_them_are_not_counted(self):
        with open(self.settings.log_path, "a", encoding="ascii") as handle:
            handle.write(json.dumps({"event": "question", "time": "2027-01-15T07:00:00Z", "key": KEY, "fingerprint": "x", "generation": 1,
                                     "request_id": "req_" + "1" * 26, "revisions": 0, "how": "open", "repos": {}}) + "\n")
        self.assertEqual(self.make().asking.pass_once(), 1, "the store refused every one of them (14 days): asked now")

    def test_an_open_question_goes_on_its_tracker_item(self):
        open_ = {"request_id": "req_" + "1" * 26, "short_id": "Q-12", "question": "Which markets should we launch in first?", "category": "direction",
                 "options": [{"id": "go1", "label": "The US"}, {"id": "later", "label": "Not now"}, {"id": "other", "label": "Other"}],
                 "recommendation": "go1", "multi": False, "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41", "title": "Pick the launch markets"}}
        page = {"questions": [open_, dict(open_, ticket=None)]}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.assertEqual(self.lead.asking.post_open(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["decision"], sent["key"], sent["repo"]), ("question", "asked", KEY, ""))
        self.assertEqual(sent["body"], "Question for the founders (Q-12): Which markets should we launch in first?\n- The US (VECTOR recommends)\n"
                                       "- Not now\n- Other\nAnswer it in BRODEC: Ghosts, Needs you, card Q-12. Only a founder's answer there counts; "
                                       "a reply here is not read.\nNo ghost starts this item until a founder answers.")
        self.assertEqual(policy.parse_request(sent)["decision"], "asked", "the tick takes it")
        self.assertEqual(self.lead.asking.post_open(), 0, "posted once")
        again = self.make()
        again.asking.h["store"] = self.lead.asking.h["store"]
        self.assertEqual(again.asking.post_open(), 0, "a restart remembers it from the log")
        open_["question"] = "Which two markets should we launch in first?"
        self.assertEqual(self.lead.asking.post_open(), 1, "again when its words change")
        self.assertEqual([(e["key"], e["short_id"]) for e in self.log_entries() if e["event"] == "question_posted"], [(KEY, "Q-12")] * 2)

    def test_every_open_question_is_posted_in_one_pass(self):
        # NORTHWIND, 2026-12-09: 20 open (Q-9 to Q-28), 10 posted a pass. No count of our own: the trackers' limits pace the writes.
        def question(n: int) -> dict:
            item = f"77777777-7777-4777-8777-{n:012d}"
            return {"request_id": f"req_{n:026d}", "short_id": f"Q-{n}", "question": f"Question {n}?", "category": "direction",
                    "options": [{"id": "go1", "label": "Go"}, {"id": "other", "label": "Other"}], "recommendation": "go1", "multi": False,
                    "ticket": {"tracker": "linear", "item": item, "ref": f"NOL-{n}", "title": f"Item {n}"}}
        page = {"questions": [question(n) for n in range(1, 61)]}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.assertEqual(self.lead.asking.post_open(), 60)
        self.assertEqual(len({sent["key"] for sent in self.taken}), 60)
        self.assertEqual(self.lead.asking.post_open(), 0, "each once")
        clock = self.lead.asking.clock
        self.lead.asking.clock = lambda: clock() + asking.POST_AGAIN_SECONDS
        self.assertEqual(self.lead.asking.post_open(), 60, "a day on, the same words again: the tracker keeps them once")
        self.assertEqual({sent["body"] for sent in self.taken[60:]}, {sent["body"] for sent in self.taken[:60]})

    def test_two_open_questions_on_one_item_share_its_comment_and_go_out_once(self):
        """2026-12-15: three items had two open questions each. An item keeps
        one comment, so each question's words looked changed after the other's
        went, and all six were posted again on every pass: 141 times in 12
        hours, each hiding the other question."""
        def question(n: int, words: str) -> dict:
            return {"request_id": "req_" + str(n) * 26, "short_id": f"Q-{n}", "question": words, "options": [],
                    "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41", "title": "Pick the launch markets"}}
        page = {"questions": [question(1, "Which markets first?"), question(2, "Who owns the launch?")]}
        self.lead.asking.h["store"] = lambda method, path: (200, page)
        self.assertEqual(self.lead.asking.post_open(), 1)
        self.assertEqual(self.lead.asking.post_open(), 0, "nothing changed: nothing goes out")
        again = self.make()
        again.asking.h["store"] = self.lead.asking.h["store"]
        self.assertEqual(again.asking.post_open(), 0, "nor after a restart")
        (sent,) = self.taken
        self.assertTrue(sent["body"].startswith("Question for the founders (Q-1): Which markets first?"), "how the broker finds its comment")
        self.assertIn("Question for the founders (Q-2): Who owns the launch?", sent["body"])
        page["questions"].pop(0)
        self.assertEqual(self.lead.asking.post_open(), 1, "one was answered: the comment says what is still open")
        self.assertNotIn("Q-1)", self.taken[-1]["body"])
        self.assertEqual(self.lead.asking.post_open(), 0)

    def test_questions_that_do_not_fit_one_comment_are_counted_never_cut_off(self):
        self.assertEqual(asking.shared_text(["One?", "Two?"]), "One?\nTwo?")
        text = asking.shared_text(["a" * 1600, "b" * 1300, "c" * 200, "d" * 9])
        self.assertTrue(text.endswith("b\n\n2 more open on this item: see Needs you."))
        self.assertNotIn("c", text.split("\n\n")[0])
        text = asking.shared_text(["a" * 3000, "Two?"])
        self.assertTrue(len(text) == 3000 and text.endswith("a\n\n1 more open on this item: see Needs you."))

    def test_a_broker_that_does_not_answer_ends_the_posts(self):
        page = {"questions": [{"request_id": "req_" + "1" * 26, "short_id": "Q-12", "question": "Which markets?", "options": [],
                               "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41"}}]}
        self.lead.asking.h["store"] = lambda method, path: (200, page)
        self.lead.asking.post = lambda key, question, text, reask=False, retitle=None: "unreachable"
        self.assertEqual(self.lead.asking.post_open(), 0)
        self.assertEqual(self.lead.asking._posted, {}, "sent again by the next pass")

    def test_a_refused_question_is_never_posted(self):
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": []})
        self.lead.asking.pass_once()
        self.assertEqual(self.taken, [])

    def test_an_owners_question_has_no_choice_of_kind_choose(self):
        # ticket 7, 2026-12-09: refused `reserved_refuses_choose` for a note choice in a money question.
        options, _multi, _repos = asking.options_of(json.loads(written(options=[
            {"label": "Fund it", "effect": "a ghost starts it", "means": "go"}, {"label": "Write it down", "effect": "noted", "means": "note"},
            {"label": "Not now", "effect": "back", "means": "later"}])), "money")
        self.assertNotIn("choose", [o["kind"] for o in options])

    def test_changed_words_revise_the_same_request(self):
        self.lead.asking.pass_once()
        self.for_questions = [entry(text="Which markets first? Both lists are ready now.")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        opened, revised = self.events()
        tenant = sessionids.tenant_id("example-co")
        request_id = sessionids.request_id(tenant, sessionids.session_id(tenant, opened["session"]["anchor"]), f"lead|{opened['source']['key']}")
        self.assertEqual((revised["type"], revised["payload"]["request_id"], revised["session"]), ("request.revised", request_id, opened["session"]))
        self.assertNotEqual(revised["source"]["key"], opened["source"]["key"])
        self.assertNotIn("category", revised["payload"])

    def test_after_an_answer_only_new_words_ask_again(self):
        self.lead.asking.pass_once()
        self.lead.asking._asked[KEY]["answered"] = True
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.for_questions = [entry(title="Pick the launch markets, now with Canada")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["source"]["key"], founderq.source_key("example-co", "linear", ITEM, 2), "a new request, a new key")

    def test_an_owners_item_has_no_choice_a_ghost_acts_on(self):
        self.for_questions = [entry(title="Raise the price to $12", owner_only="money")]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["category"], "money")
        self.assertNotIn("choose", [o["kind"] for o in payload["options"]], "the store refuses `choose` on a reserved request")
        self.assertEqual(payload["options"][0]["id"], "own1")

    def assert_store_takes(self, category: str, payload: dict) -> None:
        """The store's line (sessions.py `reserved_check`): a request in a reserved category has no option of kind `choose`."""
        if category in store_reserved():
            self.assertNotIn("choose", [o["kind"] for o in payload["options"]], f"the store refuses `choose` in {category} (reserved_refuses_choose)")

    def test_a_revision_of_a_money_question_offers_no_choose_though_its_words_no_longer_name_money(self):
        # ticket 7 (Q-43), 2026-12-09 to 11: opened as money from a title with a dollar figure; the lead's own retitle
        # put "not available yet" in place of the figures, the feed's owner_only went to '', and every revision
        # (no category: the store keeps money) offered a go, refused `reserved_refuses_choose` each hour.
        self.for_questions = [entry(title="MRR $1,200 below COGS $1,875: need a 3rd Studio Max sub", owner_only="money", decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        opened = self.events()[0]
        self.assertEqual(opened["payload"]["category"], "money")
        self.assert_store_takes("money", opened["payload"])
        retitled = entry(title="MRR (not available yet) below COGS (not available yet): need a 3rd Studio Max sub", owner_only="",
                         decides=founderq.LEAD)
        self.assertEqual(founderq.owner_category(retitled["title"]), "", "its words no longer name money")
        self.for_questions = [retitled]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        revised = self.events()[-1]
        self.assertEqual(revised["type"], "request.revised", "revised, never decided by VECTOR: the store holds it as money")
        self.assertNotIn("category", revised["payload"])
        self.assert_store_takes("money", revised["payload"])
        self.assertTrue(all(o["kind"] in ("owner_does_it", "decline", "alternative") for o in revised["payload"]["options"]))
        self.assertEqual(self.lead.asking.pass_once(), 0, "and not revised again on the next pass")
        self.assertEqual(self.make().asking._asked[KEY]["category"], "money", "the log keeps the category across a restart")

    def test_a_revision_after_a_restart_reads_the_category_the_log_did_not_hold(self):
        # A log line written before the lead kept the category: the store's open questions say it, read once.
        self.for_questions = [entry(title="Raise the price to $12", owner_only="money")]
        self.lead.asking.pass_once()
        opened = self.events()[0]
        with open(self.settings.log_path, encoding="ascii") as handle:
            lines = [json.loads(line) for line in handle]
        with open(self.settings.log_path, "w", encoding="ascii") as handle:
            for line in lines:
                line.pop("category", None)
                handle.write(json.dumps(line) + "\n")
        again = self.make()
        self.assertNotIn("category", again.asking._asked[KEY])
        request_id = again.asking._asked[KEY]["request_id"]
        again.asking.h["store"] = lambda method, path: (200, {"questions": [{"request_id": request_id, "category": "money", "short_id": "Q-43"}]})
        self.for_questions = [entry(title="Set the plan's price", owner_only="")]
        self.assertEqual(again.asking.pass_once(), 1)
        revised = self.events()[-1]
        self.assertEqual((revised["type"], revised["payload"]["request_id"]), ("request.revised", request_id))
        self.assertEqual(opened["payload"]["category"], "money")
        self.assert_store_takes("money", revised["payload"])

    def test_money_alert_has_no_choice_that_spends(self):
        self.for_questions = [entry(kind="money", owner_only="money")]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["category"], "money")
        self.assertEqual([(o["id"], o["kind"]) for o in payload["options"]],
                         [("own1", "owner_does_it"), ("later", "decline"), ("decline", "decline"), ("other", "alternative")], "fixed, whatever the model says")
        self.assertIn("spends nothing", payload["options"][0]["effect"])

    def test_activation_is_a_yes_or_no_only_recorded(self):
        calls = len(self.frontier_calls())
        self.for_questions = [entry(kind="activation", title="Turn on the new checkout")]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["question"], "Switch it on? ENG-41: Turn on the new checkout")
        self.assertEqual([o["id"] for o in payload["options"]], ["note1", "note2", "other"], "no go: nothing is switched by the system")
        self.assertEqual(len(self.frontier_calls()), calls, "fixed words, no model")

    def test_no_repository_named_the_question_asks_which(self):
        self.frontier = lambda model, body: (200, written(options=[
            {"label": "In the API", "effect": "a ghost starts it in northwind-api", "means": "go", "repo": "northwind-api"},
            {"label": "On the site", "effect": "a ghost starts it in northwind.com", "means": "go", "repo": "northwind.com"},
            {"label": "Somewhere else", "effect": "a ghost starts it", "means": "go", "repo": "not-ours"}]))
        self.for_questions = [entry(repo="", repos=["northwind-api", "northwind.com", "northwind-admin", "northwind-agent"], labels=["needs-founder"])]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual([o["id"] for o in payload["options"]], ["go1", "go2", "note1", "other"], "a go naming no repository of ours is a note")
        self.assertIn("each go choice says which one", payload["why"])
        self.assertEqual(self.lead.asking._asked[KEY]["repos"], {"go1": "northwind-api", "go2": "northwind.com"})
        self.assertEqual(self.make().asking._asked[KEY]["repos"], {"go1": "northwind-api", "go2": "northwind.com"}, "kept in the log")

    def test_with_few_repositories_the_fixed_words_offer_each(self):
        self.local = lambda body: (200, "no")
        self.frontier = lambda model, body: (200, "no")
        self.for_questions = [entry(repo="", repos=["northwind-api", "northwind.com"])]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual([(o["id"], o["label"]) for o in payload["options"]],
                         [("note1", "Go ahead"), ("later", "Not now"), ("decline", "Drop it"), ("go1", "Go ahead in northwind-api"), ("other", "Other")])

    def test_the_fixed_words_when_no_reading_can_be_had(self):
        self.local = lambda body: (200, "I think the US.")
        self.frontier = lambda model, body: (200, json.dumps({"question": "No question mark", "why": "x", "options": [], "multi": False, "pick_why": ""}))
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertTrue(payload["question"].startswith("ENG-41 waits on you"))
        self.assertEqual([o["id"] for o in payload["options"]], ["go1", "later", "decline", "other"])

    def test_a_reading_is_held_to_its_shape(self):
        ok = lambda answer: asking.parse_question(answer, lead.strict_object, lead.text_ok)  # noqa: E731
        self.assertIsNotNone(ok(written()))
        two_declines = json.loads(written())
        two_declines["options"] = [{"label": "No", "effect": "dropped", "means": "decline"}, {"label": "Never", "effect": "dropped", "means": "decline"}]
        for bad in (written(question="Which markets"), written(options=[]), written(multi="yes"), json.dumps(two_declines),
                    written(options=[{"label": "Go", "effect": "starts", "means": "start"}] * 2)):
            self.assertIsNone(ok(bad), bad)


# A plan named like a person: "Max" is a given name, "Studio Max" a fixture business's top plan.
OWN = {"own_names": ["Studio Max", "Studio Min", "Starter", "Pro", "Business Starter"], "figures": {}}
PRICING = entry(title="Pricing check: $388 MRR against $675 COGS", text="Is a 3rd Studio Max sub worth it at these numbers?",
                created_at="2026-07-14T17:00:00Z",
                comments=[{"at": "2026-12-08T18:00:00Z", "text": "COGS is now above $1,000 a month."},
                          {"at": "2026-11-20T18:00:00Z", "text": "These numbers need a refresh before anyone decides."}])


class OwnNamesAndFigures(Store):
    def setUp(self):
        super().setUp()
        self.for_questions = [PRICING]
        self.frontier = lambda model, body: (200, written(
            question="Add a 3rd Studio Max sub at $388 MRR?", why="The ticket weighs it on MRR.",
            options=[{"label": "a 3rd Studio Max sub", "effect": "a ghost sets up the 3rd sub", "means": "go"},
                     {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"}], multi=False))

    def test_the_business_own_names_go_with_the_question_for_the_store_screen(self):
        self.question_words = OWN
        self.lead.asking.pass_once()
        (event,) = self.events()
        self.assertEqual(event["payload"]["own_names"], OWN["own_names"])
        self.assertEqual(event["payload"]["options"][0]["label"], "a 3rd Studio Max sub")

    def test_no_own_names_none_sent(self):
        self.lead.asking.pass_once()
        self.assertNotIn("own_names", self.events()[0]["payload"])

    def test_a_figure_read_live_says_now_and_was(self):
        # (a): the business reads MRR live; the question says it now, beside the ticket's.
        self.question_words = dict(OWN, figures={"MRR": {"read": "revenue_and_cost", "field": "mrr", "words": [], "unit": "cents"}})
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-09T16:00:00Z",
                             "results": {"revenue_and_cost": {"status": "ok", "data": {"mrr": 61200, "cost": 104300}}}}
        self.lead.asking.pass_once()
        self.assertEqual((self.admin_asked["queries"], self.admin_asked["asked"]["provenance"]), (["revenue_and_cost"], "founder_question"))
        payload = self.events()[0]["payload"]
        self.assertIn("now $612 (was $388 in the ticket)", payload["question"])
        self.assertTrue(payload["checked"].startswith("Figures: MRR now $612 (read live, 9 Dec 2026; "
                                                      "the ticket title said $388, July 2026)"), payload["checked"])
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertIn('"figure": "MRR", "now": "$612"', given, "the model is given the figure as it is now")

    def test_a_figure_the_business_did_not_configure_is_never_stated(self):
        # NORTHWIND, 2026-12-10: the figures line carried July's plan rows and an unlabelled $286.68 (a gap Nick ruled
        # out) from ticket 7's description. Only configured figures (and COGS, not available yet) are stated as figures.
        self.question_words = OWN
        self.for_questions = [dict(PRICING, text="MRR: $388.00. Plan rows: active 2 at $279.00, $109.00. Gap $286.68 in July.")]
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["checked"], "Figures: COGS: not available yet.")
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertNotIn("286.68", json.dumps(json.loads(given[given.index("{"):given.rindex("}") + 1]).get("figures")))

    def test_the_newest_comment_figure_wins_over_the_title(self):
        # (c): a comment says signups are now 210 a week: that, not the title's 140.
        self.question_words = OWN
        self.for_questions = [entry(title="Launch check: 140 signups a week", text="Is it time to open Studio Max to everyone?",
                                    created_at="2026-07-14T17:00:00Z",
                                    comments=[{"at": "2026-12-08T18:00:00Z", "text": "We are at 210 signups a week now."}])]
        self.frontier = lambda model, body: (200, written(question="Open Studio Max to everyone at 140 signups a week?"))
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertNotIn("140", payload["question"])
        self.assertIn("210 signups a week", payload["question"])
        self.assertNotIn("checked", payload, "signups is no configured figure: never stated in the figures line")

    def test_a_cost_of_serving_customers_with_no_source_is_not_available_yet(self):
        # Nick, 2026-12-09: only a figure the business configured as one is called COGS. Here none is: the ticket's
        # COGS (and the comment's newer one) is said not available yet, and words that state it are not used.
        self.question_words = OWN
        self.frontier = lambda model, body: (200, written(question="Add a 3rd Studio Max sub with $388 MRR against above $1,000 COGS?",
                                                          why="Margins at $1,000 COGS decide it."))
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        words = json.dumps({k: payload[k] for k in ("question", "why", "pick_why", "options")})
        self.assertNotIn("COGS", words)
        self.assertNotIn("$1,000", words + payload["checked"])
        self.assertNotIn("$675", words + payload["checked"])
        self.assertIn("COGS: not available yet", payload["checked"])
        self.assertIn(("figures_rule", "cost", "frontier"), [(json.loads(line).get("result"), json.loads(line).get("rule"), json.loads(line).get("reading"))
                                                            for line in self.lines])
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertIn('"figure": "COGS", "now": "not available yet"', given, "the model is told it is not available")

    def test_a_label_is_used_word_for_word_and_two_figures_are_never_put_against_each_other(self):
        label = "AI spend, last 30 days (mostly our own content creation and model R&D, not the cost of serving customers)"
        self.question_words = dict(OWN, figures={
            "MRR": {"read": "revenue_and_cost", "field": "mrr", "words": [], "unit": "cents", "label": "MRR"},
            "AI spend": {"read": "revenue_and_cost", "field": "ai_cost_30d", "words": ["AI cost"], "unit": "cents", "label": label,
                         "never_compare_with": ["MRR"]}})
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-09T16:00:00Z",
                             "results": {"revenue_and_cost": {"status": "ok", "data": {"mrr": 61200, "ai_cost_30d": 104300}}}}
        self.for_questions = [entry(title="Pricing check: $388 MRR against $675 AI spend", text="Is a 3rd Studio Max sub worth it?",
                                    created_at="2026-07-14T17:00:00Z")]
        breaking = written(question="Does $612 MRR cover $1,043 AI spend, a burn of $431?", why="The gap between MRR and AI spend decides it.")
        self.frontier = lambda model, body: (200, breaking)
        self.local = lambda body: (200, breaking)
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["question"], "ENG-41 waits on you: what should happen with it?", "both readings and the title break it: fixed words")
        self.assertIn(f"{label}: now $1,043 (read live, 9 Dec 2026", payload["checked"], "the label, word for word")
        self.assertIn("MRR: now $612 (read live, 9 Dec 2026", payload["checked"])
        for text in [payload["question"], payload["why"], payload["checked"], *(o["label"] + " " + o["effect"] for o in payload["options"])]:
            self.assertEqual(figures.check(text, self.lead.asking._figures), "", text)
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertIn('"never_compare_with": ["MRR"]', given)
        self.assertIn(("figures_rule", "compared", "local"), [(json.loads(line).get("result"), json.loads(line).get("rule"), json.loads(line).get("reading"))
                                                             for line in self.lines])


    def test_a_live_read_that_fails_waits_then_says_not_available_yet(self):
        # NORTHWIND, 2026-12-10: the read did not give MRR and the lead fell back to the description's July figure,
        # saying nothing. Now it says why, reads again on the next passes, and then asks with "not available yet".
        self.question_words = dict(OWN, figures={"MRR": {"read": "revenue_and_cost", "field": "mrr", "words": []}})
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-10T10:50:02Z", "results": {"revenue_and_cost": {"status": "ok", "data": {"mrr": None}}}}
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        for _ in range(asking.LIVE_TRIES - 1):
            self.assertEqual(self.lead.asking.pass_once(), 0, "waits for the live read")
            now[0] += asking.POLL_SECONDS
        said = [json.loads(line) for line in self.lines]
        self.assertIn({"mrr": "no_number:mrr:null"}.get("mrr"), [e.get("why", {}).get("MRR") for e in said if e.get("result") == "figures_not_read"])
        self.assertIn("figures_wait", [e.get("result") for e in said])
        self.assertEqual(self.events(), [])
        self.assertEqual(self.lead.asking.pass_once(), 1)
        payload = self.events()[0]["payload"]
        self.assertIn("MRR: not available yet", payload["checked"])
        self.assertNotIn("$388", payload["checked"], "never the item's old number")

    def test_a_live_read_that_answers_on_a_later_pass_is_used(self):
        self.question_words = dict(OWN, figures={"MRR": {"read": "revenue_and_cost", "field": "mrr", "words": [], "unit": "cents"}})
        self.admin_answer = None          # 404 the first time
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertIn(("figures_not_read", "broker_404"), [(json.loads(line).get("result"), (json.loads(line).get("why") or {}).get("MRR"))
                                                          for line in self.lines])
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-10T11:00:00Z",
                             "results": {"revenue_and_cost": {"status": "ok", "data": {"mrr": 61200}}}}
        self.assertEqual(self.lead.asking.pass_once(), 1)
        payload = self.events()[0]["payload"]
        self.assertIn("MRR now $612 (read live, 10 Dec 2026", payload["checked"])
        self.assertIn(("figures_read", ["MRR"]), [(json.loads(line).get("result"), json.loads(line).get("read")) for line in self.lines])

    def test_the_comment_says_where_the_figures_came_from(self):
        open_ = {"request_id": "req_" + "1" * 26, "short_id": "Q-43", "question": "Add a 3rd Studio Max sub?", "category": "direction",
                 "options": [{"id": "go1", "label": "a 3rd Studio Max sub"}, {"id": "other", "label": "Other"}], "recommendation": "go1",
                 "multi": False, "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41", "title": "Pricing check"},
                 "checked": "Figures: MRR now $612 (read live, 9 Dec 2026; the ticket title said $388, July 2026)."}
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": [open_]}) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.post_open()
        self.assertIn("\nFigures: MRR now $612", self.taken[0]["body"])
        self.assertTrue(self.taken[0]["body"].startswith("Question for the founders (Q-43): "), "how the broker finds it to edit it")


class FigureRules(unittest.TestCase):
    """figures.check: the business's rules for its figures, by code (docs/lead.md, "Figures in a question")."""

    SPEND = "AI spend, last 30 days (mostly our own content creation and model R&D, not the cost of serving customers)"
    FIGURES = {"MRR": {"words": [], "label": "MRR", "never_compare_with": ["AI spend"]},
               "AI spend": {"words": ["AI cost"], "label": SPEND, "never_compare_with": ["MRR"]}}

    def test_no_cost_of_serving_customers_unless_one_is_configured(self):
        for text in ("COGS is now above $1,000 a month.", "Our cost of service is $675.", "Gross margin is 40% at $675 COGS.",
                     "The AI cost is our cost to serve, $900.", "Studio Max is priced below COGS ($675/mo).", "$675/mo in COGS.",
                     "AI spend is our COGS."):
            self.assertEqual(figures.check(text, self.FIGURES), "cost", text)
        # NORTHWIND, 2026-12-10: every draft about ticket 7 ("priced below COGS") was refused for naming COGS at all.
        # Naming the idea, or saying it is not available yet, is right; only an amount or a figure called it is not.
        for text in ("COGS: not available yet.", f"{self.SPEND}: now $1,043.", "Add a 3rd Studio Max sub?",
                     "ticket 7 asks whether Studio Max is priced below COGS; customer COGS isn't tracked yet.",
                     "Raise the Studio Max price to $49 before customer COGS is measured?",
                     "Should we raise the Studio Max price, with MRR now $612 and customer COGS not available yet?",
                     "AI spend (mostly our own R&D, not the cost of serving customers) is now $1,043.",
                     "AI spend is not a COGS figure."):
            self.assertEqual(figures.check(text, self.FIGURES), "", text)
        costed = {"COGS": {"words": [], "label": "", "cost_of_revenue": True}}
        self.assertEqual(figures.check("COGS is now above $1,000 a month.", costed), "", "configured as one: allowed")

    def test_never_put_against_each_other(self):
        for text in ("MRR of $612 against $1,043 AI spend.", "The gap between MRR and AI cost is $431.", "AI spend burns more than MRR brings in.",
                     "We break even when MRR covers AI spend.", f"MRR minus {self.SPEND} is negative."):
            self.assertEqual(figures.check(text, self.FIGURES), "compared", text)
        for text in ("AI spend is more than MRR.", "MRR doesn't pay for AI spend.", "MRR is $612, less than the $1,043 AI spend."):
            self.assertEqual(figures.check(text, self.FIGURES), "compared", text)
        for text in ("MRR is $612. AI spend is $1,043.", f"Figures: MRR: now $612 (read live, 9 Dec 2026); {self.SPEND}: now $1,043 (read live).",
                     "MRR grew more than last month.", "With MRR at $612/mo and AI spend at $1,043, should Studio Max cost more than $29?",
                     f"MRR is now $612 and {self.SPEND} is now $1,043."):
            self.assertEqual(figures.check(text, self.FIGURES), "", text)

    def test_the_title_that_breaks_a_rule_is_left_out_of_the_fixed_words(self):
        item = entry(title="Pricing check: $388 MRR against $675 AI spend")
        self.assertEqual(asking.fallback(item, self.FIGURES)["question"], "ENG-41 waits on you: what should happen with it?")
        self.assertIn("Pick the launch markets", asking.fallback(entry(), self.FIGURES)["question"])


SPEND = FigureRules.SPEND
# A business's figures as NORTHWIND configured them on 2026-12-09 (business.yml `figures`), named by no business here.
LIVE_FIGURES = {"MRR": {"read": "lead_figures", "field": "mrr", "words": [], "unit": "cents", "label": "MRR", "never_compare_with": ["AI-spend"]},
                "AI-spend": {"read": "lead_figures", "field": "ai_cost_30d", "words": ["AI spend", "AI cost"], "unit": "cents", "label": SPEND,
                             "never_compare_with": ["MRR"]}}
PRICED_BELOW = entry(title="Studio Max is priced below COGS ($675/mo)", ref="ENG-7", created_at="2026-07-14T17:00:00Z", system_made=True,
                     text="Studio Max may cost more to serve than it brings in. MRR $388, AI cost $675/mo. Raise the price?")


# NORTHWIND's ticket 7 as it read on 2026-12-11 (its description's shape: July's rows, COGS quoted as an amount, a gap, a count of
# weekly rows and the rows; two MRR rows, the newer written second).
NOL_7_TITLE_JULY = "MRR (not available yet) below COGS (not available yet) - need 3rd Studio Max sub to break even"
NOL_7_NEUTRAL = "Studio Max economics: MRR not available yet; COGS not available yet"
NOL_7 = entry(title=NOL_7_NEUTRAL, ref="ticket 7", created_at="2026-07-14T17:00:00Z", system_made=True,
              text="July numbers, from the admin console.\nMRR $350.00 on 30 June 2026; MRR $388.00 on 31 July 2026.\n"
                   "COGS: $674.68 for July; COGS 174% of MRR.\nStudio Max is $286.68 short of COGS.\nWeekly COGS rows: 4 weeks.\n"
                   "2026-07-07: COGS $150.20\n2026-07-14: COGS $160.10\nStudio Max $279.00 (active 2); Studio Min $109.00.")


class PricedBelowCogs(Store):
    """NORTHWIND's ticket 7, 2026-12-10: re-asked, every model draft was refused by the cost rule (local and frontier, every
    time), the fixed words went out, and the item's title still said "below COGS ($675/mo)"."""

    def setUp(self):
        super().setUp()
        self.for_questions = [PRICED_BELOW]
        self.question_words = dict(OWN, figures=LIVE_FIGURES)
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-10T08:00:00Z",
                             "results": {"lead_figures": {"status": "ok", "data": {"mrr": 61200, "ai_cost_30d": 104300}}}}

    def draft(self):
        return written(question="Raise the Studio Max price, with MRR now $612 and customer COGS not available yet?",
                       why="ENG-7 says Studio Max is priced below COGS, but customer COGS isn't tracked yet. AI spend (mostly our own R&D, "
                           "not the cost of serving customers) is not a COGS figure.",
                       options=[{"label": "Raise the price", "effect": "a ghost drafts a new Studio Max price for you to approve", "means": "go"},
                                {"label": "Measure COGS first", "effect": "a ghost sets up a customer COGS figure before any price change", "means": "go"},
                                {"label": "Not now", "effect": "it goes back to the backlog", "means": "later"}],
                       multi=False, pick_why="Without customer COGS a new price would be a guess.")

    def test_a_right_draft_passes_the_figures_rule(self):
        self.frontier = lambda model, body: (200, self.draft())
        self.local = lambda body: (200, written(question="Should Studio Max cost more? MRR is now $612.",
                                                why=f"{SPEND} is now $1,043; customer COGS is not available yet.", multi=False))
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["question"], "Raise the Studio Max price, with MRR now $612 and customer COGS not available yet?", "the frontier's own words")
        self.assertEqual([json.loads(line) for line in self.lines if json.loads(line).get("result") == "figures_rule"], [], "neither draft refused")
        self.assertIn("Measure COGS first", [o["label"] for o in payload["options"]])
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        self.assertIn(f'"figure": "{SPEND}"', given, "the label, for the model to use")
        self.assertIn('"never_compare_with": ["MRR"]', given)
        self.assertIn('"figure": "COGS", "now": "not available yet"', given)

    def test_the_fixed_words_say_each_figure_in_a_sentence_of_its_own(self):
        breaking = written(question="Does $612 MRR cover $1,043 AI spend?", why="AI spend is our COGS.")
        self.frontier = lambda model, body: (200, breaking)
        self.local = lambda body: (200, breaking)
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["question"], 'ENG-7 waits on you: what should happen with "Studio Max is priced below COGS (not available yet)"?')
        self.assertEqual(payload["why"], "Its tracker says it waits on a founder's decision. COGS is not available yet. MRR is now $612. "
                                         f"{SPEND} is now $1,043.")
        for text in (payload["question"], payload["why"], payload["checked"]):
            self.assertEqual(figures.check(text, LIVE_FIGURES), "", text)
        self.assertNotIn("$675", payload["question"] + payload["why"])

    def test_the_title_a_system_account_wrote_is_rewritten_with_the_question(self):
        self.frontier = lambda model, body: (200, self.draft())
        open_ = {"request_id": "req_" + "1" * 26, "short_id": "Q-43", "question": "Raise the Studio Max price?", "category": "direction",
                 "options": [{"id": "go1", "label": "Raise the price"}, {"id": "other", "label": "Other"}], "recommendation": "go1", "version": 1,
                 "multi": False, "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-7", "title": "Studio Max is priced below COGS (not available yet)"}}
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": [open_]}) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["ticket"]["title"], "Studio Max is priced below COGS (not available yet)", "the question names it as it will be")
        retitle = {"was": "Studio Max is priced below COGS ($675/mo)", "title": "Studio Max is priced below COGS (not available yet)"}
        self.assertEqual(self.taken[-1]["retitle"], retitle)
        self.assertEqual(policy.parse_request(self.taken[-1])["retitle"], retitle, "the tick takes it")
        self.assertEqual(self.lead.asking.pass_once(), 0, "not revised while the tracker still has the old title")
        self.assertEqual(self.make().asking._retitle[KEY], (retitle["was"], retitle["title"]), "kept across a restart")
        # The tracker has the new title: done, and its question is not asked again for it.
        self.for_questions = [dict(PRICED_BELOW, title=retitle["title"])]
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertNotIn(KEY, self.lead.asking._retitle)
        # A person puts the old title back: it stays theirs (the question is revised for the new words, the title kept).
        self.for_questions = [PRICED_BELOW]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["payload"]["ticket"]["title"], "Studio Max is priced below COGS ($675/mo)")
        self.assertNotIn(KEY, self.lead.asking._retitle, "never rewritten again")
        self.assertNotIn(KEY, self.make().asking._retitle, "nor after a restart")

    def test_nol_7_live_figures_only_and_a_neutral_title(self):
        # NORTHWIND, 2026-12-10 11:06Z: Q-43 revised with July's description figures, an unlabelled $286.68 gap, and the
        # title "MRR (not available yet) below COGS (not available yet) - need 3rd Studio Max sub to break even".
        was = "MRR ($388) below COGS ($675) - need 3rd Studio Max sub to break even"
        self.for_questions = [dict(PRICED_BELOW, title=was, text="July: MRR: $388.00; active 2; $286.68; Studio Max $279.00; Studio Min $109.00.")]
        self.frontier = lambda model, body: (200, self.draft())
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        page = {"questions": []}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        payload = self.events()[0]["payload"]
        self.assertEqual(payload["checked"], "Figures: MRR: now $612 (read live, 10 Dec 2026; the ticket title said $388, July 2026); COGS: not available yet.")
        for number in ("286.68", "279", "109", "active 2"):
            self.assertNotIn(number, payload["checked"])
        title = "Studio Max economics: MRR $612; COGS not available yet"
        self.assertEqual(self.lead.asking._retitle[KEY], (was, title))
        self.assertEqual(figures.check(title, LIVE_FIGURES), "")
        # ticket 7 as it is: retitled once by the system at 11:06Z (the engine before this one wrote and logged it).
        # The system's own title is rewritten again; only a title a person changed is kept.
        wrote = "MRR (not available yet) below COGS (not available yet) - need 3rd Studio Max sub to break even"
        with open(self.settings.log_path, "a", encoding="ascii") as handle:
            handle.write(json.dumps({"event": "question_retitled", "time": "2026-12-10T11:10:00Z", "key": KEY, "was": was, "title": wrote,
                                     "now": "the new title"}) + "\n")
        fresh = self.make().asking
        fresh.h["store"] = self.lead.asking.h["store"]
        fresh._own, fresh._figures = tuple(OWN["own_names"]), LIVE_FIGURES
        item = dict(PRICED_BELOW, title=wrote, text="July: MRR: $388.00.")
        fresh.plan_retitle(item, fresh.figures(item))
        self.assertEqual(fresh._retitle[KEY], (wrote, title), "the system's own title is rewritten")
        fresh._retitle.clear()
        fresh.retitles_done([dict(item, title="Studio Max pricing (Nick)")])
        fresh.plan_retitle(dict(item, title="Studio Max pricing (Nick)"), ((), {}))
        self.assertIn(KEY, fresh._frozen)
        self.assertNotIn(KEY, fresh._retitle, "a title a person changed is theirs")

    def seed_nol_7(self, title: str) -> None:
        """ticket 7 as it stood on 2026-12-11: Q-43 open (a revision due), and its title last written by the system at 13:07Z."""
        with open(self.settings.log_path, "a", encoding="ascii") as handle:
            handle.write(json.dumps({"event": "question", "v": asking.LOG_VERSION, "time": "2027-01-15T07:00:00Z", "key": KEY,
                                     "fingerprint": "before", "generation": 1, "request_id": "req_" + "4" * 26, "revisions": 3, "how": "revise",
                                     "repos": {}, "category": "direction"}) + "\n")
            handle.write(json.dumps({"event": "question_retitled", "time": "2026-12-10T13:07:00Z", "key": KEY, "was": NOL_7_TITLE_JULY,
                                     "title": title, "now": "the new title"}) + "\n")
        self.lead = self.make()
        self.admin_answer = {"schema": 1, "taken_at": "2026-12-11T09:00:00Z",
                             "results": {"lead_figures": {"status": "ok", "data": {"mrr": 26500, "ai_cost_30d": None}}}}

    def test_nol_7_each_figure_once_and_the_newest_dated_description_value(self):
        # NORTHWIND, 2026-12-11: the revision's figures line said "COGS: not available yet" three times (the description
        # quotes COGS as $674.68, a "$286.68 short" line, a count of weekly rows and the rows), and of two MRR rows it
        # kept the first written, not the newest.
        self.seed_nol_7(NOL_7_NEUTRAL)
        self.for_questions = [NOL_7]
        self.frontier = lambda model, body: (200, self.draft())
        self.assertEqual(self.lead.asking.pass_once(), 1)
        payload = self.events()[-1]["payload"]
        self.assertEqual(payload["checked"], "Figures: MRR: now $265 (read live, 11 Dec 2026; the ticket's description said $388.00, July 2026); "
                                             "COGS: not available yet.")
        given = self.frontier_calls()[0]["input"][0]["content"][0]["text"]
        stated = json.loads(given[given.index("{"):given.rindex("}") + 1])["figures"]
        self.assertEqual([f["figure"] for f in stated], ["MRR", "COGS"], "each figure once for the model too")
        self.assertEqual(stated[0]["ticket_said"], "$388.00")
        self.assertEqual(figures.said_now(*self.lead.asking.figures(NOL_7), LIVE_FIGURES), "MRR is now $265. COGS is not available yet.")

    def test_nol_7_a_revision_rewrites_the_systems_own_title_from_the_figures_it_read(self):
        # NORTHWIND, 2026-12-11: Q-43 revised with MRR read live at $265, but the title stayed "Studio Max economics: MRR not
        # available yet; COGS not available yet" (the system's own, written 13:07Z on 12-10; no person changed it since).
        self.seed_nol_7(NOL_7_NEUTRAL)
        self.for_questions = [NOL_7]
        self.frontier = lambda model, body: (200, self.draft())
        self.assertEqual(self.lead.asking.pass_once(), 1)
        revised = self.events()[-1]
        self.assertEqual((revised["type"], revised["payload"]["request_id"]), ("request.revised", "req_" + "4" * 26))
        title = "Studio Max economics: MRR $265; COGS not available yet"
        self.assertEqual(revised["payload"]["ticket"]["title"], title, "the question names it as it will be")
        self.assertEqual(self.lead.asking._retitle[KEY], (NOL_7_NEUTRAL, title))
        # Posted with the question, and the tick writes it with one comment that says the old title.
        open_ = {"request_id": "req_" + "4" * 26, "short_id": "Q-43", "question": "Raise the Studio Max price?", "category": "direction",
                 "options": [{"id": "go1", "label": "Raise the price"}, {"id": "other", "label": "Other"}], "recommendation": "go1", "version": 4,
                 "multi": False, "ticket": {"tracker": "linear", "item": ITEM, "ref": "ticket 7", "title": title}}
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": [open_]}) if path == "/v1/founder-questions" else (404, None)
        self.assertEqual(self.lead.asking.post_open(), 1)
        retitle = {"was": NOL_7_NEUTRAL, "title": title}
        self.assertEqual(self.taken[-1]["retitle"], retitle)
        row = {"id": ITEM, "name": NOL_7_NEUTRAL, "created_by": {"app": True}}
        key, comment, new = founderq.retitle_update("linear", row, retitle)
        self.assertEqual(new, title)
        self.assertIn(f"It was:\n{NOL_7_NEUTRAL}\n", comment)
        self.assertEqual(founderq.retitle_update("linear", row, retitle)[0], key, "the same change, the same comment: posted once")
        self.assertEqual(self.lead.asking.pass_once(), 0, "not revised again while the tracker still has the old title")
        # The tracker has it: the system's again, and nothing more to change.
        self.for_questions = [dict(NOL_7, title=title)]
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertNotIn(KEY, self.lead.asking._retitle)
        self.assertEqual(self.lead.asking._retitled[KEY], title)

    def test_nol_7_a_title_a_person_changed_since_is_not_rewritten_on_a_revision(self):
        self.seed_nol_7(NOL_7_NEUTRAL)
        mine = "Studio Max: do we need a 3rd sub? (Nick)"
        self.for_questions = [dict(NOL_7, title=mine)]
        self.frontier = lambda model, body: (200, self.draft())
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["type"], "request.revised")
        self.assertEqual(self.events()[-1]["payload"]["ticket"]["title"], mine)
        self.assertEqual(self.lead.asking._retitle, {})
        self.assertIn(KEY, self.lead.asking._frozen)

    def test_the_systems_own_titles_take_the_figures_read_now(self):
        words = {word: spec["words"] for word, spec in LIVE_FIGURES.items()}
        found = figures.facts(NOL_7, words)
        live = {"MRR": (265.0, "lead_figures", "2026-12-11T09:00:00Z")}
        own = tuple(OWN["own_names"])
        self.assertEqual(figures.retitle(NOL_7_NEUTRAL, found, live, LIVE_FIGURES, words, own), "Studio Max economics: MRR $265; COGS not available yet")
        self.assertEqual(figures.retitle("Studio Max economics: MRR $265; COGS not available yet", found, {"MRR": (281.0, "lead_figures", "")},
                                         LIVE_FIGURES, words, own), "Studio Max economics: MRR $281; COGS not available yet", "and again as it moves")
        self.assertEqual(figures.retitle(NOL_7_NEUTRAL, found, {}, LIVE_FIGURES, words, own), "", "nothing read: nothing to change")
        self.assertEqual(figures.retitle("Studio Max: MRR (not available yet), a 3rd sub?", found, live, LIVE_FIGURES, words, own),
                         "Studio Max: MRR ($265), a 3rd sub?")
        self.assertEqual(figures.retitle("Studio Max economics: pricing review", found, live, LIVE_FIGURES, words, own), "",
                         "not the neutral form: its words are kept")

    def test_a_title_a_person_wrote_is_theirs(self):
        self.for_questions = [dict(PRICED_BELOW, system_made=False)]
        self.frontier = lambda model, body: (200, self.draft())
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": []}) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        self.assertEqual(self.events()[0]["payload"]["ticket"]["title"], "Studio Max is priced below COGS ($675/mo)")
        self.assertEqual(self.lead.asking._retitle, {})


class AskingAgain(Store):
    def setUp(self):
        super().setUp()
        # The store's open questions, read before asking again: none open yet.
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": []}) if path == "/v1/founder-questions" else (404, None)

    def test_asked_again_revises_the_same_card_and_its_comment_is_replaced(self):
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.lead.asking.pass_once(), 0, "nothing new")
        self.assertEqual(asking.request_reask(self.settings.log_path, ["ENG-41", "not a ref", "ENG-99"]), ["ENG-41", "ENG-99"])
        self.assertEqual(self.lead.asking.pass_once(), 1, "asked again though its words did not change")
        opened, revised = self.events()
        self.assertEqual((revised["type"], revised["session"]), ("request.revised", opened["session"]), "the same card, revised")
        self.assertIn(("reask_not_waiting", "ENG-99"), [(json.loads(line).get("result"), json.loads(line).get("ref")) for line in self.lines])
        self.assertEqual(self.lead.asking.pass_once(), 0, "taken once")
        # Its comment on the item: the tick sends it as one that takes the place of the earlier one.
        self.assertFalse(os.path.exists(asking.reask_path(self.settings.log_path)))

    def test_asked_again_when_the_pass_is_over_waits_for_the_next_one(self):
        """A list of items to ask again is held to the pass's end like any other, and loses none."""
        self.lead.asking.pass_once()
        asking.request_reask(self.settings.log_path, ["ENG-41"])
        with mock.patch.object(self.lead.asking.passes, "room", lambda: False):
            self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["type"], "request.revised")

    def test_an_answered_question_asked_again_is_a_new_card(self):
        self.lead.asking.pass_once()
        self.lead.asking._asked[KEY]["answered"] = True
        asking.request_reask(self.settings.log_path, ["ENG-41"])
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["type"], "request.opened")

    def test_the_reask_label_asks_it_again_once_while_it_is_on(self):
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.for_questions = [entry(labels=["needs-founder", "reask"], reask=True)]
        self.assertEqual(self.lead.asking.pass_once(), 1, "the label asks it again, its words unchanged")
        self.assertEqual(self.events()[-1]["type"], "request.revised", "the same card: its comment is edited in place")
        self.assertIn(("asked_again", "ENG-41", "label"),
                      [(json.loads(line).get("result"), json.loads(line).get("ref"), json.loads(line).get("by")) for line in self.lines])
        self.assertEqual(self.lead.asking.pass_once(), 0, "once while the label is on (the tick takes it off)")
        self.for_questions = [entry()]
        self.assertEqual(self.lead.asking.pass_once(), 0, "label off: nothing")
        self.for_questions = [entry(reask=True)]
        self.assertEqual(self.lead.asking.pass_once(), 1, "put on again: asked again")

    def open_question(self, version=1, words="Which markets should we launch in first?") -> dict:
        return {"request_id": "req_" + "1" * 26, "short_id": "Q-12", "question": words, "category": "direction", "version": version,
                "options": [{"id": "go1", "label": "The US"}, {"id": "other", "label": "Other"}], "recommendation": "go1", "multi": False,
                "ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41", "title": "Pick the launch markets"}}

    def test_only_the_post_of_the_question_asked_again_takes_the_label_off(self):
        # The coordinator, 2026-12-09: the label must never come off with a post the lead made before its new ask
        # (a day-on repost in the same tick), and nobody should have to put it on again.
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        page = {"questions": [self.open_question(1)]}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        self.assertNotIn("reask", self.taken[-1], "an ordinary post")
        self.for_questions = [entry(reask=True)]
        sent = len(self.taken)
        self.lead.asking.pass_once()
        self.assertEqual(self.events()[-1]["type"], "request.revised")
        self.assertEqual(len(self.taken), sent, "the store still holds the old words: never posted over the revision that waits")
        page["questions"] = [self.open_question(2)]
        now[0] += 300
        self.lead.asking.pass_once()
        self.assertIs(self.taken[-1]["reask"], True, "the newer one, as the store holds it: this post takes the label off")
        self.assertEqual(policy.parse_request(self.taken[-1])["reask"], True, "the tick takes it")
        sent = len(self.taken)
        now[0] += 300
        self.lead.asking.pass_once()
        self.assertEqual(len(self.taken), sent, "not again at once")
        now[0] += asking.REASK_POST_AGAIN_SECONDS
        self.lead.asking.pass_once()
        self.assertIs(self.taken[-1]["reask"], True, "the label still on (the comment did not go in): posted again, flagged")
        self.assertEqual([e["type"] for e in self.events()].count("request.revised"), 1, "asked again once")
        self.for_questions = [entry()]
        now[0] += asking.REASK_POST_AGAIN_SECONDS
        self.lead.asking.pass_once()
        self.assertEqual(self.lead.asking._reask_before, {}, "label off: done")
        now[0] += asking.POST_AGAIN_SECONDS
        self.lead.asking.pass_once()
        self.assertNotIn("reask", self.taken[-1], "the day-on repost is an ordinary one again")

    def test_a_revision_the_store_refuses_is_asked_again_and_the_comment_edited_once_it_takes_it(self):
        # NORTHWIND, 2026-12-10 07:18Z: `reask` on ticket 7; the store (older than the lead) refused the revision
        # (payload_key_not_allowed:own_names), the lead took it as done and posted the old words; at 07:38Z the
        # store took own_names, the label was still on, and nothing was asked again.
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        page = {"questions": [self.open_question(1)]}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        sent = len(self.taken)
        self.for_questions = [entry(reask=True)]
        self.lead.asking.pass_once()
        first = self.events()[-1]
        self.assertEqual(first["type"], "request.revised")
        self.lead.asking.refused(first, "payload_key_not_allowed:own_names")
        said = [json.loads(line) for line in self.lines]
        self.assertIn(("reask_refused", "ENG-41", "payload_key_not_allowed:own_names"),
                      [(e.get("result"), e.get("ref"), e.get("reason")) for e in said])
        self.assertEqual(len(self.taken), sent, "the old words are not posted over it")
        # The second tick: the label still on, asked again; this time the store takes it. It holds version 1
        # when the lead reads it before asking, and version 2 once the revision is in, when the lead posts.
        reads = iter([{"questions": [self.open_question(1)]}, {"questions": [self.open_question(2)]}])
        self.lead.asking.h["store"] = lambda method, path: (200, next(reads)) if path == "/v1/founder-questions" else (404, None)
        now[0] += 300
        self.lead.asking.pass_once()
        self.assertEqual([e["type"] for e in self.events()].count("request.revised"), 2, "sent again (the refused one was never stored)")
        self.assertEqual(len(self.taken), sent + 1, "posted once, and never the old words before it")
        self.assertIs(self.taken[-1]["reask"], True, "the question asked again: the tick edits the comment and takes the label off")
        self.assertEqual(policy.parse_request(self.taken[-1])["decision"], "asked")
        self.assertIn(("asked_again", "ENG-41"), [(e.get("result"), e.get("ref")) for e in map(json.loads, self.lines)][-6:])

    def test_a_revision_carries_a_fresh_expiry_by_the_rule_for_a_new_question(self):
        # NORTHWIND, 2026-12-10 08:18Z: ticket 7's revision of Q-43 (asked 2026-12-09 20:23Z) was refused,
        # request_expiry_not_valid: the store held a revision's expiry to 7 days from the first ask.
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        self.lead.asking.pass_once()
        first = self.events()[-1]["payload"]["expires_at"]
        now[0] += 6 * 86400
        self.for_questions = [entry(reask=True)]
        self.lead.asking.pass_once()
        revised = self.events()[-1]
        self.assertEqual(revised["type"], "request.revised")
        ahead = lead_utc_seconds(revised["payload"]["expires_at"]) - now[0]
        self.assertEqual(ahead, asking.EXPIRES_SECONDS, "from now, as a new question's")
        self.assertLessEqual(ahead, store_max_request_seconds() + 60)
        self.assertGreater(lead_utc_seconds(revised["payload"]["expires_at"]), lead_utc_seconds(first) + 5 * 86400)

    def test_a_revision_of_a_request_that_is_over_opens_a_new_one(self):
        # Its first expiry passed and the store's clock closed it: a revision is refused (request_not_open),
        # and the next pass asks it as a new question, with its own expiry.
        now = [1800000000.0]
        self.lead.asking.clock = lambda: now[0]
        self.lead.asking.pass_once()
        now[0] += asking.EXPIRES_SECONDS - 600
        self.for_questions = [entry(reask=True)]
        self.lead.asking.pass_once()
        self.lead.asking.refused(self.events()[-1], "request_not_open")
        now[0] += 300
        self.lead.asking.pass_once()
        opened = self.events()[-1]
        self.assertEqual((opened["type"], opened["source"]["key"]), ("request.opened", founderq.source_key("example-co", "linear", ITEM, 2)))
        self.assertEqual(lead_utc_seconds(opened["payload"]["expires_at"]) - now[0], asking.EXPIRES_SECONDS)

    def test_a_refused_ask_again_by_request_is_left_for_the_next_pass(self):
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": []}) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        asking.request_reask(self.settings.log_path, ["ENG-41"])
        self.lead.asking.pass_once()
        self.lead.asking.refused(self.events()[-1], "payload_key_not_allowed:own_names")
        self.assertEqual(self.lead.asking.take_reasks(), {"ENG-41"}, "its number is left again")

    def test_a_new_card_is_newer_than_the_answered_one(self):
        page = {"questions": [self.open_question(3)]}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        self.lead.asking.pass_once()
        self.lead.asking._asked[KEY]["answered"] = True
        page["questions"] = []
        self.for_questions = [entry(reask=True)]
        self.lead.asking.pass_once()
        page["questions"] = [dict(self.open_question(1), request_id="req_" + "2" * 26)]
        self.lead.asking.pass_once()
        self.assertIs(self.taken[-1]["reask"], True)

    def test_a_store_that_does_not_answer_puts_the_ask_off(self):
        self.lead.asking.pass_once()
        self.lead.asking.h["store"] = lambda method, path: (503, None)
        asking.request_reask(self.settings.log_path, ["ENG-41"])
        self.assertEqual(self.lead.asking.pass_once(), 0, "not asked while it cannot say which post is newer")
        with open(asking.reask_path(self.settings.log_path), encoding="ascii") as handle:
            self.assertEqual(handle.read(), "ENG-41\n", "left for the next pass")
        self.lead.asking.h["store"] = lambda method, path: (200, {"questions": []})
        self.assertEqual(self.lead.asking.pass_once(), 1)


class AskingAgainOnRequest(T.HttpCase):
    def test_a_reask_request_on_the_intake_path_leaves_it_for_the_question_pass(self):
        body = {"reask": ["ENG-41", "ENG-41", "ticket 7"], "provenance": "coordinator", "channel": "connector", "ref": "reask-1",
                "received_at": "2027-01-15T08:00:00Z"}
        status, answer = self.call("POST", "/v1/intake", body)
        self.assertEqual(status, 200)
        self.assertEqual(answer["outcome"], "reask")
        self.assertIn("ENG-41, ticket 7", answer["line"])
        self.assertEqual(self.taken, [], "nothing filed or started")
        with open(asking.reask_path(self.settings.log_path), encoding="ascii") as handle:
            self.assertEqual(handle.read(), "ENG-41\nNOL-7\n")
        (logged,) = [e for e in self.log_entries() if e["event"] == "reask"]
        self.assertEqual((logged["refs"], logged["provenance"]), (["ENG-41", "ticket 7"], "coordinator"))

    def test_no_count_of_our_own_a_long_list_goes_in_pages(self):
        # The owner's rule: no caps of our own. One request holds what its bytes allow; the rest go as more pages.
        refs = [f"NOL-{n}" for n in range(1, 12001)]
        pages, page = [], []
        for ref in refs:
            body = {"reask": page + [ref], "provenance": "coordinator", "channel": "connector", "ref": f"reask-{len(pages)}",
                    "received_at": "2027-01-15T08:00:00Z"}
            if len(json.dumps(body)) > lead.MAX_INTAKE_BYTES:
                pages.append(page)
                page = [ref]
            else:
                page.append(ref)
        pages.append(page)
        self.assertGreater(len(pages), 1)
        for n, refs_ in enumerate(pages):
            status, answer = self.call("POST", "/v1/intake", {"reask": refs_, "provenance": "coordinator", "channel": "connector",
                                                              "ref": f"reask-{n}", "received_at": "2027-01-15T08:00:00Z"})
            self.assertEqual((status, answer["taken"]), (200, len(refs_)))
        self.assertEqual(self.lead.asking.take_reasks(), set(refs), "every one taken")

    def test_a_reask_request_is_checked_like_any_intake(self):
        good = {"reask": ["ENG-41"], "provenance": "coordinator", "channel": "connector", "ref": "reask-1", "received_at": "2027-01-15T08:00:00Z"}
        for body in (dict(good, reask=[]), dict(good, reask=["eng-41"]), dict(good, reask="ENG-41"), dict(good, text="x"), dict(good, received_at="now")):
            self.assertEqual(self.call("POST", "/v1/intake", body)[0], 400, body)
        self.assertEqual(self.call("POST", "/v1/intake", good, token="wrong-token-" + "w" * 40)[0], 403)
        self.assertFalse(os.path.exists(asking.reask_path(self.settings.log_path)))


class Back(Answers):
    def founder_answer(self, seq=1, choice="go1", kind="choose", choices=None, note="Start with Texas."):
        item = answer(seq, option_kind=kind, carry_on=False, note=note, anchor="lead:" + founderq.item_hash("example-co", "linear", ITEM),
                      **({"choices": choices} if choices else {}))
        item["resolution"]["choice"] = choice
        item["request"].update(ticket={"tracker": "linear", "item": ITEM, "ref": "ENG-41", "url": "https://linear.app/acme/issue/ENG-41",
                                       "title": "Pick the launch markets"},
                               choices=[{"id": c, "label": {"go1": "The US", "go2": "The EU", "later": "Not now", "other": "Other"}.get(c, c),
                                         "kind": kind} for c in (choices or [choice])],
                               answered_name="Nick")
        return item

    def test_a_go_goes_to_the_broker_in_the_shape_the_tick_takes(self):
        self.store_items = [self.founder_answer(choices=["go1", "go2"])]
        self.poll()
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["repo"], sent["source"]["provenance"]),
                         ("question", "question", KEY, "go", "", "lead_question"))
        self.assertEqual(sent["body"], "Nick chose: The US; The EU.\nTheir words: Start with Texas.")
        self.assertEqual(policy.parse_request(sent)["decision"], "go", "the tick takes it")
        (done,) = self.entries("answer")
        self.assertEqual(done["outcome"], "filed")
        self.poll()
        self.assertEqual(len(self.taken), 1, "each answer once")

    def test_a_go_names_the_repository_the_founder_picked(self):
        self.lead.asking._asked[KEY] = {"fingerprint": "x", "generation": 1, "request_id": "r", "revisions": 0, "at": 0.0, "answered": False,
                                        "repos": {"go1": "northwind-api", "go2": "northwind.com"}}
        self.store_items = [self.founder_answer(choice="go2", choices=["go2"])]
        self.poll()
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["repo"]), ("go", "northwind.com"))
        self.assertEqual(policy.parse_request(sent)["repo"], "northwind.com", "the tick takes it")

    def test_other_and_not_now(self):
        self.store_items = [self.founder_answer(1, "other", "alternative", note="Ask the US distributor first."),
                            self.founder_answer(2, "later", "decline", note=None)]
        self.store_items[1]["resolution"]["request_id"] = "req_" + "1123456789abcdefghjkmnpqrs"
        self.poll()
        other, later = self.taken
        self.assertEqual((other["decision"], other["body"]), ("other", "Nick answered: Ask the US distributor first."))
        self.assertEqual((later["decision"], later["body"]), ("later", "Nick chose: Not now."))

    def test_an_answer_of_another_shape_is_not_filed(self):
        self.store_items = [self.founder_answer(choice="house")]
        self.poll()
        self.assertEqual(self.taken, [])
        self.assertEqual(self.entries("answer")[0]["why"], "not_a_question_answer")


if __name__ == "__main__":
    unittest.main()


class VectorDecides(Store):
    """The owner, 2026-12-10: "if it actually needs me, I really need it to actually need me." An item the tick
    says is VECTOR's (`decides: lead`: no money, secret, legal terms or send in its title, no `reask` label) gets
    no card: the lead takes its own recommended choice and the tick acts on it (docs/lead.md, "Who decides")."""

    def setUp(self):
        super().setUp()
        self.for_questions = [entry(decides="lead")]

    def test_vector_decides_by_its_recommendation_and_asks_nothing(self):
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events(), [], "no card in Needs you")
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["by"], sent["decision"], sent["repo"], sent["key"]), ("question", "lead", "go", "app", KEY))
        self.assertEqual(sent["body"].split("\n")[:2], ["VECTOR decided: The US. a ghost starts the US launch work", "Why: The US list is ready today."])
        self.assertEqual(policy.parse_request(sent)["decision"], "go", "the tick takes it")
        self.assertEqual(self.lead.asking.pass_once(), 0, "decided once")
        self.assertEqual(self.make().asking.pass_once(), 0, "a restart remembers it from the log")
        self.assertEqual([e["decision"] for e in self.log_entries() if e["event"] == "question_decided"], ["go"])
        self.for_questions = [entry(decides="lead", text="Which markets first? The US and Canada lists are ready.")]
        self.assertEqual(self.lead.asking.pass_once(), 1, "decided again only when the item's words change")

    def test_its_recommendation_is_what_it_decides(self):
        self.frontier = lambda model, body: (200, written(options=[{"label": "Not now", "effect": "it goes back to the backlog", "means": "later"},
                                                                   {"label": "The US", "effect": "a ghost starts the US launch work", "means": "go"}]))
        self.lead = self.make()
        self.lead.asking.pass_once()
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["repo"]), ("later", ""))

    def test_a_question_it_had_open_leaves_needs_you(self):
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        (opened,) = self.events()
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.for_questions = [entry(decides="lead")]
        self.assertEqual(self.make().asking.pass_once(), 1)
        withdrawn = self.events()[-1]
        self.assertEqual((withdrawn["type"], withdrawn["payload"]["request_id"], withdrawn["session"]["anchor"], withdrawn["actor"]["kind"]),
                         ("request.withdrawn", request_id, opened["session"]["anchor"], "lead"))

    def test_its_own_words_naming_a_reserved_kind_make_it_the_founders(self):
        """2026-12-14: a reserved kind the store has no category for (a payout, a
        percentage, consent, faces and voices) is the founders' too: asked as an
        ordinary question, never decided by VECTOR."""
        self.for_questions = [entry(decides="lead")]
        for words in ("Should lenders be paid only from job revenue?", "Should we record calls once everyone consents?",
                      "Should launch faces be stylised only, with fixed voices?"):
            with self.subTest(words=words):
                self.frontier = lambda model, body, w=words: (200, written(question=w))
                self.local = lambda body, w=words: (200, written(question=w))
                self.taken.clear()
                open(self.settings.log_path, "w", encoding="ascii").close()     # an item it never read
                fresh = self.make()
                fresh.asking.pass_once()
                self.assertEqual(self.taken, [], "not decided by VECTOR")
                self.assertEqual((self.events()[-1]["type"], self.events()[-1]["payload"]["question"]), ("request.opened", words), "asked of the founders")

    def open_in_store(self, lead_, request_id, item=ITEM, tracker="linear"):
        question = {"request_id": request_id, "short_id": "Q-145", "version": 1, "question": "Which markets should we launch in first?",
                    "category": "direction", "ticket": {"tracker": tracker, "item": item, "ref": "ENG-41", "title": "Pick the launch markets"}}
        lead_.asking.h["store"] = lambda method, path: (200, {"questions": [question]}) if path == "/v1/founder-questions" else (404, None)

    def withdrawals(self):
        return [e for e in self.events() if e["type"] == "request.withdrawn"]

    def test_a_decided_items_question_the_store_still_holds_is_taken_back_again(self):
        """2026-12-14: VECTOR decided Q-145 and Q-116 on 2026-12-11, and its one
        withdrawal of each was refused (`source_not_for_this_writer`): both
        stayed in the founders' Needs you. While the store holds such a
        question open, it is taken back again, at most once an hour."""
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.for_questions = [entry(decides="lead")]
        again = self.make()
        now = [1800000000.0]
        again.asking.clock = lambda: now[0]
        self.open_in_store(again, request_id)
        again.asking.pass_once()
        self.assertEqual([w["payload"]["request_id"] for w in self.withdrawals()], [request_id], "taken back once when decided")
        again.asking.pass_once()
        self.assertEqual(len(self.withdrawals()), 1, "not again within the hour")
        now[0] += asking.WITHDRAW_AGAIN_SECONDS
        again.asking.pass_once()
        self.assertEqual(len(self.withdrawals()), 2, "the store still holds it open: taken back again")
        self.assertEqual({w["source"]["key"] for w in self.withdrawals()}, {f"withdraw/{request_id}"}, "the same event, by its key")
        # Restarted, the lead knows it decided this item (its log) and takes the question back again.
        restarted = self.make()
        restarted.asking.clock = lambda: now[0] + asking.WITHDRAW_AGAIN_SECONDS
        self.open_in_store(restarted, request_id)
        restarted.asking.pass_once()
        self.assertEqual(len(self.withdrawals()), 3)

    def test_a_question_whose_item_no_longer_waits_is_taken_back(self):
        """Q-146's item lost its `needs-owner` label and Q-148's was done: their
        questions stayed open. Gone from what waits on a founder for
        GONE_PASSES passes in a row of a list the tick says is whole
        (`questions_whole`), the question is taken back; a pass whose feed
        was not read, or whose list was cut, counts for nothing."""
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.open_in_store(self.lead, request_id)
        self.for_questions = []
        for n in range(asking.GONE_PASSES + 1):
            self.lead.asking.pass_once()
        self.assertEqual(self.withdrawals(), [], "a list the tick did not read whole is no evidence the item left")
        self.questions_whole = True
        for n in range(asking.GONE_PASSES - 1):
            self.lead.asking.pass_once()
        self.assertEqual(self.withdrawals(), [], "not on a pass or two: a text read late, a list cut short")
        feed = self.lead.broker.feed
        self.lead.broker.feed = lambda: None
        self.lead.asking.pass_once()
        self.assertEqual(self.withdrawals(), [], "a feed not read is no evidence the item left")
        self.lead.broker.feed = feed
        self.lead.asking.pass_once()
        (withdrawn,) = self.withdrawals()
        self.assertEqual((withdrawn["payload"]["request_id"], withdrawn["payload"]["why"]), (request_id, asking.WITHDRAW_GONE))

    def test_a_decided_items_question_stays_once_the_tick_says_it_is_the_founders(self):
        """2026-12-14: VECTOR had decided reserved items (lender payouts,
        recording consent...). Once the tick says such an item is the
        founders' (`decides: founders`), VECTOR's old decision never takes
        their question away."""
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.for_questions = [entry(decides="lead")]
        decided = self.make()
        decided.asking.pass_once()
        before = len(self.withdrawals())
        self.for_questions = [entry(decides="founders")]
        later = self.make()
        now = [1800000000.0 + asking.WITHDRAW_AGAIN_SECONDS * 10]
        later.asking.clock = lambda: now[0]
        self.open_in_store(later, request_id)
        for _ in range(asking.GONE_PASSES + 1):
            later.asking.pass_once()
        self.assertEqual(len(self.withdrawals()), before, "the founders' question stays open")

    def test_a_question_still_waiting_and_not_decided_stays(self):
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.open_in_store(self.lead, request_id)
        for _ in range(asking.GONE_PASSES + 1):
            self.lead.asking.pass_once()
        self.assertEqual(self.withdrawals(), [])

    def test_its_own_words_naming_money_make_it_the_founders(self):
        self.frontier = lambda model, body: (200, written(question="Should we pay for the EU VAT filing first?"))
        self.local = lambda body: (200, written(question="Should we pay for the EU VAT filing first?"))
        self.lead = self.make()
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.taken, [], "not decided")
        (event,) = self.events()
        self.assertEqual((event["type"], event["payload"]["category"]), ("request.opened", "money"))
        self.assertNotIn("choose", [o["kind"] for o in event["payload"]["options"]], "the owner's: no choice a ghost acts on")
        self.assertEqual(self.lead.asking.pass_once(), 0, "asked once, never decided on the next pass")

    def test_a_restart_never_rewrites_an_open_question_whose_item_did_not_change(self):
        """2026-12-23, NORTHWIND's Q-83: each new image read the item anew. Money named as a price and then as a payout is the founders' both
        times, but in the store's category once and in none the next time, so its choices went from theirs to do to a ghost's and back."""
        for first, then in (("Should we pay for the EU VAT filing first?", "Should lenders be paid only from job revenue?"),
                            ("Should lenders be paid only from job revenue?", "Should we pay for the EU VAT filing first?")):
            with self.subTest(first=first):
                open(self.settings.log_path, "w", encoding="ascii").close()
                self.for_questions = [entry(decides="lead")]
                self.frontier = lambda model, body, w=first: (200, written(question=w))
                self.local = lambda body, w=first: (200, written(question=w))
                self.assertEqual(self.make().asking.pass_once(), 1)
                asked = len(self.events())
                self.frontier = lambda model, body, w=then: (200, written(question=w))
                self.local = lambda body, w=then: (200, written(question=w))
                fresh = self.make()
                self.assertEqual((fresh.asking.pass_once(), len(self.events()), self.taken), (0, asked, []), "neither rewritten nor decided")
                self.for_questions = [entry(decides="lead", text="Lenders asked again: which markets first?")]
                self.assertEqual(fresh.asking.pass_once(), 1, "the item changed: read again")
                self.assertEqual(self.events()[-1]["type"], "request.revised")

    def test_no_reading_no_decision(self):
        self.frontier = lambda model, body: (500, b"")
        self.local = lambda body: (500, b"")
        self.lead = self.make()
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual((self.taken, self.events()), ([], []), "neither decided on fixed words nor asked")
        self.frontier = lambda model, body: (200, written(pick_why=""))
        self.local = lambda body: (200, written(pick_why=""))
        self.lead = self.make()
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual((self.taken, self.events()), ([], []), "a decision carries its reason")
