"""Edits, clips and the cast judge on the lab, through the broker (docs/media.md,
"Edits, clips and the judge").

    labchange.edit(grant, "art-1.png", "make the hologram cyan", out="art-2.png", seed=7)
    labchange.animate(grant, "art-2.png", "it flickers and turns", out="loop.webp", seconds=2)
    labchange.judge(grant, "art-2.png", "art-1.png", out="verdict.json")

A picture is one this run stored (its name, as `media upload` or `--store`
kept it) or a local file, which is stored first under a name of its own
content (`src-<sha>.png`), because the broker only ever sends the painter or
the judge a picture this run stored. The broker sends its own fixed graph or
words; the shell sends the picture's name, words, a seed and, for a clip, the
seconds and a size. An edit is a PNG and a clip an animated WebP, fetched as
a picture is; beside each, `<out>.json` keeps its provenance. The judge's
answer (each model's scores and the broker's verdict) is the provenance.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time

from . import MediaError, http, storage
from .grant import Grant
from .paint import MAX_PROMPT, POLL_SECONDS, _refusal

SECONDS = (1, 5)
MAX_PICTURE_BYTES = 16 * 1024 * 1024  # what the broker reads back of a stored picture (docs/media.md)
CLIP_SIZES = ("landscape", "portrait")
_KINDS = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg"}


def _kind(head: bytes) -> str:
    for magic, kind in _KINDS.items():
        if head.startswith(magic):
            return kind
    return "webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else ""


def _checked(grant: Grant | None) -> Grant:
    if grant is None:
        raise MediaError("no media grant: edits, clips and the judge run on the lab through the broker, inside a run")
    if grant.expired:
        raise MediaError("this run's media grant has expired")
    return grant


def _words(prompt: str, needed: bool = True) -> str:
    prompt = " ".join((prompt or "").split())
    if (needed or prompt) and (not prompt or len(prompt) > MAX_PROMPT):
        raise MediaError(f"say what you want in 1 to {MAX_PROMPT} characters")
    return prompt


def stored(grant: Grant, picture: str, request=None) -> str:
    """The stored name of `picture`: a local PNG, JPEG or WebP is stored
    first (src-<sha256's first 12>.<kind>); anything else must already be
    a name this run stored."""
    if os.path.isfile(picture):
        size = os.path.getsize(picture)
        if size > MAX_PICTURE_BYTES:
            raise MediaError(f"{picture}: {size // (1024 * 1024)} MiB; the lab takes a picture of at most {MAX_PICTURE_BYTES // (1024 * 1024)} MiB")
        with open(picture, "rb") as handle:
            body = handle.read(MAX_PICTURE_BYTES + 1)
        if len(body) > MAX_PICTURE_BYTES:
            raise MediaError(f"{picture}: over {MAX_PICTURE_BYTES // (1024 * 1024)} MiB; the lab takes a picture of at most that")
        kind = _kind(body[:16])
        if not kind:
            raise MediaError(f"{picture}: not a PNG, JPEG or WebP")
        name = f"src-{hashlib.sha256(body).hexdigest()[:12]}.{kind}"
        # The bytes read and checked above, never the file read again: it may have changed since.
        storage.BrokerStore(grant, request=request or http.request).put_bytes(body, name)
        return name
    if not storage.NAME_RE.fullmatch(picture) or os.path.splitext(picture)[1] not in (".png", ".jpg", ".jpeg", ".webp"):
        raise MediaError(f"{picture!r} is neither a file here nor a picture this run stored (a name like art-1.png)")
    return picture


def _wait(wait) -> float:
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not math.isfinite(wait) or wait < 0:
        raise MediaError("--wait is a finite number of seconds, 0 or more")
    return float(wait)


def _post(grant: Grant, route: str, body: dict, request) -> tuple:
    request = request or http.request
    headers = {"Authorization": f"Bearer {grant.value}", "User-Agent": "shell-media", "Content-Type": "application/json"}
    # Not retried: a second POST would queue a second job (or ask the judge twice).
    answer = request(f"{grant.url}/v1/media/{route}", "POST", json.dumps(body).encode("utf-8"), headers, 300, retries=False)
    if answer[0] == 404:
        # A broker without the route answers 404 to any grant (broker/broker.py MediaPort.handle, NOT_FOUND).
        raise MediaError(f"this broker does not serve /v1/media/{route} yet (docs/media.md, \"Edits, clips and the judge\"): nothing was asked")
    return answer


def _provenance(answer: dict) -> str:
    """The key of the broker's own provenance record; an answer without one is refused, never kept as made."""
    key = answer.get("provenance")
    if not isinstance(key, str) or not key or not storage.NAME_RE.fullmatch(key.rsplit("/", 1)[-1]):
        raise MediaError("the broker answered without its provenance record: nothing is kept")
    return key


def _made(grant: Grant, route: str, body: dict, out: str, want: str, wait: float, request, sleep, clock) -> dict:
    request, sleep, clock = request or http.request, sleep or time.sleep, clock or time.monotonic
    status, _head, raw = _post(grant, route, body, request)
    if status != 202:
        raise MediaError(f"the painter did not take the {route} ({_refusal(status, raw)})")
    try:
        queued = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        queued = None
    job = queued.get("job") if isinstance(queued, dict) else None
    if not isinstance(job, str) or not job.replace("-", "").isalnum() or len(job) > 64:
        raise MediaError("the broker answered with no job")
    provenance = _provenance(queued)
    headers = {"Authorization": f"Bearer {grant.value}", "User-Agent": "shell-media"}
    deadline = clock() + wait  # finite: checked before anything was asked
    while True:
        status, _head, raw = request(f"{grant.url}/v1/media/image/{job}", "GET", None, headers, 60)
        if status == 200:
            break
        if status != 202:
            raise MediaError(f"the {route} could not be made ({_refusal(status, raw)})")
        if clock() >= deadline:
            raise MediaError(f"the {route} was not ready after {int(wait)} s (job {job}; the lab's GPU may be busy): ask again later")
        sleep(POLL_SECONDS)
    if _kind(raw[:16]) != want:
        raise MediaError(f"the broker handed over something that is not a {want.upper()}")
    made = {"schema": 1, "kind": route, **{k: v for k, v in body.items() if k != "seed"}, "seed": queued.get("seed"), "job": job,
            "provenance": provenance,
            "made_on": "the lab's painter", "made_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _write_both(out, raw, made)
    return made


def _staged(out: str, suffix: str) -> str:
    """A new file of its own beside `out`, never a fixed name another run may hold."""
    handle, path = tempfile.mkstemp(prefix="." + os.path.basename(out) + ".", suffix=suffix, dir=os.path.dirname(os.path.abspath(out)))
    os.close(handle)
    return path


def _remove(*paths: str) -> None:
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _write_both(out: str, raw: bytes, made: dict) -> None:
    """The picture and its record, both staged before either replaces what is
    there; a record that cannot be written, or a picture that cannot replace
    the old one, leaves the old pair as it was."""
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    picture, record, kept = _staged(out, ".part"), _staged(out, ".json.part"), ""
    try:
        with open(picture, "wb") as handle:
            handle.write(raw)
        with open(record, "w", encoding="utf-8") as handle:
            json.dump(made, handle, indent=1)
        if os.path.exists(out + ".json"):
            kept = _staged(out, ".json.old")
            os.replace(out + ".json", kept)
        os.replace(record, out + ".json")
        try:
            os.replace(picture, out)
        except BaseException:
            if kept:
                os.replace(kept, out + ".json")
                kept = ""
            else:
                _remove(out + ".json")
            raise
    finally:
        _remove(picture, record, *([kept] if kept else []))


def edit(grant: Grant | None, picture: str, prompt: str, out: str, seed: int | None = None, wait: float = 900.0,
         request=None, sleep=None, clock=None) -> dict:
    """A stored picture changed by the words (Qwen-Image-Edit on the lab), written
    to `out` as a PNG with its provenance in `out`.json. Returns the provenance."""
    grant = _checked(grant)
    prompt, wait = _words(prompt), _wait(wait)
    body = {"picture": stored(grant, picture, request), "prompt": prompt}
    if seed is not None:
        body["seed"] = seed
    return _made(grant, "edit", body, out, "png", wait, request, sleep, clock)


def animate(grant: Grant | None, picture: str, prompt: str, out: str, seconds: int = 2, size: str = "landscape", seed: int | None = None,
            wait: float = 900.0, request=None, sleep=None, clock=None) -> dict:
    """A clip of 1 to 5 seconds from a stored picture (Wan 2.2 TI2V-5B on the lab),
    written to `out` as an animated WebP with its provenance in `out`.json."""
    grant = _checked(grant)
    prompt, wait = _words(prompt), _wait(wait)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not SECONDS[0] <= seconds <= SECONDS[1]:
        raise MediaError(f"a clip is {SECONDS[0]} to {SECONDS[1]} seconds")
    if size not in CLIP_SIZES:
        raise MediaError(f"{size!r} is not a clip size: {', '.join(CLIP_SIZES)}")
    body = {"picture": stored(grant, picture, request), "prompt": prompt, "seconds": seconds, "size": size}
    if seed is not None:
        body["seed"] = seed
    return _made(grant, "animate", body, out, "webp", wait, request, sleep, clock)


def judge(grant: Grant | None, candidate: str, reference: str, out: str, prompt: str = "", request=None) -> dict:
    """The lab's vision models score `candidate` against `reference` (both stored
    first when they are local files); the broker decides the verdict, keep or
    redo, from the scores. Written to `out` as JSON and returned."""
    grant = _checked(grant)
    prompt = _words(prompt, needed=False)
    body = {"candidate": stored(grant, candidate, request), "reference": stored(grant, reference, request)}
    if prompt:
        body["prompt"] = prompt
    status, _head, raw = _post(grant, "judge", body, request)
    if status != 200:
        raise MediaError(f"the judge did not answer ({_refusal(status, raw)})")
    try:
        answer = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        answer = None
    if not isinstance(answer, dict) or answer.get("verdict") not in ("keep", "redo") or not isinstance(answer.get("judges"), list):
        raise MediaError("the judge's answer was not a verdict")
    provenance = _provenance(answer)
    made = {"schema": 1, "kind": "judge", **body, "verdict": answer["verdict"], "keep_at": answer.get("keep_at"), "judges": answer["judges"],
            "provenance": provenance,
            "judged_on": "the lab's vision models", "judged_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    staged = _staged(out, ".part")
    try:  # the new verdict written whole before it replaces an old one
        with open(staged, "w", encoding="utf-8") as handle:
            json.dump(made, handle, indent=1)
        os.replace(staged, out)
    finally:
        _remove(staged)
    return made
