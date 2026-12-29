"""The secret scrubber for what leaves a ghost's sandbox as it happens: the
live transcript (docs/sessions.md, "Transcripts") and, later, a terminal's
output seen by anyone but the person typing.

One implementation, run in three places: in the sandbox before a line is
sent (`scripts/agentlib/transcript.py`), in the session store before a line
is kept (the store's image carries this file beside `sessionids.py`), and
on anything the store relays to another viewer. Running it twice changes
nothing: a redaction marker matches none of the patterns.

What it takes out:

  * every credential shape the engine already redacts
    (`agentlib/sanitizer.py`, the store's and the lead's lists): GitHub,
    Anthropic, OpenAI-style, AWS, Slack, Stripe, Google, npm tokens, JWTs,
    private key blocks;
  * what a terminal prints around them: `Authorization:` and `Bearer`
    values, cookie headers and cookie arguments, a password in a link
    (`scheme://user:password@host`, agentlib/linkpasswords.py), `name=value` and `name: value` where
    the name says token, secret, password, key, cookie, session or
    credential;
  * the run's own secrets by value (`exact`): the account's token and the
    run's grants, whatever shape they have;
  * the business's own patterns (`extra`, business.yml
    `sessions.secret_patterns`), compiled by the caller.

`clean` also drops terminal control sequences and control characters
(the transcript is text, never a terminal's escape codes). Standard
library only.
"""

from __future__ import annotations

import re

try:
    from . import linkpasswords
except ImportError:             # beside this file, in the broker's image and the chart of the lab's reads
    import linkpasswords

__all__ = ["PATTERNS", "scrub", "clean", "compile_extra", "MIN_EXACT"]

# A value shorter than this is never redacted by value: it would take out
# ordinary words.
MIN_EXACT = 8

_NAMES = r"(?:token|oauth|secret|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|password|passwd|pwd|cookie|session[_-]?id|credentials?|auth)"

PATTERNS = (
    # First: what follows would take a password's own characters for something else.
    (linkpasswords.RULE, "[REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{30,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"), "[REDACTED_STRIPE_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), "[REDACTED_NPM_TOKEN]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[REDACTED_AWS_KEY_ID]"),
    (re.compile(r"xox[abpsr]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,2000}\.eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,2000}"), "[REDACTED_JWT]"),
    # A header line, or a curl -H argument: keep the name, drop the value.
    (re.compile(r"(?im)\b((?:proxy-)?authorization\s*:\s*)[^\r\n'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"(?im)\b((?:set-)?cookie\s*:\s*)[^\r\n'\"]+"), r"\1[REDACTED_COOKIE]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/-]{12,}=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(basic\s+)[A-Za-z0-9+/]{12,}={0,2}"), r"\1[REDACTED]"),
    # curl's own cookie and user flags.
    (re.compile(r"(?i)((?:^|\s)(?:-b|--cookie|-u|--user|--proxy-user)\s+['\"]?)[^\s'\"]+"), r"\1[REDACTED]"),
    # name=value, name: value, "name": "value" where the name says secret.
    (re.compile(r"(?i)((?:[A-Za-z0-9]{1,40}[_.-]){0,6}" + _NAMES + r"(?:[_.-](?:key|token|value|id))?[\"']?\s*[=:]\s*[\"']?)"
                r"(?!\[REDACTED)[^\s\"',;&]{6,}"), r"\1[REDACTED]"),
)

# Terminal escape sequences (CSI, OSC, single-character escapes) and the
# control characters a transcript line never holds (tab and newline stay).
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def compile_extra(patterns) -> tuple:
    """The business's own patterns, compiled; a pattern that does not compile
    is a configuration error the caller reports (config.py checks them)."""
    return tuple(re.compile(p) for p in patterns or ())


def scrub(text: str, exact=(), extra=()) -> str:
    """The text with every secret this module knows taken out. `exact`: the
    run's own secret values; `extra`: compiled business patterns."""
    text = text or ""
    for value in sorted({v for v in exact or () if isinstance(v, str) and len(v) >= MIN_EXACT}, key=len, reverse=True):
        text = text.replace(value, "[REDACTED_RUN_SECRET]")
    for pattern in extra or ():
        text = pattern.sub("[REDACTED_BUSINESS_PATTERN]", text)
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def clean(text: str, exact=(), extra=()) -> str:
    """A line for the transcript: escape sequences and control characters
    out (a carriage return ends a line), then scrubbed."""
    text = _ESCAPES.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n"))
    return scrub(_CONTROLS.sub("", text), exact, extra)


def error_annotation(step: str, error: BaseException) -> str:
    """The `::error::` line for an error a tick step did not expect (2026-12-07,
    ticket 1594 follow-up): its type and its first line, scrubbed, at most 200
    characters, escaped as a workflow command. The broker's tick keeper reads
    it from the failed job's annotations and tells the founders' channel when
    the ticks keep failing (broker/tickkeeper.py)."""
    first = (str(error).strip().splitlines() or [""])[0]
    text = " ".join(clean(f"{type(error).__name__}: {first}" if first else type(error).__name__).split())[:200]
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::error title={step}::{text}"
