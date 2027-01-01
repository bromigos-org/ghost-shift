"""Desktop.restart_chrome's wait for an old Chrome to leave the profile is a
count of polls, not a spin on the clock (ticket 5913, control#6312).

Until 2026-12-25 it was `while pids(profile) and time.time() < deadline:
time.sleep(0.2)`. With time.sleep mocked (test_desk_service's
ChromeRestart does), that loop ran for the whole five seconds without
sleeping and the mock kept every call: 1,492,596 calls and 1,387 MiB of
RSS on an aarch64 machine, which got test_desk_service's worker killed
(exit 137) under the lab arm64 runner's 2,560 MiB cap."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import tracemalloc
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402


class ChromeWait(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.profile = os.path.join(self.home, "profile")
        os.makedirs(self.profile)
        self.desktop = deskd.Desktop(self.home, 10, 10)
        self.desktop.chrome_url = "http://127.0.0.1:8770/"

    def restart(self, pids):
        started = []
        with mock.patch.dict(os.environ, {"DESK_PROFILE": self.profile}), \
                mock.patch.object(deskd.Desktop, "start_chrome", lambda d, url: started.append(url)), \
                mock.patch.object(deskd.time, "sleep") as sleep:
            try:
                self.desktop.restart_chrome(pids=pids)
                error = None
            except RuntimeError as caught:
                error = caught
        return started, sleep, error

    def test_a_chrome_that_stays_is_polled_a_bounded_number_of_times(self):
        asked = []
        started, sleep, error = self.restart(lambda p: asked.append(p) or [4242])
        self.assertIn("its lock is left alone", str(error))
        self.assertEqual(started, [], "no new Chrome on a profile another still holds")
        # At most five seconds of waits 0.2 s apart, however fast time.sleep returns.
        self.assertGreater(sleep.call_count, 0, "it does wait for the old Chrome")
        self.assertLessEqual(sleep.call_count, 25)
        self.assertTrue(all(c == mock.call(0.2) for c in sleep.call_args_list))
        self.assertEqual(set(asked), {self.profile})

    def test_the_restart_stays_small_under_a_mocked_sleep(self):
        # What got the arm64 worker killed (exit 137): the memory this one restart took.
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        _started, _sleep, error = self.restart(lambda p: [4242])
        peak_mib = tracemalloc.get_traced_memory()[1] / 2**20
        self.assertIn("its lock is left alone", str(error))
        self.assertLess(peak_mib, 20, f"the restart took {peak_mib:.0f} MiB")

    def test_a_chrome_that_leaves_is_waited_for_no_longer(self):
        left = iter([[4242], [4242], []])
        started, sleep, error = self.restart(lambda p: next(left, []))
        self.assertIsNone(error)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(started, ["http://127.0.0.1:8770/"])

    def test_no_chrome_on_the_profile_starts_at_once(self):
        started, sleep, error = self.restart(lambda p: [])
        self.assertIsNone(error)
        self.assertEqual(sleep.call_count, 0)
        self.assertEqual(started, ["http://127.0.0.1:8770/"])


if __name__ == "__main__":
    unittest.main()
