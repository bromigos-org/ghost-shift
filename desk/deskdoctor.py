"""The desk doctor, as the desk sees itself (docs/desk.md, "The desk doctor"):
one green or red line per part, each red line with its fix.

deskd serves it on its status port (`GET /doctor`); the live view adds the
two screens' VNC handshakes it makes itself, shows the list on the desk's
page, and `bromigos desk doctor` prints it. The same lines, wherever they
are read.

  busy       (the always-on desk) free, or what it is busy with and since
             when: red once that is longer than it may take, since the desk
             can take no call until it is over
  display    the virtual display answers (xdotool asks the X server)
  devtools   Chrome answers DevTools (deskd's pipe), with a page open
  profile    Chrome's profile lock is this desk's own Chrome's
  seat       the Google account signed in in the desk's Chrome is the seat
  meet       meet.google.com answers from the desk; on request, a
             listen-only test join of a new meeting of the seat's own
  audio      the desk's sound and its three devices (Meet's speakers,
             VECTOR's voice and microphone)

Reads only. The seat's account is read from Google's own account list in a
background tab that closes at once; no cookie, password or page content
leaves this module but the addresses Google lists.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request

import cdp as cdplib

DISPLAY = ":99"
ACCOUNTS_URL = "https://accounts.google.com/ListAccounts?gpsia=1&source=ChromiumBrowser&json=standard"
MEET_URL = "https://meet.google.com/"
MEET_TEST_URL = "https://meet.google.com/new"
MEET_TEST_SECONDS = 90
SINK, VOICE_SINK, MIC = "meet_out", "vector_voice", "vector_mic"   # desk/voice.py's devices
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,200}\.[A-Za-z]{2,63}")
RESTART = "Stop and start the desk (BRODEC's Desk tab, or the Desk workflow): it starts every part again."


def line(key: str, ok, text: str, fix: str = "") -> dict:
    """One line: `ok` True (green), False (red) or None (not checked)."""
    entry = {"id": key, "ok": ok, "line": text}
    if ok is False and fix:
        entry["fix"] = fix
    return entry


def busy(work: dict | None) -> dict:
    """`work` as deskd's Service.work gives it: None while the desk is free."""
    if not work:
        return line("busy", True, "The desk is free to take a call.")
    since = f"Busy with {work['what']} since {time.strftime('%H:%M', time.gmtime(work['since']))} UTC, {work['minutes']} minute{'' if work['minutes'] == 1 else 's'}"
    if not work["long"]:
        return line("busy", True, since + ".")
    return line("busy", False, since + ": longer than that takes, and the desk can take no call meanwhile.",
                "Restart the desk: it lets go within a minute, and VECTOR's sign-in stays on its volume.")


def display(run=subprocess.run, env: dict | None = None) -> dict:
    env = env or {**os.environ, "DISPLAY": DISPLAY}
    try:
        done = run(["xdotool", "getdisplaygeometry"], env=env, capture_output=True, text=True, timeout=3)
        size = done.stdout.split() if done.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        size = []
    if len(size) == 2 and all(s.isdigit() for s in size):
        return line("display", True, f"The desk's display is up ({size[0]}×{size[1]}).")
    return line("display", False, "The desk's display does not answer.", RESTART)


def devtools(fetch=cdplib.http_json) -> dict:
    try:
        version = fetch("/json/version")
        tabs = fetch("/json/list")
    except cdplib.CDPError:
        return line("devtools", False, "Chrome does not answer DevTools over deskd's pipe.",
                    "If the profile line is red too, fix that first. Otherwise: " + RESTART)
    browser = str(version.get("Browser") or "Chrome") if isinstance(version, dict) else "Chrome"
    pages = [t for t in tabs if isinstance(t, dict) and t.get("type") == "page"] if isinstance(tabs, list) else []
    if not pages:
        return line("devtools", False, f"{browser} answers, but has no tab open.", RESTART)
    return line("devtools", True, f"{browser} answers DevTools, {len(pages)} tab{'s' if len(pages) != 1 else ''} open.")


def profile(path: str, hostname: str | None = None, pid_running=None) -> dict:
    """Chrome's SingletonLock ("<host>-<pid>"): this desk's running Chrome's, or nobody's."""
    hostname = hostname or socket.gethostname()
    pid_running = pid_running or _pid_running
    try:
        target = os.readlink(os.path.join(path, "SingletonLock"))
    except FileNotFoundError:
        return line("profile", True, "Chrome's profile has no lock (Chrome is not holding it).")
    except OSError:
        return line("profile", False, "Chrome's profile lock cannot be read.", RESTART)
    host, _, pid = target.rpartition("-")
    if host == hostname and pid.isdigit() and pid_running(int(pid)):
        return line("profile", True, "Chrome's profile is held by this desk's Chrome alone.")
    if host and host != hostname:
        return line("profile", False, f"Chrome's profile is locked by another machine ({host[:80]}).",
                    "Only one desk may use the seat's profile. Stop the other desk; a lock left by a desk that is gone is cleared "
                    "when this desk starts, so then: " + RESTART)
    return line("profile", False, "Chrome's profile lock is left over from a Chrome that is no longer running.",
                "The desk clears a stale lock when it starts: " + RESTART)


def _pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_accounts(connect=cdplib.Connection, fetch=cdplib.http_json, wait=time.sleep, seconds: float = 10) -> list | None:
    """The addresses signed in in the desk's Chrome, from Google's own
    account list, read in a background tab that is closed at once. None when
    it could not be read."""
    try:
        version = fetch("/json/version")
        url = version.get("webSocketDebuggerUrl") if isinstance(version, dict) else None
        if not isinstance(url, str):
            return None
        with connect(url) as browser:
            target = browser.call("Target.createTarget", {"url": ACCOUNTS_URL, "background": True})["targetId"]
            try:
                session = browser.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
                text = ""
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    answer = browser.call("Runtime.evaluate", {"expression": "document.readyState === 'complete' && document.location.host === "
                                                                             "'accounts.google.com' ? document.body.innerText : ''",
                                                               "returnByValue": True}, session=session)
                    text = str((answer.get("result") or {}).get("value") or "")
                    if text:
                        break
                    wait(0.3)
            finally:
                try:
                    browser.call("Target.closeTarget", {"targetId": target})
                except cdplib.CDPError:
                    pass
    except (cdplib.CDPError, KeyError, TypeError):
        return None
    return parse_accounts(text)


def parse_accounts(text: str) -> list | None:
    """Google's account list (`["gaia.l.a.r", [["gaia.l.a", 1, name, address, ...], ...]]`): the addresses."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        return None
    found = []
    for entry in data[1]:
        if isinstance(entry, list):
            for value in entry:
                if isinstance(value, str) and EMAIL.fullmatch(value) and value.lower() not in found:
                    found.append(value.lower())
                    break
    return found


def seat(expected: str, accounts: list | None, last_seen: str = "", command: str = "bromigos desk sign-in --company <name>") -> dict:
    sign_in = f"An owner signs it in: `{command}`, or Sign in on the desk's page (it walks you through it)."
    if accounts is None:
        seen = {"signed_in": "signed in", "signed_out": "signed out"}.get(last_seen)
        return line("seat", False if last_seen == "signed_out" else None,
                    "Google's account list could not be read from the desk's Chrome" + (f"; last seen {seen}." if seen else "."),
                    sign_in)
    if not accounts:
        return line("seat", False, f"No Google account is signed in in the desk's Chrome{' (the seat is ' + expected + ')' if expected else ''}.", sign_in)
    if expected and expected.lower() not in accounts:
        return line("seat", False, f"The desk's Chrome is signed in as {', '.join(accounts[:3])}, not as the seat {expected}.",
                    f"Take the wheel, sign that account out in the desk's Chrome, then sign the seat in: `{command}`.")
    who = expected or accounts[0]
    others = [a for a in accounts if a != who.lower()]
    return line("seat", True, f"Signed in as {who}" + (f" (also {', '.join(others[:2])})" if others else "") + ".")


def meet_reachable(opener=None, timeout: float = 5) -> dict:
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(MEET_URL, method="HEAD", headers={"User-Agent": "Mozilla/5.0 (desk doctor)"})
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except (urllib.error.URLError, OSError, ValueError):
        status = 0
    if 0 < status < 500:
        return line("meet", True, "meet.google.com answers from the desk.")
    return line("meet", False, "meet.google.com does not answer from the desk.",
                "The desk pool's network policy must let the desk reach Google (the lab's helm/business `desk` egress).")


MEET_TEST_WHY = {
    "not_signed_in": ("Meet asked the seat to sign in.", "An owner signs the seat in: `bromigos desk sign-in --company <name>`."),
    "denied": ("Meet refused the seat a meeting of its own.", "Check the seat's Workspace licence includes Meet (Business Starter or above)."),
    "page_changed": ("Meet's page was not as the desk knows it.", "Meet changed its page: desk/meet.py's labels need an update (file a ticket)."),
    "not_admitted": ("Meet kept the seat waiting in its own meeting.", "Check the seat's Workspace Meet settings."),
}


def meet_test(run_meet, in_call: bool) -> dict:
    """A listen-only test join: a new meeting of the seat's own (no one else
    is in it), camera and microphone off, nothing presented or written,
    left at once. Never while VECTOR is in a call."""
    if in_call:
        return line("meet_test", None, "Test join skipped: VECTOR is in a call now, which already shows Meet works.")
    why = run_meet(MEET_TEST_URL, MEET_TEST_SECONDS)
    if why in ("test_joined", "test_waiting"):
        return line("meet_test", True, "Joined a new meeting of the seat's own, listen-only, and left.")
    said, fix = MEET_TEST_WHY.get(why, (f"The test join did not finish ({why or 'no answer'}).", RESTART))
    return line("meet_test", False, f"Test join: {said}", fix)


def run_meet_test(url: str, seconds: float, python: str, script: str, env: dict) -> str:
    """meet.py --test, read until its `done`: why it ended."""
    try:
        proc = subprocess.Popen([python, script, "--test", url], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, text=True, start_new_session=True)
    except OSError:
        return "no_meet_kit"
    why = ""
    deadline = time.monotonic() + seconds
    try:
        for raw in proc.stdout:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("event") == "done":
                why = str(event.get("why") or "")
                break
            if time.monotonic() > deadline:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        proc.stdout.close()
    return why or "timed_out"


def audio(run=subprocess.run, env: dict | None = None) -> dict:
    env = env or {**os.environ, "DISPLAY": DISPLAY}
    try:
        info = run(["pactl", "info"], env=env, capture_output=True, text=True, timeout=5)
        sinks = run(["pactl", "list", "short", "sinks"], env=env, capture_output=True, text=True, timeout=5)
        sources = run(["pactl", "list", "short", "sources"], env=env, capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        return line("audio", False, "The desk has no sound (PulseAudio is not installed).",
                    "The desk kit installs it (desk/ensure-desk.sh): " + RESTART)
    except (OSError, subprocess.SubprocessError):
        return line("audio", False, "The desk's sound does not answer.", RESTART)
    if info.returncode != 0:
        return line("audio", False, "The desk's sound does not answer.", RESTART)
    names = {row.split("\t")[1] for row in (sinks.stdout + sources.stdout).splitlines() if row.count("\t") >= 1}
    missing = [n for n in (SINK, VOICE_SINK, MIC) if n not in names]
    if missing:
        return line("audio", False, f"The desk's sound is up, but {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing.",
                    "The desk makes its sound devices when it starts: " + RESTART)
    return line("audio", True, "The desk's sound is up: Meet's speakers, VECTOR's voice and its microphone.")


def report(checks: list) -> dict:
    return {"schema": 1, "ok": all(c["ok"] is not False for c in checks), "checks": checks,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
