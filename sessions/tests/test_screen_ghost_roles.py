"""The name screen keeps a ghost's character name right after its job and a
middle dot ("Builder · Max"), and screens the same name anywhere else
(sessions/screen.py; docs/pages.md, "Names are not kept"; control#6316)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import screen  # noqa: E402

CAST = os.path.join(os.path.dirname(os.path.dirname(HERE)), "ghosts", "cast.json")


class GhostRoles(unittest.TestCase):
    def screen(self, text, jobs=None):
        s = screen.Screen(allowed=("kestrel",), jobs=jobs)
        return s(text), s.taken

    def test_every_ghost_of_the_cast_keeps_its_name(self):
        with open(CAST, encoding="utf-8") as handle:
            displays = [g["display"] for g in json.load(handle)["ghosts"]]
        self.assertIn("Builder · Max", displays)
        for display in displays:
            text = f"{display} picked this up; call Jennifer Walsh"
            out, taken = self.screen(text)
            self.assertEqual(out, f"{display} picked this up; call [name taken out]", display)
            self.assertEqual([t["word"] for t in taken], ["Jennifer Walsh"], display)

    def test_a_renamed_ghost_keeps_its_name(self):
        # ghosts.yml lets a company rename its Builder (docs/ghosts.md): the job is what counts.
        self.assertEqual(self.screen("Builder · Maxine shipped it")[0], "Builder · Maxine shipped it")

    def test_the_name_elsewhere_is_screened(self):
        for text, want in (
            ("ask Max about the refund", "ask [name taken out] about the refund"),
            ("Customer · Max wants a demo", "Customer · [name taken out] wants a demo"),
            ("Max · Builder", "[name taken out] · Builder"),
            ("Builder Max wrote it", "Builder [name taken out] wrote it"),
            ("DevOps · Max wrote it", "DevOps · [name taken out] wrote it"),
            ("builder · Max wrote it", "builder · [name taken out] wrote it"),
            ("Builder · Max met Paige Turner", "Builder · Max met [name taken out]"),
        ):
            self.assertEqual(self.screen(text)[0], want, text)

    def test_a_full_name_after_a_job_is_still_a_person(self):
        # The ghost's name is one word: a known surname after it makes it a person's full name.
        for text, want in (
            ("Builder · Jennifer Walsh wrote it", "Builder · [name taken out] wrote it"),
            ("Writer · Paige Turner called", "Writer · [name taken out] called"),
            # A surname the Census list does not hold is a surname here too, as anywhere else.
            ("Builder · Jennifer Zyzzkowski wrote it", "Builder · [name taken out] wrote it"),
            ("Ops · Otto Zyzzkowski called", "Ops · [name taken out] called"),
        ):
            out, taken = self.screen(text)
            self.assertEqual(out, want, text)
            self.assertEqual(len(taken), 1, text)
        # A ghost right after another ghost is not its surname.
        for text in ("Ops · Otto Lead · VECTOR", "Ops · Otto Release · Leo", "Ops · Otto Writer · Paige"):
            self.assertEqual(self.screen(text), (text, []), text)

    def test_html_keeps_it_too(self):
        s = screen.Screen()
        self.assertEqual(s.html("<p>Writer · Paige asked <b>Sarah Lopez</b></p>"), "<p>Writer · Paige asked <b>[name taken out]</b></p>")

    def test_jobs_given_by_the_caller(self):
        self.assertEqual(self.screen("Captain · Max", jobs=("Captain",))[0], "Captain · Max")
        self.assertEqual(self.screen("Builder · Max", jobs=("Captain",))[0], "Builder · [name taken out]")

    def test_no_cast_screens_as_before_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = (os.path.join(tmp, "none.json"),)
            with self.assertLogs("screen", "WARNING") as logged:
                self.assertEqual(screen._jobs(missing), frozenset())
            self.assertIn("no cast", logged.output[0])
            self.assertEqual(self.screen("Builder · Max", jobs=())[0], "Builder · [name taken out]")

    def test_a_cast_file_is_read_for_its_jobs_only(self):
        # Its own cast, not the repository's: a job of two words, a ghost with only
        # its display, odd spacing, and entries that are not ghosts at all.
        cast = {"ghosts": [{"job": "Builder", "name": "Max", "display": "Builder · Max"},
                           {"job": "Night  Watch", "name": "Rae", "display": "Night Watch · Rae"},
                           {"name": "Ula", "display": "Keeper · Ula"},
                           {"name": "Nobody"}, "not a ghost", {"job": 7, "display": "x"}, {"job": "Bad<job>"}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cast.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(cast, handle)
            jobs = screen._jobs((path,))
        self.assertEqual(jobs, frozenset({"Builder", "Night Watch", "Keeper"}))
        s = screen.Screen(jobs=jobs)
        self.assertEqual(s("Night Watch · Rae and Keeper · Ula met Sarah Lopez"), "Night Watch · Rae and Keeper · Ula met [name taken out]")
        self.assertEqual(screen.Screen(jobs=jobs)("Writer · Paige"), "Writer · [name taken out]")

    def test_an_unreadable_cast_falls_to_the_next(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken, good = os.path.join(tmp, "broken.json"), os.path.join(tmp, "good.json")
            with open(broken, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            with open(good, "w", encoding="utf-8") as handle:
                json.dump({"ghosts": [{"job": "Ops", "display": "Ops · Otto"}]}, handle)
            self.assertEqual(screen._jobs((broken, good)), frozenset({"Ops"}))

if __name__ == "__main__":
    unittest.main()
