"""When a commit of somebody else's action was published (agentlib/releaseage.py):
a date counts only where nobody could have moved it."""
import unittest
from datetime import datetime, timezone

from agentlib import releaseage

SHA, OTHER = "a" * 40, "b" * 40


def day(n):
    return f"2026-12-{n:02d}T10:00:00Z"


def when(n):
    return datetime(2026, 12, n, 10, tzinfo=timezone.utc)


class Fake:
    def __init__(self, repo, **release):
        self.asked, self.repo = [], repo
        self.release = {"tag_name": "v2", "draft": False, "prerelease": False, "immutable": True, "published_at": day(1), "updated_at": day(1), **release}
        self.tags = [{"name": "v2", "commit": {"sha": SHA}}, {"name": "v1", "commit": {"sha": OTHER}}]
        self.commit = {"sha": SHA, "commit": {"committer": {"date": day(1)}, "verification": {"verified": True, "verified_at": day(1)}}}

    def __call__(self, path):
        self.asked.append(path)
        at = f"/repos/{self.repo}/"
        return self.tags if path.startswith(at + "tags?") and path.endswith("page=1") else {
            at + "releases/tags/v2": self.release, at + f"commits/{SHA}": self.commit}.get(path)


class ReleaseAge(unittest.TestCase):
    def test_a_release_whose_tag_cannot_move(self):
        fake = Fake("acme/tool")
        released = releaseage.reader(fake)
        self.assertEqual(released("acme/tool", SHA), when(1))
        asked = len(fake.asked)
        self.assertEqual(released("acme/tool", SHA), when(1))
        self.assertEqual(len(fake.asked), asked, "each question is asked once")

    def test_a_release_changed_later_counts_from_then(self):
        self.assertEqual(releaseage.reader(Fake("acme/tool", updated_at=day(9)))("acme/tool", SHA), when(9))

    def test_a_tag_that_can_move_has_no_known_age(self):
        for said in (False, None, "true"):
            self.assertIsNone(releaseage.reader(Fake("acme/tool", immutable=said))("acme/tool", SHA))

    def test_githubs_own_counts_from_the_later_of_the_release_and_the_signature(self):
        fake = Fake("actions/checkout", immutable=False)
        self.assertEqual(releaseage.reader(fake)("actions/checkout", SHA), when(1))
        fake.commit["commit"]["verification"]["verified_at"] = day(20)          # the tag was moved to a commit made since
        self.assertEqual(releaseage.reader(fake)("actions/checkout", SHA), when(20))
        for proof in ({"verified": False, "verified_at": day(1)}, {"verified": True, "verified_at": None}, None):
            fake.commit["commit"]["verification"] = proof
            self.assertIsNone(releaseage.reader(fake)("actions/checkout", SHA))
        self.assertIsNone(releaseage.reader(Fake("actions-evil/checkout", immutable=False))("actions-evil/checkout", SHA))

    def test_what_is_no_release_has_no_age(self):
        self.assertIsNone(releaseage.reader(Fake("acme/tool"))("acme/tool", OTHER), "v1 has no release")
        self.assertIsNone(releaseage.reader(Fake("acme/tool"))("acme/tool", "c" * 40), "no tag")
        for more in ({"draft": True}, {"prerelease": True}, {"published_at": None}, {"updated_at": "soon"}, {"published_at": "2026-12-01T10:00:00"}, {"tag_name": "v3"}):
            with self.subTest(more=more):
                self.assertIsNone(releaseage.reader(Fake("acme/tool", **more))("acme/tool", SHA))

    def test_no_answer_and_a_name_that_is_not_one(self):
        def broken(_path):
            raise OSError("no network")
        self.assertIsNone(releaseage.reader(broken)("acme/tool", SHA))
        self.assertIsNone(releaseage.reader(lambda _path: {"message": "Not Found"})("acme/tool", SHA))
        fake = Fake("acme/tool")
        for action, commit in (("acme/tool/../x", SHA), ("docker.io/acme/tool", f"sha256:{'a' * 64}"), ("acme/tool?x", SHA), ("acme/tool", "v2"), ("..", SHA)):
            self.assertIsNone(releaseage.reader(fake)(action, commit))
        self.assertEqual(fake.asked, [])


if __name__ == "__main__":
    unittest.main()
