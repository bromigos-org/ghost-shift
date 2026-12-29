"""`media`: the shell media kit's command line (docs/media.md).

    media shot URL -o page.png                         a screenshot of a page
    media shot --display -c "app --flag" -o app.png     ... of an app on a virtual display
    media record URL -s 20 -o take.mp4 [--script tour.py]
    media record --display -c "app" -s 20 -o take.mp4
    media narrate --brief brief.md --voice vector -o work/
    media caption work/narration.json -o work/
    media cut take.mp4 --audio work/narration.wav [--trim 2-9 ...] -o master.mp4
    media export master.mp4 --narration work/narration.json --captions work/ -o out/
    media upload out/youtube-16x9.mp4 ...
    media paint "a lighthouse at dusk" --size landscape -o art.png   a picture made on the lab's painter
    media edit art-1.png "make the hologram cyan" --seed 7 -o art-2.png   a stored picture changed by words, on the lab
    media animate art-2.png "it flickers and turns" --seconds 2 -o loop.webp   a 1 to 5 s clip of it, on the lab
    media judge art-2.png --against art-1.png -o verdict.json   the lab's cast judge: scores and keep or redo
    media render after.png --state after --caption "..."   a visual ticket's render, for the design judge
    media frame shot.png --title "..." --attach after --caption "..." -o framed.png   a screenshot on a brand frame, as proof
    media proof --before b.png --after a.png --title "..." -o out/   a change's proof: framed pair, loop and narrated demo, attached
    media judge BEFORE.png AFTER.png --acceptance done.md -o verdict/   the design judge on pictures given by hand
    media make URL --brief brief.md --voice vector -o out/    all of it, in order
    media make --still shot.png --brief brief.md -o out/      ... from one screenshot
    media voices | media doctor

Voices are names (`vector`, a ghost's assigned voice), never audio: no one's
likeness is ever cloned. Everything is a draft; nothing is published.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys

from . import MediaError, __version__, captions, cut as cut_mod, export as export_mod, ffmpeg, grant as grant_mod, manifest, narrate as narrate_mod
from . import emailshot, record, script, still as still_mod, storage, voice as voice_mod


def _lines(args) -> list[script.Line]:
    given = [bool(args.brief), bool(args.text), bool(args.receipt)]
    if sum(given) != 1:
        raise MediaError("say what to narrate with exactly one of --brief FILE, --text TEXT or --receipt FILE")
    if args.brief:
        with open(args.brief, encoding="utf-8") as handle:
            return script.from_brief(handle.read())
    if args.receipt:
        with open(args.receipt, encoding="utf-8") as handle:
            return script.from_receipt(json.load(handle))
    return script.from_text(args.text)


def _voice(args):
    return voice_mod.from_environment(getattr(args, "voice_backend", "") or "", grant_mod.load())


def _store(args):
    if getattr(args, "no_upload", False):
        return None
    return storage.from_environment(getattr(args, "store", "") or "", grant_mod.load())


def _say(text: str) -> None:
    print(text, flush=True)


def cmd_shot(args) -> int:
    size = record.parse_size(args.size)
    if args.display is not None:
        record.shot_display(args.output, display=args.display or None, size=size, command=args.command, warmup=args.warmup)
    else:
        if not args.url:
            raise MediaError("give a URL, or --display for a virtual display")
        record.shot_url(args.url, args.output, size=size, full_page=args.full_page, wait=args.wait)
    _say(args.output)
    return 0


def cmd_email_shot(args) -> int:
    """A picture of an email, for its card on a page (docs/pages.md, "Email cards"): its HTML cleaned and drawn offline."""
    if args.file == "-":
        source = sys.stdin.read()
    else:
        with open(args.file, encoding="utf-8") as handle:
            source = handle.read()
    info = emailshot.shoot(source, args.output, hosts=args.image_host, width=args.width)
    _say(f"{args.output} ({info['width']}x{info['height']}{', cut at the bottom' if info['cut'] else ''})")
    return 0


def cmd_record(args) -> int:
    size = record.parse_size(args.size)
    if args.display is not None:
        info = record.record_display(args.output, args.seconds, display=args.display or None, size=size, command=args.command, warmup=args.warmup)
    else:
        if not args.url:
            raise MediaError("give a URL, or --display for a virtual display")
        info = record.record_url(args.url, args.output, args.seconds, size=size, script=args.script)
    _say(f"{args.output} ({info['seconds']} s)")
    return 0


def _narrate(args, out_dir: str) -> dict:
    lines = _lines(args)
    os.makedirs(out_dir, exist_ok=True)
    script.save(lines, os.path.join(out_dir, "script.json"))
    with open(os.path.join(out_dir, "script.txt"), "w", encoding="utf-8") as handle:
        handle.write(script.as_text(lines))
    return narrate_mod.narrate(lines, _voice(args), args.voice, out_dir, verify=not args.no_verify, log=_say)


def cmd_narrate(args) -> int:
    result = _narrate(args, args.output)
    score = "" if result["min_score"] is None else f", Whisper heard at least {result['min_score']:.0%} of every line"
    _say(f"{os.path.join(args.output, 'narration.wav')} ({result['seconds']} s, {len(result['lines'])} lines, voice {result['voice']}{score})")
    return 0


def cmd_caption(args) -> int:
    paths = captions.write(narrate_mod.load(args.narration), args.output)
    _say("\n".join(paths.values()))
    return 0


def cmd_cut(args) -> int:
    trims = [cut_mod.parse_trim(t) for t in args.trim] if args.trim else None
    info = cut_mod.cut(args.video, args.output, audio=args.audio, trims=trims)
    _say(f"{args.output} ({info['seconds']} s)")
    return 0


def _upload(store, items: list[dict], out_dir: str) -> list[dict]:
    stored = []
    for item in items:
        done = store.put(item["path"], item["name"])
        done["kind"] = item["kind"]
        for extra in ("state", "caption"):
            if item.get(extra):
                done[extra] = item[extra]
        stored.append(done)
        _say(f"stored {item['name']} -> {done['bucket']}/{done['key']}")
    manifest.record(out_dir, store.name, store.bucket, stored)
    return stored


def _export(args, master: str, out_dir: str, narration: dict | None, captions_dir: str | None) -> list[dict]:
    formats = tuple(f.strip() for f in args.formats.split(",") if f.strip()) if args.formats else export_mod.FORMATS
    items = export_mod.export(master, out_dir, formats, narration=narration, captions_dir=captions_dir, title=args.title or "",
                              loop_start=args.loop_start, loop_seconds=args.loop_seconds, thumb_at=args.thumb_at)
    for item in items:
        _say(f"{item['path']} ({os.path.getsize(item['path']) // 1024} KiB)")
    store = _store(args)
    if store is not None:
        _upload(store, items, out_dir)
    return items


def cmd_export(args) -> int:
    narration = narrate_mod.load(args.narration) if args.narration else None
    _export(args, args.master, args.output, narration, args.captions)
    return 0


def cmd_upload(args) -> int:
    store = storage.from_environment(args.store or "", grant_mod.load())
    if store is None:
        raise MediaError("no store: this shell has no media grant (set SHELL_MEDIA_STORE=local and SHELL_MEDIA_STORE_DIR for a local one)")
    items = [{"path": p, "name": os.path.basename(p).lower(), "kind": args.kind} for p in args.files]
    _upload(store, items, os.path.dirname(os.path.abspath(args.files[0])))
    return 0


def cmd_paint(args) -> int:
    """A picture made on the lab's own painter, through the broker (docs/media.md,
    "Pictures made on the lab"); with --store, kept as this run's art: kind
    image, art-<n>.png, captioned with the prompt, with its provenance beside it."""
    from . import paint  # noqa: PLC0415 - only this command needs it

    made = paint.make(grant_mod.load(), args.prompt, args.output, size=args.size, seed=args.seed, wait=args.wait)
    _say(f"{args.output} (seed {made['seed']})")
    if not args.store:
        return 0
    store = storage.from_environment("" if args.store == "run" else args.store, grant_mod.load())
    if store is None:
        raise MediaError("no store: this shell has no media grant (set SHELL_MEDIA_STORE=local and SHELL_MEDIA_STORE_DIR for a local one)")
    out = os.environ.get("AGENT_OUT", "") or os.path.dirname(os.path.abspath(args.output))
    listed = manifest._read(os.path.join(out, manifest.FILE))  # noqa: SLF001 - the kit's own manifest
    n = 1 + sum(1 for item in listed["items"] if isinstance(item, dict) and str(item.get("name", "")).startswith("art-") and item.get("kind") == "image")
    _upload(store, [{"path": args.output, "name": f"art-{n}.png", "kind": "image", "caption": made["prompt"][:120]},
                    {"path": args.output + ".json", "name": f"art-{n}.json", "kind": "file"}], out)
    return 0


def _store_made(args, made: dict, stem: str, ext: str) -> None:
    """An edit or a clip kept as this run's art: <stem>-<n>.<ext> (kind image),
    captioned with the words, its provenance beside it as <stem>-<n>.json."""
    store = storage.from_environment("" if args.store == "run" else args.store, grant_mod.load())
    if store is None:
        raise MediaError("no store: this shell has no media grant (set SHELL_MEDIA_STORE=local and SHELL_MEDIA_STORE_DIR for a local one)")
    out = os.environ.get("AGENT_OUT", "") or os.path.dirname(os.path.abspath(args.output))
    listed = manifest._read(os.path.join(out, manifest.FILE))  # noqa: SLF001 - the kit's own manifest
    n = 1 + sum(1 for item in listed["items"] if isinstance(item, dict) and str(item.get("name", "")).startswith(f"{stem}-")
                and str(item.get("name", "")).endswith(f".{ext}"))
    _upload(store, [{"path": args.output, "name": f"{stem}-{n}.{ext}", "kind": "image", "caption": made["prompt"][:120]},
                    {"path": args.output + ".json", "name": f"{stem}-{n}.json", "kind": "file"}], out)


def _wait_seconds(text: str) -> float:
    """--wait: a finite number of seconds, 0 or more (inf or nan would never time out)."""
    try:
        wait = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of seconds") from None
    if not math.isfinite(wait) or wait < 0:
        raise argparse.ArgumentTypeError("a finite number of seconds, 0 or more")
    return wait


def cmd_edit(args) -> int:
    """A stored picture changed by words on the lab's painter (docs/media.md,
    "Edits, clips and the judge"); a local file is stored first."""
    from . import labchange  # noqa: PLC0415 - only this command needs it

    made = labchange.edit(grant_mod.load(), args.picture, args.prompt, args.output, seed=args.seed, wait=args.wait)
    _say(f"{args.output} (from {made['picture']}, seed {made['seed']})")
    if args.store:
        _store_made(args, made, "edit", "png")
    return 0


def cmd_animate(args) -> int:
    """A 1 to 5 second clip of a stored picture on the lab's painter, as an
    animated WebP (docs/media.md, "Edits, clips and the judge")."""
    from . import labchange  # noqa: PLC0415 - only this command needs it

    made = labchange.animate(grant_mod.load(), args.picture, args.prompt, args.output, seconds=args.seconds, size=args.size, seed=args.seed,
                             wait=args.wait)
    _say(f"{args.output} ({made['seconds']} s from {made['picture']}, seed {made['seed']})")
    if args.store:
        _store_made(args, made, "clip", "webp")
    return 0


def cmd_cast_judge(args) -> int:
    """The lab's cast judge through the broker: one candidate against a
    reference; exits 0 on keep, 2 on redo."""
    from . import labchange  # noqa: PLC0415 - only this command needs it

    if len(args.pictures) != 1 or args.acceptance:
        raise MediaError("media judge CANDIDATE --against REFERENCE: one candidate, and no --acceptance (that is the design judge)")
    made = labchange.judge(grant_mod.load(), args.pictures[0], args.against, args.output, prompt=args.prompt)
    _say(f"{args.output}: {made['verdict']} " + ", ".join(f"{j.get('model')} {json.dumps(j.get('scores'), sort_keys=True)}" for j in made["judges"]))
    print("judge: " + json.dumps({k: made[k] for k in ("verdict", "candidate", "reference")}))
    return 0 if made["verdict"] == "keep" else 2


def cmd_gpu_render(args) -> int:
    """A final Blender render on the lab's GPU, through the broker (docs/media.md,
    "Renders on the lab's GPU"): the model and a recipe, never a script."""
    from . import gpurender  # noqa: PLC0415 - only this command needs it

    wanted = gpurender.recipe(args.kind, look=args.look, size=args.size, samples=args.samples, frames=args.frames, fps=args.fps,
                              video=args.video, transparent=args.transparent, yaw=args.yaw, pitch=args.pitch, color=args.color)
    made = gpurender.make(grant_mod.load(), args.model, wanted, args.output, frames=args.all_frames, wait=args.wait)
    result = made["result"]
    _say(f"{args.output}: {', '.join(made['files'])} ({result.get('device', '?')}, {made.get('seconds')} s)")
    print("gpu-render: " + json.dumps({k: made[k] for k in ("job", "files", "seconds")} | {"device": result.get("device"), "model": result.get("model")}))
    return 0


# A visual ticket's renders (scripts/agentlib/visionjudge.py reads them): at
# most this many, each at most this big, PNG, JPEG or WebP.
MAX_RENDERS = 6
MAX_RENDER_BYTES = 3 * 1024 * 1024
RENDER_TYPES = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}


def cmd_render(args) -> int:
    """One render of a visual ticket: copied to `<out>/render-<n>` and listed
    in `<out>/renders.json` (n, state, caption) for the design judge, and,
    with a store, stored as kind `render` with its state and caption, so the
    ticket's page shows it (the session store's `artifact.recorded`)."""
    out = args.output or os.environ.get("AGENT_OUT", "")
    if not out:
        raise MediaError("say where the run's output is: -o DIR, or run inside an agent run (AGENT_OUT)")
    caption = " ".join((args.caption or "").split())[:120]
    if not caption:
        raise MediaError("say what the picture shows with --caption")
    with open(args.file, "rb") as handle:
        head = handle.read(12)
    ext = next((e for magic, e in RENDER_TYPES.items() if head.startswith(magic) and (magic != b"RIFF" or head[8:12] == b"WEBP")), None)
    if ext is None:
        raise MediaError(f"{args.file}: a render is a PNG, JPEG or WebP picture")
    if os.path.getsize(args.file) > MAX_RENDER_BYTES:
        raise MediaError(f"{args.file}: a render is at most {MAX_RENDER_BYTES // (1024 * 1024)} MB")
    os.makedirs(out, exist_ok=True)
    listing_path = os.path.join(out, "renders.json")
    try:
        with open(listing_path, encoding="utf-8") as handle:
            listing = [e for e in json.load(handle) if isinstance(e, dict) and isinstance(e.get("n"), int)]
    except (OSError, ValueError, TypeError):
        listing = []
    n = len(listing) + 1
    if n > MAX_RENDERS:
        raise MediaError(f"a run hands the judge at most {MAX_RENDERS} renders")
    shutil.copyfile(args.file, os.path.join(out, f"render-{n}"))
    listing.append({"n": n, "state": args.state, "caption": caption})
    with open(listing_path + ".part", "w", encoding="utf-8") as handle:
        json.dump(listing, handle, indent=1)
    os.replace(listing_path + ".part", listing_path)
    _say(f"render {n} ({args.state}): {caption}")
    store = None if args.no_upload else storage.from_environment(args.store or "", grant_mod.load())
    if store is not None:
        name = f"render-{n}-{args.state}{ext}"
        _upload(store, [{"path": args.file, "name": name, "kind": "render", "state": args.state, "caption": caption}], out)
    return 0


def cmd_frame(args) -> int:
    """A screenshot on a brand frame (docs/media.md, "Framed screenshots"):
    a gradient or house look, a window or browser frame, a title, numbered
    callouts, blurred private details; with --before, side by side. With
    --attach, stored as this run's proof: kind `image`, named frame-<n>-<state>,
    with its before/after state and caption, so the receipt, the Reviews
    ledger and the card (`artifact.recorded`) carry it. The design judge's
    renders stay `media render`'s (the raw screen, not a framed one)."""
    from . import frame  # noqa: PLC0415 - only this command needs it

    caption = " ".join((args.caption or args.title or "").split())[:120]
    if args.attach and not caption:
        raise MediaError("say what the proof shows with --caption (or --title)")
    spec = frame.Spec(look=args.look, gradient=frame.parse_gradient(args.gradient) if args.gradient else (), size=args.size, window=args.window,
                      url=args.url, title=args.title, subtitle=args.subtitle, caption=args.caption, badge=args.badge,
                      callouts=[frame.parse_box(t, True) for t in args.callout or ()], blurs=[frame.parse_box(t, False) for t in args.blur or ()],
                      before_blurs=[frame.parse_box(t, False) for t in args.blur_before or ()], before_label=args.before_label,
                      after_label=args.after_label)
    done = frame.make(spec, args.file, args.output, before_path=args.before or "", html_path=args.html or "")
    _say(f"{args.output} ({done['width']}x{done['height']})")
    if not args.attach:
        return 0
    store = None if args.no_upload else storage.from_environment(args.store or "", grant_mod.load())
    if store is None:
        _say("not attached: this shell has no store (a run's media grant, or SHELL_MEDIA_STORE=local)")
        return 0
    out = os.environ.get("AGENT_OUT", "") or os.path.dirname(os.path.abspath(args.output))
    listed = manifest._read(os.path.join(out, manifest.FILE))  # noqa: SLF001 - the kit's own manifest
    n = 1 + sum(1 for item in listed["items"] if isinstance(item, dict) and str(item.get("name", "")).startswith("frame-"))
    name = f"frame-{n}-{args.attach}.png"
    _upload(store, [{"path": args.output, "name": name, "kind": "image", "state": args.attach, "caption": caption}], out)
    return 0


def cmd_proof(args) -> int:
    """A change's proof in one go (docs/media.md, "Proof of a change"): a
    framed before/after pair, a looping GIF and a narrated demo, each
    attached as this run's proof unless this run stored it already."""
    from . import autoproof  # noqa: PLC0415 - only this command needs it

    store = None if args.no_upload else storage.from_environment(args.store or "", grant_mod.load())
    done = autoproof.make(args, store, lambda: _voice(args), _say)
    made = [p["name"] for p in done["parts"].values() if p["made"]]
    _say(f"proof: {len(made)} made, {len(done['parts']) - len(made)} stored already; {os.path.join(args.output, autoproof.FILE)}")
    return 0


def _engine_judge():
    """The engine's design judge (scripts/agentlib/visionjudge.py), from the
    checkout this kit runs from: one judge, one rubric, whoever asks."""
    scripts = os.environ.get("SHELL_MEDIA_ENGINE_SCRIPTS") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts")
    if not os.path.isfile(os.path.join(scripts, "agentlib", "visionjudge.py")):
        raise MediaError("the design judge's code is not here: run the kit from the engine's checkout, or set SHELL_MEDIA_ENGINE_SCRIPTS")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from agentlib import config, visionjudge  # noqa: PLC0415 - the engine's own, from its checkout
    return config, visionjudge


def cmd_judge(args) -> int:
    """The design judge on pictures given by hand (docs/media.md, "Judging
    by hand"): a mock-up, a site page, a built screen. The same model,
    rubric and verdict as a visual ticket's review, through the lab's model
    gateway with a key from SHELL_MEDIA_JUDGE_KEY (never an argument).
    With --against, the lab's cast judge through the broker instead."""
    if args.against:
        return cmd_cast_judge(args)
    if not args.acceptance:
        raise MediaError("the design judge needs --acceptance FILE (or --against REFERENCE for the lab's cast judge)")
    config_mod, vj = _engine_judge()
    key = os.environ.get("SHELL_MEDIA_JUDGE_KEY", "")
    if not key:
        raise MediaError("the judge needs a gateway key in SHELL_MEDIA_JUDGE_KEY (one that lists the vision model)")
    try:
        cfg = config_mod.load()
    except Exception as error:  # noqa: BLE001 - a copy without this business's file
        raise MediaError(f"business.yml did not load ({type(error).__name__}): run from the engine's checkout") from None
    import dataclasses
    over = {"review_gateway_url": (args.gateway or os.environ.get("SHELL_MEDIA_JUDGE_URL") or cfg.review_gateway_url).rstrip("/")}
    if args.model:
        over["review_vision_model"] = args.model
    cfg = dataclasses.replace(cfg, **over)
    with open(args.acceptance, encoding="utf-8") as handle:
        acceptance = handle.read(vj.MAX_ACCEPTANCE + 1)
    if len(acceptance) > vj.MAX_ACCEPTANCE:
        raise MediaError(f"{args.acceptance}: the judge reads at most {vj.MAX_ACCEPTANCE} characters of acceptance; shorten it")
    pictures = []
    if len(args.pictures) == 2 and args.reference:
        # One render against a design reference (the approved mock-up), not a before and after.
        pictures = [(args.pictures[0], "other", args.before_caption or f"{os.path.basename(args.pictures[0])}, the approved design (reference)"),
                    (args.pictures[1], "after", args.after_caption or f"{os.path.basename(args.pictures[1])}, as built")]
    elif len(args.pictures) == 2:
        pictures = [(args.pictures[0], "before", args.before_caption or f"{os.path.basename(args.pictures[0])}, before"),
                    (args.pictures[1], "after", args.after_caption or f"{os.path.basename(args.pictures[1])}, after")]
    elif len(args.pictures) > 2:
        # A before (or, with --reference, the approved design), then several
        # pictures of the after: the same screen scrolled, or its states.
        first = ("other", args.before_caption or f"{os.path.basename(args.pictures[0])}, the approved design (reference)") if args.reference else \
            ("before", args.before_caption or f"{os.path.basename(args.pictures[0])}, before")
        pictures = [(args.pictures[0], *first)] + [(p, "after", f"{os.path.basename(p)}, after") for p in args.pictures[1:]]
    elif len(args.pictures) == 1:
        pictures = [(args.pictures[0], "after", args.after_caption or os.path.basename(args.pictures[0]))]
    else:
        raise MediaError("give one picture (after), or a before and then one or more afters")
    judged = vj.by_hand(cfg, pictures, args.title or "", acceptance, key, args.output, author_model=cfg.agent_model)
    _say(f"{judged['verdict']}" + (f" ({judged['note']})" if judged.get("note") else "") + f": {len(judged['points'])} point(s); {args.output}/VERDICT.md")
    return 0 if judged["verdict"] == "pass" else (2 if judged["verdict"] == "fail" else 1)


def cmd_make(args) -> int:
    out = args.output
    work = os.path.join(out, "work")
    os.makedirs(work, exist_ok=True)
    size = record.parse_size(args.size)
    picture = None
    if args.still:
        if args.url or args.display is not None or args.script:
            raise MediaError("--still is the source: give no URL, --display or --script with it")
        # Read and checked once, before anything else: the bytes checked here are the bytes rendered.
        picture = still_mod.load(args.still)
    _say("narrating ...")
    narration = _narrate(args, work)
    captions.write(narration, work)
    seconds = args.seconds or max(5.0, narration["seconds"] + cut_mod.TAIL)
    take = os.path.join(work, "take.mp4")
    _say(f"recording {seconds:.1f} s ...")
    if picture is not None:
        still_mod.render(picture, take, seconds, size=size)
    elif args.display is not None:
        record.record_display(take, seconds, display=args.display or None, size=size, command=args.command, warmup=args.warmup)
    else:
        if not args.url:
            raise MediaError("give a URL, or --display for a virtual display")
        record.record_url(args.url, take, seconds, size=size, script=args.script)
    master = os.path.join(work, "master.mp4")
    cut_mod.cut(take, master, audio=os.path.join(work, "narration.wav"))
    _say("exporting ...")
    _export(args, master, out, narration, work)
    if not args.keep_work:
        for name in os.listdir(work):
            if name.startswith("line-") and name.endswith(".wav"):
                os.remove(os.path.join(work, name))
    _say(f"done: {out}")
    return 0


def cmd_voices(args) -> int:
    _say("\n".join(_voice(args).voices()))
    return 0


def cmd_doctor(args) -> int:
    checks = []

    def check(what: str, ok: bool, hint: str = ""):
        checks.append(ok)
        _say(f"{'ok ' if ok else 'NO '} {what}" + ("" if ok or not hint else f"  ({hint})"))

    check("ffmpeg", shutil.which("ffmpeg") is not None, "shell/ensure-media.sh")
    if shutil.which("ffmpeg"):
        for name in ("libx264", "aac", "gif"):
            check(f"ffmpeg encoder {name}", ffmpeg.has_encoder(name))
        check("ffmpeg WebP encoder", ffmpeg.has_encoder("libwebp_anim") or ffmpeg.has_encoder("libwebp"))
        check("ffmpeg subtitles filter (burned-in captions)", ffmpeg.has_filter("subtitles"))
        check("ffmpeg x11grab (desktop recording)", ffmpeg.has_input_format("x11grab"))
    check("Xvfb", shutil.which("Xvfb") is not None, "shell/ensure-media.sh")
    try:
        import playwright  # noqa: F401
        check("Playwright", True)
    except ImportError:
        check("Playwright", False, "shell/ensure-media.sh")
    check("a sans-serif font", ffmpeg.font_file() is not None, "fonts-dejavu-core")
    try:
        found = grant_mod.load()
        check("this run's media grant", found is not None and not found.expired, "none: voice and storage are off in this shell")
    except MediaError as error:
        check("this run's media grant", False, str(error))
    return 0 if all(checks[:2]) else 1


def _common_narration(p):
    p.add_argument("--brief", help="a brief (Markdown or text; `# Title` starts a chapter)")
    p.add_argument("--text", help="the narration as one text")
    p.add_argument("--receipt", help="a run's receipt.json")
    p.add_argument("--voice", default="vector", help="a voice name (default: vector)")
    p.add_argument("--voice-backend", default="", choices=["", "broker", "direct", "mock"])
    p.add_argument("--no-verify", action="store_true", help="skip Whisper's check of each line")


def _common_export(p):
    p.add_argument("--formats", default="", help=f"comma-separated, of {','.join(export_mod.FORMATS)} (default: all)")
    p.add_argument("--title", default="", help="a title drawn on the thumbnail")
    p.add_argument("--loop-start", type=float, default=0.0)
    p.add_argument("--loop-seconds", type=float, default=8.0)
    p.add_argument("--thumb-at", type=float, default=None)
    p.add_argument("--store", default="", choices=["", "broker", "local", "none"])
    p.add_argument("--no-upload", action="store_true", help="keep the files here; store nothing")


def _common_source(p, seconds_required: bool):
    p.add_argument("url", nargs="?", help="a web page")
    p.add_argument("--display", nargs="?", const="", default=None, help="a virtual display instead of a page (a fresh one unless :N is given)")
    p.add_argument("-c", "--command", help="the app to start on the virtual display")
    p.add_argument("--size", default="1280x720")
    p.add_argument("--warmup", type=float, default=3.0, help="seconds to let the app start")
    if seconds_required is not None:
        p.add_argument("-s", "--seconds", type=float, required=seconds_required, default=None)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="media", description="The shell media kit: screenshots, recordings, voiceover, captions, exports. Drafts only.")
    top.add_argument("--version", action="version", version=__version__)
    sub = top.add_subparsers(dest="command_name", required=True, metavar="COMMAND")  # one word: the list below never wraps mid-name

    p = sub.add_parser("shot", help="a screenshot")
    _common_source(p, None)
    p.add_argument("--full-page", action="store_true")
    p.add_argument("--wait", type=float, default=1.0)
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser("email-shot", help="a picture of an email's HTML, drawn offline, for its card on a page")
    p.add_argument("file", help="the email's HTML (- for standard input)")
    p.add_argument("-o", "--output", required=True, help="the PNG to write")
    p.add_argument("--image-host", action="append", default=[], help="a host the email's images may load from (repeat; none by default)")
    p.add_argument("--width", type=int, default=emailshot.WIDTH)
    p.set_defaults(func=cmd_email_shot)

    p = sub.add_parser("record", help="a recording")
    _common_source(p, True)
    p.add_argument("--script", help="a Python file with def run(page, seconds) that drives the page")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("narrate", help="a narration in the lab voice")
    _common_narration(p)
    p.add_argument("-o", "--output", required=True, help="a directory")
    p.set_defaults(func=cmd_narrate)

    p = sub.add_parser("caption", help="captions and chapters from a narration")
    p.add_argument("narration", help="narration.json")
    p.add_argument("-o", "--output", required=True, help="a directory")
    p.set_defaults(func=cmd_caption)

    p = sub.add_parser("cut", help="trim and mux")
    p.add_argument("video")
    p.add_argument("--audio")
    p.add_argument("--trim", action="append", help="a span to keep, like 2.5-9 (repeat to join several)")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_cut)

    p = sub.add_parser("export", help="publishable drafts")
    p.add_argument("master")
    p.add_argument("--narration", help="narration.json (chapters)")
    p.add_argument("--captions", help="the directory with captions.srt (burned into the vertical cut, copied beside)")
    _common_export(p)
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("upload", help="store files under this run's prefix")
    p.add_argument("files", nargs="+")
    p.add_argument("--kind", default="file")
    p.add_argument("--store", default="", choices=["", "broker", "local"])
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("paint", help="a picture made on the lab's painter (text to image), through the broker")
    p.add_argument("prompt", help="what to paint, in words (up to 1500 characters)")
    p.add_argument("--size", default="square", choices=["square", "landscape", "portrait"])
    p.add_argument("--seed", type=int, default=None, help="the same seed and words give the same picture")
    p.add_argument("--wait", type=float, default=900.0, help="seconds to wait for the lab's GPU")
    p.add_argument("--store", nargs="?", const="run", default="", choices=["", "run", "broker", "local"],
                   help="keep it as this run's art (company storage), with its provenance")
    p.add_argument("-o", "--output", required=True, help="the PNG; its provenance goes to <output>.json")
    p.set_defaults(func=cmd_paint)

    p = sub.add_parser("edit", help="a stored picture changed by words on the lab's painter (Qwen-Image-Edit), through the broker")
    p.add_argument("picture", help="a picture this run stored (art-1.png), or a local PNG, JPEG or WebP, stored first")
    p.add_argument("prompt", help="what to change, in words (up to 1500 characters)")
    p.add_argument("--seed", type=int, default=None, help="the same picture, words and seed give the same edit")
    p.add_argument("--wait", type=_wait_seconds, default=900.0, help="seconds to wait for the lab's GPU")
    p.add_argument("--store", nargs="?", const="run", default="", choices=["", "run", "broker", "local"],
                   help="keep it as this run's art (edit-<n>.png), with its provenance")
    p.add_argument("-o", "--output", required=True, help="the PNG; its provenance goes to <output>.json")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("animate", help="a 1 to 5 second clip of a stored picture on the lab's painter (Wan 2.2), through the broker")
    p.add_argument("picture", help="a picture this run stored (art-1.png), or a local PNG, JPEG or WebP, stored first")
    p.add_argument("prompt", help="what moves, in words (up to 1500 characters)")
    p.add_argument("--seconds", type=int, default=2, help="1 to 5")
    p.add_argument("--size", default="landscape", choices=["landscape", "portrait"])
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--wait", type=_wait_seconds, default=900.0, help="seconds to wait for the lab's GPU")
    p.add_argument("--store", nargs="?", const="run", default="", choices=["", "run", "broker", "local"],
                   help="keep it as this run's art (clip-<n>.webp), with its provenance")
    p.add_argument("-o", "--output", required=True, help="the animated WebP; its provenance goes to <output>.json")
    p.set_defaults(func=cmd_animate)

    p = sub.add_parser("gpu-render", help="a final Blender render on the lab's GPU (a still or a turntable), through the broker")
    p.add_argument("kind", choices=["still", "turntable"])
    p.add_argument("model", help="the model: .glb, .fbx, .obj, .stl, .ply, .usdc, .usdz or .blend, at most 48 MiB")
    p.add_argument("--look", default="studio", choices=["studio", "clay", "hologram"])
    p.add_argument("--size", default="", help="WIDTHxHEIGHT (a still up to 4096 a side; a turntable up to 1920x1080)")
    p.add_argument("--samples", type=int, default=None, help="Cycles samples, 1 to 1024 (default 128)")
    p.add_argument("--frames", type=int, default=None, help="a turntable's frames, 12 to 240 (default 120)")
    p.add_argument("--fps", type=int, default=None, help="a turntable's frames a second, 12 to 60 (default 30)")
    p.add_argument("--video", default="", choices=["", "mp4", "webm", "webp", "gif"], help="a turntable's clip (default mp4)")
    p.add_argument("--transparent", action="store_true")
    p.add_argument("--yaw", type=float, default=None)
    p.add_argument("--pitch", type=float, default=None)
    p.add_argument("--color", default="", help="the hologram's colour, #rrggbb")
    p.add_argument("--all-frames", action="store_true", help="fetch every frame of a turntable, not only the first")
    p.add_argument("--wait", type=float, default=3600.0, help="seconds to wait for the lab's GPU")
    p.add_argument("-o", "--output", required=True, help="a folder for the render's files and render.json")
    p.set_defaults(func=cmd_gpu_render)

    p = sub.add_parser("render", help="a visual ticket's render, for the design judge (and stored for the ticket's page)")
    p.add_argument("file")
    p.add_argument("--state", required=True, choices=["before", "after", "other"])
    p.add_argument("--caption", required=True, help="one plain line: what the picture shows")
    p.add_argument("-o", "--output", default="", help="the run's output directory (default: AGENT_OUT)")
    p.add_argument("--store", default="", choices=["", "broker", "local"])
    p.add_argument("--no-upload", action="store_true")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("frame", help="a screenshot on a brand frame: gradient, window, title, callouts, blur; side by side with --before")
    p.add_argument("file", help="the screenshot (PNG, JPEG or WebP): the after, when --before is given")
    p.add_argument("--before", default="", help="a before picture, shown beside it")
    p.add_argument("--look", default="ghost", help="a house look: ghost, light, dusk, ocean")
    p.add_argument("--gradient", default="", help="two colours and an angle instead of the look's: #07120d,#14382a,135")
    p.add_argument("--size", default="docs", help="docs (1600x1000), social (1200x630), square, story (1080x1920), wide, or WxH")
    p.add_argument("--window", default="window", choices=["none", "window", "browser"])
    p.add_argument("--url", default="", help="the address shown in a browser frame")
    p.add_argument("--title", default="")
    p.add_argument("--subtitle", default="")
    p.add_argument("--caption", default="", help="one plain line under the picture (and the proof's caption)")
    p.add_argument("--badge", default="", help="the company's or the product's name, in a pill over the title")
    p.add_argument("--callout", action="append", help="a numbered highlight, in the picture's pixels: x,y,w,h or x,y,w,h:what it shows")
    p.add_argument("--blur", action="append", help="a blurred box over a private detail: x,y,w,h (in the picture's pixels)")
    p.add_argument("--blur-before", action="append", help="the same, on the before picture")
    p.add_argument("--before-label", default="Before")
    p.add_argument("--after-label", default="After")
    p.add_argument("--html", default="", help="also write the composed page here")
    p.add_argument("--attach", default="", choices=["", "before", "after", "other"], help="store it as this run's proof, with this state")
    p.add_argument("--store", default="", choices=["", "broker", "local"])
    p.add_argument("--no-upload", action="store_true")
    p.add_argument("-o", "--output", required=True, help="the framed PNG")
    p.set_defaults(func=cmd_frame)

    p = sub.add_parser("proof", help="a change's proof: a framed before/after pair, a looping GIF and a narrated demo, attached")
    p.add_argument("--before", default="", help="the before picture (PNG, JPEG or WebP): the screen on the default branch")
    p.add_argument("--after", default="", help="the after picture; without it, captured from --url or --display")
    p.add_argument("--before-url", default="", help="capture the before from this page instead of --before")
    p.add_argument("--url", default="", help="capture the after from this page")
    p.add_argument("--display", nargs="?", const="", default=None, help="capture the after on a virtual display (a fresh one unless :N)")
    p.add_argument("-c", "--command", help="the app to start on the virtual display")
    p.add_argument("--size", default="1280x720", help="the captured pictures' size")
    p.add_argument("--wait", type=float, default=1.0, help="seconds a captured page settles")
    p.add_argument("--warmup", type=float, default=3.0, help="seconds to let the app start")
    p.add_argument("--title", required=True, help="what the change is, in a few words")
    p.add_argument("--before-caption", default="", help="one plain line: what the before shows")
    p.add_argument("--after-caption", default="", help="one plain line: what the after shows")
    p.add_argument("--badge", default="", help="the company's or the product's name, in a pill")
    p.add_argument("--look", default="ghost", help="a house look: ghost, light, dusk, ocean")
    p.add_argument("--frame-size", default="docs", help="the framed pictures' size: docs, social, square, story, wide, or WxH")
    p.add_argument("--brief", help="the demo's narration (default: the title and the two captions)")
    p.add_argument("--text", help="the demo's narration as one text")
    p.add_argument("--receipt", help="a run's receipt.json, narrated")
    p.add_argument("--voice", default="vector", help="a voice name (default: vector)")
    p.add_argument("--voice-backend", default="", choices=["", "broker", "direct", "mock"])
    p.add_argument("--no-verify", action="store_true", help="skip Whisper's check of each line")
    p.add_argument("--store", default="", choices=["", "broker", "local"])
    p.add_argument("--no-upload", action="store_true", help="keep the files here; store nothing")
    p.add_argument("-o", "--output", required=True, help="a directory for the four files and proof.json")
    p.set_defaults(func=cmd_proof)

    p = sub.add_parser("judge", help="the design judge on pictures given by hand (a mock-up, a site page, a built screen)")
    p.add_argument("pictures", nargs="+", help="AFTER, or BEFORE AFTER [AFTER ...] (several afters: the screen scrolled, or its states)")
    p.add_argument("--acceptance", default="", help="a text file: what the design must do (the ticket's Done when, or a brief)")
    p.add_argument("--against", default="", help="the lab's cast judge instead: the reference picture (stored, or a local file stored first)")
    p.add_argument("--prompt", default="", help="with --against: what the candidate should show, in words")
    p.add_argument("--title", default="", help="what is judged, in a few words")
    p.add_argument("--reference", action="store_true", help="the first picture is a design reference (the approved mock-up), not a before")
    p.add_argument("--before-caption", default="")
    p.add_argument("--after-caption", default="")
    p.add_argument("--model", default="", help="default: business.yml review.vision_model")
    p.add_argument("--gateway", default="", help="the model gateway's base address (default: SHELL_MEDIA_JUDGE_URL, else business.yml)")
    p.add_argument("-o", "--output", required=True, help="a directory for VERDICT.md, verdict.json, answer.json and request-shape.json")
    p.set_defaults(func=cmd_judge)

    p = sub.add_parser("make", help="narrate, record, cut, caption, export and store, in one go")
    _common_source(p, False)
    p.add_argument("--script", help="a Python file with def run(page, seconds)")
    p.add_argument("--still", help="one PNG or JPEG screenshot as the picture, instead of a page or a display")
    _common_narration(p)
    _common_export(p)
    p.add_argument("--keep-work", action="store_true")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_make)

    p = sub.add_parser("voices", help="the voices this shell may use")
    p.add_argument("--voice-backend", default="", choices=["", "broker", "direct", "mock"])
    p.set_defaults(func=cmd_voices)

    p = sub.add_parser("doctor", help="what this shell has")
    p.set_defaults(func=cmd_doctor)
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except MediaError as error:
        print(f"media: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
