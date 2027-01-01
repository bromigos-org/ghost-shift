"""A ticket's finished work as one members' page (scripts/agentlib/workpage.py): the save it builds is one the session store's own check takes
as a ghost's save (sessions/pages.py check_save, the code the store runs),
for members only, under a name that is the ticket's every time, and a key
made from what the page says, so the same work sent again is the same save.

The store's answer to those saves (made, duplicate, next version of the same
page) is tested against a real Postgres in sessions/tests/test_work_page.py."""
import importlib.util
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from agentlib import pagefile, proof, workpage  # noqa: E402

SHA = "ab" * 32
TICKET = {"owner": "bromigos-org", "repo": "agents", "number": 4133, "title": "Give each finished piece of ghost work one members' page", "ref": "ticket 1933"}
PULL = {"number": 4140, "title": "A members' page for each ticket's finished work", "url": "https://github.com/example-org/control/pull/4140",
        "merged_at": "2026-12-18T10:04:00Z", "summary": "Each ticket now has one page with what was done and its proof."}
MEDIA = [
    {"key": "bromigos/50296201-1/frame-before.png", "sha256": SHA, "kind": "image", "bytes": 2048, "state": "before", "caption": "The board before"},
    {"key": "bromigos/50296201-1/frame-after.png", "sha256": SHA, "kind": "image", "bytes": 2048, "state": "after", "caption": "The board after"},
    {"key": "bromigos/50296201-1/demo.gif", "sha256": SHA, "kind": "loop", "bytes": 4096},
]
STORE_KEEPS = ("Bromigos",)
# Addresses that are not this pull request's own: a user in it, a port, a query, a fragment, Markdown that would end
# the link, another host, another repository, another number, an issue rather than a pull request.
BAD_URLS = (
    "https://someone@github.com/example-org/control/pull/4140",
    "https://github.com:443/example-org/control/pull/4140",
    "https://github.com/example-org/control/pull/4140?tab=files",
    "https://github.com/example-org/control/pull/4140#discussion",
    "https://github.com/example-org/control/pull/4140)[x](https://example.com",
    "https://github.com/example-org/control/pull/4140/files",
    "https://example.com/example-org/control/pull/4140",
    "https://github.com/bromigos-org/lab-infra/pull/4140",
    "https://github.com/example-org/control/pull/4141",
    "https://github.com/example-org/control/issues/4140",
    "https://github.com/example-org/control/pull/0004140",
    "https://github.com/someone-else/agents/pull/4140",
)


def _store_module(name: str):
    spec = importlib.util.spec_from_file_location(f"store_{name}", os.path.join(ROOT, "sessions", f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STORE_PAGES = _store_module("pages")
STORE_SCREEN = _store_module("screen")


def store_check(save: dict) -> dict:
    """The store's own check of a ghost's save: the broker adds `by` (broker/broker.py, `pages`: data["by"] = "ghost")
    and the store's writers' port runs check_save(writer=True) on it (sessions/sessions.py `_pages`)."""
    screen = STORE_SCREEN.Screen(STORE_KEEPS)
    checked = STORE_PAGES.check_save({**save, "by": "ghost"}, screen, writer=True)
    # Nothing the page says is a word the store's name screen takes out.
    assert screen.taken == [], screen.taken
    return checked


class Builds(unittest.TestCase):
    def setUp(self):
        self.proof = proof.build("company-media", MEDIA)
        self.save = workpage.body(TICKET, PULL, self.proof)

    def test_the_store_takes_it_as_a_ghosts_save_for_members(self):
        checked = store_check(self.save)
        self.assertEqual((checked["name"], checked["audience"], checked["key"]), ("work-agents-4133", "members", self.save["key"]))
        self.assertEqual([w["id"] for w in checked["declaration"]["widgets"]], ["done", "facts", "proof"])
        self.assertNotIn("by", self.save, "who made it is the broker's to say: it refuses a body that names it")

    def test_it_says_what_was_done_from_the_pull_request(self):
        widgets = {w["id"]: w for w in self.save["widgets"]}
        text = widgets["done"]["options"]["text"]
        self.assertIn("A members' page for each ticket's finished work", text)
        self.assertIn("Each ticket now has one page", text)
        self.assertIn("(https://github.com/example-org/control/pull/4140), merged 2026-12-18.", text)
        self.assertIn(["Ticket", "control#4133"], widgets["facts"]["options"]["rows"])
        self.assertIn(["Merged", "2026-12-18 at 10:04:00 UTC"], widgets["facts"]["options"]["rows"])

    def test_it_lists_the_proof_by_caption_and_file_never_its_storage_key(self):
        rows = {w["id"]: w for w in self.save["widgets"]}["proof"]["options"]["rows"]
        mark = workpage.fingerprint(SHA)
        self.assertEqual(rows, [["Before, pair 1", "The board before", "frame-before.png", mark],
                                ["After, pair 1", "The board after", "frame-after.png", mark],
                                ["Loop", None, "demo.gif", mark]])
        self.assertNotIn("50296201", json.dumps(self.save["widgets"]))

    def test_no_proof_says_so(self):
        for none in (None, proof.build("company-media", [])):
            save = workpage.body(TICKET, PULL, none)
            widget = {w["id"]: w for w in save["widgets"]}["proof"]
            self.assertEqual((widget["kind"], widget["options"]["text"]), ("note", "This work stored no pictures or clips."))
            store_check(save)

    def test_no_id_reaches_a_title_note_or_cell(self):
        ticket = {**TICKET, "title": "Fix run 50296201242 for ses_0123456789abcdef"}
        pull = {**PULL, "title": "Fix 3f2a9c1e7b4d", "summary": "Commit 3f2a9c1e7b4d0a5e fixed it."}
        save = workpage.body(ticket, pull, None)
        found = pagefile.id_shaped(json.dumps({k: save[k] for k in ("title", "about", "widgets")}))
        self.assertEqual(found, [], found)
        store_check(save)

    def test_the_name_fits_the_store_for_any_repository(self):
        for repo, number in (("agents", 1), ("bromigOS", 77), ("bromigos.org", 300), ("x" * 100, 999999)):
            made = workpage.name(repo, number)
            self.assertTrue(STORE_PAGES.NAME_RE.fullmatch(made), made)
            self.assertTrue(made.endswith(f"-{number}"), made)
        store_check(workpage.body({**TICKET, "repo": "y" * 100, "number": 999999}, {**PULL, "url": f"https://github.com/bromigos-org/{'y' * 100}/pull/4140"}, None))

    def test_what_cannot_name_the_work_is_refused(self):
        for ticket, pull in (({**TICKET, "number": 0}, PULL), ({**TICKET, "number": True}, PULL), ({**TICKET, "repo": "a/b"}, PULL),
                             (TICKET, {**PULL, "url": "http://github.com/x"}), (TICKET, {**PULL, "number": None}), (None, PULL)) + tuple(
                (TICKET, {**PULL, "url": url}) for url in BAD_URLS):
            with self.subTest(ticket=ticket, pull=pull), self.assertRaises(workpage.WorkPageError):
                workpage.body(ticket, pull, None)


    def test_an_id_shaped_repository_name_is_refused_never_shown(self):
        # A repository name the store would take but that reads as an id (hex with a digit, a long number): it would be the
        # page's title, its link text and its table's cells, so no page is made for it (CR-132; pagefile.ID_SHAPED).
        for repo in ("deadbeef1", "a1b2c3d4", "1234567", "ses_0123456789abcdef"):
            with self.subTest(repo=repo), self.assertRaises(workpage.WorkPageError):
                workpage.body({**TICKET, "repo": repo, "title": ""}, {**PULL, "title": "", "url": f"https://github.com/bromigos-org/{repo}/pull/4140"}, None)
        # A name with digits that is not id-shaped is still a page, and no id-shaped word reaches it.
        save = workpage.body({**TICKET, "repo": "brodec2", "title": ""}, {**PULL, "title": "", "url": "https://github.com/bromigos-org/brodec2/pull/4140"}, None)
        self.assertEqual(save["title"], "brodec2#4133")
        self.assertEqual(pagefile.id_shaped(json.dumps({k: save[k] for k in ("title", "about", "widgets")})), [])
        store_check(save)

    def test_a_pull_request_of_another_owner_is_refused(self):
        # The same repository name and number under another owner is another pull request.
        for url in ("https://github.com/someone-else/agents/pull/4140", "https://github.com/bromigos/agents/pull/4140"):
            with self.subTest(url=url), self.assertRaises(workpage.WorkPageError):
                workpage.body(TICKET, {**PULL, "url": url}, None)
        # GitHub's owner names are not case-sensitive.
        store_check(workpage.body(TICKET, {**PULL, "url": "https://github.com/example-org/control/pull/4140"}, None))
        for owner in (None, "", "a/b", "-x"):
            with self.subTest(owner=owner), self.assertRaises(workpage.WorkPageError):
                workpage.body({**TICKET, "owner": owner}, PULL, None)

    def test_a_merge_time_that_is_not_one_is_refused_and_a_missing_one_is_not_merged(self):
        for bad in ("yesterday", "2026-12-18T10:04:00", "2026-13-40T10:04:00Z", "", 1734516240, True):
            with self.subTest(merged_at=bad), self.assertRaises(workpage.WorkPageError):
                workpage.body(TICKET, {**PULL, "merged_at": bad}, None)
        for missing in ({**PULL, "merged_at": None}, {k: v for k, v in PULL.items() if k != "merged_at"}):
            save = workpage.body(TICKET, missing, None)
            widgets = {w["id"]: w for w in save["widgets"]}
            self.assertIn(", not merged yet.", widgets["done"]["options"]["text"])
            self.assertIn(["Merged", "Not yet"], widgets["facts"]["options"]["rows"])


class Idempotent(unittest.TestCase):
    def test_the_same_work_is_the_same_save(self):
        first = workpage.body(TICKET, PULL, proof.build("company-media", MEDIA))
        again = workpage.body(dict(TICKET), dict(PULL), proof.build("company-media", list(MEDIA)))
        self.assertEqual(first, again)

    def test_new_proof_or_a_changed_pull_request_is_a_new_version_of_the_same_page(self):
        first = workpage.body(TICKET, PULL, None)
        with_proof = workpage.body(TICKET, PULL, proof.build("company-media", MEDIA))
        retitled = workpage.body(TICKET, {**PULL, "title": "One members' page per ticket"}, None)
        self.assertEqual({first["name"], with_proof["name"], retitled["name"]}, {"work-agents-4133"})
        self.assertEqual(len({first["key"], with_proof["key"], retitled["key"]}), 3)

    def test_pr_edits_beyond_display_limits_change_the_visible_revision(self):
        for field, prefix in (("title", "Original title " * 20), ("summary", "Original summary " * 100)):
            with self.subTest(field=field):
                first = workpage.body(TICKET, {**PULL, field: prefix + "before"}, None)
                second = workpage.body(TICKET, {**PULL, field: prefix + "after"}, None)
                self.assertEqual(first["name"], second["name"])
                self.assertEqual(first["widgets"][0], second["widgets"][0])
                self.assertNotEqual(first["key"], second["key"])
                self.assertNotEqual(store_check(first)["declaration"], store_check(second)["declaration"])

    def test_replacement_beyond_the_proof_table_changes_the_visible_revision(self):
        supplied = proof.build("company-media", MEDIA)
        ref = supplied["loops"][0]
        # Exercise the builder's display cap with supplied proof beyond the smaller proof.build defaults.
        supplied["videos"] = [
            dict(ref, key=f"sample/123-1/clip-{n}.mp4", name=f"clip-{n}.mp4", kind="video")
            for n in range(pagefile.MAX_ROWS + 1)
        ]
        revised = {**supplied, "videos": [*supplied["videos"][:-1], dict(supplied["videos"][-1], sha256="ef" * 32)]}
        first = workpage.body(TICKET, PULL, supplied)
        second = workpage.body(TICKET, PULL, revised)
        self.assertEqual(first["name"], second["name"])
        self.assertEqual(first["widgets"][-1], second["widgets"][-1])
        self.assertEqual(len(second["widgets"][-1]["options"]["rows"]), pagefile.MAX_ROWS)
        self.assertNotEqual(first["key"], second["key"])
        self.assertNotEqual(store_check(first)["declaration"], store_check(second)["declaration"])

    def test_a_later_merge_on_the_same_day_is_a_new_version(self):
        morning = workpage.body(TICKET, {**PULL, "merged_at": "2026-12-18T10:04:00Z"}, None)
        evening = workpage.body(TICKET, {**PULL, "merged_at": "2026-12-18T21:30:05Z"}, None)
        self.assertNotEqual(morning["key"], evening["key"])
        # The same moment in another zone is the same merge.
        self.assertEqual(morning, workpage.body(TICKET, {**PULL, "merged_at": "2026-12-18T02:04:00-08:00"}, None))

    def test_a_file_replaced_under_the_same_name_and_caption_is_a_new_version(self):
        replaced = [dict(item, sha256="ef" * 32) if item["state"] == "after" else item for item in MEDIA[:2]]
        before = workpage.body(TICKET, PULL, proof.build("company-media", MEDIA[:2]))
        after = workpage.body(TICKET, PULL, proof.build("company-media", replaced))
        self.assertNotEqual(before["key"], after["key"])
        self.assertNotIn("efef", json.dumps(after["widgets"]), "the checksum reaches the page only as its readable fingerprint")
        store_check(after)

    def test_a_same_prefix_replacement_is_a_new_version(self):
        # Two different files whose checksums share their first 12 characters, under the same name and caption: what the
        # page says must differ, since the store keeps a save whose page reads the same as `unchanged` (sessions/pages.py save).
        one, two = "abcdef012345" + "0" * 52, "abcdef012345" + "1" * 52
        first = workpage.body(TICKET, PULL, proof.build("company-media", [dict(MEDIA[0], sha256=one)]))
        second = workpage.body(TICKET, PULL, proof.build("company-media", [dict(MEDIA[0], sha256=two)]))
        self.assertNotEqual(first["widgets"], second["widgets"])
        self.assertNotEqual(first["key"], second["key"])
        for save in (first, second):
            self.assertEqual(pagefile.id_shaped(json.dumps(save["widgets"])), [])
            self.assertNotIn("50296201", json.dumps(save))
            store_check(save)

    def test_the_fingerprint_is_readable_and_whole(self):
        mark = workpage.fingerprint("0" * 64)
        self.assertEqual(mark, "-".join(["babab"] * 16))
        self.assertEqual(workpage.fingerprint("ff" * 32), "-".join(["zuzuz"] * 16))
        # All 256 bits of the checksum: a difference in any hex character shows, the last one included.
        for at in range(64):
            self.assertNotEqual(workpage.fingerprint("0" * at + "1" + "0" * (63 - at)), mark, at)
        self.assertEqual(pagefile.id_shaped(workpage.fingerprint("1a" * 32)), [])

    def test_the_fingerprint_matches_the_proquint_reference_vector(self):
        # Wilkerson, Proquints (arXiv:0901.4016), IPv4 example:
        # 127.0.0.1 is lusab-babad. Repeat its four bytes to fill a SHA-256 input.
        self.assertEqual(workpage.fingerprint("7f000001" * 8), "-".join(["lusab-babad"] * 8))

    def test_a_file_differing_only_in_its_checksums_last_character_is_a_new_version(self):
        one, two = "ab" * 31 + "c0", "ab" * 31 + "c1"
        first = workpage.body(TICKET, PULL, proof.build("company-media", [dict(MEDIA[0], sha256=one)]))
        second = workpage.body(TICKET, PULL, proof.build("company-media", [dict(MEDIA[0], sha256=two)]))
        self.assertNotEqual(first["widgets"], second["widgets"])
        self.assertNotEqual(first["key"], second["key"])
        for save in (first, second):
            store_check(save)

    def test_another_ticket_is_another_page(self):
        self.assertNotEqual(workpage.body(TICKET, PULL, None)["name"], workpage.body({**TICKET, "number": 4134}, PULL, None)["name"])
        self.assertNotEqual(workpage.body(TICKET, PULL, None)["name"], workpage.body({**TICKET, "repo": "lab-infra"}, {**PULL, "url": "https://github.com/bromigos-org/lab-infra/pull/4140"}, None)["name"])


class Writes(unittest.TestCase):
    """What `write` makes of the broker's answers. The answers' shapes are the store's own (sessions/pages.py `save`:
    `{schema, status: saved|duplicate, page_id, version, sha256}` on 200, `_error(...)` otherwise), relayed as they are
    by the broker (broker/broker.py `pages`); the real store answers them in sessions/tests/test_work_page.py."""

    def test_it_posts_the_save_to_the_page_route_and_reads_the_answer(self):
        save, calls = workpage.body(TICKET, PULL, None), []

        def send(grant, method, path, body):
            calls.append((grant, method, path, body))
            return 200, {"schema": 1, "status": "saved", "page_id": "pg_" + "0" * 26, "version": 1, "sha256": SHA}

        done = workpage.write({"token": "grant"}, save, send=send)
        self.assertEqual(calls, [({"token": "grant"}, "POST", "/v1/session/page", save)])
        self.assertEqual((done["written"], done["status"], done["version"]), (True, "saved", 1))

    def test_a_refusal_comes_back_as_not_written_with_its_reason(self):
        save = workpage.body(TICKET, PULL, None)
        done = workpage.write({}, save, send=lambda *a: (409, {"error": "conflict", "reason": "this key was used for another version"}))
        self.assertEqual((done["written"], done["status"]), (False, 409))
        self.assertIn("this key was used for another version", done["why"])

    def test_a_broker_it_cannot_reach_is_raised_not_hidden(self):
        def send(*_):
            raise OSError("no route")

        with self.assertRaises(OSError):
            workpage.write({}, workpage.body(TICKET, PULL, None), send=send)


if __name__ == "__main__":
    unittest.main()
