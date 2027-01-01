"""Where a run's memory goes: a sampler beside the model, every 15 seconds.

The lab sees each work sandbox as one VM and cannot tell the model's CLI
from the build, the tests or a browser inside it (the lab's
SANDBOX-FACTS.md, section 4). This samples, from inside the job's own
machine and with nothing but /proc:

  * /proc/meminfo: in use (MemTotal - MemAvailable), page cache (Cached),
    anonymous memory (AnonPages), shared memory (Shmem);
  * every process's resident memory (VmRSS), summed by **family**: a word
    from a fixed list (`FAMILIES`) matched against the process's short name
    (/proc/<pid>/comm). Never a command line, never an argument, never the
    short name itself: a process may set its own name, and an argument can
    carry a token. A name that matches no family counts as `other`.

The summary goes into the model's job report (`report["memory"]`), the
trusted jobs take it back through `checked` (numbers in range, families
from the list, nothing else), and the run record says it in one line
(`line`). Standard library only; a machine without /proc samples nothing.
"""

from __future__ import annotations

import os
import re
import threading
import time

__all__ = ["FAMILIES", "INTERVAL", "Sampler", "checked", "family", "line", "machine_words", "read_meminfo", "sample"]

INTERVAL = 15
MAX_SAMPLES = 240            # one hour at 15 s; a longer run keeps every other sample
MAX_MIB = 4 * 1024 * 1024    # 4 TiB: anything above is not a reading

# Families, in match order: (family, pattern on the short name).
FAMILIES = (
    ("claude", r"^claude$"),
    ("codex", r"^codex"),
    ("browser", r"^(chrom|headless_shell|firefox|playwright|msedge)"),
    ("node", r"^(node|npm|npx|pnpm|yarn|bun|deno|next-|tsc|esbuild|vite|webpack|jest|vitest|turbo)"),
    ("python", r"^(python|pip|pytest|uv)"),
    ("go", r"^(go|gopls|compile|link|asm|vet)$"),
    ("rust", r"^(cargo|rustc|rustup|clippy-driver|rust-analyzer|cc1|ld|ld\.lld|mold)"),
    ("java", r"^(java|gradle|mvn|kotlin)"),
    ("database", r"^(postgres|mysqld|mariadbd|redis-server|mongod)"),
    ("containers", r"^(dockerd|containerd|podman|buildkitd)"),
    ("git", r"^git"),
    ("media", r"^(ffmpeg|Xvfb|ffprobe)"),
    ("runner", r"^(Runner\.|bash|sh|sudo|tini)"),
)
_FAMILY_RE = [(name, re.compile(pattern)) for name, pattern in FAMILIES]
_NAMES = {name for name, _ in FAMILIES} | {"other"}
_MEM_KEYS = {"MemTotal": "total", "MemAvailable": "available", "Cached": "cache", "AnonPages": "anon", "Shmem": "shmem"}


def family(comm: str) -> str:
    comm = (comm or "").strip()
    for name, pattern in _FAMILY_RE:
        if pattern.search(comm):
            return name
    return "other"


def read_meminfo(proc: str = "/proc") -> dict:
    """MiB of total, available, cache, anon and shmem; {} when unreadable."""
    out = {}
    try:
        with open(os.path.join(proc, "meminfo"), encoding="ascii", errors="replace") as handle:
            for text in handle:
                key, _, rest = text.partition(":")
                if key in _MEM_KEYS:
                    parts = rest.split()
                    if parts and parts[0].isdigit():
                        out[_MEM_KEYS[key]] = int(parts[0]) // 1024
    except OSError:
        return {}
    return out


def sample(proc: str = "/proc") -> dict:
    """One reading: {"used", "cache", "anon", "shmem", "by": {family: MiB}}."""
    mem = read_meminfo(proc)
    by: dict = {}
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "comm"), encoding="utf-8", errors="replace") as handle:
                comm = handle.read(64)
            rss = 0
            with open(os.path.join(proc, pid, "status"), encoding="ascii", errors="replace") as handle:
                for text in handle:
                    if text.startswith("VmRSS:"):
                        parts = text.split()
                        rss = int(parts[1]) // 1024 if len(parts) > 1 and parts[1].isdigit() else 0
                        break
        except (OSError, ValueError):
            continue
        if rss:
            name = family(comm)
            by[name] = by.get(name, 0) + rss
    used = mem["total"] - mem["available"] if "total" in mem and "available" in mem else None
    return {"used": used, "cache": mem.get("cache"), "anon": mem.get("anon"), "shmem": mem.get("shmem"), "by": by}


def read_oom_kills(proc: str = "/proc") -> int | None:
    """The kernel's count of processes its out-of-memory killer ended since
    boot (/proc/vmstat `oom_kill`, Linux 4.13 and later), or None. Inside a
    sandbox's VM the boot is the sandbox's: a rise during a run is a kill in it."""
    try:
        with open(os.path.join(proc, "vmstat"), encoding="ascii", errors="replace") as handle:
            for row in handle:
                name, _, value = row.partition(" ")
                if name == "oom_kill" and value.strip().isdigit():
                    return int(value.strip())
    except OSError:
        return None
    return None


class Sampler:
    """Samples every `interval` seconds in a daemon thread until `stop()`."""

    def __init__(self, interval: float = INTERVAL, proc: str = "/proc", clock=time.monotonic):
        self.interval, self.proc, self.clock = interval, proc, clock
        self.samples: list = []
        self._stop = threading.Event()
        self._thread = None
        self._start = None
        self.total = read_meminfo(proc).get("total")
        # The out-of-memory killer's count when the run began: a build or a
        # browser the model started can be killed while the CLI goes on.
        self.oom_start = read_oom_kills(proc)

    def _take(self):
        reading = sample(self.proc)
        reading["t"] = int(self.clock() - self._start)
        self.samples.append(reading)
        if len(self.samples) > MAX_SAMPLES:
            self.samples = self.samples[::2]

    def _loop(self):
        while not self._stop.wait(self.interval):
            self._take()

    def start(self) -> "Sampler":
        self._start = self.clock()
        self._take()
        self._thread = threading.Thread(target=self._loop, name="memsampler", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> dict:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 5)
        if self._start is not None:
            self._take()
        return self.summary()

    def summary(self) -> dict:
        """The report's `memory`: the peak and its moment, each family's own
        peak, and the samples (seconds from the start; MiB)."""
        used = [s for s in self.samples if s.get("used") is not None]
        peak = max(used, key=lambda s: s["used"]) if used else None
        families: dict = {}
        for s in self.samples:
            for name, mib in s["by"].items():
                families[name] = max(families.get(name, 0), mib)
        return {
            "interval": int(self.interval),
            "total": self.total,
            "oom_kills": max(0, (read_oom_kills(self.proc) or 0) - self.oom_start) if self.oom_start is not None else None,
            "peak": {"t": peak["t"], "used": peak["used"], "cache": peak.get("cache"), "anon": peak.get("anon"), "by": peak["by"]} if peak else None,
            "families": families,
            "samples": [[s["t"], s.get("used"), s.get("cache"), s.get("anon")] for s in self.samples],
        }


def _mib(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_MIB else None


def _by(value) -> dict:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in ((k, _mib(v)) for k, v in value.items() if k in _NAMES) if v is not None}


def checked(value) -> dict | None:
    """The report's `memory` as a trusted job may use it, or None: numbers in
    range, families from the fixed list, at most MAX_SAMPLES samples. The
    model's job wrote it, so it is read as hostile."""
    if not isinstance(value, dict):
        return None
    peak = value.get("peak") if isinstance(value.get("peak"), dict) else None
    samples = []
    for s in (value.get("samples") or [])[:MAX_SAMPLES] if isinstance(value.get("samples"), list) else []:
        if isinstance(s, list) and len(s) == 4 and _mib(s[0]) is not None:
            samples.append([s[0], _mib(s[1]), _mib(s[2]), _mib(s[3])])
    return {
        "interval": value.get("interval") if value.get("interval") in (5, 10, 15, 30, 60) else INTERVAL,
        "total": _mib(value.get("total")),
        "oom_kills": value.get("oom_kills") if isinstance(value.get("oom_kills"), int) and not isinstance(value.get("oom_kills"), bool)
        and 0 <= value.get("oom_kills") < 10000 else None,
        "peak": {"t": _mib(peak.get("t")), "used": _mib(peak.get("used")), "cache": _mib(peak.get("cache")), "anon": _mib(peak.get("anon")),
                 "by": _by(peak.get("by"))} if peak and _mib(peak.get("used")) is not None else None,
        "families": _by(value.get("families")),
        "samples": samples,
    }


def _gib(mib) -> str:
    return f"{mib / 1024:.1f} GiB"


def line(memory: dict | None) -> str:
    """One sentence for the run record, or '' with nothing to say."""
    if not memory or not memory.get("peak"):
        return ""
    peak = memory["peak"]
    parts = sorted(((name, mib) for name, mib in (peak.get("by") or {}).items() if mib >= 64), key=lambda kv: -kv[1])[:4]
    of = f" of {_gib(memory['total'])}" if memory.get("total") else ""
    when = f"{peak['t'] // 60}m{peak['t'] % 60:02d}s" if peak.get("t") is not None else "?"
    text = f"peak {_gib(peak['used'])}{of} at {when}"
    if peak.get("cache") is not None:
        text += f" (page cache {_gib(peak['cache'])}"
        text += f", anonymous {_gib(peak['anon'])})" if peak.get("anon") is not None else ")"
    if parts:
        text += "; by process: " + ", ".join(f"{name} {_gib(mib)}" for name, mib in parts)
    if memory.get("oom_kills"):
        text += f"; the sandbox's out-of-memory killer ended {memory['oom_kills']} process(es) during the run"
    return text


def machine_words(proc: str = "/proc", cpus: int | None = None) -> str:
    """What the writer is told of its machine's size, or '' when it can't be read. The machine shows the host's CPUs, so
    tools that start one job a CPU fill its memory, and the kernel ends one of its processes: 12 runs in the week to
    2026-12-24 (up to 29 processes in one), and all a writer saw was `Killed` or exit 137, or a red test."""
    total = read_meminfo(proc).get("total")
    cpus = cpus or os.cpu_count()
    if not total or not cpus:
        return ""
    return (f"\n\nYour machine has {_gib(total)} of memory for everything you run at once, and shows {cpus} CPUs: the memory is what runs out. "
            "Many tools start one job a CPU by themselves (cargo, some test runners): give a build or a test run a few jobs, never `nproc`, and "
            "run heavy commands one after another. A command that ends with `Killed`, signal 9 or exit 137 most likely ran out of memory: run it again with fewer jobs, "
            "and don't read it as a fault of your change.\n")
