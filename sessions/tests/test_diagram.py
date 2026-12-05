"""Diagrams on pages (docs/pages.md, "Diagrams"): the widget's options, the engines' layout, the three looks in both
themes, the safety check every drawing passes, the hit map, the kept drawings, and the widget's route. Drawing needs
the engines (`d2`, and `mmdflux` for Mermaid: SESSIONS_D2, SESSIONS_MMDFLUX); CI fetches them by checksum and sets
SESSIONS_REQUIRE_DIAGRAM, so there a missing engine fails instead of skipping. The route's tests need a Postgres."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import diagram as D  # noqa: E402
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import KEYS, MEMBER, OUTSIDER, OWNER, VIEWER  # noqa: E402

REQUIRE = os.environ.get("SESSIONS_REQUIRE_DIAGRAM") == "1"
HAVE = D.engines()
if REQUIRE and not all(HAVE.values()):
    raise RuntimeError(f"SESSIONS_REQUIRE_DIAGRAM is set but the engines are missing: {HAVE}")
needs_d2 = unittest.skipUnless(HAVE["d2"], "no d2 here (SESSIONS_D2)")
needs_mermaid = unittest.skipUnless(HAVE["mermaid"], "no mmdflux here (SESSIONS_MMDFLUX)")

FLEET = open(os.path.join(HERE, "fixtures", "fleet-plan.json")).read()
FLEET_SOURCE = next(w for w in json.loads(FLEET)["widgets"] if w["id"] == "how-it-works")["options"]

MERMAID = """flowchart LR
  A[Founders] --> P[Planner tick]
  P -->|plans| V[VECTOR]
  subgraph run [Ghost run]
    C[Claude Code]
    X[Codex]
  end
  V --> run
  X -.-> G[(LiteLLM gateway)]
"""


def same(text: str) -> str:
    return text


def widget(**options) -> dict:
    return {"id": "how", "kind": "diagram", "title": "How it works", "size": "large", "options": {"lang": "d2", "source": "a -> b", **options}}


def check(w: dict) -> dict:
    return P.check_widget(w, same)


def refused(w: dict) -> str:
    with unittest.TestCase().assertRaises(P.Invalid) as caught:
        check(w)
    return caught.exception.reason


class OptionsTest(unittest.TestCase):
    """What the widget takes and refuses, before anything is drawn."""

    def test_taken(self):
        w = check(widget(caption="The fleet", numbered=True, links={"a": {"kind": "pr", "ref": "example-org/control#784"},
                                                                    "b": {"kind": "url", "ref": "https://example.org/x"}},
                         hints={"a": "Where it starts"}, icons={"a": "users"}, tones={"b": "warn"}))
        self.assertEqual(w["kind"], "diagram")
        self.assertEqual(w["options"]["links"]["a"], {"kind": "pr", "ref": "example-org/control#784"})
        self.assertEqual((w["options"]["caption"], w["options"]["numbered"], w["options"]["tones"]), ("The fleet", True, {"b": "warn"}))

    def test_refused(self):
        self.assertEqual(refused(widget(lang="plantuml")), "widget_how_diagram_lang_not_known")
        self.assertEqual(refused(widget(source="")), "widget_how_diagram_source_not_valid")
        self.assertEqual(refused(widget(source="x" * (D.MAX_SOURCE + 1))), "widget_how_diagram_source_not_valid")
        self.assertEqual(refused(widget(source="x: @secrets")), "widget_how_diagram_imports_not_allowed", "a D2 import reads a file")
        self.assertEqual(refused(widget(source="...@base\na -> b")), "widget_how_diagram_imports_not_allowed")
        self.assertEqual(refused(widget(links={"a": {"kind": "url", "ref": "http://plain.example"}})), "widget_how_diagram_link_not_valid")
        self.assertEqual(refused(widget(links={"a": {"kind": "url", "ref": "javascript:alert(1)"}})), "widget_how_diagram_link_not_valid")
        self.assertEqual(refused(widget(links={"a": {"kind": "page", "ref": "not-a-page"}})), "widget_how_diagram_link_not_valid")
        self.assertEqual(refused(widget(icons={"a": "rocket"})), "widget_how_diagram_icons_not_valid")
        self.assertEqual(refused(widget(tones={"a": "pink"})), "widget_how_diagram_tones_not_valid")
        self.assertEqual(refused(widget(numbered="yes")), "widget_how_diagram_numbered_not_valid")
        self.assertEqual(refused({**widget(), "options": {"lang": "d2", "source": "a", "text": "x"}}), "widget_how_options_not_valid")
        self.assertEqual(refused({**widget(), "source": {"name": "store.stats"}}), "widget_how_takes_no_source")

    @needs_d2
    def test_a_source_that_does_not_draw_is_refused_with_the_engines_words(self):
        reason = refused(widget(source="a -> {\n"))
        self.assertTrue(reason.startswith("widget_how_diagram_does_not_draw: "), reason)
        self.assertGreater(len(reason), len("widget_how_diagram_does_not_draw: "), "the engine's words, so a ghost can fix it")

    def test_without_an_engine_the_source_is_kept_and_the_reading_says_why(self):
        kept = D.ENGINE_D2
        D.ENGINE_D2 = "/nonexistent/d2"
        try:
            w = check(widget(source="a -> {"))
            self.assertEqual(w["options"]["source"], "a -> {")
            r = D.reading(w["options"])
            self.assertEqual(r["state"], "failed")
            self.assertIn("no diagram engine", r["why"])
        finally:
            D.ENGINE_D2 = kept


@needs_d2
class DrawingTest(unittest.TestCase):
    """The Fleet plan's own diagram in every look and theme."""

    def test_every_look_and_theme_draws_safely_with_a_hit_map(self):
        for look in D.LOOKS:
            for theme in D.THEMES:
                with self.subTest(look=look, theme=theme):
                    drawn = D.render(FLEET_SOURCE, look, theme, "full")
                    svg = drawn["svg"]
                    D.safe(svg)
                    body = svg.replace('xmlns="http://www.w3.org/2000/svg"', "")
                    for banned in ("<script", "foreignObject", "onload", "http://", "https://", "xlink:href"):
                        self.assertNotIn(banned, body)
                    self.assertTrue(svg.startswith("<svg ") and f'viewBox="0 0 {drawn["width"]} {drawn["height"]}"' in svg)
                    ids = {n["id"] for n in drawn["nodes"]}
                    self.assertTrue({"vector", "merge", "in", "in.founders", "around.broker"} <= ids, ids)
                    vector = next(n for n in drawn["nodes"] if n["id"] == "vector")
                    self.assertEqual(vector["title"], "VECTOR")
                    self.assertTrue(vector["hint"])
                    x, y, w, h = vector["box"]
                    self.assertTrue(0 <= x and 0 <= y and x + w <= drawn["width"] and y + h <= drawn["height"])
                    self.assertTrue(next(n for n in drawn["nodes"] if n["id"] == "in").get("group"))

    def test_links_hints_and_steps_reach_the_hit_map_and_the_drawing(self):
        drawn = D.render(FLEET_SOURCE, "holo", "dark", "full")
        linked = {n["id"]: n["link"] for n in drawn["nodes"] if "link" in n}
        self.assertEqual(set(linked), set(FLEET_SOURCE["links"]))
        merge = next(n for n in drawn["nodes"] if n["id"] == "merge")
        self.assertEqual(merge["hint"], FLEET_SOURCE["hints"]["merge"])
        self.assertIn(">08<", drawn["svg"], "numbered: the eight steps from where work comes in to where you read it")
        self.assertEqual(set(linked), set(FLEET_SOURCE["links"]), "every linked part reachable in the full view")

    def test_every_drawing_holds_still(self):
        for look in D.LOOKS:
            svg = D.render(FLEET_SOURCE, look, "dark")["svg"]
            for moving in ("<style", "animation", "<animate", "@keyframes"):
                self.assertNotIn(moving, svg, look)

    def test_the_route_first_its_groups_folded_and_every_part_in_full(self):
        route = D.render(FLEET_SOURCE, "holo", "dark", "route")
        full = D.render(FLEET_SOURCE, "holo", "dark", "full")
        self.assertEqual((route["detail"], full["detail"]), ("route", "full"))
        ids = [n["id"] for n in route["nodes"]]
        self.assertNotIn("in.founders", ids, "the route folds a group to one card")
        group = next(n for n in route["nodes"] if n["id"] == "in")
        self.assertEqual(group["members"], ["Scouts & doctors", "Founders", "Tracker", "GitHub"])
        self.assertIn(">4 parts<", route["svg"])
        self.assertIn("in.founders", [n["id"] for n in full["nodes"]])
        # explanations on demand: on the route a card shows its title, its hover the rest
        self.assertNotIn("one per company", route["svg"])
        self.assertIn("one per company", full["svg"])
        self.assertEqual(next(n for n in route["nodes"] if n["id"] == "planner")["hint"], FLEET_SOURCE["hints"]["planner"])
        # the keyboard visits the route's steps in order first
        steps = [n.get("step") for n in route["nodes"]][:8]
        self.assertEqual(steps, list(range(1, 9)))
        self.assertIn(">Start<", route["svg"], "the route's starting link is marked")

    def test_links_are_marked_and_nothing_only_looks_clickable(self):
        svg = D.render(FLEET_SOURCE, "holo", "dark", "route")["svg"]
        self.assertEqual(svg.count('text-decoration="underline"'), 10, "every card on the route links to its page")
        self.assertNotIn(" H", svg.split("</defs>")[1].split("<g transform")[0], "no corner brackets")

    def test_labels_keep_their_contrast_on_glass_in_both_themes(self):
        def rgb(h):
            return tuple(int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))

        def lum(c):
            return sum(w * (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4) for w, v in zip((0.2126, 0.7152, 0.0722), c))

        for T, tint in ((D.DARK, .09), (D.LIGHT, .05)):
            glass = tuple(s * (1 - tint) + a * tint for s, a in zip(rgb(T["stage"]), rgb(T["acc"])))
            for role in ("ink", "ink2", "ink3", "atext", "amtext", "info"):
                hi, lo = sorted((lum(rgb(T[role])), lum(glass)), reverse=True)
                self.assertGreaterEqual((hi + 0.05) / (lo + 0.05), 4.5, f"{role} on the holo glass")

    def test_words_are_escaped_and_never_markup(self):
        drawn = D.render({"lang": "d2", "source": 'x: "<script>alert(1)</script> & co"\ny: "a\\" onload=\\"b"\nx -> y'}, "plain", "light")
        self.assertNotIn("<script>", drawn["svg"])
        self.assertIn("&lt;script&gt;", drawn["svg"])
        self.assertNotIn(' onload="', drawn["svg"])
        D.safe(drawn["svg"])

    def test_kept_by_hash(self):
        a = D.render(FLEET_SOURCE, "plain", "dark")
        self.assertIs(D.render(FLEET_SOURCE, "plain", "dark"), a, "drawn once")
        self.assertNotEqual(D.render(FLEET_SOURCE, "plain", "light")["hash"], a["hash"])
        self.assertNotEqual(D.render({**FLEET_SOURCE, "source": FLEET_SOURCE["source"] + "\nextra"}, "plain", "dark")["hash"], a["hash"])

    def test_the_reading_carries_the_hit_map_never_the_drawing(self):
        r = D.reading(FLEET_SOURCE)
        self.assertEqual(r["state"], "ok")
        self.assertNotIn("svg", r["data"])
        self.assertEqual((r["data"]["default_look"], r["data"]["looks"], r["data"]["details"]), ("holo", ["holo", "plain"], ["route", "full"]))

    def test_an_engine_answer_that_breaks_its_shape_is_said_plainly(self):
        with self.assertRaises(D.Unrenderable):
            D.geometry("<svg")
        with self.assertRaises(D.Unrenderable):
            D.geometry('<svg xmlns="http://www.w3.org/2000/svg"></svg>')


class SafetyTest(unittest.TestCase):
    def test_what_the_check_refuses(self):
        ok = '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(#g)"/></svg>'
        D.safe(ok)
        for bad in ('<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><rect onclick="x"/></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.org/a.png"/></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(https://example.org/#a)"/></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(x)</style></svg>',
                    '<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:x"/></svg>'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                D.safe(bad)


@needs_mermaid
class MermaidTest(unittest.TestCase):
    def test_a_flowchart_is_laid_out_like_d2_and_keeps_the_writers_ids(self):
        drawn = D.render({"lang": "mermaid", "source": MERMAID, "tones": {"V": "lead"}, "links": {"G": {"kind": "card", "ref": "EXAMPLE-1"}}}, "holo", "light", "full")
        self.assertEqual({n["id"] for n in drawn["nodes"]}, {"A", "P", "V", "C", "X", "G", "run"})
        self.assertEqual(next(n for n in drawn["nodes"] if n["id"] == "G")["link"], {"kind": "card", "ref": "EXAMPLE-1"})
        self.assertIn(">PLANS<".lower(), drawn["svg"].lower(), "edge labels are drawn")
        D.safe(drawn["svg"])

    def test_kinds_not_drawn_yet_say_so(self):
        with self.assertRaises(D.Unrenderable) as caught:
            D.render({"lang": "mermaid", "source": "sequenceDiagram\n  A->>B: hi\n"}, "holo", "dark")
        self.assertIn("aren't drawn yet", caught.exception.words)


@needs_d2
class RouteTest(T.DatabaseCase):
    """The widget's own route: whoever may open the page, the look and theme asked for, the page's walls."""

    def send(self, method, path, body=None, sub=OWNER, scp=("openid", "lab:read", "ghosts:send")):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def page(self, n, name, audience="members", widgets=None):
        body = {"schema": 1, "key": f"{n:032x}", "name": name, "title": "Fleet plan", "audience": audience,
                "widgets": widgets or [{"id": "how-it-works", "kind": "diagram", "title": "How it works", "size": "large", "options": FLEET_SOURCE}]}
        status, made = self.send("POST", "/v1/t/bromigos/pages", body)
        self.assertEqual(status, 200, made)
        return made["page_id"]

    def test_drawn_by_look_and_theme_for_who_may_open_the_page(self):
        pid = self.page(701, "fleet-diagram")
        status, live = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", sub=MEMBER, scp=("openid", "lab:read"))
        self.assertEqual(status, 200)
        reading = live["widgets"][0]["reading"]
        self.assertEqual((reading["state"], reading["data"]["default_look"]), ("ok", "holo"), reading)
        base = f"/v1/t/bromigos/pages/{pid}/widgets/how-it-works/diagram"
        status, holo = self.send("GET", base, sub=MEMBER, scp=("openid", "lab:read"))
        self.assertEqual((status, holo["state"], holo["look"], holo["theme"]), (200, "ok", "holo", "dark"), holo)
        self.assertEqual(holo["hash"], reading["data"]["hash"], "the live read's hash names the default drawing")
        status, plain = self.send("GET", base + "?look=plain&theme=light", sub=MEMBER, scp=("openid", "lab:read"))
        self.assertEqual((status, plain["look"], plain["theme"]), (200, "plain", "light"))
        self.assertEqual(plain["source"], FLEET_SOURCE["source"].strip(), "view source")
        self.assertEqual(self.send("GET", base + "?look=neon")[0], 400)
        status, full = self.send("GET", base + "?detail=full", sub=MEMBER, scp=("openid", "lab:read"))
        self.assertEqual((status, full["detail"]), (200, "full"))
        self.assertEqual(self.send("GET", base + "?detail=all")[0], 400)
        self.assertEqual(self.send("GET", base + "?shade=dark")[0], 400)
        self.assertEqual(self.send("GET", base + "?version=1")[0], 200)
        self.assertEqual(self.send("GET", base + "?version=9")[0], 404)
        self.assertEqual(self.send("GET", f"/v1/t/bromigos/pages/{pid}/widgets/nope/diagram")[0], 404)
        self.assertEqual(self.send("GET", base, sub=VIEWER, scp=("openid", "lab:read"))[0], 404, "a viewer opens nothing")
        self.assertEqual(self.send("GET", base, sub=OUTSIDER, scp=("openid", "lab:read"))[0], 404, "another company: as a stranger")

    def test_an_owners_page_draws_for_owners_alone(self):
        pid = self.page(702, "fleet-diagram-owners", audience="owners")
        base = f"/v1/t/bromigos/pages/{pid}/widgets/how-it-works/diagram"
        self.assertEqual(self.send("GET", base)[0], 200)
        self.assertEqual(self.send("GET", base, sub=MEMBER, scp=("openid", "lab:read"))[0], 404)


if __name__ == "__main__":
    unittest.main()
