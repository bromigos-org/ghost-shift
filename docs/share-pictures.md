# Share pictures

The groundwork for flagging a website page whose share picture is out of date: fetching a page's share picture and reading it, safely. `scripts/agentlib/sharepic.py`, standard library only. Nothing schedules it yet and nothing files tickets from it (ticket 2304 kept those out).

## Plain path

`share_picture("https://bromigos.org/")` fetches the page, finds its share picture (`og:image`, then `twitter:image`), fetches that, and returns its address, type and, for a PNG, its size and decoded rows. Anything it will not fetch or read raises `SharePicError` with the reason.

## How it stays safe

**Every connection goes to a checked public address.** Each hop is checked on its own, the first request and every redirect alike (at most 5):

- https only, no user name in the address, no local name (`localhost`, `.local`, `.internal`, `.svc`, `.lan`, `.home`, `.arpa`, a name without a dot);
- the name is resolved once, and every address it resolves to must be public (`ipaddress.is_global`: no loopback, private, link-local, shared `100.64/10`, unique-local or IPv4-mapped inside address; and, since Python calls them global, no multicast `224.0.0.0/4` or `ff00::/8` and no IPv6 site-local `fec0::/10`). An address written as an IP literal is held to the same rule before any DNS. A name that answers one public and one private address is refused;
- the socket is opened to that one checked IP (`PinnedHTTPSConnection`), never to the name again, so DNS rebinding between the check and the connect cannot move it. TLS still checks the certificate against the host name.

Proxies are never used: the fetch is `http.client` directly, not a `urllib` opener, so `HTTPS_PROXY`, `ALL_PROXY` and the rest are never read, and the connection refuses a tunnel (`set_tunnel`).

**A PNG too large is refused from its header.** IHDR's width, height, bit depth and colour type are checked first: over 8192 a side, 16 M pixels or 64 MiB of filtered rows, the picture is refused before its row table, its output or its decompressor exist. Inflating is capped at one byte past the size the header promised (that byte is how a too-long stream is caught and refused), so a small file that inflates to gigabytes stops there. The cap is on inflated data only, not on the decoder's whole memory: it keeps the inflated rows while it makes an unfiltered copy of each row, so a picture near the 64 MiB limit holds about twice that until it returns. Interlaced PNGs are refused.

Page bodies are capped at 2 MiB, pictures at 8 MiB.

## Tests

`python3 -m unittest discover -s tests -p test_sharepic.py -v`: the real `http.client` writes each request and parses each answer over a recording socket, so the tests see which IP every hop connected to, the TLS server name, and that proxy settings in the environment change nothing.
