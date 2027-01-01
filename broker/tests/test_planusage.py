"""Each Claude account's own usage, read from Anthropic by the broker
(planusage.py; docs/accounts.md, "The plan's own reading"). No network: a
fake Anthropic answers."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import planusage  # noqa: E402
import test_holds  # noqa: E402
from test_holds import NOW, OWN_A, OWN_B, POOL_ONE, POOL_TWO  # noqa: E402


def setUpModule():
    test_holds.setUpModule()


def iso(moment: float) -> str:
    return planusage.stamp(moment).replace("Z", "+00:00")


def answer(five=37.0, week=81.0, opus=None, five_reset=NOW + 3 * 3600, week_reset=NOW + 26 * 3600) -> bytes:
    """Anthropic's answer, as Claude Code's `/usage` reads it."""
    return json.dumps({"five_hour": {"utilization": five, "resets_at": iso(five_reset)} if five is not None else None,
                       "seven_day": {"utilization": week, "resets_at": iso(week_reset)},
                       "seven_day_opus": {"utilization": opus, "resets_at": iso(week_reset + 3600)} if opus is not None else None,
                       "extra_usage": {"is_enabled": False}}).encode()


class Parse(unittest.TestCase):
    def test_the_windows_as_shares_with_their_resets(self):
        self.assertEqual(planusage.parse_usage(answer(), NOW),
                         {"five_hour": (0.37, NOW + 3 * 3600), "seven_day": (0.81, NOW + 26 * 3600)})

    def test_the_week_is_the_binding_one_of_the_plans_and_opuss(self):
        self.assertEqual(planusage.parse_usage(answer(opus=92.0), NOW)["seven_day"], (0.92, NOW + 27 * 3600))
        self.assertEqual(planusage.parse_usage(answer(opus=10.0), NOW)["seven_day"], (0.81, NOW + 26 * 3600))

    def test_a_window_that_reset_or_is_odd_is_left_out(self):
        self.assertNotIn("five_hour", planusage.parse_usage(answer(five_reset=NOW - 1), NOW))
        self.assertNotIn("five_hour", planusage.parse_usage(answer(five=None), NOW))
        self.assertEqual(planusage.parse_usage(answer(week=250.0), NOW)["seven_day"][0], 1.0, "held to 0-100%")
        for raw in (b"not json", b"[]", b'{"error": "x"}', json.dumps({"seven_day": {"utilization": True, "resets_at": iso(NOW + 60)}}).encode()):
            with self.subTest(raw=raw):
                self.assertFalse(planusage.parse_usage(raw, NOW))


class Read(unittest.TestCase):
    def test_one_read_with_the_accounts_token_and_the_beta(self):
        sent = []

        def send(url, headers, timeout):
            sent.append((url, headers, timeout))
            return 200, answer()

        self.assertEqual(planusage.read_usage(OWN_A, send, NOW), (200, {"five_hour": (0.37, NOW + 3 * 3600), "seven_day": (0.81, NOW + 26 * 3600)}, "ok"))
        (url, headers, timeout), = sent
        self.assertEqual(url, "https://api.anthropic.com/api/oauth/usage")
        self.assertEqual((headers["Authorization"], headers["anthropic-beta"], timeout), (f"Bearer {OWN_A}", "oauth-2025-04-20", 10))

    def test_each_failure_says_why(self):
        cases = ((403, b'{"error":{"message":"OAuth token does not meet scope requirement user:profile"}}', "scope"),
                 (401, b'{"error":"invalid"}', "refused"), (500, b"", "not_usage"), (200, b"<html>", "not_usage"))
        for status, raw, why in cases:
            with self.subTest(status=status):
                self.assertEqual(planusage.read_usage(OWN_A, lambda u, h, t, s=status, r=raw: (s, r), NOW), (status, None, why))

        def down(url, headers, timeout):
            raise OSError("no route")

        self.assertEqual(planusage.read_usage(OWN_A, down, NOW), (0, None, "unreachable"))


class Reader(test_holds.Holds):
    """The broker's reader, over test_holds' two businesses: accounts 1 and 2
    are the same two subscriptions in both, account 3 each one's own."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.answers = {}
        self.pinged, self.ping_answers = [], {}
        self.reader = planusage.Reader(self.a.plan_usage_tokens, log=lambda **f: self.lines.append(f), clock=lambda: self.now, send=self.send,
                                       post=self.post, ping=False)
        self.a.plan_usage = self.reader

    def post(self, url, headers, body, timeout):
        token = headers["Authorization"].removeprefix("Bearer ")
        self.pinged.append((url, token, json.loads(body)))
        return self.ping_answers.get(token, (200, {}))

    def send(self, url, headers, timeout):
        token = headers["Authorization"].removeprefix("Bearer ")
        self.asked.append(token)
        return self.answers.get(token, (200, answer()))

    def test_each_subscription_is_read_once_and_then_every_five_minutes(self):
        self.reader.tokens = lambda: self.a.plan_usage_tokens() + self.b.plan_usage_tokens()
        self.reader.read_once()
        self.assertEqual(sorted(self.asked), sorted([POOL_ONE, POOL_TWO, OWN_A, OWN_B]), "the shared two once, each own one once")
        self.reader.read_once()
        self.assertEqual(len(self.asked), 4, "not again before READ_SECONDS")
        self.now += planusage.READ_SECONDS
        self.reader.read_once()
        self.assertEqual(len(self.asked), 8)

    def test_the_tick_gets_its_accounts_readings_in_the_pending_answer(self):
        self.answers[POOL_TWO] = (200, answer(five=5.0, week=93.0))
        self.answers[OWN_A] = (403, b'{"error":{"message":"OAuth token does not meet scope requirement user:profile"}}')
        self.reader.read_once()
        data = self.pending(self.a)
        week = {u["account"]: u["utilization"] for u in data["usage"] if u["window"] == "seven_day"}
        self.assertEqual(week, {1: 0.81, 2: 0.93})
        self.assertEqual(data["usage"][0], {"account": 1, "window": "five_hour", "utilization": 0.37, "resets_at": planusage.stamp(NOW + 3 * 3600),
                                            "read_at": planusage.stamp(NOW)})
        self.assertEqual(data["usage_unread"], [{"account": 3, "why": "scope", "status": 403}])
        text = json.dumps(data) + json.dumps(self.lines)
        for token in (POOL_ONE, POOL_TWO, OWN_A, OWN_B):
            self.assertNotIn(token, text, "a token is never sent or logged")
        (refused,) = [line for line in self.lines if line.get("event") == "plan_usage" and line["decision"] == "unread"]
        self.assertEqual((refused["decision"], refused["reason"], refused["account"]), ("unread", "scope", 3))

    def test_a_token_the_read_refuses_is_read_by_a_ping_every_half_hour(self):
        """2026-12-15: every account's setup-token answered the usage read 403
        (scope). An inference answer carries the windows in its headers, as
        Claude Code reads them while it works: one minimal request, its
        headers the reading."""
        self.reader.ping = True
        self.answers[OWN_A] = (403, b'{"error":{"message":"OAuth token does not meet scope requirement user:profile"}}')
        headers = {"anthropic-ratelimit-unified-5h-utilization": "0.12", "anthropic-ratelimit-unified-5h-reset": str(int(NOW + 2 * 3600)),
                   "anthropic-ratelimit-unified-7d-utilization": "0.88", "anthropic-ratelimit-unified-7d-reset": str(int(NOW + 39 * 3600)),
                   "content-type": "application/json"}
        self.ping_answers[OWN_A] = (200, headers)
        self.reader.read_once()
        ((url, token, body),) = self.pinged
        self.assertEqual((url, token), (planusage.MESSAGES_URL, OWN_A), "only the refused account is pinged")
        self.assertEqual((body["max_tokens"], body["model"], body["messages"]), (1, planusage.PING_MODEL, [{"role": "user", "content": "ok"}]),
                         "a few tokens a ping")
        data = self.pending(self.a)
        self.assertIn({"account": 3, "window": "seven_day", "utilization": 0.88, "resets_at": planusage.stamp(NOW + 39 * 3600),
                       "read_at": planusage.stamp(NOW)}, data["usage"])
        self.assertNotIn(3, [u["account"] for u in data.get("usage_unread", [])], "read: not unread")
        # Not again before PING_SECONDS, and the refused read is not asked meanwhile.
        self.now += planusage.READ_SECONDS
        self.asked.clear()
        self.reader.read_once()
        self.assertEqual(len(self.pinged), 1)
        self.assertNotIn(OWN_A, self.asked)
        self.now += planusage.PING_SECONDS
        self.reader.read_once()
        self.assertEqual(len(self.pinged), 2)
        self.assertNotIn(OWN_A, self.asked, "the usage read waits REFUSED_SECONDS")

    def test_a_ping_with_no_headers_or_refused_says_why(self):
        self.reader.ping = True
        self.answers[OWN_A] = (403, b"scope")
        self.ping_answers[OWN_A] = (200, {"content-type": "application/json"})
        self.reader.read_once()
        self.assertIn({"account": 3, "why": "ping_no_headers", "status": 200}, self.pending(self.a)["usage_unread"])
        self.assertEqual(planusage.ping_usage(OWN_A, lambda u, h, b, t: (401, {}), NOW), (401, None, "refused"))
        limited = {"anthropic-ratelimit-unified-7d-utilization": "1.02", "anthropic-ratelimit-unified-7d-reset": str(int(NOW + 3600))}
        self.assertEqual(planusage.ping_usage(OWN_A, lambda u, h, b, t: (429, limited), NOW), (429, {"seven_day": (1.02, NOW + 3600)}, "ok"),
                         "a refusal for the limit carries the reading too")

    def test_the_header_reader_keeps_only_sane_windows(self):
        good = {"anthropic-ratelimit-unified-5h-utilization": "0.3", "anthropic-ratelimit-unified-5h-reset": str(int(NOW + 600))}
        self.assertEqual(planusage.parse_headers(good, NOW), {"five_hour": (0.3, NOW + 600)})
        for bad in ({**good, "anthropic-ratelimit-unified-5h-utilization": "x"}, {**good, "anthropic-ratelimit-unified-5h-reset": str(int(NOW - 1))},
                    {**good, "anthropic-ratelimit-unified-5h-utilization": "9"}, {}):
            self.assertIsNone(planusage.parse_headers(bad, NOW), bad)

    def test_a_refusal_is_asked_again_only_after_hours(self):
        self.answers[OWN_A] = (403, b"forbidden")
        self.reader.read_once()
        self.now += planusage.READ_SECONDS + 1
        self.asked.clear()
        self.reader.read_once()
        self.assertNotIn(OWN_A, self.asked)
        self.now += planusage.REFUSED_SECONDS
        self.reader.read_once()
        self.assertIn(OWN_A, self.asked)

    def test_a_failed_read_keeps_the_last_good_one_while_it_holds(self):
        self.reader.read_once()
        self.answers[POOL_ONE] = (503, b"")
        self.now += planusage.READ_SECONDS
        self.reader.read_once()
        data = self.pending(self.a)
        self.assertIn({"account": 1, "window": "seven_day", "utilization": 0.81, "resets_at": planusage.stamp(NOW + 26 * 3600),
                       "read_at": planusage.stamp(NOW)}, data["usage"])
        self.assertIn({"account": 1, "why": "not_usage", "status": 503}, data["usage_unread"])
        # Past its reset the old reading says nothing.
        self.now = NOW + 27 * 3600
        self.assertFalse([u for u in self.pending(self.a)["usage"] if u["account"] == 1 and u["window"] == "seven_day"])

    def test_a_rotated_token_is_read_as_new(self):
        self.reader.read_once()
        rotated = "sk-ant-oat01-" + "r" * 80
        with open(os.path.join(self.dir.name, "example", "claude_3"), "w", encoding="ascii") as handle:
            handle.write(rotated + "\n")
        self.asked.clear()
        self.reader.read_once()
        self.assertEqual(self.asked, [rotated])
        self.assertNotIn({"account": 3, "why": "not_read_yet", "status": 0}, self.pending(self.a)["usage_unread"])

    def test_an_api_key_has_no_plan_to_read(self):
        with open(os.path.join(self.dir.name, "example", "claude_3"), "w", encoding="ascii") as handle:
            handle.write("sk-ant-api03-" + "k" * 80 + "\n")
        self.assertEqual(sorted(n for _b, n, _t, _k in self.a.plan_usage_tokens()), [1, 2])

    def test_without_a_reader_the_tick_is_told_nothing(self):
        self.a.plan_usage = None
        data = self.pending(self.a)
        self.assertNotIn("usage", data)
        self.assertNotIn("usage_unread", data)


# The fixture only: test_holds' own tests run there, not again here.
for _name in [n for n in dir(test_holds.Holds) if n.startswith("test") and n not in Reader.__dict__]:
    setattr(Reader, _name, None)


if __name__ == "__main__":
    unittest.main()
