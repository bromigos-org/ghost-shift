"""The founders' notices, posted to the company's Slack or Discord (agents
docs/sessions.md, "Out to Slack or Discord"; docs/connections.md,
"Notices to Slack or Discord").

The session store makes each message (sessions/outbound.py: the store's own
lines, fixed steps and links, nothing else). This sink takes the messages
due for each business on the store's writers' port (`GET /v1/notify/out`,
the broker's relay token), posts each to the business's incoming webhook
(or the founder's own, for direct notices), and says what came of it
(`POST /v1/notify/out/{id}/result`); the store offers a failed one again
with backoff, then gives up. A channel that keeps failing is listed as
"not delivering" on the Connections list until a message gets through.

The company's must-see notices (money, stuck work, lab alerts) and a
founder's test come with no founder (`sub` null): a must-see goes to every
company channel whose address is held; a test names its one `channel`, and
goes only there (`not_configured` when the lab's settings do not name that
channel for the business). With every take the broker says which channels
are the company's and which of them it holds an address for (`company=`,
`held=`), so the store queues a must-see only while one is connected; a
store from before that refuses the words (400), and the take is asked again
without them.

Out only. The webhook addresses are the business's named connections,
stored by the connections receiver like any token (`bromigos connect token
--company <b> --name notify_slack`), mounted at
`<admin dir>/<business>@<name>/token`, read on every post. A name starting
`notify_slack` is Slack's format and must be a hooks.slack.com address; one
starting `notify_discord` is Discord's and must be discord.com's (or
discordapp.com's). Nothing stored is `no_address`; something stored that is
not that kind of webhook address is `not_a_webhook`. Nothing is ever read back from Slack or Discord: a reply
there starts nothing and answers nothing. Never logged: an address, a
message's words.

When the store itself does not answer, nothing above can go out: the store
makes every message. So the sink says it itself (2026-12-12: the store
crash-looped for two hours and nobody was told). Once the store has not
answered the take for STORE_DOWN_SECONDS, one fixed message goes straight to
every company channel whose address is held (`store_down_message`), tried
again every STORE_DOWN_RETRY_SECONDS until one takes it; when the store
answers again, one more says it is back and for how long it was down. Fixed
words and times only; nothing from the store.

Configuration (BROKER_NOTIFY_CONFIG, optional; without it nothing is sent):
    {"businesses": {"<b>": {"channel": "notify_slack",              the company's channel
                            "people": {"<sub>": "notify_slack_nick"}}},   direct, per founder (optional)
     "test_hosts": ["receiver.sandbox.svc.cluster.local:8080"]}    a stand-in receiver's host, for a test company only
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone

WAIT_SECONDS = 25
POST_SECONDS = 10
FAILING_AFTER = 3          # consecutive failures before a channel is "not delivering"
STORE_DOWN_SECONDS = 600   # the store unanswered this long: the founders are told directly
STORE_DOWN_RETRY_SECONDS = 300
_NAME_RE = re.compile(r"notify_(slack|discord)(_[a-z0-9][a-z0-9_]{0,30})?")
_SUB_RE = re.compile(r"[A-Za-z0-9_.@|:-]{1,128}")
_HOSTS = {"slack": ("hooks.slack.com",), "discord": ("discord.com", "discordapp.com")}
_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%-]{1,400}")
_TEST_URL_RE = re.compile(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[A-Za-z0-9._~/%-]{1,400}")


class NotifyConfigError(ValueError):
    pass


def parse_config(text: str, businesses) -> dict:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise NotifyConfigError("the notify configuration is not JSON") from error
    if not isinstance(data, dict) or set(data) - {"businesses", "test_hosts"} or not isinstance(data.get("businesses"), dict):
        raise NotifyConfigError("the notify configuration has `businesses` and optionally `test_hosts`")
    out = {"businesses": {}, "test_hosts": ()}
    hosts = data.get("test_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and re.fullmatch(r"[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", h) for h in hosts):
        raise NotifyConfigError("`test_hosts` is a list of host[:port]")
    out["test_hosts"] = tuple(hosts)
    for name, spec in data["businesses"].items():
        if name not in businesses:
            raise NotifyConfigError(f"`{name}` is not a business of this broker")
        if not isinstance(spec, dict) or set(spec) - {"channel", "people"}:
            raise NotifyConfigError(f"`businesses.{name}` has `channel` and `people` only")
        channel, people = spec.get("channel"), spec.get("people", {})
        channels = [channel] if isinstance(channel, str) else channel if isinstance(channel, list) else [] if channel is None else None
        if channels is None or len(channels) > 4 or not all(isinstance(c, str) and _NAME_RE.fullmatch(c) for c in channels):
            raise NotifyConfigError(f"`businesses.{name}.channel` is notify_slack[_<name>] or notify_discord[_<name>], or a list of them")
        if not isinstance(people, dict) or not all(isinstance(s, str) and _SUB_RE.fullmatch(s) and isinstance(c, str) and _NAME_RE.fullmatch(c)
                                                     for s, c in people.items()):
            raise NotifyConfigError(f"`businesses.{name}.people` maps a founder's sub to a notify_slack_… or notify_discord_… connection")
        # The company's channels: every one that is connected gets each
        # company message (Slack, Discord, or both: whichever a founder connected).
        out["businesses"][name] = {"channels": channels, "people": dict(people)}
    return out


def kind_of(connection: str) -> str:
    return _NAME_RE.fullmatch(connection).group(1)


def _escape_slack(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_body(message: dict) -> dict:
    """Slack's incoming-webhook body: the title, each line linked, its steps
    as context. No mentions: only the words the store made."""
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": message["title"][:150]}}]
    for item in message["items"]:
        link = item["link"]
        line = _escape_slack(item["line"])
        text = f"<{link}|{line}>" if link.startswith("https://") else line
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text[:3000]}})
        if item.get("steps"):
            blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": " ".join(item["steps"])[:3000]}]})
    if message.get("more"):
        blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": f"And {message['more']} more: open BRODEC or the board."}]})
    if message.get("note"):
        blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": str(message["note"])[:300]}]})
    fallback = message["title"] + ": " + "; ".join(i["line"] for i in message["items"])
    return {"text": fallback[:3000], "blocks": blocks[:50], "unfurl_links": False, "unfurl_media": False}


def discord_body(message: dict) -> dict:
    """Discord's webhook body: the title, one embed per line (linked), its
    steps as the description. Mentions are switched off."""
    embeds, linked = [], set()
    for item in message["items"][:10]:
        embed = {"title": item["line"][:256], "description": " ".join(item.get("steps") or [])[:4096] or None}
        if item["link"].startswith("https://") and item["link"] not in linked:      # Discord makes one of several with the same link
            embed["url"] = item["link"]
            linked.add(item["link"])
        embeds.append({k: v for k, v in embed.items() if v is not None})
    more = len(message["items"]) - len(embeds) + (message.get("more") or 0)
    content = message["title"] + (f" (and {more} more: open BRODEC or the board)" if more else "")
    if message.get("note"):
        content += "\n" + str(message["note"])[:300]
    return {"content": content[:2000], "embeds": embeds, "allowed_mentions": {"parse": []}}


def _clock_text(moment: float) -> str:
    """A time as the founders read it: Pacific (UTC when the zone is not there)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(moment, ZoneInfo("America/Los_Angeles")).strftime("%H:%M %Z")
    except Exception:  # noqa: BLE001 - no tz database in the image: UTC, said as such
        return datetime.fromtimestamp(moment, timezone.utc).strftime("%H:%M UTC")


def store_down_message(since: float, now: float) -> dict:
    """The fixed words for a store that does not answer: the one notice the
    store cannot make."""
    minutes = max(1, round((now - since) / 60))
    return {"title": "The session store is not answering",
            "items": [{"line": f"No answer from the session store since {_clock_text(since)} ({minutes} min): VECTOR, the ghosts, "
                               "the pages and these notices wait on it.", "link": "",
                       "steps": ["The brokers keep retrying and lose nothing.",
                                 "The shift doctor files its repair (core_services) on its next run; another message here says when it is back."]}]}


def store_back_message(since: float, now: float) -> dict:
    minutes = max(1, round((now - since) / 60))
    return {"title": "The session store answers again",
            "items": [{"line": f"It did not answer from {_clock_text(since)} to {_clock_text(now)} ({minutes} min).", "link": "", "steps": []}]}


class NotifySink:
    """One thread per configured business: take, post, answer."""

    def __init__(self, config: dict, admin_dir: str, sessions_url: str, token, log, post=None, connect=None, sleep=None, clock=time.time):
        self.config = config
        self.admin_dir = admin_dir
        parts = urllib.parse.urlsplit(sessions_url or "")
        self.store = (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)) if parts.hostname else None
        self.token = token
        self.log = log
        self._post = post or self._http_post
        self._connect = connect or self._store_connection
        self.stop = threading.Event()
        self._sleep = sleep or self.stop.wait
        self.clock = clock
        self._lock = threading.Lock()
        # Per (business, connection): consecutive failures, last good, last failure and why.
        self.health: dict = {}
        # Businesses whose store refused the take's `company=` and `held=` (a store from before them).
        self.plain: set = set()
        # Per business, while the store does not answer: since when, when the
        # founders were told directly, and when that was last tried.
        self.outage: dict = {}

    # -- addresses ---------------------------------------------------------------

    def address(self, business: str, connection: str) -> str | None:
        return self.address_or_why(business, connection)[0]

    def address_or_why(self, business: str, connection: str) -> tuple:
        """(the webhook address, None), or (None, why): `no_address` when
        nothing is stored, `not_a_webhook` when what is stored is not this
        channel's kind of webhook address. Never the value, any part of it
        or its length."""
        try:
            with open(f"{self.admin_dir}/{business}@{connection}/token", "rb") as handle:
                raw = handle.read(1024)
        except OSError:
            return None, "no_address"
        if not raw.strip():
            return None, "no_address"
        try:
            url = raw.decode("ascii").strip()
        except UnicodeDecodeError:
            return None, "not_a_webhook"
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc.lower()
        if host in self.config["test_hosts"]:
            return (url, None) if _TEST_URL_RE.fullmatch(url) else (None, "not_a_webhook")
        if not _URL_RE.fullmatch(url) or parts.hostname not in _HOSTS[kind_of(connection)]:
            return None, "not_a_webhook"
        return url, None

    def connections_for(self, business: str, sub: str) -> list:
        """A founder's own channel when the lab names one and it is
        connected; else every connected company channel."""
        spec = self.config["businesses"].get(business) or {}
        own = spec.get("people", {}).get(sub)
        if own and self.address(business, own) is not None:
            return [own]
        held = [c for c in spec.get("channels", []) if self.address(business, c) is not None]
        return held or ([own] if own else list(spec.get("channels", []))[:1])

    # -- posting -------------------------------------------------------------------

    def _http_post(self, url: str, body: bytes) -> int:
        parts = urllib.parse.urlsplit(url)
        kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = kind(parts.hostname, parts.port, timeout=POST_SECONDS)
        try:
            conn.request("POST", parts.path + (f"?{parts.query}" if parts.query else ""), body=body,
                         headers={"Content-Type": "application/json", "User-Agent": "bromigos-notices"})
            response = conn.getresponse()
            response.read(4096)
            return response.status
        finally:
            conn.close()

    def deliver(self, business: str, item: dict) -> tuple:
        """(state, error) for one message: posted to its founder's channel,
        or to every connected company channel; sent when one took it."""
        return self.deliver_each(business, item)[:2]

    def configured(self, business: str) -> list:
        """Every notice channel the lab's settings name for the business."""
        spec = self.config["businesses"].get(business) or {}
        return list(dict.fromkeys(list(spec.get("channels", [])) + list(spec.get("people", {}).values())))

    def held(self, business: str) -> tuple:
        """(the company's channels, those whose address is held), for the store."""
        channels = list((self.config["businesses"].get(business) or {}).get("channels", []))
        return channels, [c for c in channels if self.address(business, c) is not None]

    def deliver_each(self, business: str, item: dict) -> tuple:
        """(state, error, each channel's outcome {connection: {"ok", "why"}})."""
        if item.get("channel") is not None:
            # A founder's test: its one channel, only when the settings name it.
            channel = item["channel"]
            if not isinstance(channel, str) or not _NAME_RE.fullmatch(channel) or channel not in self.configured(business):
                return "failed", "not_configured", {}
            connections = [channel]
        else:
            connections = self.connections_for(business, item.get("sub") or "")
        if not connections:
            return "failed", "no_channel", {}
        results = [self._deliver_one(business, c, item) for c in connections]
        each = {c: {"ok": r[0] == "sent", "why": None if r[0] == "sent" else (r[1] or "failed")} for c, r in zip(connections, results)}
        sent = next((r for r in results if r[0] == "sent"), None)
        if sent is not None:
            return sent[0], sent[1], each
        # Which channels it failed on, after the reason (http_500:slack:discord),
        # so the founder's card can say "the notice to Slack was not delivered".
        return "failed", ":".join([results[0][1] or "failed"] + sorted({kind_of(c) for c in connections}))[:60], each

    def _deliver_one(self, business: str, connection: str, item: dict) -> tuple:
        url, why = self.address_or_why(business, connection)
        if url is None:
            self._note(business, connection, False, why)
            return "failed", why
        body = slack_body(item["message"]) if kind_of(connection) == "slack" else discord_body(item["message"])
        try:
            status = self._post(url, json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        except (OSError, http.client.HTTPException):
            self._note(business, connection, False, "unreachable")
            return "failed", "unreachable"
        if 200 <= status < 300:
            self._note(business, connection, True, None)
            return "sent", None
        why = "rate_limited" if status == 429 else f"http_{status}"
        self._note(business, connection, False, why)
        return "failed", why

    def _note(self, business: str, connection: str, ok: bool, why: str | None) -> None:
        now = self.clock()
        with self._lock:
            row = self.health.setdefault((business, connection), {"failures": 0, "last_ok": None, "last_refused": None, "why": None})
            if ok:
                row.update(failures=0, last_ok=now, why=None)
            else:
                row.update(failures=row["failures"] + 1, last_refused=now, why=why)
        self.log(event="notify", business=business, connection=connection, result="sent" if ok else "failed", reason=why)

    def seed(self, business: str, kept: dict) -> None:
        """Each channel's health as the store keeps it."""
        with self._lock:
            for connection, row in kept.items():
                if not (isinstance(connection, str) and isinstance(row, dict) and isinstance(row.get("failures"), int)):
                    continue
                self.health[(business, connection)] = {"failures": max(0, row["failures"]), "last_ok": _moment(row.get("last_ok")),
                                                       "last_refused": _moment(row.get("last_refused")),
                                                       "why": row.get("why") if isinstance(row.get("why"), str) else None}

    def state(self, business: str, connection: str) -> dict:
        with self._lock:
            return dict(self.health.get((business, connection)) or {"failures": 0, "last_ok": None, "last_refused": None, "why": None})

    # -- the store ---------------------------------------------------------------

    def _store_connection(self, timeout: float):
        scheme, host, port = self.store
        kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return kind(host, port, timeout=timeout)

    def _store(self, business: str, method: str, path: str, body: dict | None, timeout: float) -> tuple:
        token = self.token()
        if not token or self.store is None:
            return 0, {}
        conn = self._connect(timeout)
        try:
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "application/json", "User-Agent": "agent-broker"}
            data = None
            if body is not None:
                data = json.dumps(body).encode("ascii")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            response = conn.getresponse()
            raw = response.read(1 << 20)
            try:
                return response.status, json.loads(raw or b"{}")
            except ValueError:
                return response.status, {}
        finally:
            conn.close()

    def once(self, business: str) -> int:
        """Take what is due for one business, post it, answer. Returns how
        many were taken; -1 when the store has no outbox (an older one)."""
        path = f"/v1/notify/out?wait={WAIT_SECONDS}"
        if business not in self.plain:
            company, held = self.held(business)
            path += "&" + urllib.parse.urlencode({"company": ",".join(company), "held": ",".join(held)}, safe=",")
        try:
            status, page = self._store(business, "GET", path, None, WAIT_SECONDS + 15)
        except (OSError, http.client.HTTPException):
            self.store_unanswered(business)
            return 0
        if status >= 500:
            self.store_unanswered(business)
            return 0
        if status:
            self.store_answered(business)
        if status == 400 and business not in self.plain:
            self.plain.add(business)         # a store from before `company=` and `held=`: ask without them
            return 0
        if status == 404:
            return -1
        if status != 200:
            return 0
        messages = page.get("messages") if isinstance(page.get("messages"), list) else []
        # The store keeps each channel's health (a store from before it sends
        # none, and then takes none back): its count is the one that counts,
        # so a restart of this broker starts from it.
        kept = page.get("channels") if isinstance(page.get("channels"), dict) else None
        if kept is not None:
            self.seed(business, kept)
        for item in messages:
            if not isinstance(item, dict) or not isinstance(item.get("out_id"), int) or not isinstance(item.get("message"), dict):
                continue
            state, why, each = self.deliver_each(business, item)
            body = {"state": state, **({"error": why} if why else {}), **({"channels": each} if kept is not None and each else {})}
            try:
                self._store(business, "POST", f"/v1/notify/out/{item['out_id']}/result", body, 15)
            except (OSError, http.client.HTTPException):
                pass
        return len(messages)

    def store_unanswered(self, business: str) -> None:
        """The take found no store: once that has lasted STORE_DOWN_SECONDS, the
        company's channels hear it from here, the one notice the store cannot make."""
        now = self.clock()
        with self._lock:
            row = self.outage.setdefault(business, {"since": now, "told": None, "tried": None})
            if row["told"] is not None or now - row["since"] < STORE_DOWN_SECONDS:
                return
            if row["tried"] is not None and now - row["tried"] < STORE_DOWN_RETRY_SECONDS:
                return
            row["tried"] = now
            since = row["since"]
        state, why, _each = self.deliver_each(business, {"sub": None, "message": store_down_message(since, now)})
        if state == "sent":
            with self._lock:
                if business in self.outage:
                    self.outage[business]["told"] = now
        self.log(event="notify_store_down", business=business, result=state, reason=why, minutes=round((now - since) / 60))

    def store_answered(self, business: str) -> None:
        """The store answers again: when the founders were told it was down, they are told it is back."""
        with self._lock:
            row = self.outage.pop(business, None)
        if not row or row["told"] is None:
            return
        now = self.clock()
        state, why, _each = self.deliver_each(business, {"sub": None, "message": store_back_message(row["since"], now)})
        self.log(event="notify_store_back", business=business, result=state, reason=why, minutes=round((now - row["since"]) / 60))

    def follow(self, business: str) -> None:
        while not self.stop.is_set():
            taken = self.once(business)
            if taken < 0:
                self._sleep(600)         # a store from before the outbox: ask again later
            elif taken == 0:
                self._sleep(2)

    def start(self) -> list:
        threads = [threading.Thread(target=self.follow, args=(b,), name=f"notify-{b}", daemon=True) for b in self.config["businesses"]]
        for thread in threads:
            thread.start()
        return threads


def _moment(value) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _iso(moment) -> str | None:
    if moment is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def catalogue_rows(sink: NotifySink | None, business: str, entry) -> list:
    """The business's notice channels for the Connections list: connected,
    not connected (with the one step), or not delivering."""
    if sink is None:
        return []
    spec = sink.config["businesses"].get(business)
    if not spec:
        return []
    rows = []
    names = list(spec.get("channels", [])) + sorted(set(spec.get("people", {}).values()) - set(spec.get("channels", [])))
    for connection in names:
        provider = kind_of(connection)
        label = f"Notices to {'Slack' if provider == 'slack' else 'Discord'}" + (f" ({connection.split('_', 2)[2]})" if connection.count("_") >= 2 else "")
        health = sink.state(business, connection)
        held = sink.address(business, connection) is not None
        if not held:
            rows.append(entry(f"notify.{connection}", "tools", label, provider, "not_connected", connect="token", may=["act"], outward=True,
                              needs=f"Make an incoming webhook in {'Slack' if provider == 'slack' else 'Discord'}, then: "
                                    f"bromigos connect token --company {business} --name {connection}"))
        elif health["failures"] >= FAILING_AFTER:
            rows.append(entry(f"notify.{connection}", "tools", label, provider, "refused", connect="token", may=["act"], outward=True,
                              refused_reason="not_delivering", last_refused=_iso(health["last_refused"]), last_ok=_iso(health["last_ok"]),
                              detail=f"Not delivering: the last {health['failures']} messages failed ({health['why']}). They are tried again."))
        else:
            rows.append(entry(f"notify.{connection}", "tools", label, provider, "connected", connect="token", may=["act"], outward=True,
                              last_ok=_iso(health["last_ok"]), detail="Sends the founders' notices out; nothing in the channel can answer or start anything."))
    return rows
