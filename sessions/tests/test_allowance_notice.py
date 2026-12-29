"""A day's allowance the system reached is a must-see alert on the founders'
channel, never a silent stop (sessions/keeping.py `NOTICE`). Needs
a Postgres (SESSIONS_TEST_DSN) for the store's part."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import keeping  # noqa: E402
import test_must_see as base  # noqa: E402  (as a module: its own tests run there)


def notice(date="2026-12-02", kind="system_proposals", key=None):
    return {"type": keeping.NOTICE, "session": {"anchor": keeping.ANCHOR, "kind": "keeper", "title": "The card keeper"},
            "occurred_at": "2026-12-02T10:00:00Z", "actor": {"kind": "system", "id": "tick"},
            "source": {"adapter": "keeper", "key": key or f"keeper/notice/{kind}/{date}"}, "class": "index",
            "payload": {"kind": kind, "date": date, "line": "The system's own accepted proposals reached the day's allowance; the rest start tomorrow."}}


class Shape(unittest.TestCase):
    def test_its_key_names_its_kind_and_day(self):
        self.assertIsNone(keeping.check_payload(notice()["payload"], keeping.ANCHOR, "keeper/notice/system_proposals/2026-12-02", keeping.NOTICE))
        self.assertEqual(keeping.check_payload(notice()["payload"], keeping.ANCHOR, "keeper/notice/system_proposals/2026-12-01", keeping.NOTICE),
                         "keeper_notice_key_not_its_kind_and_date")
        self.assertEqual(keeping.check_payload(notice()["payload"], "github:1#2", "keeper/notice/system_proposals/2026-12-02", keeping.NOTICE),
                         "keeper_notice_in_another_session")

    def test_a_landing_on_a_persons_word_is_keyed_by_its_commit(self):
        key = "keeper/notice/person_landed/2026-12-02/" + "a" * 40
        payload = {"kind": "person_landed", "date": "2026-12-02", "of": "a" * 40, "line": "x"}
        self.assertIsNone(keeping.check_payload(payload, keeping.ANCHOR, key, keeping.NOTICE))
        self.assertTrue(keeping.SOURCE_KEY_RE.fullmatch(key))
        for wrong in ({**payload, "of": "b" * 40}, {k: v for k, v in payload.items() if k != "of"}, {**payload, "date": "2026-12-03"}, {**payload, "kind": "tick_keeper"}):
            self.assertEqual(keeping.check_payload(wrong, keeping.ANCHOR, key, keeping.NOTICE), "keeper_notice_key_not_its_kind_and_date", wrong)
        self.assertIsNotNone(keeping.check_payload(payload, keeping.ANCHOR, "keeper/notice/person_landed/2026-12-02", keeping.NOTICE))
        self.assertIsNotNone(keeping.check_payload({**notice()["payload"], "of": "a" * 40}, keeping.ANCHOR, "keeper/notice/system_proposals/2026-12-02", keeping.NOTICE))


class Stored(base.MustSeeTest):
    def test_the_founders_channel_hears_it_once(self):
        self.relay([notice()])
        self.maker()
        (message,) = self.company()
        self.assertEqual([(i["kind"], i["line"]) for i in message["message"]["items"]],
                         [("alert", "The system's own accepted proposals reached the day's allowance; the rest start tomorrow.")])
        self.relay([notice()])
        self.maker()
        self.assertEqual(self.company(), [], "the same day's notice is not told again")

    def test_each_landing_on_a_persons_word_is_told_once(self):
        def landed(sha):
            found = notice(kind="person_landed", key=f"keeper/notice/person_landed/2026-12-02/{sha}")
            found["payload"].update(of=sha, line=f"landed as {sha[:8]}")
            return found
        self.relay([landed("a" * 40), landed("b" * 40), landed("a" * 40)])
        self.maker()
        self.assertEqual(sorted(i["line"] for m in self.company() for i in m["message"]["items"]), ["landed as aaaaaaaa", "landed as bbbbbbbb"])

    def test_many_landings_at_once_are_lines_and_never_a_count(self):
        shas = [f"{n:040x}" for n in range(1, 24)]
        for sha in shas:
            found = notice(kind="person_landed", key=f"keeper/notice/person_landed/2026-12-02/{sha}")
            found["payload"].update(of=sha, line=f"landed as {sha}")
            self.relay([found])
        seen = []
        for _ in range(4):
            self.maker()
            seen += [m["message"] for m in self.company()]
        self.assertEqual(sorted(i["line"] for m in seen for i in m["items"]), [f"landed as {s}" for s in shas])
        self.assertTrue(all(len(m["items"]) <= 10 and not m["more"] for m in seen))


for _name in [n for n in dir(base.MustSeeTest) if n.startswith("test_")]:
    if _name not in vars(Stored):
        setattr(Stored, _name, None)


if __name__ == "__main__":
    unittest.main()
