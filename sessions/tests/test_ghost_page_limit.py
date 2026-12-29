"""How many pages a company's ghosts keep (docs/pages.md, "Ghosts and pages"): a ghost's new page past the
company's limit (`tenants.<slug>.ghost_pages_max`, 60 by default) is refused with `ghost_pages_full`; a person's new page
always saves, a ghost's next version of a page it has still lands, and a deleted page makes room. The page list says who
made each page (`made_by`). The first class needs no database, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import pages as P  # noqa: E402
import sessions as S  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from test_pages import READ  # noqa: E402
from test_sessions import DSN, MEMBER, fleet_event  # noqa: E402


def config_with(**tenant) -> S.Config:
    return S.parse_config(json.dumps({
        "tenants": {"bromigos": {"members": [{"sub": T.OWNER, "role": "owner"}], **tenant}},
        "writers": {"broker": {"profile": "relay", "token_file": "/writers/writer_broker", "tenants": ["bromigos"]}},
    }))


class GhostPagesConfig(unittest.TestCase):
    def test_the_limit_is_sixty_unless_the_company_sets_its_own(self):
        self.assertEqual(P.MAX_GHOST_PAGES, 60)
        self.assertEqual(config_with().tenants["bromigos"].ghost_pages_max, 60)
        self.assertEqual(config_with(ghost_pages_max=5).tenants["bromigos"].ghost_pages_max, 5)

    def test_anything_but_a_whole_number_from_1_to_5000_is_refused(self):
        for bad in (0, -1, 5001, True, "60", 2.5, None):
            with self.subTest(bad=bad), self.assertRaises(S.ConfigError):
                config_with(ghost_pages_max=bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class GhostPageLimit(T.DatabaseCase):
    send, writer_call = TP.PagesTest.send, TP.PagesTest.writer_call

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        cls.desk_anchor = "github:42#9302"
        for n in (9301, 9302, 9303):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=f"github:42#{n}")])
            assert status == 200, answer

    def ghost_save(self, n, name, anchor="github:42#9301"):
        body = {**TP.page_body(n, name=name, title=f"Ghost page {n}"), "by": "ghost"}
        return self.writer_call("/v1/ghost/page", body, anchor=anchor, run="81.1", as_="ghost")

    def test_the_61st_live_ghost_page_is_refused_and_a_persons_page_still_saves(self):
        # Pages a person and VECTOR made do not count against the ghosts' limit.
        status, person_page = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(1, name="founders-plan", title="Founders' plan"))
        self.assertEqual(status, 200, person_page)
        status, desk_page = self.writer_call("/v1/ghost/page", {**TP.page_body(2, name="desk-plan", title="Desk plan"), "by": "vector"})
        self.assertEqual(status, 200, desk_page)
        made = []
        for n in range(P.MAX_GHOST_PAGES):
            # Two ghosts' runs, each in its own session: the limit is the company's, not a session's.
            status, answer = self.ghost_save(100 + n, f"ghost-{n}", anchor="github:42#9301" if n % 2 else "github:42#9303")
            self.assertEqual(status, 200, answer)
            made.append(answer["page_id"])
        # The 61st live ghost-made page is refused, with its reason and the limit.
        status, refused = self.ghost_save(200, "ghost-61")
        self.assertEqual((status, refused["error"]["code"], refused["limit"]), (409, "ghost_pages_full", 60), refused)
        listed = self.send("GET", "/v1/t/bromigos/pages?limit=200", sub=MEMBER, scp=READ)[1]["pages"]
        self.assertEqual(sum(1 for p in listed if p["made_by"]["kind"] == "ghost"), 60)
        # A ghost's next version of a page it already has still lands.
        status, again = self.writer_call("/v1/ghost/page", {**TP.page_body(201, name="ghost-1", title="Ghost page 1, again"), "by": "ghost"},
                                         anchor="github:42#9301", run="82.1", as_="ghost")
        self.assertEqual((status, again.get("page_id"), again.get("version")), (200, made[1], 2), again)
        # A person's new page always saves, past the ghosts' limit; so does VECTOR's.
        status, saved = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(202, name="after-the-limit", title="After the limit"))
        self.assertEqual((status, saved.get("status")), (200, "saved"), saved)
        status, saved = self.writer_call("/v1/ghost/page", {**TP.page_body(203, name="desk-after", title="Desk after"), "by": "vector"})
        self.assertEqual((status, saved.get("status")), (200, "saved"), saved)
        # The page list carries who made each page, every row.
        listed = self.send("GET", "/v1/t/bromigos/pages?limit=200", sub=MEMBER, scp=READ)[1]["pages"]
        self.assertTrue(listed and all(isinstance(p.get("made_by"), dict) and p["made_by"].get("kind") for p in listed), listed[:3])
        by_page = {p["page_id"]: p["made_by"]["kind"] for p in listed}
        self.assertEqual((by_page[person_page["page_id"]], by_page[desk_page["page_id"]], by_page[made[0]]), ("person", "vector", "ghost"))
        # So does a ghost's own list.
        status, ghost_list = self.writer_call("/v1/ghost/pages", {}, anchor="github:42#9301", run="81.1", as_="ghost")
        self.assertEqual(status, 200, ghost_list)
        self.assertTrue(all(p["made_by"]["kind"] in ("person", "vector", "ghost") for p in ghost_list["pages"]))
        # A deleted ghost page is no longer live: it makes room for one more.
        status, deleted = self.send("POST", f"/v1/t/bromigos/pages/{made[0]}/delete", {"schema": 1})
        self.assertEqual(status, 200, deleted)
        status, answer = self.ghost_save(204, "ghost-61")
        self.assertEqual((status, answer.get("status")), (200, "saved"), answer)
        status, refused = self.ghost_save(205, "ghost-62")
        self.assertEqual((status, refused["error"]["code"]), (409, "ghost_pages_full"), refused)


if __name__ == "__main__":
    unittest.main()
