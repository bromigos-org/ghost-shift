"""A channel's shared items (docs/sessions.md, "A channel's shared items";
ticket 570, for the Files tab): the pages posted in a line's channel, the
tickets, pull requests and calls its work posts link, and the addresses
people's messages carry; each once, newest first, by whom in names; the kind
filter; an owners' line for owners alone; an owners' page, attached or linked, for owners alone. Needs a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_channels as C  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, VIEWER  # noqa: E402


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Shared(C.ChannelsTest):
    """On test_channels' company, lines and pages; only the tests below run here (load_tests)."""

    def shared(self, query="", sub=None, line=C.LINE):
        return self.send("GET", f"/v1/t/bromigos/lines/{line}/shared{query}", sub=sub or C.OWNER, scp=C.READ)

    def test_a_lines_files(self):
        # A ghost posts the members' page into the line; a member's message carries an address; the tick's work post links a ticket and its PR.
        self.assertEqual(self.grant("/v1/ghost/post", {"key": "s1", "target": {"kind": "line", "line": C.LINE}, "text": "The overnight page.",
                                                       "attachments": [{"kind": "page", "page": self.page}]}, self.ghost_anchor, "ghost")[0], 200)
        self.assertEqual(self.message(701, {"kind": "line", "line": C.LINE}, sub=MEMBER, links=["https://example.org/spec"])[0], 202)
        status, answer = self.writer.handle("POST", "/v1/work-posts", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                            "192.0.2.5", json.dumps({"schema": 1, "posts": [
                                                {"key": "w-701", "by": {"kind": "ghost", "ghost": "fandroid"}, "kind": "pr", "thread": "app#7", "line": C.LINE,
                                                 "text": "Opened the pull request.",
                                                 "links": [{"kind": "pr", "href": "https://github.com/acme/app/pull/3", "title": "Fix the parser"},
                                                           {"kind": "ticket", "href": "https://github.com/acme/app/issues/7", "title": "Parser fails on empty input"},
                                                           {"kind": "diff", "href": "https://github.com/acme/app/pull/3/files", "title": "The diff"}]}]}).encode())[:2]
        self.assertEqual(status, 200, answer)
        status, found = self.shared()
        self.assertEqual(status, 200, found)
        kinds = [(i["kind"], i["title"]) for i in found["items"]]
        self.assertIn(("page", "Overnight"), kinds)
        self.assertIn(("link", "example.org/spec"), kinds)
        self.assertIn(("pull_request", "Fix the parser"), kinds)
        self.assertIn(("ticket", "Parser fails on empty input"), kinds)
        self.assertNotIn("The diff", json.dumps(found), "the work's own diff is not a shared item")
        times = [i["at"] for i in found["items"]]
        self.assertEqual(times, sorted(times, reverse=True), "newest first")
        page = next(i for i in found["items"] if i["kind"] == "page")
        self.assertEqual((page["by"]["kind"], page["open"]), ("ghost", {"page_id": self.page}))
        link = next(i for i in found["items"] if i["kind"] == "link")
        self.assertEqual(link["by"]["kind"], "person")
        self.assertNotIn("sub", json.dumps(link["by"]), "names, never ids")
        status, only = self.shared("?kind=page")
        self.assertEqual({i["kind"] for i in only["items"]}, {"page"})
        self.assertEqual(self.shared("?kind=nope")[0], 400)
        self.assertEqual(self.shared(sub=VIEWER)[0], 403)

    def test_an_owners_page_never_reaches_a_member(self):
        """An owners' page in a members' line: by attachment and by a work post's page link,
        the owner sees each with who shared it, when and what opens it; a member sees neither, not even its title."""
        # By attachment: a post carries only members' pages (test_channels), so a members' page is posted, beside the members' Overnight,
        # and an owner then narrows it to owners.
        attached = self.make_page(910, "Payroll", "members")
        status, posted = self.grant("/v1/ghost/post", {"key": "s-owners-1", "target": {"kind": "line", "line": C.LINE}, "text": "Payroll and the overnight page.",
                                                       "attachments": [{"kind": "page", "page": attached}, {"kind": "page", "page": self.page}]}, self.ghost_anchor, "ghost")
        self.assertEqual((status, posted.get("status")), (200, "posted"), posted)
        narrowed = {"schema": 1, "key": C.key(911), "page": attached, "name": "payroll", "title": "Payroll", "audience": "owners",
                    "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "A note."}}]}
        status, answer = self.send("POST", "/v1/t/bromigos/pages", narrowed)
        self.assertEqual(status, 200, answer)
        # By a page link: the tick's work post links the owners' page (cls.owners_page, "Runway") into the same line.
        status, answer = self.writer.handle("POST", "/v1/work-posts", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                            "192.0.2.5", json.dumps({"schema": 1, "posts": [
                                                {"key": "w-owners-1", "by": {"kind": "ghost", "ghost": "fandroid"}, "kind": "pr", "thread": "app#8", "line": C.LINE,
                                                 "text": "Linked the runway.",
                                                 "links": [{"kind": "page", "href": f"/c/bromigos/pages/{self.owners_page}", "title": "Runway"}]}]}).encode())[:2]
        self.assertEqual(status, 200, answer)

        status, owner = self.shared("?kind=page")
        self.assertEqual(status, 200, owner)
        pages = {i["open"]["page_id"]: i for i in owner["items"]}
        for pid, title, by in ((attached, "Payroll", {"kind": "ghost", "name": S.ghost_name("builder")}),
                               (self.owners_page, "Runway", {"kind": "ghost", "name": S.ghost_name("fandroid")})):
            self.assertIn(pid, pages, f"the owner sees {title}")
            item = pages[pid]
            self.assertEqual((item["kind"], item["title"], item["by"], item["open"]), ("page", title, by, {"page_id": pid}), "who shared it, by name")
            self.assertTrue(S.datetime.fromisoformat(item["at"].replace("Z", "+00:00")), "when it was shared")

        for query in ("", "?kind=page"):
            status, member = self.shared(query, sub=MEMBER)
            self.assertEqual(status, 200, member)
            words = json.dumps(member)
            for pid, title in ((attached, "Payroll"), (self.owners_page, "Runway")):
                self.assertNotIn(pid, words, f"a member never sees the owners' page {title}")
                self.assertNotIn(title, words, f"not even the title {title}")
            self.assertIn(self.page, [i["open"].get("page_id") for i in member["items"]], "the members' page posted beside it still shows")

    def test_an_owners_line_for_owners_alone(self):
        self.assertEqual(self.shared(sub=MEMBER, line=C.SECRET_LINE)[0], 404)
        self.assertEqual(self.shared(line=C.SECRET_LINE)[0], 200)


def load_tests(loader, tests, pattern):
    """This file's own tests, not the channel tests it builds on (those run in test_channels)."""
    suite = unittest.TestSuite()
    suite.addTests(Shared(name) for name in sorted(n for n in vars(Shared) if n.startswith("test_")))
    return suite


if __name__ == "__main__":
    unittest.main()
