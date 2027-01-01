"""Accessibility advice on the checked save, outside the page declaration."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pages as P  # noqa: E402
import screen  # noqa: E402


def part(name, markup):
    return {"id": name, "kind": "html", "title": "Tools", "options": {"html": markup}}


def checked(*widgets, writer=False):
    body = {"key": "1" * 32, "name": "tools", "title": "Tools", "widgets": list(widgets)}
    if writer:
        body["by"] = "ghost"
    return P.check_save(body, screen.Screen(), writer=writer)


class HTMLWarnings(unittest.TestCase):
    def test_images_identify_the_part_and_first_location_without_copying_html(self):
        markup = '<img alt=""><img alt="Chart">\n  <IMG src="chart.png"><img src="other.png">'
        for writer in (False, True):
            with self.subTest(writer=writer):
                save = checked(part("intro", "<p>Tools</p>"), part("charts", markup), writer=writer)
                self.assertEqual(save.get("warnings"), [{"widget": "charts", "code": "missing_alt", "tag": "img",
                                                         "line": 2, "column": 3, "count": 2}])
                self.assertNotIn("warnings", save["declaration"])
                self.assertEqual(save["declaration"]["widgets"][1]["options"], {"html": markup})

    def test_images_distinguish_blank_words_from_an_empty_decorative_alt(self):
        save = checked(part("chart", '<img alt=""><img alt=" &nbsp; ">'))
        self.assertEqual([(item["code"], item["count"]) for item in save.get("warnings", [])], [("missing_alt", 1)])

    def test_images_in_a_second_part_after_an_oversized_numeric_reference(self):
        save = checked(part("intro", "&#" + "9" * 4400 + ";"), part("chart", "<img>"))
        self.assertEqual([(item["widget"], item["code"]) for item in save.get("warnings", [])], [("chart", "missing_alt")])

    def test_controls_that_cannot_be_named_by_their_value_or_hidden_content(self):
        markup = ('<input value="draft"><button aria-label=" "><span aria-hidden="true">+</span></button>'
                  '<select><option>First</option></select><textarea>draft</textarea><a href="#"><img alt=""></a>'
                  '<div role="button"><svg></svg></div>')
        warnings = checked(part("tools", markup)).get("warnings", [])
        self.assertEqual([(item["tag"], item["code"]) for item in warnings],
                         [(tag, "missing_accessible_name") for tag in ("input", "button", "select", "textarea", "a", "div")])

    def test_controls_with_names_and_hidden_controls_are_quiet(self):
        markup = ('<button><span>Save</span></button><a href="#"><img alt="Home"></a><a id="start"></a>'
                  '<input aria-label="Search"><input type="button" value="Run"><input type="submit"><input type="reset">'
                  '<input type="image" alt="Go"><textarea title="Notes"></textarea><span role="button">Close</span>'
                  '<input type="hidden"><button hidden></button><div aria-hidden="true"><input></div>'
                  '<section style="display: none !important"><button></button></section><select style="visibility:hidden"></select>'
                  '<template><input></template><script>"<button></button>"</script>')
        self.assertNotIn("warnings", checked(part("tools", markup)))

    def test_controls_written_as_text_are_not_elements(self):
        markup = '<textarea aria-label="Example"><button></button><img></textarea><button></button>'
        self.assertEqual([(item["tag"], item["count"]) for item in checked(part("tools", markup)).get("warnings", [])], [("button", 1)])

    def test_labels_missing_empty_or_only_whitespace_do_not_suppress_warnings(self):
        markup = ('<label for="first"> </label><input id="first"><label><input><span>&nbsp;</span></label>'
                  '<button aria-labelledby="empty absent"></button><span id="empty"><b> </b></span>'
                  '<textarea aria-labelledby=" "></textarea><select aria-labelledby="elsewhere"></select>')
        save = checked(part("fields", markup), part("other", '<span id="elsewhere">Size</span>'))
        self.assertEqual([(item["widget"], item["tag"], item["count"]) for item in save.get("warnings", [])],
                         [("fields", "input", 2), ("fields", "button", 1), ("fields", "textarea", 1), ("fields", "select", 1)])

    def test_labels_with_text_before_or_after_the_control_and_usable_fallbacks(self):
        markup = ('<input id="query"><label for="query"><b>Search</b></label><label><input type="checkbox">Keep</label>'
                  '<select aria-labelledby="missing empty size"></select><span id="empty"></span><span id="size" hidden>Size</span>'
                  '<button aria-labelledby="empty" aria-label="Close"></button><button aria-labelledby="missing">Open</button>')
        self.assertNotIn("warnings", checked(part("fields", markup)))

    def test_labels_with_only_invisible_characters_or_hidden_children_are_empty(self):
        markup = ('<label for="size"><span hidden>Size</span></label><input id="size">'
                  '<button aria-labelledby="blank"></button><span id="blank">&#8203;</span>')
        self.assertEqual([item["tag"] for item in checked(part("tools", markup)).get("warnings", [])], ["input", "button"])
