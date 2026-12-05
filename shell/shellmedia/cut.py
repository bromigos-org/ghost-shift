"""Cutting and muxing: the take, trimmed to the parts that matter, with the
narration under it. The master is an H.264 + AAC MP4 at the take's size;
every export is made from it.

When the narration is longer than the picture, the last frame is held;
when it is shorter, the picture runs on in silence. Nothing is stretched.
"""

from __future__ import annotations

from . import MediaError, ffmpeg

TAIL = 0.6  # seconds of picture after the last word


def parse_trim(text: str) -> tuple[float, float]:
    try:
        start, end = (float(v) for v in text.split("-", 1))
    except ValueError:
        raise MediaError(f"{text!r} is not a span like 2.5-9") from None
    if start < 0 or end <= start:
        raise MediaError(f"{text}: the end must come after the start")
    return start, end


def cut(video: str, out: str, audio: str | None = None, trims: list[tuple[float, float]] | None = None) -> dict:
    length = ffmpeg.duration(video)
    filters, label = [], "[0:v]"
    if trims:
        parts = []
        for index, (start, end) in enumerate(trims):
            if start >= length:
                raise MediaError(f"the span {start}-{end} starts after the take ends ({length:.1f} s)")
            end = min(end, length)
            filters.append(f"[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS[p{index}]")
            parts.append(f"[p{index}]")
        filters.append(f"{''.join(parts)}concat=n={len(parts)}:v=1:a=0[cut]")
        label = "[cut]"
        length = sum(min(e, ffmpeg.duration(video)) - s for s, e in trims)
    speech = ffmpeg.duration(audio) if audio else 0.0
    total = max(length, speech + TAIL if audio else 0.0)
    hold = max(0.0, total - length)
    filters.append(f"{label}tpad=stop_mode=clone:stop_duration={hold:.3f},format=yuv420p[v]")
    args = ["-i", video]
    if audio:
        args += ["-i", audio]
        filters.append(f"[1:a]aresample=48000,apad=whole_dur={total:.3f}[a]")
    args += ["-filter_complex", ";".join(filters), "-map", "[v]"]
    if audio:
        args += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    args += ["-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", "30", "-movflags", "+faststart", out]
    ffmpeg.run(args)
    return {"seconds": round(ffmpeg.duration(out), 3), "narrated": bool(audio), "held_last_frame": round(hold, 3)}
