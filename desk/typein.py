"""Type into the desk (docs/desk.md, "Type into the desk"): text a person at
the wheel sends from the live view's password box, typed into the field that
has the focus in the desk's Chrome.

DevTools' `Input.insertText` on the tab in front (desk/cdp.py), the way
Chrome itself inserts text, so a password manager's long string or a 2-step
code arrives whole whatever the keyboard layout. When DevTools does not take
it, keystrokes with xdotool on the desk's display, the text on its standard
input, never on a command line another process could read.

The text is never logged, stored, put on the board or in a turn, and never
in an error: this module returns only how it was typed.
"""

from __future__ import annotations

import os
import subprocess

import cdp as cdplib

DISPLAY = ":99"
MOST_CHARS = 512


def check(text, enter) -> str:
    """Why this cannot be typed, or ''."""
    if not isinstance(text, str) or not 1 <= len(text) <= MOST_CHARS:
        return f"1 to {MOST_CHARS} characters"
    if any(ord(c) < 32 and c != "\t" for c in text) or "\x7f" in text:
        return "text without line breaks or control characters"
    if not isinstance(enter, bool):
        return "enter is true or false"
    return ""


def by_devtools(text: str, enter: bool, front=cdplib.front_page, connect=cdplib.Connection) -> bool:
    """Into the focused field of the tab in front; Enter as a key, when asked. False when there is no tab."""
    page = front()
    if not page:
        return False
    with connect(page["webSocketDebuggerUrl"]) as tab:
        session = cdplib.page_session(tab, page)   # over deskd's pipe, the page's own session
        on = {"session": session} if session else {}
        try:
            if text:
                tab.call("Input.insertText", {"text": text}, **on)
            if enter:
                for kind in ("keyDown", "keyUp"):
                    tab.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
                                                        "nativeVirtualKeyCode": 13, **({"text": "\r"} if kind == "keyDown" else {})}, **on)
        finally:
            if session:
                try:
                    tab.call("Target.detachFromTarget", {"sessionId": session})
                except cdplib.CDPError:
                    pass
    return True


def by_keys(text: str, enter: bool, run=subprocess.run, env: dict | None = None) -> bool:
    """Keystrokes on the desk's display: the text on xdotool's standard input, never its command line."""
    env = env or {**os.environ, "DISPLAY": DISPLAY}
    if text and run(["xdotool", "type", "--clearmodifiers", "--delay", "12", "--file", "-"], input=text, text=True, env=env,
                    capture_output=True, timeout=60).returncode != 0:
        return False
    if enter:
        return run(["xdotool", "key", "--clearmodifiers", "Return"], env=env, capture_output=True, timeout=10).returncode == 0
    return True


def _one(way, text: str, enter: bool) -> bool:
    try:
        return bool(way(text, enter))
    except (cdplib.CDPError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return False


def type_text(text: str, enter: bool = False, devtools=by_devtools, keys=by_keys) -> tuple[int, dict]:
    """(status, answer): how it was typed, or why not. Never the text. The
    text goes one way only (never typed twice); Enter, when asked, after it."""
    wrong = check(text, enter)
    if wrong:
        return 400, {"ok": False, "error": wrong}
    via = "devtools" if _one(devtools, text, False) else "keys" if _one(keys, text, False) else ""
    if not via:
        return 502, {"ok": False, "error": "the desk could not type it: click into the field on the desk's screen and try again"}
    if enter and not (_one(devtools, "", True) or _one(keys, "", True)):
        return 200, {"ok": True, "via": via, "enter": False}
    return 200, {"ok": True, "via": via, **({"enter": True} if enter else {})}
