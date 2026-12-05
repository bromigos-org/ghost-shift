"""Pictures made on the lab's own painter (docs/media.md, "Pictures made on the lab").

    paint.make(grant, "a lighthouse at dusk, painted", size="landscape", out="art.png")

The broker queues the picture on the lab's ComfyUI with its own fixed graph
(the shell sends words, a size and a seed, never a graph) and answers with a
job; the kit asks for the job until the PNG is ready. Free, on the lab's GPU,
queued behind other GPU work; no paid provider is ever asked from here.

Beside the PNG, `<out>.json` keeps its provenance: the prompt, the size, the
seed, the job and when it was made, so the same picture can be asked again.
"""

from __future__ import annotations

import json
import os
import time

from . import MediaError, http
from .grant import Grant

SIZES = ("square", "landscape", "portrait")
MAX_PROMPT = 1500
POLL_SECONDS = 5.0


def _refusal(status: int, raw: bytes) -> str:
    try:
        why = json.loads(raw.decode("utf-8")).get("error", "")
    except (ValueError, AttributeError):
        why = ""
    return f"{status} {why}".strip()


def make(grant: Grant | None, prompt: str, out: str, size: str = "square", seed: int | None = None, wait: float = 900.0,
         request=http.request, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Asks for one picture and writes it to `out` (and its provenance to
    `out`.json). Returns the provenance."""
    if grant is None:
        raise MediaError("no media grant: pictures are made on the lab's painter through the broker, inside a run")
    if grant.expired:
        raise MediaError("this run's media grant has expired")
    prompt = " ".join((prompt or "").split())
    if not prompt or len(prompt) > MAX_PROMPT:
        raise MediaError(f"say what to paint in 1 to {MAX_PROMPT} characters")
    if size not in SIZES:
        raise MediaError(f"{size!r} is not a size: {', '.join(SIZES)}")
    body = {"prompt": prompt, "size": size}
    if seed is not None:
        body["seed"] = seed
    headers = {"Authorization": f"Bearer {grant.value}", "User-Agent": "shell-media"}
    # Not retried: a second POST would queue a second picture.
    status, _head, raw = request(grant.url + "/v1/media/image", "POST", json.dumps(body).encode("utf-8"), {**headers, "Content-Type": "application/json"},
                                 60, retries=False)
    if status != 202:
        raise MediaError(f"the painter did not take the picture ({_refusal(status, raw)})")
    queued = json.loads(raw.decode("utf-8"))
    job = queued.get("job")
    if not isinstance(job, str) or not job.replace("-", "").isalnum() or len(job) > 64:
        raise MediaError("the broker answered with no job")
    deadline = clock() + wait
    while True:
        status, _head, raw = request(f"{grant.url}/v1/media/image/{job}", "GET", None, headers, 60)
        if status == 200:
            break
        if status != 202:
            raise MediaError(f"the picture could not be made ({_refusal(status, raw)})")
        if clock() >= deadline:
            raise MediaError(f"the picture was not ready after {int(wait)} s (job {job}; the lab's GPU may be busy): ask again later")
        sleep(POLL_SECONDS)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise MediaError("the broker handed over something that is not a PNG")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out + ".part", "wb") as handle:
        handle.write(raw)
    os.replace(out + ".part", out)
    made = {"schema": 1, "prompt": prompt, "size": size, "seed": queued.get("seed"), "job": job, "made_on": "the lab's painter",
            "made_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with open(out + ".json", "w", encoding="utf-8") as handle:
        json.dump(made, handle, indent=1)
    return made
