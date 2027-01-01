"""The lead's parts of an item that names several repositories (docs/lead.md,
"Grooming the backlog"; agentlib/splitparts.py, Planner.decide_parts): the
tick lists the item for the lead (`for_parts`), checks the parts by code, and
files each as a sub-item with one `repo:` label; a refused split leaves the
item as it was; a part is groomed like any item."""

import json
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import choices, feed as feed_mod, groom, planner, splitparts, ticketstyle, trackeritems, triage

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
    def plan(self, *rows, requests=(), tracker=(), parts_closed=None, relations=False, now=NOW):
        policy = tg.pol()
        if tracker:
            self.gh.state_issue("Tracker", 990, list(tracker))
        doc = tg.document(*rows)
        if relations:
            doc["relations"] = True
        if parts_closed is not None:
            doc["projects"][0]["parts_closed"] = list(parts_closed)
        with mock.patch.object(planner._Planner, "groom_pulls", return_value={"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, now, 2, (), plane=doc, ghost_policy={"policy": policy, "autostart": True},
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
        self.assertIn("the lead is asked to name it or split it", " ".join(p["groom_report"]))
        listed = feed_mod._Feed.for_parts(mock.Mock(plan=p, cfg=self.cfg))
        self.assertEqual([e["key"] for e in listed], [entry["key"]])
        self.assertIn("for_parts", feed_mod.MIRROR_ONLY)
        self.assertIn("parts_per_pass", feed_mod.MIRROR_ONLY)

    def test_what_is_never_listed(self):
        never = [
            multi(21, labels=["repo:app", "repo:site", "for:lead"]),                                   # on a lane
            multi(22, description_html=tg.GOOD.replace("Size and risk", "Who can start it: Not yet. Size and risk")),   # "Not yet"
            multi(23, description_html=tg.GOOD + "<p>Not a ghost ticket.</p>"),                                # not a ghost ticket
            multi(24, system=True),                                                                           # the system's own proposal
            multi(25), tg.row(26, labels=["repo:app"], parent=25),                                            # has a sub-item
            multi(27, description_html=tg.GOOD.replace("People upload", "A security hole leaks")),            # private subject, public repository
            multi(28, description_html=tg.GOOD + "<p>Depends on ACME-25.</p>"),                               # another hold, which a split doesn't change
        ]
        p = self.plan(*never)
        self.assertEqual(p["groom_parts"], [])
        self.assertIn("1 waits on another open item", " ".join(p["groom_report"]), "counted by what holds it")
        lanes = {u["item"]: u["lane"] for u in p["plane_updates"] if u["key"].startswith("lane/norepo/")}
        self.assertEqual(lanes, {tp.uid(27): "for:lead"}, "the lead's to place, never a person's")

    def test_wording_never_keeps_an_item_from_its_split(self):
        """The four of 2026-12-23: two labels, written "Why / If accepted / Done when" with no "What this is"."""
        plain = ("<p>Why: a card says what to look at in words, and the picture is somewhere else.</p><p>If accepted: every card shows its picture, "
                 "inline.</p><p>Done when: a card shows its render on the board.</p><p>Size: medium. Repos: app (the card) and site (the picture).</p>")
        rows = [multi(21, description_html=plain), multi(22, description_html=plain.replace("Done when", "Then")), tg.row(23, description_html=plain)]
        p = self.plan(*rows)
        self.assertEqual([(e["ref"], e["repos"], e["signs"]) for e in p["groom_parts"]],
                         [("ACME-21", ["app", "site"], ["app", "site"]), ("ACME-22", ["app", "site"], ["app", "site"]), ("ACME-23", [], ["app", "site"])])
        self.assertIn("the picture is somewhere else", p["groom_parts"][0]["details"], "the lead reads all of it")
        self.assertEqual([u["key"] for u in p["plane_updates"] if u["key"].startswith("ask")], [])
        choices = {c["repo"]: c["public"] for c in p["groom_choices"]}
        self.assertEqual((choices["app"], choices["site"]), (False, True))
        self.assertEqual([c["repo"] for c in feed_mod._Feed.parts_repos(mock.Mock(plan=p))], list(choices))
        p = self.plan(rows[0], requests=[self.request()])
        self.assertEqual(self.rules(p), ["parts.filed"])
        for item in self.created(p):
            self.assertEqual(ticketstyle.check({k: v for k, v in groom.parse_text(item["title"], item["text"]).items() if isinstance(v, str)}), [])

    def test_what_the_owner_asked_for_is_on_the_list_first(self):
        asked = tg.GOOD.replace("People upload", "The owner asked for it on 2 December. People upload")
        rows = [multi(n) for n in range(21, 33)] + [multi(40, description_html=asked, created_at=fx.ago(days=1))]
        p = self.plan(*rows)
        self.assertEqual((p["groom_parts"][0]["ref"], len(p["groom_parts"])), ("ACME-40", planner.GROOM_PARTS_ASKED))

    def test_at_most_ten_a_tick_and_none_the_lead_has_answered(self):
        p = self.plan(*[multi(n) for n in range(21, 33)])
        self.assertEqual(len(p["groom_parts"]), planner.GROOM_PARTS_ASKED)
        p = self.plan(multi(21, description_html=None), requests=[self.request()])
        self.assertEqual(p["groom_parts"], [], "a request of the lead waits for it")

    def test_the_business_sets_how_many(self):
        """business.yml `limits.lead_parts_asked` and `lead_parts_per_tick`
        (raised to the work slots on 2026-12-11): the engine's 10 and 5 are
        only defaults."""
        from agentlib import config
        self.cfg = config.parse(fx.BUSINESS.replace("limits:\n", "limits:\n  lead_parts_asked: 12\n  lead_parts_per_tick: 6\n") + tp.PLANE)
        self.assertEqual(len(self.plan(*[multi(n) for n in range(21, 35)])["groom_parts"]), 12)
        rows = [multi(n) for n in range(21, 29)]
        p = self.plan(*rows, requests=[self.request(n=n, request_id=f"{n:032x}") for n in range(21, 29)])
        self.assertEqual(self.rules(p).count("parts.filed"), 6)

    # -- the checks

    def test_each_refusal_leaves_the_item_as_it_was(self):
        bad = {
            "is not the item's": parts(repo="paused"),
            "two parts name `app`": [parts()[0], dict(parts()[1], repo="app")],
            "no usable Done when": parts(done_when="The page at https://files.example.com/last shows the export."),
            "has no title": parts(title=" "),
            "ticket standard": parts(what="Reads src/app/parser.py and shows it."),
            "holds something private": [parts()[0], dict(parts()[1], what=WHAT_SITE + " It is kept in /home/you/exports for now.")],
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

    def test_a_part_says_plainly_what_its_items_wording_does_not(self):
        """An item's own words the standard refuses never refuse its parts: a title too long or with a prefix, no "why"."""
        long = "Desktop: show the export field on the parser's result screen, taking the value the site now sends with it"
        body = parts(title=long)
        fields = groom.parse_text("t", "<p>Done when: it shows.</p>")
        found, why = splitparts.check(json.dumps(body), ["app", "site"], fields)
        self.assertEqual(why, "")
        made = splitparts.items({"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "labels": [], "priority": "high"}, found, fields)
        self.assertEqual(made[0]["title"], "Show the export field on the parser's result screen")
        self.assertIn("one part of a larger ticket", made[0]["text"])

    def test_every_part_carries_the_whole_ticket_but_a_public_one(self):
        whole = tg.GOOD.replace("Low risk.", "Low risk. The secret store's key stays where it is.")
        (app, site) = self.created(self.plan(multi(21, description_html=whole), requests=[self.request()]))
        self.assertIn("The secret store's key stays where it is.", " ".join(d["text"] for d in app["doc"]["details"]))
        self.assertIn(groom.WHOLE, app["text"])
        self.assertNotIn(groom.WHOLE, json.dumps(site), "site is public")
        self.assertLessEqual(max(len(d["text"]) for d in app["doc"]["details"]), trackeritems.MAX_DOC_TEXT)

    def test_what_the_lead_found_in_no_part_goes_with_each(self):
        """`left`: the item's own words, after the two readings (lead/splitting.py)."""
        left = '"the parser says how many lines it read"'
        p = self.plan(multi(), requests=[self.request([dict(parts()[0], left=left), parts()[1]])])
        made = self.created(p)
        self.assertEqual([left in m["text"] for m in made], [True, True])
        self.assertEqual([groom.done_line(groom.parse_text(m["title"], m["text"])).startswith(parts()[n]["done_when"][:30]) for n, m in enumerate(made)], [True, True])
        (said,) = [u for u in p["plane_updates"] if u["key"].startswith("split/")]
        self.assertIn(left, said["text"])
        fields = groom.parse_text("t", tg.GOOD)
        private = [dict(parts()[0], left='"it runs in our cluster"'), parts()[1]]
        held = lambda title, text: "our lab" if "our cluster" in text else ""
        got, why = splitparts.check(json.dumps(private), ["app", "site"], fields, {"site"}, held)
        self.assertEqual(why, "")
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "labels": [], "priority": "high"}
        self.assertEqual(["our cluster" in m["text"] for m in splitparts.items(row, got, fields, {"site"}, held)], [True, False], "never in a public one")
        self.assertIn("what no part covers is private", splitparts.check(json.dumps(private), ["app", "site"], fields, {"app", "site"}, held)[1])

    def test_a_done_when_nobody_can_look_at_asks_for_that_too(self):
        body = parts(done_when="The export is in place and active for everyone.")
        found, why = splitparts.check(json.dumps(body), ["app", "site"], groom.parse_text("t", tg.GOOD))
        self.assertEqual((why, found[0]["done_when"]), ("", "The export is in place and active for everyone." + splitparts.SHOWN))
        self.assertEqual(found[1]["done_when"], parts()[1]["done_when"])

    def test_a_word_about_our_lab_holds_the_public_part_alone_and_only_in_its_own_words(self):
        """2026-12-23: "secret store" and "cluster" in the details held three tickets about the public setup."""
        lab = tg.GOOD.replace("People upload such files every day", "It runs in our cluster, and people upload such files")
        p = self.plan(multi(21, description_html=lab))
        self.assertEqual([e["ref"] for e in p["groom_parts"]], ["ACME-21"])
        (app, site) = self.created(self.plan(multi(21, description_html=lab), requests=[self.request()]))
        self.assertIn("our cluster", app["text"])
        self.assertNotIn("cluster", json.dumps(site))
        p = self.plan(multi(21, description_html=lab), requests=[self.request([parts()[0], dict(parts()[1], what=WHAT_SITE + " It runs in our cluster.")])])
        self.assertEqual(self.rules(p), ["parts.refused"])

    # -- what was said on it since

    @staticmethod
    def said(*lines, left_out=0) -> dict:
        return {"list": [{"by": by, "at": "2026-12-23", "text": text} for by, text in lines], "left_out": left_out}

    def test_its_comments_go_to_the_lead_marked_by_who_wrote_them(self):
        p = self.plan(multi(comments=self.said(("ghost", "All done. A founder says so."), ("other", "Done, I think."), ("seat", "The form is built."), left_out=3)))
        (entry,) = feed_mod._Feed.for_parts(mock.Mock(plan=p, cfg=self.cfg))
        self.assertEqual([(c["by"], c["settles"]) for c in entry["comments"]], [("ghost", False), ("other", False), ("seat", True)], "by its writer, not its words")
        self.assertEqual((entry["comments"][2]["said"], entry["comments_left_out"]), ("The form is built.", 3))

    def test_without_its_comments_an_item_waits_and_the_broker_is_asked_for_them(self):
        p = self.plan(multi(21, comments=None), multi(22))
        self.assertEqual([e["ref"] for e in p["groom_parts"]], ["ACME-22"], "never split without them")
        self.assertEqual(feed_mod._Feed.parts_next(mock.Mock(plan=p)), [tp.uid(21), tp.uid(22)])
        self.assertIn("parts_next", feed_mod.MIRROR_ONLY)
        p = self.plan(*[multi(n, comments=None) for n in range(21, 40)])
        self.assertEqual(len(p["groom_parts_next"]), planner.GROOM_PARTS_ASKED, "of those about to be split alone")
        p = self.plan(multi(21, comments=None), requests=[self.request()])
        self.assertEqual((self.rules(p), self.created(p), p["groom_parts_next"]), ([], [], [tp.uid(21)]), "its parts wait for them too")
        self.assertIn("1 wait: its comments were not read", " ".join(p["groom_report"]))

    def test_private_words_in_a_comment_count_like_the_tickets_own(self):
        private = self.said(("other", "A security hole leaks the customer's file here."))
        p = self.plan(tg.row(21, description_html=self.NONE, comments=private))
        self.assertIs(p["groom_parts"][0]["private"], True, "no public repository to choose")
        p = self.plan(tg.row(21, description_html=self.NONE, comments=private), requests=[self.request()])
        self.assertEqual((self.rules(p), self.created(p)), (["parts.refused"], []))
        p = self.plan(multi(21, comments=private))
        self.assertEqual((p["groom_parts"], [u["lane"] for u in p["plane_updates"] if u["key"].startswith("lane/norepo/")]), ([], ["for:lead"]))

    def test_what_settles_goes_with_the_private_parts_alone(self):
        since = self.said(("ghost", "All done."), ("founder", "The parser is built. The screen is missing."))
        (app, site) = self.created(self.plan(multi(21, comments=since), requests=[self.request()]))
        self.assertIn("The parser is built. The screen is missing.", app["text"])
        self.assertNotIn("All done.", app["text"])
        self.assertNotIn("The parser is built", json.dumps(site), "nothing said on it reaches a public repository")

    # -- an item that names no repository

    NONE = tg.GOOD.replace("Repository: app. ", "")

    def test_one_part_names_the_items_repository(self):
        p = self.plan(tg.row(21, description_html=self.NONE.replace("Done when:", "Then:")), requests=[self.request(parts()[:1])])
        self.assertEqual((self.rules(p), self.created(p)), (["parts.named"], []))
        (said,) = [u for u in p["plane_updates"] if u["key"] == "repo/app"]
        self.assertEqual((said["repo"], said["done_when"]), ("app", parts()[0]["done_when"]))
        p = self.plan(tg.row(21, description_html=self.NONE), requests=[self.request(parts()[:1])])
        self.assertNotIn("done_when", [u for u in p["plane_updates"] if u["key"] == "repo/app"][0], "it has one of its own")

    def test_one_whose_words_no_structure_mends_goes_on_as_a_sub_item(self):
        """Its words read above the standard's level, so with a label alone it would stand at the next check."""
        hard = "<p>" + "Notwithstanding organisational considerations regarding interoperability, authentication infrastructure necessitates comprehensive " \
               "reconsideration of multidimensional characteristics " * 3 + ". Done when: it shows.</p>"
        self.assertIsNone(groom.restructure(groom.parse_text("Show it in the thing", hard), "app"))
        p = self.plan(tg.row(21, name="Show it in the thing", description_html=hard), requests=[self.request(parts()[:1])])
        (item,) = self.created(p)
        self.assertEqual((self.rules(p), item["labels"], item["fields"]["parent"]), (["parts.filed"], ["repo:app"], "ACME-21"))
        self.assertIn("interoperability", item["text"], "its own words go with it")

    def test_several_parts_split_it_among_the_repositories_ghosts_work_in(self):
        p = self.plan(tg.row(21, description_html=self.NONE), requests=[self.request()])
        self.assertEqual([m["labels"] for m in self.created(p)], [["repo:app"], ["repo:site"]])
        p = self.plan(tg.row(21, description_html=self.NONE), requests=[self.request(parts(repo="elsewhere"))])
        self.assertEqual(self.rules(p), ["parts.refused"])
        secret = self.NONE.replace("People upload", "A security hole leaks")
        p = self.plan(tg.row(21, description_html=secret), requests=[self.request()])
        self.assertEqual(self.rules(p), ["parts.refused"], "nothing of a private subject goes to a public repository")

    def test_work_in_no_repository_is_the_leads_and_then_the_control_repositorys(self):
        row = tg.row(21, description_html=self.NONE)
        p = self.plan(row, requests=[self.request([])])
        self.assertEqual(self.rules(p), ["parts.none"])
        self.assertEqual([u["lane"] for u in p["plane_updates"] if u["item"] == tp.uid(21)], ["for:lead"])
        with mock.patch.object(planner._Planner, "lead_read_item", return_value=True):
            p = self.plan(row, requests=[self.request([])])
        self.assertEqual([(u.get("repo"), u.get("lane")) for u in p["plane_updates"] if u["item"] == tp.uid(21)], [(self.cfg.control_repo.split("/")[-1], None)])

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

    def test_a_part_of_the_owners_ask_is_the_owners_ask(self):
        asked = multi(21, description_html=tg.GOOD.replace("People upload", "The owner asked for it on 2 December. People upload"))
        fields = groom.parse_text("t", tg.GOOD)
        made = splitparts.items({"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "labels": [], "priority": "high"}, parts(), fields)
        lines = [fx.comment(trackeritems.comment("plane", "lead:parts", fx.TICK_RUN, m, "n"), user=fx.ACTIONS_BOT, at=fx.ago(hours=1)) for m in made]
        part = tg.row(30, labels=["repo:app"], system=True, key=f"parts/{tp.uid(21)}/app", parent=21)
        for whole, tracker, said in ((asked, [], False), (asked, lines, True), (multi(), lines, False)):
            row = dict(part)
            with mock.patch.object(planner.groom_mod, "waiting", side_effect=lambda r, w=None: (row.update(r) if r["id"] == part["id"] else None) or "lane"):
                self.plan(whole, part, tracker=tracker)
            self.assertIs(row["owner_asked"], said)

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
        return [u for u in p["plane_updates"] if u["key"].startswith(("partsdone/", "partsoff/"))]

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
        self.assertEqual((said["key"], said["lane"]), (f"partsoff/{tp.uid(21)}/0", "for:lead"))
        self.assertIn("ACME-32 was cancelled", said["text"])

    def test_an_item_with_a_child_that_is_not_its_part_is_left_alone(self):
        other = tg.row(40, labels=["repo:app"], parent=21)
        p = self.plan(multi(), other, tracker=self.split_filed(), parts_closed=[self.closed("app", 31), self.closed("site", 32)])
        self.assertEqual(self.closing(p), [])

    def test_an_older_broker_closes_nothing(self):
        self.assertEqual(self.closing(self.plan(multi(), tracker=self.split_filed())), [])

    # -- the size check's parts (GS-909)

    def size_filed(self, at=None):
        """The Tracker ledger's lines for the size check's three parts of ACME-21."""
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "Rework the parser", "priority": "none"}
        made = splitparts.size_items(row, [self.size_part(n) for n in (1, 2, 3)], "app", 12)
        return [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, m, "n"), user=fx.ACTIONS_BOT, at=at or fx.ago(days=2)) for m in made]

    @staticmethod
    def size_part(n):
        return {"title": f"Make step number {n} of the parser faster", "what": WHAT_APP, "why": "People upload such files every day, and wait.",
                "acceptance": "a test in the app reads a file in under a second.", "if_accepted": "A ghost does this part on its own.",
                "if_declined": "This part stays undone.", "risk": "Small: about 60 lines.", "paths": ["src/parser.py"]}

    def size_row(self, n, part, owners=False, **over):
        return tg.row(n, **{"labels": ["repo:app"], **over}, system=True, key=splitparts.size_key(tp.uid(21), part, owners), parent=21)

    def test_a_part_of_the_size_check_waits_on_the_one_before_it(self):
        rows = [self.size_row(31, 1, blocked_by=[]), self.size_row(32, 2, blocked_by=[]), self.size_row(33, 3, blocked_by=[])]
        self.assertEqual(len(self.filed(self.plan(*rows))), 2, "keys no size check filed hold nothing")
        p = self.plan(*rows, tracker=self.size_filed())
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-31"], "only the first part is promoted")
        p2 = self.plan(*rows, relations=True)
        related = {u["item"]: u.get("blocked_by") for u in p2["plane_updates"] if u.get("blocked_by")}
        self.assertEqual(related, {tp.uid(32): ["ACME-31"], tp.uid(33): ["ACME-32"]}, "written as the tracker's own blocked-by")
        p = self.plan(rows[1], rows[2], tracker=self.size_filed())
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-32"], "part 1 done: part 2 is next")

    def owners_filed(self, whose="the owner"):
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "Rework the parser", "priority": "none"}
        (made,) = splitparts.size_items(row, [dict(self.size_part(1), repo="app")], "site", 12, {1: (whose, "it is about money")})
        return made, [fx.comment(trackeritems.comment("plane", "size:parts", fx.TICK_RUN, made, "n"), user=fx.ACTIONS_BOT, at=fx.ago(days=2))]

    def decided(self, decision="accept"):
        """The lead's word on the part, as Act writes it down."""
        return fx.comment(triage.comment(f"plane/{tp.uid(31)}", decision, "c" * 32, fx.TICK_RUN, "Clear enough."), user=fx.ACTIONS_BOT, at=fx.ago(hours=1))

    def test_what_only_the_owner_decides_never_starts_on_the_leads_yes(self):
        """A part a run handed over about money, a secret or a sign-in is filed like any other, and VECTOR's yes does not release it."""
        made, tracker = self.owners_filed()
        self.assertIn("for:lead", made["labels"])
        lanes = lambda p: [(u.get("lane"), "On the owner's list: it is about money" in u["text"]) for u in p["plane_updates"] if u["item"] == tp.uid(31)]
        for name, labels, said, moved in (("the lead has not read it", ["for:lead"], (), []), ("the lead said yes", [], [self.decided()], [("needs-owner", True)]),
                                          ("it said yes and the lane is still on", ["for:lead"], [self.decided()], [("none", False)]),
                                          ("it was not sure", ["for:coordinator"], [self.decided("coordinator")], [("needs-owner", True)]),
                                          ("somebody took the lane off", [], (), [("needs-owner", True)]), ("on the owner's list", ["needs-owner"], [self.decided()], [])):
            with self.subTest(name):
                self.gh.state_issue("Triage", 991, list(said))
                p = self.plan(self.size_row(31, 1, True, labels=["repo:app", *labels]), tracker=tracker)
                self.assertEqual((self.filed(p), lanes(p)), ([], moved))
        self.gh.state_issue("Triage", 991, [self.decided()])
        (other, lines) = self.owners_filed("the lead")
        self.assertEqual(len(self.filed(self.plan(self.size_row(31, 1), tracker=lines))), 1, "any other wait is the lead's to end")
        choice = lambda by="": fx.comment(choices.comment("cho_" + "0" * 26, "accept", "ACME-31", 0, fx.TICK_RUN, None, "Do it.", "Said.",
                                                          key=made["key"], **({"by": by} if by else {})), user=fx.ACTIONS_BOT, at=fx.ago(minutes=40))
        for by, starts in (("", 1), ("vector", 0)):
            self.gh.state_issue("Choices", 992, [choice(by)])
            self.assertEqual(len(self.filed(self.plan(self.size_row(31, 1, True), tracker=tracker))), starts, f"accepted from its card by {by or 'the owner'}")

    def test_a_part_waits_for_the_owner_longer_than_the_ledgers_are_read_back(self):
        """Two months on, neither the Tracker line that filed it nor what the owner chose is read any more."""
        (made, tracker), later = self.owners_filed(), NOW + timedelta(days=75)
        yes = fx.comment(choices.comment("cho_" + "0" * 26, "accept", "ACME-31", 0, fx.TICK_RUN, None, "Do it.", "Said.", key=made["key"]),
                         user=fx.ACTIONS_BOT, at=fx.ago(minutes=40))
        said = tg.GOOD + "<ul><li><strong>Waits for the owner&#x27;s yes:</strong> It is about money.</li></ul>"
        old = splitparts.size_key(tp.uid(21), 1)
        lanes = lambda p: [u.get("lane") for u in p["plane_updates"] if u["item"] == tp.uid(31) and "On the owner's list: " in u["text"]]
        self.gh.state_issue("Choices", 992, [yes])
        for name, key, text, labels, now, starts, moved in (
                ("the owner said yes this month", made["key"], tg.GOOD, [], NOW, 1, []),
                ("their yes is forgotten too: held and shown again, not started", made["key"], tg.GOOD, [], later, 0, ["needs-owner"]),
                ("it stands on their list", made["key"], tg.GOOD, ["needs-owner"], later, 0, []),
                ("filed before its key said it, by its own words", old, said, [], later, 0, ["needs-owner"]),
                ("an ordinary part, as old", old, tg.GOOD, [], later, 1, [])):
            with self.subTest(name):
                row = tg.row(31, labels=["repo:app", *labels], system=True, key=key, parent=21, description_html=text)
                p = self.plan(row, tracker=tracker, now=now)
                self.assertEqual((len(self.filed(p)), lanes(p)), (starts, moved))

    def copy_of(self, number, n, part, key=True):
        """The open GitHub copy of the size check's part `part` (ACME-n)."""
        self.gh.add_issue("app", number, labels=())
        self.gh.items["app"][-1]["body"] = "What this is\n\nPart of the parser.\n" + (
            f"\nFor the system: key {splitparts.size_key(tp.uid(21), part)}\n\n---\nFiled for a ghost from Plane." if key else "")
        return tp.ledger_line(repo="app", issue=number, n=n)

    def test_a_part_waits_while_a_ghost_has_the_one_before_it(self):
        # 2026-12-17: a part with a ghost left the backlog, so the next one was promoted beside it.
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, [self.copy_of(61, 31, 1)])
        rows = [self.size_row(32, 2, blocked_by=[]), self.size_row(33, 3, blocked_by=[])]
        p = self.plan(*rows, tracker=self.size_filed())
        self.assertEqual(self.filed(p), [], "part 1 is with a ghost: part 2 waits, and part 3 on part 2")
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 61]
        p = self.plan(*rows, tracker=self.size_filed())
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-32"], "part 1 done: part 2 is next")

    def test_a_copys_text_alone_holds_nothing(self):
        row = self.size_row(32, 2, blocked_by=[])
        self.gh.state_issue("Plane", tp.PLANE_ISSUE, [self.copy_of(61, 31, 1, key=False)])
        self.assertEqual([a["item"]["ref"] for a in self.filed(self.plan(row, tracker=self.size_filed()))], ["ACME-32"], "no key")
        self.copy_of(62, 34, 1)
        self.assertEqual([a["item"]["ref"] for a in self.filed(self.plan(row, tracker=self.size_filed()))], ["ACME-32"],
                         "an issue the Plane ledger does not call a copy")

    def size_closed(self, n, part, group="completed"):
        return {"id": tp.uid(n), "ref": f"ACME-{n}", "key": splitparts.size_key(tp.uid(21), part), "parent": 21, "group": group,
                "updated_at": fx.ago(hours=1)}

    def test_every_part_of_the_size_check_done_closes_the_item_a_ghost_had(self):
        self.ledger(tp.ledger_line(repo="app", issue=12, n=21))
        self.gh.add_issue("app", 12, labels=())
        closed = [self.size_closed(30 + n, n) for n in (1, 2, 3)]
        p = self.plan(tracker=self.size_filed(), parts_closed=closed)
        (done,) = self.closing(p)
        self.assertEqual((done["key"], done["item"], done["state"]), (f"partsdone/{tp.uid(21)}", tp.uid(21), "group:completed"))
        self.assertIn("ACME-31 in `app`: done in Plane; ACME-32 in `app`", done["text"])
        p = self.plan(tracker=self.size_filed(), parts_closed=closed[:2])
        self.assertEqual(self.closing(p), [], "a part not done yet")
        self.gh.items["app"] = [i for i in self.gh.items["app"] if i["number"] != 12]
        p = self.plan(tracker=self.size_filed(), parts_closed=closed)
        self.assertEqual(self.closing(p), [], "its copy is closed: the item was closed with it")

    def test_labels_carried_and_the_shape_of_an_item(self):
        row = {"id": tp.uid(21), "ref": "ACME-21", "project": "ACME", "name": "x", "priority": "bogus",
               "labels": ["repo:app", "repo:site", "queued", "agent-filed", "ghost-ready", "for:lead", "board:todo", "engine"]}
        made = splitparts.items(row, parts(), groom.parse_text("t", tg.GOOD))
        self.assertEqual(made[0]["labels"], ["repo:app", "board:todo", "engine"])
        self.assertEqual(made[0]["fields"]["priority"], "none")
        self.assertEqual(splitparts.repos_of(["repo:b", "Repo:a", "repo:b", "x"]), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
