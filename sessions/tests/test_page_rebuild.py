"""An agent's rebuild keeps what people changed (docs/pages.md, "Widget by
widget"; EXAMPLE-616): a ghost's or VECTOR's save with no `base` builds on its
own last version of the page (in this run, else at all), so a job that
rebuilds its page every run lands only the widgets it changed since, and a
person's edit to a note in between stands, the agent's words for that note
set aside beside it. A person's change stands over a ghost's as over
VECTOR's. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_pages as TP  # noqa: E402


def note(wid, text):
    return {"id": wid, "kind": "note", "title": wid.title(), "options": {"text": text}}


@unittest.skipUnless(TP.DSN, "SESSIONS_TEST_DSN is not set")
class Rebuild(TP.PagesTest):
    """On test_pages' company; only the tests below run here (load_tests)."""

    def ghost_save(self, key, widgets, run, name="overnight-rebuild"):
        body = {"schema": 1, "key": key, "name": name, "title": "Overnight", "by": "ghost", "because": "a test page", "widgets": widgets}
        return self.writer_call("/v1/ghost/page", body, run=run, as_="ghost")

    def test_a_rebuild_keeps_the_owners_note(self):
        status, made = self.ghost_save("rb-1", [note("plan", "The ghost's plan."), note("night", "Two merged.")], "501.1")
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        # The owner rewrites the plan note on the live view.
        status, edited = self.send("POST", "/v1/t/bromigos/pages", {"schema": 1, "key": TP.key(611), "page": pid, "base": 1, "title": "Overnight",
                                                                   "widgets": [note("plan", "The owner's own plan."), note("night", "Two merged.")]})
        self.assertEqual((status, edited.get("version")), (200, 2), edited)
        # The job's next run rebuilds the whole page, a new run and no base: its words for the plan give way; the night note it changed lands.
        status, rebuilt = self.ghost_save("rb-2", [note("plan", "The ghost's new plan."), note("night", "Three merged.")], "502.1")
        self.assertEqual(status, 200, rebuilt)
        self.assertEqual(rebuilt.get("kept"), ["plan"], rebuilt)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=TP.READ)
        by = {w["id"]: w for w in page["widgets"]}
        self.assertEqual((by["plan"]["options"]["text"], by["night"]["options"]["text"]), ("The owner's own plan.", "Three merged."))
        self.assertEqual(by["plan"]["set_aside"]["by"]["kind"], "ghost", "the ghost's words for it set aside, never lost")

    def test_a_person_over_a_ghost(self):
        status, made = self.ghost_save("rb-3", [note("plan", "One."), note("night", "A.")], "503.1", name="overnight-person")
        pid = made["page_id"]
        self.ghost_save("rb-4", [note("plan", "Two."), note("night", "A.")], "503.1", name="overnight-person")
        status, edited = self.send("POST", "/v1/t/bromigos/pages", {"schema": 1, "key": TP.key(612), "page": pid, "base": 1, "title": "Overnight",
                                                                   "widgets": [note("plan", "Mine."), note("night", "A.")]})
        self.assertEqual(status, 200, edited)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", scp=TP.READ)
        self.assertEqual({w["id"]: w for w in page["widgets"]}["plan"]["options"]["text"], "Mine.", "a person's change stands over a ghost's")


def load_tests(loader, tests, pattern):
    """This file's own tests, not the page tests it builds on (those run in test_pages)."""
    suite = unittest.TestSuite()
    suite.addTests(Rebuild(name) for name in sorted(n for n in vars(Rebuild) if n.startswith("test_")))
    return suite


if __name__ == "__main__":
    unittest.main()
