"""Plain HTTP for the kit: no proxy from the environment and no redirects, so
a grant goes to the address it was given for and nowhere else."""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.request

from . import MediaError

RETRY_WAITS = (2, 5, 10)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def request(url: str, method: str = "GET", body: bytes | None = None, headers: dict | None = None, timeout: float = 120,
            max_bytes: int = 64 * 1024 * 1024, context: ssl.SSLContext | None = None, retries: bool = True,
            sleep=time.sleep) -> tuple[int, dict, bytes]:
    """(status, headers with lower-case names, body). A connection that
    fails, or a 502/503/504, is tried again a few times."""
    handlers = [_NoRedirect, urllib.request.ProxyHandler({})]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    waits = list(RETRY_WAITS) if retries else []
    while True:
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
        try:
            try:
                with opener.open(req, timeout=timeout) as response:
                    status, head, raw = response.status, response.headers, response.read(max_bytes + 1)
            except urllib.error.HTTPError as error:
                with error:
                    status, head, raw = error.code, error.headers, error.read(max_bytes + 1)
        except (OSError, urllib.error.URLError) as error:
            if not waits:
                raise MediaError(f"{url.split('?')[0]} did not answer ({type(error).__name__})") from None
            sleep(waits.pop(0))
            continue
        if status in (502, 503, 504) and waits:
            sleep(waits.pop(0))
            continue
        if len(raw) > max_bytes:
            raise MediaError(f"{url.split('?')[0]} answered with more than {max_bytes} bytes")
        return status, {k.lower(): v for k, v in (head or {}).items()}, raw
