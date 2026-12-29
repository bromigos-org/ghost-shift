"""The password in a link: `scheme://user:password@host/path`. One rule for
every redactor of the engine (tests/test_link_passwords.py).

`RULE` stands in a redactor's list of patterns like a compiled pattern
(`sub`, `search`, `finditer`). It takes out the password and leaves the
scheme, the host and the path:

  * the user's name stays when it is an ordinary short one (`git`, `nick`,
    `x-access-token`); anything else in its place may be a token
    (`https://TOKEN@host`, `https://TOKEN:x-oauth-basic@host`) and goes too;
  * a password may hold `:`, `/`, `#`, `?` and `@` as they are: it ends at
    the first `@` with a full host after it, else at the last `@`;
  * a link cut off inside its password, at the very end of the text, loses
    what is there of it;
  * a name in the password's place (`${DB_PASS}`, `{grant}`, `<password>`,
    `***`) and a redactor's own marker stay: running it twice changes nothing.

What it can't tell from an ordinary link stays: the rest of a raw password
that starts like a port (`1234/...`), holds a full host after an `@`, or holds
`://`; and what follows an `@` in a password cut off there, where it reads as
a host. More goes than has to where a login's host is one bare word and an `@`
follows in its path (`@db/users/nick@example.com`), and where an address
follows a port with no space between (`https://example.com:443,me@example.com`):
a password can look the same.

The text is walked once, link by link, with patterns that each stop where the
next begins: its time grows with the text's length and no faster. Standard
library only. The broker's image is built from its own folder alone, so
broker/linkpasswords.py is a copy of this file, byte for byte (the test holds
them equal).
"""

from __future__ import annotations

import re

__all__ = ["RULE"]

# `://`, also as JSON escapes it (`:\/\/`). Its scheme is not needed: a piece of a stream may start here.
_LINK = re.compile(r":\\{0,4}/\\{0,4}/")
_SPACE = re.compile(r"\s")
_NAME = r"[A-Za-z_][A-Za-z_.-]{0,60}"
_STAND_IN = (r"(?:\$\{" + _NAME + r"\}|\$[A-Z][A-Z_]{0,60}|\{\{?" + _NAME + r"\}?\}|<" + _NAME + r">|%[sd]|%\(" + _NAME + r"\)s|\*{2,60}|[xX]{2,60}|\.{3}|…"
             r"|\[(?:REDACTED[A-Z_]{0,60}|redacted|masked|token|id|ip|email|number)\])")
_STANDS_IN = re.compile(_STAND_IN)
_USER = re.compile(r"(?:" + _STAND_IN + r"|\$?\{[^{}\s@]{1,80}\}|(?:[A-Za-z0-9-]{1,30}\\{1,2})?(?:[^\s/?#:@\"'`<>\[\]|\\^]|'(?=\w)|(?<=\w)\[\w{1,30}\])*)(?=[:@])")
_WORD = r"[A-Za-z]?[a-z]{0,12}[0-9]{0,4}"
_ORDINARY = re.compile(_WORD + r"(?:[._-]" + _WORD + r")*(?:\[bot\])?")
# An address as the user's name: `nick@example.com:password@host`.
_MAIL_USER = re.compile(r"@[\w.-]{1,255}(?=:)")
_LOGIN_AHEAD = re.compile(r":[^\s/?#]*@")
_PORT = r"(?:[0-9]{1,5}|(?i:port)|\$[a-z_]{1,60}|(?:\$?\{[^{}\s@]{1,80}\}){1,5}|" + _STAND_IN + r")"
_IS_PORT = re.compile(_PORT + r"(?=[/?#'\"`<>\\]|[.,;:!)\]}|&]*$)")
_CLOSED = re.compile(r"[\"'`](?:[+,;:.)\]}&|\\]|$)")          # `"http://localhost:"+port+"/@me"`: the text's own quote
_AT = re.compile(r"@+")
_HOST_ENDS = re.compile(r"[@/?#,;()\[\]{}'\"`<>|&\\]|$")
_FULL_HOST = re.compile(r"(?:localhost|[\w-]+(?:\.[\w-]+)+|[\w-]+(?=:[0-9]))(?::[0-9]{1,5})?")
_HOST_IN_A_LIST = re.compile(r"[\w-]+(?:\.[\w-]+)+[,;&)]")     # `https://example.com,me@example.com`
_BRACKET_HOST = re.compile(r"\[[0-9A-Fa-f:.]{2,45}(?:%[\w.%-]{1,30})?\]|" + _STAND_IN)
_MAY_BE_HOST = re.compile(r"\[|" + _STAND_IN + r"|[\w-]+\.[\w-]|[\w%-]*(?:[:/?#,;)\]}'\"`<>|&\\.…]|$)")
_DIGEST = re.compile(r"sha[0-9]{3}:[0-9a-f]{16}")            # `name:tag@sha256:...`: an image, not a login
_CUT = re.compile(r"(?![0-9]{1,5}(?:\W|$)|%[sd]|\$?\{|<\w)(?=.*\w).*(?<![\"'`])")
_NO_LOGIN = re.compile(r"(?i)(?:^|[^a-z0-9+.-])(?:file|(?P<image>docker|docker-image|oci))$")
_QUERY = re.compile(r"[?&][\w.-]{1,60}=")


def _ordinary(user: str) -> bool:
    return (len(user) <= 20 and _ORDINARY.fullmatch(user) is not None and sum(c.isdigit() for c in user) <= 4) or _STANDS_IN.fullmatch(user) is not None


def _password_end(text: str, start: int, end: int) -> int:
    """Where the `@` after the password is, or -1."""
    last = after_slash = -1
    looked = start          # each stretch is looked through once, however many `@` there are
    for run in _AT.finditer(text, start, end):
        at = run.end() - 1
        if _DIGEST.match(text, at + 1, end):
            continue
        stop = _HOST_ENDS.search(text, at + 1, end).start()
        if text[stop:stop + 1] == "@" and stop < end:
            continue
        in_a_path = at > start and text[at - 1] == "/"     # `/@name`; but a password may end in `/` too, before a full host
        if last >= 0 and _QUERY.search(text, looked, at):   # `@db/name?to=me@example.com`: that one is the query's
            return last
        looked = at
        if _BRACKET_HOST.match(text, at + 1, end):
            return at
        if _FULL_HOST.fullmatch(text[at + 1:stop].rstrip(".:!")):
            return at
        if in_a_path:
            after_slash = at
        else:
            last = at
    return last if last >= 0 else after_slash


def _secret(text: str, slashes, end: int):
    """(from, to) of what goes in the link whose `://` is `slashes`, or None."""
    start = slashes.end()
    scheme = _NO_LOGIN.search(text[max(0, slashes.start() - 14):slashes.start()])
    if scheme and not scheme["image"]:
        return None
    found = _USER.match(text, start, end)
    if not found:
        return None
    colon = found.end()
    if text[colon] == "@":
        mail = _MAIL_USER.match(text, colon, end)
        # `ssh://git@github.com:org/repo@v1` is a path; anywhere else no path starts at a colon.
        if not mail or _IS_PORT.match(text, mail.end() + 1, end) or (text[start - 6:start - 3].lower() == "ssh" and not _LOGIN_AHEAD.match(text, mail.end(), end)):
            alone = text[start:colon]
            return None if _ordinary(alone) or _HOST_IN_A_LIST.match(alone) or _DIGEST.match(text, colon + 1, end) else (start, colon)
        colon = mail.end()
    user, value = text[start:colon], colon + 1
    if value >= end or _CLOSED.match(text, value, end) or _IS_PORT.match(text, value, end) or _HOST_IN_A_LIST.match(user):
        return None
    at = _password_end(text, value, end)
    if at < 0:
        if end < len(text) or scheme or not _CUT.fullmatch(text, value, end):
            return None
        at = end
    elif end == len(text) and not _MAY_BE_HOST.match(text, at + 1, end):     # cut off after an `@` of the password's own
        at = end
    if not _ordinary(user):
        return start, at
    return None if at == value or _STANDS_IN.fullmatch(text, value, at) else (value, at)


class _Found:
    """One link's login, exactly as it stands: `group()`, as a match's; and
    `after`, what follows its `@`: the host and the rest of the link."""

    def __init__(self, text: str, start: int, secret: tuple, end: int):
        self.secret, self._whole = secret, text[start:secret[1] + 1]
        self.after = text[secret[1] + 1:end]

    def group(self, _number: int = 0) -> str:
        return self._whole


class _Rule:
    def finditer(self, text: str):
        links = list(_LINK.finditer(text))
        for number, link in enumerate(links):
            most = links[number + 1].start() if number + 1 < len(links) else len(text)
            space = _SPACE.search(text, link.end(), most)
            end = space.start() if space else most
            secret = _secret(text, link, end)
            if secret:
                yield _Found(text, link.end(), secret, end)

    def search(self, text: str):
        return next(self.finditer(text), None)

    def sub(self, marker: str, text: str) -> str:
        out, done = [], 0
        for found in self.finditer(text):
            start, end = found.secret
            out += [text[done:start], marker]
            done = end
        return "".join(out) + text[done:]


RULE = _Rule()
