"""The broker gives the memory of a large answer back (broker/Dockerfile,
`MALLOC_MMAP_THRESHOLD_`), and says what it holds (`memory` lines).

2026-12-24: Bromigos's broker grew from 0.5 to 1.3 GiB in three hours, with
40 MiB in use. glibc raises the size from which a block is mapped by itself
(and so given back when freed) to the largest one it saw freed; after a job's
log was masked (25 MiB of work memory) every thread's heap kept its largest.

Run: python3 -m unittest discover -s broker/tests -p test_memory_kept.py -v
"""

import os
import platform
import re
import subprocess
import sys
import threading
import unittest

BROKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BROKER)

import broker  # noqa: E402

# 12 threads, each with a heap of its own: one large block freed, then 8 MiB in each, used and freed, the threads still there.
CHILD = """
import sys, threading
sys.path.insert(0, sys.argv[1])
import broker
before, ready, go = broker.memory_now()["rss"], threading.Barrier(13), threading.Event()
bytearray(b"x") * (25 << 20)
def work():
    small = bytearray(1000)
    ready.wait(60)
    for _ in range(3):
        bytearray(b"x") * (8 << 20)
    ready.wait(60)
    go.wait(60)
threads = [threading.Thread(target=work) for _ in range(12)]
[t.start() for t in threads]
ready.wait(60); ready.wait(60)
print(broker.memory_now()["rss"] - before)
go.set()
"""


def image_settings() -> dict:
    """What the image's ENV lines set for the C library's memory."""
    with open(os.path.join(BROKER, "Dockerfile"), encoding="utf-8") as handle:
        text = re.sub(r"(?m)^\s*#.*\n", "", handle.read())
    return dict(re.findall(r"\b(MALLOC_[A-Z_]+)=(\S+)", text))


class MemoryKept(unittest.TestCase):
    @unittest.skipUnless(platform.libc_ver()[0] == "glibc", "glibc's own setting")
    def test_the_images_settings_give_a_large_answers_memory_back(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("MALLOC_") and k != "GLIBC_TUNABLES"}
        done = subprocess.run([sys.executable, "-c", CHILD, BROKER], env={**env, **image_settings()}, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertLess(int(done.stdout), 30, "MiB kept after 12 threads used and freed 8 MiB each")

    def test_a_memory_line_has_numbers_alone(self):
        said, stop = [], threading.Event()

        def log(**fields):
            said.append(fields)
            if len(said) == 2:
                stop.set()
        broker.say_memory(log, stop, every=0.01)
        self.assertEqual([line["event"] for line in said], ["memory", "memory"])
        self.assertTrue({"objects", "threads"} <= set(said[0]))
        self.assertTrue(all(type(v) is int and v >= 0 for k, v in said[0].items() if k not in ("event", "time")), said[0])
        if platform.libc_ver()[0] == "glibc":
            self.assertTrue({"rss", "heap_used", "heap_free", "mapped"} <= set(said[0]))


if __name__ == "__main__":
    unittest.main()
