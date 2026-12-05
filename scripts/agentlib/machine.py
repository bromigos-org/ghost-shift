"""The job's own machine architecture, as npm's platform packages name it.

A model job downloads its CLI for the machine it runs on (agentlib/pins.py):
`x64` on x86_64, `arm64` on aarch64. Any other machine stops here, before
anything is downloaded, with a message that says what to do.

Standard library only.
"""

from __future__ import annotations

import platform

__all__ = ["ARCH_OF", "UnsupportedMachine", "npm_arch"]

# platform.machine() -> npm's platform package suffix.
ARCH_OF = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}


class UnsupportedMachine(RuntimeError):
    pass


def npm_arch(machine: str | None = None, pinned=None) -> str:
    """`x64` or `arm64` for this machine (or `machine`), or stop. With
    `pinned` (a pin's {arch: sha512}), the architecture must have a pin."""
    raw = platform.machine() if machine is None else machine
    arch = ARCH_OF.get((raw or "").lower())
    if arch is None:
        raise UnsupportedMachine(f"this machine is `{raw or 'unknown'}`: the model's CLI is pinned for "
                                 f"{', '.join(sorted(set(ARCH_OF.values())))} only (agentlib/pins.py). "
                                 "Run the job on an amd64 or arm64 machine.")
    if pinned is not None and arch not in pinned:
        raise UnsupportedMachine(f"this machine is `{raw}` ({arch}), and agentlib/pins.py has no checksum for that "
                                 "build of the CLI. Add one, or run the job on another machine.")
    return arch
