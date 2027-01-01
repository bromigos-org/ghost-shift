"""Nothing of ours uses the Meet Media API, which Google turns down on 2027-01-15 (control#6145, ticket 2108;
data/standards.json `google-meet` / `meet-media-api-shutdown`). No network.

Google's release notes, 2026-10-28 (https://developers.google.com/workspace/meet/release-notes, read 2026-12-24): "we
have decided to wind down the Google Meet Media API and permanently turn down its endpoints on January 15, 2027 ...
This change only affects the Meet Media API. The Meet REST API and Meet Add-ons SDK ... are not impacted". The broker
uses the Meet REST API v2 (broker/google_desk.py `MEET`) and the desk joins calls through Chrome (desk/meet.py), so
neither is touched; this guard keeps it that way, so no new code or design plans on an API that is gone.

The markers are the Media API's own, as Google's reference client writes them
(github.com/googleworkspace/meet-media-api-samples, Apache-2.0, commit ea2301131ac4, read 2026-12-24):
  * the one call that opens a media session: `spaces/{space}:connectActiveConference`
    (web/internal/communication_protocols/default_communication_protocol_impl.ts:46, cpp/internal/curl_connector.cc:82);
  * its host path, `https://meet.googleapis.com/v2beta` (same file :29; cpp/samples/single_user_media_sample.cc:46);
    the REST API we use is `/v2`;
  * its scopes, `https://www.googleapis.com/auth/meetings.conference.media.readonly` and the `.audio`/`.video` ones
    (web/samples/dist/index.html:51); ours are `meetings.space.*`;
  * the client library's class, `MeetMediaApiClient` (web/internal/meetmediaapiclient_impl.ts).
This file names them and is left out of its own search, as is tests/fixtures/meet_media_api_samples/, three files of
that client recorded byte for byte, which the tests check the markers against.
"""
import os
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ME = pathlib.Path(__file__).resolve()
SAMPLES = ROOT / "tests" / "fixtures" / "meet_media_api_samples"  # Google's own client, recorded: see its RECORDED.md
LEFT_OUT = {ME, SAMPLES}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
MOST = 2_000_000  # bytes: larger files are data blobs, not code or designs

MARKERS = {
    "connectActiveConference": re.compile(r"connect" + r"ActiveConference", re.I),
    "the v2beta host": re.compile(r"meet\.googleapis\.com/" + r"v2beta", re.I),
    "a meetings.conference.media scope": re.compile(r"meetings\.conference" + r"\.media", re.I),
    "MeetMediaApiClient": re.compile(r"meet_?media_?api" + r"_?client", re.I),
}


def found(text: str) -> list:
    return [name for name, pattern in MARKERS.items() if pattern.search(text)]


def walked(root: pathlib.Path = ROOT, left_out=None):
    """Every file the search walks under `root`, but those in `left_out` (by default this one and the recorded
    samples) and the folders in SKIP_DIRS."""
    left_out = LEFT_OUT if left_out is None else {pathlib.Path(p).resolve() for p in left_out}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and pathlib.Path(folder, d).resolve() not in left_out]
        for name in files:
            path = pathlib.Path(folder, name)
            if path.resolve() not in left_out:
                yield path


def hits(root: pathlib.Path = ROOT, left_out=None) -> list:
    """Every file `walked` finds that names a marker: (relative path, [markers])."""
    out = []
    for path in walked(root, left_out):
        try:
            if path.is_symlink() or path.stat().st_size > MOST:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:4096]:
            continue
        names = found(raw.decode("utf-8", "replace"))
        if names:
            out.append((str(path.relative_to(root)), names))
    return out


class NoMeetMediaApi(unittest.TestCase):
    def test_nothing_in_the_repository_uses_it(self):
        self.assertEqual(hits(), [], "The Meet Media API is turned down on 2027-01-15 (control#6145): use the Meet "
                                     "REST API v2 (broker/google_desk.py) or the desk's Chrome (desk/meet.py) instead")

    def test_each_marker_as_googles_client_writes_it(self):
        # Google's reference client, recorded byte for byte (tests/fixtures/meet_media_api_samples/RECORDED.md): if a
        # marker does not match the way the real API is written, this fails.
        expect = {
            "default_communication_protocol_impl.ts.txt": {"connectActiveConference", "the v2beta host"},
            "index.html.txt": {"a meetings.conference.media scope"},
            "meetmediaapiclient.d.ts.txt": {"MeetMediaApiClient"},
        }
        for name, markers in expect.items():
            text = (SAMPLES / name).read_text(encoding="utf-8")
            self.assertLessEqual(markers, set(found(text)), name)
        # and the walk over a tree finds each one (RECORDED.md names the client's file too, so it is found as well)
        self.assertLessEqual(set(expect), {path for path, _ in hits(SAMPLES)})

    def test_what_we_do_use_is_not_caught(self):
        # Our real Meet code: the broker's REST API v2 calls and scopes, and the sign-in's scopes. Each file is first
        # shown to use Meet, so a clean result says the search tells the REST API apart from the Media API.
        uses = {
            "broker/google_desk.py": ('MEET = "https://meet.googleapis.com/v2"', "auth/meetings.space.readonly"),
            "scripts/google_signin.py": ("auth/meetings.space.created",),
            "desk/meet.py": ("meet.google.com",),
        }
        for rel, wants in uses.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            for want in wants:
                self.assertIn(want, text, rel)
            self.assertEqual(found(text), [], rel)

    @unittest.skipUnless((ROOT / "data" / "standards.json").is_file(),
                         "data/ is this business's own: a copy for another business carries none (tests/make_copy.py)")
    def test_our_standards_watch_entry_is_not_caught(self):
        # The standards watch's own entry for this deadline names the API in words, never by a marker.
        text = (ROOT / "data" / "standards.json").read_text(encoding="utf-8")
        self.assertIn("Google turns down the Meet Media API's endpoints", text)
        self.assertEqual(found(text), [])

    def test_what_the_search_leaves_out_hides_only_the_recorded_samples(self):
        # The files the repository-wide search leaves out, besides this one, are exactly those of the recorded
        # folder; and they are the only files in the repository (but this one) that name a marker.
        everything = set(walked(ROOT, left_out={ME}))
        hidden = everything - set(walked())
        recorded = set(walked(SAMPLES, left_out=set()))
        self.assertTrue(recorded)
        self.assertEqual(hidden, recorded)
        self.assertEqual({path for path, _ in hits(ROOT, left_out={ME})},
                         {str(p.relative_to(ROOT)) for p in recorded if found(p.read_text(encoding="utf-8"))})

    def test_a_left_out_path_does_not_hide_its_neighbours(self):
        # A left-out folder hides its own files only: a sibling folder, a file of the same name elsewhere and a
        # file next to a left-out file are still searched.
        import tempfile
        use = "spaces/x:connect" + "ActiveConference\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for rel in ("samples/a.txt", "samples_more/a.txt", "other/samples/a.txt", "guard.py", "next.py"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(use, encoding="utf-8")
            got = sorted(path for path, _ in hits(root, left_out={root / "samples", root / "guard.py"}))
            self.assertEqual(got, ["next.py", "other/samples/a.txt", "samples_more/a.txt"])

    def test_a_planted_use_is_found(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "plan.md").write_text("We hear the call through spaces/x:connect" + "ActiveConference.\n", encoding="utf-8")
            pathlib.Path(tmp, "ok.py").write_text('MEET = "https://meet.googleapis.com/v2"\n', encoding="utf-8")
            pathlib.Path(tmp, ".git").mkdir()
            pathlib.Path(tmp, ".git", "x").write_text("connect" + "ActiveConference", encoding="utf-8")
            self.assertEqual(hits(pathlib.Path(tmp)), [("plan.md", ["connectActiveConference"])])


if __name__ == "__main__":
    unittest.main()
