"""The engine pieces the scene-watching jobs need (docs/schedules.md "Feeds",
"Files", "Citations on the web", "Private jobs", "The ticket shape in the
tracker"): public feeds and forum listings read politely with fallbacks,
repository files beside the snapshot (public ones only for a web job), a
web job's citations checked against what its own run read, a job whose
output never reaches a public repository, and tracker items in the shared
ticket shape. No network: stand-in openers.

    python3 -m unittest discover -s tests -v
"""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import schedule  # noqa: E402
from agentlib import citations, feeds, localmodel, schedules  # noqa: E402

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>v1.2 released</title><link>https://example.org/r/1</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate>
<description>&lt;p&gt;Adds a new bar and fixes the launcher.&lt;/p&gt;</description></item></channel></rss>"""
ATOM_REDDIT = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
<entry><title>[Hyprland] Tokyo Night everywhere</title><link href="https://www.reddit.com/r/unixporn/comments/abc/x/"/>
<author><name>/u/someone</name></author><updated>2026-11-29T10:00:00Z</updated>
<content type="html">&lt;a href="https://i.redd.it/pic.png"&gt;&lt;img src="https://preview.redd.it/pic.png?w=640"/&gt;&lt;/a&gt; submitted by /u/someone [link] [comments]</content>
<media:thumbnail url="https://b.thumbs.redditmedia.com/t.jpg"/></entry>
<entry><title>My first rice</title><link href="https://www.reddit.com/r/unixporn/comments/def/y/"/><updated>2026-11-28T10:00:00Z</updated>
<content type="html">Waybar, rofi, kitty with Gruvbox and JetBrains Mono. Dotfiles: https://github.com/someone/dots submitted by /u/x [link] [comments]</content></entry>
</feed>"""
REDDIT_JSON = json.dumps({"data": {"children": [{"data": {"title": "Catppuccin on Hyprland", "permalink": "/r/unixporn/comments/zzz/c/",
                                                          "author": "a", "created_utc": 1764500000, "selftext": "", "url": "https://i.redd.it/x.jpg",
                                                          "score": 1200, "num_comments": 40}}]}}).encode()


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def __call__(self, request, timeout=0):
        self.seen.append(request.full_url)
        answer = self.answers.get(request.full_url)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "no", {}, None)
        if answer is None:
            raise urllib.error.URLError("no route")
        return Response(answer)


class Feeds(unittest.TestCase):
    def test_rss_and_atom_items_and_image_only_posts(self):
        (item,) = feeds.parse_feed(RSS)
        self.assertEqual((item["title"], item["link"], item["image_only"]), ("v1.2 released", "https://example.org/r/1", False))
        self.assertIn("new bar", item["text"])
        shot, words = feeds.parse_feed(ATOM_REDDIT)
        self.assertTrue(shot["image_only"], "a screenshot with only reddit's wrapper text")
        self.assertIn("https://i.redd.it/pic.png", shot["images"])
        self.assertFalse(words["image_only"])
        self.assertIn("Gruvbox", words["text"])
        self.assertNotIn("submitted by", words["text"])
        (post,) = feeds.parse_reddit_json(REDDIT_JSON)
        self.assertEqual((post["image_only"], post["score"], post["link"]), (True, 1200, "https://www.reddit.com/r/unixporn/comments/zzz/c/"))

    def test_a_subreddit_tries_rss_then_json_then_old_reddit_and_says_which_worked(self):
        self.assertEqual(feeds.candidates("https://www.reddit.com/r/unixporn/top/?t=week"),
                         ["https://www.reddit.com/r/unixporn/top/.rss?t=week", "https://www.reddit.com/r/unixporn/top.json?t=week&limit=25",
                          "https://old.reddit.com/r/unixporn/top/.rss?t=week"])
        self.assertEqual(feeds.candidates("https://example.org/feed.xml"), ["https://example.org/feed.xml"])
        opener = Opener({"https://www.reddit.com/r/unixporn/top/.rss?t=week": 429, "https://www.reddit.com/r/unixporn/top.json?t=week&limit=25": REDDIT_JSON})
        pauses = []
        got = feeds.fetch_all(["https://www.reddit.com/r/unixporn/top/?t=week", "https://example.org/feed.xml", "https://example.org/feed.xml"],
                              opener, pauses.append)
        unixporn, plain = got["feeds"]
        self.assertEqual((unixporn["ok"], unixporn["fetched_from"]), (True, "https://www.reddit.com/r/unixporn/top.json?t=week&limit=25"))
        self.assertEqual([t["result"] for t in unixporn["tried"]], ["HTTP 429", "ok"])
        self.assertEqual((plain["ok"], [t["result"] for t in plain["tried"]]), (False, ["could not connect"]))
        self.assertEqual(len(got["feeds"]), 2, "each feed once")
        self.assertEqual(pauses, [feeds.PAUSE_SECONDS, feeds.PAUSE_SECONDS], "a pause between requests")

    def test_lemmy_github_topics_search_and_reddits_api(self):
        lemmy = json.dumps({"posts": [{"post": {"name": "Gruvbox niri with waybar", "ap_id": "https://lemmy.world/post/1", "body": "kitty and fuzzel",
                                                "published": "2026-11-28T00:00:00Z"}, "counts": {"score": 30}, "creator": {"name": "a"}}]}).encode()
        search = "https://api.github.com/search/repositories?q=topic:rice+pushed:%3E%3D2026-11-23&sort=stars&order=desc&per_page=10"
        repo = {"full_name": "someone/dots", "description": "my hyprland rice", "topics": ["rice"], "stargazers_count": 90, "owner": {"login": "someone"},
                "pushed_at": "2026-11-29T00:00:00Z"}
        answers = {"https://lemmy.world/feeds/c/unixporn.xml?sort=TopWeek": 404,
                   "https://lemmy.world/api/v3/post/list?community_name=unixporn&sort=TopWeek&limit=25": lemmy,
                   search: json.dumps({"items": [repo]}).encode(),
                   "https://raw.githubusercontent.com/someone/dots/HEAD/README.md": b"# Dots\nHyprland, waybar, ghostty, Catppuccin Mocha, yazi.",
                   "https://searx.example/search?q=site%3Areddit.com%2Fr%2Funixporn&format=json&time_range=week":
                       json.dumps({"results": [{"title": "[Hyprland] rose pine rice", "url": "https://www.reddit.com/r/unixporn/comments/a/", "content": "waybar, rofi"}]}).encode(),
                   "https://www.reddit.com/api/v1/access_token": json.dumps({"access_token": "tok"}).encode(),
                   "https://oauth.reddit.com/r/unixporn/top?t=week&limit=25&raw_json=1": REDDIT_JSON}
        opener = Opener(answers)
        got = feeds.fetch_all(["https://lemmy.world/c/unixporn", "github-topics:rice", "search:site:reddit.com/r/unixporn",
                               "https://www.reddit.com/r/unixporn/top/?t=week"], opener, lambda _s: None, search_url="https://searx.example",
                              reddit={"client_id": "abcDEF12345", "client_secret": "secret-value-xxxxxxxx"},
                              now=feeds.datetime(2026, 11, 30, tzinfo=feeds.timezone.utc))
        lem, gh, sx, rd = got["feeds"]
        self.assertEqual((lem["ok"], [t["result"] for t in lem["tried"]], lem["items"][0]["tools"]), (True, ["HTTP 404", "ok"], ["niri", "waybar", "fuzzel", "kitty"]))
        self.assertEqual((gh["ok"], gh["items"][0]["stars"], gh["items"][0]["readme_read"]), (True, 90, True))
        self.assertEqual((gh["items"][0]["tools"], gh["items"][0]["palettes"]), (["hyprland", "waybar", "ghostty", "yazi"], ["catppuccin"]))
        self.assertEqual((sx["ok"], sx["items"][0]["palettes"]), (True, ["rose pine"]))
        self.assertEqual((rd["ok"], rd["fetched_from"], [t["result"] for t in rd["tried"]]), (True, "https://oauth.reddit.com/r/unixporn/top", ["ok"]))
        self.assertNotIn("secret-value", json.dumps(got), "the app's secret never goes into the file")
        counts = {row["tool"]: row["items"] for row in got["counts"]["tools"]}
        self.assertEqual((counts["waybar"], counts["hyprland"]), (3, 3))
        self.assertEqual(got["counts"]["tools"][0]["family"] in ("bar", "window manager"), True)
        without = feeds.fetch_all(["search:site:reddit.com/r/unixporn"], Opener({}), lambda _s: None)
        self.assertIn("no search engine", without["feeds"][0]["tried"][0]["result"])

    def test_the_feeds_file_and_its_items_are_sources(self):
        got = {"feeds": [{"fetched_from": "https://lemmy.world/feeds/c/unixporn.xml?sort=TopWeek", "items": [{"link": "https://lemmy.world/post/1"}]},
                         {"fetched_from": None, "items": []}]}
        sources = {citations.normal_url(u) for u in schedule.feed_sources(got)}
        digest, counts = citations.check("- hyprland, 19 items [src: _feeds.json]\n- a post [src: _feeds.json] [src: https://lemmy.world/post/1]\n", sources)
        self.assertEqual((counts["cited"], counts["marked"]), (2, 0), digest)

    def test_names_that_are_ordinary_words_count_only_from_a_readme(self):
        self.assertEqual(feeds.tools_in("I went to the river on foot", strict=True), ([], []))
        self.assertEqual(feeds.tools_in("foot terminal, river compositor")[0], ["river", "foot"])

    def test_never_a_private_address(self):
        got = feeds.fetch_all(["https://searxng.searxng.svc.cluster.local/x", "https://" + ".".join(["10", "0", "0", "5"]) + "/feed"], Opener({}), lambda _s: None)
        self.assertTrue(all(not f["ok"] and f["tried"][0]["result"] == "not a public https address" for f in got["feeds"]))


def job(extra: str, tools: str = "[web]") -> str:
    return f"---\nname: Job\nwhen: mon 07:00\ntools: {tools}\n{extra}---\nSay what the scene shipped this week.\n"


class Keys(unittest.TestCase):
    def test_the_new_keys_and_their_rules(self):
        # Web citations on any model (docs/schedules.md, "Claude, in order"): Claude's fetched pages are read from its output.
        self.assertTrue(schedules.parse("j", job("citations: true\nmodel: frontier\n")).citations)
        s = schedules.parse("j", job("may_file: 2\nfile_to: tracker\nshape: ticket\ncitations: true\nmodel: local\nno_public: true\n"
                                     "feeds: [\"https://example.org/f.atom\"]\nread_files: [\"site:docs/a.md#Intro\"]\n"))
        self.assertEqual((s.feeds, s.read_files, s.no_public, s.shape, s.citations), (("https://example.org/f.atom",), ("site:docs/a.md#Intro",), True, "ticket", True))
        bad = {
            "feeds without web": job("feeds: [\"https://example.org/f\"]\n", "[github-read]"),
            "feeds not https": job("feeds: [\"http://example.org/f\"]\n"),
            "read_files with ..": job("read_files: [\"site:../x.md\"]\n"),
            "read_files shape": job("read_files: [\"just-a-path.md\"]\n"),
            "no_public to github": job("no_public: true\nmay_file: 1\n"),
            "shape without tracker": job("shape: ticket\nmay_file: 1\n"),
            "citations in a doctor": job("kind: doctor\ncitations: true\n", "[github-read, lab-read]"),
        }
        for what, text in bad.items():
            with self.assertRaises(schedules.ScheduleError, msg=what):
                schedules.parse("j", text)
        self.assertTrue(schedules.parse("j", job("no_public: true\nvisibility: private\n", "[github-read]")).no_public)

    def test_repos_from_projects_yml(self):
        from agentlib import projects
        registry = projects.parse("projects:\n  app:\n    status: active\n    about: \"The app.\"\n    visibility: private\n    healthy: [ci-green]\n"
                                  "  old:\n    status: retired\n    about: \"Gone for good.\"\n    visibility: public\n"
                                  "  lib:\n    status: maintained\n    about: \"A library.\"\n    visibility: public\n    healthy: [ci-green]\n")
        with mock.patch.object(projects, "load", return_value=registry):
            self.assertEqual(schedules.parse("j", job("repos: projects\n")).repos, ("app", "lib"), "active and maintained, never retired")
        with mock.patch.object(projects, "load", return_value=None):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("j", job("repos: projects\n"))

    def test_this_businesss_jobs_load(self):
        for schedule_ in schedules.load_all(os.path.join(ROOT, "schedules")):
            if schedule_.no_public:
                self.assertTrue(schedule_.file_to == "tracker" or schedule_.visibility == "private", schedule_.id)


class Files(unittest.TestCase):
    def test_a_markdown_section(self):
        text = "# T\n\nintro\n\n## What isn't themed yet\n\n- hyprlock\n### deeper\nx\n## Next\nno"
        self.assertEqual(schedule.markdown_section(text, "what isn't themed yet"), "## What isn't themed yet\n\n- hyprlock\n### deeper\nx")
        self.assertIsNone(schedule.markdown_section(text, "Missing"))

    def test_a_web_job_reads_public_repositories_files_only(self):
        cfg = fx.cfg()
        gh = mock.Mock()
        gh.file_text.side_effect = lambda org, name, path, ref: ("# Doc\n\n## Part\n\nbody\n", "sha")
        gh.repo.return_value = {"name": cfg.control_repo, "private": True, "visibility": "private", "default_branch": "main"}
        repos = [{"name": "site", "private": False, "visibility": "public", "default_branch": "main"},
                 {"name": "app", "private": True, "visibility": "private", "default_branch": "main"}]
        with tempfile.TemporaryDirectory() as dest:
            web = schedules.parse("j", job("read_files: [\"site:docs/a.md#Part\", \"app:docs/b.md\", \"nope:x.md\"]\n"))
            problems = schedule.read_files(cfg, gh, web, repos, dest)
            self.assertEqual(sorted(os.listdir(dest)), ["file--site--docs_a.md--part.md"])
            with open(os.path.join(dest, "file--site--docs_a.md--part.md"), encoding="utf-8") as handle:
                written = handle.read()
            self.assertTrue(written.startswith(f"Address: https://github.com/{cfg.org}/site/blob/main/docs/a.md"))
            self.assertIn("## Part", written)
            self.assertTrue(any("never read by a job that reads the web" in p for p in problems))
            self.assertTrue(any("not a repository in scope" in p for p in problems))
        with tempfile.TemporaryDirectory() as dest:
            private = schedules.parse("j", job(f"read_files: [\"app:docs/b.md\", \"{cfg.control_repo}:data/c.md\"]\n", "[github-read]"))
            self.assertEqual(schedule.read_files(cfg, gh, private, repos, dest), [])
            self.assertEqual(sorted(os.listdir(dest)), sorted([f"file--{cfg.control_repo}--data_c.md", "file--app--docs_b.md"]),
                             "a job without the web reads private files, this repository's too; no doubled .md, as a citation names it")
        with tempfile.TemporaryDirectory() as dest:
            two = schedules.parse("j", job("read_files: [\"app:docs/b.md#Part\", \"app:docs/b.md#Other part\"]\n", "[github-read]"))
            gh.file_text.side_effect = lambda org, name, path, ref: ("# Doc\n\n## Part\n\nbody\n\n## Other part\n\nmore\n", "sha")
            self.assertEqual(schedule.read_files(cfg, gh, two, repos, dest), [])
            self.assertEqual(sorted(os.listdir(dest)), ["file--app--docs_b.md--other-part.md", "file--app--docs_b.md--part.md"],
                             "two sections of one file are two files")


class PrivateJobs(unittest.TestCase):
    def test_no_public_drops_every_public_target(self):
        cfg = fx.cfg()
        repos = [{"name": "site", "private": False, "visibility": "public"}, {"name": "app", "private": True, "visibility": "private"}]
        web = schedules.parse("j", job("may_file: 2\nrepos: any\n"))
        self.assertEqual(sorted(schedule.allowed_targets(cfg, web, repos, repos, [], False, False)), ["app", "site"])
        private = schedules.parse("j", job("may_file: 2\nno_public: true\nvisibility: private\n"))
        self.assertEqual(schedule.allowed_targets(cfg, private, repos, repos, [], False, False), ["app"])


class Shape(unittest.TestCase):
    def test_tracker_items_in_the_shared_shape(self):
        cfg = fx.cfg()
        s = schedules.parse("j", job("may_file: 1\nfile_to: tracker\nshape: ticket\n"))
        good = {"title": "Theme alacritty from the active world", "why": "Seen in 7 of 10 top setups this week.", "acceptance": "Done when a theme switch restyles alacritty.",
                "kind": "feature", "repo": "bromigOS", "size": 120, "evidence": ["https://www.reddit.com/r/unixporn/comments/abc/x/"], "estimate": "M"}
        items, notes, _scheduled = schedule.shaped_tracker_items([good, dict(good, title="Theme alacritty from the active world!"), {"title": "x"}], s, cfg)
        (item,) = items
        self.assertEqual((item["title"], item["labels"], item["assignee"]), (good["title"], [], ""))
        for words in ("Why it matters\nSeen in 7 of 10", "Done when: a theme switch", "Evidence: https://www.reddit.com", "Kind: feature", "estimate M",
                      "Who raised it\nThe scheduled job"):
            self.assertIn(words, item["text"])
        self.assertNotIn("Done when: Done when", item["text"], "never doubled (docs/ticket-style.md)")
        self.assertEqual([x["heading"] for x in item["doc"]["sections"]], ["Why it matters", "Who raised it"])
        self.assertTrue(any("missing" in n for n in notes))
        self.assertTrue(any("over this job's 1" in n or "a repeat" in n for n in notes))


    def test_an_over_long_why_is_shortened_and_a_dropped_proposal_is_named(self):
        s = schedules.parse("j", job("may_file: 3\nfile_to: tracker\nshape: ticket\n"))
        long_why = ("vLLM changed its defaults this week. " * 60).strip()
        entry = {"title": "Upgrade vLLM on the lab serving boxes", "why": long_why, "acceptance": "Done when " + "the boxes serve it " * 40,
                 "kind": "ops", "repo": "lab", "size": 40, "evidence": ["https://github.com/vllm-project/vllm/releases"]}
        bad = {"title": "Something with no kind at all", "why": "x", "acceptance": "y", "repo": "lab", "size": 1, "evidence": ["a"]}
        items, notes, _ = schedule.shaped_tracker_items([entry, bad], s, fx.cfg())
        (item,) = items
        self.assertTrue(item["text"].startswith("Why it matters\nvLLM changed its defaults this week."))
        self.assertLessEqual(len(item["doc"]["sections"][0]["text"]), 1000)
        self.assertTrue(any("`why` shortened from" in n for n in notes) and any("`acceptance` shortened from" in n for n in notes))
        self.assertTrue(any(n.startswith('dropped the proposal "Something with no kind at all"') for n in notes), notes)


class WebCitations(unittest.TestCase):
    def test_the_local_model_records_what_it_read_and_citations_take_it(self):
        pages = {"https://vendor.example/release": b"<p>Model X: 82.1 on the benchmark.</p>"}

        class Gateway:
            def __init__(self):
                self.turn = 0

            def __call__(self, request, timeout=0):
                url = request.full_url
                if url.endswith("/v1/chat/completions"):
                    self.turn += 1
                    if self.turn == 1:
                        return Response(json.dumps({"choices": [{"message": {"content": "", "tool_calls": [
                            {"id": "a", "function": {"name": "web_search", "arguments": json.dumps({"query": "model x"})}},
                            {"id": "b", "function": {"name": "fetch_page", "arguments": json.dumps({"url": "https://vendor.example/release"})}}]},
                            "finish_reason": "tool_calls"}]}).encode())
                    return Response(json.dumps({"choices": [{"message": {"content": "digest"}, "finish_reason": "stop"}]}).encode())
                if "/search?" in url:
                    return Response(json.dumps({"results": [{"title": "X", "url": "https://news.example/x", "content": "c"}]}).encode())
                return Response(pages[url])

        with tempfile.TemporaryDirectory() as data:
            result = localmodel.run("brief", data, gateway_url="http://gw.example", key="k" * 20, model="hive", system_prompt="s", web=True,
                                    search_url="http://search.example", max_turns=4, timeout=600, opener=Gateway())
        self.assertEqual(result["sources"], ["https://news.example/x", "https://vendor.example/release"])
        sources = {citations.normal_url(u) for u in result["sources"]}
        digest, counts = citations.check("- Model X scores 82.1 [src: https://vendor.example/release]\n- It is the best ever [src: https://made.up/x]\n", sources)
        self.assertEqual((counts["cited"], counts["marked"]), (1, 1))
        self.assertIn("Unverified: It is the best ever", digest)


if __name__ == "__main__":
    unittest.main()
