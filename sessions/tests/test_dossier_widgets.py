"""Gauges, sparklines and renders on a Dossier (docs/pages.md, "Gauges, sparklines and renders"; ticket 770, the
agents part ticket 5761): a gauge (a progress widget with `look: gauge`) reads a goal's value against its target and says the band its dial is in; a list row
carries a sparkline; a render widget shows the newest stored picture of a ticket, this company's only, and an
owners-only session's only to an owner; `store.goals` gives each objective its tickets done of all. The shape tests
need no database; the rest needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from test_pages import READ  # noqa: E402
from test_sessions import DSN, MEMBER, OWNER, fleet_event  # noqa: E402


def same(text: str) -> str:
    return text


GAUGE = {"id": "goal", "kind": "progress", "title": "Engine runs itself", "source": {"name": "store.goals"},
         "map": {"select": "lead", "value": "done", "target": "total"}, "options": {"look": "gauge"}}
RENDER = {"id": "look", "kind": "render", "title": "Latest render", "options": {"ticket": "app#9611", "caption": "The settings page"}}


class Gauge(unittest.TestCase):
    def test_a_gauge_reads_a_goal_against_its_target(self):
        widget = P.check_widget(GAUGE, same)
        data = P.apply_map(widget, {"lead": {"id": "O1", "done": 7, "total": 10}})
        self.assertEqual((data["value"], data["target"], data["target_how"], data["fraction"]), (7, 10, "read", 0.7))
        self.assertEqual((data["bands"], data["band"], data["on_target"]), (list(P.GAUGE_BANDS), 1, False), "past half, short of 80%")
        data = P.apply_map(widget, {"lead": {"done": 9, "total": 10}})
        self.assertEqual((data["band"], data["on_target"]), (2, True))
        data = P.apply_map(widget, {"lead": {"done": 1, "total": 10}})
        self.assertEqual(data["band"], 0)

    def test_written_bands_and_target(self):
        widget = P.check_widget({**GAUGE, "map": {"value": "lead.done"}, "options": {"look": "gauge", "target": 20, "bands": [0.25, 0.5, 0.75],
                                                                                    "goal": "O1"}}, same)
        data = P.apply_map(widget, {"lead": {"done": 11}})
        self.assertEqual((data["target"], data["target_how"], data["band"], data["bands"]), (20, "written", 2, [0.25, 0.5, 0.75]))

    def test_no_target_no_band(self):
        widget = P.check_widget({**GAUGE, "map": {"select": "lead", "value": "done", "target": "total"}}, same)
        data = P.apply_map(widget, {"lead": {"done": 0, "total": None}})
        self.assertEqual((data["fraction"], data["band"], data["on_target"]), (None, None, None))

    def test_what_a_gauge_refuses(self):
        def gauge(**options):
            return {**GAUGE, "options": {"look": "gauge", **options}}

        for raw, reason in (({k: v for k, v in GAUGE.items() if k not in ("source", "map")}, "widget_goal_needs_a_source"),
                            (gauge(bands=[0.8, 0.5]), "widget_goal_bands_not_valid"),
                            (gauge(bands=[0.5, 1.5]), "widget_goal_bands_not_valid"),
                            (gauge(bands=[0.2, 0.4, 0.6, 0.8]), "widget_goal_bands_not_valid"),
                            (gauge(bands=[True]), "widget_goal_bands_not_valid"),
                            ({**GAUGE, "options": {"look": "coins", "bands": [0.5]}}, "widget_goal_bands_only_on_a_gauge"),
                            ({**GAUGE, "options": {"bands": [0.5]}}, "widget_goal_bands_only_on_a_gauge"),
                            ({**GAUGE, "options": {"look": "dial"}}, "widget_goal_look_not_valid"),
                            ({**GAUGE, "map": {"select": "lead"}}, "widget_goal_map_not_valid")):
            with self.subTest(raw=raw), self.assertRaises(P.Invalid) as caught:
                P.check_widget(raw, same)
            self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({"id": "n", "kind": "number", "title": "N", "source": {"name": "store.goals"}, "map": {"value": "count"},
                            "options": {"bands": [0.5]}}, same)
        self.assertEqual(caught.exception.reason, "widget_n_options_not_valid", "bands are a gauge's")

    def test_a_meter_reads_as_before(self):
        meter = P.check_widget({**GAUGE, "options": {"look": "meter"}}, same)
        data = P.apply_map(meter, {"lead": {"done": 7, "total": 10}})
        self.assertNotIn("band", data, "only a gauge has bands")
        self.assertEqual(data["fraction"], 0.7)

    def test_a_map_naming_a_missing_field_is_broken(self):
        with self.assertRaises(P.Missing):
            P.apply_map(P.check_widget(GAUGE, same), {"lead": None})


class Spark(unittest.TestCase):
    def test_spark_rows_in_a_list(self):
        widget = P.check_widget({"id": "plans", "kind": "list", "title": "Plans", "source": {"name": "store.plans"},
                                 "map": {"select": "plans", "title": "name", "spark": "by_day", "spark_value": "used"}}, same)
        answer = {"plans": [{"name": "Claude 1", "by_day": [{"day": "2026-12-01", "used": 3}, {"day": "2026-12-02", "used": "x"}, {"used": 5}]},
                            {"name": "Lab", "by_day": None}]}
        items = P.apply_map(widget, answer)["items"]
        self.assertEqual(items[0]["spark"], [3, None, 5], "a point that is no number is a gap")
        self.assertIsNone(items[1]["spark"], "no list, no sparkline")

    def test_spark_of_plain_numbers_keeps_the_last_points(self):
        widget = P.check_widget({"id": "s", "kind": "list", "title": "S", "source": {"name": "admin.x"},
                                 "map": {"select": "rows", "title": "t", "spark": "points"}}, same)
        items = P.apply_map(widget, {"rows": [{"t": "a", "points": list(range(100))}]})["items"]
        self.assertEqual(items[0]["spark"], list(range(100 - P.MAX_SPARK, 100)))

    def test_a_list_without_spark_has_none(self):
        widget = P.check_widget({"id": "s", "kind": "list", "title": "S", "source": {"name": "admin.x"}, "map": {"select": "rows", "title": "t"}}, same)
        self.assertNotIn("spark", P.apply_map(widget, {"rows": [{"t": "a"}]})["items"][0])


class Render(unittest.TestCase):
    def test_a_render_names_a_ticket(self):
        for ticket in ("app#9611", "bromigos-org/app#9611", "ticket 770"):
            with self.subTest(ticket=ticket):
                widget = P.check_widget({**RENDER, "options": {"ticket": ticket, "name": "after"}}, same)
                self.assertEqual(widget["options"], {"ticket": ticket, "name": "after"})

    def test_what_a_render_refuses(self):
        for options, reason in (({}, "widget_look_render_needs_a_ticket"),
                                ({"ticket": "https://example.com/x"}, "widget_look_render_needs_a_ticket"),
                                ({"ticket": "app#0"}, "widget_look_render_needs_a_ticket"),
                                ({"ticket": "app#1", "name": "../x"}, "widget_look_render_name_not_valid"),
                                ({"ticket": "app#1", "picture": "bromigos/1-1/a.png"}, "widget_look_options_not_valid")):
            with self.subTest(options=options), self.assertRaises(P.Invalid) as caught:
                P.check_widget({**RENDER, "options": options}, same)
            self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({**RENDER, "source": {"name": "store.prs"}}, same)
        self.assertEqual(caught.exception.reason, "widget_look_takes_no_source")

    def test_the_newest_picture_of_this_company(self):
        at = datetime(2026, 12, 2, tzinfo=timezone.utc)
        rows = [("art_1", "bromigos/9-1/log.txt", "log.txt", None, at), ("art_2", "example-co/9-1/after.png", "after.png", "a" * 64, at),
                ("art_3", "bromigos/9-1/theme-preview.webp", "theme-preview.webp", "b" * 64, at), ("art_4", "bromigos/8-1/after.png", "after.png", "c" * 64, at)]
        self.assertEqual(P.newest_render(rows, "bromigos")["picture_id"], "art_3", "not a text file, not another company's")
        self.assertEqual(P.newest_render(rows, "bromigos", "after")["picture_id"], "art_4")
        self.assertIsNone(P.newest_render(rows, "bromigos", "before"))
        self.assertIsNone(P.newest_render([], "bromigos"))


class Goals(unittest.TestCase):
    def test_goals_count_their_tickets(self):
        objectives = [{"id": "O16", "text": "People use it daily", "check": "10 people", "north_star": "G2"},
                      {"id": "O1", "text": "The engine runs itself", "check": "most PRs start unlabelled", "north_star": "G1"}]
        items = [{"labels": ["o1"], "group": "completed"}, {"labels": ["O1", "engine"], "group": "started"}, {"labels": ["O1"], "group": "cancelled"},
                 {"labels": ["O1"], "group": "completed"}, {"labels": [], "group": "completed"}]
        answer = P.goals_answer(objectives, items)
        self.assertEqual(answer["lead"]["id"], "O16", "the first objective in the file's order")
        self.assertEqual((answer["lead"]["total"], answer["lead"]["fraction"]), (0, None), "no ticket: no fraction, never a zero")
        o1 = answer["by_id"]["O1"]
        self.assertEqual((o1["done"], o1["open"], o1["total"], o1["fraction"]), (2, 1, 3, 0.6667), "a cancelled ticket is not counted")
        self.assertEqual(answer["count"], 2)
        self.assertEqual(P.goals_answer([], items), {"goals": [], "by_id": {}, "lead": None, "count": 0})

    def test_store_goals_is_a_store_source_a_gauge_reads(self):
        calls = []

        def compute(route, params):
            calls.append((route, params))
            if route == "goals" and params == {}:
                return [{"id": "O1", "text": "x", "check": "y"}]
            if route == "tracker" and params == {"open": False}:
                return {"items": [{"labels": ["O1"], "group": "completed"}]}
            self.fail(f"unexpected page_compute request: {route} {params}")

        answer = P.store_answer("store.goals", {}, compute)
        self.assertEqual(calls, [("goals", {}), ("tracker", {"open": False})], "closed tickets count too")
        data = P.apply_map(P.check_widget({**GAUGE, "map": {"select": "by_id.O1", "value": "done", "target": "total"}}, same), answer)
        self.assertEqual((data["value"], data["target"], data["fraction"]), (1, 1, 1.0))


def artifact(n: int, anchor: str, issue: int, key: str, name: str) -> dict:
    return fleet_event(type_="artifact.recorded", key=f"{issue}/{n}", anchor=anchor, **{"class": "work"},
                       session={"anchor": anchor, "kind": "fleet_task", "title": "Tidy the settings page", "display": f"bromigos-org/app#{issue}",
                                "url": f"https://github.com/bromigos-org/app/issues/{issue}"},
                       payload={"repo": "app", "issue": issue, "bucket": "agent-media", "key": key, "name": name, "kind": "render",
                                "bytes": 1000, "sha256": "e" * 64})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    """A render widget read through the page's live route, from the store's own record of a ticket's pictures."""
    send = TP.PagesTest.send

    def test_only_matching_renders_count_before_limiting(self):
        anchor = "github:42#9620"
        events = [artifact(1, anchor, 9620, "bromigos/962-1/theme.png", "theme.png")]
        for number in range(2, 54):
            name = f"other-{number}.png"
            events.append(artifact(number, anchor, 9620, f"bromigos/962-1/{name}", name))
        chart = artifact(54, anchor, 9620, "bromigos/962-1/theme-chart.png", "theme-chart.png")
        chart["payload"]["kind"] = "chart"
        status, result = self.post(events + [chart])
        self.assertEqual(status, 200, result)
        self.assertTrue(all(row["status"] == "appended" for row in result["receipts"]), result)
        widgets = [{**RENDER, "id": ident, "options": {"ticket": ticket, "name": "theme"}} for ident, ticket in
                   (("ours", "bromigos-org/app#9620"), ("other", "another-org/app#9620"))]
        status, made = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(2, name="theme-render", widgets=widgets))
        self.assertEqual(status, 200, made)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", sub=MEMBER, scp=READ)
        self.assertEqual(status, 200, page)
        ours, other = [widget["reading"] for widget in page["widgets"]]
        self.assertEqual(ours["data"].get("name"), "theme.png", ours)
        self.assertEqual(other["state"], "waiting", other)
        self.assertNotIn("picture_id", other["data"])

    def test_owners_render_is_not_in_a_members_page_or_picture_route(self):
        status, result = self.post([artifact(1, "github:42#9621", 9621, "bromigos/963-1/theme.png", "theme.png")])
        self.assertEqual(status, 200, result)
        tenant = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant.id)
            changed = conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s",
                                   (tenant.id, result["receipts"][0]["session_id"]))
            self.assertEqual(changed.rowcount, 1)
        widget = {**RENDER, "options": {"ticket": "app#9621"}}
        pages = {}
        for number, audience in enumerate(("owners", "members"), 3):
            body = TP.page_body(number, name=f"render-{audience}", widgets=[widget], audience=audience)
            status, made = self.send("POST", "/v1/t/bromigos/pages", body)
            self.assertEqual(status, 200, made)
            pages[audience] = made["page_id"]
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{pages['owners']}/live", sub=OWNER, scp=READ)
        self.assertEqual(status, 200, page)
        picture = page["widgets"][0]["reading"]["data"]["picture_id"]
        self.assertEqual(P.picture_file(self.store, tenant, "owner", pages["owners"], picture, 1)[0], 200)
        for reader in (OWNER, MEMBER):
            status, page = self.send("GET", f"/v1/t/bromigos/pages/{pages['members']}/live", sub=reader, scp=READ)
            self.assertEqual(status, 200, page)
            self.assertEqual(page["widgets"][0]["reading"]["state"], "waiting")
        self.assertEqual(P.picture_file(self.store, tenant, "member", pages["members"], picture, 1)[0], 404)

    def test_the_render_follows_the_tickets_newest_picture(self):
        anchor = "github:42#9611"
        status, made = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(1, name="render-live", widgets=[RENDER]))
        self.assertEqual(status, 200, made)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", sub=MEMBER, scp=READ)
        self.assertEqual(status, 200, page)
        self.assertEqual(page["widgets"][0]["reading"]["state"], "waiting", "the store knows no work on the ticket yet")
        status, answer = self.post([artifact(1, anchor, 9611, "bromigos/961-1/before.png", "before.png")])
        self.assertEqual(status, 200, answer)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", sub=MEMBER, scp=READ)
        first = page["widgets"][0]["reading"]
        self.assertEqual((first["state"], first["data"]["name"], first["data"]["ticket"]), ("ok", "before.png", "app#9611"), first)
        self.assertEqual(first["data"]["url"], f"/v1/t/bromigos/renders/{first['data']['picture_id']}")
        self.assertEqual(first["data"]["pictures"][0]["picture_id"], first["data"]["picture_id"])
        tenant = self.config.tenants["bromigos"]
        self.assertEqual(P.picture_file(self.store, tenant, "member", made["page_id"], first["data"]["picture_id"], 1)[0], 200)
        # A newer picture is recorded: the same widget shows it at the next read.
        status, answer = self.post([artifact(2, anchor, 9611, "bromigos/961-2/after.png", "after.png")])
        self.assertEqual(status, 200, answer)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", sub=OWNER, scp=READ)
        second = page["widgets"][0]["reading"]
        self.assertEqual(second["data"]["name"], "after.png", second)
        self.assertNotEqual(second["data"]["picture_id"], first["data"]["picture_id"])


if __name__ == "__main__":
    unittest.main()
