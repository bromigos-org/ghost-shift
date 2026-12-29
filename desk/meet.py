#!/usr/bin/env python3
"""VECTOR in the call (docs/desk.md, "In the call"): the desk's own Chrome
joins a Google Meet as VECTOR's own Workspace seat, presents the desk's
screen with Meet's Present button, and reads the call's captions and chat.

It drives the Chrome people already see on the desk with Playwright, from
the media kit, through deskd: Chrome opens no debugging port, and deskd hands
its own helpers the address of its DevTools (DESK_DEVTOOLS, a WebSocket only
deskd's user may open; desk/devtools.py). It joins honestly: signed in
as the seat, by its own name, invited on the event (so Meet admits it
without a knock); it never hides that it is automated, never changes its
name, and never tries to get past Meet's screening. When something is not
as expected it stops and says so: it never loops.

    meet.py <meeting url>

How a join ends, typed (`done`'s `why`; docs/desk.md, "How a join ends"):
`signed_out` (the seat is not signed in), `meeting_requires_sign_in` (Meet
lets only accounts it accepts into this call, and the seat is not one),
`knocking_disabled` (nobody may ask to join, and the seat is not invited),
`denied` (a host declined), `lobby_timeout` (nobody let it in within
LOBBY_SECONDS), `removed`, `page_unknown` (Meet's page is not one it knows),
and `ended` or `left`. While it knocks, its state is `waiting_in_lobby`. Every
outcome but `ended` and `left` saves a screenshot of Meet's page into
DESK_MEET_SHOTS (the call's own artifacts, through deskd: never in a log or a
chat), and its `done` names the file (`shot`), never its contents.

Commands on stdin, one JSON object per line: {"chat": text}, {"present":
true|false}, {"mute": true|false}, {"captions": true}, {"leave": true}.
Events on stdout, one JSON object per line: {"event": "state", "state",
"say"}, {"event": "caption", "speaker", "text"}, {"event": "chat",
"sender", "text"}, {"event": "participants", "names": [...], "readable": bool,
"seen": {"people", "named", "count", "panel"}} (on joining, each time who is in
the call changes, read again every second as a net; `readable` false when
anyone in it has no name, or it is shorter than Meet's own count; `seen` is
numbers alone, for the desk's log), {"event": "done", "why", "say", "shot"?}.

`seat_from_tabs` reads whether VECTOR's seat is signed in from the desk's
Chrome tabs alone (no page is opened or touched): the sign-in desk
(`bromigos desk sign-in`, docs/desk.md "Signing the seat in") opens SEAT_URL,
the seat's Google Account page; Google sends a signed-out seat to its sign-in
and back to that page once the person at the wheel has signed it in.

The page's words it looks for are Meet's English labels (the seat's
language is English); a stand-in page with the same labels is
desk/standin/meet.html, and shell/tests/test_meet.py runs this against it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse

# deskd's DevTools for its helpers (desk/devtools.py): set by deskd in their environment.
CDP = os.environ.get("DESK_DEVTOOLS", "")
LOBBY_SECONDS = 600          # how long it waits to be let in
CHANGED_SECONDS = 45         # how long a step may find nothing it knows before it says the page changed

# Meet's own words, by what they mean. Several per meaning: Meet words a few
# of them differently over time and by edition.
# "Join now" may carry more words when Meet puts a warning on it (2026-12-17:
# no camera on the desk), never "Other ways to join".
JOIN_NOW = re.compile(r"^(Join now\b.*|Join)$")
ASK_TO_JOIN = re.compile(r"^Ask to join$")
SIGN_IN = re.compile(r"^Sign in$")
MIC_OFF = re.compile(r"^Turn off microphone")
CAM_OFF = re.compile(r"^Turn off camera")
MIC_ON = re.compile(r"^Turn on microphone")
PRESENT = re.compile(r"^(Present now|Share screen)")
STOP_PRESENTING = re.compile(r"^(Stop presenting|You are presenting)")
CAPTIONS_ON = re.compile(r"^Turn on captions")
CHAT = re.compile(r"^Chat with everyone")
LEAVE = re.compile(r"^Leave call")
WAITING = re.compile(r"(Asking to be let in|Please wait until a meeting host brings you into the call|You'll join the call when someone lets you in)", re.I)
DENIED = re.compile(r"(denied your request to join|Your request to join was declined|You've been denied)", re.I)
# Meet's own lobby timeout: nobody answered the knock.
NO_ANSWER = re.compile(r"No one responded to your request", re.I)
# Nobody may knock on this call (the host turned "Ask to join" off, or the
# call is invite-only), so only an invited seat gets in.
KNOCKING_OFF = re.compile(r"(can't ask to join|cannot ask to join|asking to join (is|has been) (turned off|disabled)|"
                          r"No one can (ask to )?join this call|isn't letting anyone ask to join)", re.I)
# Meet lets only accounts it accepts into this call (the organiser's
# organisation, or invited guests), and the seat is signed in as another.
REQUIRES_SIGN_IN = re.compile(r"(You can't join this (video )?call|Only (people|users) (in|from|with) .{1,80} can join|"
                              r"Sign in with (a|an|your) .{1,60} account to join|To join, sign in)", re.I)
REMOVED = re.compile(r"(You've been removed from the meeting|removed you from the meeting)", re.I)
ENDED = re.compile(r"(You left the meeting|The call has ended|This meeting has ended|You've left the call)", re.I)
IN_CALL = re.compile(r"^Leave call")

# How a join ended, in one plain sentence each, with the one next step
# (docs/desk.md, "How a join ends"). Said in the desk's chat and on the
# call's session.
SAYS = {
    "signed_out": "VECTOR's Google seat is signed out on the desk, so it can't join. An owner signs it in once: "
                  "bromigos desk sign-in, or the live view's wheel.",
    "meeting_requires_sign_in": "Meet lets only accounts it accepts into this call, and VECTOR's seat isn't one. "
                                "The organiser adds VECTOR's seat to the calendar event, then starts it again.",
    "knocking_disabled": "This call doesn't let anyone ask to join, and VECTOR's seat isn't invited. "
                         "The organiser adds VECTOR's seat to the calendar event (it then joins without asking), then starts it again.",
    "denied": "A host declined VECTOR's request to join. To have it in: start it again and admit VECTOR from the People panel, "
              "or add its seat to the calendar event.",
    "lobby_timeout": "VECTOR waited ten minutes in the lobby and nobody let it in, so it stopped asking. "
                     "Start it again and admit VECTOR from the People panel.",
    "removed": "Someone removed VECTOR from the call. It does not join again by itself.",
    "page_unknown": "Meet's page was not one VECTOR knows, so it stopped rather than guess; a picture of the page is kept with the call.",
    "ended": "The call has ended.",
    "left": "VECTOR left the call.",
}
OUTCOMES = tuple(SAYS)

# The seat's sign-in (the sign-in desk): the Google Account page, which a
# signed-out seat is sent away from, to Google's sign-in, and back to once
# signed in. Google's own address, no account named.
SEAT_URL = "https://myaccount.google.com/"
_SEAT_SIGNED_IN = re.compile(r"https://myaccount\.google\.com(/[^\s]*)?")
_SEAT_SIGNING_IN = re.compile(r"https://accounts\.google\.com/[^\s]*")
# Where Google sends a browser with no account from there (seen on 2026-12-23).
_SEAT_ABOUT = re.compile(r"https://www\.google\.com/(?:intl/[^/\s]{1,20}/)?account/about(?:[/?#][^\s]*)?")

# Meet's People button, which opens the full list of who is in the call.
PEOPLE = re.compile(r"^(People|Show everyone)\b", re.I)
PEOPLE_SHORT_SECONDS = 4     # the tiles leave someone out this long: open the People panel
PEOPLE_AGAIN_SECONDS = 30    # and not again for this long

# Reads who is in the call, the captions and the chat as they appear, in the
# page, and hands each to Python. How Meet builds these parts, as three public
# readers of its page found them in live calls (November and December 2026):
#   * a person is an element with `data-participant-id` (their tile, or their
#     row in the People panel). Their name is in a `notranslate` element; the
#     icons beside it have that class too. `data-self-name` is on the tile of
#     whoever looks at the page, so on VECTOR's alone.
#   * how many are in the call is the text of the People button ("People5"),
#     which has no label of its own.
#   * the region labelled "Captions" holds one block for each turn: the
#     speaker's picture, their name, then their words, which grow.
#   * a chat message has `data-message-id`; its sender and time stand once
#     above a run of messages, and VECTOR's own have the time alone.
# Until 2026-12-26 this looked for marks only our stand-in page had. On Meet's
# own page it found nobody, or VECTOR alone and called that the whole list.
OBSERVER = r"""
(() => {
  if (window.__vectorWatch) return;
  if (!document.body) { document.addEventListener('DOMContentLoaded', () => window.__vectorStart && window.__vectorStart()); }
  const CAPTION_STILL = 1200, CAPTION_LONG = 700, SHORT_STILL = 2000, BETWEEN_SCANS = 200;
  const ICON = 'i, .google-material-icons, .google-symbols, .material-icons';
  const send = (kind, who, text) => { try { window.vectorEvent(JSON.stringify({kind, who, text})); } catch (e) {} };
  const tidy = (text) => (text || '').replace(/\s+/g, ' ').trim();
  const label = (node) => tidy(node.getAttribute('aria-label'));
  // The pieces of text under a node, in order, without those of the elements `skip` matches.
  const pieces = (node, skip) => {
    if (node.nodeType === 3) return tidy(node.textContent) ? [tidy(node.textContent)] : [];
    if (node.nodeType !== 1 || (skip && node.matches(skip))) return [];
    return [...node.childNodes].flatMap((child) => pieces(child, skip));
  };

  // ---- who is in the call
  const CONTROL = [/^(?:un)?pin (.+) (?:to|from) your main screen$/i, /^more options for (.+)$/i];
  const SHARED = /^(.+?)(?:['\u2019]s presentation| ?\(presentation\)|(?<=^your) presentation)$/i;
  // A name that shows nothing (spaces, zero-width and filler characters) is still a person's.
  const shows = (name) => /[\p{L}\p{N}\p{P}\p{S}]/u.test(name.replace(/[\u115f\u1160\u3164\uffa0\u2800]/g, ''));
  let ownName = '';      // VECTOR's own name as Meet has it, kept while its People panel hides the mark
  const controlled = (node) => {
    for (const part of [node, ...node.querySelectorAll('[aria-label]')])
      for (const words of CONTROL) { const found = words.exec(label(part)); if (found) return found[1].trim(); }
    return '';
  };
  const named = (node) => {
    for (const part of node.querySelectorAll('.notranslate')) {
      const text = part.closest(ICON) ? '' : tidy(part.textContent);
      if (text && !/^[a-z0-9]+(?:_[a-z0-9]+)+$/.test(text)) return text;    // "mic_off": an icon's own name
    }
    return controlled(node) || (node.getAttribute('role') === 'listitem' ? label(node) : '');
  };
  const counted = () => {
    for (const button of document.querySelectorAll('button, [role="button"]')) {
      const text = tidy(button.textContent), said = label(button);
      if (!/^(?:people|show everyone)\b/i.test(said) && !/^(?:people\s*)+\d{1,4}$/i.test(text)) continue;
      const numbers = new Set((text + ' ' + said).match(/\d{1,4}/g) || []);
      if (numbers.size === 1) return Number([...numbers][0]);
    }
    return null;
  };
  const people = () => {
    const panel = [...document.querySelectorAll('[aria-label="Participants" i] [role="listitem"]')].filter((row) => row.checkVisibility());
    // A closed panel's rows may be old: they fill no gap among the tiles.
    const nodes = panel.length ? panel : [...document.querySelectorAll('[data-participant-id]')].filter((tile) => !tile.closest('[aria-label="Participants" i]'));
    const presenting = [...document.querySelectorAll('button, [role="button"]')].some((button) =>
      (/^stop presenting/i.test(label(button)) || /^stop presenting/i.test(tidy(button.textContent))) && button.checkVisibility());
    const found = new Map();
    nodes.forEach((node, n) => {
      const inner = node.querySelector('[data-participant-id]');
      const id = node.getAttribute('data-participant-id') || (inner && inner.getAttribute('data-participant-id')) || 'row ' + n;
      const one = found.get(id) || {name: '', self: false, shares: ''};
      const mark = node.matches('[data-self-name]') ? node : node.querySelector('[data-self-name]');
      const name = named(node), shares = SHARED.exec(controlled(node)) || SHARED.exec(name);
      if (mark) { one.self = true; ownName = tidy(mark.getAttribute('data-self-name')) || tidy(mark.textContent) || ownName; }
      one.shares = one.shares || (shares ? shares[1].trim() : '');
      // VECTOR's own shared screen may carry no name at all.
      if (!name && !one.shares && presenting && [...node.querySelectorAll('[aria-label]')].some((part) => /\bpresentation\b/i.test(label(part)))) one.shares = 'You';
      one.name = one.name || name;
      found.set(id, one);
    });
    const all = [...found.values()], own = all.filter((one) => one.self && !one.shares);
    // The mark of the own tile on more than one person: it no longer says which is VECTOR's, so everyone goes by name.
    if (own.length === 1) own[0].name = 'You';
    const persons = all.filter((one) => !one.shares);
    // 'You' is VECTOR's alone, and a name that shows nothing names nobody: such a person goes out under a name no list has.
    for (const one of persons.filter((some) => some.name && some !== (own.length === 1 && own[0]))) {
      if (!shows(one.name)) one.name = 'Somebody with no visible name';
      else if (own.length === 1 && /^you$/i.test(tidy(one.name.replace(/[\p{C}\p{Default_Ignorable_Code_Point}]/gu, '')))) one.name = 'You (another person)';
    }
    const names = persons.map((one) => one.name).filter(Boolean);
    // A shared screen is a tile Meet counts. Whoever presents it has one of their own, so it names nobody new.
    let mine = 0;
    for (const one of all.filter((some) => some.shares)) {
      if (one.shares === ownName || /^you(?:rs?)?$/i.test(one.shares)) mine += 1;
      else if (!names.includes(one.shares)) names.push(one.shares);
    }
    // VECTOR has one screen, and only while it presents: any other that says it is VECTOR's is somebody by that name.
    const count = counted(), whole = persons.length > 0 && persons.every((one) => one.name) && mine <= (presenting ? 1 : 0);
    // With no number from Meet, only its full list will do.
    const readable = whole && (count === null ? panel.length > 0 : all.length >= count);
    return {names: names.sort(), readable, seen: {people: all.length, named: all.filter((one) => one.name || one.shares).length, count, panel: panel.length > 0}};
  };
  let told = '', clean = false, shortSince = 0;
  const who = () => {
    if (![...document.querySelectorAll('[aria-label^="Leave call" i]')].some((button) => button.checkVisibility())) return;
    const now = people();
    // Meet draws its tiles again as people come and the screen changes: a list that was whole a moment ago has two seconds.
    if (now.readable) shortSince = 0;
    else if (clean) { shortSince = shortSince || Date.now(); if (Date.now() - shortSince < SHORT_STILL) return; }
    const key = JSON.stringify(now);
    if (key === told) return;
    told = key; clean = now.readable;
    send('participants', now.readable ? 'readable' : '', JSON.stringify({names: now.names, seen: now.seen}));
  };

  // ---- what is said: a turn's words are handed on once they have stood still
  const turns = new Map();
  const say = (turn) => {
    if (turn.text === turn.said || turn.text.length <= turn.from) return;
    send('caption', turn.who, turn.text.slice(turn.from).trim());
    turn.said = turn.text;
    if (turn.text.length - turn.from > CAPTION_LONG) turn.from = turn.text.length;
  };
  const captions = () => {
    const region = document.querySelector('[role="region"][aria-label="Captions" i]');
    const here = new Set();
    for (const picture of region ? region.querySelectorAll('img') : []) {
      let block = picture.parentElement, words = [];
      for (; block && block !== region; block = block.parentElement) {
        if (block.querySelectorAll('img').length > 1) { words = []; break; }     // past this turn: it has no words yet
        words = pieces(block, 'button, [role="button"], [role="combobox"], ' + ICON);
        if (words.length > 1) break;
      }
      if (words.length < 2) continue;
      const turn = turns.get(picture) || {who: words[0], text: '', said: '', from: 0, at: 0};
      const text = words.slice(1).join(' ');
      if (text !== turn.text) { turn.text = text; turn.at = Date.now(); turn.from = Math.min(turn.from, text.length); }
      else if (Date.now() - turn.at >= CAPTION_STILL) say(turn);
      turns.set(picture, turn); here.add(picture);
    }
    for (const [picture, turn] of turns) if (!here.has(picture)) { say(turn); turns.delete(picture); }
  };

  // ---- the chat
  const TIME = /\b\d{1,2}:\d{2}(?:\s*[ap]\.?m\.?)?/gi;
  const read = new Set();
  const chat = () => {
    for (const message of document.querySelectorAll('[data-message-id]')) {
      const id = message.getAttribute('data-message-id');
      if (read.has(id) || message.parentElement.closest('[data-message-id]')) continue;
      const text = pieces(message, 'button, [role="button"], ' + ICON).join(' ');
      if (!text) continue;                     // drawn before its words: read once they are there
      read.add(id);
      let above = message.parentElement, head = '';
      for (let level = 0; above && level < 4 && !head; level += 1, above = above.parentElement) head = pieces(above, '[data-message-id], button, [role="button"], ' + ICON).join(' ');
      // One time, so one sender's run: the name before it, or none on VECTOR's own. Anything else names nobody.
      const times = head.match(TIME) || [];
      send('chat', times.length === 1 ? tidy(head.slice(0, head.indexOf(times[0]))) || 'VECTOR' : '', text);
    }
  };

  let waiting = false;
  const scan = () => { waiting = false; for (const part of [who, captions, chat]) { try { part(); } catch (e) {} } };
  window.__vectorStart = () => {
    if (window.__vectorWatch || !document.body) return;
    window.__vectorWatch = true;
    new MutationObserver(() => { if (!waiting) { waiting = true; setTimeout(scan, BETWEEN_SCANS); } })
      .observe(document.body, {subtree: true, childList: true, characterData: true});
    // A net under the observer: everything is read again every second.
    setInterval(scan, 1000);
    scan();
  };
  window.__vectorStart();
})();
"""


def seat_from_tabs(tabs) -> str:
    """Where VECTOR's seat stands, from the desk's Chrome tabs (DevTools'
    /json/list): `signed_in` when a page is on the Google Account page,
    `signing_in` while one is on Google's sign-in, else `unknown`."""
    pages = [t for t in tabs or [] if isinstance(t, dict) and t.get("type") == "page" and isinstance(t.get("url"), str)]
    if any(_SEAT_SIGNED_IN.fullmatch(t["url"]) for t in pages):
        return "signed_in"
    if any(_SEAT_SIGNING_IN.fullmatch(t["url"]) for t in pages):
        return "signing_in"
    return "unknown"


def seat_landed(tab) -> str:
    """Where a tab opened on the Account page (SEAT_URL) has come to:
    `signed_in`, `signed_out`, or '' while that can't be told. Chrome lists a
    tab under the address it was given before Google has answered, with no
    title, and its own error page under that address too, titled with the bare
    host. Neither is an answer: read by the address alone, a desk that was
    signed out, or had no way to Google, said "signed in" (2026-12-23)."""
    if not isinstance(tab, dict) or tab.get("type") != "page" or not isinstance(tab.get("url"), str):
        return ""
    title = str(tab.get("title") or "").strip()
    if not title or title.startswith(urllib.parse.urlsplit(tab["url"]).netloc or "//"):
        return ""
    if _SEAT_SIGNED_IN.fullmatch(tab["url"]):
        return "signed_in"
    return "signed_out" if _SEAT_SIGNING_IN.fullmatch(tab["url"]) or _SEAT_ABOUT.fullmatch(tab["url"]) else ""


def emit(**event) -> None:
    print(json.dumps(event), flush=True)


class Meet:
    def __init__(self, page, name: str = "VECTOR"):
        self.page = page
        self.name = name
        self.state = "opening"
        self.presenting = False
        self.last_caption = {}

    # -- the page, by role and words
    def button(self, words: re.Pattern):
        return self.page.get_by_role("button", name=words)

    def visible(self, words: re.Pattern) -> bool:
        try:
            return self.button(words).first.is_visible()
        except Exception:  # noqa: BLE001 - a page in the middle of changing
            return False

    def text_seen(self, pattern: re.Pattern) -> bool:
        try:
            return bool(pattern.search(self.page.inner_text("body", timeout=2000)))
        except Exception:  # noqa: BLE001
            return False

    def click(self, words: re.Pattern) -> bool:
        if not self.visible(words):
            return False
        self.button(words).first.click(timeout=5000)
        return True

    def set_state(self, state: str, say: str) -> None:
        self.state = state
        emit(event="state", state=state, say=say)

    def done(self, why: str, say: str, shots: str = "") -> int:
        """The join's end, typed. Every end but `ended` and `left` keeps a
        screenshot of Meet's page in `shots` (the call's artifacts); the
        event names its file, never what it shows."""
        event = {"event": "done", "why": why, "say": say}
        if why not in ("ended", "left") and shots:
            shot = self.shot(shots, why)
            if shot:
                event["shot"] = shot
        emit(**event)
        return 0 if why in ("ended", "left", "test_joined", "test_waiting") else 1

    def shot(self, shots: str, why: str) -> str:
        """A PNG of Meet's page as VECTOR saw it, `meet-<why>.png` in
        `shots`; its name, or '' when the page could not be shot."""
        name = f"meet-{re.sub(r'[^a-z_]', '', why)[:40] or 'page'}.png"
        try:
            os.makedirs(shots, mode=0o700, exist_ok=True)
            self.page.screenshot(path=os.path.join(shots, name), timeout=10000)
        except Exception:  # noqa: BLE001 - a page that has gone: the outcome stands without its picture
            return ""
        return name

    # -- the steps
    def prejoin(self) -> str | None:
        """On Meet's green room: signed in, camera and microphone off, then
        join (invited: at once) or ask (a knock: wait). None, or why not.

        The button is waited for again before it is pressed, within the same
        CHANGED_SECONDS: Meet draws its green room again as the devices
        settle. On NORTHWIND's call of 2026-12-17 (no camera on the desk) it had
        "Join now", then none for a moment, and VECTOR stopped at page_unknown
        seven seconds in instead of pressing it."""
        deadline = time.time() + CHANGED_SECONDS
        why = self.door(deadline)
        if why:
            return why
        self.click(CAM_OFF)       # none on a desk with no camera: nothing to turn off
        self.click(MIC_OFF)
        while True:
            if self.click(JOIN_NOW):
                return None
            if self.click(ASK_TO_JOIN):
                self.set_state("waiting_in_lobby", "VECTOR is waiting in the lobby: a host admits it from the People panel (Admit). "
                                                   "It waits ten minutes at most.")
                return None
            time.sleep(0.5)
            why = self.door(deadline)
            if why:
                return why

    def door(self, deadline: float) -> str | None:
        """Until `deadline`, wait for Meet's join or knock button: None when
        one is there, else why not (`page_unknown` when none came)."""
        while time.time() < deadline:
            if self.visible(JOIN_NOW) or self.visible(ASK_TO_JOIN):
                return None
            if self.visible(SIGN_IN):
                return "signed_out"
            why = self.refused()
            if why:
                return why
            time.sleep(0.5)
        return "page_unknown"

    def refused(self) -> str | None:
        """Why Meet's page says VECTOR may not come in, or None. A host's
        no first, then Meet's own lobby timeout, then knocking off, then a
        call for other accounts."""
        try:
            text = self.page.inner_text("body", timeout=2000)
        except Exception:  # noqa: BLE001 - a page in the middle of changing
            return None
        if DENIED.search(text):
            return "denied"
        if NO_ANSWER.search(text):
            return "lobby_timeout"
        if KNOCKING_OFF.search(text):
            return "knocking_disabled"
        if REQUIRES_SIGN_IN.search(text):
            return "meeting_requires_sign_in"
        return None

    def wait_in(self) -> str | None:
        deadline = time.time() + LOBBY_SECONDS
        quiet_since = time.time()
        while time.time() < deadline:
            if self.visible(IN_CALL):
                return None
            why = self.refused()
            if why:
                return why
            if self.text_seen(WAITING):
                quiet_since = time.time()
            elif time.time() - quiet_since > CHANGED_SECONDS:
                return "page_unknown"
            time.sleep(1)
        return "lobby_timeout"

    def captions(self) -> bool:
        return self.click(CAPTIONS_ON)

    def present(self, on: bool) -> bool:
        if on and not self.presenting:
            if not self.click(PRESENT):
                return False
            # Chrome picks the whole screen by itself (deskd starts it with
            # --auto-select-desktop-capture-source); Meet then says so.
            deadline = time.time() + 15
            while time.time() < deadline:
                if self.visible(STOP_PRESENTING) or self.text_seen(re.compile(r"You are presenting", re.I)):
                    self.presenting = True
                    return True
                time.sleep(0.5)
            return False
        if not on and self.presenting:
            self.presenting = not self.click(STOP_PRESENTING)
            return not self.presenting
        return True

    def chat(self, text: str) -> bool:
        if not self.visible(re.compile(r"^Send a message")):
            self.click(CHAT)
        box = self.page.get_by_role("textbox", name=re.compile(r"Send a message"))
        try:
            box.first.fill(text[:500], timeout=5000)
            box.first.press("Enter")
            return True
        except Exception:  # noqa: BLE001
            return False

    def open_people(self) -> bool:
        """Meet's People panel, whose list has everyone: opened when the tiles
        on screen leave someone out (a big call shows only some of them)."""
        return self.click(PEOPLE)

    def mute(self, on: bool) -> bool:
        return self.click(MIC_OFF) if on else self.click(MIC_ON)


def run(url: str, name: str = "VECTOR", cdp: str = CDP, browser_factory=None, stdin=None, shots: str | None = None,
        test: bool = False) -> int:
    """`test` (the desk doctor's listen-only test join): camera and microphone
    off, past the green room, then leave at once and close the tab; nothing
    presented, written or read (no picture of the page either)."""
    from playwright.sync_api import sync_playwright  # the media kit's
    stdin = stdin or sys.stdin
    shots = os.environ.get("DESK_MEET_SHOTS", "") if shots is None else shots
    commands: list = []
    lock = threading.Lock()

    def read_commands():
        for line in stdin:
            try:
                command = json.loads(line)
            except ValueError:
                continue
            if isinstance(command, dict):
                with lock:
                    commands.append(command)

    threading.Thread(target=read_commands, daemon=True).start()
    with sync_playwright() as p:
        browser = browser_factory(p) if browser_factory else p.chromium.connect_over_cdp(cdp)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()
        meet = Meet(page, name)
        events: list = []
        if not test:
            page.expose_function("vectorEvent", lambda raw: events.append(raw))
            page.add_init_script(OBSERVER)
        meet.set_state("opening", "Opening the call.")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.bring_to_front()
        why = meet.prejoin()
        if why:
            return meet.done(why, SAYS[why], "" if test else shots)
        if test:
            return test_join(meet, page)
        why = meet.wait_in()
        if why:
            return meet.done(why, SAYS[why], shots)
        meet.set_state("in_call", "VECTOR is in the call, microphone off.")
        if meet.captions():
            meet.set_state("in_call", "VECTOR is in the call; captions on.")
        page.evaluate(OBSERVER)
        missing_since = None
        short_since, opened = 0.0, 0.0     # the list of people short since, and when the People panel was opened for it
        while True:
            for raw in events[:]:
                events.remove(raw)
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if item.get("kind") == "caption":
                    emit(event="caption", speaker=item.get("who", "")[:80], text=item.get("text", "")[:1000])
                elif item.get("kind") == "chat":
                    emit(event="chat", sender=item.get("who", "")[:80], text=item.get("text", "")[:2000])
                elif item.get("kind") == "participants":
                    try:
                        said = json.loads(item.get("text") or "{}")
                    except ValueError:
                        said = {}
                    seen = said.get("seen") if isinstance(said.get("seen"), dict) else {}
                    readable = item.get("who") == "readable"
                    short_since = 0.0 if readable or seen.get("panel") else short_since or time.time()
                    emit(event="participants", names=[str(n)[:80] for n in said.get("names") or [] if isinstance(n, str)][:100], readable=readable,
                         seen={k: seen.get(k) for k in ("people", "named", "count", "panel")})
            if short_since and time.time() - short_since > PEOPLE_SHORT_SECONDS and time.time() - opened > PEOPLE_AGAIN_SECONDS:
                opened = time.time()
                meet.open_people()
            with lock:
                pending, commands[:] = commands[:], []
            for command in pending:
                if command.get("leave"):
                    meet.click(LEAVE)
                    return meet.done("left", SAYS["left"])
                if "present" in command:
                    ok = meet.present(bool(command["present"]))
                    meet.set_state("in_call", ("Presenting the desk's screen." if command["present"] else "Stopped presenting.") if ok
                                   else "Meet did not let VECTOR present (its Present button was not found, or the screen was not picked).")
                if "chat" in command:
                    if not meet.chat(str(command["chat"])):
                        meet.set_state("in_call", "VECTOR could not write in the Meet chat (its box was not found).")
                if "mute" in command:
                    meet.mute(bool(command["mute"]))
                if command.get("captions"):
                    meet.captions()
            if meet.visible(IN_CALL):
                # While Meet's Leave button is there, words like "the call has ended" are somebody's, in the chat or the captions.
                missing_since = None
            elif meet.text_seen(REMOVED):
                return meet.done("removed", SAYS["removed"], shots)
            elif meet.text_seen(ENDED):
                return meet.done("ended", SAYS["ended"])
            elif missing_since is None:
                missing_since = time.time()
            elif time.time() - missing_since > CHANGED_SECONDS:
                return meet.done("page_unknown", SAYS["page_unknown"], shots)
            time.sleep(0.5)


TEST_JOIN_SECONDS = 30


def test_join(meet: Meet, page, wait=time.sleep, clock=time.time) -> int:
    """The test join's end: in the meeting (or at its door), leave and close the tab."""
    why = "test_waiting" if meet.state == "waiting" else "page_changed"
    deadline = clock() + TEST_JOIN_SECONDS
    while why == "page_changed" and clock() < deadline:
        if meet.visible(IN_CALL):
            why = "test_joined"
            break
        wait(0.5)
    meet.click(LEAVE)
    try:
        page.close()
    except Exception:  # noqa: BLE001 - the tab may have gone with the call
        pass
    return meet.done(why, {"test_joined": "Joined, listen-only, and left.", "test_waiting": "At the meeting's door; left.",
                           "page_changed": "Meet's call controls did not show; left."}[why])


def main(argv=None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    test = bool(args) and args[0] == "--test"
    if test:
        args.pop(0)
    meeting = r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}(\?[^\s]*)?|http://127\.0\.0\.1:[0-9]+/[^\s]*"
    if len(args) != 1 or not (re.fullmatch(meeting, args[0]) or (test and args[0] == "https://meet.google.com/new")):
        print("usage: meet.py [--test] https://meet.google.com/abc-defg-hij", file=sys.stderr)
        return 2
    return run(args[0], test=test)


if __name__ == "__main__":
    sys.exit(main())
