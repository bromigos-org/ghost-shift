"""The cost helper's return annotation matches what it returns
(agentlib/draftjudge.py `_route`; ticket 2234, control#2746).

    python3 -m unittest test_draftjudge_types -v      (from tests/)
"""
import typing
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import draftjudge as dj

RATES = {"cheap": {"input": 0.25, "output": 0.0}}


class RouteAnnotation(unittest.TestCase):
    def test_annotation_is_the_report_and_an_optional_cost(self):
        self.assertEqual(typing.get_type_hints(dj._route)["return"],
                         tuple[dict, typing.Optional[float]])

    def test_returns_the_report_and_the_unrounded_cost(self):
        priced = [{"ticket": "a", "role": "draft", "model": "cheap",
                   "input_tokens": 1, "output_tokens": 0, "merged": True}]
        report, exact = dj._route(priced, RATES)
        self.assertIsInstance(report, dict)
        # 0.25 USD per million for one token: the report rounds it to 0.0, the pair keeps it.
        self.assertEqual(report["per_merged_usd"], 0.0)
        self.assertEqual(exact, 0.25 / 1_000_000)
        report, exact = dj._route([], RATES)
        self.assertIsInstance(report, dict)
        self.assertIsNone(exact)


if __name__ == "__main__":
    unittest.main()
