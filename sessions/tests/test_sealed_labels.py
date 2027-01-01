"""Accessible labels and text alternatives in a page shared outside
(sessions/sealed.py; docs/pages.md, "Shared outside"): every
supported widget kind, drawn to plain HTML, is a region named by its title,
every chart is an image with a text alternative that says what it shows, and
every picture has its words. Each widget here is a declaration the store
accepts (pages.check_widget) and each sourced reading is what the store's own
map makes of an answer (pages.apply_map), as pages.live does."""

from __future__ import annotations

import html.parser
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import diagram  # noqa: E402
import pages as P  # noqa: E402
import sealed  # noqa: E402

AS_OF = "2026-12-16T09:00:00Z"
PAGE_ID = "pg_" + "a" * 26

# One widget of each kind: its declaration and, for a sourced one, the source's answer.
DECLARED = {
    "number": ({"id": "signups", "kind": "number", "title": "Signups", "source": {"name": "admin.signups"}, "map": {"value": "total", "previous": "before"}},
               {"total": 12, "before": 10}),
    "series": ({"id": "daily", "kind": "series", "title": "Signups by day", "source": {"name": "admin.daily"},
                "map": {"select": "days", "x": "day", "y": ["n"]}},
               {"days": [{"day": "2026-12-01", "n": 3}, {"day": "2026-12-02", "n": 8}, {"day": "2026-12-03", "n": 5}]}),
    "bars": ({"id": "plans", "kind": "bars", "title": "Customers by plan", "source": {"name": "admin.plans"},
              "map": {"select": "plans", "label": "name", "value": "n"}},
             {"plans": [{"name": "Starter", "n": 40}, {"name": "Team", "n": 12}]}),
    "table": ({"id": "regions", "kind": "table", "title": "By region", "source": {"name": "admin.regions"},
               "map": {"select": "rows", "columns": ["region", "count"]}},
              {"rows": [{"region": "EU", "count": 7}, {"region": "US", "count": 9}]}),
    "list": ({"id": "launches", "kind": "list", "title": "Launches", "source": {"name": "admin.launches"}, "map": {"select": "items", "title": "name"}},
             {"items": [{"name": "Dark mode"}]}),
    "checklist": ({"id": "steps", "kind": "checklist", "title": "Before launch", "options": {"items": [{"text": "Write the notes", "done": True}]}}, None),
    "note": ({"id": "intro", "kind": "note", "title": "What this page is", "options": {"text": "The week in numbers."}}, None),
    "embed": ({"id": "other", "kind": "embed", "title": "The plan", "options": {"page": PAGE_ID}}, None),
    "html": ({"id": "free", "kind": "html", "title": "A free-form part", "options": {"html": "<p>Hello</p>"}}, None),
    "decisions": ({"id": "log", "kind": "decisions", "title": "Decided", "options": {"items": [{"what": "Ship on Monday", "when": "2026-12-15"}]}}, None),
    "email": ({"id": "welcome", "kind": "email", "title": "The welcome emails", "source": {"name": "admin.lifecycle"}, "map": {"select": "messages"}},
              {"messages": [{"key": "welcome_1", "kind": "welcome", "status": "sending", "subject": "Welcome aboard", "sends": 120}]}),
    "progress": ({"id": "goal", "kind": "progress", "title": "Toward 100 customers", "source": {"name": "admin.customers"}, "map": {"value": "n"},
                  "options": {"target": 100}},
                 {"n": 52}),
    "video": ({"id": "clips", "kind": "video", "title": "The demo", "options": {"items": [
                  {"video": "acme/12-1/demo.mp4", "poster": "acme/12-1/demo.png", "caption": "Signing up in thirty seconds"}]}}, None),
    "flow": ({"id": "where", "kind": "flow", "title": "Where work went", "source": {"name": "admin.flow"},
              "map": {"select": "steps", "from": "a", "to": "b", "value": "n"}},
             {"steps": [{"a": "filed", "b": "merged", "n": 4}]}),
    "heatmap": ({"id": "when", "kind": "heatmap", "title": "When it runs", "source": {"name": "admin.when"},
                 "map": {"select": "cells", "column": "hour", "row": "day", "value": "n"}},
                {"cells": [{"hour": "09", "day": "Mon", "n": 3}]}),
    "timeline": ({"id": "dates", "kind": "timeline", "title": "Milestones", "options": {"moments": [{"at": "2026-12-01", "title": "Beta opens"}]}}, None),
    "board": ({"id": "work", "kind": "board", "title": "This week", "options": {"lanes": [{"name": "Doing", "cards": [{"text": "Pricing page"}]}]}}, None),
    "diagram": ({"id": "how", "kind": "diagram", "title": "How it works", "options": {"lang": "d2", "source": "a -> b", "caption": "Signup to first invoice"}},
                None),
    "picture": ({"id": "shots", "kind": "picture", "title": "The new screens", "options": {"items": [
                    {"picture": "acme/12-1/home.png", "caption": "The home screen, after", "detail": "Icons in place of words"}]}}, None),
}


def shown(kind: str) -> dict:
    """The widget as a copy holds it: as pages.live shows it, with its reading."""
    declared, answer = DECLARED[kind]
    widget = P.check_widget(declared, lambda text: text)
    if widget.get("source"):
        reading = {"state": "ok", "why": None, "as_of": AS_OF, "age_s": 0, "stale": False, "data": P.apply_map(widget, answer)}
    elif kind == "video":
        reading = {"state": "ok", "as_of": None, "data": {"clips": [dict(c, video_id="r1", poster_id="r2") for c in widget["options"]["items"]]}}
    elif kind == "picture":
        reading = {"state": "ok", "as_of": None, "data": {"pictures": [dict(p, picture_id="r3") for p in widget["options"]["items"]]}}
    elif kind == "timeline":
        reading = {"state": "ok", "as_of": None, "data": {"moments": widget["options"]["moments"]}}
    elif kind == "diagram":
        reading = diagram.reading(widget["options"])
    else:
        reading = {"state": "ok", "as_of": None, "data": None}
    return dict(widget, reading=reading)


def copy_of(widgets: list) -> dict:
    return {"page": {"title": "The week"}, "shown": {"at": AS_OF, "version": 3}, "widgets": widgets}


class Tree(html.parser.HTMLParser):
    """Each element with its attributes and the text inside it, and each section's elements."""

    def __init__(self):
        super().__init__()
        self.elements, self.open, self.by_id = [], [], {}

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "text": "", "inside": []}
        for parent in self.open:
            parent["inside"].append(node)
        self.elements.append(node)
        if node["attrs"].get("id"):
            self.by_id[node["attrs"]["id"]] = node
        if tag not in ("meta", "polyline", "line", "rect", "br", "img"):
            self.open.append(node)

    def handle_startendtag(self, tag, attrs):
        # A self-closing element (`<polyline .../>` in a chart): recorded, never opened, and so never closes anything.
        self.handle_starttag(tag, attrs)
        if self.open and self.open[-1]["tag"] == tag:
            self.open.pop()

    def handle_endtag(self, tag):
        # Closes the innermost open element of that tag; an end tag with none open closes nothing.
        for n in range(len(self.open) - 1, -1, -1):
            if self.open[n]["tag"] == tag:
                del self.open[n:]
                return

    def handle_data(self, data):
        for node in self.open:
            node["text"] += data


def parse(markup: str) -> Tree:
    tree = Tree()
    tree.feed(markup)
    tree.close()
    return tree


def unlabelled(tree: Tree) -> list:
    """Every graphic in the whole render with no words: an svg not an image with an aria-label, an img with no alt,
    an iframe with no title."""
    found = []
    for node in tree.elements:
        attrs = node["attrs"]
        if node["tag"] == "svg" and (attrs.get("role") != "img" or not (attrs.get("aria-label") or "").strip()):
            found.append(node)
        if node["tag"] == "img" and not (attrs.get("alt") or "").strip():
            found.append(node)
        if node["tag"] == "iframe" and not (attrs.get("title") or "").strip():
            found.append(node)
    return found


def name_of(tree: Tree, node: dict) -> str:
    """The accessible name the section carries: its aria-labelledby's text, else its aria-label."""
    labelled = node["attrs"].get("aria-labelledby")
    if labelled:
        return " ".join(tree.by_id[i]["text"] for i in labelled.split() if i in tree.by_id).strip()
    return (node["attrs"].get("aria-label") or "").strip()


class SealedLabels(unittest.TestCase):
    def test_every_supported_kind_is_drawn(self):
        self.assertEqual(set(DECLARED), set(P.KINDS), "a widget kind the store supports is not drawn by this test")

    def test_every_widget_has_a_label_and_every_image_its_words(self):
        for kind in P.KINDS:
            with self.subTest(kind=kind):
                widget = shown(kind)
                tree = parse(sealed.render(copy_of([widget]), "Acme", AS_OF))
                sections = [n for n in tree.elements if n["tag"] == "section"]
                self.assertEqual(len(sections), 1)
                self.assertEqual(sections[0]["attrs"].get("role", "region"), "region")
                self.assertEqual(name_of(tree, sections[0]), widget["title"])
                # Every graphic in the render, not only those the parser placed inside the section.
                self.assertEqual(unlabelled(tree), [], f"{kind}: a graphic with no text alternative")

    def test_the_check_finds_a_graphic_after_a_self_closing_chart_part(self):
        # A chart's parts close themselves (`<polyline .../>`); they must not close the section, so an unlabelled
        # picture after them is still inside it and still found.
        tree = parse('<section aria-labelledby="w-a"><h2 id="w-a">A</h2><svg role="img" aria-label="A: a line chart">'
                     '<polyline points="0,0 1,1"/><line x1="0"/></svg><img src="data:,"><svg viewBox="0 0 1 1"><rect/></svg></section>')
        section = next(n for n in tree.elements if n["tag"] == "section")
        self.assertEqual([n["tag"] for n in section["inside"]], ["h2", "svg", "polyline", "line", "img", "svg", "rect"])
        self.assertEqual([n["tag"] for n in unlabelled(tree)], ["img", "svg"])
        self.assertEqual(name_of(tree, section), "A")

    def test_a_page_of_every_kind_keeps_each_label_apart(self):
        widgets = [shown(kind) for kind in P.KINDS]
        tree = parse(sealed.render(copy_of(widgets), "Acme", AS_OF))
        sections = [n for n in tree.elements if n["tag"] == "section"]
        self.assertEqual([name_of(tree, s) for s in sections], [w["title"] for w in widgets])

    def test_a_chart_says_what_it_shows(self):
        tree = parse(sealed.render(copy_of([shown("series"), shown("bars")]), "Acme", AS_OF))
        labels = [n["attrs"]["aria-label"] for n in tree.elements if n["tag"] == "svg"]
        self.assertEqual(len(labels), 2)
        line, bars = labels
        for words in ("Signups by day", "line chart", "2026-12-01 to 2026-12-03"):
            self.assertIn(words, line)
        # Its range on its own: the lowest and highest values, apart from the dates.
        self.assertIn("from 3 to 8", line)
        for words in ("Customers by plan", "bar chart", "Starter 40", "Team 12"):
            self.assertIn(words, bars)

    def test_pictures_clips_and_diagrams_are_named_by_their_words(self):
        for kind, words in (("picture", ("The home screen, after", "Icons in place of words")), ("video", ("Signing up in thirty seconds",)),
                            ("diagram", ("Signup to first invoice",))):
            with self.subTest(kind=kind):
                text = parse(sealed.render(copy_of([shown(kind)]), "Acme", AS_OF)).elements
                section = next(n for n in text if n["tag"] == "section")
                for word in words:
                    self.assertIn(word, section["text"])
                self.assertIn("Not in a shared copy", section["text"])

    def test_a_title_is_escaped_in_its_label(self):
        widget = shown("note")
        widget["title"] = 'Q4 "plan" <b>'
        markup = sealed.render(copy_of([widget]), "Acme", AS_OF)
        self.assertNotIn("<b>", markup.split("<main>", 1)[1])
        tree = parse(markup)
        self.assertEqual(name_of(tree, next(n for n in tree.elements if n["tag"] == "section")), 'Q4 "plan" <b>')


if __name__ == "__main__":
    unittest.main()
