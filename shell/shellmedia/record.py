"""Screenshots and recordings, of a web page or of a desktop app.

Web pages: headless Chromium driven by Playwright, its own video of the
page. Without a script the page is toured: it loads, holds, scrolls slowly
to the end and holds again. With a script (a Python file with
`def run(page, seconds)`), the script drives the page; it is the ghost's
own code, run in its own shell.

Desktop apps: a virtual display (Xvfb), the app started on it, and ffmpeg
recording that display. Never a person's screen (display.py).

Every take is written as an H.264 MP4 at the size asked for, starting when
the page has loaded (the blank first moments are cut).
"""

from __future__ import annotations

import importlib.util
import os
import shlex
import subprocess
import tempfile
import time

from . import MediaError, ffmpeg
from .display import VirtualDisplay, check_named

DEFAULT_SIZE = (1280, 720)
LOAD_TIMEOUT_MS = 45000


def parse_size(text: str) -> tuple[int, int]:
    try:
        width, height = (int(v) for v in text.lower().split("x"))
    except ValueError:
        raise MediaError(f"{text!r} is not a size like 1280x720") from None
    if not (64 <= width <= 3840 and 64 <= height <= 3840) or width % 2 or height % 2:
        raise MediaError(f"{text}: width and height must be even, from 64 to 3840")
    return width, height


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise MediaError("Playwright is not installed in this shell (shell/ensure-media.sh installs it)") from None
    return sync_playwright


def _launch(p):
    try:
        return p.chromium.launch(headless=True, args=["--disable-gpu", "--hide-scrollbars", "--force-color-profile=srgb"])
    except Exception as error:  # noqa: BLE001 - Playwright raises its own Error types
        raise MediaError(f"headless Chromium did not start: {str(error).splitlines()[0][:300]}") from None


def _load_script(path: str):
    spec = importlib.util.spec_from_file_location("media_take_script", path)
    if spec is None or spec.loader is None:
        raise MediaError(f"{path} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    run = getattr(module, "run", None)
    if not callable(run):
        raise MediaError(f"{path} has no `def run(page, seconds)`")
    return run


# A function, as text with nothing before it: Playwright calls a string only
# when it starts like a function. Instant scrolls, so a page's own smooth
# scrolling does not fight the steps.
TOUR_JS = """async ([seconds]) => {
  const ease = t => t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
  const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
  const hold = seconds * 0.18, move = Math.max(0.5, seconds - 2 * hold);
  await new Promise(r => setTimeout(r, hold * 1000));
  const t0 = performance.now();
  await new Promise(resolve => {
    const step = () => {
      const t = Math.min(1, (performance.now() - t0) / (move * 1000));
      window.scrollTo({top: max * ease(t), behavior: "instant"});
      if (t < 1) requestAnimationFrame(step); else resolve();
    };
    requestAnimationFrame(step);
  });
  await new Promise(r => setTimeout(r, hold * 1000));
}
"""


def shot_url(url: str, out: str, size=DEFAULT_SIZE, full_page: bool = False, wait: float = 1.0) -> str:
    with _playwright()() as p:
        browser = _launch(p)
        try:
            page = browser.new_page(viewport={"width": size[0], "height": size[1]})
            page.goto(url, wait_until="load", timeout=LOAD_TIMEOUT_MS)
            page.wait_for_timeout(int(wait * 1000))
            page.screenshot(path=out, full_page=full_page)
        except MediaError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MediaError(f"screenshot of {url} failed: {str(error).splitlines()[0][:300]}") from None
        finally:
            browser.close()
    return out


def record_url(url: str, out: str, seconds: float, size=DEFAULT_SIZE, script: str | None = None) -> dict:
    """A take of a web page, `seconds` long from the moment it loaded."""
    if seconds <= 0 or seconds > 900:
        raise MediaError("a take is from 1 second to 15 minutes")
    run = _load_script(script) if script else None
    with tempfile.TemporaryDirectory(prefix="media-take-") as tmp, _playwright()() as p:
        browser = _launch(p)
        try:
            context = browser.new_context(viewport={"width": size[0], "height": size[1]}, record_video_dir=tmp,
                                          record_video_size={"width": size[0], "height": size[1]}, device_scale_factor=1)
            started = time.monotonic()
            page = context.new_page()
            page.goto(url, wait_until="load", timeout=LOAD_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:  # noqa: BLE001 - a page that keeps polling still records
                pass
            loaded = time.monotonic() - started
            began = time.monotonic()
            if run is not None:
                run(page, seconds)
            else:
                page.evaluate(TOUR_JS, [seconds])
            left = seconds - (time.monotonic() - began)
            if left > 0:
                page.wait_for_timeout(int(left * 1000) + 200)
            video = page.video
            page.close()
            raw = os.path.join(tmp, "take.webm")
            video.save_as(raw)
            context.close()
        except MediaError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MediaError(f"recording {url} failed: {str(error).splitlines()[0][:300]}") from None
        finally:
            browser.close()
        ffmpeg.run(["-ss", f"{loaded:.3f}", "-i", raw, "-t", f"{seconds:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-r", "30", "-vf", f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1", out])
    return {"source": url, "kind": "web", "seconds": round(ffmpeg.duration(out), 3), "size": list(size), "trimmed_load": round(loaded, 3)}


def _start_app(command: str | None, display: str) -> subprocess.Popen | None:
    if not command:
        return None
    env = dict(os.environ, DISPLAY=display)
    env.pop("WAYLAND_DISPLAY", None)
    return subprocess.Popen(shlex.split(command), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _stop_app(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()


def _grab_args(display: str, size) -> list[str]:
    if not ffmpeg.has_input_format("x11grab"):
        raise MediaError("this ffmpeg cannot record an X display (no x11grab)")
    return ["-f", "x11grab", "-video_size", f"{size[0]}x{size[1]}", "-draw_mouse", "0"]


def shot_display(out: str, display: str | None = None, size=DEFAULT_SIZE, command: str | None = None, warmup: float = 3.0) -> str:
    def take(name: str):
        app = _start_app(command, name)
        try:
            time.sleep(warmup if command else 0.2)
            ffmpeg.run([*_grab_args(name, size), "-i", f"{name}+0,0", "-frames:v", "1", out])
        finally:
            _stop_app(app)

    if display:
        take(check_named(display))
    else:
        with VirtualDisplay(size) as name:
            take(name)
    return out


def record_display(out: str, seconds: float, display: str | None = None, size=DEFAULT_SIZE, command: str | None = None,
                   warmup: float = 3.0, fps: int = 30) -> dict:
    """A take of a display: a fresh virtual one (with `command` started on it)
    unless one is named."""
    if seconds <= 0 or seconds > 900:
        raise MediaError("a take is from 1 second to 15 minutes")

    def take(name: str):
        app = _start_app(command, name)
        try:
            time.sleep(warmup if command else 0.2)
            ffmpeg.run([*_grab_args(name, size), "-framerate", str(fps), "-i", f"{name}+0,0", "-t", f"{seconds:.3f}",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", out], timeout=int(seconds) + 120)
        finally:
            _stop_app(app)

    if display:
        take(check_named(display))
    else:
        with VirtualDisplay(size) as name:
            take(name)
    return {"source": command or display or "virtual display", "kind": "display", "seconds": round(ffmpeg.duration(out), 3), "size": list(size)}
