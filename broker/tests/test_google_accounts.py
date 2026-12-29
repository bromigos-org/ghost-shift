"""Several Google accounts for one business (google_desk.py; docs/google.md,
"Several accounts"): the default account in the business's folder, a
founder's own account in `<business>@<name>`, each with its own sign-in and
its own customer-data marking. Reads merge the accounts a run may use, each
item saying its account; an act acts as one account; a run never reaches
an account it was not granted.

Two stand-ins for Google (FakeGoogle, one per account), told apart by the
refresh token: no real call, no real account.

    python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import google_desk as gd  # noqa: E402
import test_broker  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402
from test_google import DOC, NOTES, REFRESH, WORK, FakeGoogle, desk, write_credentials  # noqa: E402
from test_observe import observe_claims  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

NICK_REFRESH = "1//refresh-" + "n" * 40
NICK_NOTES = "doc-nick-notes1"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class NickGoogle(FakeGoogle):
    """A founder's own account: its own primary calendar, none of the
    business's group calendars, and its own call on the 29th (Meet lists
    only the calls an account organised)."""

    def __init__(self):
        super().__init__()
        self.events = {"primary": [
            {"id": "evtnick0001", "summary": "Investor intro", "start": {"dateTime": "2026-11-30T15:00:00-08:00"},
             "end": {"dateTime": "2026-11-30T15:30:00-08:00"}, "hangoutLink": "https://meet.google.com/xyz-abcd-efg"},
            # The founders' call is on both accounts' calendars: once in the merge.
            copy.deepcopy(self.events["primary"][0])]}
        self.files[NICK_NOTES] = {"name": "Investor intro - Notes by Gemini", "mimeType": gd.GOOGLE_DOC, "parents": [NOTES], "size": "100",
                                  "text": "Investor asked for the deck.\n"}
        # 17:00 on the 29th in Los Angeles: an hour before the business's call.
        self.records = [{"name": "conferenceRecords/rec-nick", "startTime": "2026-11-30T01:00:00Z", "endTime": "2026-11-30T01:30:00Z"}]
        self.artifacts = {"rec-nick": {"smartNotes": [{"state": "FILE_GENERATED", "docsDestination": {"document": NICK_NOTES}}], "transcripts": []}}

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if parts.path.startswith("/calendar/v3/calendars/") and urllib.parse.unquote(parts.path.split("/")[4]) not in self.events:
            self.calls.append((method, url, dict(headers), body))
            return 404, {}, b'{"error": {"code": 404}}'
        return super().__call__(method, url, headers, body, timeout)


LOOKS = ("nextPageToken,files(id,name,mimeType,parents)", "nextPageToken,files(id,mimeType,parents,shortcutDetails(targetId,targetMimeType))")


class Accounts:
    """Google as two accounts: the token endpoint picks the account by its
    refresh token, every other call by the access token it issued."""

    def __init__(self, default, nick):
        self.by_refresh = {REFRESH: ("default", default), NICK_REFRESH: ("nick", nick)}
        self.by_access, self.used, self.looked = {}, [], []

    def __call__(self, method, url, headers, body, timeout):
        if url == gd.TOKEN_URL:
            form = dict(urllib.parse.parse_qsl(body.decode()))
            name, fake = self.by_refresh[form["refresh_token"]]
            form["refresh_token"] = REFRESH
            status, answer_headers, raw = fake(method, url, headers, urllib.parse.urlencode(form).encode(), timeout)
            if status == 200:
                data = json.loads(raw)
                data["access_token"] += "-" + name
                self.by_access[data["access_token"]] = (name, fake)
                raw = json.dumps(data).encode()
            return status, answer_headers, raw
        name, fake = self.by_access[headers["Authorization"].split(" ", 1)[1]]
        # The broker's own look for folders closed by their name (google_desk.py `closed_ids`) goes through every account,
        # whoever asks, and answers no run: kept apart, and held to ids and folder names.
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if method == "GET" and query.get("fields") in LOOKS:
            assert url.startswith("https://www.googleapis.com/drive/v3/files?"), url
            assert "name" not in query["fields"] or query["q"].startswith(f"mimeType = '{gd.FOLDER}'"), "a file's name is never asked for"
            self.looked.append(name)
        else:
            self.used.append(name)
        return fake(method, url, headers, body, timeout)


def write_account(directory, business="example", name="nick", refresh=NICK_REFRESH, marking=None, use=None):
    folder = f"{business}@{name}"
    write_credentials(directory, folder, refresh)
    if marking is not None:
        with open(os.path.join(directory, folder, "customer_data"), "w", encoding="utf-8") as handle:
            json.dump(marking, handle)
    if use is not None:
        with open(os.path.join(directory, folder, "use"), "w", encoding="ascii") as handle:
            handle.write(use + "\n")


class TwoAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        # The founder's own account: its Work folder holds customers' material, by the founder's own marking.
        write_account(self.tmp.name, marking={"folders": [WORK]})
        self.default, self.nick = FakeGoogle(), NickGoogle()
        self.google = Accounts(self.default, self.nick)
        self.notes = []
        self.desk = desk(fake=self.google, directory=self.tmp.name)
        self.desk.note = lambda business, account, reason: self.notes.append((business, account, reason))
        self.both = ("default", "nick")

    def test_the_accounts_come_from_the_folders(self):
        os.makedirs(os.path.join(self.tmp.name, "example@Bad"))
        os.makedirs(os.path.join(self.tmp.name, "other@nick"))
        os.makedirs(os.path.join(self.tmp.name, "example@default"))
        self.assertEqual(self.desk.accounts("example"), ["default", "nick"], "a name of the right shape only, and only this business's")
        self.assertEqual((gd.account_folder("example", "default"), gd.account_folder("example", "nick")), ("example", "example@nick"))
        self.assertEqual((gd.book_name("default"), gd.book_name("nick-own")), ("google", "google_nick_own"))
        self.assertTrue(self.desk.signed_in("example", "nick"))
        self.assertIsNone(gd.parse_accounts(["Nick"]))
        self.assertIsNone(gd.parse_accounts([]))
        self.assertIsNone(gd.parse_accounts("all"))
        self.assertEqual(gd.parse_accounts(["nick", "default", "nick"]), ("nick", "default"))

    def test_two_accounts_with_different_markings(self):
        # The business's configuration marks its Customers folder; the founder marked their own Work folder.
        with self.assertRaises(gd.Refusal) as refused:
            self.desk.read("example", "file", {"file_id": DOC, "account": "nick"}, self.both)
        self.assertIn("customer data", refused.exception.why, "the founder's own marking holds for their account")
        with self.assertRaises(gd.Refusal):
            self.desk.read("example", "file", {"file_id": DOC}, ("default",))
        listed = self.desk.read("example", "files", {"folder": WORK}, ("nick",))["files"]
        self.assertTrue(listed and all(f["name"] is None and f["customer_data"] and f["account"] == "nick" for f in listed))
        merged = self.desk.read("example", "files", {"folder": WORK}, self.both)["files"]
        plan = next(f for f in merged if f["id"] == DOC)
        self.assertEqual((plan["name"], plan["customer_data"]), (None, True), "a file both reach is withheld when either holds it as customer data")
        # Every account's marking holds for every account of the business: a folder that holds customers' material does whoever sees it.
        write_account(self.tmp.name, marking={"none": True})
        self.assertEqual(self.desk.read("example", "file", {"file_id": DOC}, ("default",))["file"]["account"], "default")

    def test_a_named_account_needs_its_own_marking(self):
        os.remove(os.path.join(self.tmp.name, "example@nick", "customer_data"))
        with self.assertRaises(gd.GoogleError) as failed:
            self.desk.read("example", "calendar", {"calendars": ["main"]}, ("nick",))
        self.assertEqual(failed.exception.reason, "customer_data_not_marked", "the configuration's marking was given for the default account")
        answer = self.desk.read("example", "calendar", {"calendars": ["main"]}, self.both)
        self.assertEqual(answer["unread"], [{"account": "nick", "reason": "customer_data_not_marked"}])
        self.assertEqual({e["account"] for e in answer["events"]}, {"default"})
        self.assertNotIn("nick", self.google.used, "an unmarked account is never called")

    def test_calendar_reads_merge_with_the_account_on_each_event(self):
        answer = self.desk.read("example", "calendar", {"days": 3}, self.both)
        by_id = {e["id"]: e["account"] for e in answer["events"]}
        self.assertEqual(by_id["evtnick0001"], "nick")
        self.assertEqual(by_id["evtcall0001"], "default", "an event both see is listed once")
        self.assertEqual(list(by_id).count("evtcall0001"), 1)
        self.assertNotIn("unread", answer, "a business calendar the founder's account cannot see is not an error")

    def test_a_meet_read_finds_one_call_under_each(self):
        answer = self.desk.read("example", "meeting", {"date": "2026-11-29"}, self.both)
        self.assertEqual(sorted((c["account"], c["ref"]) for c in answer["meetings"]), [("default", "rec-29"), ("nick", "rec-nick")])
        self.assertEqual((answer["meeting"]["account"], answer["meeting"]["ref"]), ("default", "rec-29"), "the newest call in full")
        self.assertIn("Ship the brief", answer["meeting"]["text"])
        only = self.desk.read("example", "meeting", {"date": "2026-11-29", "account": "nick"}, self.both)
        self.assertEqual((only["meeting"]["account"], [c["account"] for c in only["meetings"]]), ("nick", ["nick"]))
        self.assertIn("Investor asked for the deck", only["meeting"]["text"])

    def test_an_act_as_the_non_default_account(self):
        result = self.desk.act("example", "doc_create", {"title": "Deck notes", "text": "Send the deck.", "account": "nick"}, "a1", "run-1.1", self.both)
        self.assertEqual(result["account"], "nick")
        self.assertEqual(self.google.used[-2:], ["nick", "nick"], "the document was made by the founder's own account")
        self.assertEqual(self.default.made, 0)
        plain = self.desk.act("example", "folder_create", {"name": "Board"}, "a2", "run-1.1", self.both)
        self.assertEqual(plain["account"], "default", "without a name, the business's default account")
        self.assertIn(("example", "nick", None), self.notes)
        again = self.desk.act("example", "doc_create", {"title": "Deck notes", "text": "Send the deck.", "account": "nick"}, "a1", "run-1.1", self.both)
        self.assertTrue(again["repeated"])
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "doc_create", {"title": "Deck notes", "text": "Send the deck."}, "a1", "run-1.1", self.both)

    def test_a_run_granted_one_cannot_read_the_other(self):
        with self.assertRaises(gd.Refusal) as refused:
            self.desk.read("example", "calendar", {"account": "nick"}, ("default",))
        self.assertEqual(refused.exception.why, "account: not one this run may use")
        with self.assertRaises(gd.Refusal):
            self.desk.act("example", "doc_create", {"title": "x", "account": "nick"}, "a3", "run-1.1", ("default",))
        answer = self.desk.read("example", "meeting", {"date": "2026-11-29"}, ("default",))
        self.assertEqual([c["account"] for c in answer["meetings"]], ["default"])
        self.desk.read("example", "files", {}, ("default",))
        self.assertNotIn("nick", self.google.used, "the founder's own account was never called")
        granted_nick = self.desk.read("example", "calendar", {"calendars": ["main"]}, ("nick",))
        self.assertEqual({e["account"] for e in granted_nick["events"]}, {"nick"})

    def test_who_may_use_an_account(self):
        write_account(self.tmp.name, name="board", refresh=NICK_REFRESH, marking={"none": True}, use="meeting")
        self.assertEqual(self.desk.granted("example"), ("default", "nick"), "every account the business connected for its agents")
        self.assertEqual(self.desk.granted("example", meeting_agent=True), ("default", "board", "nick"), "the meeting agent also those kept for it")
        self.assertEqual(self.desk.granted("example", ("nick", "board")), ("nick",), "a narrowing never reaches more")
        self.assertEqual(self.desk.use("example", "board"), "meeting")
        with open(os.path.join(self.tmp.name, "example@board", "use"), "w", encoding="ascii") as handle:
            handle.write("everyone\n")
        self.assertEqual(self.desk.use("example", "board"), "meeting", "an unknown word is the narrower")


class Routes(SessionCase):
    """The grant from the ticket to the session route, the identity route,
    the credential book per account, and the state file."""

    def setUp(self):
        super().setUp()
        self.gdir = os.path.join(self.dir.name, "google")
        write_credentials(self.gdir)
        write_account(self.gdir, marking={"none": True})
        self.default, self.nick = FakeGoogle(), NickGoogle()
        self.fakes = Accounts(self.default, self.nick)
        self.broker.google = desk(fake=self.fakes, directory=self.gdir)
        self.gport = broker.GooglePort(desk=self.broker.ghost_sessions, google=self.broker.google, book=self.broker.book, clock=lambda: self.now,
                                       log=lambda **f: self.lines.append(f))
        self.both = broker.GrantPort(broker.MediaPort(desk=self.broker.media, log=lambda **f: None), self.port, self.gport)

    def grant_with(self, body_extra=None, purpose="author"):
        body = {"purpose": purpose, "session_anchor": ANCHOR, **(body_extra or {})}
        status, answer = self.ask(sign(test_broker.claims()), purpose, json.dumps(body).encode())
        if status != 200:
            return status, None
        status, answer = self.redeem(answer["ticket"])
        self.assertEqual(status, 200)
        return status, answer["session"]

    def google(self, grant, body):
        return self.both.handle("POST", "/v1/session/google", {"authorization": f"Bearer {grant}"}, "192.0.2.30", json.dumps(body).encode())

    def test_a_run_gets_every_account_by_default(self):
        _status, session = self.grant_with()
        self.assertEqual(session["google_accounts"], ["default", "nick"])
        status, answer = self.google(session["grant"], {"op": "calendar", "args": {"calendars": ["main"]}})
        self.assertEqual(status, 200)
        self.assertEqual({e["account"] for e in answer["events"]}, {"default", "nick"})

    def test_a_run_narrowed_to_one_cannot_read_or_act_as_the_other(self):
        _status, session = self.grant_with({"google": ["default"]})
        self.assertEqual(session["google_accounts"], ["default"])
        status, answer = self.google(session["grant"], {"op": "meeting", "args": {"date": "2026-11-29", "account": "nick"}})
        self.assertEqual((status, answer["why"]), (422, "account: not one this run may use"))
        status, answer = self.google(session["grant"], {"op": "doc_create", "key": "n1", "args": {"title": "x", "account": "nick"}})
        self.assertEqual(status, 422)
        status, answer = self.google(session["grant"], {"op": "meeting", "args": {"date": "2026-11-29"}})
        self.assertEqual([c["account"] for c in answer["meetings"]], ["default"])
        self.assertNotIn("nick", self.fakes.used)
        self.assertEqual(self.grant_with({"google": "all"})[0], 403, "a narrowing of another shape gets no ticket")
        self.assertEqual(self.grant_with({"google": ["Nick"]})[0], 403)

    def test_a_ghost_opening_a_calls_notes_is_logged_never_its_title(self):
        note = "1NicksCallNotes000001"
        self.nick.files[note] = {"name": "Investor intro - Notes by Gemini", "mimeType": gd.GOOGLE_DOC, "parents": [], "size": "9", "text": "words"}
        _status, session = self.grant_with()
        status, answer = self.google(session["grant"], {"op": "file", "args": {"file_id": note, "account": "nick"}})
        self.assertEqual(status, 200, answer)
        self.google(session["grant"], {"op": "file", "args": {"file_id": DOC, "account": "default"}})
        self.google(session["grant"], {"op": "meeting", "args": {"date": "2026-11-29", "account": "nick"}})
        said = [l for l in self.lines if l.get("event") == "call_notes"]
        self.assertEqual([(l["by"], l["op"], l["account"]) for l in said], [("ghost", "file", "nick"), ("ghost", "meeting", "nick")])
        self.assertEqual((said[0]["id"], said[0]["business"]), (note, "example"))
        self.assertTrue(said[0]["run_id"])
        self.assertNotIn("Investor", json.dumps(said))

    def test_the_wrap_ups_read_is_not_an_opening_a_jobs_by_id_is(self):
        note = "1NicksCallNotes000001"
        self.nick.files[note] = {"name": "Investor intro - Notes by Gemini", "mimeType": gd.GOOGLE_DOC, "parents": [], "size": "9", "text": "words"}
        lines = []
        self.broker.log = lambda **f: lines.append(f)
        self.assertEqual(self.broker._google_one("example", "meeting", {"date": "2026-11-29"}, ("default", "nick"))["status"], "ok")
        self.assertEqual([l for l in lines if l.get("event") == "call_notes"], [])
        self.assertEqual(self.broker._google_one("example", "file", {"file_id": note}, ("default", "nick"))["status"], "ok")
        self.assertEqual([(l["by"], l["id"]) for l in lines if l.get("event") == "call_notes"], [("job", note)])

    def test_an_act_as_the_founders_account_is_recorded_as_that_account(self):
        _status, session = self.grant_with()
        status, answer = self.google(session["grant"], {"op": "doc_create", "key": "d1", "args": {"title": "Deck notes", "account": "nick"}})
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["result"]["account"], "nick")
        (event,) = self.store.appended()
        self.assertTrue(event["payload"]["text"].startswith('Google (as the nick account): created the document "Deck notes"'))
        line = [l for l in self.lines if l.get("event") == "google"][-1]
        self.assertEqual(line["account"], "nick")

    def test_a_meeting_only_account_is_the_desks(self):
        write_account(self.gdir, name="board", refresh=NICK_REFRESH, marking={"none": True}, use="meeting")
        _status, session = self.grant_with()
        self.assertEqual(session["google_accounts"], ["default", "nick"], "kept for the meeting agent: not an author's")
        self.settings.sessions.purposes["example"] = ("author", "desk")
        self.assertEqual(self.broker.google.granted("example", (), True), ("default", "board", "nick"))

    def test_the_credential_book_and_the_list_per_account(self):
        self.nick.token_error = "invalid_grant"
        _status, session = self.grant_with()
        status, answer = self.google(session["grant"], {"op": "calendar", "args": {"calendars": ["main"]}})
        self.assertEqual(status, 200, "one account that needs signing in again does not blind the run")
        self.assertEqual(answer["unread"], [{"account": "nick", "reason": "consent_needed"}])
        items = {c["name"]: c for c in self.broker.credentials("example") if c["service"] == "google"}
        self.assertEqual(sorted(items), ["google", "google_nick"])
        self.assertEqual(items["google_nick"]["refused_reason"], "consent_needed")
        self.assertIsNone(items["google"]["refused_reason"])
        self.assertIsNotNone(items["google"]["last_ok"])

    def test_the_identity_route_narrows_and_reads_every_account_by_default(self):
        def read(body, claims=None):
            self.now += 1
            token = sign(claims or observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, jti=f"j-{self.now}"))
            status, payload = self.broker.handle("POST", "/v1/google/read", {"authorization": f"Bearer {token}"}, "192.0.2.50", json.dumps(body).encode())
            return status, json.loads(payload) if isinstance(payload, bytes) else payload

        meeting = [{"op": "meeting", "args": {"date": "2026-11-29"}}]
        status, answer = read({"schema": 1, "reads": meeting})
        self.assertEqual(status, 200)
        self.assertEqual(sorted(c["account"] for c in answer["results"][0]["data"]["meetings"]), ["default", "nick"])
        status, answer = read({"schema": 1, "reads": meeting, "accounts": ["default"]})
        self.assertEqual([c["account"] for c in answer["results"][0]["data"]["meetings"]], ["default"])
        self.assertEqual(read({"schema": 1, "reads": meeting, "accounts": "all"})[0], 400)
        status, answer = read({"schema": 1, "reads": meeting, "accounts": ["someone"]})
        self.assertEqual(answer["results"][0]["status"], "refused", "a name the business has not connected reaches nothing")

    def test_the_state_file_keeps_each_grants_accounts(self):
        _status, session = self.grant_with({"google": ["nick"]})
        snapshot = self.broker.ghost_sessions.grants.snapshot(self.now)
        self.assertIn(["nick"], [g["google"] for g in snapshot.values()])
        again = broker.SessionGrants()
        again.restore(json.loads(json.dumps(snapshot)), self.now)
        self.assertEqual(again.find(session["grant"], self.now).google, ("nick",))
        old = {k: {f: v for f, v in g.items() if f != "google"} for k, g in snapshot.items()}
        again = broker.SessionGrants()
        again.restore(old, self.now)
        self.assertEqual(again.find(session["grant"], self.now).google, (), "a state file from before: the default account")
        status, body = self.ask(sign(test_broker.claims(jti="t-2", run_id="99")), "author",
                                json.dumps({"purpose": "author", "session_anchor": ANCHOR, "google": ["nick"]}).encode())
        tickets = self.broker.memory.snapshot(self.now)["tickets"]
        self.assertIn(["nick"], [t["google"] for t in tickets.values()])
        memory = broker.Memory()
        memory.restore(json.loads(json.dumps({"tickets": tickets})), self.now)


# The founders' own call, organised on a founder's own calendar: never a
# shareable calendar (docs/schedules.md, "Before a call").
CALL_HERE = {"id": "evtnickcall1", "summary": "Founders Command Center", "start": {"dateTime": "2026-12-01T09:00:00-08:00"},
             "end": {"dateTime": "2026-12-01T09:30:00-08:00"}, "hangoutLink": "https://meet.google.com/abc-mnop-xyz",
             "organizer": {"email": "nick@example.com", "self": True}, "description": "Private agenda words"}


class FoundersCallByCode(Routes):
    """A call is found by its Meet code through the connection that
    organises it, from a calendar nobody marked shareable; every other event
    read there stays in the broker: never in the store's answer, the tick's
    or a job's."""

    def setUp(self):
        super().setUp()
        self.nick.events["primary"].append(copy.deepcopy(CALL_HERE))

    def tick(self, body):
        self.now += 1
        stamp = dict(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295, jti=f"tick-{self.now}")
        status, payload = self.broker.handle("POST", "/v1/google/calendar", {"authorization": f"Bearer {sign(tick_claims(**stamp))}"}, "192.0.2.60",
                                             json.dumps(body).encode())
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_the_founders_call_is_found_on_a_calendar_that_is_not_shareable(self):
        self.assertNotIn("main", self.broker.google.sites["example"].shareable, "the founder's primary is `main`, not shareable")
        status, answer = self.tick({"schema": 1, "days": 14, "calls": True})
        self.assertEqual(status, 200, self.lines[-1])
        mine = [c for c in answer["calls"] if c["id"] == "evtnickcall1"]
        self.assertEqual(mine, [{"id": "evtnickcall1", "start": "2026-12-01T09:00:00-08:00", "end": "2026-12-01T09:30:00-08:00", "all_day": False,
                                 "kind": "call", "calendar": "main", "account": "nick", "organizer": True, "seat": False, "founders": True,
                                 "outside": False}])
        self.assertIn("nick", self.fakes.used, "read through the founder's own connection")

    def test_an_event_without_the_code_is_never_answered(self):
        status, answer = self.tick({"schema": 1, "days": 14, "calls": True})
        self.assertEqual(status, 200)
        # The store's part is the shareable calendar's, as before: the founder's call is not in it.
        self.assertEqual([e["id"] for e in answer["events"]], ["evtweekly01"])
        self.assertTrue(all(c["founders"] or c["seat"] for c in answer["calls"]))
        self.assertNotIn("evtnick0001", {c["id"] for c in answer["calls"]}, "another Meet code: never answered")
        self.assertNotIn("evtprivate1", {c["id"] for c in answer["calls"]})
        said = json.dumps(answer["calls"]) + json.dumps(self.lines)
        for words in ("Founders Command Center", "Investor intro", "Doctor visit", "Private agenda words", "nick@example.com", "meet.google.com"):
            self.assertNotIn(words, said, "ids, times and flags only")
        # Without `calls` (the session step, for the store), the answer is exactly as before.
        status, plain = self.tick({"schema": 1, "days": 14})
        self.assertEqual((status, "calls" in plain), (200, False))
        self.assertNotIn("evtnickcall1", json.dumps(plain))
        self.assertEqual(self.tick({"schema": 1, "days": 14, "calls": False})[0], 400)

    def test_a_job_reads_only_the_calls_and_writes_on_the_organisers_copy(self):
        _status, session = self.grant_with()
        status, answer = self.google(session["grant"], {"op": "calendar", "args": {"days": 14, "calls": True}})
        self.assertEqual(status, 200, answer)
        self.assertEqual({e["id"] for e in answer["events"]}, {"evtcall0001", "evtweekly01", "evtnickcall1"}, "the founders' code only")
        self.assertNotIn("title", json.dumps(answer["events"]))
        (place,) = [e for e in answer["events"] if e["id"] == "evtnickcall1"]
        status, made = self.google(session["grant"], {"op": "event_update", "key": "notes-1", "args": {
            "calendar": place["calendar"], "event_id": "evtnickcall1", "account": place["account"], "block_name": "call-prep", "block": "Agenda."}})
        self.assertEqual(status, 200, made)
        (written,) = [e for e in self.nick.events["primary"] if e["id"] == "evtnickcall1"]
        self.assertIn("Agenda.", written["description"])
        self.assertTrue(written["description"].startswith("Private agenda words"), "the founders' own words kept")
        self.assertEqual(self.google(session["grant"], {"op": "calendar", "args": {"calls": True, "calendars": ["main"]}})[0], 422)

    def test_a_business_with_no_code_and_no_seat_reads_nothing_for_it(self):
        site = self.broker.google.sites["example"]
        self.broker.google.sites["example"] = gd._replace(site, meeting_codes=(), seat="")
        before = len(self.fakes.used)
        self.assertEqual(self.broker.google.calls_ahead("example", gd.datetime(2026, 11, 30, tzinfo=gd.timezone.utc),
                                                        gd.datetime(2026, 12, 14, tzinfo=gd.timezone.utc)), [])
        self.assertEqual(len(self.fakes.used), before)


if __name__ == "__main__":
    unittest.main()
