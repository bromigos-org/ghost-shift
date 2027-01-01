Recorded pages for the web tool's tests (tests/test_recorded_pages.py). Each `*.har` file is a HAR 1.2 recording made by Playwright's own
recorder: the page and every subresource its script fetched. The tests replay
it from a local server under its recorded public names; anything not in the
file is never served, and a file with a cookie in it is refused.

`model-catalog.har` was recorded on 2026-12-23 with Playwright 1.66.1 and its
Chromium headless shell 161.0.8219.4:

    context = browser.new_context(record_har_path="model-catalog.har",
                                  record_har_content="embed", record_har_mode="full")
    page = context.new_page(); page.goto("http://models.provider.example/catalog")
    page.wait_for_selector("h2"); context.close()

The page itself is not a provider's: it was written for the harness (a
JavaScript shell, an empty `#__next` and a module script that draws a model
catalog from a JSON file it fetches) and served by a local Python server,
which Chromium reached under the made-up name `models.provider.example`
(`--host-resolver-rules=MAP models.provider.example:80 127.0.0.1:<port>`).
After recording, only Playwright's random page and frame ids were replaced by
`page@1` and `frame@1`.

Real provider pages, recorded the same way from a run with public web egress,
are a follow-up; a new file here is loaded and checked by
`test_every_fixture_loads`. Keep recordings free of cookies, tokens and
signed-in pages.
