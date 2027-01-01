"""Task hand-overs (agentlib/handover.py): making a record with its notes,
linking it to the work and the hand-over before it, and reading a task's
chain back with one identity.

    python3 -m unittest tests.test_handover -v
"""

import copy
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone, tzinfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import handover  # noqa: E402
from agentlib.handover import Invalid  # noqa: E402

WHEN = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
NOVA = {"kind": "ghost", "id": "nova"}
DESIGN = {"kind": "line", "id": "design"}
ORBIT = {"kind": "ghost", "id": "orbit"}

# Credential-shaped values, assembled here so no such string stands in the
# source. Each is one sanitizer.py redacts.
GITHUB_SHAPED = "ghp" + "_" + "a" * 36          # a valid ghost id by its pattern alone
SLACK_SHAPED = "xox" + "b-" + "a" * 12          # a valid line name by its pattern alone
AWS_SHAPED = "AK" + "IA" + "A" * 16             # a valid link reference by its pattern alone


def first(**over) -> dict:
    args = {"task": "app#7", "by": NOVA, "to": DESIGN, "done": ["Parser returns [] for empty input"], "learned": ["The fixtures are UTF-16"],
            "left": ["The CLI wrapper"], "work": [{"kind": "pull", "ref": "app#9"}, {"kind": "run", "ref": "1234567"}], "at": WHEN}
    args.update(over)
    return handover.create(**args)


def second(previous, **over) -> dict:
    args = {"task": "app#7", "by": DESIGN, "to": ORBIT, "left": ["Wire the wrapper to the parser"], "work": [{"kind": "commit", "ref": "abc1234"}],
            "previous": previous, "at": WHEN + timedelta(hours=1)}
    args.update(over)
    return handover.create(**args)


class Creation(unittest.TestCase):
    def test_first_hand_over(self):
        record = first()
        self.assertEqual(record, {"schema": 1, "task": "app#7", "seq": 1, "from": NOVA, "to": DESIGN, "at": "2026-12-10T09:00:00Z",
                                  "notes": {"done": ["Parser returns [] for empty input"], "learned": ["The fixtures are UTF-16"], "left": ["The CLI wrapper"]},
                                  "links": [{"kind": "pull", "ref": "app#9"}, {"kind": "run", "ref": "1234567"}]})

    def test_tracker_key_is_a_task(self):
        self.assertEqual(first(task="ABC-12")["task"], "ABC-12")

    def test_unknown_task_shape_refused(self):
        for task in ("", "app", "app#0", "abc-12", "app#7 ", "app#7\nx", 7, None):
            with self.subTest(task=task), self.assertRaises(Invalid):
                first(task=task)

    def test_parties(self):
        for bad in ({"kind": "person", "id": "sam"}, {"kind": "ghost", "id": "Nova"}, {"kind": "line", "id": "De sign"},
                    {"kind": "ghost"}, {"kind": "ghost", "id": "nova", "note": "x"}, "nova", None):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                first(to=bad)

    def test_not_to_oneself(self):
        with self.assertRaises(Invalid):
            first(to=dict(NOVA))

    def test_time_needs_a_zone(self):
        with self.assertRaises(Invalid):
            first(at=datetime(2026, 12, 10, 9, 0))

    def test_a_zone_without_an_offset_is_refused(self):
        # tzinfo is set but utcoffset() is None: astimezone() would read it
        # as the machine's local time, so two machines would differ.
        class NoOffset(tzinfo):
            def utcoffset(self, dt):
                return None

        with self.assertRaises(Invalid):
            first(at=datetime(2026, 12, 10, 9, 0, tzinfo=NoOffset()))

    def test_time_is_written_in_utc(self):
        self.assertEqual(first(at=datetime(2026, 12, 10, 10, 0, tzinfo=timezone(timedelta(hours=1))))["at"], "2026-12-10T09:00:00Z")

    def test_default_time_is_now(self):
        before = datetime.now(timezone.utc).replace(microsecond=0)
        at = datetime.strptime(first(at=None)["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertGreaterEqual(at, before)


class Notes(unittest.TestCase):
    def test_lines_are_kept_in_order_and_trimmed(self):
        self.assertEqual(handover.notes(done=[" one ", "two"], left=["three"]), {"done": ["one", "two"], "learned": [], "left": ["three"]})

    def test_at_least_one_line(self):
        with self.assertRaises(Invalid):
            handover.notes()

    def test_refused(self):
        for bad in ({"done": "one line, not a list"}, {"done": [""]}, {"done": ["  "]}, {"done": ["x" * 301]}, {"done": ["a\nb"]},
                    {"learned": [3]}, {"left": ["x"] * 9}):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                handover.notes(**bad)

    def test_unicode_line_breaks_refused(self):
        for sep in ("\u2028", "\u2029", "\x85", "\x0b", "\x0c"):
            with self.subTest(sep=repr(sep)), self.assertRaises(Invalid):
                handover.notes(done=["one" + sep + "two"])

    def test_stored_notes_need_every_key(self):
        record = first()
        del record["notes"]["learned"]
        with self.assertRaises(Invalid):
            handover.verify(record)


class Linking(unittest.TestCase):
    def test_second_links_the_first_and_keeps_the_identity(self):
        one = first()
        two = second(one)
        self.assertEqual(two["task"], "app#7")
        self.assertEqual(two["seq"], 2)
        self.assertEqual(two["links"], [{"kind": "handover", "ref": "app#7/1"}, {"kind": "commit", "ref": "abc1234"}])
        self.assertEqual(handover.chain([one, two]), [one, two])

    def test_repeated_links_kept_once(self):
        self.assertEqual(handover.links([{"kind": "pull", "ref": "app#9"}, {"kind": "pull", "ref": "app#9"}]), [{"kind": "pull", "ref": "app#9"}])

    def test_bad_links_refused(self):
        for bad in ([{"kind": "wiki", "ref": "x"}], [{"kind": "pull"}], [{"kind": "pull", "ref": "a b"}], [{"kind": "pull", "ref": "x", "why": "y"}],
                    "app#9", [{"kind": "pull", "ref": "x%d" % n} for n in range(41)]):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                handover.links(bad)

    def test_work_cannot_claim_a_hand_over_link(self):
        with self.assertRaises(Invalid):
            first(work=[{"kind": "handover", "ref": "app#7/3"}])

    def test_another_task_cannot_continue_the_chain(self):
        with self.assertRaises(Invalid):
            second(first(), task="app#8")

    def test_only_the_holder_hands_over(self):
        with self.assertRaises(Invalid):
            second(first(), by=ORBIT, to=NOVA)

    def test_not_earlier_than_the_one_before(self):
        with self.assertRaises(Invalid):
            second(first(), at=WHEN - timedelta(seconds=1))

    def test_chain_refusals(self):
        one = first()
        two = second(one)
        three = handover.create("app#7", ORBIT, NOVA, done=["Wired"], previous=two, at=WHEN + timedelta(hours=2))
        self.assertEqual(len(handover.chain([one, two, three])), 3)
        for records in ([two], [one, three], [one, two, two], [two, one]):
            with self.subTest(seqs=[r["seq"] for r in records]), self.assertRaises(Invalid):
                handover.chain(records)
        moved = copy.deepcopy(two)
        moved["from"] = dict(ORBIT)
        moved["to"] = dict(NOVA)
        with self.assertRaises(Invalid):
            handover.chain([one, moved])
        other = copy.deepcopy(two)
        other["task"] = "app#8"
        other["links"][0]["ref"] = "app#8/1"
        with self.assertRaises(Invalid):
            handover.chain([one, other])
        early = copy.deepcopy(two)
        early["at"] = "2026-12-10T08:59:59Z"
        with self.assertRaises(Invalid):
            handover.chain([one, early])

    def test_holder_and_history(self):
        one = first()
        two = second(one)
        self.assertIsNone(handover.holder([]))
        self.assertEqual(handover.holder([one]), DESIGN)
        self.assertEqual(handover.holder([one, two]), ORBIT)
        self.assertEqual(handover.history([one, two]), [
            {"seq": 1, "by": NOVA, "kind": "pull", "ref": "app#9"},
            {"seq": 1, "by": NOVA, "kind": "run", "ref": "1234567"},
            {"seq": 2, "by": DESIGN, "kind": "commit", "ref": "abc1234"},
        ])


class Stored(unittest.TestCase):
    def test_verify_returns_the_record(self):
        record = first()
        self.assertEqual(handover.verify(record), record)

    def test_stored_refusals(self):
        def broken(change):
            record = first()
            change(record)
            return record

        cases = {
            "schema as text": lambda r: r.update(schema="1"),
            "schema as bool": lambda r: r.update(schema=True),
            "seq as bool": lambda r: r.update(seq=True),
            "seq zero": lambda r: r.update(seq=0),
            "extra key": lambda r: r.update(extra=1),
            "at without Z": lambda r: r.update(at="2026-12-10T09:00:00"),
            "at not a time": lambda r: r.update(at="2026-02-30T09:00:00Z"),
            "at as datetime": lambda r: r.update(at=WHEN),
            "seq 2 without its link": lambda r: r.update(seq=2),
            "link kind not a string": lambda r: r["links"].append({"kind": ["pull"], "ref": "x"}),
            "to oneself": lambda r: r.update(to=dict(NOVA)),
        }
        for name, change in cases.items():
            with self.subTest(name), self.assertRaises(Invalid):
                handover.verify(broken(change))

    def test_render(self):
        text = handover.render(second(first()))
        self.assertEqual(text, "Hand-over 2 of app#7: line design to ghost orbit, 2026-12-10T10:00:00Z\n"
                               "Left:\n- Wire the wrapper to the parser\n"
                               "Work: handover app#7/1, commit abc1234")

    def test_render_refuses_a_bad_stored_time(self):
        record = first()
        record["at"] = "yesterday"
        with self.assertRaises(Invalid):
            handover.render(record)


class Credentials(unittest.TestCase):
    """A credential's shape is refused in every field, when made and when read."""

    def test_one_short_of_a_credential_is_accepted_in_every_field(self):
        # The same values one character short of a credential's shape are
        # taken in every field, when made and when read back: so what the
        # tests below refuse is refused for its credential shape, not for
        # the field's own pattern.
        ghost, line, ref = GITHUB_SHAPED[:-1], SLACK_SHAPED[:-3], AWS_SHAPED[:-1]
        record = first(task=line + "#1", by={"kind": "ghost", "id": ghost}, to={"kind": "line", "id": line},
                       done=["token " + ghost], learned=[line], left=[ref], work=[{"kind": "run", "ref": ref}])
        self.assertEqual((record["task"], record["from"]["id"], record["to"]["id"], record["links"]),
                         (line + "#1", ghost, line, [{"kind": "run", "ref": ref}]))
        self.assertEqual(record["notes"], {"done": ["token " + ghost], "learned": [line], "left": [ref]})
        self.assertEqual(handover.chain([record]), [record])

    def test_refused_on_creation(self):
        cases = {
            "notes": {"done": ["token " + GITHUB_SHAPED]},
            "learned": {"learned": [SLACK_SHAPED]},
            "task": {"task": SLACK_SHAPED + "#1"},
            "ghost id": {"to": {"kind": "ghost", "id": GITHUB_SHAPED}},
            "line id": {"by": {"kind": "line", "id": SLACK_SHAPED}},
            "link": {"work": [{"kind": "run", "ref": AWS_SHAPED}]},
        }
        for name, over in cases.items():
            with self.subTest(name):
                with self.assertRaises(Invalid) as caught:
                    first(**over)
                self.assertIn("credential", str(caught.exception))

    def test_refused_in_stored_records(self):
        cases = {
            "notes": lambda r: r["notes"]["left"].append(GITHUB_SHAPED),
            "task": lambda r: r.update(task=SLACK_SHAPED + "#1"),
            "from": lambda r: r.update({"from": {"kind": "ghost", "id": GITHUB_SHAPED}}),
            "to": lambda r: r.update(to={"kind": "line", "id": SLACK_SHAPED}),
            "link": lambda r: r["links"].append({"kind": "item", "ref": AWS_SHAPED}),
        }
        for name, change in cases.items():
            record = first()
            change(record)
            for read in (handover.verify, handover.render, lambda r: handover.chain([r]), lambda r: handover.holder([r]), lambda r: handover.history([r])):
                with self.subTest(name):
                    with self.assertRaises(Invalid) as caught:
                        read(record)
                    self.assertIn("credential", str(caught.exception))


class Limit(unittest.TestCase):
    """Creation and reading agree on how long a chain may be."""

    def build(self, count):
        parties = (NOVA, DESIGN)
        records, previous = [], None
        for n in range(count):
            previous = handover.create("app#7", parties[n % 2], parties[(n + 1) % 2], done=[f"step {n + 1}"], previous=previous,
                                       at=WHEN + timedelta(minutes=n))
            records.append(previous)
        return records

    def test_the_longest_chain_creation_makes_is_read(self):
        records = self.build(handover.MAX_CHAIN)
        self.assertEqual(records[-1]["seq"], handover.MAX_CHAIN)
        self.assertEqual(len(handover.chain(records)), handover.MAX_CHAIN)
        self.assertEqual(handover.holder(records), NOVA if handover.MAX_CHAIN % 2 == 0 else DESIGN)

    def test_one_past_the_limit_is_refused_when_made(self):
        records = self.build(handover.MAX_CHAIN)
        with self.assertRaises(Invalid):
            handover.create("app#7", records[-1]["to"], records[-1]["from"], done=["one more"], previous=records[-1],
                            at=WHEN + timedelta(days=1))

    def test_a_stored_record_past_the_limit_is_refused(self):
        record = first()
        record["seq"] = handover.MAX_CHAIN + 1
        record["links"].insert(0, {"kind": "handover", "ref": f"app#7/{handover.MAX_CHAIN}"})
        with self.assertRaises(Invalid) as caught:
            handover.verify(record)
        self.assertIn("seq", str(caught.exception))


class Times(unittest.TestCase):
    """Every time creation writes is one the validator reads back."""

    def test_year_below_1000_is_written_with_four_digits_and_links(self):
        early = datetime(999, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        one = first(at=early)
        self.assertEqual(one["at"], "0999-01-02T03:04:05Z")
        two = second(one, at=early + timedelta(days=1))
        self.assertEqual(handover.chain([one, two]), [one, two])
        self.assertEqual(handover.holder([one, two]), ORBIT)

    def test_year_one(self):
        self.assertEqual(first(at=datetime(1, 1, 1, tzinfo=timezone.utc))["at"], "0001-01-01T00:00:00Z")


class Copies(unittest.TestCase):
    """What the module returns shares nothing with what it was given."""

    def test_holder_is_a_copy(self):
        one = first()
        kept = copy.deepcopy(one)
        handover.holder([one])["id"] = "orbit"
        self.assertEqual(one, kept)

    def test_history_is_a_copy(self):
        one = first()
        kept = copy.deepcopy(one)
        for entry in handover.history([one]):
            entry["by"]["id"] = "orbit"
            entry["ref"] = "changed"
        self.assertEqual(one, kept)

    def test_chain_and_verify_are_copies(self):
        one = first()
        kept = copy.deepcopy(one)
        handover.chain([one])[0]["to"]["id"] = "orbit"
        handover.verify(one)["notes"]["done"].append("more")
        handover.verify(one)["links"].clear()
        self.assertEqual(one, kept)

    def test_created_record_does_not_share_its_inputs(self):
        by, done, work = dict(NOVA), ["one"], [{"kind": "pull", "ref": "app#9"}]
        record = first(by=by, done=done, work=work)
        by["id"] = "orbit"
        done.append("two")
        work[0]["ref"] = "app#10"
        self.assertEqual(record["from"], NOVA)
        self.assertEqual(record["notes"]["done"], ["one"])
        self.assertEqual(record["links"], [{"kind": "pull", "ref": "app#9"}])

    def test_previous_is_not_changed(self):
        one = first()
        kept = copy.deepcopy(one)
        second(one)
        self.assertEqual(one, kept)


if __name__ == "__main__":
    unittest.main()
