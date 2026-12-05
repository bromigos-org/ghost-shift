"""ffmpeg and ffprobe, as subprocesses. Every call is quiet, overwrites its
output, and raises MediaError with the end of ffmpeg's own message."""

from __future__ import annotations

import functools
import json
import shutil
import subprocess

from . import MediaError

TIMEOUT_SECONDS = 1800


def _binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise MediaError(f"{name} is not installed in this shell (shell/ensure-media.sh installs it)")
    return path


def run(args: list[str], timeout: int = TIMEOUT_SECONDS) -> None:
    """ffmpeg with these arguments (inputs, filters, output)."""
    command = [_binary("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *map(str, args)]
    try:
        done = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MediaError(f"ffmpeg took longer than {timeout} s") from None
    if done.returncode != 0:
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-6:]
        raise MediaError("ffmpeg failed: " + " | ".join(tail))


def pipe(args: list[str], data: bytes, timeout: int = TIMEOUT_SECONDS) -> tuple[bytes, str]:
    """ffmpeg reading `data` on its standard input (an input `pipe:0`), so no
    file is opened by name. Returns what it wrote to standard output and
    what it logged at level error (empty when it decoded cleanly)."""
    command = [_binary("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *map(str, args)]
    try:
        done = subprocess.run(command, input=data, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MediaError(f"ffmpeg took longer than {timeout} s") from None
    log = done.stderr.decode("utf-8", "replace").strip()
    if done.returncode != 0:
        raise MediaError("ffmpeg failed: " + " | ".join(log.splitlines()[-6:]))
    return done.stdout, log


def probe(path: str) -> dict:
    command = [_binary("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    done = subprocess.run(command, capture_output=True, timeout=120, check=False)
    if done.returncode != 0:
        raise MediaError(f"ffprobe could not read {path}: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return json.loads(done.stdout.decode("utf-8"))


def duration(path: str) -> float:
    info = probe(path)
    value = info.get("format", {}).get("duration")
    if value is None:
        values = [float(s["duration"]) for s in info.get("streams", []) if s.get("duration")]
        if not values:
            raise MediaError(f"{path} has no duration")
        return max(values)
    return float(value)


def video_size(path: str) -> tuple[int, int]:
    for stream in probe(path).get("streams", []):
        if stream.get("codec_type") == "video":
            return int(stream["width"]), int(stream["height"])
    raise MediaError(f"{path} has no video stream")


def has_audio(path: str) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe(path).get("streams", []))


@functools.lru_cache(maxsize=None)
def _listing(kind: str) -> str:
    done = subprocess.run([_binary("ffmpeg"), "-hide_banner", f"-{kind}"], capture_output=True, timeout=60, check=False)
    return done.stdout.decode("utf-8", "replace")


def has_encoder(name: str) -> bool:
    return any(line.split()[1:2] == [name] for line in _listing("encoders").splitlines() if line.startswith(" "))


def has_filter(name: str) -> bool:
    return any(line.split()[1:2] == [name] for line in _listing("filters").splitlines() if line.startswith(" "))


def has_input_format(name: str) -> bool:
    return any(name in line.split()[1:2] for line in _listing("formats").splitlines() if line.startswith(" "))


def font_file() -> str | None:
    """A sans-serif font file for drawn text, from fontconfig."""
    tool = shutil.which("fc-match")
    if tool is None:
        return None
    done = subprocess.run([tool, "-f", "%{file}", "DejaVu Sans:bold"], capture_output=True, timeout=30, check=False)
    path = done.stdout.decode("utf-8", "replace").strip()
    return path or None


def escape_filter_path(path: str) -> str:
    """A file name as a filter option value (subtitles=..., fontfile=...)."""
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace(",", "\\,").replace("[", "\\[").replace("]", "\\]")


def escape_text(text: str) -> str:
    """Text for drawtext's `text=` inside single quotes."""
    return text.replace("\\", "\\\\").replace("'", "’").replace(":", "\\:").replace("%", "\\%")
