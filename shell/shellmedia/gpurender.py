"""Final renders on the lab's GPU (docs/media.md, "Renders on the lab's GPU").

    gpurender.make(grant, "ship.glb", {"kind": "turntable", "look": "hologram", "frames": 120}, out="out/ship")

The model file and a recipe go to the broker, which queues them on the lab's
GPU render job (lab-infra helm/blender-render: Blender's Cycles on the RTX 5090,
the same recipes as the shell's `blender-render`, never a script) with this run
as the job's owner. The kit asks for the job until it is done, then fetches
its files into `out`: a still's PNG, or a turntable's clip and first frame
(`frames=True` for every frame). Free, on the lab's GPU, queued behind other GPU
work; nothing leaves the lab.

`out`/render.json keeps what was asked and what the render said (its device,
samples, seconds, the model's size and faces), so the same render can be asked
again.
"""

from __future__ import annotations

import json
import os
import re
import time

from . import MediaError, http
from .grant import Grant

MODEL_TYPES = (".glb", ".fbx", ".obj", ".stl", ".ply", ".usdc", ".usdz", ".blend")
MAX_MODEL_BYTES = 48 * 1024 * 1024
POLL_SECONDS = 10.0
_FILE_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")


def _refusal(status: int, raw: bytes) -> str:
    try:
        why = json.loads(raw.decode("utf-8")).get("error", "")
    except (ValueError, AttributeError):
        why = ""
    return f"{status} {why}".strip()


def recipe(kind: str, look: str = "studio", size: str = "", samples: int | None = None, frames: int | None = None, fps: int | None = None,
           video: str = "", transparent: bool = False, yaw: float | None = None, pitch: float | None = None, color: str = "") -> dict:
    """A recipe from the command's options; the render job checks it against its shape."""
    out: dict = {"kind": kind, "look": look}
    if size:
        match = re.fullmatch(r"([0-9]{2,5})x([0-9]{2,5})", size)
        if not match:
            raise MediaError("--size is WIDTHxHEIGHT, such as 2048x2048")
        out["size"] = [int(match.group(1)), int(match.group(2))]
    for key, value in (("samples", samples), ("frames", frames), ("fps", fps), ("yaw", yaw), ("pitch", pitch)):
        if value is not None:
            out[key] = value
    if video:
        out["video"] = video
    if transparent:
        out["transparent"] = True
    if color:
        out["color"] = color
    return out


def make(grant: Grant | None, model: str, wanted: dict, out: str, frames: bool = False, wait: float = 3600.0,
         request=http.request, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Asks for one render and writes its files to the folder `out`. Returns
    {job, files, result}, also written to `out`/render.json."""
    if grant is None:
        raise MediaError("no media grant: final renders run on the lab's GPU through the broker, inside a run")
    if grant.expired:
        raise MediaError("this run's media grant has expired")
    name = os.path.basename(model)
    if not name.lower().endswith(MODEL_TYPES):
        raise MediaError(f"a model is one of {', '.join(MODEL_TYPES)} (one file: convert a .gltf with `blender-render convert` first)")
    try:
        size = os.path.getsize(model)
    except OSError:
        raise MediaError(f"{model}: no such file") from None
    if not 0 < size <= MAX_MODEL_BYTES:
        raise MediaError(f"{model} is {size >> 20} MiB; at most {MAX_MODEL_BYTES >> 20} (`blender-render convert --decimate` makes it smaller)")
    with open(model, "rb") as handle:
        body = handle.read()
    headers = {"Authorization": f"Bearer {grant.value}", "User-Agent": "shell-media"}
    # Not retried: a second POST would queue a second render.
    status, _head, raw = request(grant.url + "/v1/media/render", "POST", body,
                                 {**headers, "Content-Type": "application/octet-stream", "X-Render-Model": name,
                                  "X-Render-Recipe": json.dumps(wanted, separators=(",", ":"))}, 180, retries=False)
    if status != 202:
        raise MediaError(f"the lab's GPU render job did not take the render ({_refusal(status, raw)})")
    job = json.loads(raw.decode("utf-8")).get("job")
    if not isinstance(job, str) or not re.fullmatch(r"[0-9a-f]{32}", job):
        raise MediaError("the broker answered with no job")
    deadline = clock() + wait
    while True:
        status, _head, raw = request(f"{grant.url}/v1/media/render/{job}", "GET", None, headers, 60)
        if status == 200:
            break
        if status != 202:
            raise MediaError(f"the render could not be followed ({_refusal(status, raw)})")
        if clock() >= deadline:
            raise MediaError(f"the render was not done after {int(wait)} s (job {job}; the lab's GPU may be busy): ask for it again later")
        sleep(POLL_SECONDS)
    view = json.loads(raw.decode("utf-8"))
    if view.get("state") != "done":
        raise MediaError(f"the render failed: {view.get('error') or 'no reason given'}")
    names = [f["name"] for f in view.get("files") or [] if isinstance(f, dict) and isinstance(f.get("name"), str) and _FILE_RE.fullmatch(f["name"])]
    if not frames:
        first = sorted(n for n in names if n.startswith("frames-"))[:1]
        names = [n for n in names if not n.startswith("frames-")] + first
    os.makedirs(out, exist_ok=True)
    written = []
    for file_name in names:
        status, _head, data = request(f"{grant.url}/v1/media/render/{job}/{file_name}", "GET", None, headers, 300, max_bytes=128 * 1024 * 1024)
        if status != 200:
            raise MediaError(f"{file_name} could not be fetched ({_refusal(status, data)})")
        path = os.path.join(out, file_name)
        with open(path + ".part", "wb") as handle:
            handle.write(data)
        os.replace(path + ".part", path)
        written.append(path)
    made = {"schema": 1, "job": job, "model": name, "recipe": wanted, "result": view.get("result") or {}, "seconds": view.get("seconds"),
            "files": [os.path.basename(p) for p in written], "made_on": "the lab's GPU render job",
            "made_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with open(os.path.join(out, "render.json"), "w", encoding="utf-8") as handle:
        json.dump(made, handle, indent=1)
    return made
