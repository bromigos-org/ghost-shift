"""A folder named as not for everyone ("Founders only - never send") is
closed to every agent (docs/google.md, "Folders closed by their name"):
nested files, files shared straight out of it, shortcuts in and to it. Two
accounts that see different parts of one Drive.

    python3 -m unittest discover -s broker/tests -p test_closed_folders.py
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import secretpaths  # noqa: E402
import seatreads as SR  # noqa: E402
from test_google import FakeGoogle, desk, write_credentials  # noqa: E402
from test_google_accounts import Accounts, write_account  # noqa: E402

SHORTCUT = "application/vnd.google-apps.shortcut"
NROOT, AROOT = "0NickRootFolder00001", "0AdminRootFolder0001"
CLOSED, ONE, TWO, TEAM = "1ClosedFolder0000001", "1LevelOneFolder00001", "1LevelTwoFolder00001", "1TeamFolder000000001"
TOP, DEEP, SHARED, TARGET, IN_CUT, OUT_CUT, PLAN, LOOSE = ("1TopOfClosedDoc00001", "1TwoFoldersDeepDoc01", "1SharedStraightOut01", "1PointedAtDoc0000001",
                                                          "1ShortcutInside00001", "1ShortcutToClosed001", "1TeamPlanDoc00000001", "1LooseSharedDoc00001")
HIDDEN = {CLOSED, ONE, TWO, TOP, DEEP, SHARED, TARGET, IN_CUT, OUT_CUT}
NICK = "nick@example.com"
CONFIG = {"businesses": {"example": {"own_domains": ["example.com"], "time_zone": "America/Los_Angeles", "calendars": {"main": "primary"},
                                     "customer_data": {"folders": [], "shared_drives": [], "labels": [], "calendars": []}}}}


def drive():
    doc, folder = gd.GOOGLE_DOC, gd.FOLDER
    return {
        NROOT: ("My Drive", folder, None), AROOT: ("My Drive", folder, None), TEAM: ("Team", folder, AROOT),
        CLOSED: ("Founders only - never send", folder, NROOT), ONE: ("2026", folder, CLOSED), TWO: ("drafts", folder, ONE),
        TOP: ("Top notes", doc, CLOSED), DEEP: ("Buyout terms", doc, TWO), SHARED: ("Cap table", doc, ONE), TARGET: ("Pointed at", doc, TEAM),
        IN_CUT: ("Pointer", SHORTCUT, CLOSED), OUT_CUT: ("Buyout link", SHORTCUT, TEAM), PLAN: ("Team plan", doc, TEAM), LOOSE: ("Loose note", doc, NROOT)}


class Sees(FakeGoogle):
    """One account's view of the Drive: what it does not see is 404, and a file's folder is left out when it does not see the folder."""

    def __init__(self, tree, sees):
        super().__init__()
        self.tree, self.sees, self.down = tree, set(sees), False

    def row(self, file_id):
        name, mime, parent = self.tree[file_id]
        out = {"id": file_id, "name": name, "mimeType": mime, "modifiedTime": "2026-11-30T01:00:00.000Z", "webViewLink": f"https://docs.google.com/d/{file_id}/view",
               "owners": [{"emailAddress": "admin@example.com" if file_id in (AROOT, TEAM, TARGET, OUT_CUT, PLAN) else NICK}]}
        if parent in self.sees:
            out["parents"] = [parent]
        if mime == SHORTCUT:
            out["shortcutDetails"] = {"targetId": TARGET if file_id == IN_CUT else DEEP, "targetMimeType": gd.GOOGLE_DOC}
        return out

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if parts.netloc != "www.googleapis.com" or not parts.path.startswith("/drive/v3/files"):
            return super().__call__(method, url, headers, body, timeout)
        self.calls.append((method, url, dict(headers), body))
        if self.down:
            return 503, {}, b"{}"
        rest = [p for p in parts.path[len("/drive/v3/files"):].split("/") if p]
        if rest:
            if rest[0] not in self.sees:
                return 404, {}, b'{"error": {"code": 404}}'
            return (200, {}, b"WORDS OF " + self.tree[rest[0]][0].encode()) if rest[1:] == ["export"] else self.ok(self.row(rest[0]))
        q = dict(urllib.parse.parse_qsl(parts.query)).get("q", "")
        rows = [self.row(f) for f in self.tree if f in self.sees]
        if f"mimeType = '{gd.FOLDER}'" in q:
            rows = [r for r in rows if r["mimeType"] == gd.FOLDER]
        if f"mimeType != '{gd.FOLDER}'" in q:
            rows = [r for r in rows if r["mimeType"] != gd.FOLDER]
        inside = set(re.findall(r"'([^']+)' in parents", q))
        if inside:
            rows = [r for r in rows if inside & set(r.get("parents") or [])]
        named = re.search(r"name contains '([^']+)'", q)
        if named:
            rows = [r for r in rows if named[1].lower() in r["name"].lower()]
        return self.ok({"files": rows})


class Closed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        write_account(self.tmp.name, marking={"none": True})
        with open(os.path.join(self.tmp.name, "example", "customer_data"), "w", encoding="utf-8") as handle:
            handle.write('{"none": true}')
        with open(os.path.join(self.tmp.name, "example@nick", "account"), "w", encoding="utf-8") as handle:
            handle.write(NICK + "\n")
        self.tree = drive()
        self.admin = Sees(self.tree, {AROOT, TEAM, PLAN, TARGET, OUT_CUT, SHARED, LOOSE})     # SHARED and LOOSE were shared with it
        self.nick = Sees(self.tree, {NROOT, CLOSED, ONE, TWO, TOP, DEEP, SHARED, IN_CUT, TARGET, TEAM, LOOSE})
        self.now = 1000.0
        self.google = Accounts(self.admin, self.nick)
        self.desk = desk(CONFIG, self.google, self.tmp.name)
        self.desk.monotonic = lambda: self.now
        self.both = ("default", "nick")
        self.reader = SR.SeatReader(self.desk, None, ["example"], log=lambda **f: None)

    def refused(self, do, what):
        """Refused as closed, or not there at all for the one account asked; never for another reason."""
        with self.assertRaises((gd.Refusal, gd.GoogleError), msg=what) as no:
            do()
        why = getattr(no.exception, "why", None) or no.exception.reason
        self.assertIn(why, (gd.CLOSED_REFUSAL, "folder: outside the folders this business works in", "not_found"), what)

    def touched(self):
        """Calls that read a closed file's text or changed anything."""
        return [u for fake in (self.admin, self.nick) for m, u, *_r in fake.calls if "/drive/" in u and (m != "GET" or "/export" in u or "alt=media" in u)]

    def test_what_the_admin_account_sees_has_no_folder(self):
        self.assertNotIn("parents", self.admin.row(SHARED), "the case this file is about: nothing on it says where it lives")

    def test_nothing_opens_one_not_two_folders_deep_nor_shared_straight_out(self):
        for file_id in (TOP, DEEP, SHARED, TARGET, IN_CUT, OUT_CUT):
            for accounts in (self.both, ("default",), ("nick",)):
                self.refused(lambda: self.desk.read("example", "file", {"file_id": file_id}, accounts), (self.tree[file_id][0], accounts))
            said = self.reader.answer("example", "document", {"file_id": file_id})
            self.assertNotEqual(said["status"], "ok")
            self.assertNotIn("WORDS OF", str(said))
        self.assertEqual(self.touched(), [])
        self.assertIn("WORDS OF Team plan", self.desk.read("example", "file", {"file_id": PLAN}, self.both)["file"]["text"])

    def test_no_list_or_search_names_one(self):
        asks = [{}, {"name": "never send"}, {"name": "Cap"}, {"name": "Buyout"}, {"words": "terms"}, {"folder": TEAM}]
        for args in asks:
            found = {f["id"] for f in self.desk.read("example", "files", args, self.both)["files"]}
            self.assertFalse(found & HIDDEN, args)
        for folder in (CLOSED, ONE, TWO):
            self.refused(lambda: self.desk.read("example", "files", {"folder": folder}, ("nick",)), folder)
        text = str(self.reader.answer("example", "documents", {"limit": 50}))
        self.assertIn("Team plan", text)
        for name in ("Founders only", "drafts", "Buyout", "Cap table", "Pointer", "Pointed at"):
            self.assertNotIn(name, text)

    def test_the_index_never_hears_of_one(self):
        index = {a: {f["id"] for f in self.desk.recent("example", a, "2026-01-01T00:00:00Z")} for a in self.both}
        self.assertEqual(index, {"default": {PLAN}, "nick": {LOOSE}}, "and a founder's shared file is listed by the founder's account alone, for owners")

    def test_files_left_out_never_end_the_pass_early(self):
        """The reporter takes fewer files than it asked for as "all there is": a page emptied by closed files is not that."""
        pages = {None: ([DEEP, TOP], "p2"), "p2": ([SHARED, LOOSE], "p3"), "p3": ([LOOSE], None)}
        real = self.nick.__class__.__call__

        def paged(fake, method, url, headers, body, timeout):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            if "modifiedTime >=" in q.get("q", ""):
                ids, following = pages[q.get("pageToken")]
                return fake.ok({"files": [fake.row(f) for f in ids], **({"nextPageToken": following} if following else {})})
            return real(fake, method, url, headers, body, timeout)
        self.nick.__class__ = type("Paged", (Sees,), {"__call__": paged})
        self.assertEqual([f["id"] for f in self.desk.recent("example", "nick", "2026-01-01T00:00:00Z", 2)], [LOOSE, LOOSE])

    def test_no_act_touches_one_or_puts_anything_in(self):
        acts = [("file_copy", {"file_id": DEEP}), ("file_rename", {"file_id": SHARED, "name": "x"}), ("file_move", {"file_id": DEEP, "folder": TEAM}),
                ("file_trash", {"file_id": TOP}), ("share", {"file_id": SHARED, "type": "user", "role": "reader", "email": "a@example.com"}),
                ("file_move", {"file_id": LOOSE, "folder": CLOSED}), ("doc_create", {"title": "x", "folder": TWO})]
        for n, (act, args) in enumerate(acts):
            self.refused(lambda: self.desk.act("example", act, {**args, "account": "nick"}, f"k{n}", "run-1", self.both), act)
        self.assertEqual(self.touched(), [])

    def test_a_folder_made_a_minute_ago_is_closed_too(self):
        self.desk.closed_ids("example")
        new, inner, doc = "1MadeJustNow00000001", "1MadeInsideIt0000001", "1DocInNewFolder00001"
        self.tree.update({new: ("Do not share", gd.FOLDER, NROOT), inner: ("x", gd.FOLDER, new), doc: ("Fresh", gd.GOOGLE_DOC, inner)})
        self.nick.sees |= {new, inner, doc}
        with self.assertRaises(gd.Refusal):
            self.desk.read("example", "file", {"file_id": doc}, ("nick",))

    def test_when_an_account_cannot_be_asked_the_unplaced_stay_closed(self):
        self.nick.down = True
        for file_id in (SHARED, LOOSE):
            with self.assertRaises(gd.Refusal):
                self.desk.read("example", "file", {"file_id": file_id}, ("default",))
        self.assertEqual(self.desk.read("example", "file", {"file_id": PLAN}, ("default",))["file"]["id"], PLAN, "a file in a folder it sees still opens")
        self.nick.down, self.now = False, self.now + gd.CLOSED_SECONDS + 1
        self.assertEqual(self.desk.read("example", "file", {"file_id": LOOSE}, ("default",))["file"]["id"], LOOSE)
        self.nick.down, self.now = True, self.now + gd.CLOSED_SECONDS + 1
        with self.assertRaises(gd.Refusal):
            self.desk.read("example", "file", {"file_id": SHARED}, ("default",))   # known closed before the account went away

    def test_a_founder_opens_it_by_renaming(self):
        with self.assertRaises(gd.Refusal):
            self.desk.read("example", "file", {"file_id": DEEP}, ("nick",))
        self.tree[CLOSED] = ("Founders notes", gd.FOLDER, NROOT)
        self.now += gd.CLOSED_SECONDS + 1
        self.assertEqual(self.desk.read("example", "file", {"file_id": DEEP}, ("nick",))["file"]["id"], DEEP)

    def test_the_look_is_kept_and_asks_for_no_files_name(self):
        self.desk.read("example", "files", {}, ("default",))
        looked = len(self.google.looked)
        self.desk.read("example", "files", {}, ("default",))
        self.assertEqual(len(self.google.looked), looked, "once in five minutes")
        self.assertNotIn("nick", self.google.used)


class Names(unittest.TestCase):
    def test_which_names_close_a_folder(self):
        for name in ("Founders only - never send", "FOUNDERS ONLY", "Founders' only", "Owners-only", "Never share", "DO NOT SHARE", "Don't open", "do_not_forward",
                     "Private", " confidential ", "Personal files", "Strictly confidential"):
            self.assertTrue(secretpaths.closed_folder(name), name)
        for name in ("Founders Command Center (recurring)", "Founders", "Legal", "Private label products", "Personal training videos", "Confidentiality agreements",
                     "Read only exports", "Members only offers", "Claude conversations", "Send never fails", None):
            self.assertFalse(secretpaths.closed_folder(name), name)


if __name__ == "__main__":
    unittest.main()
