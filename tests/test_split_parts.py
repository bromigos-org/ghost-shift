"""The lead's parts of an item that names several repositories (docs/lead.md,
"Grooming the backlog"; agentlib/splitparts.py, Planner.decide_parts): the
tick lists the item for the lead (`for_parts`), checks the parts by code, and
files each as a sub-item with one `repo:` label; a refused split leaves the
item as it was; a part is groomed like any item."""

import json
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import feed as feed_mod, groom, planner, splitparts, trackeritems

import test_groom as tg
import test_plane as tp

WHAT_APP = "The app reads the new export field and shows it on the parser's result screen, taking the value the site now sends."
WHAT_SITE = "The site's upload form sends the new export field with every file, so that the app has the value it needs to show."


def parts(**change) -> list:
    out = [{"repo": "app", "title": "Show the export field in the app", "what": WHAT_APP,
            "done_when": "a test in the app reads a file with the export field and the result screen shows it."},
           {"repo": "site", "title": "Send the export field from the site", "what": WHAT_SITE,
            "done_when": "the site's form test uploads a file and the request it sends carries the export field."}]
    out[0].update(change)
    return out


def multi(n=21, **over) -> dict:
    return tg.row(n, **{"labels": ["repo:app", "repo:site", "engine"], "priority": "high", **over})


class Split(tp.Base):
    def plan(self, *rows, requests=(), tracker=(), parts_closed=None):
        policy = tg.pol()
        if tracker:
            self.gh.state_issue("Tracker", 990, list(tracker))
        doc = tg.document(*rows)
        if parts_closed is not None:
            doc["projects"][0]["parts_closed"] = list(parts_closed)
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
                                      lead={"requests": list(requests), "policy": policy, "autostart": True})

    def request(self, body=None, n=21, request_id="d" * 32):
        return {"request_id": request_id, "business": "acme", "kind": "parts", "repo": "", "title": f"Parts of ACME-{n}: keep the last line",
                "body": json.dumps(parts() if body is None else body), "paths": [], "size": 1,
                "source": {"intake_id": "e" * 32, "provenance": "lead_parts", "quote": f"Parts of ACME-{n}"},
                "agreement": "agreed", "decided_at": "2026-11-30T20:00:00Z", "target": "parts", "key": f"plane/{tp.uid(n)}", "decision": "parts"}

    def rules(self, p) -> list:
        return [r["rule"] for r in p["lead_results"] if r["rule"].startswith("parts.")]

    def created(self, p) -> list:
        return [a["item"] for a in p["actions"] if a["type"] == "file_tracker_item"]

    # -- the feed

    def test_an_item_whose_only_hold_is_several_repositories_is_listed_not_asked_about(self):
        p = self.plan(multi())
        (entry,) = p["groom_parts"]
        self.assertEqual((entry["key"], entry["ref"], entry["repos"]), (f"plane/{tp.uid(21)}", "ACME-21", ["app", "site"]))
        self.assertTrue(entry["what"].startswith("The parser drops"))
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("askrepo/")], [], "no question to a person")
        self.assertIn("waits for the lead's parts", " ".join(p["groom_report"]))
        listed = feed_mod._Feed.for_parts(mock.Mock(plan=p))
        self.assertEqual([e["key"] for e in listed], [entry["key"]])
        self.assertIn("for_parts", feed_mod.MIRROR_ONLY)

    def test_what_is_never_listed(self):
        never = [
            multi(21, labels=["repo:app", "repo:site", "for:coordinator"]),                                   # on a lane
            multi(22, description_html=tg.GOOD.replace("Size and risk", "Who can start it: Not yet. Size and risk")),   # "Not yet"
            multi(23, description_html=tg.GOOD + "<p>Not a ghost ticket.</p>"),                                # not a ghost ticket
            multi(24, system=True),                                                                           # the system's own proposal
            multi(25), tg.row(26, labels=["repo:app"], parent=25),                                            # has a sub-item
            multi(27, description_html=tg.GOOD.replace("People upload", "The infrastructure's NAS gets")),           # private subject, public repository
            multi(28, description_html=tg.GOOD.replace("Done when:", "Then:")),                               # another hold too
        ]
        p = self.plan(*never)
        self.assertEqual(p["groom_parts"], [])

    def test_at_most_ten_a_tick_and_none_the_lead_has_answered(self):
        p = self.plan(*[multi(n) for n in range(21, 33)])
        self.assertEqual(len(p["groom_parts"]), planner.GROOM_PARTS_ASKED)
        p = self.plan(multi(21, description_html=None), requests=[self.request()])
        self.assertEqual(p["groom_parts"], [], "a request of the lead waits for it")

    # -- the checks

    def test_each_refusal_leaves_the_item_as_it_was(self):
        bad = {
            "is not the item's": parts(repo="paused"),
            "two parts name `app`": [parts()[0], dict(parts()[1], repo="app")],
            "no usable Done when": parts(done_when="It is done when everyone agrees it looks good now."),
            "has no title": parts(title=" "),
            "ticket standard": parts(what="People upload such files every day, and their last line goes missing without a word."),
            "holds something private": [parts()[0], dict(parts()[1], what=WHAT_SITE + " It is kept in " + "/".join(("", "home", "example", "exports")) + " for now.")],
            "not a list of parts": {"parts": parts()},
        }
        for why, body in bad.items():
            p = self.plan(multi(), requests=[self.request(body)])
            self.assertEqual(self.rules(p), ["parts.refused"], why)
            self.assertEqual(self.created(p), [], why)
            self.assertFalse([u for u in p["plane_updates"] if u["key"].startswith("split/")], why)
            self.assertTrue(any(why in w for w in p["warnings"]), (why, [w for w in p["warnings"] if "parts" in w]))
        fields = groom.parse_text("t", tg.GOOD)
        self.assertEqual(splitparts.check(json.dumps(parts()), ["app", "site", "web"], fields), (None, "no part for `web`"))
        self.assertEqual(splitparts.check(json.dumps(parts()[:1]), ["app", "site"], fields), (None, "not a list of parts"))
        self.assertEqual(splitparts.check(json.dumps(parts()), ["app", "site"], fields, {"site"}, lambda title, text: "a private name")[1],
                         "the part for the public repository `site` holds something private")
        self.assertEqual(splitparts.check(json.dumps(parts()), ["app", "site"], fields)[1], "")

    def test_gone_split_before_not_several_duplicate_and_unread(self):
        self.assertEqual(self.rules(self.plan(multi(22), requests=[self.request(n=21)])), ["parts.gone"])
        self.assertEqual(self.rules(self.plan(multi(), tg.row(30, labels=["repo:app"], parent=21), requests=[self.request()])), ["parts.has-parts"])
        self.assertEqual(self.rules(self.plan(tg.row(21, labels=["repo:app"]), requests=[self.request()])), ["parts.not-several"])
        p = self.plan(multi(), requests=[self.request(), self.request(request_id="f" * 32)])
        self.assertEqual(sorted(self.rules(p)), ["parts.duplicate", "parts.filed"])
        p = self.plan(multi(description_html=None), requests=[self.request()])
        self.assertEqual(self.rules(p), [], "waits for the item's text")
        self.assertIn("1 wait: its text was not read this tick", " ".join(p["groom_report"]))

    # -- the filing

    def test_each_part_is_filed_as_a_sub_item_with_one_repository_and_the_items_priority(self):
        p = self.plan(multi(), requests=[self.request()])
        made = self.created(p)
        self.assertEqual([m["key"] for m in made], [f"parts/{tp.uid(21)}/app", f"parts/{tp.uid(21)}/site"])
        for item, repo in zip(made, ("app", "site")):
            self.assertEqual(item["labels"], [f"repo:{repo}", "engine"])
            self.assertEqual(item["fields"], {"parent": "ACME-21", "priority": "high"})
            self.assertEqual(item["project"], "ACME")
            back = groom.parse_text(item["title"], item["text"])
            self.assertTrue(back["done"])
            self.assertEqual(back["repository"], repo)
        self.assertEqual([a["source"] for a in p["actions"] if a["type"] == "file_tracker_item"], ["lead:parts", "lead:parts"])
        (said,) = [u for u in p["plane_updates"] if u["key"].startswith("split/")]
        self.assertIn("split this into 2 parts", said["text"])
        self.assertIn("`site`: Send the export field from the site", said["text"])
        self.assertIn({"request_id": "d" * 32, "outcome": "never", "rule": "parts.filed", "repo": "", "issue": 0}, p["lead_results"])
        self.assertEqual(p["groom_parts"], [], "split, it is not listed again")
        report = " ".join(p["groom_report"])
        self.assertIn("1 filed (ACME-21 into 2)", report)
        self.assertIn("split into parts", report)
        # The next tick: the parts in the Tracker ledger hold it, and the lead's request is a duplicate.
        line = trackeritems.comment("plane", "lead:parts", fx.TICK_RUN, made[0], "n")
        p = self.plan(multi(), requests=[self.request(request_id="f" * 32)], tracker=[fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(hours=1))])
        self.assertEqual(self.rules(p), ["parts.has-parts"])
        self.assertEqual(p["groom_parts"], [])

    def test_at_most_five_items_split_a_tick(self):
        rows = [multi(n) for n in range(21, 28)]
        p = self.plan(*rows, requests=[self.request(n=n, request_id=f"{n:032x}") for n in range(21, 28)])
        self.assertEqual(self.rules(p).count("parts.filed"), planner.GROOM_PARTS_PER_TICK)
        self.assertIn("2 wait: the tick's room for them is used", " ".join(p["groom_report"]))

    def test_a_part_is_groomed_like_any_item(self):
        part = tg.row(30, labels=["repo:app"], system=True, key=f"parts/{tp.uid(21)}/app", parent=21)
        other = tg.row(31, system=True, key="schedule/brief/1/1", labels=["repo:app"])
        p = self.plan(part, other)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-30"], "the part is promoted; the system's own proposal is not")

    def test_only_the_leads_checked_parts_are_written_down_with_a_parts_key(self):
        made = splitparts.items({"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "labels": [], "priority": "high"}, parts(),
                                groom.parse_text("t", tg.GOOD))[0]
        self.assertIn("source=lead:parts", trackeritems.comment("plane", "lead:parts", 1, made, "n"))
        for source in ("schedule:founders-brief", "ghost", "lead:unstick", "coordinator:builder"):
            with self.assertRaises(ValueError, msg=source):
                trackeritems.comment("plane", source, 1, made, "n")
        forged = trackeritems.comment("plane", "lead:parts", fx.TICK_RUN, made, "n").replace("source=lead:parts", "source=ghost")
        self.assertEqual(trackeritems.lines([fx.comment(forged, user=fx.ACTIONS_BOT, at=fx.ago(hours=1))], fx.ACTIONS_BOT), [],
                         "a line of another source is no line")

    # -- closing an item once every part is done

    def split_filed(self):
        """The Tracker ledger's lines for ACME-21's two parts."""
        made = splitparts.items({"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "labels": [], "priority": "high"}, parts(),
                                groom.parse_text("t", tg.GOOD))
        return [fx.comment(trackeritems.comment("plane", "lead:parts", fx.TICK_RUN, m, "n"), user=fx.ACTIONS_BOT, at=fx.ago(days=2)) for m in made]

    def closed(self, repo, n, group="completed"):
        return {"id": tp.uid(n), "ref": f"ACME-{n}", "key": f"parts/{tp.uid(21)}/{repo}", "parent": 21, "group": group, "updated_at": fx.ago(hours=1)}

    def closing(self, p) -> list:
        return [u for u in p["plane_updates"] if u["key"].startswith(("partsdone/", "partscancelled/"))]

    def test_every_part_done_closes_the_item_with_its_parts_and_pull_requests(self):
        self.ledger(tp.ledger_line(repo="app", issue=601, n=31))
        self.gh.closed_pull_map["app"] = [dict(fx.pull(77, 601), state="closed", merged_at=fx.ago(hours=2))]
        p = self.plan(multi(), tracker=self.split_filed(), parts_closed=[self.closed("app", 31), self.closed("site", 32)])
        (done,) = self.closing(p)
        self.assertEqual((done["key"], done["item"], done["state"]), (f"partsdone/{tp.uid(21)}", tp.uid(21), "group:completed"))
        self.assertIn("ACME-31 in `app`: app#77", done["text"])
        self.assertIn("ACME-32 in `site`: done in Plane", done["text"])
        self.assertEqual([link["title"] for link in done["links"]], ["Pull request: app#77"])
        self.assertIn("Items the lead split: 1 closed, every part done (ACME-21)", " ".join(p["groom_report"]))

    def test_one_part_open_or_not_listed_keeps_it_open(self):
        open_part = tg.row(32, labels=["repo:site"], system=True, key=f"parts/{tp.uid(21)}/site", parent=21)
        p = self.plan(multi(), open_part, tracker=self.split_filed(), parts_closed=[self.closed("app", 31)])
        self.assertEqual(self.closing(p), [])
        p = self.plan(multi(), tracker=self.split_filed(), parts_closed=[self.closed("app", 31)])
        self.assertEqual(self.closing(p), [], "a part not listed yet")

    def test_a_cancelled_part_keeps_it_open_and_says_so_once(self):
        p = self.plan(multi(), tracker=self.split_filed(), parts_closed=[self.closed("app", 31), self.closed("site", 32, "cancelled")])
        (said,) = self.closing(p)
        self.assertEqual((said["key"], said["state"]), (f"partscancelled/{tp.uid(21)}", ""))
        self.assertIn("ACME-32 was cancelled", said["text"])

    def test_an_item_with_a_child_that_is_not_its_part_is_left_alone(self):
        other = tg.row(40, labels=["repo:app"], parent=21)
        p = self.plan(multi(), other, tracker=self.split_filed(), parts_closed=[self.closed("app", 31), self.closed("site", 32)])
        self.assertEqual(self.closing(p), [])

    def test_an_older_broker_closes_nothing(self):
        self.assertEqual(self.closing(self.plan(multi(), tracker=self.split_filed())), [])

    def test_labels_carried_and_the_shape_of_an_item(self):
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "priority": "bogus",
               "labels": ["repo:app", "repo:site", "queued", "agent-filed", "ghost-ready", "for:lead", "board:todo", "engine"]}
        made = splitparts.items(row, parts(), groom.parse_text("t", tg.GOOD))
        self.assertEqual(made[0]["labels"], ["repo:app", "board:todo", "engine"])
        self.assertEqual(made[0]["fields"]["priority"], "none")
        self.assertEqual(splitparts.repos_of(["repo:b", "Repo:a", "repo:b", "x"]), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
