"""The memory sampler beside the model (agentlib/memsampler.py): families
and sizes only, never a process's name or arguments; what a trusted job
takes back from the model's job is checked like any hostile field."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import memsampler  # noqa: E402

# A token-shaped string, built at run time so no token-shaped text is in the repository.
FAKE = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789"

MEMINFO = """MemTotal:        8388608 kB
MemFree:          100000 kB
MemAvailable:    3145728 kB
Buffers:           10000 kB
Cached:          2097152 kB
AnonPages:       2621440 kB
Shmem:             65536 kB
"""


def fake_proc(root, procs, meminfo=MEMINFO):
    with open(os.path.join(root, "meminfo"), "w") as handle:
        handle.write(meminfo)
    for pid, (comm, rss_kib, cmdline) in procs.items():
        os.makedirs(os.path.join(root, str(pid)))
        with open(os.path.join(root, str(pid), "comm"), "w") as handle:
            handle.write(comm + "\n")
        with open(os.path.join(root, str(pid), "status"), "w") as handle:
            handle.write(f"Name:\t{comm}\nVmRSS:\t{rss_kib} kB\n")
        with open(os.path.join(root, str(pid), "cmdline"), "w") as handle:
            handle.write(cmdline)


class Sampling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake_proc(self.tmp.name, {
            10: ("claude", 400 * 1024, "claude -p --token=" + "sk-" + "ant-oat01-SECRET"),
            11: ("node", 1500 * 1024, "node next build"),
            12: ("next-server (v1", 500 * 1024, "next-server"),
            13: ("chrome", 300 * 1024, "chrome --headless"),
            14: (FAKE[:15], 50 * 1024, "evil " + FAKE),
            15: ("postgres", 200 * 1024, "postgres -D /x"),
        })

    def test_one_reading_sums_by_family(self):
        reading = memsampler.sample(self.tmp.name)
        self.assertEqual((reading["used"], reading["cache"], reading["anon"], reading["shmem"]), (5120, 2048, 2560, 64))
        self.assertEqual(reading["by"], {"claude": 400, "node": 2000, "browser": 300, "other": 50, "database": 200})

    def test_never_a_name_an_argument_or_a_token(self):
        sampler = memsampler.Sampler(interval=3600, proc=self.tmp.name)
        sampler.start()
        text = json.dumps(sampler.stop())
        for leak in (FAKE[:6], "sk-ant", "SECRET", "next build", "--headless", "next-server", "-D /x"):
            self.assertNotIn(leak, text)

    def test_the_summary_and_its_line(self):
        clock = iter([0, 0, 75, 150])
        sampler = memsampler.Sampler(interval=3600, proc=self.tmp.name, clock=lambda: next(clock))
        sampler.start()
        summary = sampler.stop()
        self.assertEqual(summary["total"], 8192)
        self.assertEqual(summary["peak"]["used"], 5120)
        self.assertEqual(summary["families"]["node"], 2000)
        self.assertEqual(len(summary["samples"]), 2)
        line = memsampler.line(memsampler.checked(summary))
        self.assertTrue(line.startswith("peak 5.0 GiB of 8.0 GiB at 0m00s (page cache 2.0 GiB, anonymous 2.5 GiB); by process: node 2.0 GiB, claude 0.4 GiB"), line)

    def test_samples_stay_bounded(self):
        sampler = memsampler.Sampler(interval=3600, proc=self.tmp.name, clock=lambda: 0)
        sampler._start = 0
        for _ in range(memsampler.MAX_SAMPLES + 10):
            sampler._take()
        self.assertLessEqual(len(sampler.samples), memsampler.MAX_SAMPLES)

    def test_no_proc_samples_nothing(self):
        sampler = memsampler.Sampler(interval=3600, proc=os.path.join(self.tmp.name, "absent"))
        sampler.start()
        summary = sampler.stop()
        self.assertIsNone(summary["peak"])
        self.assertEqual(memsampler.line(memsampler.checked(summary)), "")


class TheMachine(unittest.TestCase):
    def test_the_writer_is_told_its_memory_and_what_a_kill_looks_like(self):
        with tempfile.TemporaryDirectory() as root:
            fake_proc(root, {})
            total = memsampler.read_meminfo(root)["total"]
            words = memsampler.machine_words(root, cpus=24)
        self.assertIn(f"{total / 1024:.1f} GiB of memory for everything you run at once, and shows 24 CPUs", words)
        self.assertIn("exit 137", words)
        self.assertNotIn("nproc`;", words)

    def test_nothing_when_it_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(memsampler.machine_words(root, cpus=24), "")


class Checked(unittest.TestCase):
    def test_hostile_report_values_are_dropped(self):
        got = memsampler.checked({"interval": 15, "total": 8192, "peak": {"t": 10, "used": 4096, "cache": 1024, "anon": 2048,
                                                                          "by": {"node": 1000, FAKE[:10]: 5, "claude": -1, "other": True}},
                                  "families": {"node": 1000, "@everyone": 3}, "samples": [[0, 1, 2, 3], ["x", 1, 2, 3], [1, 2]] + [[0, 1, 1, 1]] * 500})
        self.assertEqual(got["peak"]["by"], {"node": 1000})
        self.assertEqual(got["families"], {"node": 1000})
        self.assertEqual(len(got["samples"]), memsampler.MAX_SAMPLES - 2)   # the two bad ones of the first 240 are dropped
        for bad in (None, "x", [], {"peak": "x"}, {"peak": {"used": "4096"}}):
            with self.subTest(bad=bad):
                checked = memsampler.checked(bad)
                self.assertEqual(memsampler.line(checked), "")

    def test_families_are_a_fixed_list(self):
        self.assertEqual(memsampler.family("next-server (v1"), "node")
        self.assertEqual(memsampler.family("headless_shell"), "browser")
        self.assertEqual(memsampler.family("anything-else"), "other")
        self.assertEqual(memsampler.family("go"), "go")
        self.assertEqual(memsampler.family("gopher"), "other")


if __name__ == "__main__":
    unittest.main()
