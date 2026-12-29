"""The founders' agenda as shipped: the schedule publishes it, it is pinned,
and its digest address is the one the meeting docs give.

tests/test_founders_agenda.py checks a fixture copy; this reads the files the
founders actually open, and breaks a copy of them each way to see the check
refuse it.
"""

import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from agentlib import pagefile, schedules  # noqa: E402

DIGEST_LINK = r"\[Founders brief digest list\]\(([^)]+)\)"
SCHEDULE, PAGE, DOCS = "schedules/founders-brief.md", "pages/founders-brief.json", "docs/meetings.md"
SHIPPED = (SCHEDULE, PAGE, DOCS)


def ships_agenda(root):
    """Whether this business ships the agenda: its page, or a schedule that publishes one. A copy made for another
    business (tests/make_copy.py) carries neither: pages/ is a business's own and never carried, and its adapted
    founders brief publishes no page. Removing one of the two alone is drift, and the check below refuses it."""
    if os.path.exists(os.path.join(root, PAGE)):
        return True
    if not os.path.exists(os.path.join(root, SCHEDULE)):
        return False
    return bool(schedules.load_one(os.path.join(root, "schedules"), "founders-brief").page)


def check_shipped_agenda(root):
    """Raise AssertionError when the shipped agenda has drifted."""
    if not os.path.exists(os.path.join(root, SCHEDULE)):
        raise AssertionError(f"{PAGE} ships, but {SCHEDULE} is gone")
    job = schedules.load_one(os.path.join(root, "schedules"), "founders-brief")
    if not job.page:
        raise AssertionError(f"{SCHEDULE} no longer publishes its page")
    if not os.path.exists(os.path.join(root, PAGE)):
        raise AssertionError(f"{SCHEDULE} publishes a page, but {PAGE} is gone")
    page = pagefile.load(root, job.id)
    if page.get("pinned") is not True:
        raise AssertionError(f"{PAGE} is not pinned")
    (note,) = [widget for widget in page["widgets"] if widget["kind"] == "note"]
    with open(os.path.join(root, DOCS), encoding="utf-8") as handle:
        docs_urls = set(re.findall(DIGEST_LINK, handle.read()))
    page_urls = set(re.findall(DIGEST_LINK, note["options"]["text"]))
    if len(docs_urls) != 1 or page_urls != docs_urls:
        raise AssertionError(f"digest address differs: page {sorted(page_urls)}, docs {sorted(docs_urls)}")


class ShippedFoundersAgenda(unittest.TestCase):
    def setUp(self):
        if not ships_agenda(ROOT):
            self.skipTest("this business ships no founders' agenda page (a copy made for another business)")

    def test_shipped_agenda_matches_schedule_and_meeting_docs(self):
        check_shipped_agenda(ROOT)

    def test_check_refuses_each_drift(self):
        def remove(path):
            def apply(root):
                os.remove(os.path.join(root, path))
            return apply

        def edit(path, old, new):
            def apply(root):
                with open(os.path.join(root, path), encoding="utf-8") as handle:
                    text = handle.read()
                self.assertIn(old, text)
                with open(os.path.join(root, path), "w", encoding="utf-8") as handle:
                    handle.write(text.replace(old, new))
            return apply

        drifts = {
            "schedule stops publishing": (edit(SCHEDULE, "\npage: true\n", "\npage: false\n"), "no longer publishes"),
            "page unpinned": (edit(PAGE, '"pinned": true', '"pinned": false'), "not pinned"),
            "digest address differs in the docs": (
                edit(DOCS, "example-org/control/issues?q=", "bromigos-org/other/issues?q="), "digest address differs"),
            "digest address differs on the page": (
                edit(PAGE, "example-org/control/issues?q=", "bromigos-org/other/issues?q="), "digest address differs"),
            "page removed while the schedule publishes it": (remove(PAGE), "is gone"),
            "schedule removed while the page ships": (remove(SCHEDULE), "is gone"),
        }
        for name, (apply, message) in drifts.items():
            with self.subTest(drift=name), tempfile.TemporaryDirectory() as root:
                for path in SHIPPED:
                    os.makedirs(os.path.join(root, os.path.dirname(path)), exist_ok=True)
                    shutil.copy(os.path.join(ROOT, path), os.path.join(root, path))
                check_shipped_agenda(root)
                apply(root)
                self.assertTrue(ships_agenda(root), "one file removed alone is drift, never a business without the page")
                with self.assertRaisesRegex(AssertionError, message):
                    check_shipped_agenda(root)


if __name__ == "__main__":
    unittest.main()
