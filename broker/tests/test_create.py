"""POST /v1/plane/create and /v1/linear/create (docs/tickets.md, "Creating
items"): new tracker items for the tick's identity only, keyed so that the
same key twice is one item, capped per request and per day, text escaped,
labels from a short list, the assignee a member found by display name."""

import json
import os
import sys
import unittest
from unittest import mock
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
import test_linear  # noqa: E402
from test_broker import GUEST, LEAD_TOKEN, MEMBER, PLANE_TOKEN, PLANE_URL, PROJECT, FakePlane, claims, sign, tick_claims  # noqa: E402
from test_linear import LINEAR_TOKEN, LINEAR_URL, TEAM, FakeLinear  # noqa: E402
from test_linear import GUEST as LINEAR_GUEST  # noqa: E402
from test_linear import MEMBER as LINEAR_MEMBER  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def item(**changes) -> dict:
    out = {"key": "lead/" + "a" * 32, "project": "ACME", "title": "Fix the <b>pricing</b> page & @everyone",
           "text": "The plan page shows 0 clicks.\n\nSee [this](https://evil.example) <script>x</script> @nick", "labels": ["meeting:2026-11-29", "board:todo"],
           "assignee": "nick", "link": {"title": "Founders call 2026-11-29", "url": "https://linear.app/acme/document/call-2026-11-29"}}
    out.update(changes)
    return out


# Every character a title or a text may carry that markup could mangle
# (docs/ticket-style.md: a title is plain text, a body escaped exactly once).
TRICKY_TITLE = "Fix <b>bold</b> & \"quotes\" 'single' `code` \U0001F680 a > b"
TRICKY_TEXT = "Why: <b>bold</b> & \"quotes\" 'single' `code` \U0001F680 a > b &amp; &lt;"
DOC = {"sections": [{"heading": "What this is", "text": "The console's tests <wait> & hope.\nSecond line."},
                    {"heading": "Who raised it", "text": "FANDROID noticed it while working on app#12."}],
       "details": [{"label": "Files", "text": "tests/test_console.py"}, {"label": "Done when", "text": "No test waits a fixed <time>."}]}


class CreatingPlane(FakePlane):
    """FakePlane, plus work item creation keyed by external id (409 with the
    first one's id, as makeplane/plane answers), label creation and a work
    item's own record."""

    def __init__(self, now):
        super().__init__(now)
        self.created = {}
        self.made_labels = {}
        self.sequence = 40
        self.memberships = []

    def __call__(self, method, url, headers, body, timeout):
        path = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):]
        route, _, query = path.partition("?")
        base = f"projects/{PROJECT}/"
        if route == base + "labels/" and method == "POST":
            self.calls.append((method, url, dict(headers), body))
            name = json.loads(body)["name"]
            label_id = f"77777777-7777-4777-8777-{len(self.made_labels) + 1:012d}"
            self.made_labels[label_id] = name
            return 201, json.dumps({"id": label_id, "name": name}).encode()
        # The catalog (makeplane/plane 1.5.1 v1): modules, cycles and a
        # work item by its ref.
        page = lambda rows: (200, json.dumps({"results": rows, "next_page_results": False}).encode())  # noqa: E731
        if route == base + "modules/" and method == "GET":
            return page([{"id": MODULE, "name": "Ghost engine & store", "status": "in-progress", "start_date": "2026-11-01", "target_date": "2026-12-31",
                          "description": "The engine and its session store."},
                         {"id": "66666666-6666-4666-8666-000000000002", "name": "Old", "archived_at": "2026-10-01T00:00:00Z"}])
        if route == base + "cycles/" and method == "GET":
            return page([{"id": CYCLE_NOW, "name": "Week of 2026-11-30", "start_date": "2026-11-30", "end_date": "2026-12-06", "total_issues": 12,
                          "completed_issues": 5},
                         {"id": CYCLE_NEXT, "name": "Week of 2026-12-07", "start_date": "2026-12-07", "end_date": "2026-12-13"},
                         {"id": "55555555-5555-4555-8555-000000000009", "name": "Week of 2026-11-23", "start_date": "2026-11-23", "end_date": "2026-11-29"}])
        # (No estimates: Plane 1.5.1 routes none to the API, so Plane151 answers 404 before this.)
        if route == "work-items/ACME-7/" and method == "GET":
            return 200, json.dumps({"id": test_broker.ITEM_A, "project": PROJECT, "sequence_id": 7}).encode()
        if route.startswith("work-items/ACME-") and method == "GET":
            return 404, b'{"error": "not found"}'
        if (route.endswith("/module-issues/") or route.endswith("/cycle-issues/")) and method == "POST":
            self.memberships.append((route, json.loads(body)))
            return 201, b"[]"
        if route == base + "labels/" and method == "GET":
            self.calls.append((method, url, dict(headers), body))
            labels = [{"id": test_broker.READY, "name": "ghost-ready"}, {"id": test_broker.OTHER_LABEL, "name": "agent-filed"},
                      {"id": "44444444-4444-4444-8444-000000000001", "name": "engine", "description": "The ghost engine."}]
            labels += [{"id": i, "name": n} for i, n in self.made_labels.items()]
            return 200, json.dumps({"results": labels, "next_page_results": False}).encode()
        if route == base + "work-items/" and method == "POST":
            self.calls.append((method, url, dict(headers), body))
            sent = json.loads(body)
            for work_id, held in self.created.items():
                if held["external_id"] == sent["external_id"] and held["external_source"] == sent["external_source"]:
                    return 409, json.dumps({"error": "Issue with the same external id and external source already exists", "id": work_id}).encode()
            self.sequence += 1
            work_id = f"88888888-8888-4888-8888-{self.sequence:012d}"
            self.created[work_id] = dict(sent, sequence_id=self.sequence)
            return 201, json.dumps({"id": work_id, "sequence_id": self.sequence, "name": sent["name"]}).encode()
        if route == base + "work-items/" and method == "GET" and "external_id" in urllib.parse.parse_qs(query):      # asked for by it, not only named in `fields`
            self.calls.append((method, url, dict(headers), body))
            wanted = dict(urllib.parse.parse_qsl(query))
            for work_id, held in self.created.items():
                if held["external_id"] == wanted["external_id"]:
                    return 200, json.dumps({"id": work_id, "sequence_id": held["sequence_id"]}).encode()
            return 404, b'{"error": "not found"}'
        for work_id, held in self.created.items():
            if route == base + f"work-items/{work_id}/" and method == "GET":
                self.calls.append((method, url, dict(headers), body))
                return 200, json.dumps({"id": work_id, "sequence_id": held["sequence_id"]}).encode()
            if route == base + f"work-items/{work_id}/links/":
                self.calls.append((method, url, dict(headers), body))
                held.setdefault("links", []).append(json.loads(body))
                return 201, b"{}"
        return super().__call__(method, url, headers, body, timeout)


MODULE = "66666666-6666-4666-8666-000000000001"
CYCLE_NOW, CYCLE_NEXT = "55555555-5555-4555-8555-000000000001", "55555555-5555-4555-8555-000000000002"
ESTIMATE, POINT_S, POINT_M = "33333333-3333-4333-8333-000000000001", "33333333-3333-4333-8333-000000000002", "33333333-3333-4333-8333-000000000003"


class PlaneCreate(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        with open(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(PLANE_TOKEN + "\n")
        self.fake = CreatingPlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.broker.creates = broker.CreateBudget(clock=lambda: self.now)

    def create(self, items, token=None, route="/v1/plane/create", authorization=None):
        body = items if isinstance(items, bytes) else json.dumps({"items": items}).encode()
        headers = {"authorization": authorization or f"Bearer {token or sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))}"}
        return self.broker.handle("POST", route, headers, "192.0.2.11", body)

    def last(self) -> dict:
        return [line for line in self.lines if line.get("event") == "plane_create"][-1]

    def test_an_item_is_created_with_its_labels_assignee_link_and_escaped_text(self):
        status, answer = self.create([item()])
        self.assertEqual(status, 200, self.lines[-1])
        [result] = answer["results"]
        self.assertEqual((result["result"], result["ref"], result["url"], result["assignee"], result["labels"], result["link"]),
                         ("created", "ACME-41", "https://plane.example/acme/browse/ACME-41/", "ok", "ok", "ok"))
        [made] = self.fake.created.values()
        self.assertEqual((made["external_source"], made["external_id"]), ("ghosts", "lead/" + "a" * 32))
        self.assertEqual(made["name"], "Fix the <b>pricing</b> page & @everyone", "a name is plain text in Plane")
        self.assertNotIn("<script>", made["description_html"])
        self.assertNotIn("<a ", made["description_html"])
        self.assertIn("&lt;script&gt;", made["description_html"])
        self.assertEqual(made["assignees"], [MEMBER])
        names = {**{test_broker.OTHER_LABEL: "agent-filed"}, **self.fake.made_labels}
        self.assertEqual(sorted(names[i] for i in made["labels"]), ["agent-filed", "board:todo", "kind:task", "meeting:2026-11-29"],
                         "its kind as a label, made when missing")
        self.assertEqual(made["links"], [{"title": "Founders call 2026-11-29", "url": "https://linear.app/acme/document/call-2026-11-29"}])
        line = self.last()
        self.assertEqual((line["decision"], line["created"], line["present"], line["business"]), ("done", 1, 0, "example"))
        self.assertNotIn("pricing", json.dumps(self.lines))
        self.assertNotIn(PLANE_TOKEN, json.dumps(self.lines) + json.dumps(answer))

    def test_a_title_is_plain_and_a_text_is_escaped_exactly_once(self):
        status, _answer = self.create([item(title=TRICKY_TITLE, text=TRICKY_TEXT, labels=[], assignee="", link=None)])
        self.assertEqual(status, 200, self.lines[-1])
        [made] = self.fake.created.values()
        self.assertEqual(made["name"], TRICKY_TITLE, "the name as written: no entity, nothing dropped")
        html_ = made["description_html"]
        self.assertIn("&lt;b&gt;bold&lt;/b&gt; &amp; \"quotes\" 'single' `code` \U0001F680 a &gt; b", html_)
        self.assertIn("&amp;amp; &amp;lt;", html_, "an entity the text really holds is shown as written")
        self.assertNotIn("&amp;lt;b", html_, "never escaped twice")
    def test_a_document_is_rendered_with_headings_escaped_once_and_the_key_last(self):
        """docs/ticket-style.md: the person-facing sections, then the worker's
        details, then the key; the broker writes the markup and the footer."""
        status, _answer = self.create([item(doc=DOC)])
        self.assertEqual(status, 200, self.lines[-1])
        [made] = self.fake.created.values()
        self.assertEqual(made["description_html"],
                         "<h3>What this is</h3><p>The console&#x27;s tests &lt;wait&gt; &amp; hope.</p><p>Second line.</p>"
                         "<h3>Who raised it</h3><p>FANDROID noticed it while working on app#12.</p>"
                         "<h3>Details for whoever does the work</h3><ul><li><strong>Files:</strong> tests/test_console.py</li>"
                         "<li><strong>Done when:</strong> No test waits a fixed &lt;time&gt;.</li></ul>"
                         "<p><sub>For the system: key lead/" + "a" * 32 + "</sub></p>")

    def test_a_document_of_another_shape_refuses_the_request(self):
        for bad in ({"sections": []}, {"sections": [], "details": []}, {"sections": [{"heading": "x\ny", "text": "t"}], "details": []},
                    {"sections": [{"heading": "H", "text": "t", "html": "<b>"}], "details": []}, {**DOC, "footer": "mine"},
                    {"sections": [{"heading": "H", "text": "t"}] * 13, "details": []}, "text"):
            self.assertIsNone(broker.parse_create_request(json.dumps({"items": [item(doc=bad)]}).encode()), bad)
        self.assertIsNone(broker.parse_create_request(json.dumps({"items": [item()]}).encode())[0]["doc"], "a tick from before documents")

    def test_every_item_carries_its_kind_as_a_label(self):
        """ticket 369: Plane's work item types are paid, so the kind is a
        `kind:` label, made when missing: a question is a decision, a
        needs-owner item that asks nothing is the owner's step, else the
        ticket's own Kind, else `task`."""
        def kind(**changes):
            [parsed] = broker.parse_create_request(json.dumps({"items": [item(**changes)]}).encode())
            return [label for label in parsed["labels"] if label.startswith("kind:")]
        question = {"sections": [{"heading": "The question", "text": "Which track?"}], "details": [{"label": "Kind", "text": "feature; about 40 changed lines"}]}
        detailed = {"sections": [{"heading": "What this is", "text": "A fix."}], "details": [{"label": "Kind", "text": "fix; about 20 changed lines"}]}
        self.assertEqual(kind(doc=question), ["kind:decision"])
        self.assertEqual(kind(doc=question, labels=["needs-owner"]), ["kind:decision"], "a question is a decision, whoever answers it")
        self.assertEqual(kind(labels=["needs-owner"]), ["kind:owner-step"])
        self.assertEqual(kind(doc=detailed), ["kind:fix"])
        self.assertEqual(kind(text="Why: it matters.\nKind: docs. May touch: docs/x.md."), ["kind:docs"])
        self.assertEqual(kind(text="Why: it matters."), ["kind:task"])
        self.assertEqual(kind(doc={**detailed, "details": [{"label": "Kind", "text": "<b>bad</b>; 3"}]}), ["kind:task"], "only a word of the shape")
        self.assertEqual(kind(labels=["kind:feature"]), ["kind:feature"], "one the tick named is kept, never a second")
        self.assertIsNone(broker.parse_create_request(json.dumps({"items": [item(labels=["kind:<b>"])]}).encode()), "the system's namespace, its shape only")
        self.assertTrue(broker.system_label("kind:owner-step") and linear.SYSTEM_LABEL_RE.fullmatch("kind:decision"), "made when missing, in Plane and Linear")

    def test_the_same_key_twice_is_one_item(self):
        self.assertEqual(self.create([item()])[1]["results"][0]["result"], "created")
        self.broker.plane._cache.clear()
        [again] = self.create([item(title="Another title")])[1]["results"]
        self.assertEqual((again["result"], again["ref"]), ("present", "ACME-41"))
        self.assertEqual(len(self.fake.created), 1)

    def test_a_key_made_before_is_present_with_no_call_to_plane(self):
        """The tick sends its items' creations every tick: one this process
        made, or found Plane had (409), is answered from memory, so a tick
        never spends two calls (the 409 and the lookup) on each."""
        self.assertEqual(self.create([item()])[1]["results"][0]["result"], "created")
        before = len(self.fake.calls)
        [again] = self.create([item(title="Another title")])[1]["results"]
        self.assertEqual((again["result"], again["why"], again["ref"]), ("present", "known", "ACME-41"))
        self.assertEqual(self.fake.calls[before:], [c for c in self.fake.calls[before:] if "/work-items/" not in c[1]])
        # A restarted broker learns it from Plane's 409 once, then from memory.
        desk = self.broker.plane
        self.broker.plane = broker.PlaneDesk(desk.sites, self.plane_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        [found] = self.create([item()])[1]["results"]
        self.assertEqual((found["result"], found["why"], found["ref"]), ("present", "plane_has_it", "ACME-41"))
        before = len(self.fake.calls)
        [known] = self.create([item()])[1]["results"]
        self.assertEqual((known["result"], known["why"], known["ref"], known["id"]), ("present", "known", "ACME-41", found["id"]))
        self.assertFalse([c for c in self.fake.calls[before:] if "/work-items/" in c[1]])
        # Forgotten after PLANE_DELIVERED_SECONDS: Plane is asked again.
        self.now += broker.PLANE_DELIVERED_SECONDS
        self.assertEqual(self.create([item()])[1]["results"][0]["why"], "plane_has_it")
        self.assertEqual(len(self.fake.created), 1)

    def test_a_guest_or_an_unknown_name_is_no_assignee(self):
        status, answer = self.create([item(assignee="visitor"), item(key="lead/" + "b" * 32, assignee="nobody"), item(key="lead/" + "c" * 32, assignee="")])
        self.assertEqual([r["assignee"] for r in answer["results"]], ["unknown", "unknown", "none"])
        self.assertTrue(all("assignees" not in made for made in self.fake.created.values()))
        self.assertNotIn(GUEST, json.dumps(self.fake.created))

    def test_an_unknown_project_fails_that_item_only(self):
        answer = self.create([item(project="NOPE"), item(key="lead/" + "b" * 32)])[1]
        self.assertEqual([(r["result"], r["why"]) for r in answer["results"]], [("failed", "unknown_project"), ("created", "ok")])

    def test_caps_per_request_and_per_day(self):
        too_many = [item(key=f"lead/{n:032x}") for n in range(broker.MAX_CREATE_ITEMS + 1)]
        self.assertEqual(self.create(too_many)[0], 400)
        self.broker.creates = broker.CreateBudget(limit=3, clock=lambda: self.now)
        first = self.create([item(key=f"lead/{n:032x}") for n in range(5)])[1]["results"]
        self.assertEqual([r["result"] for r in first], ["created"] * 3 + ["refused"] * 2)
        self.assertEqual(first[3]["why"], "daily_cap")
        # A key already made is never refused for the cap.
        self.now += 10
        again = self.create([item(key=f"lead/{0:032x}")])[1]["results"]
        self.assertEqual(again[0]["result"], "present")
        # A day later there is room again.
        self.now += broker.CREATE_DAY_SECONDS
        self.assertEqual(self.create([item(key=f"lead/{9:032x}")])[1]["results"][0]["result"], "created")

    def test_with_nothing_allowed_a_failed_look_up_is_not_an_absent_item(self):
        self.broker.creates = broker.CreateBudget(limit=0, clock=lambda: self.now)
        said = {}
        for status in (404, 429, 503, 200):
            self.broker.plane._send = lambda method, url, headers, body, timeout, status=status: (
                (status, b"{}") if method == "GET" and "external_id=" in url else self.fake(method, url, headers, body, timeout))
            (result,) = self.create([item(key=f"lead/{status:032x}")])[1]["results"]
            said[status] = (result["result"], result["why"])
            self.now += 10
        self.assertEqual(said, {404: ("refused", "daily_cap"), 429: ("failed", "ask_429"), 503: ("failed", "ask_503"), 200: ("failed", "ask_200")})
        self.assertEqual(self.fake.created, {})

    def test_what_the_request_may_carry(self):
        bad = [
            item(labels=["ghost-ready"]), item(labels=["agent-ready"]), item(labels=["Ready"]), item(labels=["meeting:yesterday"]), item(labels=["agent-filed"]),
            item(labels=["<b>x</b>"]), item(fields={"cycle": "later"}), item(fields={"estimate": "huge one"}), item(fields={"parent": "acme-7"}),
            item(fields={"due": "2026-13-01"}), item(fields={"assignee": "nick"}), item(fields={"module": "two\nlines"}), item(fields=["module"]),
            item(key="Lead/x"), item(project="acme"), item(title=""), item(title="two\nlines"), item(title="x" * (broker.MAX_CREATE_TITLE_CHARS + 1)),
            item(text="\x07bell"), item(assignee="<nick>"), item(link={"title": "x", "url": "http://plain.example/"}),
            item(link={"title": "x", "url": "javascript:alert(1)"}), {**item(), "state": "Done"},
        ]
        for each in bad:
            self.now += 1
            self.assertEqual(self.create([each])[0], 400, each)
        self.assertEqual(self.create([item(), item()])[0], 400, "a key twice")
        self.assertEqual(self.fake.created, {})

    def part(self, n: int, **changes) -> dict:
        return item(**{"key": f"parts/{n:032x}/app", "labels": ["repo:app", "engine"], "assignee": "", "link": None,
                       "fields": {"parent": "ACME-7", "priority": "high"}, **changes})

    def test_a_part_is_a_sub_item_with_its_repository_and_priority(self):
        """docs/lead.md, "Grooming the backlog": the parts of an item the
        lead split, each a sub-item of it with the item's priority."""
        status, answer = self.create([self.part(1)])
        self.assertEqual(status, 200, self.lines[-1])
        [result] = answer["results"]
        self.assertEqual((result["result"], result["fields"]), ("created", {"parent": "ok", "priority": "ok"}))
        [made] = self.fake.created.values()
        self.assertEqual((made["parent"], made["priority"], made["external_id"]), (test_broker.ITEM_A, "high", f"parts/{1:032x}/app"))
        names = {**{test_broker.OTHER_LABEL: "agent-filed", "44444444-4444-4444-8444-000000000001": "engine"}, **self.fake.made_labels}
        self.assertEqual(sorted(names[i] for i in made["labels"]), ["agent-filed", "engine", "kind:task", "repo:app"])

    def test_a_priority_is_one_of_planes(self):
        self.assertEqual(self.create([item(fields={"priority": "medium"})])[1]["results"][0]["fields"], {"priority": "ok"})
        for bad in ("High", "critical", "", "urgent "):
            self.now += 1
            self.assertEqual(self.create([item(key="lead/" + "b" * 32, fields={"priority": bad})])[0], 400, bad)

    def test_what_a_part_must_carry(self):
        bad = [self.part(1, fields={"priority": "high"}), self.part(1, labels=["engine"]), self.part(1, labels=["repo:app", "repo:web"]),
               self.part(1, intake=True), self.part(1, fields={"parent": "ACME-7", "priority": "soon"})]
        for each in bad:
            self.now += 1
            self.assertEqual(self.create([each])[0], 400, each)
        self.assertEqual(self.fake.created, {})

    def test_a_part_is_filed_only_by_the_ticks_planner(self):
        """A `parts/` key comes only from the tick's job, whose planner
        checked the lead's parts: a scheduled job's identity, a ghost's
        ticket job, the session store's run and the lead's token are
        refused, and nothing is made."""
        def token(**change):
            return sign(claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, **change))
        schedule = token(job_workflow_ref=test_broker.SCHEDULE, workflow_ref=test_broker.SCHEDULE)
        self.assertEqual(self.create([self.part(1)], token=schedule), (403, {"error": "forbidden"}), "a scheduled job's grant")
        self.assertEqual(self.create([self.part(1)], token=token()), (403, {"error": "forbidden"}), "a ghost's ticket job")
        sessions = sign(test_broker.sessions_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.create([self.part(1)], token=sessions)[0], 403, "the session store's run")
        self.assertEqual(self.create([self.part(1)], authorization=f"Bearer {LEAD_TOKEN}")[0], 403, "the lead's token")
        self.assertEqual(self.fake.created, {})
        # Should a route ever let another grant through, the parts are still refused, by name.
        real = broker.authorise_feed
        calls = []

        def once(claims_, settings):
            calls.append(1)
            if len(calls) > 1:
                raise broker.Refused("wrong_workflow", claims_)
            return real(claims_, settings)
        with mock.patch.object(broker, "authorise_feed", once):
            status, answer = self.create([self.part(1)])
        self.assertEqual((status, answer["reason"]), (403, "a parts/ key is filed only by the tick's planner"))
        self.assertEqual(self.last()["reason"], "parts_only_from_the_ticks_planner")
        self.assertEqual(self.fake.created, {})
        with mock.patch.object(broker, "authorise_feed", once):
            calls.clear()
            self.assertEqual(self.create([item()])[0], 200, "other items take no second look")
        self.assertEqual(self.create([self.part(2)])[1]["results"][0]["result"], "created", "the tick's own job files a part")

    def test_parts_have_their_own_allowance_and_take_none_of_the_days(self):
        self.broker.creates = broker.CreateBudget(limit=1, clock=lambda: self.now)
        self.broker.part_creates = broker.CreateBudget(limit=2, clock=lambda: self.now)
        mixed = [item(key=f"lead/{0:032x}"), self.part(1), item(key=f"lead/{1:032x}"), self.part(2), self.part(3)]
        status, answer = self.create(mixed)
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual([r["key"] for r in answer["results"]], [i["key"] for i in mixed], "the results in the request's order")
        self.assertEqual([r["result"] for r in answer["results"]], ["created", "created", "refused", "created", "refused"])
        self.assertEqual((answer["results"][2]["why"], answer["results"][4]["why"]), ("daily_cap", "daily_cap"))
        self.assertEqual(self.last()["created"], 3)
        # Over the parts' allowance a part is refused, the day's still holds nothing more.
        self.now += 10
        self.assertEqual(self.create([self.part(4)])[1]["results"][0]["result"], "refused")
        self.assertEqual(self.create([item(key=f"lead/{2:032x}")])[1]["results"][0]["result"], "refused")

    def test_plane_has_no_cap_and_linear_has_its_own(self):
        """2026-12-18: 341 items were asked for in a day against a cap of 120."""
        self.broker.creates, self.broker.part_creates = broker.CreateBudget(clock=lambda: self.now), broker.CreateBudget(clock=lambda: self.now)
        self.broker.creates.take("example", 5000)
        self.assertEqual([r["result"] for r in self.create([item(key=f"lead/{9:032x}"), self.part(9)])[1]["results"]], ["created", "created"])
        self.assertEqual(broker.linear_limits({"a", "b"}, {"b", "c"}), {"c": broker.MAX_CREATES_PER_DAY}, "one with both files to Plane")
        budget = broker.CreateBudget(clock=lambda: self.now)
        budget.limits = {"c": 3}
        self.assertEqual((budget.take("c", 5), budget.take("a", 5000)), (3, 5000))
        self.assertEqual((budget.observed("c")["limit"], budget.observed("a")["limit"], budget.observed("a")["created"]), (3, None, 5000), "still counted")

    def test_the_items_document_carries_each_projects_catalog(self):
        """docs/tickets.md, "The tracker's catalog": names, dates and refs,
        never an id; the system's labels and the ready label left out."""
        self.now = test_broker.NOW  # 2027-01-15
        body = json.dumps({"projects": ["ACME"], "label": "ghost-ready"}).encode()
        status, payload = self.broker.handle("POST", "/v1/plane/items", {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11", body)
        self.assertEqual(status, 200, self.lines[-1])
        catalog = json.loads(payload)["projects"][0]["catalog"]
        self.assertEqual([m["name"] for m in catalog["modules"]], ["Ghost engine & store"])
        self.assertEqual(catalog["labels"], [{"name": "engine", "about": "The ghost engine."}])
        self.assertEqual(catalog["estimates"], [], "Plane 1.5.1 serves no estimates to the API")
        self.assertEqual(sorted(catalog["refs"]), ["ACME-10", "ACME-7", "ACME-8"], "open items only")
        self.assertEqual({c["name"]: c["when"] for c in catalog["cycles"]}, {"Week of 2026-11-30": "past", "Week of 2026-12-07": "past", "Week of 2026-11-23": "past"})
        # A cycle's progress as Plane counts it, for the weekly recap; none when Plane gives no counts.
        self.assertEqual([(c["name"], c.get("done"), c.get("total")) for c in catalog["cycles"]][:2],
                         [("Week of 2026-11-30", 5, 12), ("Week of 2026-12-07", None, None)])
        for word in (MODULE, CYCLE_NOW, ESTIMATE, POINT_S):
            self.assertNotIn(word, payload.decode())
        self.assertEqual(broker.catalog_cycles([{"name": "a", "start": "2026-11-30", "end": "2026-12-06"}, {"name": "b", "start": "2026-12-07", "end": "2026-12-13"},
                                               {"name": "c", "start": "2026-12-14", "end": "2026-12-20"}], "2026-12-01"),
                         [{"name": "a", "start": "2026-11-30", "end": "2026-12-06", "when": "current"}, {"name": "b", "start": "2026-12-07", "end": "2026-12-13", "when": "next"},
                          {"name": "c", "start": "2026-12-14", "end": "2026-12-20", "when": "later"}])

    def test_fields_and_catalog_labels_land_only_where_the_project_has_them(self):
        self.now = 1796256000  # 2026-12-02, in the cycle of 2026-11-30
        status, answer = self.create([item(labels=["engine", "made-up", "roadmap", "from:app#7"],
                                           fields={"module": "Ghost engine & store", "cycle": "next", "estimate": "M", "parent": "ACME-7", "due": "2026-12-15"}),
                                      item(key="lead/" + "b" * 32, labels=[], fields={"module": "Nope", "cycle": "current", "estimate": "XXL", "parent": "ACME-99"})])
        self.assertEqual(status, 200, self.lines[-1])
        first, second = answer["results"]
        self.assertEqual((first["labels"], first["fields"]), ("unknown", {"module": "ok", "cycle": "ok", "estimate": "unsupported", "parent": "ok", "due": "ok"}))
        self.assertEqual(second["fields"], {"module": "unknown", "cycle": "ok", "estimate": "unsupported", "parent": "unknown"})
        made = {held["external_id"]: held for held in self.fake.created.values()}
        rich = made["lead/" + "a" * 32]
        self.assertNotIn("estimate_point", rich)
        self.assertEqual((rich["parent"], rich["target_date"]), (test_broker.ITEM_A, "2026-12-15"))
        self.assertFalse([c for c in self.fake.calls if "/estimates/" in c[1]], "never asks Plane for estimates")
        names = {**{test_broker.OTHER_LABEL: "agent-filed", "44444444-4444-4444-8444-000000000001": "engine"}, **self.fake.made_labels}
        self.assertEqual(sorted(names[i] for i in rich["labels"]), ["agent-filed", "engine", "from:app#7", "kind:task", "roadmap"], "made-up is left off, never made")
        self.assertNotIn("made-up", self.fake.made_labels.values())
        plain = made["lead/" + "b" * 32]
        self.assertFalse({"estimate_point", "parent", "target_date"} & set(plain))
        routes = [route for route, _body in self.fake.memberships]
        self.assertEqual(routes, [f"projects/{PROJECT}/modules/{MODULE}/module-issues/", f"projects/{PROJECT}/cycles/{CYCLE_NEXT}/cycle-issues/",
                                  f"projects/{PROJECT}/cycles/{CYCLE_NOW}/cycle-issues/"])
        # An item without `fields` (a tick from before them) is made as before.
        self.assertNotIn("fields", self.create([item(key="lead/" + "c" * 32)])[1]["results"][0])

    def test_only_the_ticks_identity(self):
        work = sign(claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.create([item()], token=work), (403, {"error": "forbidden"}), "a lane's model job")
        lane_tick = sign(tick_claims(environment="agent-account-1"))
        self.assertEqual(self.create([item()], token=lane_tick)[0], 403)
        self.assertEqual(self.create([item()], authorization=f"Bearer {LEAD_TOKEN}"), (403, {"error": "forbidden"}), "the lead's token")
        self.assertEqual(self.create([item()], authorization="Bearer ")[0], 403)
        self.assertEqual(self.fake.created, {})
        # A token used once across the tick's routes.
        token = sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        self.assertEqual(self.create([item()], token=token)[0], 200)
        self.assertEqual(self.create([item(key="lead/" + "b" * 32)], token=token)[0], 403)

    def test_no_plane_or_no_token_is_404(self):
        os.remove(os.path.join(self.plane_dir, "example", broker.PLANE_TOKEN_FILE))
        self.assertEqual(self.create([item()])[0], 404)
        self.assertEqual(self.broker.creates.take("example", 40), 40, "nothing is counted for a refused request")

    def test_the_route_is_on_the_main_port_only(self):
        lead = broker.LeadPort(queue=self.broker.lead, feeds=self.broker.feeds, businesses=("example",), accounts_dir=self.dir.name, log=lambda **f: None)
        self.assertEqual(lead.handle("POST", "/v1/plane/create", {"authorization": f"Bearer {LEAD_TOKEN}"}, "192.0.2.12", b"{}")[0], 404)
        self.assertEqual(self.broker.handle("GET", "/v1/plane/create", {}, "192.0.2.11", b"")[0], 405)


class LinearCreating(FakeLinear):
    """FakeLinear, plus issues created with a client's id (a second one
    refused), the workspace's users, and labels made in a team."""

    def __init__(self, now):
        super().__init__(now)
        self.created = {}
        self.made_labels = {}

    def answer(self, operation, variables):
        if operation == "GhostIssue":
            held = self.created.get(variables["id"])
            if held:
                return {"issue": {"id": variables["id"], "identifier": held["identifier"], "url": held["url"]}}
            return [{"message": "Entity not found: Issue", "extensions": {"code": "INVALID_INPUT"}}]
        if operation == "GhostParent":
            if variables["id"] == "ENG-7":
                return {"issue": {"id": test_linear.ISSUE_A, "identifier": "ENG-7", "team": {"id": TEAM}}}
            return [{"message": "Entity not found: Issue", "extensions": {"code": "INVALID_INPUT"}}]
        if operation == "GhostIssueCreate":
            given = variables["input"]
            if given["id"] in self.created:
                return [{"message": "Issue with this id already exists"}]
            number = 100 + len(self.created)
            held = dict(given, identifier=f"ENG-{number}", url=f"https://linear.app/acme/issue/ENG-{number}/fix")
            self.created[given["id"]] = held
            return {"issueCreate": {"success": True, "issue": {"id": given["id"], "identifier": held["identifier"], "url": held["url"]}}}
        if operation == "GhostUsers":
            return {"users": {"nodes": list(linear_users())}}
        if operation == "GhostLabels":
            made = [{"id": i, "name": n, "team": {"id": t}} for i, (n, t) in self.made_labels.items() if n.casefold() == variables["label"].casefold()]
            found = super().answer(operation, variables)
            found["issueLabels"]["nodes"] += made
            return found
        if operation == "GhostLabelCreate":
            given = variables["input"]
            label_id = f"99999999-9999-4999-8999-{len(self.made_labels) + 1:012d}"
            self.made_labels[label_id] = (given["name"], given["teamId"])
            return {"issueLabelCreate": {"success": True, "issueLabel": {"id": label_id}}}
        return super().answer(operation, variables)


def linear_users():
    import test_linear
    return test_linear.USERS.values()


class LinearCreate(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.linear_dir = os.path.join(self.dir.name, "linear")
        os.makedirs(os.path.join(self.linear_dir, "example"))
        with open(os.path.join(self.linear_dir, "example", linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(LINEAR_TOKEN + "\n")
        self.fake = LinearCreating(self.now)
        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.broker.linear = linear.LinearDesk(sites, self.linear_dir, send=self.fake, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.broker.creates = broker.CreateBudget(clock=lambda: self.now)

    def create(self, items, token=None):
        body = json.dumps({"items": items}).encode()
        headers = {"authorization": f"Bearer {token or sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))}"}
        return self.broker.handle("POST", "/v1/linear/create", headers, "192.0.2.11", body)

    def test_an_issue_is_created_with_a_derived_id_and_escaped_markdown(self):
        status, answer = self.create([item(project="ENG")])
        self.assertEqual(status, 200, self.lines[-1])
        [result] = answer["results"]
        self.assertEqual((result["result"], result["ref"], result["url"], result["assignee"], result["labels"], result["link"]),
                         ("created", "ENG-100", "https://linear.app/acme/issue/ENG-100/fix", "ok", "ok", "ok"))
        [(ident, made)] = self.fake.created.items()
        self.assertEqual(ident, linear.issue_id("acme", "lead/" + "a" * 32))
        self.assertEqual(made["teamId"], TEAM)
        self.assertEqual(made["assigneeId"], LINEAR_MEMBER)
        self.assertIn("\\[this\\](https://evil.example)", made["description"], "a link in the text is escaped, not a link: its address shows")
        self.assertIn("\\@nick", made["description"])
        self.assertIn("\\<script>", made["description"])
        names = {i: n for i, (n, _t) in self.fake.made_labels.items()}
        self.assertEqual(sorted(names[i] for i in made["labelIds"]), ["agent-filed", "board:todo", "kind:task", "meeting:2026-11-29"])
        self.assertEqual(set(t for _n, t in self.fake.made_labels.values()), {TEAM}, "labels are made in the team")
        self.assertEqual(list(self.fake.attachments[ident]), ["https://linear.app/acme/document/call-2026-11-29"])

    def test_a_title_is_plain_and_the_markdown_escaped_exactly_once(self):
        status, _answer = self.create([item(project="ENG", title=TRICKY_TITLE, text=TRICKY_TEXT, labels=[], assignee="", link=None)])
        self.assertEqual(status, 200, self.lines[-1])
        [made] = self.fake.created.values()
        self.assertEqual(made["title"], TRICKY_TITLE)
        self.assertEqual(made["description"], linear.comment_markdown(TRICKY_TEXT, []))
        self.assertIn("\\<b>bold\\</b>", made["description"])
        self.assertIn("\U0001F680", made["description"])
        self.assertNotIn("\\\\", made["description"], "never escaped twice")
    def test_a_document_is_linears_markdown_escaped_once(self):
        status, _answer = self.create([item(project="ENG", doc=DOC)])
        self.assertEqual(status, 200, self.lines[-1])
        [made] = self.fake.created.values()
        self.assertEqual(made["description"].split("\n\n")[:3], ["### What this is", "The console's tests \\<wait> & hope.", "Second line."])
        self.assertIn("- **Files:** tests/test_console.py", made["description"])
        self.assertTrue(made["description"].endswith("For the system: key lead/" + "a" * 32))

    def test_fields_and_catalog_labels_land_only_where_the_team_has_them(self):
        """docs/tickets.md, "Creating items": the team's project, the current
        cycle, a value of its scale, a parent in the team and a due date go
        into IssueCreateInput; a catalog label is found by its group:name and
        never made; what the team lacks is said."""
        from test_linear import BUG, REPO_APP
        self.broker.linear._clock = lambda: 1796256000  # 2026-12-02, inside cycle 12
        status, answer = self.create([item(project="ENG", labels=["Bug", "repo:app", "made-up", "roadmap"],
                                           fields={"module": "funnel", "cycle": "current", "estimate": "5", "parent": "ENG-7", "due": "2026-12-15"}),
                                      item(key="lead/" + "b" * 32, project="ENG", labels=[], fields={"cycle": "next", "estimate": "4", "parent": "ENG-404"})])
        self.assertEqual(status, 200, self.lines[-1])
        first, second = answer["results"]
        self.assertEqual((first["labels"], first["fields"]), ("unknown", {"module": "ok", "cycle": "ok", "estimate": "ok", "parent": "ok", "due": "ok"}))
        self.assertEqual(second["fields"], {"cycle": "unknown", "estimate": "unknown", "parent": "unknown"})
        rich = self.fake.created[linear.issue_id("acme", "lead/" + "a" * 32)]
        self.assertEqual((rich["projectId"], rich["cycleId"], rich["estimate"], rich["parentId"], rich["dueDate"]),
                         ("d1d1d1d1-0000-4000-8000-000000000001", "c1c1c1c1-0000-4000-8000-000000000001", 5, test_linear.ISSUE_A, "2026-12-15"))
        self.assertIn(BUG, rich["labelIds"])
        self.assertIn(REPO_APP, rich["labelIds"])
        self.assertNotIn("made-up", [n for n, _t in self.fake.made_labels.values()])
        plain = self.fake.created[linear.issue_id("acme", "lead/" + "b" * 32)]
        self.assertFalse({"projectId", "cycleId", "estimate", "parentId", "dueDate"} & set(plain))

    def test_the_same_key_twice_is_one_issue(self):
        self.create([item(project="ENG")])
        [again] = self.create([item(project="ENG", title="Another")])[1]["results"]
        self.assertEqual((again["result"], again["ref"]), ("present", "ENG-100"))
        self.assertEqual(len(self.fake.created), 1)
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "GhostIssueCreate"]), 1)
        # Another workspace's same key is another id.
        self.assertNotEqual(linear.issue_id("acme", "lead/x"), linear.issue_id("other", "lead/x"))

    def test_a_guest_is_no_assignee(self):
        [result] = self.create([item(project="ENG", assignee="visitor")])[1]["results"]
        self.assertEqual(result["assignee"], "unknown")
        self.assertNotIn("assigneeId", list(self.fake.created.values())[0])
        self.assertNotIn(LINEAR_GUEST, json.dumps(self.fake.created))

    def test_another_workspace_is_refused_before_anything_is_written(self):
        self.fake.url_key = "someone-else"
        self.assertEqual(self.create([item(project="ENG")]), (502, {"error": "linear did not answer as expected"}))
        line = [entry for entry in self.lines if entry.get("event") == "linear_create"][-1]
        self.assertEqual(line["reason"], "other_workspace")
        self.assertFalse([c for c in self.fake.calls if c[0] in ("GhostIssueCreate", "GhostLabelCreate")])
        self.assertEqual(self.broker.creates.take("example", 40), 40, "nothing is counted")

    def test_the_daily_cap(self):
        self.broker.creates = broker.CreateBudget(limit=1, clock=lambda: self.now)
        results = self.create([item(project="ENG"), item(project="ENG", key="lead/" + "b" * 32)])[1]["results"]
        self.assertEqual([(r["result"], r["why"]) for r in results], [("created", "ok"), ("refused", "daily_cap")])
        self.now += 1
        self.assertEqual(self.create([item(project="ENG")])[1]["results"][0]["result"], "present")

    def test_an_unknown_team(self):
        [result] = self.create([item(project="NOPE")])[1]["results"]
        self.assertEqual((result["result"], result["why"]), ("failed", "unknown_team"))


if __name__ == "__main__":
    unittest.main()
