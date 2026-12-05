"""Exports from the master, each in the shape its place wants:

  youtube-16x9.mp4   1920x1080 H.264 High + AAC 48 kHz, fast start, chapters
                     embedded (YouTube's recommended upload settings)
  vertical-9x16.mp4  1080x1920 for Shorts, X and TikTok: the picture across
                     the middle over a blurred copy of itself, captions burned
                     in (those feeds play muted)
  loop.gif           a short silent loop for pull requests and docs, 800 px wide
  loop.webp          the same loop as animated WebP, sharper and smaller
  thumbnail.jpg      1280x720 (YouTube's thumbnail size), optional title
  captions.srt/.vtt  copied beside the videos (uploaded separately on YouTube)
  chapters.txt       `0:00 Title` lines for a description

Drafts: these files are what a person, or later an act step with its own
approval, would publish. Nothing here uploads to any platform.
"""

from __future__ import annotations

import os
import shutil
import tempfile

from . import MediaError, captions as captions_mod, ffmpeg

FORMATS = ("youtube", "vertical", "gif", "webp", "thumbnail")
BACKGROUND = "0x0b0d12"


def _fit(width: int, height: int) -> str:
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color={BACKGROUND},setsar=1")


def youtube(master: str, out: str, chapters: list[dict] | None = None) -> str:
    args = ["-i", master]
    meta = None
    if chapters:
        meta = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        meta.write(captions_mod.ffmetadata(chapters, ffmpeg.duration(master)))
        meta.close()
        args += ["-f", "ffmetadata", "-i", meta.name, "-map_metadata", "1", "-map_chapters", "1"]
    args += ["-map", "0:v:0", "-map", "0:a?", "-vf", _fit(1920, 1080) + ",fps=30", "-c:v", "libx264", "-threads", "2", "-profile:v", "high", "-preset", "medium",
             "-crf", "20", "-maxrate", "6M", "-bufsize", "12M", "-pix_fmt", "yuv420p", "-g", "15", "-bf", "2", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out]
    try:
        ffmpeg.run(args)
    finally:
        if meta is not None:
            os.unlink(meta.name)
    return out


def vertical(master: str, out: str, captions_srt: str | None = None) -> str:
    graph = ("[0:v]split[a][b];"
             "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:2,eq=brightness=-0.12[bg];"
             "[b]scale=1080:-2:flags=lanczos[fg];"
             "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    if captions_srt:
        if not ffmpeg.has_filter("subtitles"):
            raise MediaError("this ffmpeg cannot burn in captions (no subtitles filter, built without libass)")
        # In libass's 288-line script space: about 58 px text on 1920, in the
        # blurred band under the picture.
        style = "FontName=DejaVu Sans,Fontsize=8.5,Bold=1,Outline=1.2,Shadow=0,MarginV=52,MarginL=14,MarginR=14,Alignment=2"
        graph += f",subtitles=filename='{ffmpeg.escape_filter_path(captions_srt)}':original_size=1080x1920:force_style='{style}'"
    graph += ",fps=30[v]"
    ffmpeg.run(["-i", master, "-filter_complex", graph, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-threads", "2", "-profile:v", "high",
                "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", out])
    return out


def gif(master: str, out: str, start: float = 0.0, seconds: float = 8.0, width: int = 800, fps: int = 12) -> str:
    graph = (f"fps={fps},scale={width}:-2:flags=lanczos,split[s0][s1];"
             "[s0]palettegen=max_colors=160:stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle")
    ffmpeg.run(["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", master, "-filter_complex", graph, "-loop", "0", out])
    return out


def webp(master: str, out: str, start: float = 0.0, seconds: float = 8.0, width: int = 960, fps: int = 15) -> str:
    if not ffmpeg.has_encoder("libwebp_anim") and not ffmpeg.has_encoder("libwebp"):
        raise MediaError("this ffmpeg has no WebP encoder")
    codec = "libwebp_anim" if ffmpeg.has_encoder("libwebp_anim") else "libwebp"
    ffmpeg.run(["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", master, "-vf", f"fps={fps},scale={width}:-2:flags=lanczos", "-an",
                "-c:v", codec, "-quality", "72", "-compression_level", "4", "-loop", "0", "-preset", "picture", out])
    return out


def thumbnail(master: str, out: str, at: float | None = None, title: str = "") -> str:
    length = ffmpeg.duration(master)
    at = min(max(0.0, length * 0.35 if at is None else at), max(0.0, length - 0.1))
    graph = _fit(1280, 720)
    if title:
        font = ffmpeg.font_file()
        text = ffmpeg.escape_text(title[:60])
        source = f"fontfile='{ffmpeg.escape_filter_path(font)}':" if font else ""
        graph += (f",drawbox=x=0:y=ih-170:w=iw:h=170:color=black@0.55:t=fill,"
                  f"drawtext={source}text='{text}':fontcolor=white:fontsize=64:x=48:y=h-120")
    ffmpeg.run(["-ss", f"{at:.3f}", "-i", master, "-frames:v", "1", "-vf", graph, "-q:v", "3", out])
    return out


def export(master: str, out_dir: str, formats=FORMATS, narration: dict | None = None, captions_dir: str | None = None, title: str = "",
           loop_start: float = 0.0, loop_seconds: float = 8.0, thumb_at: float | None = None) -> list[dict]:
    """Every format asked for, into out_dir. Returns [{name, kind, path}]."""
    unknown = set(formats) - set(FORMATS)
    if unknown:
        raise MediaError(f"unknown formats: {', '.join(sorted(unknown))} (known: {', '.join(FORMATS)})")
    os.makedirs(out_dir, exist_ok=True)
    chapters = captions_mod.chapters(narration) if narration else []
    srt = os.path.join(captions_dir, "captions.srt") if captions_dir else None
    if srt and not os.path.exists(srt):
        srt = None
    length = ffmpeg.duration(master)
    loop_seconds = min(loop_seconds, max(1.0, length - loop_start))
    items = []

    def add(name: str, kind: str, path: str):
        items.append({"name": name, "kind": kind, "path": path})

    if "youtube" in formats:
        add("youtube-16x9.mp4", "video", youtube(master, os.path.join(out_dir, "youtube-16x9.mp4"), chapters))
    if "vertical" in formats:
        add("vertical-9x16.mp4", "video", vertical(master, os.path.join(out_dir, "vertical-9x16.mp4"), srt))
    if "gif" in formats:
        add("loop.gif", "loop", gif(master, os.path.join(out_dir, "loop.gif"), loop_start, loop_seconds))
    if "webp" in formats:
        add("loop.webp", "loop", webp(master, os.path.join(out_dir, "loop.webp"), loop_start, loop_seconds))
    if "thumbnail" in formats:
        add("thumbnail.jpg", "thumbnail", thumbnail(master, os.path.join(out_dir, "thumbnail.jpg"), thumb_at, title))
    if captions_dir:
        for name, kind in (("captions.srt", "captions"), ("captions.vtt", "captions"), ("chapters.txt", "chapters")):
            source = os.path.join(captions_dir, name)
            if os.path.exists(source):
                target = os.path.join(out_dir, name)
                if os.path.abspath(source) != os.path.abspath(target):
                    shutil.copyfile(source, target)
                add(name, kind, target)
    return items
