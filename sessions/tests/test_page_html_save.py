"""HTML warnings on the store's person and writer save routes, with real page versions."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from test_page_html_warnings import part  # noqa: E402


class HTMLSave(T.DatabaseCase):
    send, writer_call = TP.PagesTest.send, TP.PagesTest.writer_call

    def test_person_gets_advice_on_save_and_retry_but_not_in_the_version(self):
        path = "/v1/t/bromigos/pages"
        markup = '<img><input aria-labelledby="size"><span id="size"> </span>'
        body = TP.page_body(1, widgets=[part("tools", markup)])
        for number, outcome in ((1, "saved"), (1, "duplicate"), (2, "unchanged")):
            status, result = self.send("POST", path, {**body, "key": TP.key(number)})
            self.assertEqual((status, result.get("status")), (200, outcome), result)
            self.assertEqual([(item["widget"], item["code"]) for item in result.get("warnings", [])],
                             [("tools", "missing_alt"), ("tools", "missing_accessible_name")])
        status, first = self.send("GET", f"{path}/{result['page_id']}/versions/1", scp=TP.READ)
        self.assertEqual(status, 200, first)
        self.assertNotIn("warnings", first["declaration"])
        self.assertEqual(first["declaration"]["widgets"][0]["options"]["html"], markup)
        status, fixed = self.send("POST", path, TP.page_body(3, widgets=[part("tools", '<img alt=""><label>Size<input></label>')]))
        self.assertEqual((status, fixed.get("version")), (200, 2), fixed)
        self.assertNotIn("warnings", fixed)

    def test_writer_gets_the_unnamed_button_on_a_successful_save(self):
        anchor = "github:42#9301"
        status, posted = self.post([T.fleet_event(key="9301/1", anchor=anchor)])
        self.assertEqual(status, 200, posted)
        body = TP.page_body(4, by="ghost", widgets=[part("tools", '<button></button>')])
        status, saved = self.writer_call("/v1/ghost/page", body, anchor=anchor, run="81.1", as_="ghost")
        self.assertEqual((status, saved.get("status")), (200, "saved"), saved)
        self.assertEqual([(item["tag"], item["code"]) for item in saved.get("warnings", [])], [("button", "missing_accessible_name")])
