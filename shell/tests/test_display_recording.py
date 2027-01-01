"""A ghost's shell records its virtual display with plain ffmpeg.

The shell's media tools come from shell/ensure-media.sh: a ghost's run with a
media grant installs them (scripts/work.py `media_kit`), and the shell image
(shell/Dockerfile) is built with the same script. This test drives those tools
directly, with no part of the kit in between: it starts Xvfb, puts a clock on
it, records 2 seconds with ffmpeg's x11grab into an H.264 MP4, and checks the
file with ffprobe and a full decode: the codec, the size, the length, the frame
count, no decode errors, and frames that change (a live display, not one frozen
picture).

Needs ffmpeg, ffprobe, Xvfb and xclock (the shell image has them). Without them
each test is skipped, unless SHELL_MEDIA_E2E_REQUIRED=1 (CI, inside the image:
.github/workflows/shell.yml), where a missing tool is a failure.

    python3 -m unittest discover -s shell/tests -p test_display_recording.py -v
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"
SIZE = (640, 480)
FPS = 15
SECONDS = 2.0


def _skip_or_fail(test: unittest.TestCase, *tools: str) -> None:
    missing = next((tool for tool in tools if shutil.which(tool) is None), "")
    if missing:
        if REQUIRED:
            test.fail(f"{missing} is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
        test.skipTest(f"{missing} is not installed here")


def _listing(kind: str) -> list[str]:
    done = subprocess.run(["ffmpeg", "-hide_banner", f"-{kind}"], capture_output=True, text=True, timeout=30, check=True)
    return [line.split()[1] for line in done.stdout.splitlines() if line.startswith(" ") and len(line.split()) > 1]


class FfmpegHasWhatRecordingNeeds(unittest.TestCase):
    def setUp(self):
        _skip_or_fail(self, "ffmpeg")

    def test_the_encoders_for_video_and_sound(self):
        encoders = _listing("encoders")
        for name in ("libx264", "aac"):
            self.assertIn(name, encoders, f"ffmpeg has no {name} encoder")

    def test_it_can_read_an_x_display(self):
        self.assertIn("x11grab", _listing("devices"), "ffmpeg cannot record an X display (no x11grab)")


class RecordTheVirtualDisplay(unittest.TestCase):
    def setUp(self):
        _skip_or_fail(self, "ffmpeg", "ffprobe", "Xvfb", "xclock")
        self.tmp = tempfile.mkdtemp(prefix="display-recording-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.display = self._start_xvfb()
        clock = subprocess.Popen(["xclock", "-digital", "-update", "1", "-geometry", f"{SIZE[0]}x{SIZE[1]}+0+0"],
                                 env=self._env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._stop, clock)
        time.sleep(1.0)
        self.assertIsNone(clock.poll(), "xclock exited on the virtual display")

    def _env(self) -> dict:
        # Only the display this test started, never one this shell inherited.
        return {**os.environ, "DISPLAY": self.display}

    def _start_xvfb(self) -> str:
        read, write = os.pipe()
        server = subprocess.Popen(["Xvfb", "-displayfd", str(write), "-screen", "0", f"{SIZE[0]}x{SIZE[1]}x24", "-nolisten", "tcp"],
                                  pass_fds=(write,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        os.close(write)
        self.addCleanup(self._stop, server)
        with os.fdopen(read) as answer:
            number = answer.readline().strip()
        self.assertTrue(number.isdigit(), f"Xvfb did not say which display it started (exit {server.poll()})")
        return f":{number}"

    @staticmethod
    def _stop(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)

    def _probe(self, path: str) -> dict:
        done = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                               "-show_entries", "stream=codec_name,width,height,nb_read_frames,pix_fmt:format=format_name,duration",
                               "-of", "json", path], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, f"ffprobe could not read the recording: {done.stderr.strip()}")
        return json.loads(done.stdout)

    def test_a_short_recording_is_a_valid_video(self):
        out = os.path.join(self.tmp, "display.mp4")
        record = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                                 "-f", "x11grab", "-framerate", str(FPS), "-video_size", f"{SIZE[0]}x{SIZE[1]}", "-draw_mouse", "0",
                                 "-i", self.display, "-t", str(SECONDS),
                                 "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out],
                                env=self._env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(record.returncode, 0, f"ffmpeg could not record {self.display}: {record.stderr.strip()}")
        self.assertGreater(os.path.getsize(out), 0)

        info = self._probe(out)
        stream = info["streams"][0]
        self.assertIn("mp4", info["format"]["format_name"])
        self.assertEqual(stream["codec_name"], "h264")
        self.assertEqual((stream["width"], stream["height"]), SIZE)
        self.assertEqual(stream["pix_fmt"], "yuv420p")
        self.assertAlmostEqual(float(info["format"]["duration"]), SECONDS, delta=0.5)
        self.assertGreaterEqual(int(stream["nb_read_frames"]), int(FPS * SECONDS * 0.8))

        # Every frame decodes, with nothing on ffmpeg's error log; one checksum
        # per frame shows the picture changed while it was recorded.
        decode = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-i", out, "-map", "0:v:0", "-f", "framemd5", "-"],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(decode.returncode, 0, decode.stderr)
        self.assertEqual(decode.stderr.strip(), "", f"the recording does not decode cleanly: {decode.stderr.strip()}")
        sums = {line.split(",")[-1].strip() for line in decode.stdout.splitlines() if line and not line.startswith("#")}
        self.assertGreater(len(sums), 1, "every frame of the recording is the same: the display was not live")


if __name__ == "__main__":
    unittest.main()
