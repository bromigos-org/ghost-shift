"""A change's proof, made and attached in one go (docs/media.md, "Proof of a change").

    media proof --before before.png --after after.png --title "Cards say why they wait" -o out/
    media proof --before before.png --url http://127.0.0.1:3000/cards --title "..." -o out/   (the after captured here)

From a before and an after picture of the change (given, or captured by the
kit itself from a page or an app on a virtual display) it makes four files,
each stored as this run's proof under a fixed name, so the engine's proof
reader (scripts/agentlib/proof.py) sees one before/after pair, a looping
GIF and a narrated demo:

    frame-proof-before.png   kind image, state before, the before's caption
    frame-proof-after.png    kind image, state after, the after's caption
    loop-proof.gif           kind loop: the framed before, then the framed after
    youtube-proof.mp4        kind video: the same two, narrated in the lab's voice

The GIF and the demo are drawn from the framed PNGs, never the raw pictures,
so a WebP or an odd-sized screenshot gets them too.

Each of the four stands alone: one this run already stored (by its name, in
this run's media.json) is neither made nor stored again, so a retry after a
failure makes only what is missing. A stored frame is never drawn again:
the loop and the demo use its local copy only when that is the very file
stored, and otherwise the command stops, so they cannot disagree with the
attached pair. Both media.json files it writes (the output's and, in a
run, AGENT_OUT's) are read first; one that exists but cannot be read or is
not the kit's stops the command and says so: treating it as empty would
make and store everything again. A captured page's address is shown (in
the log and on its frame) as scheme, host, port and path only. Without a store (no grant, no
SHELL_MEDIA_STORE=local) the files stay here and the command says so.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.parse

from . import MediaError, captions, cut as cut_mod, export as export_mod, ffmpeg, frame, manifest, narrate as narrate_mod, record, script
from . import still as still_mod

NAMES = {"before": "frame-proof-before.png", "after": "frame-proof-after.png", "loop": "loop-proof.gif", "demo": "youtube-proof.mp4"}
KINDS = {"before": "image", "after": "image", "loop": "loop", "demo": "video"}
ORDER = ("before", "after", "loop", "demo")
LOOP_HOLD = 3.0       # seconds the loop shows each side
MIN_DEMO = 6.0        # the shortest demo, before and after together
# The takes are drawn at the kit's own take size, as `media make --still`
# draws them; YouTube's export scales the master to 1920x1080 itself. At
# 1920x1080 ffmpeg's push-in peaked at 0.8 to 1.2 GB (20 to 96 x264
# threads), past the 768 MiB a container gets in CI's Docker daemon.
VIDEO_SIZE = record.DEFAULT_SIZE
FILE = "proof.json"


def stored(record_dir: str) -> dict:
    """What this run stored already, by name: the entries of media.json
    with a key. No file is nothing stored; a file that cannot be read, does
    not parse or is not the kit's is an error, never an empty list."""
    path = os.path.join(record_dir, manifest.FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as error:
        raise MediaError(f"{path} cannot be read ({getattr(error, 'strerror', None) or type(error).__name__}); "
                         "nothing was made, since what is stored already cannot be told") from None
    try:
        data = json.loads(text)
    except ValueError as error:
        raise MediaError(f"{path} is not JSON ({error.msg}, line {error.lineno}); nothing was made, since what is stored already cannot be told") from None
    if not isinstance(data, dict) or data.get("schema") != manifest.SCHEMA or not isinstance(data.get("items"), list):
        raise MediaError(f"{path} is not the kit's media.json (schema {manifest.SCHEMA} with a list of items); nothing was made")
    return {item["name"]: item for item in data["items"]
            if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("key"), str) and item["key"]}


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _line(text: str, most: int = 120) -> str:
    return " ".join((text or "").split())[:most]


def shown_url(url: str) -> str:
    """A capture's address as it may be shown, in the log and on the frame:
    scheme, host, port and path only. A user name or password, the query and
    the fragment are dropped, since a page's address can carry a sign-in or a
    private id there."""
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "(an address that does not parse)"
    if ":" in host:
        host = f"[{host}]"
    return urllib.parse.urlunsplit((parts.scheme, host + port, parts.path, "", ""))


def _state_url(opts, state: str) -> str:
    return opts.before_url if state == "before" else opts.url


def capture(state: str, opts, out: str, log) -> str:
    """The `state` picture taken here: from a page (its URL) or from an app
    on a fresh virtual display. Returns the PNG's path."""
    size = record.parse_size(opts.size)
    path = os.path.join(out, f"captured-{state}.png")
    url = _state_url(opts, state)
    if url:
        log(f"capturing the {state} from {shown_url(url)} ...")
        record.shot_url(url, path, size=size, wait=opts.wait)
    elif state == "after" and opts.display is not None:
        log(f"capturing the {state} on a virtual display ...")
        record.shot_display(path, display=opts.display or None, size=size, command=opts.command, warmup=opts.warmup)
    else:
        how = "--before FILE or --before-url URL" if state == "before" else "--after FILE, --url URL or --display -c APP"
        raise MediaError(f"a proof needs {'a before' if state == 'before' else 'an after'} picture: give {how}")
    return path


def _spec(opts, state: str, caption: str) -> frame.Spec:
    url = shown_url(_state_url(opts, state))  # each side shows its own page's address, or none
    return frame.Spec(look=opts.look, size=opts.frame_size, window="browser" if url else "window",
                      url=_line(url, frame.LIMITS["url"]), title="Before" if state == "before" else "After",
                      subtitle=_line(opts.title, frame.LIMITS["subtitle"]), caption=_line(caption, frame.LIMITS["caption"]),
                      badge=_line(opts.badge, frame.LIMITS["badge"]))


def _narration(opts) -> list:
    given = [bool(opts.brief), bool(opts.text), bool(opts.receipt)]
    if sum(given) > 1:
        raise MediaError("say what to narrate with at most one of --brief FILE, --text TEXT or --receipt FILE")
    if opts.brief:
        with open(opts.brief, encoding="utf-8") as handle:
            return script.from_brief(handle.read())
    if opts.receipt:
        with open(opts.receipt, encoding="utf-8") as handle:
            return script.from_receipt(json.load(handle))
    if opts.text:
        return script.from_text(opts.text)
    return script.from_text(f"{_line(opts.title)}. Before: {opts.before_caption}. After: {opts.after_caption}.")


def _two(first: str, second: str, out: str) -> str:
    """Two silent takes of the same size, one after the other."""
    ffmpeg.run(["-i", first, "-i", second, "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]", "-map", "[v]", "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(still_mod.FPS), out])
    return out


def make_loop(before_png: str, after_png: str, out: str, work: str) -> str:
    """The looping GIF: the framed before, then the framed after."""
    first, second = os.path.join(work, "loop-before.mp4"), os.path.join(work, "loop-after.mp4")
    still_mod.render(still_mod.load(before_png), first, LOOP_HOLD, size=VIDEO_SIZE)
    still_mod.render(still_mod.load(after_png), second, LOOP_HOLD, size=VIDEO_SIZE)
    take = _two(first, second, os.path.join(work, "loop-take.mp4"))
    return export_mod.gif(take, out, 0.0, 2 * LOOP_HOLD)


def make_demo(before_png: str, after_png: str, out: str, work: str, lines: list, voice, voice_name: str, verify: bool, log) -> str:
    """The narrated demo: the framed before, then the framed after, for as
    long as the narration lasts, with chapters from it."""
    script.save(lines, os.path.join(work, "script.json"))
    narration = narrate_mod.narrate(lines, voice, voice_name, work, verify=verify, log=log)
    captions.write(narration, work)
    total = max(MIN_DEMO, narration["seconds"] + cut_mod.TAIL)
    first, second = os.path.join(work, "demo-before.mp4"), os.path.join(work, "demo-after.mp4")
    still_mod.render(still_mod.load(before_png), first, total / 2, size=VIDEO_SIZE)
    still_mod.render(still_mod.load(after_png), second, total - total / 2, size=VIDEO_SIZE)
    take = _two(first, second, os.path.join(work, "demo-take.mp4"))
    master = os.path.join(work, "demo-master.mp4")
    cut_mod.cut(take, master, audio=os.path.join(work, "narration.wav"))
    return export_mod.youtube(master, out, captions.chapters(narration))


def _attach(store, path: str, part: str, caption: str, out: str) -> dict:
    done = store.put(path, NAMES[part])
    done["kind"] = KINDS[part]
    if part in ("before", "after"):
        done["state"] = part
    if caption:
        done["caption"] = caption
    manifest.record(out, store.name, store.bucket, [done])  # <out>/media.json and, in a run, AGENT_OUT's
    return done


def _reconcile(dirs: list, listed: dict, have: dict, source: dict, log) -> None:
    """A part of the proof stored already but listed in only one of the two
    media.json files (say a run that stopped between the two writes, or an
    earlier command run with another -o) is written into the other one too,
    as it was stored: nothing is uploaded again, and AGENT_OUT's list, which
    the receipt and the engine's proof reader read, holds the whole proof."""
    for record_dir in dirs:
        absent = [have[name] for name in NAMES.values() if name in have and name not in listed[record_dir]]
        if not absent:
            continue
        origin = manifest._read(os.path.join(source[absent[0]["name"]], manifest.FILE))  # noqa: SLF001 - checked whole by stored()
        os.makedirs(record_dir, exist_ok=True)
        manifest.merge(os.path.join(record_dir, manifest.FILE), origin.get("store", ""), origin.get("bucket", ""), absent)
        log(f"{os.path.join(record_dir, manifest.FILE)}: listed {', '.join(item['name'] for item in absent)} as stored already")


def make(opts, store, voice_for, log) -> dict:
    """Make what is missing of the four and attach each as soon as it is
    made. `voice_for()` gives the voice, asked only when the demo is made.
    Returns the listing also written to <out>/proof.json."""
    out = opts.output
    title = _line(opts.title)
    if not title:
        raise MediaError("say what the change is with --title")
    os.makedirs(out, exist_ok=True)
    # Both manifests _attach writes (<out>'s and, in a run, AGENT_OUT's) are
    # read and checked before anything is made: either one that is broken
    # stops it, and what either lists counts as stored.
    dirs = list(dict.fromkeys(filter(None, (out, os.environ.get("AGENT_OUT", "")))))
    listed = {record_dir: stored(record_dir) for record_dir in dirs}
    have, source = {}, {}
    for record_dir in dirs:
        for name, item in listed[record_dir].items():
            have[name] = item
            source.setdefault(name, record_dir)
    _reconcile(dirs, listed, have, source, log)
    missing = [part for part in ORDER if NAMES[part] not in have]
    captions_by_state = {"before": _line(opts.before_caption) or f"{title}, before", "after": _line(opts.after_caption) or f"{title}, after"}
    captions_by_part = dict(captions_by_state, loop=f"{title}: before, then after", demo=f"{title}: narrated demo")
    listing = {"schema": 1, "title": title, "parts": {}}
    for part in ORDER:
        if part not in missing:
            listing["parts"][part] = {"name": NAMES[part], "kind": KINDS[part], "key": have[NAMES[part]]["key"], "made": False}
            log(f"{NAMES[part]}: stored already, not made again")
    if missing:
        lines = _narration(opts) if "demo" in missing else []  # a bad brief stops it before anything is drawn
        work = os.path.join(out, "proof-work")
        os.makedirs(work, exist_ok=True)
        framed, draw = {}, []
        for state in ("before", "after"):
            local = os.path.join(out, NAMES[state])
            kept = have.get(NAMES[state])
            framed[state] = local
            if not kept:
                draw.append(state)
            elif not (os.path.isfile(local) and kept.get("sha256") == _sha256(local)):
                # A stored frame is never drawn again: the loop and the demo
                # must show the very pair that is attached.
                raise MediaError(f"{NAMES[state]} is stored already, but {local} is missing or is not the stored file (its SHA-256 differs); "
                                 "put the stored frame back there to make the rest, since a frame drawn again could differ from the "
                                 "attached one. Nothing was made")
        # Every picture is at hand before anything is drawn: a missing one stops it with nothing made.
        given = {"before": opts.before, "after": opts.after}
        for state in draw:
            if not given[state] and not (opts.before_url if state == "before" else (opts.url or opts.display is not None)):
                capture(state, opts, out, log)  # says what to give
        sources = {state: given[state] or capture(state, opts, out, log) for state in draw}
        for state in draw:
            done = frame.make(_spec(opts, state, captions_by_state[state]), sources[state], framed[state])
            log(f"{framed[state]} ({done['width']}x{done['height']})")
        for part in missing:
            path = os.path.join(out, NAMES[part])
            if part == "loop":
                log("making the loop ...")
                make_loop(framed["before"], framed["after"], path, work)
            elif part == "demo":
                log("narrating the demo ...")
                make_demo(framed["before"], framed["after"], path, work, lines, voice_for(), opts.voice, not opts.no_verify, log)
            entry = {"name": NAMES[part], "kind": KINDS[part], "path": path, "made": True}
            if store is not None:
                done = _attach(store, path, part, captions_by_part[part], out)
                entry["key"] = done["key"]
                log(f"stored {NAMES[part]} -> {done['bucket']}/{done['key']}")
            listing["parts"][part] = entry
        if store is None:
            log("not attached: this shell has no store (a run's media grant, or SHELL_MEDIA_STORE=local); the files are in " + out)
    listing["parts"] = {part: listing["parts"][part] for part in ORDER}
    with open(os.path.join(out, FILE + ".part"), "w", encoding="utf-8") as handle:
        json.dump(listing, handle, indent=1)
    os.replace(os.path.join(out, FILE + ".part"), os.path.join(out, FILE))
    return listing
