"""Masks a log of the lab before anyone who is not in it reads it
(docs/lab-reads.md, "Masking a log").

One implementation, run twice: by `lab-read`, the small server that reads the
log, before a line leaves it (its chart carries this file, `scrub.py` and
`linkpasswords.py` beside it, by hash), and by the account broker on what arrives. The second
run finds nothing the first has not.

`mask(text)` gives the text and how many things were taken out, in this order:

  1. terminal control sequences and control characters; and a line break
     that JSON wrote as `\\n` becomes a sign for one, and a tab a space, so what
     follows is read as the word it is;
  2. a private key, and one cut in half: an end marker without its start takes
     every line before it, a start without its end every line after it;
  3. every credential shape `scrub.py` knows, and the whole of a quoted value
     under a name such as `password`, spaces and all; and of the lines of code
     a Python traceback quotes, everything from the first quote;
  4. the query of a URL or of a request line, e-mail addresses, Matrix ids,
     and IP and hardware addresses;
  5. a line that is nothing but one run, from 8 characters on, of the
     characters a key is written in; and a run that touches the start or the
     end of the text, where a key may be cut, whatever its length;
  6. a run of 20 or more of them with a digit and a letter. Names and paths
     stay: `_plain` says which. A piece of hex, 40 or more or 12 or more with
     a digit, keeps its first 8, in a name or a path too. A forge's token is
     40 hex like a commit, so a commit is masked, and 8 are enough to know it.

`cut(text)` then keeps what fits: the last lines, each at most LINE_CHARS.
`again(lines)` is the broker's run over what `cut` gave.

A pattern cannot know every secret. The first wall is which logs are read at
all. Standard library only.
"""

from __future__ import annotations

import base64
import re

try:
    from . import scrub
except ImportError:             # beside this file, in the server's chart and the broker's image
    import scrub

__all__ = ["mask", "cut", "again", "LINE_CHARS", "MAX_LINES", "MAX_BYTES"]

LINE_CHARS = 500
MAX_LINES = 200
MAX_BYTES = 16 * 1024
# A longer line is not read for patterns: it is left out whole, and said so.
LONG_LINE = 16 * 1024
LEFT_OUT = "[a line of {} characters, left out]"
CUT = " [cut]"
PASSES = 10
LINKS = scrub.linkpasswords.RULE
MASKED = "[REDACTED]"       # as scrub.py writes it, so its own patterns leave it alone

_KEY = "[A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_KEY_HEAD = re.compile(rf"-----BEGIN {_KEY}[\s\S]*?(?:-----END {_KEY}|\Z)")
_KEY_TAIL = re.compile(rf"\A[\s\S]*-----END {_KEY}")
_BREAK = re.compile(r"(?<!\\)\\+([nrt])")
NEW_LINE = " \u23ce"          # what a line break that was written as `\\n` becomes; one mark for each backslash, so for how deep it was quoted
_LINES = re.compile(r"(\n| ?\u23ce+)")
# A line of a Python traceback: a frame's head, a line of its code. An exception group's have a `|` before them.
_FRAME = re.compile(r"""File \\{0,8}"[^"\n]{1,400}", line [0-9]+""")
_CODE_LINE = re.compile(r"[ \t]{0,40}(?:\|[ \t]?){0,20} {3}")
_LEFT_OF_CODE = re.compile(r"""[ \t]|[^:"'{]{0,400}[(=\[,]""")      # a first line that may be what is left of a line of code
# A line of code as one of a list of lines: from its first quote to the end of that item.
_ITEM = re.compile(r"""(["'])([ \t|]{0,60} {4}(?:(?!\1)[^"'\\\n]){0,400})(?:\\{1,8}["']|(?!\1)["'])(?:\\.|(?!\1)[^\\\n])*""")
_QUOTE = re.compile(r"""\\{0,8}["']""")
# A value in quotes right after a name that says secret, to its closing quote (never one with a letter right after it: `don't`). To the end of the line when none is near, when it
# closes on a later line (that quote may be another entry's), when it has a backslash (what ends it then depends on who wrote it),
# or when the quotes are themselves inside a quoted text (`\\"`), where the closing one cannot be told.
_NAME = rf"(?:{scrub._NAMES}|passphrase|(?:api|access|secret|private|signing|encryption|auth|client) keys?|(?<=[$`{{])(?-i:PASS)(?![a-z])|(?<![a-z])(?-i:PASS)(?=[ \t]{{1,8}}\\{{0,8}}[\"'`])|authorization|(?<=_)pass(?:wd)?(?![a-z])|(?<![a-z])pass(?=\s*=|\\{{0,8}}[\"']\s*[:=]|\s{{0,8}}:\s{{0,8}}\\{{0,8}}[\"'`]))(?:[_.-](?:key|token|value|id))?"
_NAMED = rf"({_NAME}(?:\\{{0,8}}[\"'])?\s{{0,40}}[:=]\s{{0,40}}[bru]{{0,2}})"
# In three quotes: to the three that close it, or to the end of what there is.
_TRIPLE = re.compile(rf"""(?i){_NAMED}(\"{{3}}|'{{3}})(?:(?!\2)[\s\S]){{0,4096}}(?:\2)?""")
_QUOTED = re.compile(rf"""(?i){_NAMED}(["'])(?:(?:\2\2|\2(?=\w)|(?!\2)[^\n\\]){{0,1024}}\2|(?:\\[\s\S]|(?!\2)[^\\]){{0,1024}}\2[^\n]*|[^\n]*)""")
_NESTED = re.compile(rf"""(?i){_NAMED}(\\{{1,8}}["'])[^\n]+""")
# In a line of code (`x["password"] = f"..."`, `password: str = "..."`, `getenv("PASSWORD", "...")`) whatever stands between: from the quote to the end of the line.
_REST = r"""(?:(["'`\u2019\u201d])(?!\[REDACTED\](?:["'`]|$))[^\n]+|(\\{1,8}["'])(?!\[REDACTED\])(?:[^\n"\\]|\\.)+)"""
_CODE = re.compile(rf"""(?im)({_NAME}(?:(?:[^\w\n=:,-][^\n=:,]{{0,40}}?)?[:=]|\\{{0,8}}["'],)(?:[^\n"',\\]{{0,40}}[\s(\[{{=:])?[bruf]{{0,2}}){_REST}""")
# In a sentence (`password "..." is wrong`): to the end of the line, or, where the quotes are inside a quoted text, to the end of that text.
_SAID = re.compile(rf"""(?im)({_NAME}(?:\\{{0,8}}["'`])?[ \t(](?:[^\n"'\\]{{0,40}}[ \t(])?){_REST}""")
# Anything a person quoted after such a name, however they wrote it (`password: **"..."**`, `"..." to "..."`): from the first
# quote to the end of the line, or, in a line of JSON, to the end of that one text of it.
_QUOTED_LATER = re.compile(rf"""(?i)({_NAME}[^\n]{{0,120}}?(?<![\w\]\\])[bruf]{{0,2}}\\{{0,8}}["'`])(?!\\{{0,8}}["'`]|\[REDACTED\])[^\n]+""")
# One word in quotes that the sentence then calls such a name (`"..." as the default password`); in the next one too when it has more than letters.
_QUOTED_BEFORE = re.compile(rf"""(?i)(?!(?:(?<=[{{,])|(?<=[{{,] ))["'][\w.-]{{4,256}}["']\s{{0,8}}:)(\\{{0,8}}(["'`]))(?:(?=[^\s"'`]{{0,256}}[0-9!@#$%^&*+=~])(?:(?!\2)\S){{2,256}}\1(?=[^\n]{{1,60}}{_NAME})|(?:(?!\2)\S){{4,256}}\1(?=(?:[^\n;!?]|[;!?](?!\s)){{1,60}}{_NAME}))""")
# Such a name's value with no quotes, where scrub.py does not know the name (`GIT_PASS=...`).
_BARE = re.compile(r"""(?i)((?:(?<=_)pass\s{0,8}[:=]|(?<![a-z])pass\s{0,8}=|passphrase\s{0,8}[:=])\s{0,8})(?!\[REDACTED\])[^\s"'`\\][^\s"\\]*""")
# A line that is JSON: an object, or a list of them or of texts, after a time in brackets too. `[time] a sentence` is a sentence.
_JSON = re.compile(r"""\s{0,40}(?:\[[^\]\n"{]{0,64}\]\s{0,8})?(?:\{\s{0,8}["}]|\[\s{0,8}["{\[])""")
_WHOLE = re.compile(r"[^\n]+")
_TEXT = re.compile(r'(?<!\\)"(?:[^"\\\n]|\\.){0,16384}"')
# A character as JSON or Python writes it (`\u2019`, `\xa0`): read as the character, so a shape beside it is seen.
_WRITTEN = re.compile(r"\\{1,8}(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|U([0-9a-fA-F]{8}))")
_COLOUR = re.compile(r"(?i)\\{1,8}(?:u001b|x1b|033)\[[0-9;?]{0,32}[a-z]")      # a terminal's code, written so too
# The quotes a person's editor writes. The closing single one stays: as `'` it would end a value at an apostrophe.
_CURLY = {0x2018: "'", **dict.fromkeys((0x201c, 0x201d, 0x201e, 0xab, 0xbb), '"')}
_CURLY_IN_JSON = {number: '\\"' if quote == '"' else quote for number, quote in _CURLY.items()}        # a bare one would end the text it stands in
# The same after a flag of a command, in quotes or not; and a URL's user and password, whichever of them is there.
_VALUE = r"""(?:[bru]{0,2}\\{1,8}["'][^\n]*|"[^\n"\\]{0,1024}"|'[^\n'\\]{0,1024}'|[^\s"']\S*|["'][^\n]*)"""
_NEXT = r"""(?:\\{0,8}["'][ \t]{0,8},[ \t]{0,8}|[ \t]{1,8})"""       # the next word of a command, or of a list of its words
_FLAG = re.compile(rf"(?i)((?<![\w-])--?(?:[a-z0-9]{{1,20}}[_-]){{0,4}}(?:{scrub._NAMES}|passphrase){_NEXT})(?!-){_VALUE}")
_CURL = re.compile(rf"((?<![\w-])(?:-u|--user|--proxy-user|-b|--cookie|-H|--header){_NEXT}){_VALUE}|((?<![\w-])-u)(?=[^\s:-][^\s:]*:)\S+")
# To the last `@` before the path (a password may have one), or, where a text was cut before it, all of a `name:password` that is no host's name and port.
_USERINFO = re.compile(r"""(?<=://)(?:[^/\s\"]{1,600}@|(?!\[)[^/\s\"'@:?#]{0,120}:(?![0-9]{1,5}(?:[\\/"'`?#,;:)\]}>]|\.?(?:\s|$)))[^\s"]{1,300})""")
_PORT = re.compile(r"(?i)(nonnumeric port: )[^\n]+")       # what http.client says of an address whose password has a `:` or a `/`: the rest of it
# A credential by how it begins, however little of it a program kept (scrub.py has the whole ones).
_BEGUN = re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_|glpat-|xox[a-z]-|hv[sb]\.|A[KS]IA(?=[A-Z0-9]{4})|AIza|[sr]k_(?:live|test)_|npm_(?=[a-z]{0,40}[A-Z0-9])|eyJ|sk-(?=[A-Za-z0-9_-]{4}))[A-Za-z0-9_.=/+-]+")
# HTTP's own way to send a name and a password, however short (scrub.py has the longer ones).
_BASIC = re.compile(r"(?i)\b(basic(?:\s|%20|\+){1,8})([a-z0-9+/_-]{2,}={0,2})")
_TOKEN = re.compile(r"[^\s\"<>]+")
_EMAIL = re.compile(r"""(?i)(?<=<)[^<>\s@]{1,64}@[^<>\s]{1,253}(?=>)|(?:(?:[a-z0-9._%+'&!$*~^-]|[^\x00-\x7f\s\u2010-\u203a\u2300-\u23ff]){1,64}(?:\[bot\])?|"[^"\n]{1,64}")(?:@|%40)(?:(?:[a-z0-9-]|[^\x00-\x7f\s\u2010-\u203a\u2300-\u23ff]){1,63}(?:\.(?:[a-z0-9-]|[^\x00-\x7f\s\u2010-\u203a\u2300-\u23ff]){1,63})+|[a-z0-9.-]{0,120}\(none\)|\[[0-9a-f:.]{2,45}\]"""
                    # A machine's own name; never a version (`checkout@v4`), a digest, or the middle of a Matrix id.
                    r"""|(?!v?[0-9]{1,8}(?![a-z0-9-])|sha(?:256|384|512):[0-9a-f]{6,}(?![a-z0-9.-]))[a-z0-9][a-z0-9-]{0,62}(?![a-z0-9-]|(?::|%3a)(?![0-9]{1,5}(?![\w.-]))[a-z0-9\[]))""")
_HOST = r"[a-z0-9][a-z0-9-]{0,62}"
# A character of a Matrix name: newer ones hold nearly any, as it is or percent-encoded (never this module's own line mark, nor a double quote of a sentence).
_CHAR = r"""(?:[^\s:%"<>\\\x00-\x1f\u201c\u201d\u23ce]|%(?!3a|[01]|2[02]|7f)[0-9a-f]{2}|%(?![0-9a-f]{2}))"""
_LOCAL = rf"{_CHAR}{{0,254}}(?::|%3a)"
_MATRIX = re.compile(rf"(?i)(?:@|%40)(?!sha(?:256|384|512):[0-9a-f]{{6,}}(?![a-z0-9.-])){_CHAR}{_LOCAL}(?:{_HOST}(?:\.{_HOST}){{0,8}}|\[[0-9a-f:.]{{2,45}}\])"
                     rf"|(?:!|%21)[a-z0-9]{_LOCAL}(?:{_HOST}(?:\.{_HOST}){{0,8}}|\[[0-9a-f:.]{{2,45}}\])"
                     r"|(?:!|%21)[a-z0-9_-]{20,}|(?:\$|%24)[a-z0-9_/+-]{40,}"            # a room's or an event's id without a server, as newer ones have
                     rf"|(?:[#$]|%23|%24)(?!(?<!/#)(?<!/%23)[0-9]+:{_HOST}(?![\w.-])){_CHAR}{_LOCAL}(?:{_HOST}(?:\.{_HOST}){{0,8}}|\[[0-9a-f:.]{{2,45}}\])")
# The same as a URI: `matrix:u/alice:example.org`, `matrix:roomid/abc/e/def`.
_MATRIX_URI = re.compile(r"(?i)\bmatrix(?::|%3a)(?://[^\s/]{0,253}/)?(?:u|user|r|room|roomid|e|event)(?:/|%2f)[^\s\"'<>\\]+")
_V4 = r"(?<![0-9])[0-9]{1,3}(?:\.[0-9]{1,3}){3,}(?![0-9])"      # whatever follows: `192.0.2.1.1` is a file's name with an address in it more often than a version
_H = "[0-9A-Fa-f]{1,4}"
_ADDRESS = re.compile(rf"(?:(?<![A-Za-z0-9])|(?<=[G-Zg-z])(?=[23Ff][0-9A-Fa-f]{{3}}:))(?:(?:{_H}(?::{_H}){{0,6}})?::(?:(?:{_H}:){{0,6}}(?:{_V4}|{_H}))|{_H}(?::{_H}){{0,6}}::|(?<!:)::(?!:)|(?:{_H}:){{7}}{_H}"
                      rf"|(?:[0-9A-Fa-f]{{2}}[:-]){{5}}[0-9A-Fa-f]{{2}})(?![A-Za-z0-9])|{_V4}")
_ALONE = re.compile(r"(?m)^[ \t]*[A-Za-z0-9+/=_-]{8,}[ \t]*$")
_RUN = re.compile(r"[A-Za-z0-9+/=_-]+")
_HEX = re.compile(r"[0-9a-fA-F]{40,}|(?=[a-fA-F]*[0-9])[0-9a-fA-F]{12,}")
# A part of a name or a path: a word, a number, or a short piece of small letters and digits (a pod's hash).
_PART = re.compile(r"[a-z]{0,24}|[A-Z]{1,24}|[A-Z][a-z]{1,23}|[0-9]{1,20}|[a-z0-9]{1,10}")
_BETWEEN = re.compile(r"([-_/=+])")


def _plain(run: str) -> bool:
    """A name, a path or a `key=value` of such parts, not a key: no part mixes
    capitals and small letters, or is a long mix of letters and digits. Its
    pieces of hex are masked on their own."""
    return not run.endswith("=") and "+" not in run and all(_PART.fullmatch(part) or _HEX.fullmatch(part) for part in re.split(r"[-_/=]", run))


# A bearer's value, however short: one with a digit or in mixed letters, so `bearer token` stays.
_BEARER = re.compile(r"(?i)\b(bearer(?:\s|%20|\+){1,8})([a-z0-9._~+/=-]{4,})")


def _bearer(found) -> str:
    value = found.group(2)
    plain = not any(c.isdigit() for c in value) and (value in (value.lower(), value.upper()) or value[1:] == value[1:].lower())
    return found.group(0) if plain else found.group(1) + MASKED


def _basic(found) -> str:
    """`Basic` and what decodes to `name:password`: the value goes, a word (`basic auth`) stays."""
    value = found.group(2).rstrip("=").replace("-", "+").replace("_", "/")
    try:
        said = base64.b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        return found.group(0)
    return found.group(1) + MASKED if b":" in said else found.group(0)


def _query(found) -> str:
    """A path keeps its words up to the question mark, or to a fragment that carries values."""
    value = found.group(0)
    slash = value.find("/")
    ask, fragment = value.find("?", slash), value.find("#", slash)
    if fragment >= 0 and "=" not in value[fragment:]:
        fragment = -1
    at = min((n for n in (ask, fragment) if n >= 0), default=-1)
    return value if slash < 0 or at < 0 or at + 1 == len(value) else value[:at + 1] + MASKED


def _break(found) -> str:
    """A space after a `:` or a `=`, so the value after it is still that name's."""
    before = found.string[max(0, found.start() - 3):found.start()].rstrip(" \"'")
    code = found.string[found.end():found.end() + 60].lstrip(" |").startswith("File ")      # `Traceback (most recent call last):`
    return " " if found.group(1) == "t" or (before.endswith((":", "=")) and not code) else NEW_LINE + "\u23ce" * min(len(found.group(0)) - 2, 7)


def _source(text: str, headless: bool) -> tuple[str, int]:
    """The lines of code a Python traceback quotes, each up to its first
    quote: what a program has in quotes may be anything. The first lines are
    taken for such ones when they are indented and the text may start
    anywhere (`headless`): their head may be cut off."""
    parts, inside, cut, count = _LINES.split(text), headless, None, 0
    deep = [mark.count("\u23ce") for mark in parts[1::2]]          # how deep each break was quoted; `cut`: that of the line now cut
    for i in range(0, len(parts), 2):
        part = parts[i]
        if _FRAME.search(part):
            inside, cut = True, None
        elif cut is not None and deep[i // 2 - 1] > cut:
            count += part != ""
            parts[i] = ""                          # after a `\\n` in the code itself, which is not the end of its line
        elif not (_CODE_LINE.match(part) or i == 0 and headless and _LEFT_OF_CODE.match(part)):
            inside, cut = i == 0 and headless, None             # a first line may be what is left of a frame's head
        elif inside and (quote := _QUOTE.search(part)) and part[quote.start():] != MASKED:
            parts[i] = part[:quote.start()] + MASKED
            count, cut = count + 1, deep[i // 2 - 1] if i else min(deep, default=0)
    return "".join(parts), count


def mask(text: str, headless: bool = True) -> tuple[str, int]:
    """(the text with everything named above taken out, how many were). What
    was taken out can leave a new shape beside it, so it is read again until
    nothing more is found: another run over it then finds nothing either."""
    total, text = 0, text or ""
    for _ in range(PASSES):
        before = text
        text, count = _once(_read(text), headless)
        total += count
        if text == before:
            return text, total
    return MASKED, total            # still changing: nothing of it is known to be clean


def _read(text: str) -> str:
    """The text without terminal codes, and with each character that was written as an escape as itself."""
    text = scrub._CONTROLS.sub("", scrub._ESCAPES.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    text = _WRITTEN.sub(_written, _COLOUR.sub("", text))
    return _BREAK.sub(_break, "\n".join(line.translate(_CURLY_IN_JSON if _JSON.match(line) else _CURLY) for line in text.split("\n")))


def _written(found) -> str:
    number = int(found.group(1) or found.group(2) or found.group(3), 16)
    if number == 0x22:
        return '\\"'
    if number == 0x5c:
        return found.group(0)           # as a backslash it could make another escape of what follows
    if number == 0x22:
        return '\\"'                    # still a quote inside a quoted text
    if number < 0x20 or 0x7f <= number < 0xa0:
        return NEW_LINE if number == 10 else " "
    return chr(number) if number < 0xd800 or 0xe000 <= number < 0x110000 else "?"


def _once(text: str, headless: bool) -> tuple[str, int]:
    count = 0

    def take(pattern, to, value: str) -> str:
        nonlocal count
        if pattern is LINKS:            # no compiled pattern: it walks the text itself, and takes no function
            count += sum(1 for _ in pattern.finditer(value))
            return pattern.sub(to, value)
        changed = 0

        def one(found):
            nonlocal changed
            new = to(found) if callable(to) else found.expand(to)
            changed += new != found.group(0)
            return new
        value = pattern.sub(one, value)
        count += changed
        return value

    text = take(_KEY_HEAD, "[REDACTED_PRIVATE_KEY]", text)
    text = take(_KEY_TAIL, "[REDACTED_PRIVATE_KEY]", text)
    text = "\n".join(line if len(line) * 4 <= LONG_LINE or len(line.encode("utf-8", "replace")) <= LONG_LINE else LEFT_OUT.format(len(line))
                     for line in text.split("\n"))
    text, count = (found := _source(text, headless))[0], count + found[1]
    text = take(_ITEM, r"\1\2" + MASKED, text)
    text = take(_NESTED, r"\1\2" + MASKED, text)
    text = take(_TRIPLE, r"\1" + MASKED, text)
    text = take(_QUOTED, r"\1\2" + MASKED + r"\2", text)
    for pattern in (_CODE, _SAID):
        text = take(pattern, lambda m: m.group(1) + (m.group(2) or m.group(3)) + MASKED, text)
    def around(said: str) -> str:
        """One sentence, or one text of a line of JSON: what is quoted before and after such a name."""
        said = _QUOTED_BEFORE.sub(lambda m: m.group(0) if MASKED in m.group(0) else m.group(1) + MASKED + m.group(1), said)
        return _QUOTED_LATER.sub(r"\1" + MASKED, said)
    text = "\n".join(take(_TEXT, lambda m: '"' + around(m.group(0)[1:-1]) + '"', line) if _JSON.match(line)
                     else take(_WHOLE, lambda m: around(m.group(0)), line) for line in text.split("\n"))
    text = take(_BEARER, _bearer, text)         # before scrub.py, whose `auth: ...` takes the word alone
    text = take(_BARE, r"\1" + MASKED, text)
    text = take(_FLAG, r"\1" + MASKED, text)
    text = take(_CURL, lambda m: (m.group(1) or m.group(2)) + MASKED, text)
    for pattern, to in scrub.PATTERNS:
        text = take(pattern, to, text)
    text = take(_USERINFO, lambda m: m.group(0) if m.group(0).startswith(MASKED) and "@" not in m.group(0)[len(MASKED):-1] else MASKED + ("@" if m.group(0).endswith("@") else ""), text)
    text = take(_BASIC, _basic, text)
    text = take(_BEGUN, MASKED, text)
    text = take(_PORT, r"\1" + MASKED, text)
    text = take(_TOKEN, _query, text)
    for pattern in (_EMAIL, _MATRIX_URI, _MATRIX, _ADDRESS, _ALONE):
        text = take(pattern, MASKED, text)

    size = len(text)

    def run(found) -> str:
        value = found.group(0)
        if (found.start() == 0 or found.end() == size) and re.search(r"[A-Za-z0-9]", value):
            return MASKED
        if len(value) >= 20 and not _plain(value) and re.search(r"[0-9]", value) and re.search(r"[A-Za-z]", value):
            return MASKED
        if len(value) < 12:
            return value
        return "".join(part[:8] + MASKED if _HEX.fullmatch(part) else part for part in _BETWEEN.split(value))
    return take(_RUN, run, text), count


def _shorten(line: str) -> str:
    """The start of a masked line, ended where masking it again changes
    nothing: never half of a mark, nor a value whose name was cut from it. CUT
    keeps its last word apart from the next line's first."""
    line = re.sub(r"\[[A-Z_]{0,60}$", "", line[:LINE_CHARS - len(CUT)])
    for _ in range(20):
        if line and again([line + CUT]) == ([line + CUT], 0):
            return line + CUT
        line = line.rpartition(" ")[0]
    return MASKED


def again(lines: list[str]) -> tuple[list[str], int]:
    """The lines `cut` gave, masked by the one who received them. They are
    whole lines of a text that was read from its start, so their first and
    last words are not taken for cut keys, nor the first lines for code whose
    head is gone."""
    text, count = mask("\n" + "\n".join(lines) + "\n", headless=False)
    return [line[:LINE_CHARS] for line in text.removeprefix("\n").removesuffix("\n").split("\n")] if lines else [], count


def cut(text: str) -> tuple[list[str], bool]:
    """(the last lines that fit, whether anything was left out)."""
    lines = (text or "").split("\n")
    left_out = re.compile(re.escape(LEFT_OUT).replace(r"\{\}", "[0-9]+"))
    while lines and not lines[-1]:
        lines.pop()
    kept, size, short = [], 0, False
    for line in reversed(lines[-MAX_LINES:]):
        if len(line) > LINE_CHARS:
            line, short = _shorten(line), True
        short = short or bool(left_out.fullmatch(line))
        size += len(line.encode("utf-8", "replace")) + 1
        if size > MAX_BYTES:
            break
        kept.append(line)
    return kept[::-1], short or len(kept) < len(lines)
