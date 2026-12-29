"""The terminal's call decision status while the decision-log API is absent."""

import contextlib
import io
import unittest
from unittest import mock

from test_status import built, status


class CallDecisionStatus(unittest.TestCase):
    def test_reports_unavailable_without_the_decision_log_api(self):
        document = built()
        output = io.StringIO()
        # Substitute the tick's feed artifact read, using a real feed builder.
        with mock.patch.object(status, "read_feed", return_value=document), contextlib.redirect_stdout(output):
            result = status.main(["--repo", "acme/control"])

        self.assertEqual(result, 0)
        self.assertIn("Call decision status: unavailable", output.getvalue().splitlines())
