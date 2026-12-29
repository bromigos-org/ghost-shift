"""The configuration as the lab's chart writes it, read by the store's own
parser. On 2026-12-17 the store and the connections receiver did not start:
`history` was parsed, but not among the keys parse_config lets through, and
every test had set the bucket on a ready-made Config instead."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402

# helm/session-store's config.json with `history` and `ownGateway` on; only names, accounts and hosts are stand-ins.
with open(os.path.join(HERE, "fixtures", "lab_config.json"), encoding="utf-8") as handle:
    RENDERED = handle.read()


class Read(dict):
    """A configuration that notes which of its keys the parser asks for."""

    def __init__(self, data):
        super().__init__(data)
        self.asked = set()

    def __contains__(self, key):
        self.asked.add(key)
        return super().__contains__(key)

    def __getitem__(self, key):
        self.asked.add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        self.asked.add(key)
        return super().get(key, default)


class LabConfig(unittest.TestCase):
    def test_the_charts_configuration_parses_with_everything_on(self):
        data = json.loads(RENDERED)
        config = S.parse_config(RENDERED)
        self.assertEqual((config.history.bucket, config.history.endpoint), (data["history"]["bucket"], data["history"]["endpoint"]))
        self.assertEqual((config.history_session_bytes, config.history_account_bytes), (1024 ** 3, 10 * 1024 ** 3))
        self.assertEqual((config.own_gateway.url, sorted(config.own_gateway.subs)), (data["own_gateway"]["url"], data["own_gateway"]["subs"]))

    def test_every_key_the_parser_reads_is_one_it_lets_through(self):
        read = Read(json.loads(RENDERED))
        with mock.patch.object(S, "json_object", lambda _raw: read):
            S.parse_config("{}")
        self.assertLessEqual({"tenants", "history", "media", "own_gateway", "parse_model", "leeway_seconds"}, read.asked, "the reads are seen")
        for key in sorted(read.asked):
            with self.subTest(key=key):
                try:
                    S.parse_config(json.dumps({**json.loads(RENDERED), key: None}))
                except S.ConfigError as error:
                    self.assertNotIn("unknown key", str(error))


if __name__ == "__main__":
    unittest.main()
