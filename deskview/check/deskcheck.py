#!/usr/bin/env python3
"""The desk's end-to-end check (docs/desk-always-on.md, "The check before
every call"): a headless browser opens VECTOR's live desk page as the
company's check identity, never the owner's, and does what a founder does.

Run by the lab's CronJob (helm/deskview `check`) every 20 minutes. Each run
decides whether it is due, and otherwise exits at once:

  * nightly: the run in the first 20 minutes after DESKCHECK_NIGHTLY (03:00)
    in the company's time zone;
  * before a call: the run that finds a call or meeting on the company's
    calendar starting 40 to 60 minutes from now (the prep jobs start an
    hour before, so their pages are there by then);
  * after a start: the run that finds an always-on desk up for 2 to 23
    minutes, so a new image or setting whose screen no page can show is
    known within the half hour, not when somebody needs the desk.

The steps, each one JSON line on stdout (never a password or a token):

  view       the page loads signed in, and the screen paints
  wheel      the wheel is taken in a check window the desk opened, and the
             screen paints on the control connection
  paste      a random line is pasted into the desk's check page (the page's
             own paste when it has one, else typed), and the desk reads the
             same line back
  hand_back  the wheel is handed back, and the screen paints again
  seat       the desk reads where VECTOR's seat lands on Google's Account
             page (meet.seat_from_tabs): it must be signed in
  prep       (before a call) the pages `call-demo` and `call-prep` exist,
             are pinned and changed in the last 75 minutes

A desk that is not up (the workflow desk, between calls) or that is in a
call is "not checked", not a failure, unless DESKCHECK_ALWAYS_ON says the
desk is a service. Any failure is posted to the company's lead (a message
in the company's channel, from the check's own account), and the run exits
1, which fails the Job: the shift doctor's `desk_check` and the lab's
DeskCheckFailed read that.

Its sign-in: the phone's own (authorization code with PKCE, client
brodec-mobile), with the check identity's password read from Vault into
memory through this pod's Kubernetes role, then handed to the view
(`/api/signin` on the view's in-cluster address, which takes the check's
identities alone).

Python 3 and Playwright (the Job's image); the rest is the standard library.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

AUTH = os.environ.get("DESKCHECK_AUTH_URL", "https://auth.bromigos.org")
ACCOUNT = os.environ.get("DESKCHECK_ACCOUNT_URL", "https://account.bromigos.org")
CLIENT = "brodec-mobile"
REDIRECT = "org.bromigos.brodec:/oauth2redirect"
SCOPES = "openid email profile offline_access lab:read ghosts:answer ghosts:send"
SA_TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"
MAX_HOPS = 20

PREP_PAGES = ("call-demo", "call-prep")
PREP_FRESH_MINUTES = 75
CALL_FROM_MINUTES, CALL_TO_MINUTES = 40, 60
NIGHTLY_WINDOW_MINUTES = 20
# Longer than the 20 minutes between two runs: one of them always falls inside, whatever second it starts at.
START_FROM_SECONDS, START_TO_SECONDS = 2 * 60, 23 * 60
# The view of two desks shows the other one until it has asked both (deskview.Desks): a first "away" is no answer yet.
DESK_WAIT_SECONDS = 20
PAINT_SECONDS = 15
READ_BACK_SECONDS = 15
OLD_DESK_SECONDS = 3         # a desk that does not say whether its check page has loaded gets this long
DESK_STEPS = ("wheel", "paste", "hand_back", "seat")
# The view, asked again before a run calls it down: a busy or briefly unready view refused the check's first
# connection (2026-12-17 20:00 and 2026-12-18 20:40 UTC, the view up and ready by the lab's own count both times).
REACH_TRIES, REACH_WAIT_SECONDS = 4, 20


def reach(attempt, tries: int = REACH_TRIES, wait: float = REACH_WAIT_SECONDS, sleep=time.sleep):
    """`attempt()`'s answer, tried up to `tries` times, `wait` seconds apart,
    while it raises. The last error is raised: a view that stays away for a
    minute is a failure, and the run says so."""
    for left in range(tries - 1, -1, -1):
        try:
            return attempt()
        except Exception:  # noqa: BLE001 - Playwright's own errors, a refused connection, a sign-in the view refused
            if not left:
                raise
            sleep(wait)


class CheckError(Exception):
    """Why a step failed, in words. Never a password or a token."""


# ------------------------------------------------------------------ when

def parse_time(text: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def stamp(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def due(now: dt.datetime, zone: dt.tzinfo, nightly: str, calls: list, up_s=None) -> tuple[str, dt.datetime | None]:
    """("pre_call", the call's start) when a call starts 40 to 60 minutes
    from now; ("nightly", None) in the first 20 minutes after `nightly`
    (HH:MM) in the company's time zone; ("after_start", None) when the
    always-on desk has been up (`up_s`) for 2 to 23 minutes; ("", None)
    otherwise. A call wins: its check includes everything the others do."""
    starts = sorted(t for t in (parse_time(c.get("at")) for c in calls if isinstance(c, dict)) if t is not None)
    for start in starts:
        if dt.timedelta(minutes=CALL_FROM_MINUTES) <= start - now < dt.timedelta(minutes=CALL_TO_MINUTES):
            return "pre_call", start
    hour, minute = (int(x) for x in nightly.split(":"))
    local = now.astimezone(zone)
    begin = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if dt.timedelta(0) <= local - begin < dt.timedelta(minutes=NIGHTLY_WINDOW_MINUTES):
        return "nightly", None
    if isinstance(up_s, (int, float)) and START_FROM_SECONDS <= up_s < START_TO_SECONDS:
        return "after_start", None
    return "", None


def prep_findings(pages: list, call_at: dt.datetime) -> list:
    """What is wrong with the call's prep pages: each must exist, be pinned,
    and have changed since its prep window opened (75 minutes before the
    call: the prep jobs start an hour before and refresh every 20)."""
    found = []
    by_name: dict = {}
    for p in pages:  # a page per call may share its name: the newest counts
        if isinstance(p, dict) and str(p.get("updated_at") or "") >= str((by_name.get(p.get("name")) or {}).get("updated_at") or ""):
            by_name[p.get("name")] = p
    since = call_at - dt.timedelta(minutes=PREP_FRESH_MINUTES)
    for name in PREP_PAGES:
        page = by_name.get(name)
        if page is None:
            found.append(f"the page {name} does not exist")
            continue
        if not page.get("pinned"):
            found.append(f"the page {name} is not pinned")
        changed = parse_time(page.get("updated_at"))
        if changed is None or changed < since:
            found.append(f"the page {name} was not updated for this call (last {page.get('updated_at') or 'never'})")
    return found


def report_text(kind: str, call_at: dt.datetime | None, results: list, zone: dt.tzinfo) -> str:
    """The one message to the lead: what failed, when the call is, and what
    to look at, plain words."""
    failed = [r for r in results if r["result"] == "failed"]
    when = (f"before the call at {call_at.astimezone(zone).strftime('%H:%M %Z')} ({stamp(call_at)})" if call_at
            else "after the desk's last start" if kind == "after_start" else "in the nightly run")
    lines = [f"VECTOR's desk check failed {when}."]
    for r in failed:
        lines.append(f"- {r['step']}: {r['why']}")
    passed = [r["step"] for r in results if r["result"] == "ok"]
    if passed:
        lines.append("Passed: " + ", ".join(passed) + ".")
    lines.append("Fix it before the call; the check's log is the desk-check Job's in the lab (docs/desk-always-on.md).")
    return "\n".join(lines)[:1500]


def report_key(kind: str, call_at: dt.datetime | None, now: dt.datetime) -> str:
    """One report per check: the night's date, the call's start, or the run
    after a desk's start."""
    basis = f"{kind}:{stamp(call_at) if call_at else stamp(now) if kind == 'after_start' else now.strftime('%Y-%m-%d')}"
    return hashlib.sha256(basis.encode()).hexdigest()[:32]


# ------------------------------------------------------------------ sign-in

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _json_call(method: str, url: str, token: str | None = None, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json", "User-Agent": "desk-check"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else {}
        except ValueError:
            return e.code, {}


def password_from_vault(vault: str, role: str, path: str) -> str:
    """The check identity's password, from Vault into this process's memory,
    through this pod's own Kubernetes role (read on that path alone)."""
    with open(SA_TOKEN, encoding="utf-8") as handle:
        jwt = handle.read().strip()
    status, login = _json_call("POST", f"{vault}/v1/auth/kubernetes/login", body={"role": role, "jwt": jwt})
    if status != 200:
        raise CheckError(f"Vault refused the check's role ({status})")
    status, secret = _json_call("GET", f"{vault}/v1/secret/data/{path}", login["auth"]["client_token"])
    if status != 200:
        raise CheckError(f"Vault refused the check's password read ({status})")
    return secret["data"]["data"]["password"]


class _Browser:
    """Just enough of a browser for the account's sign-in: a cookie jar, and every redirect stepped by hand."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), _NoRedirect())

    def request(self, url: str, data: dict | None = None, accept: str = "text/html"):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, headers={"Accept": accept, "User-Agent": "desk-check"})
        if body is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            req.add_header("Origin", ACCOUNT)
        try:
            with self.opener.open(req, timeout=30) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def follow(self, url: str, stop) -> str:
        for _ in range(MAX_HOPS):
            if stop(url):
                return url
            status, headers, _body = self.request(url)
            location = headers.get("Location") or headers.get("location")
            if status in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            raise CheckError(f"the sign-in stopped at {urllib.parse.urlsplit(url).path} ({status})")
        raise CheckError("the sign-in redirected too many times")


def sign_in(identifier: str, password: str) -> str:
    """The check identity's access token, by the phone's own sign-in."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    auth = f"{AUTH}/oauth2/auth?" + urllib.parse.urlencode({
        "client_id": CLIENT, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "login"})
    b = _Browser()
    page = b.follow(auth, lambda u: urllib.parse.urlsplit(u).path == "/login" and "flow=" in u)
    flow = urllib.parse.parse_qs(urllib.parse.urlsplit(page).query)["flow"][0]
    status, _, raw = b.request(f"{ACCOUNT}/self-service/login/flows?id={urllib.parse.quote(flow)}", accept="application/json")
    if status != 200:
        raise CheckError(f"the login flow answered {status}")
    ui = json.loads(raw)["ui"]
    csrf = next((n["attributes"]["value"] for n in ui["nodes"] if n["attributes"].get("name") == "csrf_token"), "")
    status, headers, _body = b.request(ui["action"], {"method": "password", "identifier": identifier, "password": password, "csrf_token": csrf})
    location = headers.get("Location") or headers.get("location")
    if status not in (302, 303) or not location or urllib.parse.urlsplit(urllib.parse.urljoin(ui["action"], location)).path == "/login":
        raise CheckError("the check identity's password was not taken")
    done = b.follow(urllib.parse.urljoin(ui["action"], location), lambda u: u.startswith(REDIRECT))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(done).query)
    if query.get("state", [""])[0] != state or "error" in query:
        raise CheckError("the sign-in was refused")
    status, _, raw = b.request(f"{AUTH}/oauth2/token", {
        "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT, "client_id": CLIENT,
        "code_verifier": verifier}, accept="application/json")
    if status != 200:
        raise CheckError(f"the token endpoint answered {status}")
    return json.loads(raw)["access_token"]


# ------------------------------------------------------------------ the page

# The screen's canvas, sampled: its size and how many colours a grid of
# points shows (more than one: something is painted).
FRAME_JS = """() => {
  const c = document.querySelector('#screen canvas');
  if (!c || !c.width || !c.height) return {w: 0, h: 0, colours: 0};
  let d; try { d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; } catch (e) { return {w: c.width, h: c.height, colours: 0}; }
  const seen = new Set();
  for (let y = 0; y < 24; y++) for (let x = 0; x < 32; x++) {
    const i = ((Math.floor(y * c.height / 24) * c.width) + Math.floor(x * c.width / 32)) * 4;
    seen.add((d[i] << 16) | (d[i + 1] << 8) | d[i + 2]);
  }
  return {w: c.width, h: c.height, colours: seen.size};
}"""

FETCH_JS = """async ([method, path, body]) => {
  const options = {method, credentials: 'same-origin', cache: 'no-store', headers: {'Content-Type': 'application/json'}};
  if (body !== null) options.body = JSON.stringify(body);
  const r = await fetch(path, options);
  let data = {}; try { data = await r.json(); } catch (e) {}
  return {status: r.status, data};
}"""


class Page:
    """The live desk page in a headless Chromium, at the view's in-cluster
    address, signed in as the check identity."""

    def __init__(self, view: str, token: str):
        from playwright.sync_api import sync_playwright  # noqa: E402 - the Job's image has it
        self.view = view.rstrip("/")
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.context = self.browser.new_context(viewport={"width": 1600, "height": 1000})
        try:
            self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.view)
        except Exception:  # noqa: BLE001 - a browser without clipboard permissions types instead
            pass
        self.page = self.context.new_page()

        def signed_in():
            self.page.goto(self.view + "/healthz")
            signed = self.api("POST", "/api/signin", {"token": token})
            if signed["status"] != 200:
                raise CheckError(f"the view did not sign the check in ({signed['status']}: {signed['data'].get('error', '')})")
        reach(signed_in)

    def close(self) -> None:
        try:
            self.api("POST", "/api/signout", {})
        except Exception:  # noqa: BLE001
            pass
        self.browser.close()
        self.pw.stop()

    def api(self, method: str, path: str, body: dict | None = None) -> dict:
        return self.page.evaluate(FETCH_JS, [method, path, body])

    def frame(self) -> dict:
        return self.page.evaluate(FRAME_JS)

    def painted(self, seconds: float = PAINT_SECONDS) -> dict:
        """Wait until the screen's canvas shows a picture."""
        deadline = time.time() + seconds
        last = {}
        while time.time() < deadline:
            last = self.frame()
            if last["w"] and last["colours"] > 1:
                return last
            time.sleep(0.5)
        raise CheckError(f"no picture on the screen within {int(seconds)} s (canvas {last.get('w', 0)}x{last.get('h', 0)}, "
                         f"{last.get('colours', 0)} colours)")

    def at_the_wheel(self, on: bool, seconds: float = PAINT_SECONDS) -> dict:
        """Wait until the page has taken the wheel (or handed it back) and the
        screen it opened for that shows a picture. The page's button says
        which; it changes in the same step that takes the screen before away,
        so a picture seen after it is the new screen's. A picture that merely
        changed says nothing: the check window comes up on the old screen too,
        and an empty check page looks the same before and after."""
        deadline = time.time() + seconds
        while self.page.evaluate("() => document.getElementById('wheel').classList.contains('on')") is not on:
            if time.time() >= deadline:
                raise CheckError(f"the page did not {'take the wheel' if on else 'hand the wheel back'} within {int(seconds)} s")
            time.sleep(0.2)
        return self.painted(max(1.0, deadline - time.time()))

    def window_loaded(self, seconds: float = READ_BACK_SECONDS) -> float | None:
        """Wait until the desk's check page takes keys, and say how long that
        took. The desk answers "opened" when the tab is there, before its page
        is: a line typed into the empty tab is lost (2026-12-26). A desk from
        before it said `loaded` gets a moment instead, and no number."""
        began = time.time()
        deadline = began + seconds
        while True:
            read = self.api("GET", "/api/check/read")
            loaded = read["data"].get("loaded") if read["status"] == 200 else False
            if loaded is None:
                time.sleep(OLD_DESK_SECONDS)
                return None
            if loaded:
                return round(time.time() - began, 1)
            if time.time() >= deadline:
                raise CheckError(f"the desk's check page did not load within {int(seconds)} s")
            time.sleep(0.2)


def desk_now(page: Page, always_on: bool, sleep=time.sleep, clock=time.monotonic) -> dict:
    """What the view says of the desk. An always-on desk that looks away is
    asked again for a while (DESK_WAIT_SECONDS says why)."""
    deadline = clock() + DESK_WAIT_SECONDS
    while True:
        desk = page.api("GET", "/api/desk")["data"].get("desk") or {}
        if not always_on or desk.get("state") not in (None, "away") or clock() >= deadline:
            return desk
        sleep(1)


def run_steps(page: Page, kind: str, call_at: dt.datetime | None, always_on: bool) -> list:
    results = []

    def done(step: str, result: str, why: str = "", **seen) -> None:
        line = {"step": step, "result": result, **({"why": why} if why else {}), **seen}
        results.append(line)
        print(json.dumps(line), flush=True)

    # view
    try:
        page.page.goto(page.view + "/")
        me = page.api("GET", "/api/me")
        if me["status"] != 200 or not me["data"].get("check"):
            raise CheckError(f"the page did not sign the check in ({me['status']})")
        desk = desk_now(page, always_on)
        away = desk.get("state") == "away"
        if away:
            if always_on:
                raise CheckError("VECTOR's desk is not running")
            done("view", "ok", note="the page loads; the desk starts with the call")
        else:
            seen = page.painted()
            done("view", "ok", canvas=f"{seen['w']}x{seen['h']}")
    except CheckError as error:
        done("view", "failed", str(error))
        away = True
    except Exception as error:  # noqa: BLE001 - the browser's own failure is the step's
        done("view", "failed", f"the page failed: {type(error).__name__}")
        away = True

    desk_why = ""
    if results[-1]["result"] != "ok":
        desk_why = "the view failed"
    elif away:
        desk_why = "the desk starts with the call (the workflow desk)"
    if not desk_why:
        opened = page.api("POST", "/api/check/open", {})
        if opened["status"] == 409:
            desk_why = str(opened["data"].get("error") or "the desk is busy")
        elif opened["status"] != 200:
            done("wheel", "failed", f"the desk did not open a check window ({opened['status']}: {opened['data'].get('error', '')})")
            desk_why = "no check window"
    if desk_why:
        for step in DESK_STEPS:
            if not any(r["step"] == step for r in results):
                done(step, "not_checked", desk_why)
    else:
        try:
            desk_steps(page, done)
        finally:
            page.api("POST", "/api/check/close", {})
        try:
            seat = page.api("POST", "/api/check/seat", {})
            if seat["status"] == 409:
                done("seat", "not_checked", str(seat["data"].get("error") or "the desk is busy"))
            elif seat["status"] != 200:
                done("seat", "failed", f"the desk did not read the seat ({seat['status']}: {seat['data'].get('error', '')})")
            elif seat["data"].get("seat") != "signed_in":
                done("seat", "failed", f"VECTOR's seat is {seat['data'].get('seat')}: an owner signs it in (bromigos desk sign-in)")
            else:
                done("seat", "ok")
        except Exception as error:  # noqa: BLE001
            done("seat", "failed", f"the seat probe failed: {type(error).__name__}")

    if kind == "pre_call":
        listed = page.api("GET", "/api/pages")
        if listed["status"] != 200:
            done("prep", "failed", f"the company's pages did not answer ({listed['status']})")
        else:
            wrong = prep_findings(listed["data"].get("pages") or [], call_at)
            done("prep", "failed" if wrong else "ok", "; ".join(wrong))
    return results


def desk_steps(page: Page, done) -> None:
    """wheel, paste, hand_back: inside the check window the desk opened."""
    # Asked at once, so that the log says how long the desk's page really took (`page_s` in the paste's line).
    page_s, missing = None, None
    try:
        page_s = page.window_loaded()
    except Exception as error:  # noqa: BLE001 - the paste's failure, said there
        missing = error
    try:
        page.page.click("#wheel")
        page.at_the_wheel(True)
        done("wheel", "ok")
    except Exception as error:  # noqa: BLE001
        done("wheel", "failed", str(error) if isinstance(error, CheckError) else f"the wheel failed: {type(error).__name__}")
        done("paste", "not_checked", "no wheel")
        done("hand_back", "not_checked", "no wheel")
        return
    line, took = "deskcheck-" + secrets.token_hex(6), {} if page_s is None else {"page_s": page_s}
    try:
        if missing:
            raise missing
        box = page.page.locator("#screen canvas").bounding_box()
        page.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        how = "typed"
        if page.page.locator("#paste").count() and page.page.locator("#paste").is_visible():
            # The in-cluster address is plain http, where a browser gives no page its clipboard: the button then opens
            # the page's own box to paste into (view.js, showPasteBox).
            if page.page.evaluate("(text) => navigator.clipboard ? navigator.clipboard.writeText(text).then(() => true) : false", line):
                page.page.click("#paste")
                how = "pasted"
            else:
                page.page.click("#paste")
                page.page.fill("#paste-text", line)
                page.page.press("#paste-text", "Enter")
                how = "pasted in the box"
        else:
            page.page.keyboard.type(line, delay=40)
        deadline, got = time.time() + READ_BACK_SECONDS, ""
        while time.time() < deadline:
            read = page.api("GET", "/api/check/read")
            got = read["data"].get("text", "") if read["status"] == 200 else ""
            if got == line:
                break
            time.sleep(0.5)
        if got == line:
            done("paste", "ok", how=how, **took)
        else:
            done("paste", "failed", f"the desk's check page did not get the line ({how}; it read {len(got)} characters)", **took)
    except Exception as error:  # noqa: BLE001
        done("paste", "failed", str(error) if isinstance(error, CheckError) else f"the paste failed: {type(error).__name__}")
    try:
        page.page.click("#wheel")
        page.at_the_wheel(False)
        done("hand_back", "ok")
    except Exception as error:  # noqa: BLE001
        done("hand_back", "failed", str(error) if isinstance(error, CheckError) else f"handing back failed: {type(error).__name__}")


# ------------------------------------------------------------------ main

def zone_of(name: str) -> dt.tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - no time zone data: UTC, and the log says so
        print(json.dumps({"note": f"no time zone data for {name}: UTC"}), flush=True)
        return dt.timezone.utc


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="VECTOR's desk: the end-to-end check")
    p.add_argument("--force", choices=("nightly", "pre_call"), help="run now as this kind (pre_call: the next call on the calendar)")
    args = p.parse_args(argv)
    env = os.environ
    view = env["DESKCHECK_VIEW"]
    zone = zone_of(env.get("DESKCHECK_TZ", "America/Los_Angeles"))
    always_on = env.get("DESKCHECK_ALWAYS_ON", "false") == "true"
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    try:
        token = sign_in(env["DESKCHECK_IDENTIFIER"],
                        password_from_vault(env.get("VAULT_ADDR", "http://vault.vault.svc:8200"), env["DESKCHECK_VAULT_ROLE"], env["DESKCHECK_VAULT_PATH"]))
    except (CheckError, KeyError, OSError, ValueError) as error:
        print(json.dumps({"step": "sign_in", "result": "failed", "why": str(error) if isinstance(error, CheckError) else type(error).__name__}), flush=True)
        return 1
    page = None
    try:
        page = Page(view, token)
        calendar = page.api("GET", "/api/check/calendar?" + urllib.parse.urlencode(
            {"from": stamp(now), "to": stamp(now + dt.timedelta(hours=26))}))
        calls = calendar["data"].get("items") or [] if calendar["status"] == 200 else []
        up_s = desk_now(page, always_on).get("up_s") if always_on else None
        kind, call_at = due(now, zone, env.get("DESKCHECK_NIGHTLY", "03:00"), calls, up_s)
        if args.force:
            kind = args.force
            starts = sorted(t for t in (parse_time(c.get("at")) for c in calls) if t and t > now)
            call_at = starts[0] if kind == "pre_call" and starts else None
            if kind == "pre_call" and call_at is None:
                print(json.dumps({"note": "no call on the calendar in the next 26 hours: nightly instead"}), flush=True)
                kind = "nightly"
        if not kind:
            print(json.dumps({"due": False, "calls_in_26h": len(calls)}), flush=True)
            return 0
        print(json.dumps({"due": kind, **({"call": stamp(call_at)} if call_at else {}), "calendar": calendar["status"]}), flush=True)
        results = run_steps(page, kind, call_at, always_on)
        if any(r["result"] == "failed" for r in results):
            sent = page.api("POST", "/api/check/report", {"key": report_key(kind, call_at, now), "text": report_text(kind, call_at, results, zone)})
            print(json.dumps({"reported": sent["status"]}), flush=True)
            return 1
        return 0
    except CheckError as error:
        print(json.dumps({"step": "view", "result": "failed", "why": str(error)}), flush=True)
        return 1
    finally:
        if page is not None:
            page.close()


if __name__ == "__main__":
    sys.exit(main())
