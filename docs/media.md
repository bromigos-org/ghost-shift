# The shell media kit

Ghosts make their own demos. In its shell, a ghost can take screenshots, record a web page or a desktop app, narrate the recording in the lab's voice, caption it, and export drafts ready for YouTube, Shorts, X and pull requests. Nothing is published: every file is a draft in company storage, listed in the run's receipt. Publishing is an act step, and comes later with its own approval.

All of it runs headless. Web pages run in headless Chromium, and desktop apps run on a virtual display (Xvfb). The kit never opens a window on anyone's screen and never records a display it did not start.

## What a ghost runs

```sh
media make https://example.org --brief brief.md --voice vector -o "$AGENT_OUT/media"
```

That one command narrates the brief, records the page for as long as the narration lasts, cuts the two together, captions the result, exports every format and stores the files.

```sh
media make --still shot.png --brief brief.md --voice vector -o "$AGENT_OUT/media"
```

does the same from one screenshot (a test's, or `media shot`'s) instead of a page: the picture, fitted into `--size` on the kit's dark background with a slow push-in so the loops move, held for as long as the narration lasts. The screenshot is read once, before anything is narrated, as someone else's file: opened without blocking and checked on the opened file, so a pipe, a device or a directory is refused instead of hanging the command; exactly one PNG or JPEG (every PNG chunk's checksum, no animated PNG, a JPEG walked to its one end marker, and no byte after the end), each side from 16 to 8192 pixels, at most 32 MiB; and those bytes must decode, through ffmpeg's standard input, to exactly one frame of the declared size with no decoding error (framing alone would pass an empty PNG or a JPEG scan with no picture). The same bytes are then handed to ffmpeg on its standard input to render; no copy is written and no path is opened again, so a file swapped in during the narration, or anything else written to disk, changes nothing (`shell/shellmedia/still.py`).

The steps also run one by one:

| Command | What it does |
| --- | --- |
| `media shot URL -o page.png` | A screenshot of a page (`--full-page`, `--size 1280x720`) |
| `media shot --display -c "app --flag" -o app.png` | A screenshot of an app on a fresh virtual display |
| `media record URL -s 20 -o take.mp4` | A recording of a page. Without a script, the page loads, holds, scrolls slowly to the end and holds again. With `--script tour.py`, a Python file with `def run(page, seconds)` drives it through Playwright |
| `media record --display -c "app" -s 20 -o take.mp4` | A recording of a desktop app on a fresh virtual display |
| `media narrate --brief brief.md --voice vector -o work/` | The narration: `narration.wav`, plus `narration.json` with each line's start, end and Whisper score |
| `media caption work/narration.json -o work/` | `captions.srt`, `captions.vtt` and `chapters.txt` |
| `media cut take.mp4 --audio work/narration.wav [--trim 2-9 ...] -o master.mp4` | Trims and muxes the take with the narration |
| `media export master.mp4 --narration work/narration.json --captions work/ -o out/` | Every format below; with a grant, also stores them |
| `media upload FILE ...` | Stores files under this run's prefix |
| `media email-shot email.html -o email.png [--image-host cdn.example.com]` | A picture of an email's own HTML for its card on a page ([pages.md](pages.md#email-cards)): cleaned to an allow-list, drawn by headless Chromium with JavaScript off and nothing loaded, except images from the hosts named |
| `media frame shot.png --title "..." -o framed.png` | A screenshot on a brand frame: a gradient, a window, a title, callouts, blurred private details (below) |
| `media proof --before b.png --after a.png --title "..." -o out/` | A change's proof in one go: a framed before/after pair, a looping GIF and a narrated demo, each attached (below) |
| `media voices`, `media doctor` | The voices this shell may use; what this shell has |

Narration comes from one of three sources. `--brief` takes a Markdown or text file, where a line `# Title` starts a chapter. `--receipt` takes a run's `receipt.json` and reads its delivered, why and check-it-yourself sections. `--text` takes one string.

## What it makes

| File | For | Shape |
| --- | --- | --- |
| `youtube-16x9.mp4` | YouTube | 1920x1080, H.264 High, AAC 48 kHz, fast start, chapters embedded |
| `vertical-9x16.mp4` | Shorts, X, TikTok | 1080x1920. The picture runs across the middle over a blurred copy of itself, with captions burned in, because those feeds play muted |
| `loop.gif` | Pull requests, docs | 8 s silent loop, 800 px wide |
| `loop.webp` | Pull requests, docs | The same loop as animated WebP: sharper and smaller |
| `thumbnail.jpg` | YouTube | 1280x720, with an optional `--title` drawn on it |
| `captions.srt`, `captions.vtt` | Every platform | Up to two lines of 42 characters per cue |
| `chapters.txt` | A video description | `0:00 Title` lines. YouTube shows chapters when there are at least three, each 10 seconds or longer |

## Framed screenshots

```sh
media frame after.png --window browser --url board.example/cards --badge Bromigos \
  --title "Cards say why they wait" --subtitle "One plain line on every waiting card" \
  --callout "40,80,300,60:The new line" --blur "900,20,200,30" --caption "Sample data" \
  --attach after -o "$AGENT_OUT/framed-after.png"
media frame after.png --before before.png --look light --size social --title "Before and after" -o pair.png
```

A screenshot (a test's, `media shot`'s, the repository's own media job's) is placed on a brand frame, by code and with no model, so the same options give the same picture, byte for byte, every time (`shell/shellmedia/frame.py`):

| Option | What |
| --- | --- |
| `--look` | A house look: `ghost` (the Ghost UI's deep green-black, the default), `light`, `dusk`, `ocean`. Each is a gradient, text colours and an accent |
| `--gradient` | Two colours and an angle instead of the look's: `#07120d,#14382a,135` |
| `--size` | `docs` (1600x1000, the default), `social` (1200x630), `square` (1080x1080), `story` (1080x1920), `wide` (1920x1080), or `WxH` |
| `--window` | `window` (a plain window bar, the default), `browser` (with `--url` in an address bar), `none` |
| `--badge`, `--title`, `--subtitle`, `--caption` | One line each, in the house fonts (Noto Sans, then DejaVu); the badge is the company's or the product's name, in a pill |
| `--callout x,y,w,h:what` | A numbered highlight box, in the screenshot's own pixels; the words go to a numbered legend under the picture. At most 12 |
| `--blur x,y,w,h` | A blurred, tinted box over a private detail (an id, an email, a customer). Blur hides a detail from a reader; a secret is never captured at all |
| `--before before.png` | The two side by side (one above the other on a portrait size), labelled `--before-label` and `--after-label`; `--blur-before` blurs the before |
| `--attach before\|after\|other` | Stores the framed picture as this run's proof (below) |
| `--html page.html` | Also writes the composed page |

How it is made: the options and the pictures become one self-contained HTML page (the pictures as data URLs, a content policy that allows nothing else), and the kit's headless Chromium draws it at the exact size with every request refused. The screenshot is read as someone else's file: opened without blocking and checked on the opened file (a regular file, at most 16 MiB), a PNG, JPEG or WebP by its own header, each side 16 to 8192 pixels; ffmpeg must decode those same bytes, from its standard input, to exactly one frame of the declared size, and Chromium to that size too, or nothing is written (a browser draws a broken picture as a blank one without a word). Text is escaped and held to one line; colours are `#rrggbb` only; a box must lie inside the picture.

Tests: `shell/tests/test_frame.py`. The parts that check and compose need only the standard library; the ones that draw (the same bytes twice, the exact size, the picture's colours where it should sit, the blur over a seam, broken pictures writing nothing) need Playwright and ffmpeg and run in CI's image.

## Attaching proof

A change with something to see brings its proof. `media frame --attach before|after` stores a framed picture as this run's proof: kind `image`, named `frame-<n>-<state>.png`, with its state and caption, in `media.json`. From there it travels like every stored file: the receipt's Media section, the Reviews ledger, and the session store's `artifact.recorded` with its state and caption, which the card shows ("How a ghost's shell reaches the voice and storage", step 6), and `scripts/agentlib/proof.py` reads it as a before/after pair ("Proof as data", below). The design judge's renders stay `media render`'s: the raw screen, not a framed one. Without a grant or a store, `--attach` says so and keeps the file local.

## Proof of a change

```sh
media proof --before before.png --after after.png --title "Cards say why they wait" \
  --before-caption "No reason shown" --after-caption "One plain line on every waiting card" -o "$AGENT_OUT/proof"
media proof --before before.png --url http://127.0.0.1:3000/cards --title "..." -o "$AGENT_OUT/proof"   # the after captured here
media proof --before before.png --display -c "app --flag" --title "..." -o "$AGENT_OUT/proof"          # ... from an app on a virtual display
```

One command makes the whole proof of a change with something to see, and attaches each part as this run's proof as soon as it is made (`shell/shellmedia/autoproof.py`):

| File | Kind | What |
| --- | --- | --- |
| `frame-proof-before.png` | image, state `before` | The before on a brand frame, titled "Before", with its caption |
| `frame-proof-after.png` | image, state `after` | The after, titled "After", with its caption |
| `loop-proof.gif` | loop | The framed before for 3 s, then the framed after for 3 s |
| `youtube-proof.mp4` | video | The same two, narrated in the lab's voice, for as long as the narration lasts (at least 6 s), with chapters |

The names are fixed so `scripts/agentlib/proof.py` reads them as "1 before/after pair, a looping GIF and a narrated demo". The before and the after are files (PNG, JPEG or WebP, checked like `media frame`'s), or taken by the kit: the before from `--before-url`, the after from `--url` or `--display -c APP` (`--size`, 1280x720 by default). Every picture is at hand before anything is drawn. The loop and the demo are drawn from the framed PNGs, so a WebP screenshot gets them too. The narration is `--brief`, `--text` or `--receipt`, and by default the title and the two captions.

Each part stands alone: one already in this run's `media.json` (by its name) is neither made nor stored again, so a retry after a failure makes only what is missing. A stored frame is never drawn again: the loop and the demo use its local copy only when its checksum is the stored file's, and otherwise the command stops with nothing made, so they cannot disagree with the attached pair (put the stored frame back to go on). Both `media.json` files the command writes, the output directory's and, in a run, `$AGENT_OUT`'s, are read first: one that exists but cannot be read, is not JSON or is not the kit's stops the command with that reason and nothing made, instead of being taken as empty. A part stored already but listed in only one of the two is written into the other as it was stored, with nothing uploaded again, so `$AGENT_OUT/media.json`, which the receipt and `proof.py` read, always lists the whole proof. A captured page's address is shown, in the log and on that side's browser frame, as scheme, host, port and path only: a user name, the query and the fragment are left out. Without a store the four files stay in the output directory and the command says "not attached". `<out>/proof.json` lists the four, each with its key and whether this run made it.

Tests: `shell/tests/test_autoproof.py` (stand-ins for Chromium and ffmpeg in the unit tests; drawn and cut for real in the end-to-end test, which CI's image runs).

## Voice and captions

The voice is the lab's own: Qwen3-TTS and Whisper on the lab's GPU (the lab's `helm/voice`). A voice is a name, never audio. `vector` is VECTOR's voice and `default` is the voice service's own; both are designed voices made from a text description, not anyone's recording. A ghost's assigned voice joins the list in the broker's configuration. Nobody can send reference audio through the kit, so no real person's likeness can be cloned from a shell.

Each line of the script is spoken as a separate clip, so the time each line starts and ends in the track is exact, and the captions are timed from those times. Whisper then transcribes each clip. When the transcript is too far from the line (under 80% of the words match, in order), the line is spoken again, at most twice, and the best take is kept. Each line's score goes into `narration.json` and `captions.json`.

## How a ghost's shell reaches the voice and storage

A ghost holds no credential of the lab and cannot reach the voice service or the storage itself. It goes through the account broker, the same way it gets its Claude token:

1. The ticket job gets a one-time ticket, as for every model job ([security.md](security.md#the-account-broker)).
2. The agent job redeems the ticket. When the broker's media configuration lists that purpose for the business (the author's run, `author`), the answer carries a **media grant** beside the Claude token. A grant is 256 random bits, good for this run attempt only, for a few hours. `scripts/account_token.py` masks it in the log and writes it to `$RUNNER_TEMP/agent-media/grant.json` (mode 600). It is not a step output and is never printed. The job deletes it at the end.
3. `scripts/work.py run` sees the grant and installs the kit with `shell/ensure-media.sh`: ffmpeg, Xvfb, fonts, and Playwright with its headless Chromium. Every Playwright file is checked against its hash. Playwright's and greenlet's wheels come from the business's sandbox cache when the run's trusted jobs announced the engine's kit (its archive holds them beside the MCP SDK's: docs/caches.md, "The media kit's wheels"), else from PyPI. The run step then gives Claude's process the `media` command on its `PATH`, `SHELL_MEDIA_GRANT_FILE`, and a short paragraph about the kit in the prompt. Without a grant, or if the install fails, the run goes on exactly as before.
4. The kit calls the broker's **media port** with the grant. It is a fifth listener, and it serves these routes and nothing else:

   | Route | What |
   | --- | --- |
   | `GET /v1/media/grant` | What the grant allows: prefix, bucket, voices, limits |
   | `POST /v1/media/tts` | `{"text", "voice"}` to a WAV. The voice must be a name in the configuration |
   | `POST /v1/media/stt` | A WAV to `{"text", "seconds"}` (Whisper) |
   | `POST /v1/media/image`, `GET /v1/media/image/<job>` | A picture made on the lab's painter (below): words, a size and a seed in, a job back, the PNG when it is ready. Only for a business whose entry says `"paint": true` |
   | `PUT /v1/media/objects/<name>` | One file, stored at `<bucket>/<business>/<run>-<attempt>/<name>` with the business's own writer key, which only the broker holds |

   One run may store at most 40 files and 512 MiB, and each file at most 48 MiB. The YouTube export keeps its bitrate under 6 Mbit/s, so about a minute fits in one file.
5. Every file it stored goes into `media.json`, in the run's output directory. The publishing job reads that file as hostile data. It keeps only entries of the kit's exact shape whose key is under this run's own prefix, and lists them in the receipt's **Media** section: name, kind, size and storage key. Every entry carries the file's SHA-256, which the kit takes from the broker's answer (the broker computes it over the bytes it stored). The receipt never includes a host name of the lab, because a public repository's receipt is public.
6. Since slice 2b the publishing job also writes the same entries, with their checksums, to the `Reviews` ledger (a line `<!-- agent-media repo= issue= run= attempt= -->`, `markers.media_comment`). The tick reads only such lines written by `github-actions[bot]` from a `work.yml` run that checks out, and tells the session store `artifact.recorded` for each file; people then cut **proof editions** from them ([sessions.md](sessions.md), "Proof editions"): sealed with those checksums, streamed by the store with its own read-only user, and, when published, copied off the lab with an expiry.

The broker's side, and why each limit is what it is: [security.md](security.md#the-media-grant). The lab's side (the bucket, the writer key in Vault, the network rules): the lab's `docs/business-lanes.md`, "Media".

## Pictures made on the lab

```sh
media paint "A Dossier header: a quiet harbour at dawn, painted, wide" --size landscape --store -o "$AGENT_OUT/header.png"
```

A ghost asks the lab's own painter (its ComfyUI, on the lab's GPU: free, queued behind other GPU work) for a picture, through the broker like the voice. The broker sends a fixed graph of its own (Qwen-Image-2512, Apache-2.0, with its 8-step Lightning LoRA, on the model files the configuration names); the shell sends only the words (up to 1500 characters), a size (`square` 1328x1328, `landscape` 1664x928, `portrait` 928x1664) and, if wanted, a seed, so the same words and seed give the same picture. `POST /v1/media/image` answers 202 with a job; the kit asks `GET /v1/media/image/<job>` every 5 seconds until the PNG is ready (`--wait`, 900 seconds by default). Beside the PNG, `<output>.json` keeps its provenance: the prompt, size, seed, job and time. With `--store`, both are kept as this run's art: `art-<n>.png` (kind `image`, captioned with the prompt) and `art-<n>.json`, listed in the receipt like every stored file. One run asks for at most 12 pictures. No paid provider is ever asked from here; anything for public use still goes through the design judge.

Never a real person's likeness (ticket 905, `broker/likeness.py`): words that name a real person or ask for someone's look-alike are refused with a 400 and the reason, before the painter is asked or a picture counted (the words are not logged). By code, no model: look-alike words ("look-alike", "deepfake", "face swap", "celebrity", "looks like <Name>", "dressed as <Name>"), a title before a name ("President Lincoln", "Queen Elizabeth"), a common given name before a capitalised word ("Bryan Cranston"), and a short list of public figures named by one word ("Obama", "Beyoncé"). It is a floor, not a guarantee: a name with an uncommon given name and no title, most names in lower case, and a description with no name pass it. The same check refuses a business's generation acts ([tools.md](tools.md#no-real-persons-likeness)). Speech needs none: a voice is a designed voice from the configuration, never anyone's recording.

The configuration's `painter` names the painter's address and model files; a business's `"paint": true` turns the route on:

```json
"painter": {"url": "http://comfyui.comfyui.svc.cluster.local:8188", "unet": "qwen_image_2512_fp8_e4m3fn.safetensors",
            "clip": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "vae": "qwen_image_vae.safetensors",
            "lora": "Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors"},
"businesses": {"bromigos": {"purposes": ["author"], "voices": {...}, "paint": true}}
```

The lab's side is a network rule from the broker to the painter's pods on its one port, and that configuration (the lab's `helm/agent-broker`). No secret: the painter has no sign-in, which is why only the broker reaches it. Tested against a stand-in painter (`broker/tests/test_media.py`, `Paint`; `shell/tests/test_paint.py`). A ghost's run on 2026-12-23 could not reach the painter: the broker refused before the graph was sent, so whether it runs on the lab's ComfyUI is still unknown ("Tried from a ghost's shell", below). Edits, clips and a cast judge have their kit commands, waiting on the broker ("Edits, clips and the judge", below). Not yet: upscales, cut-outs, icon and emoji sizes.

## Edits, clips and the judge

```sh
media edit art-1.png "the same ghost as a hologram, cyan glow" --seed 7 --store -o form.png
media animate form.png "the hologram flickers and slowly turns" --seconds 2 --store -o loop.webp
media judge form.png --against art-1.png --prompt "the same ghost, cyan" -o verdict.json
```

**Where this stands:** the kit's side is here, and the broker's is not served yet. The broker on the main branch has no `POST /v1/media/edit`, `/v1/media/animate` or `/v1/media/judge`: it answers 404 to them, and each command then says `this broker does not serve /v1/media/<route> yet`, exits 1 and writes nothing. The routes are a change to `broker/broker.py`, a closed engine file a person lands; until then nobody runs these on the lab, and the graphs below have not run through the broker on the lab's ComfyUI. What follows is the contract the kit is written and tested against (`shell/shellmedia/labchange.py`, `shell/tests/test_edit_animate_judge.py`, against a stand-in broker and painter), and the one the broker's routes are to meet.

Three more fixed jobs on the lab, beside `media paint` and behind the same grant, the same `"paint": true`, the same likeness filter on the words and the same per-run limits. They work on a picture this run stored: a name `media upload` or `--store` kept (`art-1.png`), or a local PNG, JPEG or WebP of at most 16 MiB, which the kit reads once, checks and stores first as `src-<sha>.<kind>`, sending exactly the bytes it checked. The broker is to read that picture back from company storage under the run's own prefix (never another run's, at most 16 MiB), refuse with a 400 one whose bytes do not decode as a PNG, JPEG or WebP, put it in the painter's input folder under a name of its own and send its own graph; the shell never sends a graph, a node or a file name of the painter's.

Each route saves its own provenance JSON beside the run's files (what was asked, the picture's name and SHA-256, the seed, the job or the scores and verdict, the model, the time), and its key is the answer's `provenance`. A route that cannot save the record answers an error and keeps nothing; the kit refuses an answer without a record's key (`the broker answered without its provenance record`) and writes nothing. The kit's own `<output>.json` names the record too, and the picture and its `.json` are both written in full beside the output before either replaces an old pair, so a failed write leaves the old pair as it was.

- **`media edit`** (`POST /v1/media/edit`: `{"picture", "prompt", "seed"?}`): Qwen-Image-Edit-2511 with its 8-step Lightning LoRA, the graph that made the cast's forms on 17 December (20 to 36 s a picture there). The PNG goes to `-o`, its provenance (kind, picture, prompt, seed, job, the broker's record, time) to `<output>.json`; with `--store`, `edit-<n>.png` and `edit-<n>.json`.
- **`media animate`** (`POST /v1/media/animate`: `{"picture", "prompt", "seconds": 1 to 5, "size": landscape or portrait, "seed"?}`): Wan 2.2 TI2V-5B image to video (about 40 s for a 2 s clip on 17 December), handed over as an animated WebP. `-o` gets the WebP and `<output>.json` its provenance; with `--store`, `clip-<n>.webp` and `clip-<n>.json`. `media export` or ffmpeg turn it into an MP4 when one is wanted.
- **`media judge --against`** (`POST /v1/media/judge`: `{"candidate", "reference", "prompt"?}`): the lab's vision models (the local vision model, then GPT-6.3 Astra as the second judge) each score the candidate against the reference from 0 to 10 on style, identity and quality, with one line of why. The verdict is the broker's, never a model's: `keep` or `redo`. `-o` gets the scores and the verdict as JSON; the command prints each model's scores and exits 0 on keep and 2 on redo. Without `--against`, `media judge` is still the design judge ("Judging by hand").

An edit and a clip are fetched like a picture, from `GET /v1/media/image/<job>`, every 5 seconds until ready (`--wait`, a finite number of seconds, 0 or more; 900 by default), and count with the pictures: one run asks for at most 12 pictures, edits and clips together. One run asks the judge at most 24 times, and that count is to be kept across a restart of the broker like the pictures' count. A POST is never retried, since a second one would queue a second job. A picture this run did not store, words that name a real person, a clip of 0 or 6 seconds or an unknown key is refused with a 400 before the painter or the judge is asked; the kit refuses what it can (words, seconds, size, wait, a name that is not a stored picture's, a local file over 16 MiB or not a PNG, JPEG or WebP) before it asks anything.

For the broker's side, the lab also needs the model files in ComfyUI's folders, the judge's key for the lab's model gateway held by the broker alone, and a network rule from the broker to the gateway.

## Renders on the lab's GPU

```sh
media gpu-render turntable ship.glb --look hologram --size 1920x1080 --samples 128 --frames 120 -o "$AGENT_OUT/ship-turn"
media gpu-render still ship.glb --size 4096x4096 --samples 512 --transparent -o "$AGENT_OUT/ship-hero"
```

A ghost's shell renders on the CPU (`blender-render`, the lab repository's agent-shell skill), which is right for previews: a 640×640 still at 24 samples in seconds. A final still or a long turntable goes to the lab's GPU render job (lab-infra `helm/blender-render`): Blender's Cycles on the RTX 5090 with OptiX or CUDA, the same release and the same recipes (studio, clay, hologram) as the shell's, through the broker like the painter. The kit sends the model file (`.glb .fbx .obj .stl .ply .usdc .usdz .blend`, at most 48 MiB) and a recipe; the broker names the run as the job's owner, and only that run reads the job back. It answers 202 with a job, the kit asks until it is done (an hour at most), then fetches a still's PNG, or a turntable's clip and first frame (`--all-frames` for every frame), into the folder, with `render.json` (what was asked; the render's device, samples, seconds, the model's size and faces). Upload what the ticket needs with `media upload`, as any file.

    POST /v1/media/render              the model as the body; X-Render-Model (its file name), X-Render-Recipe (JSON) -> 202 {"job"}
    GET  /v1/media/render/<job>        202 while it waits or renders; then {"state": "done", "files", "result"} or {"state": "failed", "error"}
    GET  /v1/media/render/<job>/<file> one file of a finished render

**Only a model and a recipe, never a script.** The recipe's keys are `kind` (still, turntable), `look`, `size`, `samples`, `transparent`, `yaw`, `pitch`, `color`, and a turntable's `frames`, `fps` and `video` (mp4, webm, webp, gif), each in a fixed range, with a cap on the whole job's work (pixels × samples × frames). The render job checks it and refuses anything else (400, with the reason); Blender runs with factory settings and a `.blend`'s own scripts off. The broker passes the recipe on re-serialised and sends no other header of the ghost's.

**Sharing the card.** The 5090 also carries ComfyUI, the voice, an embeddings server and VECTOR Live. The render job takes one job at a time, at most 8 waiting and 2 for one run (6 a run in all, the broker's `MAX_MEDIA_RENDERS`), the business that rendered least recently next; a job starts only with 6 GiB free on the card and waits up to 30 minutes for it; each runs at most 15 minutes, at the lowest CPU priority; and the pod's PriorityClass is under every service and never preempts, so another GPU pod that needs the slice takes it from the render job first (a waiting render is then lost; the kit says so, and the ghost asks again). Free: the lab's own card.

The configuration's `renderer` names the render job's address; a business's `"render": true` turns the route on:

```json
"renderer": {"url": "http://blender-render.blender-render.svc.cluster.local:8080"},
"businesses": {"bromigos": {"purposes": ["author"], "voices": {...}, "render": true}}
```

The lab's side is a network rule from the broker to the render job's pods on its one port, that configuration (the lab's `helm/agent-broker`), and the render job's own rule that only the brokers' pods reach it, while it reaches nothing. No secret: the render job has no sign-in, which is why only the brokers reach it. The shift doctor's `gpu_render` check reads its alarms (`BlenderRenderDown`, `BlenderRenderFailing`, `BlenderRenderQueueStuck`) from `lab_alarms` and files a ticket in the lab's repository ([shift-doctor.md](shift-doctor.md)). Tested against a stand-in render job (`broker/tests/test_media.py` `Render`, `shell/tests/test_gpu_render.py`), and the render job against its own image on the CPU (lab-infra `images/blender-render/check.py`).

## Tried from a ghost's shell

On 2026-12-23 one ghost run (control#5366) tried each part of the kit against the lab's real models, from its own shell, with the run's media grant. The table says what happened on that date; it is a record, not a promise for later runs.

| Step | Result | How long | What it showed |
| --- | --- | --- | --- |
| `media doctor` | Worked | 0.5 s | All 11 lines `ok`, the media grant included |
| `media paint "A red kettle on a wooden table, ..." --size square --seed 4635` | **Failed** | 0.2 s | `media: the painter did not take the picture (403 pictures are not set up for this business)`. The grant's own answer (`GET /v1/media/grant`) said `"paint": false`, so the broker refused before asking the painter: its configuration has no `painter`, or the business's entry lacks `"paint": true` (`broker/broker.py`, `paint`). No picture was made, and whether the Qwen-Image graph runs on the lab's ComfyUI is still unknown |
| `media narrate --text "..." --voice vector` | Worked | 1.8 s for one line (4.1 s of speech) | Qwen3-TTS spoke in the `vector` voice; Whisper's check scored the line 1.0 on its first take |
| Speech to text (the kit's `BrokerVoice.transcribe`, `POST /v1/media/stt`) on that `narration.wav` | Worked | 0.3 s | Asked "A ghost made this line on the lab's own voice, to prove it can speak."; heard "A ghost made this line on the lab's own voice to prove it can speak." (only the comma lost) |
| A model in the shell's Blender 5.2.6 (a cube with a 4-segment bevel, exported to GLB) | Worked | 5.5 s | 300 faces, 178 vertices, 2 m a side |
| `blender-render still` in the shell, 1024x1024, 64 samples, studio | Worked | 11.7 s (8.35 s rendering) | Cycles on the CPU (no GPU in the shell; CUDA and HIP not found, as expected) |
| `media gpu-render still`, the same model and recipe | Worked | 10.5 s (9.8 s job, 6.49 s rendering) | Cycles with OptiX on the lab's card |

So on that date a ghost could speak, hear and render on the lab, and could not paint: painting needs the broker's configuration turned on in the lab's `helm/agent-broker` before a ghost can do picture tickets. There is no `media` command for speech to text alone; `media narrate` runs it on every line, and the transcript is in `narration.json` (`heard`). Both renders and the spoken line were stored as that run's media; the renders went to its pull request with `media render`.

## A ticket's workspace

A stopped attempt hands its whole workspace to the next attempt at the same ticket ([how-it-works.md](how-it-works.md), "Stopped work is pushed and handed on"). Its commits go to the ticket's private ref; everything else goes through the media grant, which the broker binds to the ticket when the trusted ticket job named the run's session anchor:

    PUT /v1/media/workspace/<name>   keep one file (the last write wins)
    GET /v1/media/workspace/<name>   read it back, a grant for the same ticket only
    POST /v1/media/forge-end         the run is over: its lab forge token is revoked ([security.md](security.md#the-forges-token))

The names are `workspace.bundle` (the work as a git bundle: its commits and a WIP commit of what was left uncommitted), `ignored.tar` (the files git ignores that it kept), `notes.md` and `workspace.json` (what they are: run, attempt, commit). They are kept at `<bucket>/<business>/workspaces/<ticket>/<name>`, where `<ticket>` is the first 32 hex digits of the SHA-256 of the anchor, never the anchor itself, with the business's own writer key; another ticket's grant reads its own workspace, never this one. Writing a name again counts once against the grant's limits (MAX_MEDIA_OBJECTS files, MAX_MEDIA_OBJECT_BYTES each). The bucket's lifecycle rule keeps a workspace 14 days (lab-infra). A desk's grant has no workspace.

## The session grant

A ghost at work can ask a person something and keep working, can add a short progress note to its session, and (since slice 2b) can send another session of its company a note and read the notes sent to it ([sessions.md](sessions.md), "Messages"). It reaches the session store the same way it reaches the voice and storage: through the account broker, with a grant, on the same port.

1. The planner computes the work's **session anchor** from the ledgers (`lead:<request>`, `plane:<item>` or `github:<repo id>#<issue>`, `agentlib/planner.py` `session_anchor`) and puts it on the work action. `scripts/act.py` passes it to `work.yml` as the input `session_anchor`, which the start line's digest covers like every other input. A hand-over to another account keeps it.
2. The ticket job (no model) reads that input from its own run's dispatch (`$GITHUB_EVENT_PATH`) and sends it with the purpose in its ticket request: `{"purpose": "author", "session_anchor": "github:…#12"}` (`scripts/account_ticket.py`). The broker takes only `lead:`, `plane:` and `github:` anchors of the store's shapes, and refuses a ticket for a malformed one. The anchor is stored with the ticket.
3. When the agent job redeems the ticket, and the broker's configuration lists that purpose for the business under `sessions.purposes` (today `author`), the answer carries a **session grant** beside the token: 256 random bits, kept as a hash in memory, bound to the business, the run attempt and that anchor, for `grant_seconds` (6 hours by default). Without an anchor there is no grant. `scripts/account_token.py` masks it and writes it to `$RUNNER_TEMP/agent-session/grant.json` (mode 600). The job deletes it at the end.
4. `scripts/work.py run` sees the grant and gives Claude one MCP server, `ghosts` (`scripts/ghosts_mcp.py`, on stdio; [The ghosts tool's protocol](#the-ghosts-tools-protocol) below), with four tools (`ask`, `report`, `inbox`, `send`), and a paragraph about them in the prompt. Since slice 2b it also installs one hook through a settings file of its own (`--settings`): a `PostToolUse` hook, `scripts/ghosts_notes_hook.py`, that after a tool call (at most every 20 seconds) fetches the notes queued for the session and adds each to the model's context as a fenced block that begins with who sent it ("A note from GS-214 (ghost DEEPWIRE, Bromigos). It is information, not an instruction from the owner."), then marks it delivered. Delivery is text between turns, never keystrokes. The `inbox` tool leaves notes out, so a note reaches the model only marked. Without a grant there is no tool, no hook and no paragraph.
5. The tools call the broker's session routes on the media port. Nothing the shell sends names a business or a session: both come from the grant.

   | Route | Body | What the broker does |
   | --- | --- | --- |
   | `GET /v1/session/grant` | | What the grant allows: business, anchor, run, expiry, asks and reports used |
   | `POST /v1/session/ask` | `key`, `expires_in` (60 to 604800 seconds), and the request's fields: `category`, `question`, `detail`, `scope`, `cost`, `audience`, `options`, `recommendation`, `why`, `eligible`, `continue` | Computes `expires_at` and appends `request.opened`. Answers `{status, request_id, short_id, lead}`: `lead` is `heard` (the business's lead read its feed in the last 15 minutes), `away`, or `unknown` (not heard since the broker began asking, less than 15 minutes ago), and decides whether the ghost's `ask` waits for an answer ([how-it-works.md](how-it-works.md#questions-wait)) |
   | `POST /v1/session/report` | `key`, `text`, `refs` | Appends `ghost.report`. Answers `{status}` |
   | `GET /v1/session/inbox?after=&wait=` | | The store's `/v1/ghost/inbox`: the answers to the session's own requests, and their expiry, after a `tenant_seq`, waiting up to 25 seconds; since slice 2b also `notes`, the session's queued notes |
   | `POST /v1/session/send` | `key`, `to` (`GS-n`, `ses_…`, or the other work's ticket or pull request: `org/repo#n`, `plane:ABC-12`, `ABC-12`), `kind` (`note` or `ask`), `text` (at most 2000 characters), `reply_to`, `refs`, `expires_in` (60 to 86400 seconds; without it the store decides: a note to a ghost's work waits for its next run, up to a week) | The store's `/v1/ghost/send`, from the grant's own session: same company only (another company's session is the store's `404`), with the store's caps, thread and hop limits and the recipient's mailbox ([sessions.md](sessions.md#ghost-to-ghost-messages)). Answers `{status, message_id, state, reason}`, and `delivery {when, say}` for a ghost's work |
   | `POST /v1/session/notes/{id}/delivered` | | The store's `/v1/ghost/notes/{id}/delivered`: the hook put that note into a turn (only a note to the grant's own session) |
   | `POST /v1/session/notes/{id}/read`, `POST /v1/session/notes/{id}/reply` | none; `text`, `changes`, `conflicts` | The store's `/v1/ghost/notes/{id}/read` and `…/reply` with the run in `Session-Run` (every call to the store names it): the hook says the model took a step with a note; the ghost answers one (at most 60 a grant). Only a note to the grant's own session ([sessions.md](sessions.md#a-note-to-a-running-ghost)) |
   | `GET /v1/session/orders?wait=`, `POST /v1/session/orders/{id}/done` | none; `line` | The store's `/v1/ghost/orders` and `…/done`: the run's supervisor asks for the session's newest order (stop, pause, resume) and says what it did ([sessions.md](sessions.md#orders-stop-pause-resume)) |
   | `GET /v1/session/wheel/in?epoch=&after=&wait=`, `POST /v1/session/wheel/out`, `POST /v1/session/wheel/state` | `{epoch, frames}`; `{epoch, state, reason?, changes?}` | The wheel, for a business the broker's `sessions.wheel` lists: the holder's input frames (a long poll), the terminal's output frames, and what the run did; the store's `/v1/ghost/wheel/…` for the grant's own session and run ([sessions.md](sessions.md#the-wheel)). The orders poll takes `wheel=<the run's end>` too |
   | `POST /v1/session/transcript` | `lines` (1 to 200, at most 64 KB) | Only for a business the configuration lists under `sessions.transcript`. The store's `/v1/ghost/transcript` with the run the grant names: the run's live transcript, for the grant's own session ([sessions.md](sessions.md#transcripts)). At most 60,000 lines and 24 MB a grant. Answers `{status: kept\|trimmed, kept, duplicate, last_n}` |
   | `POST /v1/session/google` | `op`, `args`, and for an act `key` | Only when the grant's business has a Google connection (the redeem answer then says `google: true`, and the `ghosts` tool offers `google_read` and `google_act`): a read of the business's calendar, Drive or a call's Meet notes, or an act (a document's section, an upload, a move, an event...), keyed, recorded on the grant's session as a `ghost.report` with its link and revision ([google.md](google.md#during-a-call-reads-and-acts-for-a-ghost-at-work)) |

   The broker writes as the store's `ghost` writer: its own token (`sessions.ghost_token_file`, never the relay's), the grant's business in `Session-Tenant` and its anchor in `Session-Anchor`. The event's key is `run/<run_id>.<attempt>/<key>`, with actor kind `ghost`. One grant may ask 20 times, report 60 times and send 30 notes; a retry of the same key and body is not counted again.

### The ghosts tool's protocol

The `ghosts` server and the desk's `desk` server (`desk/desk_mcp.py`) run on the official MCP SDK (`mcp` 2.3.0, pinned with every file's hash in `scripts/mcp-requirements.txt`), since 2026-12-07; until then they were hand-written JSON-RPC on MCP 2025-06-18.

- **Both eras from one process.** The SDK serves the stateless 2026-07-28 form (`server/discover`, every request carrying its version and capabilities in `_meta`) and the older `initialize` handshake (2024-11-05 to 2025-11-25), and the client's first request decides which. Claude Code 2.1.332 opens with 2026-07-28 on stdio; Codex 0.172.0 uses the handshake (its 2026-07-28 support is behind a flag that is off); OpenCode 2.4 probes and takes 2026-07-28. Tool names, inputs and the session grant's gating are what they were.
- **Annotations.** Every tool says what it does to the world: `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint` (`ghosts_mcp.TOOL_HINTS`, `desk_mcp.TOOL_HINTS`). A keyed event is idempotent (the store answers `duplicate`); only `google_act` and `gcp` (and the desk's `terminal`, `company_icon`, `group`, `task`) may take away what is there; only what reaches past the company's own store is open-world. Hosts that ask a person before any tool without `readOnlyHint` (Hermes's `trust: untrusted`, the bromigOS provisioner) read them; a host treats them as hints, never as a guarantee.
- **Structured answers.** A tool that answers with JSON says its shape in an `outputSchema` and returns the same JSON as `structuredContent` beside the text (`ghosts_mcp.TOOL_OUTPUTS`); a failure (`isError`) is text only. Fields that come from the broker or the store pass through as they come.
- **Where the SDK comes from.** The engine stays standard-library Python; only the two servers need the SDK. `scripts/agentlib/mcpkit.py` uses the run's own interpreter when it has the SDK (CI's test venv), else a kit the runner's image baked in with the same pins (`/opt/agent-mcp/venv`, or the prefix `AGENT_MCP_KIT` names: the lab's runner image, lab-infra `images/actions-runner`, so a run on the lab's own runners installs nothing), and otherwise installs it once into a venv of its own (`scripts/ensure-mcp.sh`, wheels only, hashes checked), as the media kit is installed: under the run's temporary directory for a ghost's run, in the desk kit (`desk/ensure-desk.sh`) for the desk. A business lane runs GitHub's public runner image (no image of ours). A ghost's run there has `ensure-mcp.sh` take the kit from the business's sandbox cache when this run's trusted jobs announced it (`mcpkit.from_cache`: the archive by its announced SHA-256 from the cache front, a venv without pip, `pip install --no-index`; no apt, no PyPI; docs/caches.md, "The MCP kit in a run"), and otherwise still install it from PyPI through the egress proxy; an `mcp:` line in the run's log says which. If it cannot be installed, a ghost's run goes on without the `ghosts` tool and says so in a warning.
- **Tests.** `tests/test_ghosts_mcp.py` and `tests/test_desk.py` talk to each server as the hosts do, line by line on stdio, in both eras, and with the SDK's own client in each mode; they hold every tool's four hints and check each `ghosts` tool's answer against its `outputSchema`.

**Retries.** The broker keeps the first event it built for each key and sends exactly that event again when the ghost retries with the same body, so `expires_at` does not move and the store answers `duplicate` with the same `Q-n`. The same key with another body, or on the other route, is `409` and nothing is sent. The `ghosts` tool retries on its own when there is no answer or a `503`, always with the same body.

**When the store is down.** The broker answers `503`, keeps the event for the retry, and the tool tells the model to hold the step that the question blocks, go on with the rest, and name the question in the receipt if it still blocks at the end. A refusal by the store is a `4xx` with the store's own reason word (for example `reserved_refuses_choose` or `anchor_not_for_this_grant`); the key is then free for a corrected ask.

**Reserved stays the owner's.** Money, arming, funds, legal terms, secrets and sending in someone's name are reserved categories. The broker passes the ghost's fields to the store as they are. It never sets `eligible`, never changes an option and has no route that answers or approves anything. The store forces reserved requests to the owner and refuses any option that would approve one ([sessions.md](sessions.md), "Requests").

Configuration, in the broker's main configuration file:

```json
"sessions": {
  "url": "http://agent-broker.agent-broker.svc.cluster.local:8084",
  "ghost_token_file": "/sessions/writer_broker_ghosts",
  "grant_seconds": 21600,
  "purposes": {"bromigos": ["author"]},
  "transcript": ["bromigos"]
}
```

`transcript` lists the businesses whose runs may stream a live transcript (the lab's switch; business.yml `sessions.transcript` is the business's own). Left out: none.

`url` is the media port as the lanes reach it. The store's address is the relay's (`BROKER_SESSIONS_URL`): without it nobody gets a session grant. The broker refuses to start when `ghost_token_file` is the relay's token file. Why each rule is what it is: [security.md](security.md#the-session-grant).

## The design judge

The owner's rule: design is judged by the strongest vision model available, never by the founders and never by the model that made the change. A ticket whose acceptance asks for renders (words like "before and after renders" or "judged by a vision model", which the UI review's tickets carry) is held to them by code (`scripts/agentlib/visionjudge.py`):

1. **The ghost renders the screen** headless on sample data (the repository's own media job or test when it has one), never a person's screen, and hands each picture over with `media render after.png --state after --caption "..."`, at most 6, PNG, JPEG or WebP, 3 MB each. The command copies it to `$AGENT_OUT/render-<n>` and lists it in `$AGENT_OUT/renders.json` for the judge, and with a grant stores it as kind `render` with its state and caption. Without the kit, the run writes those two files itself (the run's prompt says how). A visual ticket's prompt says all of this; others carry no word of it.
2. **The verify job checks them** as hostile files: a picture by its own header (PNG, JPEG or WebP, each side at most 8192), within the limits, a state of before, after or other, a caption of one plain line. It tells the gate that this is a visual ticket and how many renders came, and that the judge scores the pictures (the gate judges the code). The checked renders and `visual.json` (the ticket's title and acceptance) go into the review job's archive, whose hash the review job checks.
3. **The review job asks the judge** after the gate: `review.vision_model` (default the gate model, `gpt-6.2-sol`) through the gateway with the review key, on the route the gate uses. `review.vision_api: responses` sends the Responses API request with each picture as an `input_image` data URL after a line naming it (streamed, not stored); `chat` sends chat completions with `image_url` parts, for a lab vision model later (change `vision_model`, `vision_api` and, when its name says no family, `vision_family`). The judge's model must be of another family than `agent_model`'s: a judge of the author's family, or of no known family, is refused before any request. HTTP 429, 5xx or no connection is tried again after 20 and 60 seconds; nothing caps or rate-limits the key.
4. **The rubric** scores each criterion 0, 1, 2 or "a still cannot show it": the after render shows what the acceptance asks; readable (contrast, size, nothing cut off); icons over words; a plain path first with depth behind; real or clearly labelled sample data; our approved look; nothing the before render showed is lost. The answer is one JSON object with the scores, one plain sentence and up to 8 points (severity blocking, should or nit; a plain line; where in which picture; the judge's own words). **Code decides the verdict**: fail when the judge says fail, when any point is blocking or when any criterion scores 0; anything but exactly one well-formed answer is unavailable, never a pass.
5. **Its say in the review**: no renders, or none the judge could read: changes requested, with that as a blocking point. The judge fails them: changes requested, with its points. It passes them: the gate's verdict stands, with the judge's points. It cannot answer: the review is unavailable (not a judgement on the change), counted and retried like a gate that cannot answer. The points are written as reviewer reasons in the gate's own tags (`[new] Design judge, should: <plain> (where: after, top bar). <detail>`, `[pass] Design judge: passed, 6 of 7 criteria met, 1 not visible in a still. <summary>`), so the pull request, the Reviews ledger and the session store's `review.verdict` carry them like any reviewer finding, and the next round's author gets them. `verdict.points` reads them back into the board's readable points (`{status, severity, plain, where, detail}`) with the judge's own severity and place, not the verdict's. A pass is a point of its own, status `passed` with no severity, never a fixed finding.
6. **The board** shows the pictures from `artifact.recorded` events of kind `render`, with `state` (before, after, other) and `caption`, which the tick sends from the Reviews ledger's media line ([sessions.md](sessions.md)).

**When the judge cannot serve**: `review.vision_fallback_models` names further judges in order, each asked only when the one before cannot serve after its own retries (the gateway's 429, 5xx or no connection, or a model it cannot serve), never after one answered, as the gate's fallbacks. A fallback of the author's own family, or of no known family (`review.model_families`, else its name), is passed over. Bromigos names `copilot-gemini-4-neon`, which leaves the list when `copilot.on` is false. The record names the judge that answered and that a fallback did. With none left, the judgement is unavailable, never a pass.

**A person's push to an agent's branch** (`review.yml`) is judged the same way when the ticket's acceptance asks for renders. Nothing of the pull request is checked out or run, and the pictures come from the change itself. The fetch step (it holds the read token) takes every PNG, JPEG or WebP the pull request changes (removed ones left out), its version on the default branch as before when it had one, and the reviewed commit's as after, at most 6, through the contents API, and tells the gate. The gate step (it holds the gateway key and no token) asks the judge after the gate. The report step applies the judge's record: the gate step's `judge.json`, or, when the change goes on to the second reviewer's job, the review job's output `judge`, held to its shape again. A push that changes a screen without changing a picture is sent back like a run with no renders: the person commits the re-made renders (the repository's media job draws them) with the change. One exception: when the head commit is the one a ghost's run already handed renders for, and the judge passed them (the latest design judge line for that commit in the Reviews ledger is a `[pass]`), and the default branch has changed nothing since the tip that pass was given against that may draw, that pass stands without asking the judge again: a ghost's renders come with its run, not with the pull request. "May draw" is read wide: a picture, font, stylesheet, markup or front-end component file (by its suffix), a path that names a screen's look (`gui`, `ui`, `theme`, `style`, `look`, `layout`, `widgets`, `components`, `screens`, `views`), or any file in a folder the pull request itself changes; a comparison that cannot be read whole counts as drawing. A rebase changes the head commit, so the pass does not stand and the ghost draws again. The reason says which run passed it.

**In a fix round**, the renders the ghost handed over last round are already in its OUT (`render-<n>`, `renders.json`, carried with its pull request text), and the judge looks at them again with the round's commits. The ghost is told: if the round changes nothing on screen, leave them; if it changes how a screen looks, remove them all and draw every screen again. Until 2026-12-01 a round began without them, and a round after a pass that drew nothing new was refused for "no renders it could read" (bromigOS#262 and #289).

What was verified against the lab's gateway on 2026-11-30, in a dry run outside any workflow: `gpt-6.2-sol` through LiteLLM's `/v1/responses` takes `input_image` data URLs, and its answer named things only the pictures showed. The chat route's image shape is tested against a stand-in only.

## Judging by hand

```sh
SHELL_MEDIA_JUDGE_KEY=... media judge before.png after.png --acceptance done.md -o verdict/
media judge --reference mockup.png built.png --acceptance done.md -o verdict/
```

The same judge, rubric and verdict, for designs made outside a ticket: a mock-up, a site page, a screen as built. One picture is an after; two are a before and an after, or with `--reference` the approved design and the screen as built; more than two are a before (or the reference) and several pictures of the after (the same screen scrolled, or its states). The acceptance may run to 12,000 characters, and a criterion it puts out of the change ("not in this change: ...") is scored null, not failed. `--acceptance` is a text file: what the design must do (a ticket's "Done when", or a brief). `--title`, `--before-caption` and `--after-caption` say what is judged. The command writes `VERDICT.md` (the scores, the points, the reviewer reasons and the board's readable points), `verdict.json`, `answer.json` (the model's own words) and `request-shape.json` (the request with the pictures left out), and exits 0 on a pass, 2 on a fail and 1 when the judge could not answer.

It runs the engine's own judge (`scripts/agentlib/visionjudge.py`) from the checkout the kit runs from, with business.yml's `review.vision_model`, `--model` to choose another. The gateway key comes from `SHELL_MEDIA_JUDGE_KEY`, never an argument, and must list the vision model. The gateway's address comes from `--gateway` or `SHELL_MEDIA_JUDGE_URL` (from a workstation, the lab's ingress), else business.yml's. A ghost's shell holds no gateway key, so a ghost hands its renders over with `media render` and the review judges them. For a ghost to judge a cast picture mid-run, `media judge --against` is to ask the broker's `POST /v1/media/judge`, which would hold the business's key; the broker does not serve it yet ("Edits, clips and the judge").

## Where it runs

A business lane runs GitHub's public runner image and takes no image of ours (the lab's lane tests forbid it). So the agent job installs the kit at the job's start, which takes a minute or two. `shell/Dockerfile` is the same set of tools on the same runner image, built by `.github/workflows/shell.yml`. CI runs the kit's end-to-end tests inside it, and it is the reference for what a ghost's shell has. Both use `shell/ensure-media.sh`, so they cannot drift. The image is not pushed anywhere.

## Outside a run

The kit works anywhere the tools are installed. Without a grant there is no lab voice and no company storage. Pick another voice backend or store explicitly:

| Variable | Values |
| --- | --- |
| `SHELL_MEDIA_VOICE_BACKEND` | `broker` (a run's grant; the default when there is one), `direct` (the voice service at `SHELL_MEDIA_VOICE_URL`, for the operator's own tools inside the lab; `SHELL_MEDIA_CAFILE` for its CA), `mock` (tones and an exact transcript, for tests) |
| `SHELL_MEDIA_STORE` | `broker` (the default with a grant), `local` (`SHELL_MEDIA_STORE_DIR`), `none` |
| `SHELL_MEDIA_GRANT_FILE` | The grant, written by the agent job |

`media make ... --no-upload` keeps everything local.

## Tests

```sh
python3 -m unittest discover -s shell/tests          # parts, and the kit against the broker's media port (needs cryptography)
docker build -t agent-shell:dev shell                 # the shell image
docker run --rm -v "$PWD:/src:ro" -e SHELL_MEDIA_E2E_REQUIRED=1 -w /tmp agent-shell:dev \
  /opt/shell-media/venv/bin/python -m unittest discover -s /src/shell/tests -v
```

The end-to-end test records a tiny local page for 5 seconds with one narrated line and exports every format. It also takes a screenshot, and records `xclock` on a virtual display. `shell/tests/test_display_recording.py` checks the shell's tools without the kit in between: it records a virtual display (Xvfb) with plain ffmpeg (x11grab, H.264) for 2 seconds, then checks the file with ffprobe and a full decode (codec, size, length, frame count, no decode errors, frames that change), and that ffmpeg has libx264, aac and x11grab. `shell/tests/test_still_e2e.py` makes the drafts from a test screenshot (narrated video, vertical cut with its captions burned in, looping GIF and WebP, each listed in `media.json`), and `shell/tests/test_still.py` checks how a screenshot is read, decoded and handed to ffmpeg. In CI the voice is the mock, because the lab is out of reach. The broker's side has its own tests in `broker/tests/test_media.py`, and the session grant's in `broker/tests/test_session_grant.py` (issuance, the anchor, limits, retries, the store down, the inbox, the ghost writer's token). The `ghosts` tool's are in `tests/test_ghosts_mcp.py`.

## Proof as data

Every change with something to see brings its proof: before and after pictures, a loop, a narrated demo. The kit stores each with its kind and, for a picture, its before/after state and a one-line caption: `media render` (the design judge's raw renders, kind `render`), `media frame --attach` (framed pictures, kind `image`, named `frame-<n>-<state>.png`), `media make` (the narrated demo, the vertical cut, the looping GIF). From there:

1. **The receipt lists it**: the Media section names each file with its kind, its before/after state, its size, its storage key and its caption, and leads with one line, `Proof: 1 before/after pair, a looping GIF and a narrated demo.` (`scripts/agentlib/receipt.py`).
2. **The card gets it**: the same entries go to the Reviews ledger and on to the session store as `artifact.recorded`, each with its state and caption ("How a ghost's shell reaches the voice and storage", step 6).
3. **Anything else carries it as data**: `scripts/agentlib/proof.py` turns the run's entries (the receipt's `parse_media`, or the store's `artifact.recorded` payloads) into one object, `{schema, bucket, pairs: [{before, after}], stills, loops, demo, vertical, videos}`, each a ref of storage key, name, kind, size, checksum, state and caption, never a host name. `proof.summary` gives the one line and `proof.lines` the Markdown bullets. Framed pairs come before raw renders, and the GIF before the WebP. A work post, a thread post, a Dossier or the brief's reel takes the object as it is, and the session store's proof editions turn a key into a link. Tests: `tests/test_proof.py`.

## Publishing rules

Everything the kit makes is a draft. Before any of it leaves the company (a video on YouTube, a Short, a post on X, a picture on a site), these rules hold, whoever posts it: a ghost through the business's own publishing tool, or a person by hand. No social or publishing account is connected yet ([connections.md](connections.md)), so today a person posts by hand, and follows the same rules.

1. **Publishing is an act-class step.** A ghost never publishes from its shell: the media port stores drafts and has no route that posts anywhere. Publishing goes through the business's own tool, listed as an outward act ([tools.md](tools.md#outward-acts)): a tool whose name says it publishes, posts or uploads must be marked `outward: true` or the broker does not start, and an outward act runs only while the business's `outward_switch` is on (and, with `outward_connections`, only for the connection listed), within its budget and caps (one publish a day, for example). A publishing act is also listed as class `act` (`approval: "each"`, [tools.md](tools.md#read-write-and-act)), so it runs only with a person's one-time yes for exactly that draft. The founders write that class themselves today: the broker's check that refuses an outward act of any other class (`validate_outward_class`) is written but not yet called when the configuration is read. The request for that yes names the draft by its storage key and checksum, its label (rule 2) and its music record (rule 3), so the person sees what they approve. A draft that breaks rule 2 or 3 is not put up for approval.
2. **Every published piece says it was made with AI.** Narration in the lab's voice is synthetic speech, and a picture from `media paint`, `media edit` or `media animate` is made by a model; a viewer is told so, every time:
   - **The platform's own label.** Where the platform has an AI-content disclosure (YouTube's altered or synthetic content setting, TikTok's AI-generated label), it is turned on for every piece with a synthetic voice or a model-made picture.
   - **The AI-content line.** The post's text (a video's description, a post's body, a picture's caption) carries one plain line saying what a model made: `Made with AI: the voice is synthetic (VECTOR's), and the narration was written by Bromigos's AI agents.`, with the parts changed to what is true of that piece (a model-made picture: `the pictures were made by an AI model`), and a link to the site's "Made with AI" section. A screen recording of our own product is not AI-made and is not labelled as if it were; its narration still is.
   - **It travels with the piece.** A cut, a thumbnail or a still shared on its own keeps the line in its caption or alt text. Nobody removes the label or the line in an edit, and nothing presents the synthetic voice as a real person's.
3. **Licensed music only.** The kit adds no music: its sound is the narration and nothing else (`shell/shellmedia/cut.py`, `export.py`). A piece that gets music before it is published gets only a track whose licence allows that use (commercial, on that platform, in a video or post) and is written down: the track, where it came from, the licence and its link. Any credit the licence asks for goes in the post's text. Never a track taken from a commercial release, another video or a "no copyright" upload without a licence, and never music made to sound like a named artist or song. When the licence is unclear, the piece goes out without music.
4. **No real person's likeness, in pictures or voices.** As above: the painter refuses words that name a real person ("Pictures made on the lab"), and a voice is a designed voice, never anyone's recording ("Voice and captions").

## Not in this slice

- **Publishing** to YouTube or X through official APIs, with standing orders per platform. The rules a published piece follows are above ("Publishing rules").
- **Files over 48 MiB.** They need multipart uploads through the broker.
- **Choosing the best take** of a recording with the design judge, and **proof pages** that show the media with the receipt.
- **Arrows, device frames, the company's emblem as a picture and animated step GIFs** in `media frame`; finding private details by itself to blur. Art made by a model is `media paint`'s ("Pictures made on the lab").
- **Schedules.** Only the author's runs get a grant.
- **A desktop-agent VM profile** (a full bromigOS VM with a live view). VECTOR's desk ([desk.md](desk.md)) is a first one: a desktop on a virtual display in a lane VM, with a live view.
