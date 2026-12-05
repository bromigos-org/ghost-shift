"""The shell media kit: screenshots, screen recordings, voiceover, captions
and publishable exports, made inside a ghost's shell with no real screen.

    shot      a screenshot of a web page (headless Chromium) or of a virtual display
    email-shot  a picture of an email's own HTML, cleaned and drawn offline (a page's email card)
    record    a recording of a web page (Playwright) or of a virtual display (Xvfb + ffmpeg)
    narrate   a narration script from a brief or a receipt, spoken by the lab voice
    caption   captions from the script, timed to the spoken audio and checked by Whisper
    cut       trims and muxes with ffmpeg
    export    16:9 MP4, 9:16 MP4, GIF and WebP loops, a thumbnail and chapters
    upload    the files to company storage, under this run's prefix

Drafts only: nothing here publishes anywhere. docs/media.md.

Standard library only, except Playwright for the browser (imported when a
browser is used) and the ffmpeg and Xvfb binaries.
"""

__version__ = "0.1.0"


class MediaError(Exception):
    """A step could not be done. The message says what and, when it can, why."""
