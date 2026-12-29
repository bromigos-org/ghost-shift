"""A scheduled job on the lab's own models (scripts/agentlib/localmodel.py;
docs/schedules.md "Which model"): the snapshot's files go into the prompt
within a budget, a web job gets web_search and fetch_page answered here,
private addresses are never opened, and failures hand over no answer.
No network: a stand-in opener.

    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import localmodel  # noqa: E402


class Response(io.BytesIO):
    def __init__(self, body: bytes, content_type: str = "application/json"):
        super().__init__(body)
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Answers the gateway from a list of chat answers, the search service
    and pages from dicts; records every request."""

    def __init__(self, answers, pages=None, results=None):
        self.answers, self.pages, self.results = list(answers), pages or {}, results or []
        self.requests = []

    def __call__(self, request, timeout=0):
        url = request.full_url
        body = json.loads(request.data) if request.data else None
        self.requests.append((url, body, dict(request.header_items())))
        if url.endswith("/v1/chat/completions"):
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Response(json.dumps(answer).encode())
        if "/search?" in url:
            return Response(json.dumps({"results": self.results}).encode())
        if url in self.pages:
            return Response(self.pages[url].encode(), "text/html; charset=utf-8")
        raise urllib.error.URLError("no such page")


def say(text, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}]}


def call(*calls):
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}} for n, (name, args) in enumerate(calls)]},
        "finish_reason": "tool_calls"}]}


class LocalModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = os.path.join(self.tmp.name, "data")
        os.makedirs(self.data)

    def write(self, name, text):
        with open(os.path.join(self.data, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def run_job(self, opener, web=False, max_turns=6):
        return localmodel.run("THE BRIEF", self.data, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="hive",
                              system_prompt="You write a digest.", web=web, search_url="http://search.example:8080", max_turns=max_turns, timeout=600,
                              opener=opener)

    def test_exact_asks_the_gateway_for_that_model_and_no_fallback(self):
        # schedule.py's gateway-model jobs run their own chain and name the
        # model that wrote them; the lab's model is asked as before.
        opener = Opener([say("# Digest")])
        self.run_job(opener)
        self.assertNotIn("disable_fallbacks", opener.requests[0][1])
        opener = Opener([say("# Digest")])
        localmodel.run("THE BRIEF", self.data, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="gpt-6.2-sol",
                       system_prompt="s", web=False, search_url="", max_turns=2, timeout=600, opener=opener, exact=True)
        self.assertIs(opener.requests[0][1]["disable_fallbacks"], True)

    def test_the_files_are_in_the_prompt_and_the_key_only_in_the_header(self):
        self.write("app.json", '{"repo": "app"}')
        self.write("index.md", "what is where")
        self.write("binary.bin", "not text")
        opener = Opener([say("# Digest\n\nAll green.")])
        result = self.run_job(opener)
        self.assertEqual((result["ok"], result["text"], result["turns"], result["usage"]), (True, "# Digest\n\nAll green.", 1, None))
        ((url, body, headers),) = opener.requests
        self.assertEqual((url, body["model"], body.get("tools")), ("http://gateway.example:4000/v1/chat/completions", "hive", None))
        user = body["messages"][1]["content"]
        self.assertTrue(user.startswith("THE BRIEF"))
        self.assertIn("## File: app.json", user)
        self.assertIn("## File: index.md", user)
        self.assertNotIn("binary.bin", user)
        self.assertIn("no file tools", body["messages"][0]["content"])
        self.assertEqual(headers["Authorization"], "Bearer gateway-key-value-123")
        self.assertNotIn("gateway-key-value-123", json.dumps(body))

    def test_a_missing_part_is_asked_for_once_with_no_tools(self):
        import schedule
        from agentlib import schedules
        job = schedules.parse("j", "---\nname: J\nwhen: sat 07:00\ntools: [web]\nmay_file: 3\nfile_to: tracker\nshape: ticket\n---\nCompare the docs of the products.\n")
        block = '```json\n[{"title": "Docs: the board on the big screen", "why": "w", "acceptance": "a"}]\n```'
        opener = Opener([say("# Digest\n\nSuggestion: Docs: the board"), say(block)])
        result = localmodel.run("THE BRIEF", self.data, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="hive",
                                system_prompt="s", web=True, search_url="http://search.example:8080", max_turns=6, timeout=600, opener=opener,
                                follow_up=schedule.proposals_follow_up(job))
        self.assertTrue(result["text"].startswith("# Digest") and result["text"].endswith(block))
        self.assertEqual(len(opener.requests), 2)
        second = opener.requests[1][1]
        self.assertNotIn("tools", second, "the follow-up offers no tools")
        self.assertIn("Your answer suggests:\n- Suggestion: Docs: the board", second["messages"][-1]["content"])
        self.assertIn("`paths` (the exact files", second["messages"][-1]["content"])
        # A block already there, a job that files nothing, or NONE: nothing more.
        self.assertIsNone(schedule.proposals_follow_up(job)("text\n" + block))
        self.assertIsNone(schedule.proposals_follow_up(schedules.parse("k", "---\nname: K\nwhen: sat 07:00\ntools: [web]\n---\nSay what shipped this week.\n")))
        opener = Opener([say("# Digest"), say("NONE")])
        result = localmodel.run("B", self.data, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="hive", system_prompt="s",
                                web=False, search_url="", max_turns=6, timeout=600, opener=opener, follow_up=schedule.proposals_follow_up(job))
        self.assertEqual(result["text"], "# Digest")
        # A reply that is cut off, or no text at all, adds nothing and says why in the log.
        for reply, said in ((say("```json\n[{", finish="length"), "cut off"), (say(""), "no text")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = localmodel.run("B", self.data, gateway_url="http://gateway.example:4000", key="gateway-key-value-123", model="hive",
                                        system_prompt="s", web=False, search_url="", max_turns=6, timeout=600, opener=Opener([say("# Digest"), reply]),
                                        follow_up=schedule.proposals_follow_up(job))
            self.assertEqual(result["text"], "# Digest")
            self.assertIn(said, out.getvalue())

    def test_what_does_not_fit_is_cut_and_said(self):
        self.write("small.json", "{}")
        self.write("huge.json", "x" * 300_000)
        block, cut = localmodel.files_block(self.data, budget=100_000)
        self.assertIn("## File: small.json", block)
        self.assertLess(len(block), 101_000)
        self.assertEqual(len(cut), 1)
        self.assertIn("huge.json (cut to its first", cut[0])

    def test_a_web_job_searches_and_opens_pages_through_its_two_tools(self):
        page = "<html><head><style>x{}</style><script>evil()</script></head><body><h1>Rival</h1><p>Launched a thing.</p></body></html>"
        opener = Opener([call(("web_search", {"query": "rival launch"})), call(("fetch_page", {"url": "https://rival.example/news"}),
                                                                                 ("fetch_page", {"url": "http://169.254.169.254/latest"})),
                         say("# Watch\n\nRival launched a thing.")],
                        pages={"https://rival.example/news": page}, results=[{"title": "Rival news", "url": "https://rival.example/news", "content": "launch"}])
        result = self.run_job(opener, web=True)
        self.assertEqual((result["ok"], result["turns"]), (True, 3))
        urls = [url for url, _body, _headers in opener.requests]
        self.assertIn("http://search.example:8080/search?q=rival+launch&format=json", urls)
        self.assertIn("https://rival.example/news", urls)
        self.assertNotIn("http://169.254.169.254/latest", urls, "a private address is never opened")
        final = opener.requests[-1][1]
        tools = [m["content"] for m in final["messages"] if m["role"] == "tool"]
        self.assertIn("https://rival.example/news", tools[0])
        self.assertIn("Launched a thing.", tools[1])
        self.assertNotIn("evil()", tools[1])
        self.assertTrue(tools[2].startswith("Not opened"))
        self.assertEqual([t["function"]["name"] for t in final["tools"]], ["web_search", "fetch_page"])

    def test_tools_are_not_offered_to_a_job_without_the_web(self):
        opener = Opener([call(("fetch_page", {"url": "https://rival.example/"})), say("The digest.")])
        result = self.run_job(opener)
        # The tool call is not answered (no page is fetched): its empty text
        # is asked once more for the final answer, which comes.
        self.assertEqual((result["ok"], result["text"], len(opener.requests)), (True, "The digest.", 2))
        self.assertNotIn("tools", opener.requests[1][1], "a job without tools is offered none")
        self.assertIn("Your last reply was empty", opener.requests[1][1]["messages"][-1]["content"])

    def test_failures_hand_over_no_answer(self):
        cases = [
            (urllib.error.HTTPError("u", 401, "no", {}, None), "HTTP 401"),
            (urllib.error.URLError("down"), "could not be reached"),
            ({"nope": 1}, "not a chat completion"),
            ([say(""), say(" ")], "no answer (turn 2, finish_reason stop, also after one re-ask)"),
            (say("half a digest", finish="length"), "cut off"),
        ]
        for answer, words in cases:
            result = self.run_job(Opener(answer if isinstance(answer, list) else [answer]))
            self.assertEqual((result["ok"], result["text"]), (False, ""), words)
            self.assertIn(words, result["error"])
        looping = Opener([call(("web_search", {"query": "x"}))] * 3)
        result = self.run_job(looping, web=True, max_turns=3)
        self.assertEqual(result["ok"], False)
        self.assertIn("still calling tools", result["error"])

    def test_public_addresses_only(self):
        for url in ("https://example.com/a", "http://93.184.216.34/"):
            self.assertTrue(localmodel.public_url(url), url)
        for url in ("file:///etc/passwd", "http://localhost/", "http://litellm.litellm.svc.cluster.local:4000/", "http://[::1]/",
                    "https://user:pw@example.com/", "http://intranet/", "ftp://example.com/", "http://grafana.home/", "http://100.64" + ".0.1/"):
            self.assertFalse(localmodel.public_url(url), url)


if __name__ == "__main__":
    unittest.main()



class EmptyAnswers(unittest.TestCase):
    """2026-12-01, the other company's docs-keeper and trend-scout: "the model gave no
    answer (finish_reason stop)" on the lab's model. Reproduced through the
    gateway: on a turn whose request offers no tools, the model still writes a
    tool call, the server parses it away, and content comes back null with
    finish_reason stop (6 of 8). Kept tools: none empty (10 of 10); one
    re-ask after an empty answer: answered (10 of 10)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(self.tmp.name, "index.md"), "w") as handle:
            handle.write("what is where")

    def test_an_empty_answer_is_asked_once_more(self):
        null = {"choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "stop"}], "usage": {"completion_tokens": 77}}
        opener = Opener([null, say("# Digest\n\nAll quiet.")])
        result = localmodel.run("THE BRIEF", self.tmp.name, gateway_url="http://gw", key="gateway-key-value-123", model="hive", system_prompt="s",
                                web=True, search_url="http://search", max_turns=6, timeout=600, opener=opener)
        self.assertEqual((result["ok"], result["text"]), (True, "# Digest\n\nAll quiet."))
        body = opener.requests[1][1]
        self.assertIn("web_search", [t["function"]["name"] for t in body["tools"]], "the tools stay offered on the re-ask")
