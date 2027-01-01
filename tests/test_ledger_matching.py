"""A ghost's start reads less of GitHub (2026-12-14: about 95 calls a start, 81
of them pages of ledger comments).

What these tests hold:

  * A reader of fewer months than the store's copy holds takes those months
    of it (`Subset`): the Unstick ledger's two months beside the store's six
    were read whole from GitHub, 11 calls a start.
  * A strict reader's comments with its token (`ledgerread.matching`) come
    from GitHub, but only those the store's copy points at, each read again
    by its id, and the tail after the copy; without a usable copy, GitHub's
    whole strict read (`Matching`).
  * With no usable copy, a step that already read the ledger whole does not
    page it again for a strict reader: each matching line by its id, and what
    was written since (`ReadOnceAStep`).
  * The store path never gives less than the whole strict read would: each
    hole control#4847's review found is closed, one test each (`Holes`).
  * A ledger whose every line was written to the store itself (a control
    repository's on the lab's forge that isn't the company's own) is read
    from the store: GitHub is asked nothing, and a missing copy is an error,
    never an empty ledger (`NeverGitHub`).

No network: GitHub and the broker are fakes."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib.github import GitHubError  # noqa: E402
from agentlib import effectivescope, ledgerread, ledgerstore, markers, reviewguard, runtime  # noqa: E402

ISSUE = 3
SIX = ledgerstore.months_back(NOW, 6)
TWO = ledgerstore.months_back(NOW, 2)


def comment(cid, body, minutes, edited=False):
    at = markers.iso(NOW - timedelta(minutes=minutes))
    found = {"id": cid, "node_id": f"IC_{cid}", "body": body, "created_at": at, "user": {"login": "github-actions[bot]"},
             "issue_url": f"https://api.github.com/repos/acme/control/issues/{ISSUE}"}
    return dict(found, updated_at=markers.iso(NOW) if edited else at)


def document(comments, watermark, months, ledger="unstick", title="Unstick"):
    lines = [dict(entry, seq=n + 1) for n, entry in enumerate(ledgerstore.mirror_lines(comments, {ISSUE: f"{title} {TWO[0]}"}))]
    return {"schema": 1, "ledger": ledger, "months": months, "fetched_at": markers.iso(NOW), "lines": lines,
            "complete": {"at": markers.iso(NOW - timedelta(minutes=5)), "watermark": watermark, "months": months, "refused": []}}


MINE = "<!-- agent-unstick card=app#12 class=review_cap move=narrow -->"
# When the ledger's issue was opened: its first line (90 minutes ago in these tests) follows at once.
OPENED = markers.iso(NOW - timedelta(minutes=95))
OTHER = "<!-- agent-unstick card=app#120 class=review_cap move=narrow -->"


class Subset(unittest.TestCase):
    def test_two_months_of_a_six_month_copy(self):
        older = [comment(1, MINE, 90), comment(2, OTHER, 80)]
        reads = []
        found, info = ledgerread.read(document(older, 2, SIX), [{"number": ISSUE}],
                                      lambda number, since: reads.append(since) or [], NOW, 10, ledger="unstick", months=2)
        self.assertEqual(([c["id"] for c in found], info["source"]), ([1, 2], "store"))
        self.assertEqual(len(reads), 1, "the tail only")

    def test_more_months_than_the_copy_is_githubs(self):
        found, info = ledgerread.read(document([comment(1, MINE, 90)], 1, TWO), [{"number": ISSUE}], lambda n, s: [], NOW, 10,
                                      ledger="unstick", months=6)
        self.assertIsNone(found)
        self.assertEqual(info["why_code"], "other_months")


class Matching(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = fx.cfg()
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        self.issues = mock.patch.object(runtime, "state_issues", return_value=[{"number": ISSUE, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": OPENED}])
        self.issues.start()
        self.addCleanup(self.issues.stop)
        clock = mock.patch.object(runtime, "now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def test_the_copy_points_and_github_answers(self):
        mine, other, deleted = comment(1, MINE, 90), comment(2, OTHER, 80), comment(3, MINE, 70)
        tail = comment(5, MINE, 1)
        runtime.STORE_LEDGERS = {"unstick": document([mine, other, deleted], 3, SIX)}
        byid = {1: dict(mine, updated_at=markers.iso(NOW - timedelta(minutes=90)))}
        with mock.patch.object(ledgerread, "issue_comments", return_value=[tail]) as tail_read, \
                mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: byid.get(cid)) as one, \
                mock.patch.object(runtime, "ledger_comments", side_effect=AssertionError("not the whole read")):
            found = ledgerread.matching(self.gh, self.cfg, "Unstick", "card=app#12 ", months=6)
        self.assertEqual([c["id"] for c in found], [1, 5], "the deleted one is gone; card=app#120 is not app#12")
        self.assertEqual(sorted(call.args[2] for call in one.call_args_list), [1, 3], "each of the copy's own, by id")
        self.assertIn("updated_at", found[0], "GitHub's comment, with its edit time")
        tail_read.assert_called_once()

    def test_an_edit_since_the_copy_is_githubs_text(self):
        mine = comment(1, MINE, 90)
        runtime.STORE_LEDGERS = {"unstick": document([mine], 1, SIX)}
        edited = dict(mine, body=OTHER, updated_at=markers.iso(NOW))
        with mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                mock.patch.object(ledgerread, "one_comment", return_value=edited):
            self.assertEqual(ledgerread.matching(self.gh, self.cfg, "Unstick", "card=app#12 ", months=6), [])

    def test_no_usable_copy_is_githubs_whole_strict_read(self):
        whole = [comment(1, MINE, 90), comment(2, OTHER, 80)]
        for store in (None, {"unstick": dict(document(whole, 2, SIX), complete=None)}):
            runtime.STORE_LEDGERS = store
            with mock.patch.object(runtime, "ledger_comments", return_value=whole) as read, \
                    mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("no call by id")):
                found = ledgerread.matching(self.gh, self.cfg, "Unstick", "card=app#12 ", months=6)
            self.assertEqual([c["id"] for c in found], [1])
            self.assertEqual(read.call_args.kwargs, {"months": 6, "direct": True, "strict": True})


class ReadOnceAStep(unittest.TestCase):
    """No store copy, in a step that remembers (`ledgerread.remember`): a strict reader pages no issue the step already
    read whole, and still answers with GitHub's own comments of now."""

    def setUp(self):
        self.addCleanup(ledgerread.forget)
        self.cfg, self.pages, self.byid = fx.cfg(), [], []
        self.lines = [comment(100 + n, OTHER, 9000 - n) for n in range(300)] + [comment(1, MINE, 90), comment(2, MINE, 80)]
        self.gh = FakeGitHub()
        self.gh.comments = self.comments
        self.gh.get = self.one
        self.strict = []

        def listed(gh, cfg, titles=None, *, strict=False):
            self.strict.append(strict)
            return [{"number": ISSUE, "title": f"Reviews {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": OPENED}]

        for patch in (mock.patch.object(runtime, "state_issues", side_effect=listed), mock.patch.object(runtime, "now", return_value=NOW)):
            patch.start()
            self.addCleanup(patch.stop)
        ledgerread.remember("", 0)

    def comments(self, org, repo, number, since=None):
        self.pages.append(since)
        return [dict(c) for c in self.lines if since is None or c["updated_at"] >= since]

    def one(self, path):
        cid = int(path.rsplit("/", 1)[1])
        self.byid.append(cid)
        for c in self.lines:
            if c["id"] == cid:
                return dict(c)
        raise GitHubError(404, "GET", path, "Not Found")

    def ask(self):
        return [c["id"] for c in ledgerread.matching(self.gh, self.cfg, "Reviews", "card=app#12 ")]

    def whole(self):
        return [since for since in self.pages if since is None]

    def replaced(self, cid, **fields):
        self.lines = [dict(c, **fields) if c["id"] == cid else c for c in self.lines]

    def test_a_ledger_the_step_read_whole_is_not_paged_again(self):
        runtime.ledger_comments(self.gh, self.cfg, "Reviews", NOW)
        self.assertEqual(self.ask(), [1, 2])
        self.assertEqual((len(self.whole()), self.byid), (1, [1, 2]), "one whole read; the matching lines by id")
        self.assertTrue(self.strict[-1], "the months' issues by strict discovery")

    def test_asked_first_it_reads_whole_and_the_next_reader_does_not(self):
        self.assertEqual(self.ask(), [1, 2])
        self.assertEqual(self.byid, [], "just read: nothing to read again")
        self.assertEqual(len(runtime.ledger_comments(self.gh, self.cfg, "Reviews", NOW)), len(self.lines))
        self.assertEqual(self.ask(), [1, 2])
        self.assertEqual(len(self.whole()), 1)

    def test_a_line_deleted_since_is_gone(self):
        self.assertEqual(self.ask(), [1, 2])
        self.lines = [c for c in self.lines if c["id"] != 2]
        self.assertEqual(self.ask(), [1])

    def test_a_line_edited_since_is_githubs_text_even_when_the_list_does_not_say_so(self):
        self.assertEqual(self.ask(), [1, 2])
        self.replaced(1, body=OTHER)                       # its updated_at unchanged: only the read by id can tell
        self.replaced(2, body=MINE + " changed", updated_at=markers.iso(NOW))
        found = ledgerread.matching(self.gh, self.cfg, "Reviews", "card=app#12 ")
        self.assertEqual([(c["id"], effectivescope.unedited(c)) for c in found], [(2, False)])

    def test_a_line_written_since_is_found_and_a_persons_is_not(self):
        self.assertEqual(self.ask(), [1, 2])
        new = markers.iso(datetime.now(timezone.utc))
        self.lines += [dict(comment(900, MINE, 0), created_at=new, updated_at=new),
                       dict(comment(901, MINE, 0), created_at=new, updated_at=new, user={"login": "mallory"})]
        self.assertEqual(self.ask(), [1, 2, 900])

    def test_a_window_read_before_is_not_the_whole_ledger(self):
        ledgerread.issue_comments(self.gh, self.cfg, ISSUE, since=markers.iso(NOW - timedelta(minutes=85)))
        self.assertEqual(self.ask(), [1, 2])
        self.assertEqual(len(self.whole()), 1)

    def test_more_matching_lines_than_pages_are_paged(self):
        self.lines = [comment(1 + n, MINE, 9000 - n) for n in range(40)]
        self.assertEqual(len(self.ask()), 40)
        self.assertEqual(len(self.ask()), 40)
        self.assertEqual((len(self.whole()), self.byid), (2, []))

    def test_githubs_error_is_the_readers(self):
        self.assertEqual(self.ask(), [1, 2])
        for broken in ("comments", "get"):
            with self.subTest(broken=broken), mock.patch.object(self.gh, broken, side_effect=GitHubError(502, "GET", "x", "down")):
                with self.assertRaises(GitHubError):
                    self.ask()
        with mock.patch.object(runtime, "state_issues", side_effect=GitHubError(0, "POST", "graphql", "strict state discovery unavailable")):
            with self.assertRaises(GitHubError):
                self.ask()

    def test_a_step_that_does_not_remember_reads_as_before(self):
        ledgerread.forget()
        self.assertEqual((self.ask(), self.ask()), ([1, 2], [1, 2]))
        self.assertEqual((len(self.whole()), self.byid), (2, []))


class Holes(unittest.TestCase):
    """control#4847 (closed; /srv/build/ui-1217/ledgers/strict-path-holes.md): the store path gave fewer
    matches than GitHub's whole strict read. Each hole: the copy is refused (the whole strict read instead),
    or the path is made to give the same."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = fx.cfg()
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        self.listing = [{"number": ISSUE, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": OPENED}]
        for patch in (mock.patch.object(runtime, "state_issues", side_effect=lambda *a, **k: list(self.listing)),
                      mock.patch.object(runtime, "now", return_value=NOW)):
            patch.start()
            self.addCleanup(patch.stop)
        self.mine = comment(1, MINE, 90)

    def ask(self, whole=None, byid=None, issue_read=None):
        """matching through the store path; `whole`: what GitHub's whole strict read gives (None: it must not be read)."""
        byid = byid if byid is not None else {1: dict(self.mine, updated_at=self.mine["created_at"])}
        whole_read = mock.patch.object(runtime, "ledger_comments", **({"return_value": whole} if whole is not None
                                                                         else {"side_effect": AssertionError("not the whole read")}))
        with whole_read as read, mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: byid.get(cid)), \
                mock.patch.object(self.gh, "comments", side_effect=lambda owner, name, number, since=None: (issue_read or {}).get(number, [])):
            found = ledgerread.matching(self.gh, self.cfg, "Unstick", "card=app#12 ", months=6)
        return [c["id"] for c in found], read.call_count

    def store(self, *edits):
        part = document([self.mine, comment(2, OTHER, 80)], 2, SIX)
        for edit in edits:
            edit(part["lines"])
        runtime.STORE_LEDGERS = {"unstick": part}

    def test_1_a_persons_comment_is_in_neither_path(self):
        person = dict(comment(9, MINE, 60), user={"login": "someone"})
        self.store()
        self.assertEqual(self.ask(), ([1], 0), "the store path: the bot's lines only")
        runtime.STORE_LEDGERS = None
        self.assertEqual(self.ask(whole=[self.mine, person]), ([1], 1), "the whole read: the bot's lines only too")

    def test_2_a_line_without_its_month_is_no_copy(self):
        self.store(lambda lines: lines[0].pop("month"))
        self.assertEqual(self.ask(whole=[self.mine]), ([1], 1))

    def test_3_the_same_id_twice_is_no_copy(self):
        self.store(lambda lines: lines.append(dict(lines[0], seq=9)))
        self.assertEqual(self.ask(whole=[self.mine]), ([1], 1))

    def test_4_an_empty_text_is_no_copy(self):
        self.store(lambda lines: lines[0].update(body=""))
        self.assertEqual(self.ask(whole=[self.mine]), ([1], 1))

    def test_5a_an_id_not_a_whole_number_no_text_or_no_time_is_no_copy(self):
        breaks = {"a text id": lambda lines: lines[0].update(comment_id="1"),
                  "a true id": lambda lines: lines[0].update(comment_id=True, key="gh-True"),
                  "no text": lambda lines: lines[0].pop("body"),
                  "no time": lambda lines: lines[0].update(at="yesterday"),
                  "a key not its id": lambda lines: lines[0].update(key="gh-77"),
                  "an issue not a number": lambda lines: lines[0].update(mirror_issue="3")}
        for label, edit in breaks.items():
            self.store(edit)
            self.assertEqual(self.ask(whole=[self.mine]), ([1], 1), label)

    def test_5b_every_line_as_comments_would_drop_is_refused_first(self):
        # as_comments leaves out a line with no whole id or no stamp; read now refuses the file before that.
        part = document([self.mine], 1, SIX)
        part["lines"].append({"key": "gh-5", "comment_id": 5, "body": MINE, "month": TWO[0], "mirror_issue": ISSUE})
        found, info = ledgerread.read(part, self.listing, lambda n, s: [], NOW, 10, ledger="unstick", months=6)
        self.assertEqual((found, info["why_code"]), (None, "bad_line"))

    def test_5c_an_issue_the_copy_holds_no_line_of_is_read_whole(self):
        # Renamed or relabelled into the ledger after (or by) a windowed copy: its older comments were never copied.
        joined = dict(comment(8, MINE, 300), issue_url="https://api.github.com/repos/acme/control/issues/4")
        self.listing.append({"number": 4, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW)})
        self.store()
        self.assertEqual(self.ask(issue_read={4: [joined]}), ([8, 1], 0))

    def test_5c_one_copied_line_does_not_make_an_issue_known(self):
        # Renamed into the ledger: an old matching comment the windowed copy never read, a recent other one it did.
        old = dict(comment(8, MINE, 900), issue_url="https://api.github.com/repos/acme/control/issues/4")
        recent = dict(comment(9, OTHER, 30), issue_url="https://api.github.com/repos/acme/control/issues/4")
        self.listing.append({"number": 4, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": markers.iso(NOW - timedelta(days=3))})
        part = document([self.mine, comment(2, OTHER, 80)], 9, SIX)
        part["lines"].append(dict(ledgerstore.mirror_lines([recent], {4: f"Unstick {TWO[0]}"})[0], seq=9))
        runtime.STORE_LEDGERS = {"unstick": part}
        self.gh.events[(fx.CONTROL, 4)] = [{"event": "renamed", "created_at": markers.iso(NOW - timedelta(hours=2)),
                                            "rename": {"from": "notes", "to": f"Unstick {TWO[0]}"}}]
        self.assertEqual(self.ask(issue_read={4: [old, recent]}), ([8, 1], 0))

    def test_5c_an_issue_labelled_into_the_ledger_later_is_read_whole(self):
        old = dict(comment(8, MINE, 900), issue_url="https://api.github.com/repos/acme/control/issues/4")
        self.listing.append({"number": 4, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": markers.iso(NOW - timedelta(days=3))})
        self.gh.events[(fx.CONTROL, 4)] = [{"event": "labeled", "created_at": markers.iso(NOW - timedelta(days=3)), "label": {"name": self.cfg.label("state")},
                                            "actor": {"login": "someone"}}]
        part = document([self.mine, comment(2, OTHER, 80)], 2, SIX)
        part["lines"].append(dict(ledgerstore.mirror_lines([dict(comment(9, OTHER, 30), issue_url=old["issue_url"])], {4: f"Unstick {TWO[0]}"})[0], seq=9))
        runtime.STORE_LEDGERS = {"unstick": part}
        self.assertEqual(self.ask(issue_read={4: [old]}), ([8, 1], 0))

    def test_5c_the_bots_own_label_at_opening_is_born_in_the_ledger(self):
        self.store()
        self.gh.events[(fx.CONTROL, ISSUE)] = [{"event": "labeled", "created_at": OPENED, "label": {"name": self.cfg.label("state")},
                                                "actor": {"login": "github-actions[bot]"}}]
        self.assertEqual(self.ask(issue_read={ISSUE: [comment(7, MINE, 85)]}), ([1], 0), "the copy, not the whole issue")

    def test_5c_an_issue_whose_history_cannot_be_read_is_read_whole(self):
        self.store()
        with mock.patch.object(self.gh, "issue_history", side_effect=OSError("no answer")) as history:
            # Read whole: a comment the copy lacks is found.
            self.assertEqual(self.ask(issue_read={ISSUE: [self.mine, comment(7, MINE, 85)]}), ([1, 7], 0))
            self.ask(issue_read={ISSUE: [self.mine]})
            self.assertEqual(history.call_count, 1, "the failure kept: never asked again in the process")

    def test_a_known_issue_is_not_read_whole(self):
        self.store()
        with mock.patch.object(self.gh, "comments", side_effect=AssertionError("no whole issue")):
            with mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                    mock.patch.object(ledgerread, "one_comment", return_value=dict(self.mine, updated_at=self.mine["created_at"])):
                found = ledgerread.matching(self.gh, self.cfg, "Unstick", "card=app#12 ", months=6)
        self.assertEqual([c["id"] for c in found], [1])

    def test_a_line_whose_issue_or_month_cannot_be_compared_is_no_copy_and_no_crash(self):
        for label, edit in {"an issue that is a list": lambda lines: lines[0].update(mirror_issue=[3]),
                            "a month that is a list": lambda lines: lines[0].update(month=[TWO[0]]),
                            "an impossible day": lambda lines: lines[0].update(at="2026-02-30T12:00:00Z")}.items():
            self.store(edit)
            self.assertEqual(self.ask(whole=[self.mine]), ([1], 1), label)

    def test_5d_a_line_of_another_month_than_its_issue_is_no_copy(self):
        self.store(lambda lines: lines[0].update(month=TWO[1]))
        self.assertEqual(self.ask(whole=[self.mine]), ([1], 1))

    def test_5e_a_line_on_an_issue_outside_the_listing_is_left_out(self):
        # The whole strict read would not give it (its issue is no longer this ledger's), so neither does the copy.
        moved = dict(comment(6, MINE, 70), issue_url="https://api.github.com/repos/acme/control/issues/77")
        runtime.STORE_LEDGERS = {"unstick": document([self.mine, comment(2, OTHER, 80), moved], 6, SIX)}
        self.assertEqual(self.ask(byid={1: dict(self.mine, updated_at=self.mine["created_at"]), 6: moved}), ([1], 0))

    def test_5e_a_line_read_by_id_now_on_another_issue_is_left_out(self):
        self.store()
        elsewhere = dict(self.mine, updated_at=self.mine["created_at"], issue_url="https://api.github.com/repos/acme/control/issues/77")
        self.assertEqual(self.ask(byid={1: elsewhere}), ([], 0))

    def test_a_line_the_copy_cannot_place_is_no_copy(self):
        self.store(lambda lines: lines[0].update(mirror_issue=None))
        self.assertEqual(self.ask(whole=[self.mine]), ([1], 1))


class OncePerPlan(unittest.TestCase):
    """2026-12-20 (hot=): the scope checks asked `matching` for every ticket, and each ask deep-copied the whole
    ledger (agentlib/scopeplan.py Reads). A Plan's Reads keeps the whole read once; each ask copies its own lines."""

    def test_the_same_lines_one_whole_read_and_copies_of_their_own(self):
        from agentlib import scopeplan

        whole = [comment(1, MINE, 90), comment(2, OTHER, 80), comment(3, "<!-- agent-unstick card=app#7 class=x move=narrow -->", 70)]
        reads = scopeplan.Reads(FakeGitHub(), fx.cfg())
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = None
        with mock.patch.object(runtime, "ledger_comments", return_value=whole) as read:
            mine = ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=6)
            seven = ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#7 ", months=6)
            again = ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=6)
        self.assertEqual(read.call_count, 1, "the whole ledger read once for the Plan")
        self.assertEqual(([c["id"] for c in mine], [c["id"] for c in seven]), ([1], [3]))
        self.assertEqual(mine, again)
        mine[0]["body"] = "changed by a caller"
        self.assertEqual(again[0]["body"], MINE, "each ask its own copy")
        self.assertEqual(whole[0]["body"], MINE)
        with mock.patch.object(runtime, "ledger_comments", return_value=whole) as read:
            ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=2)
        self.assertEqual(read.call_count, 1, "other months: another read")

    def test_a_plain_client_reads_as_before(self):
        whole = [comment(1, MINE, 90)]
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = None
        plain = FakeGitHub()
        with mock.patch.object(runtime, "ledger_comments", return_value=whole) as read:
            ledgerread.matching(plain, fx.cfg(), "Unstick", "card=app#12 ", months=6)
            ledgerread.matching(plain, fx.cfg(), "Unstick", "card=app#12 ", months=6)
        self.assertEqual(read.call_count, 2, "no memory outside a Plan's Reads, the same client too")

    def test_a_plan_past_the_first_of_a_month_reads_the_new_months(self):
        from agentlib import scopeplan
        from datetime import datetime, timezone

        reads = scopeplan.Reads(FakeGitHub(), fx.cfg())
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = None
        with mock.patch.object(runtime, "ledger_comments", return_value=[comment(1, MINE, 90)]) as read:
            with mock.patch.object(runtime, "now", return_value=datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)):
                ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=2)
                ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=2)
            with mock.patch.object(runtime, "now", return_value=datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc)):
                ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=2)
        self.assertEqual(read.call_count, 2, "the new month's window is read again")

    def test_the_store_copy_is_judged_on_every_ask(self):
        from agentlib import scopeplan

        mine = comment(1, MINE, 90)
        reads = scopeplan.Reads(FakeGitHub(), fx.cfg())
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = {"unstick": document([mine], 1, SIX)}
        issues = mock.patch.object(runtime, "state_issues", return_value=[{"number": ISSUE, "title": f"Unstick {TWO[0]}", "updated_at": markers.iso(NOW), "created_at": OPENED}])
        clock = mock.patch.object(runtime, "now", return_value=NOW)
        with issues, clock, mock.patch.object(ledgerread, "issue_comments", return_value=[]), \
                mock.patch.object(ledgerread, "read", wraps=ledgerread.read) as judged, \
                mock.patch.object(ledgerread, "one_comment", return_value=dict(mine, updated_at=mine["created_at"])) as by_id:
            ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=6)
            ledgerread.matching(reads, fx.cfg(), "Unstick", "card=app#12 ", months=6)
        self.assertEqual((judged.call_count, by_id.call_count), (2, 2), "its age and each line by id, on every ask")


class UnnarrowedApproval(unittest.TestCase):
    """control#4507: Plan may read the Reviews ledger from a store copy up to a
    day old, and the copy keeps no edit time. An approval with no narrowed
    scope (`scope=none`) counts only unedited (markers.ledger_entries), so the
    merge-time check reads that verdict line again from GitHub by its id: an
    edit or a deletion since stops the merge, however old the copy."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_pull("app", 12, 7)
        self.cfg = fx.cfg()
        self.run = fx.review_run("app", 12, fx.SHA)
        body = markers.review_marker("approve", "low", fx.SHA, repo="app", issue=7, base=fx.TIP, run=self.run, scope_digest="none") + "\napp issue 7\n- Looks right."
        self.assertIn(" scope=none", body)
        self.line = comment(41, body, 20 * 60)
        stale = document([self.line], 41, TWO, ledger="reviews", title="Reviews")
        stale["complete"]["at"] = markers.iso(NOW - timedelta(hours=20))
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        runtime.STORE_LEDGERS = {"reviews": stale}
        for patcher in (mock.patch.object(runtime, "state_issues", return_value=[{"number": ISSUE, "title": f"Reviews {TWO[0]}", "updated_at": markers.iso(NOW)}]),
                        mock.patch.object(runtime, "now", return_value=NOW),
                        mock.patch.object(effectivescope, "has_narrowing", return_value=False),
                        mock.patch.object(ledgerread, "issue_comments", return_value=[]),
                        mock.patch.object(runtime, "ledger_comments", side_effect=AssertionError("the stale copy is used, not the whole read"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.approval = reviewguard.Approval("app", 7, 12, fx.SHA, self.run, "", "0", "none")

    def check(self, by_id):
        with mock.patch.object(ledgerread, "one_comment", side_effect=lambda gh, cfg, cid: by_id.get(cid)) as one:
            reviewguard.check(self.gh, self.gh, self.cfg, self.approval)
        self.assertEqual([c.args[2] for c in one.call_args_list], [41], "the approval's line, by its id")

    def test_an_unedited_approval_merges(self):
        self.check({41: self.line})

    def test_an_approval_github_says_was_edited_within_its_second_stops_the_merge(self):
        # Astra, 2026-12-22: a REST time is to the second, so the line's own times cannot show such an edit.
        self.gh.edited_nodes = {"IC_41"}
        with self.assertRaises(effectivescope.ScopeError):
            self.check({41: self.line})

    def test_an_edited_approval_stops_the_merge_even_with_a_stale_copy(self):
        with self.assertRaises(effectivescope.ScopeError):
            self.check({41: dict(self.line, updated_at=markers.iso(NOW - timedelta(minutes=3)))})

    def test_an_approval_edited_to_drop_its_scope_stops_the_merge(self):
        # Astra on control#4508: with `scope=none` taken out, the edited line read as one from before scopes.
        dropped = self.line["body"].replace(" scope=none", "")
        self.assertNotIn("scope=", dropped)
        with self.assertRaises(effectivescope.ScopeError):
            self.check({41: dict(self.line, body=dropped, updated_at=markers.iso(NOW - timedelta(minutes=3)))})

    def test_an_unedited_approval_from_before_scopes_still_merges(self):
        self.check({41: dict(self.line, body=self.line["body"].replace(" scope=none", ""))})

    def test_a_deleted_approval_stops_the_merge(self):
        with self.assertRaises(effectivescope.ScopeError):
            self.check({})

    def test_an_approval_written_after_the_copy_merges(self):
        older = document([comment(40, "an older line of another commit", 21 * 60)], 40, TWO, ledger="reviews", title="Reviews")
        older["complete"]["at"] = markers.iso(NOW - timedelta(hours=20))
        runtime.STORE_LEDGERS = {"reviews": older}
        tail = comment(42, self.line["body"], 3)
        with mock.patch.object(ledgerread, "issue_comments", return_value=[tail]), \
                mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("the tail is GitHub's already")):
            reviewguard.check(self.gh, self.gh, self.cfg, self.approval)

    def test_an_action_naming_no_approved_run_is_checked_as_before(self):
        approval = reviewguard.Approval("app", 7, 12, fx.SHA, 0, "", "0", "none")
        with mock.patch.object(ledgerread, "one_comment", side_effect=AssertionError("not read")):
            reviewguard.check(self.gh, self.gh, self.cfg, approval)

    def test_a_later_line_whose_run_does_not_check_out_does_not_refuse(self):
        # As the planner (Planner.verdicts): a verdict counts only from its own work or review run.
        stray = comment(43, markers.review_marker("request_changes", "high", fx.SHA, repo="app", issue=7, base=fx.TIP, run=999_999,
                                                  scope_digest="none") + "\napp issue 7\n- No.", 1)
        with mock.patch.object(ledgerread, "issue_comments", return_value=[stray]):
            self.check({41: self.line})

    def test_a_later_valid_verdict_on_the_commit_stops_the_merge(self):
        later = comment(44, markers.review_marker("request_changes", "high", fx.SHA, repo="app", issue=7, base=fx.TIP,
                                                  run=fx.review_run("app", 12, fx.SHA), scope_digest="none") + "\napp issue 7\n- Not yet.", 1)
        with mock.patch.object(ledgerread, "issue_comments", return_value=[later]), self.assertRaises(effectivescope.ScopeError):
            self.check({41: self.line})

    def test_a_failed_read_is_githubs_error_so_act_tries_again_next_tick(self):
        from agentlib.github import GitHubError
        with mock.patch.object(ledgerread, "one_comment", side_effect=GitHubError(403, "GET", "comment", "rate limited")), \
                self.assertRaises(GitHubError):
            reviewguard.check(self.gh, self.gh, self.cfg, self.approval)


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class NeverGitHub(unittest.TestCase):
    """A review on the lab's forge looks its ticket up in the Unstick and Reviews ledgers, and has no GitHub to ask."""

    def setUp(self):
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)

    def part(self, *lines, sources=("store",), **complete):
        """`lines`: (n, text, minutes ago)."""
        whole = {"at": markers.iso(NOW - timedelta(minutes=5)), "watermark": 0, "months": SIX, "refused": [], **complete}
        ends = [markers.iso(NOW - timedelta(days=len(sources) - n)) for n in range(1, len(sources))]
        return {"schema": 1, "ledger": "unstick", "months": SIX, "fetched_at": markers.iso(NOW), "complete": whole, "revokes": [],
                "sources": [{"source": source, "from": since, "to": to} for source, since, to in zip(sources, [None, *ends], [*ends, None])],
                "lines": [{"key": f"st-{n:032x}", "comment_id": ledgerread.DIRECT_ID_BASE + n, "direct": True, "body": text, "author": "github-actions[bot]",
                           "at": markers.iso(NOW - timedelta(minutes=minutes)), "mirror_issue": None, "month": TWO[0]} for n, text, minutes in lines]}

    def ask(self, part, months=6):
        runtime.STORE_LEDGERS = part if part is None else {"unstick": part}
        refused = AssertionError("GitHub was asked")
        with mock.patch.object(runtime, "now", return_value=NOW), mock.patch.object(runtime, "state_issues", side_effect=refused), \
                mock.patch.object(ledgerread, "one_comment", side_effect=refused), mock.patch.object(ledgerread, "issue_comments", side_effect=refused), \
                mock.patch.object(runtime, "ledger_comments", side_effect=refused):
            return ledgerread.matching(mock.Mock(spec=[]), fx.cfg(), "Unstick", "card=app#12 ", months=months)

    def test_the_lines_themselves_oldest_first_and_only_the_ticket_s(self):
        found = self.ask(self.part((3, MINE + "\nlater", 10), (1, MINE, 90), (2, OTHER, 80)))
        self.assertEqual([c["body"] for c in found], [MINE, MINE + "\nlater"])
        self.assertTrue(all(effectivescope.unedited(c) and c["updated_at"] == c["created_at"] for c in found))

    def test_a_person_s_line_is_none(self):
        part = self.part((1, MINE, 90))
        part["lines"][0]["author"] = "someone"
        self.assertEqual(self.ask(part), [])

    def test_a_ledger_with_no_line_yet_is_an_empty_one(self):
        self.assertEqual(self.ask(self.part()), [])

    def test_a_copy_that_cannot_be_read_is_an_error_and_no_empty_ledger(self):
        bad = self.part((1, MINE, 90))
        bad["lines"][0]["body"] = ""
        # (Nor one without the list of the lines taken back, nor one of comments whose edit times nobody read.)
        for part in (bad, dict(self.part((1, MINE, 90)), months=TWO), dict(self.part((1, MINE, 90)), revokes=None), self.part((1, MINE, 90), sources=("github", "store"))):
            with self.assertRaises(ledgerread.NoCopy):
                self.ask(part)

    def test_a_line_taken_back_is_none(self):
        part = dict(self.part((1, MINE, 90), (2, MINE, 80)), revokes=[{"key": f"st-{1:032x}", "by": "founder", "at": markers.iso(NOW)}])
        self.assertEqual([c["id"] for c in self.ask(part)], [ledgerread.DIRECT_ID_BASE + 2])

    def test_the_lines_from_before_the_switch_come_from_the_copy_too(self):
        # agents' own case: the ledger lived on GitHub, then both ways, then in the store alone, and the last copy, made
        # after the switch, was read with every comment's edit time.
        old = [(1, MINE, 5 * 24 * 60), (2, OTHER, 5 * 24 * 60)]
        part = self.part(*old, (3, MINE + "\nlater", 10), sources=("github", "dual", "store"), edits=SIX, watermark=702)
        for line, number in zip(part["lines"], (701, 702)):
            line.update(key=f"gh-{number}", comment_id=number, direct=False, mirror_issue=40)
        found = self.ask(part)
        self.assertEqual([(c["id"], c["body"]) for c in found], [(701, MINE), (ledgerread.DIRECT_ID_BASE + 3, MINE + "\nlater")])
        self.assertTrue(all(effectivescope.unedited(c) for c in found))
        # One taken back (edited on GitHub before the switch, or by a line since) is none.
        self.assertEqual([c["id"] for c in self.ask(dict(part, revokes=[{"key": "gh-701", "by": "engine", "at": markers.iso(NOW)}]))], [ledgerread.DIRECT_ID_BASE + 3])
        # The copy made before the switch, or within its skew, can miss comments: GitHub is asked.
        switched = NOW - timedelta(days=1)
        for minutes in (-60, 0, 9):
            with self.assertRaisesRegex(AssertionError, "GitHub was asked"):
                self.ask(dict(part, complete=dict(part["complete"], at=markers.iso(switched + timedelta(minutes=minutes)))))
        self.assertEqual(len(self.ask(dict(part, complete=dict(part["complete"], at=markers.iso(switched + timedelta(minutes=10)))))), 2)

    def test_one_that_is_still_written_on_github_asks_github(self):
        for part in (self.part((1, MINE, 90), sources=("dual",)), self.part((1, MINE, 90), at=None)):
            with self.assertRaisesRegex(AssertionError, "GitHub was asked"):
                self.ask(part)


if __name__ == "__main__":
    unittest.main()
