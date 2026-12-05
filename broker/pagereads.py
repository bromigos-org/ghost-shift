"""The broker's side of pages (docs/pages.md): reading the business's page
sources for the session store, never for a viewer.

Every PAGE_LOOP_SECONDS, for each business whose admin configuration marks
a query as a page source (`page` on the query, docs/admin.md), the reader:

1. asks the store which sources pages want now (`POST /v1/pages/wanted` on
   the writers' port, as the relay writer, `Session-Tenant` the business):
   each distinct source and parameters of every page opened in the last ten
   minutes, being made, or pinned, whose last reading is older than its
   interval;
2. reads each through the admin desk (`read_for_page`): the query's own
   tool with the page's parameters among those its `page` lists, the answer
   held to the query's shape like every read, so a person-level answer is
   refused whole;
3. posts the readings back (`POST /v1/pages/readings`), with the registry
   (each page source's name, about, parameters, keys and interval: never a
   value) when it changed or every ten minutes.

One read per distinct query per interval for the whole business, however
many people look; at most PAGE_READS_PER_DAY a day per business, after
which a source is `over_budget` until the next day (UTC). The last
LIVE_RESERVE of them are kept for sources the store marks `live` (a live
call's page; docs/pages.md, "When the reads run short"). A read that takes
longer than PAGE_READ_SECONDS is `slow` and the store keeps the last good
one. A store from before pages answers 404: the reader says so once and
asks again in ten minutes.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.parse
from datetime import datetime, timezone

from admin import PAGE_READS_PER_DAY, source_name

# The last reads of a day are kept for a live call's page (docs/pages.md, "When the reads run short"; the related change): with
# fewer than this many left, only a source the store marks `live` is read; an open or pinned page's waits for tomorrow.
LIVE_RESERVE = PAGE_READS_PER_DAY // 10

PAGE_LOOP_SECONDS = 15.0
PAGE_READ_SECONDS = 20.0
REGISTRY_EVERY_SECONDS = 600.0
OLD_STORE_WAIT_SECONDS = 600.0
MAX_READS_A_LOOP = 10


# The business's calendar counts (google_desk.py calendar_counts), when its
# Google configuration marks `pages.calendar`.
CALENDAR = "google.calendar"
CALENDAR_DAYS = [7, 14, 30]
# The business's mailboxes as tracked conversations (mail_desk.py `page`),
# when its Google configuration marks `pages.mail`: counts by kind and
# urgency, and a card for each that needs a reply. Owners only.
MAIL = "google.mail"
MAIL_DAYS = [30, 7, 14, 60, 90]


def registry(site, google_site=None) -> list:
    """The business's page sources as the store lists them: names, never a
    value. Every one reads the business's own service connections, never a
    person's own account."""
    out = []
    for query in (site.queries if site else ()):
        if query.page is None:
            continue
        out.append({"name": source_name(site, query), "about": query.page["about"], "params": query.page["params"],
                    "keys": sorted(query.keys)[:60], "every": query.page["every"], "people": False, "audience": query.page["audience"],
                    "min_group": query.page["min_group"]})
    if google_site is not None and "calendar" in getattr(google_site, "pages", {}):
        out.append({"name": CALENDAR, "about": "Events and calls a day on the company's shared calendars, from today (counts only)",
                    "params": {"days": CALENDAR_DAYS}, "keys": ["days", "date", "events", "calls", "time_zone"], "every": google_site.pages["calendar"],
                    "people": False, "audience": "members", "min_group": 0})
    if google_site is not None and "mail" in getattr(google_site, "pages", {}):
        out.append({"name": MAIL, "about": "The company's mailboxes as tracked conversations: by kind and urgency, a card for each that needs a reply (codes only)",
                    "params": {"days": MAIL_DAYS}, "keys": ["days", "counts", "by_kind", "by_urgency", "cards", "mailboxes", "unread"],
                    "every": google_site.pages["mail"], "people": False, "audience": "owners", "min_group": 0})
    return out


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PageReader:
    def __init__(self, relay, admin, log, clock=time.time, every: float = PAGE_LOOP_SECONDS, timeout: float = 30.0, google=None, plane=None,
                 views: dict | None = None, mail=None):
        self.relay, self.admin, self.log, self.clock, self.every, self.timeout = relay, admin, log, clock, every, timeout
        self.google, self.mail = google, mail
        # The tracker (Plane) and where each business's live view
        # opens a page, to put a "Live page" link on the item a page is about.
        self.plane, self.views = plane, dict(views or {})
        self._stop = threading.Event()
        self._sent_registry: dict = {}      # business -> (digest, when)
        self._old_store_until: dict = {}    # business -> when to ask again
        self._reads: dict = {}              # business -> (UTC day, count)

    def businesses(self) -> list:
        names = {name for name, site in self.admin.sites.items() if any(q.page for q in site.queries)}
        if self.google is not None:
            names |= {name for name, site in self.google.sites.items() if getattr(site, "pages", None)}
        if self.plane is not None:
            names |= {name for name in self.views if name in getattr(self.plane, "sites", {})}
        return sorted(names)

    def _read(self, business: str, source: str, params: dict) -> dict:
        """One source's reading: the calendar's counts, or an admin query."""
        if source == CALENDAR:
            days = params.get("days", CALENDAR_DAYS[0])
            if self.google is None or set(params) - {"days"} or days not in CALENDAR_DAYS:
                return {"status": "not_listed", "why": "these parameters are not among the source's", "ms": 0}
            began = time.monotonic()
            try:
                data = self.google.calendar_counts(business, days)
            except Exception as error:  # noqa: BLE001 - a calendar that cannot be read is this source's line, never the reader's
                return {"status": "failed", "why": type(error).__name__[:40], "ms": int((time.monotonic() - began) * 1000)}
            return {"status": "ok", "data": data, "ms": int((time.monotonic() - began) * 1000)}
        if source == MAIL:
            days = params.get("days", MAIL_DAYS[0])
            if self.mail is None or set(params) - {"days"} or days not in MAIL_DAYS:
                return {"status": "not_listed", "why": "these parameters are not among the source's", "ms": 0}
            began = time.monotonic()
            try:
                data = self.mail.page(business, days)
            except Exception as error:  # noqa: BLE001 - a mailbox that cannot be read is this source's line, never the reader's
                return {"status": "failed", "why": str(getattr(error, "reason", "") or type(error).__name__)[:40],
                        "ms": int((time.monotonic() - began) * 1000)}
            return {"status": "ok", "data": data, "ms": int((time.monotonic() - began) * 1000)}
        if business not in self.admin.sites:
            return {"status": "not_listed", "why": "no such page source", "ms": 0}
        return self.admin.read_for_page(business, source, params, PAGE_READ_SECONDS)

    def _url(self, path: str) -> str:
        parts = urllib.parse.urlsplit(self.relay.url)
        return f"{parts.scheme}://{parts.netloc}{path}"

    def _post(self, business: str, path: str, body: dict) -> tuple:
        token = self.relay.token()
        if token is None:
            return 0, {"error": "no_writer_token"}
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        raw_body = json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            status, raw = self.relay.send(self._url(path), headers, raw_body, self.timeout)
        except Exception as error:   # noqa: BLE001 - a store that is away is a log line, never a crash
            return 0, {"error": type(error).__name__[:40]}
        try:
            answer = json.loads(raw) if raw else {}
        except ValueError:
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    def _take_read(self, business: str, now: float, priority: str = "live") -> bool:
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        seen_day, count = self._reads.get(business, (day, 0))
        if seen_day != day:
            count = 0
        if count >= PAGE_READS_PER_DAY or (priority != "live" and count >= PAGE_READS_PER_DAY - LIVE_RESERVE):
            self._reads[business] = (day, count)
            return False
        self._reads[business] = (day, count + 1)
        return True

    def once(self, business: str) -> dict:
        """One pass for one business: {wanted, read, posted} or why not."""
        now = self.clock()
        if self._old_store_until.get(business, 0) > now:
            return {"skipped": "store_without_pages"}
        site = self.admin.sites.get(business)
        google_site = self.google.sites.get(business) if self.google is not None else None
        entries = registry(site, google_site)
        digest = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
        sent = self._sent_registry.get(business)
        send_registry = sent is None or sent[0] != digest or now - sent[1] >= REGISTRY_EVERY_SECONDS
        status, wanted = self._post(business, "/v1/pages/wanted", {})
        if status == 404:
            self._old_store_until[business] = now + OLD_STORE_WAIT_SECONDS
            self.log(time=_iso(now), event="pages", business=business, result="store_without_pages")
            return {"skipped": "store_without_pages"}
        if status != 200 or not isinstance(wanted.get("due"), list):
            return {"failed": f"wanted_{status}"}
        linked = self._link_pages(business, wanted.get("links") or [])
        readings = []
        for item in wanted["due"][:MAX_READS_A_LOOP]:
            source, params = item.get("source"), item.get("params")
            if not isinstance(source, str) or source.split(".", 1)[0] in ("store", "page") or not isinstance(params, dict):
                continue
            at = self.clock()
            priority = item.get("priority") if item.get("priority") in ("live", "open", "pinned") else "live"
            if not self._take_read(business, at, priority):
                spent = self._reads.get(business, ("", 0))[1] >= PAGE_READS_PER_DAY
                readings.append({"source": source, "params": params, "state": "over_budget", "as_of": _iso(at),
                                 "why": f"this business's {PAGE_READS_PER_DAY} page reads today are spent" if spent
                                 else "today's last page reads are kept for a live call's page"})
                continue
            result = self._read(business, source, params)
            reading = {"source": source, "params": params, "as_of": _iso(at), "ms": min(int(result.get("ms") or 0), 600000)}
            if result["status"] == "ok":
                reading.update(state="ok", data=result["data"])
            elif result["status"] == "failed" and reading["ms"] >= PAGE_READ_SECONDS * 1000 - 500:
                reading.update(state="slow", why=f"no answer within {int(PAGE_READ_SECONDS)} s")
            else:
                reading.update(state=result["status"], why=str(result.get("why") or "")[:200])
            readings.append(reading)
        if not readings and not send_registry:
            return {"wanted": wanted.get("wanted", 0), "read": 0, **({"linked": linked} if linked else {})}
        body = {"schema": 1, "readings": readings}
        if send_registry:
            body["registry"] = entries
        status, answer = self._post(business, "/v1/pages/readings", body)
        if status == 200 and send_registry:
            self._sent_registry[business] = (digest, now)
        self.log(time=_iso(now), event="pages", business=business, result="read", wanted=wanted.get("wanted", 0), read=len(readings),
                 states=sorted({r["state"] for r in readings}), store=status)
        return {"wanted": wanted.get("wanted", 0), "read": len(readings), "posted": status, **({"linked": linked} if linked else {})}

    def _link_pages(self, business: str, links: list) -> int:
        """A page whose home is a tracker item's work gets one
        keyed link on that item ("Live page: <title>"), through the tracker
        route the broker already uses for the tick (a comment with its link,
        keyed, so Plane itself refuses it twice). Only where the business's
        live view address is set; the store is told, so it asks once."""
        view = self.views.get(business)
        if self.plane is None or not view or business not in getattr(self.plane, "sites", {}):
            return 0
        done = 0
        for link in links[:10]:
            if not isinstance(link, dict) or not all(isinstance(link.get(k), str) for k in ("page_id", "title", "project", "ref")):
                continue
            title = " ".join(link["title"].split())[:150]
            update = {"project": link["project"], "item": f"ref:{link['ref']}", "key": f"page/{link['page_id']}", "state": "",
                      "text": f"Live page: {title}. Opens on the company's own network.",
                      "links": [{"title": f"Live page: {title}", "url": f"{view.rstrip('/')}/pages/{link['page_id']}"}]}
            try:
                (result,) = self.plane.updates(business, [update])
            except Exception as error:  # noqa: BLE001 - a tracker that is away is this link's line, never the reader's
                self.log(time=_iso(self.clock()), event="pages", business=business, result="link_failed", reason=type(error).__name__[:40])
                continue
            if result.get("result") in ("posted", "present"):
                status, _answer = self._post(business, "/v1/pages/linked", {"page_id": link["page_id"], "ref": link["ref"]})
                done += status == 200
        return done

    def _loop(self) -> None:
        while not self._stop.is_set():
            for business in self.businesses():
                try:
                    self.once(business)
                except Exception as error:  # noqa: BLE001 - one business's bad pass never stops the others
                    self.log(time=_iso(self.clock()), event="pages", business=business, result="error", reason=type(error).__name__[:40])
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="pages", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
