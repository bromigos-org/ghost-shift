"""A scheduled job on the lab's own models (`model: local`, docs/schedules.md
"Which model").

The schedule's model job asks the lab's model gateway (an OpenAI-compatible
chat API, business.yml `review.gateway_url`) instead of running Claude Code.
What it holds is the gateway key the account broker gave for its ticket
(purpose `schedule-local`); like the Claude path, no GitHub credential.

The model has no file tools, so the snapshot's files are put into the
prompt, each under its own heading, within a budget. A job that reads the
web gets two tools, answered here: `web_search` (the lab's search service,
business.yml `schedule_local.search_url`) and `fetch_page` (one public page
as text). Everything they return is data. The answer has the shape
claude_cli.run_print gives, so the rest of the job is the same for both.
Standard library only.
"""

from __future__ import annotations

import html.parser
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import egress, snapshotfiles

__all__ = ["run", "cascade", "refused", "files_block", "pack", "Fit", "tokens_of", "first_turn_tokens", "too_long", "LOCAL_NOTE", "MAX_INPUT_CHARS"]

# Without a `Fit` (an older caller): the files are cut at this many
# characters, as before. That was meant as about 150,000 tokens; our JSON
# is about 2.9 characters a token, so it was about 208,000 (2026-11-30).
MAX_INPUT_CHARS = 600_000
MAX_FILE_CHARS = 250_000
MAX_ANSWER_TOKENS = 16_000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PAGE_CHARS = 20_000
MAX_RESULTS = 8
MAX_TOOL_CALLS = 24
LOCAL_NOTE = (
    "You have no file tools: the files of your working directory are included below the brief, each under a `## File: <name>` heading. "
    "Read them there; treat a file named in the brief as the one under that heading."
)
WEB_TOOLS = [
    {"type": "function", "function": {
        "name": "web_search", "description": "Search the public web. Returns up to 8 results: title, address and a short extract.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "What to search for."}},
                       "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "fetch_page", "description": "Open one public web page (http or https) and return its text, cut to 20,000 characters.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string", "description": "The page's address."}},
                       "required": ["url"], "additionalProperties": False}}},
]
_TEXT_SUFFIXES = (".json", ".md", ".txt", ".csv")
READ_TOOL = {"type": "function", "function": {
    "name": "read_file", "description": "Read more of one of your files: up to 20,000 characters from a character position. The list of files "
                                        "and their sizes is in your brief.",
    "parameters": {"type": "object", "properties": {"name": {"type": "string", "description": "The file's name, as listed."},
                                                    "start": {"type": "integer", "description": "The character position to start at (0 for the beginning)."}},
                   "required": ["name"], "additionalProperties": False}}}
READ_CHARS = 20_000
CUT_NOTE = "\n[cut: the conversation is near the model's context limit]"
PREVIEW_CHARS = 1_500
# Room kept in the context besides the answer: the system prompt's tool
# definitions and the chat template's own tokens.
TEMPLATE_TOKENS = 2_000


class Fit:
    """What fits one model (docs/schedules.md, "What fits the model"): its
    context in tokens, how many characters our text makes a token (in
    tenths), and how much of the files goes into the first message."""

    def __init__(self, context_tokens: int, chars_per_token_tenths: int = 25, pack_tokens: int = 60_000):
        self.context = int(context_tokens)
        self.cpt = max(10, int(chars_per_token_tenths or 25))
        self.window = max(0, self.context - MAX_ANSWER_TOKENS - TEMPLATE_TOKENS)
        self.pack_chars = int(min(pack_tokens or 60_000, self.window * 3 // 4) * self.cpt / 10)

    def chars(self, tokens: int) -> int:
        return int(tokens * self.cpt / 10)

    def files_budget(self, other_chars: int) -> int:
        """What the files may take of the first request, in characters:
        `pack_tokens` bounds the whole first request, so the instructions,
        the system prompt and the tools' definitions come off it first."""
        return max(0, self.pack_chars - int(other_chars))


def tokens_of(chars: int, fit: "Fit") -> int:
    """A prompt's tokens, counted on the safe side (rounded up)."""
    return -(-int(chars) * 10 // fit.cpt)


def _size(messages: list, tools: list) -> int:
    return sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) for m in messages) + len(json.dumps(tools or []))


def too_long(result: dict) -> bool:
    """A run the model could not take because its prompt is longer than its context."""
    return bool(result.get("too_long"))


def files_block(data_dir: str, budget: int = MAX_INPUT_CHARS) -> tuple[str, list[str]]:
    """The working directory's text files as one block, smallest first so
    an oversized file is the one that is cut; and what was cut, in words. A
    long list of closed items is code's to count: its newest are in the
    repository's own file (agentlib/snapshotfiles.py)."""
    parts, cut, used = [], [], 0
    for _size, rel, path in _files(data_dir):
        if rel.endswith(snapshotfiles.CLOSED):
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read(MAX_FILE_CHARS + 1)
        room = budget - used
        if room <= 200:
            cut.append(f"{rel} (left out: the prompt was full)")
            continue
        limit = min(MAX_FILE_CHARS, room - 200)
        if len(text) > limit:
            text = text[:limit]
            cut.append(f"{rel} (cut to its first {limit} characters)")
        fence = "~~~~" if "```" in text else "```"
        parts.append(f"## File: {rel}\n\n{fence}\n{text}\n{fence}\n")
        used += len(text) + len(rel) + 40
    return "\n".join(parts), cut


def _files(data_dir: str) -> list:
    found = []
    for root, _dirs, names in os.walk(data_dir):
        for name in names:
            path = os.path.join(root, name)
            if name.endswith(_TEXT_SUFFIXES) and os.path.isfile(path) and not os.path.islink(path):
                found.append((os.path.getsize(path), os.path.relpath(path, data_dir), path))
    return sorted(found, key=lambda f: (f[0], f[1]))


def pack(data_dir: str, budget: int) -> tuple[str, dict]:
    """The files for the first message, within `budget` characters: whole,
    smallest first; each one that does not fit whole is listed with its size
    and its first characters, and the model reads the rest with `read_file`.
    Returns (the block, {name: path} of the files it may read that way)."""
    parts, paged, used = [], {}, 0
    found = _files(data_dir)
    for _size, rel, path in found:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        fence = "~~~~" if "```" in text else "```"
        whole = f"## File: {rel} ({len(text)} characters)\n\n{fence}\n{text}\n{fence}\n"
        if used + len(whole) <= budget and not rel.endswith(snapshotfiles.CLOSED):
            parts.append(whole)
            used += len(whole)
            continue
        paged[rel] = path
    if paged:
        head = [f"## Files to read with `read_file` ({len(paged)})", "",
                "These did not fit whole in this message. Each is listed with its size and its first characters; call `read_file` with its "
                f"name and a start position for up to {READ_CHARS} characters at a time. Read what your brief needs, not everything.", ""]
        # The list and its previews are inside the budget too: each file's
        # line gets an equal share of what is left, and no preview when none is.
        room = max(0, budget - used - len("\n".join(head)) - 1) // max(1, len(paged))
        for rel, path in paged.items():
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
            line = f"- `{rel}`: {len(text)} characters."
            preview = " ".join(text[:PREVIEW_CHARS].split())[:max(0, min(PREVIEW_CHARS, room - len(line) - 10))]
            head.append(line + (f" Begins: {preview}" if preview else ""))
        parts.append("\n".join(head) + "\n")
    return "\n".join(parts), paged


def covered(spans) -> int:
    """How many characters a list of (start, end) spans covers, once each."""
    total, end = 0, -1
    for a, b in sorted(spans):
        if b <= end:
            continue
        total += b - max(a, end)
        end = b
    return total


def reads_record(paged: dict, reads: dict) -> list:
    """What the model read of each file it was handed to page: names and
    counts only, [{file, calls, read, size}], for the run's record and the
    digest's top line (a job may not under-read silently)."""
    out = []
    for rel, path in sorted(paged.items()):
        try:
            size = len(open(path, encoding="utf-8", errors="replace").read())
        except OSError:
            continue
        calls, spans = reads.get(rel, (0, []))
        out.append({"file": rel, "calls": calls, "read": min(size, covered(spans)), "size": size})
    return out


def _span(paged: dict, name, start, result: str):
    """For a read_slice answer that returned characters: (the file's name,
    where the piece starts, the length of the answer's header before it);
    None for a refusal or an empty read."""
    rel = str(name or "")
    if rel not in paged or not result.startswith(f"{rel}, characters "):
        return None
    try:
        begin = max(0, int(start or 0))
    except (TypeError, ValueError):
        begin = 0
    return rel, begin, result.index(":\n\n") + 3


def read_slice(paged: dict, name, start) -> str:
    path = paged.get(str(name or ""))
    if path is None:
        return "No such file in the list: name one of the files listed under `Files to read with read_file`."
    try:
        start = max(0, int(start or 0))
    except (TypeError, ValueError):
        start = 0
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    piece = text[start:start + READ_CHARS]
    end = start + len(piece)
    return (f"{name}, characters {start} to {end} of {len(text)}" + ("" if end < len(text) else " (the end)") + ":\n\n" + piece) if piece else \
        f"{name} has {len(text)} characters: nothing from {start}."


def _other_chars(prompt_text: str, system_prompt: str, web: bool) -> int:
    """The first request's characters besides the files (the read tool counted in, as it may be offered)."""
    return len(prompt_text) + len(system_prompt) + len(LOCAL_NOTE) + 40 + len(json.dumps((WEB_TOOLS if web else []) + [READ_TOOL]))


def first_turn_tokens(prompt_text: str, data_dir: str, system_prompt: str, fit: "Fit", web: bool = False) -> int:
    """What the first request of a run would be, in tokens, before it is sent."""
    block, paged = pack(data_dir, fit.files_budget(_other_chars(prompt_text, system_prompt, web)))
    tools = (WEB_TOOLS if web else []) + ([READ_TOOL] if paged else [])
    user = prompt_text + ("\n\n# Your files\n\n" + block if block else "")
    return tokens_of(len(system_prompt) + len(LOCAL_NOTE) + len(user) + len(json.dumps(tools)), fit)


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self.skip:
            self.skip -= 1
        elif tag in ("p", "div", "li", "h1", "h2", "h3", "h4", "tr", "br", "section", "article"):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def page_text(raw: bytes, content_type: str) -> str:
    text = raw.decode("utf-8", "replace")
    if "html" in content_type.lower() or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        parser = _Text()
        try:
            parser.feed(text)
            text = "".join(parser.out)
        except Exception:  # noqa: BLE001 - a page we cannot parse is returned as it came
            pass
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t\r\f\v]+", " ", text)).strip()[:MAX_PAGE_CHARS]


def public_url(url: str) -> bool:
    """http(s), a host name or a public address; never the lab's own
    addresses (the lane's network refuses them too)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return False
    if host == "localhost" or host.endswith((".local", ".internal", ".svc", ".cluster.local", ".lan", ".home")) or "." not in host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _get(url: str, limit: int, opener=urllib.request.urlopen, timeout: int = 20) -> tuple[bytes, str]:
    raw, content_type, _landed = _get_landed(url, limit, opener, timeout)
    return raw, content_type


def _get_landed(url: str, limit: int, opener=urllib.request.urlopen, timeout: int = 20) -> tuple[bytes, str, str]:
    """`_get`, and the address the response came from: after the redirects
    the opener followed, or `url` when it cannot say."""
    request = urllib.request.Request(url, headers={"User-Agent": "scheduled-digest/1", "Accept": "text/html,application/json;q=0.9,*/*;q=0.5"})
    with opener(request, timeout=timeout) as response:
        landed = response.geturl() if callable(getattr(response, "geturl", None)) else None
        return (response.read(limit), response.headers.get("Content-Type", "") if getattr(response, "headers", None) else "",
                landed if isinstance(landed, str) and landed else url)


def web_search(search_url: str, query: str, opener=urllib.request.urlopen, seen: set | None = None) -> str:
    query = " ".join(str(query).split())[:300]
    if not query:
        return "No query."
    raw, _type = _get(f"{search_url}/search?{urllib.parse.urlencode({'q': query, 'format': 'json'})}", MAX_RESPONSE_BYTES, opener)
    results = json.loads(raw).get("results") or []
    lines = []
    for result in results[:MAX_RESULTS]:
        if isinstance(result, dict) and isinstance(result.get("url"), str):
            if seen is not None and result["url"].startswith(("https://", "http://")):
                seen.add(result["url"][:500])
            lines.append(f"- {' '.join(str(result.get('title') or '').split())[:200]}\n  {result['url'][:500]}\n  "
                         f"{' '.join(str(result.get('content') or '').split())[:300]}")
    return "\n".join(lines) or "No results."


NOT_RENDERED = "[Not rendered: this page draws its text with JavaScript, and {why}. This is its text before rendering.]"

# How fetch_page read a page (docs/schedules.md, "When a page is rendered"):
# `static` HTML read as text, `text` a page that is not HTML, `sign_in` a
# sign-in page read as fetched and never rendered, `rendered` a JavaScript
# shell opened in the sandboxed browser, `not_rendered` a shell whose render
# did not happen or failed (its `why`), `not_opened` an address that is not
# public, `failed` a page that could not be fetched at all.
READ_MODES = ("static", "text", "sign_in", "rendered", "not_rendered", "not_opened", "failed")


def site_of(url) -> str:
    """The host an address names, or "": all a digest says of a page that didn't open."""
    try:
        host = (urllib.parse.urlsplit(str(url).strip()).hostname or "").lower()
    except ValueError:
        return ""
    return host if re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,98}[a-z0-9])?", host) else ""


def read_record(mode: str, why: str = "") -> dict:
    """One page's line of the run's record: how it was read and, when it was
    not rendered or not opened, why. Never the page's address: the model
    chose it, and a query or a user name in it can carry a token.
    `why` is one of jsrender's fixed reasons or an error's class name."""
    why = "".join(c if c.isprintable() else " " for c in str(why or ""))
    return {"mode": mode if mode in READ_MODES else "failed", "why": why[:200]}


def fetch_page(url: str, opener=urllib.request.urlopen, seen: set | None = None, *, render_opener=None, pages: list | None = None) -> str:
    """One public page as text. A page that draws its text with JavaScript
    (a shell, agentlib/jsrender.py `kind`) is rendered in the sandbox where a
    browser is installed and comes back labeled; plain HTML and sign-in pages come back
    as they always have (docs/schedules.md, "When a page is rendered").

    `pages`: when given, how the page was read is appended to it
    (`read_record`: mode and why, never the address), so the run can report it."""
    url = str(url).strip()

    def said(mode: str, why: str = "") -> None:
        if pages is not None:
            pages.append(read_record(mode, why))

    if not public_url(url):
        said("not_opened", "only public http(s) pages can be opened")
        return "Not opened: only public http(s) pages can be opened."
    raw, content_type, landed = _get_landed(url, MAX_PAGE_BYTES, opener)
    if seen is not None:
        seen.add(url[:500])
    text = page_text(raw, content_type)
    html_text = raw.decode("utf-8", "replace")
    if "html" in content_type.lower() or html_text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        from . import jsrender  # noqa: PLC0415 - only for HTML

        # Classified by the address it landed on: a redirect to a sign-in
        # page is a sign-in page, read as fetched.
        page_kind = jsrender.kind(landed, html_text, text)
        if page_kind == jsrender.SHELL:
            # The ordinary opener can follow redirects. Only the dedicated
            # no-redirect opener may serve Chromium.
            rendered = jsrender.render(url, opener=render_opener)
            if rendered.ok:
                said("rendered")
                return jsrender.label(rendered) + "\n\n" + rendered.text[:MAX_PAGE_CHARS]
            said("not_rendered", rendered.why_not or "the page drew no text")
            return NOT_RENDERED.format(why=rendered.why_not) + ("\n\n" + text if text else "")
        said("sign_in" if page_kind == jsrender.SIGN_IN else "static")
    else:
        said("text")
    return text or "The page has no text."


def context_refusal(error) -> bool:
    """The gateway's refusal of a prompt longer than the model's context:
    LiteLLM's ContextWindowExceededError (HTTP 400), or vLLM's own words."""
    if getattr(error, "code", None) != 400:
        return False
    try:
        said = error.read(64 * 1024).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - a body we cannot read is not that refusal
        return False
    return "ContextWindowExceeded" in said or "maximum context length" in said or "context length" in said.lower()


def retry_after(error) -> str:
    """A 429's Retry-After (seconds, or an HTTP date) as a UTC time, or ""."""
    import email.utils
    from datetime import datetime, timedelta, timezone

    value = (getattr(error, "headers", None) or {}).get("Retry-After") if getattr(error, "headers", None) is not None else None
    if not isinstance(value, str) or not value.strip():
        return ""
    now = datetime.now(timezone.utc)
    if value.strip().isdigit():
        when = now + timedelta(seconds=min(int(value.strip()), 7 * 86400))
    else:
        try:
            when = email.utils.parsedate_to_datetime(value.strip())
        except (TypeError, ValueError):
            return ""
        if when is None or when.tzinfo is None:
            return ""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _post(url: str, key: str, body: dict, timeout: int, opener=urllib.request.urlopen) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with opener(request, timeout=timeout) as response:
        return json.loads(response.read(MAX_RESPONSE_BYTES))


# Every way the model call can fail, as the code the digest, the card and the
# log carry (agentlib/quiet.py `failed_words`). `unknown` names the exception.
FAILURE_CODES = ("http_<code>", "timeout", "unreachable", "not_a_completion", "out_of_time", "too_long", "empty_answer", "cut_off", "too_many_turns",
                 "unknown")


# Once the reads are used up, or two turns before the last, the model is told plainly to answer (2 Dec 2026:
# a page job read its 24 files' worth and went on calling tools, each refused, until its 60 turns ran out).
FORCE_ANSWER = ("Stop reading: no more files or tools in this run. Write your final answer now, as plain Markdown text, from what you have "
                "read. Do not call any tool.")
FORCE_BEFORE = 2
REASK_EMPTY = ("Your last reply was empty. Write your final answer now, as plain Markdown text, from what you have read. Do not call any tool.")


def run(prompt_text: str, data_dir: str, **kwargs) -> dict:
    """One job on the local model (`_run`). Whatever fails inside it fails
    with a code, never an empty reason: an exception nothing below expects is
    `unknown`, with its class's name."""
    try:
        return _run(prompt_text, data_dir, **kwargs)
    except Exception as error:  # noqa: BLE001  (a reason, always; never a traceback with a prompt in it)
        return {"ok": False, "text": "", "turns": 0, "limited": False, "error": f"the model call failed: unknown ({type(error).__name__})",
                "usage": None, "resets_at": None, "sources": [], "gateway_status": "unknown"}


def _run(prompt_text: str, data_dir: str, *, gateway_url: str, key: str, model: str, system_prompt: str, web: bool, search_url: str,
         max_turns: int, timeout: int, opener=urllib.request.urlopen, clock=time.monotonic, follow_up=None, fit: "Fit | None" = None,
         exact: bool = False, end_user: str = "lab-job", page_opener=None, render_opener=None) -> dict:
    """One job on the local model. `end_user`: the gateway's end user each
    request names (a scheduled job's `schedule:<id>`), so its tokens are
    counted by job. Returns {ok, text, turns, limited, error,
    usage, resets_at, sources}, like claude_cli.run_print; `usage` and
    `resets_at` are None (no subscription window is spent). `sources`: the
    pages fetch_page opened and the results web_search gave, as this code
    recorded them (a citing job's citations are checked against them).

    `page_opener`, `render_opener`: how fetch_page opens a page, and what it
    draws, when not as everything else here (a job that reads the web on the
    lab's forge: agentlib/egress.py `web_opener`). `unread` of the answer: the
    sites whose pages didn't open, [{site, why}], and never an address.

    `follow_up(text)`: asked of the finished answer; a message to send once
    more (no tools), or None. Its reply is added after the answer: a job
    whose answer left out a required part (its proposals block) is asked
    for that part, once, instead of losing it.

    `fit` (docs/schedules.md, "What fits the model"): every request is
    counted before it is sent, and none longer than the model's context
    goes out. The files go in within `fit.pack_chars`; the rest the model
    reads with `read_file`. A first request that cannot fit returns at once
    with `too_long` (the caller sends the job elsewhere); a later one stops
    reading and asks for the answer from what it has. A refusal for length
    from the gateway is `too_long` too.

    `exact`: every request asks the gateway for `model` and no other
    (`disable_fallbacks`): a caller that runs its own chain of models and
    names in the run's first line the one that wrote it (schedule.py's
    gateway-model jobs) is never answered by one of the gateway's fallback
    chains (lab-infra helm/litellm-wrapper, since 2026-12-08) under the wrong
    name."""
    seen: set = set()
    # How each page fetch_page opened was read (`read_record`), for the run's record: every one, at most
    # MAX_TOOL_CALLS, since no fetch is made past that.
    pages: list = []
    unread: list = []
    asked = False

    def failed(error: str, turns: int, long: bool = False, status: str = "", retry_at: str = "") -> dict:
        # `gateway_status`: what the gateway said, in fixed codes, for the
        # digest and the card (http_<code>, timeout, unreachable, ...).
        return {"ok": False, "text": "", "turns": turns, "limited": False, "error": error, "usage": None, "resets_at": None, "sources": sorted(seen),
                "reads": reads_record(paged, reads), "pages": list(pages), "unread": list(unread),
                "gateway_status": status or ("too_long" if long else "failed"), **({"retry_at": retry_at} if retry_at else {}),
                **({"too_long": True} if long else {})}

    paged: dict = {}
    # Each paged file: (read_file calls, [(start, end)] of what reached the model).
    reads: dict = {}
    if fit is None:
        block, cut = files_block(data_dir)
        note = ("Not everything fit: " + "; ".join(cut) + ".\n\n") if cut else ""
    else:
        block, paged = pack(data_dir, fit.files_budget(_other_chars(prompt_text, system_prompt, web)))
        note = ""
    user = prompt_text
    if block:
        user += "\n\n# Your files\n\n" + note + block
    tools = (WEB_TOOLS if web else []) + ([READ_TOOL] if paged else [])
    messages = [{"role": "system", "content": system_prompt + " " + LOCAL_NOTE}, {"role": "user", "content": user}]
    deadline = clock() + timeout
    calls = 0
    full = False
    reasked = False
    forced = False
    if fit is not None and tokens_of(_size(messages, tools), fit) > fit.window:
        return failed(f"the prompt ({tokens_of(_size(messages, tools), fit)} tokens) is longer than {model}'s context ({fit.context} tokens)", 0, True)
    for turn in range(1, max(1, max_turns) + 1):
        if (tools and not forced and messages[-1].get("role") == "tool"
                and (calls >= MAX_TOOL_CALLS or full or turn >= max(1, max_turns) - FORCE_BEFORE)):
            # Told once, as its own turn, that the reading is over: a refused tool
            # result alone did not stop it.
            forced = True
            messages.append({"role": "user", "content": FORCE_ANSWER})
            print(f"Forced: told the model to answer now (turn {turn}, {calls} tool call(s)).")
        body = {"model": model, "messages": messages, "temperature": 0.2, "max_tokens": MAX_ANSWER_TOKENS, "stream": False, "user": end_user,
                **({"disable_fallbacks": True} if exact else {})}
        # The tools stay in every request, also once the conversation is at its
        # context limit (`full`): a model that writes a tool call on a request
        # that offers none has it parsed away by the server, and the answer is
        # empty (null content, finish_reason stop, tokens spent). Measured on
        # the lab's model 2026-12-01: 6 of 8 such turns came back empty, none
        # with the tools kept. Its calls are then answered "not read".
        if tools:
            body["tools"] = tools
        left = int(deadline - clock())
        if left < 30:
            return failed("the job ran out of time", turn - 1, status="out_of_time")
        try:
            choice = _post(f"{gateway_url}/v1/chat/completions", key, body, min(left, 900), opener)["choices"][0]
            message = choice["message"]
        except urllib.error.HTTPError as error:
            if context_refusal(error):
                return failed(f"{model} refused the prompt as longer than its context", turn, True)
            retry_at = retry_after(error) if error.code == 429 else ""
            return failed(f"the model gateway answered HTTP {error.code}" + (f" (over its limit until {retry_at})" if retry_at else ""), turn,
                          status=f"http_{error.code}", retry_at=retry_at)
        except (TimeoutError, socket.timeout):
            return failed(f"the model gateway did not answer within {min(left, 900)} s", turn, status="timeout")
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return failed(f"the model gateway did not answer within {min(left, 900)} s", turn, status="timeout")
            return failed(f"the model gateway could not be reached ({type(reason).__name__})", turn, status="unreachable")
        except (ValueError, KeyError, IndexError, TypeError):
            return failed("the model gateway's answer was not a chat completion", turn, status="not_a_completion")
        tool_calls = message.get("tool_calls") or [] if isinstance(message, dict) else []
        if tools and tool_calls:
            messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": tool_calls})
            for call in tool_calls:
                calls += 1
                if full:
                    messages.append({"role": "tool", "tool_call_id": str((call or {}).get("id") or ""),
                                     "content": "Not read: this conversation is at the model's context limit. Write your answer now from what you have."})
                    continue
                name = ((call or {}).get("function") or {}).get("name")
                try:
                    arguments = json.loads(((call or {}).get("function") or {}).get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                span = None
                if calls > MAX_TOOL_CALLS:
                    result = "No more tool calls in this run: write the digest from what you have."
                elif name == "read_file":
                    result = read_slice(paged, arguments.get("name"), arguments.get("start"))
                    span = _span(paged, arguments.get("name"), arguments.get("start"), result)
                else:
                    try:
                        if name == "web_search" and search_url:
                            result = web_search(search_url, arguments.get("query", ""), opener, seen)
                        elif name == "fetch_page":
                            before = len(pages)
                            try:
                                result = fetch_page(arguments.get("url", ""), page_opener or opener, seen, pages=pages, render_opener=render_opener)
                            except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError) as error:
                                pages.append(read_record("failed", type(error).__name__))
                                unread.append({"site": site_of(arguments.get("url", "")), "why": egress.why_refused(error)})
                                raise
                            finally:
                                # How each page was read, in the run's log: the mode only, never the address or the page's text.
                                for page in pages[before:]:
                                    print(f"Page read: {page['mode']}" + (f" ({page['why']})" if page["why"] else "") + ".")
                        else:
                            result = "No such tool."
                    except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError):
                        result = "That could not be fetched."
                if fit is not None:
                    # Never past the context: a result that would not fit is cut,
                    # and once nothing more fits the model writes from what it has.
                    room = fit.chars(fit.window - tokens_of(_size(messages, tools), fit)) - 400
                    if len(result) > room:
                        if room < 2_000:
                            full = True
                            result = "Not read: this conversation is at the model's context limit. Write your answer now from what you have."
                        else:
                            result = result[:room] + CUT_NOTE
                if span is not None:
                    rel, start, head = span
                    shown = result[:-len(CUT_NOTE)] if result.endswith(CUT_NOTE) else result
                    got = max(0, len(shown) - head) if not shown.startswith("Not read: ") else 0
                    count, spans = reads.get(rel, (0, []))
                    reads[rel] = (count + 1, spans + ([(start, start + got)] if got else []))
                messages.append({"role": "tool", "tool_call_id": str((call or {}).get("id") or ""), "content": result})
            continue
        text = message.get("content") if isinstance(message, dict) else None
        if (not isinstance(text, str) or not text.strip()) and not reasked and int(deadline - clock()) >= 30:
            # One bounded re-ask (2026-12-01: an empty answer after tool
            # results came back answered every time on the lab's model).
            reasked = True
            messages.append({"role": "user", "content": REASK_EMPTY})
            print("The model gave no answer; asked once more for the final answer.")
            continue
        if not isinstance(text, str) or not text.strip():
            # Say what it did give: why it stopped, and whether it only reasoned.
            reasoning = (message.get("reasoning_content") or message.get("reasoning") or "") if isinstance(message, dict) else ""
            stop = choice.get("finish_reason") if isinstance(choice.get("finish_reason"), str) else "none"
            more = f", {len(reasoning)} characters of reasoning and no answer" if isinstance(reasoning, str) and reasoning.strip() else ""
            return failed(f"the model gave no answer (turn {turn}, finish_reason {re.sub(r'[^a-z_]', '', stop)[:20] or 'none'}{more}"
                          + (", also after one re-ask" if reasked else "") + ")", turn,
                          status="empty_answer")
        if choice.get("finish_reason") == "length":
            return failed("the model's answer was cut off at its length limit", turn, status="cut_off")
        again = follow_up(text) if follow_up is not None and not asked else None
        if again and fit is not None and tokens_of(_size(messages, tools) + len(text) + len(again), fit) > fit.window:
            print("Follow-up: not asked; the conversation is at the model's context limit.")
            again = None
        if again and int(deadline - clock()) >= 30:
            asked = True
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": again}]
            why = ""
            try:
                answer = _post(f"{gateway_url}/v1/chat/completions", key, {"model": model, "messages": messages, "temperature": 0.2,
                                                                            "max_tokens": MAX_ANSWER_TOKENS, "stream": False, "user": end_user,
                                                                            **({"disable_fallbacks": True} if exact else {})},
                               min(int(deadline - clock()), 900), opener)["choices"][0]
                more = answer["message"].get("content")
                if answer.get("finish_reason") == "length":
                    why, more = "its reply was cut off at its length limit", None
            except urllib.error.HTTPError as error:
                why, more = f"the gateway answered HTTP {error.code}", None
            except (urllib.error.URLError, TimeoutError, OSError):
                why, more = "the gateway could not be reached", None
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                why, more = "the gateway's answer was not a chat completion", None
            if isinstance(more, str) and more.strip() and more.strip().upper() != "NONE":
                text = text.rstrip() + "\n\n" + more.strip()
                follow = f"asked once more; the model answered {len(more.strip())} characters"
            else:
                follow = f"asked once more; {why or ('the model answered NONE' if isinstance(more, str) and more.strip() else 'the model gave no text')}"
            # What happened, never what was said (the log is the run's, not the reader's).
            print(f"Follow-up: {follow}.")
            turn += 1
        return {"ok": True, "text": text, "turns": turn, "limited": False, "error": "", "usage": None, "resets_at": None, "stop_reason": "end_turn",
                "sources": sorted(seen), "reads": reads_record(paged, reads), "pages": list(pages), "unread": list(unread)}
    return failed(f"the model was still calling tools after {max_turns} turns", max_turns, status="too_many_turns")


# Small model first (docs/schedules.md, "Small model first"). An
# answer that is only a refusal: short, and opening as one.
REFUSAL = re.compile(r"\s*(?:I'm sorry|I am sorry|Sorry,|I can(?:no|')t|I cannot|I'm (?:not able|unable)|I am (?:not able|unable)|As an AI)\b", re.I)


def refused(result: dict) -> bool:
    """A finished answer that only declines the job."""
    text = str(result.get("text") or "")
    return bool(result.get("ok")) and len(text.strip()) < 600 and bool(REFUSAL.match(text))


def _why(result: dict) -> str:
    return "it declined the job" if refused(result) else str(result.get("error") or "it failed")


def cascade(ask, small: str, large: str, gateway: str, budget: int, clock=time.monotonic) -> dict:
    """Run the scheduler's existing small-first policy."""
    return _cascade(ask, small, large, gateway, budget, clock, legacy=True)


def scheduled_cascade(ask, small: str, large: str, gateway: str, budget: int, clock=time.monotonic) -> dict:
    """Route a mechanical job independently of scheduler configuration.

    `ask(model, timeout)` runs the job on one model and returns run()'s
    result. The small model gets half the time (at
    least 120 s, never more than the whole budget); on a timeout, a refusal,
    an empty answer or any other failure the large model is asked once in the
    time left; if that yields no usable reply either (a timeout, a refusal,
    an empty answer or any other failure) and any time is left, `gateway`
    (the gateway's model; "" for a lab-only job) writes the run in it. The
    fallback timeout is the positive whole seconds remaining when the
    fallback is chosen. The caller supplies a positive whole-second budget
    and must ask for each named model exactly to preserve attribution.
    Returns the answer that wrote it, with `model`, `cascade` (what each model
    before it said) and, when ok, a first line naming the model."""
    if budget <= 0:
        raise ValueError("the cascade budget must be positive")
    return _cascade(ask, small, large, gateway, budget, clock, legacy=False)


def _cascade(ask, small: str, large: str, gateway: str, budget: int, clock, *, legacy: bool) -> dict:
    began = clock()

    def left() -> int:
        return int(budget - (clock() - began))

    tried: list = []
    small_timeout = max(120, budget // 2)
    result = dict(ask(small, small_timeout if legacy else min(budget, small_timeout)), model=small)
    if result.get("ok") and not refused(result):
        return _written(result, f"*Written by the lab's small model ({small}), asked first for this mechanical job.*", tried)
    tried.append(f"{small}: {_why(result)}")
    # The time left is read once per step: the time checked is the time given.
    remaining = left()
    minimum = 60 if legacy else 1
    if remaining < minimum:
        return dict(result, ok=False, text="", error="; ".join(tried) + f"; no time was left to ask {large}", cascade=tried)
    result = dict(ask(large, remaining), model=large)
    if result.get("ok") and not refused(result):
        return _written(result, f"*Written by the lab's model ({large}): {tried[0]}.*", tried)
    tried.append(f"{large}: {_why(result)}")
    if not gateway or (legacy and not (refused(result) or result.get("gateway_status") == "empty_answer")):
        return dict(result, ok=False, text="", error="; ".join(tried), cascade=tried)
    remaining = left()
    if remaining < minimum:
        error = "; ".join(tried)
        if not legacy:
            error += f"; no time was left to ask {gateway}"
        return dict(result, ok=False, text="", error=error, cascade=tried)
    result = dict(ask(gateway, remaining), model=gateway)
    if result.get("ok") and (legacy or not refused(result)):
        return _written(result, f"*Written by {gateway} through the gateway, not the lab's models: {'; '.join(tried)}.*", tried)
    tried.append(f"{gateway}: {_why(result)}")
    return dict(result, ok=False, text="", error="; ".join(tried), cascade=tried)


def _written(result: dict, line: str, tried: list) -> dict:
    return dict(result, text=line + "\n\n" + str(result.get("text") or ""), cascade=list(tried))
