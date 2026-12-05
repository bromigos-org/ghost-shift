"""A virtual X display (Xvfb) for desktop apps, so they can run, be
screenshotted and recorded with no real screen.

The kit never records a display it did not start unless asked for one by
name, and refuses the display this process inherited (DISPLAY): on a
person's own machine that is their desktop.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

from . import MediaError

SOCKETS = "/tmp/.X11-unix"


def _free_number(start: int = 90) -> int:
    for number in range(start, start + 100):
        if not os.path.exists(f"{SOCKETS}/X{number}") and not os.path.exists(f"/tmp/.X{number}-lock"):
            return number
    raise MediaError("no free X display number")


class VirtualDisplay:
    """`with VirtualDisplay((1280, 720)) as name:` starts Xvfb, yields ":N"."""

    def __init__(self, size: tuple[int, int] = (1280, 720), depth: int = 24):
        self.size, self.depth = size, depth
        self.process: subprocess.Popen | None = None
        self.name = ""

    def __enter__(self) -> str:
        binary = shutil.which("Xvfb")
        if binary is None:
            raise MediaError("Xvfb is not installed in this shell (shell/ensure-media.sh installs it)")
        number = _free_number()
        self.name = f":{number}"
        width, height = self.size
        self.process = subprocess.Popen([binary, self.name, "-screen", "0", f"{width}x{height}x{self.depth}", "-nolisten", "tcp", "-noreset"],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 15
        while not os.path.exists(f"{SOCKETS}/X{number}"):
            if self.process.poll() is not None:
                raise MediaError(f"Xvfb exited at start ({self.process.returncode})")
            if time.monotonic() > deadline:
                self.__exit__()
                raise MediaError("Xvfb did not start within 15 s")
            time.sleep(0.05)
        return self.name

    def __exit__(self, *_exc) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None


def check_named(display: str) -> str:
    """A display named by the caller: never the inherited one."""
    if not display.startswith(":") or not display[1:].split(".")[0].isdigit():
        raise MediaError(f"{display!r} is not an X display name like :99")
    inherited = os.environ.get("DISPLAY", "")
    if inherited and inherited.split(".")[0] == display.split(".")[0] and os.environ.get("SHELL_MEDIA_ALLOW_HOST_DISPLAY") != "1":
        raise MediaError(f"{display} is the display this shell inherited (a person's desktop, on a workstation); "
                         "the kit records only virtual displays. Leave --display empty to get one.")
    return display
