"""Run the Pages script from its HTML declaration in the Node screen."""

from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import unittest
from urllib.parse import urljoin


HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "static"
PAGE_PATH = "/pages/pg_" + "p" * 26
PAGE_URL = "https://desk.example" + PAGE_PATH
PAGES_SCRIPT_URL = urljoin(PAGE_URL, "/pages.js")

# HTML uses a JavaScript MIME type essence match for classic scripts.
# https://html.spec.whatwg.org/multipage/scripting.html#prepare-the-script-element
# https://mimesniff.spec.whatwg.org/#javascript-mime-type-essence-match
JAVASCRIPT_TYPES = {
    "application/ecmascript", "application/javascript", "application/x-ecmascript",
    "application/x-javascript", "text/ecmascript", "text/javascript",
    "text/javascript1.0", "text/javascript1.1", "text/javascript1.2",
    "text/javascript1.3", "text/javascript1.4", "text/javascript1.5",
    "text/jscript", "text/livescript", "text/x-ecmascript", "text/x-javascript",
}


class PageScripts(HTMLParser):
    """Find external classic scripts in the Pages shell with scripting enabled."""

    # noscript is raw text with scripting enabled, in both head and body.
    # https://html.spec.whatwg.org/multipage/parsing.html#parsing-main-inhead
    # https://html.spec.whatwg.org/multipage/parsing.html#parsing-main-inbody
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, "noscript")

    def __init__(self):
        super().__init__()
        self.base_href = None
        self.sources = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(reversed(attrs))  # HTML keeps the first duplicate attribute.
        if tag == "base" and "href" in attributes and self.base_href is None:
            self.base_href = attributes["href"] or ""
        if tag != "script" or not attributes.get("src") or "nomodule" in attributes:
            return
        script_type = attributes.get("type") or ""
        if "type" not in attributes and attributes.get("language"):
            script_type = "text/" + attributes["language"]
        if not script_type or script_type.strip(" \t\n\r\f").lower() in JAVASCRIPT_TYPES:
            self.sources.append(attributes["src"])


class PageScriptScreen(unittest.TestCase):
    def run_screen(self, markup):
        parsed = PageScripts()
        parsed.feed(markup)
        parsed.close()
        base_url = urljoin(PAGE_URL, parsed.base_href or "")
        scripts = [STATIC / "pages.js" for src in parsed.sources if urljoin(base_url, src) == PAGES_SCRIPT_URL]
        result = subprocess.run(
            ["node", HERE / "js" / "page_script_screen.mjs", PAGE_URL, base_url, *scripts],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_pages_shell_runs_pages_script(self):
        markup = (STATIC / "pages.html").read_text(encoding="utf-8")
        self.assertEqual(self.run_screen(markup), ["/api/me", "/api" + PAGE_PATH + "/shown"])

    def test_non_javascript_type_does_not_run(self):
        markup = '<base href="/"><script src="pages.js" type="application/json" defer></script>'
        self.assertEqual(self.run_screen(markup), [])

    def test_noscript_does_not_run(self):
        markup = '<base href="/"><noscript><script src="pages.js" defer></script></noscript>'
        self.assertEqual(self.run_screen(markup), [])
