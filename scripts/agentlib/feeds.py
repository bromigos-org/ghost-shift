"""Public feeds for a scheduled job (`feeds:` in a schedule file,
docs/schedules.md "Feeds"): RSS and Atom, and a forum's public listings
(Reddit's subreddit listings), fetched read-only, with no login, at a polite
rate, once per run, into `_feeds.json` in the job's working directory before
the model starts.

Everything fetched is other people's text: data for the model, never
instructions, cleaned and cut here. A post whose content is only an image
is recorded with its title, link and image address and `image_only: true`:
the model says "image not read" instead of guessing what it shows.

Reddit refuses many automated clients. For a subreddit the helper tries, in
order, Reddit's official API with the business's app credentials (when the
account broker gave them; read in code, never shown to a model), the public
RSS listing, the JSON listing and old.reddit's RSS, and records which one
answered (and why the others did not), so a run says what worked from where
it ran.

Other kinds of source, besides a feed address:

  * a Lemmy community, `https://<instance>/c/<community>`: its RSS of the
    week's top posts, then its public API;
  * `github-topics:<topic>,<topic>`: GitHub's public search for repositories
    with those topics pushed in the last 7 days, most starred first, and
    each one's README (the tools a setup uses are written there, better data
    than a screenshot);
  * `search:<query>`: the lab's own search engine (business.yml
    `schedule_local.search_url`, never an address from the schedule file),
    this week's results, titles and snippets.

Every item gets the desktop tools and colour palettes its words name
(`tools`, `palettes`, matched against a fixed list here), and the file the
counts over all items, so a job counts what the sources say, in code.
Standard library only.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from base64 import b64encode
from datetime import datetime, timedelta, timezone

__all__ = ["fetch_all", "parse_feed", "parse_reddit_json", "parse_lemmy_json", "candidates", "tools_in", "FILE", "MAX_FEEDS", "TOOLS", "PALETTES"]

FILE = "_feeds.json"
MAX_FEEDS = 10
MAX_ITEMS = 25
MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 1200
PAUSE_SECONDS = 2.0
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) scheduled-digest-feeds/1.0 (read-only, public listings)"
MAX_REPOS = 12          # github-topics: the most starred repositories read
MAX_README = 6000       # of each README, what is matched and kept
_LEMMY = re.compile(r"https://([a-z0-9.-]+\.[a-z]{2,})/c/([A-Za-z0-9_]{2,40})/?$")
_TOPIC = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
# The desktop tools and the colour palettes a setup may name, by family.
# Matched as whole words in any case; the first name is the one counted.
TOOLS = {
    "window manager": [["hyprland"], ["sway"], ["i3", "i3wm"], ["bspwm"], ["niri"], ["awesomewm", "awesome wm"], ["qtile"], ["river"], ["dwm"],
                       ["xmonad"], ["openbox"], ["kde plasma", "plasma"], ["gnome"]],
    "bar": [["waybar"], ["polybar"], ["eww"], ["ags", "aylur's gtk shell"], ["quickshell"], ["noctalia"], ["hyprpanel"], ["ironbar"], ["yambar"]],
    "launcher": [["rofi"], ["wofi"], ["fuzzel"], ["tofi"], ["walker"], ["anyrun"], ["ulauncher"], ["dmenu"]],
    "terminal": [["kitty"], ["alacritty"], ["foot"], ["wezterm"], ["ghostty"], ["st"], ["konsole"]],
    "notifications": [["dunst"], ["mako"], ["swaync", "swaynotificationcenter"], ["fnott"]],
    "lock screen": [["hyprlock"], ["swaylock"], ["gtklock"], ["i3lock"]],
    "wallpaper": [["hyprpaper"], ["swww"], ["waypaper"], ["swaybg"], ["mpvpaper"]],
    "editor": [["neovim", "nvim"], ["helix"], ["emacs"], ["vscode", "vs code"], ["zed"]],
    "shell": [["zsh"], ["fish"], ["nushell"]],
    "prompt": [["starship"], ["oh-my-posh"], ["powerlevel10k", "p10k"]],
    "multiplexer": [["tmux"], ["zellij"]],
    "file manager": [["yazi"], ["ranger"], ["lf"], ["nnn"], ["thunar"], ["nautilus"], ["dolphin"]],
    "system monitor": [["btop"], ["htop"], ["bottom"]],
    "fetch": [["fastfetch"], ["neofetch"], ["pfetch"], ["nitch"]],
    "git": [["lazygit"]],
    "visualiser": [["cava"]],
    "colour generator": [["pywal", "wal"], ["wallust"], ["matugen"]],
}
PALETTES = [["catppuccin"], ["gruvbox"], ["nord"], ["tokyo night", "tokyonight"], ["rose pine", "rosé pine", "rose-pine"], ["everforest"],
            ["kanagawa"], ["dracula"], ["solarized"], ["onedark", "one dark"], ["nightfox"], ["oxocarbon"], ["gruvbox material"]]
_REDDIT = re.compile(r"https?://(?:www\.|old\.)?reddit\.com/r/([A-Za-z0-9_]{2,21})(?:/(top|new|hot))?/?(?:[.?].*)?$")
_IMAGE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif)(?:\?|$)", re.I)
_TAG = re.compile(r"<[^>]+>")
_ATOM = "{http://www.w3.org/2005/Atom}"
_MEDIA = "{http://search.yahoo.com/mrss/}"


def _clean(text, limit: int = MAX_TEXT) -> str:
    text = html.unescape(_TAG.sub(" ", str(text or "")))
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return " ".join(text.split())[:limit]


def public(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or "." not in host:
        return False
    if host == "localhost" or host.endswith((".local", ".internal", ".svc", ".lan", ".home")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _word(name: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9_-])" + r"[\s_-]?".join(re.escape(part) for part in name.split()) + r"(?![A-Za-z0-9_-])", re.IGNORECASE)


_TOOL_WORDS = [(family, names[0], [_word(n) for n in names]) for family, groups in TOOLS.items() for names in groups]
_PALETTE_WORDS = [(names[0], [_word(n) for n in names]) for names in PALETTES]
# Too common as plain words to count from a title or snippet alone.
_AMBIGUOUS = {"st", "river", "foot", "fish", "bash", "lf", "bottom", "plasma", "wal", "zed", "nord", "gnome", "awesomewm"}


def tools_in(text: str, strict: bool = False) -> tuple[list[str], list[str]]:
    """(tools, palettes) a text names. `strict` (titles and snippets) leaves
    out the names that are also ordinary words."""
    text = str(text or "")
    tools = [name for _family, name, words in _TOOL_WORDS if not (strict and name in _AMBIGUOUS) and any(w.search(text) for w in words)]
    palettes = [name for name, words in _PALETTE_WORDS if not (strict and name in _AMBIGUOUS) and any(w.search(text) for w in words)]
    return tools, palettes


def family_of(tool: str) -> str:
    return next((family for family, name, _words in _TOOL_WORDS if name == tool), "")


def candidates(url: str) -> list[str]:
    """The addresses to try for one feed, in order."""
    lemmy = _LEMMY.match(url)
    if lemmy:
        host, community = lemmy.groups()
        return [f"https://{host}/feeds/c/{community}.xml?sort=TopWeek",
                f"https://{host}/api/v3/post/list?community_name={community}&sort=TopWeek&limit={MAX_ITEMS}"]
    match = _REDDIT.match(url)
    if not match:
        return [url]
    sub, sort = match.group(1), match.group(2) or "top"
    window = "?t=week" if sort == "top" else ""
    joiner = "&" if window else "?"
    return [f"https://www.reddit.com/r/{sub}/{sort}/.rss{window}", f"https://www.reddit.com/r/{sub}/{sort}.json{window}{joiner}limit={MAX_ITEMS}",
            f"https://old.reddit.com/r/{sub}/{sort}/.rss{window}"]


def _images(text: str) -> list[str]:
    found = re.findall(r"""(?:src|href)=["'](https://[^"']+)["']""", str(text or ""))
    return [u for u in dict.fromkeys(found) if _IMAGE.search(u) or "i.redd.it" in u or "preview.redd.it" in u][:4]


def _item(title, link, author, published, body_html: str, extra_images=()) -> dict:
    text = _clean(body_html)
    images = list(dict.fromkeys([*extra_images, *_images(body_html)]))[:4]
    # Reddit's RSS wraps every post in "submitted by /u/x [link] [comments]";
    # what is left without it says whether the post has words of its own.
    words = re.sub(r"submitted by /?u/\S+|\[link\]|\[comments\]", " ", text).strip()
    return {"title": _clean(title, 300), "link": str(link or "")[:500], "author": _clean(author, 80), "published": str(published or "")[:40],
            "text": words[:MAX_TEXT], "images": images, "image_only": bool(images) and len(words) < 40}


def parse_feed(raw: bytes) -> list[dict]:
    """RSS 2.0 or Atom: up to MAX_ITEMS items."""
    root = ET.fromstring(raw)
    out = []
    if root.tag == f"{_ATOM}feed":
        for entry in root.findall(f"{_ATOM}entry")[:MAX_ITEMS]:
            link = next((l.get("href") for l in entry.findall(f"{_ATOM}link") if l.get("rel") in (None, "alternate")), "")
            body = (entry.findtext(f"{_ATOM}content") or entry.findtext(f"{_ATOM}summary") or "")
            thumbs = [t.get("url") for t in entry.findall(f"{_MEDIA}thumbnail") if t.get("url")]
            out.append(_item(entry.findtext(f"{_ATOM}title"), link, entry.findtext(f"{_ATOM}author/{_ATOM}name"),
                             entry.findtext(f"{_ATOM}updated") or entry.findtext(f"{_ATOM}published"), body, thumbs))
        return out
    channel = root.find("channel")
    for entry in (channel.findall("item") if channel is not None else [])[:MAX_ITEMS]:
        out.append(_item(entry.findtext("title"), entry.findtext("link"), entry.findtext("author") or entry.findtext("{http://purl.org/dc/elements/1.1/}creator"),
                         entry.findtext("pubDate"), entry.findtext("description") or ""))
    return out


def parse_reddit_json(raw: bytes) -> list[dict]:
    """A subreddit's JSON listing: the same item shape, with the score."""
    data = json.loads(raw)
    out = []
    for child in ((data.get("data") or {}).get("children") or [])[:MAX_ITEMS]:
        post = (child or {}).get("data") or {}
        url = str(post.get("url") or "")
        images = [url] if (_IMAGE.search(url) or "i.redd.it" in url) else []
        item = _item(post.get("title"), "https://www.reddit.com" + str(post.get("permalink") or ""), post.get("author"),
                     time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(post["created_utc"])) if isinstance(post.get("created_utc"), (int, float)) else "",
                     html.escape(str(post.get("selftext") or "")), images)
        item["score"] = post.get("score") if isinstance(post.get("score"), int) else None
        item["comments"] = post.get("num_comments") if isinstance(post.get("num_comments"), int) else None
        if post.get("is_gallery") or (not images and not post.get("selftext") and "reddit.com/gallery" in url):
            item["image_only"], item["images"] = True, item["images"] or [url]
        out.append(item)
    return out


def parse_lemmy_json(raw: bytes) -> list[dict]:
    """A Lemmy community's `post/list`: the same item shape, with the score."""
    data = json.loads(raw)
    out = []
    for row in (data.get("posts") or [])[:MAX_ITEMS]:
        post, counts = (row or {}).get("post") or {}, (row or {}).get("counts") or {}
        url = str(post.get("url") or "")
        images = [url] if _IMAGE.search(url) else []
        item = _item(post.get("name"), post.get("ap_id") or url, ((row or {}).get("creator") or {}).get("name"), post.get("published"),
                     html.escape(str(post.get("body") or "")), images)
        item["score"] = counts.get("score") if isinstance(counts.get("score"), int) else None
        out.append(item)
    return out


def _get(url: str, opener, timeout: int = 20, headers: dict | None = None, data: bytes | None = None) -> bytes:
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT,
                                                              "Accept": "application/rss+xml,application/atom+xml,application/json;q=0.9,*/*;q=0.5",
                                                              **(headers or {})})
    with opener(request, timeout=timeout) as response:
        return response.read(MAX_BYTES)


def _reddit_oauth(sub: str, sort: str, credentials: dict, opener) -> list[dict]:
    """A subreddit's listing through Reddit's official API, as the
    business's own app (client credentials: read-only, no user)."""
    basic = b64encode(f"{credentials['client_id']}:{credentials['client_secret']}".encode()).decode()
    raw = _get("https://www.reddit.com/api/v1/access_token", opener, headers={"Authorization": f"Basic {basic}"},
               data=b"grant_type=client_credentials")
    token = json.loads(raw).get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("no access token")
    window = "?t=week&" if sort == "top" else "?"
    return parse_reddit_json(_get(f"https://oauth.reddit.com/r/{sub}/{sort}{window}limit={MAX_ITEMS}&raw_json=1", opener,
                                  headers={"Authorization": f"Bearer {token}"}))


def _github_topics(topics: list[str], opener, sleep, now: datetime) -> tuple[list[dict], list[dict]]:
    """Repositories with these topics pushed in the last 7 days, most
    starred first, each with its README's opening. Returns (items, tried)."""
    since = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    repos, tried = {}, []
    for number, topic in enumerate(topics):
        if number:
            sleep(PAUSE_SECONDS)
        url = f"https://api.github.com/search/repositories?q=topic:{topic}+pushed:%3E%3D{since}&sort=stars&order=desc&per_page=10"
        try:
            found = json.loads(_get(url, opener, headers={"Accept": "application/vnd.github+json"})).get("items") or []
            tried.append({"url": url, "result": "ok" if found else "empty"})
        except urllib.error.HTTPError as error:
            tried.append({"url": url, "result": f"HTTP {error.code}"})
            continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            tried.append({"url": url, "result": "could not connect"})
            continue
        for repo in found:
            if isinstance(repo, dict) and isinstance(repo.get("full_name"), str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo["full_name"]):
                repos.setdefault(repo["full_name"], repo)
    items = []
    for repo in sorted(repos.values(), key=lambda r: -(r.get("stargazers_count") or 0))[:MAX_REPOS]:
        name = repo["full_name"]
        readme = ""
        for file in ("README.md", "readme.md", "README.org", "README"):
            sleep(PAUSE_SECONDS / 4)
            try:
                readme = _get(f"https://raw.githubusercontent.com/{name}/HEAD/{file}", opener).decode("utf-8", "replace")[:MAX_README]
                break
            except (urllib.error.URLError, TimeoutError, OSError):
                continue
        words = f"{repo.get('description') or ''}\n{' '.join(repo.get('topics') or [])}\n{readme}"
        item = _item(name, f"https://github.com/{name}", (repo.get("owner") or {}).get("login"), repo.get("pushed_at"), html.escape(words))
        item["stars"] = repo.get("stargazers_count") if isinstance(repo.get("stargazers_count"), int) else None
        item["readme_read"] = bool(readme)
        item["image_only"] = False
        item["tools"], item["palettes"] = tools_in(words)
        items.append(item)
    return items, tried


def _search(query: str, search_url: str, opener) -> tuple[list[dict], list[dict]]:
    """This week's results of the lab's search engine for `query`."""
    url = f"{search_url.rstrip('/')}/search?" + urllib.parse.urlencode({"q": query, "format": "json", "time_range": "week"})
    shown = f"search: {query}"
    try:
        results = json.loads(_get(url, opener)).get("results") or []
    except urllib.error.HTTPError as error:
        return [], [{"url": shown, "result": f"HTTP {error.code}"}]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return [], [{"url": shown, "result": "could not connect"}]
    items = []
    for result in results[:MAX_ITEMS]:
        link = str((result or {}).get("url") or "")
        if not link.startswith("https://"):
            continue
        item = _item(result.get("title"), link, "", result.get("publishedDate") or "", html.escape(str(result.get("content") or "")))
        item["image_only"] = False
        items.append(item)
    return items, [{"url": shown, "result": "ok" if items else "empty"}]


def fetch_all(urls: list, opener=urllib.request.urlopen, sleep=time.sleep, search_url: str = "", reddit: dict | None = None,
              now: datetime | None = None) -> dict:
    """{feeds: [{source, fetched_from, ok, tried: [{url, result}], items}],
    counts: {tools, palettes}}: each source once, a pause between requests,
    nothing private but the business's own search engine. `reddit`: the
    business's Reddit app ({client_id, client_secret}), used for Reddit
    sources before the public listings; it never goes into the file."""
    out, cache, first = [], {}, True
    now = now or datetime.now(timezone.utc)
    reddit = reddit if isinstance(reddit, dict) and all(isinstance(reddit.get(k), str) and reddit[k] for k in ("client_id", "client_secret")) else None
    for source in list(dict.fromkeys(str(u) for u in urls))[:MAX_FEEDS]:
        entry = {"source": source, "fetched_from": None, "ok": False, "tried": [], "items": []}
        if source.startswith("github-topics:"):
            topics = [t.strip() for t in source.split(":", 1)[1].split(",") if _TOPIC.match(t.strip())][:6]
            if not first:
                sleep(PAUSE_SECONDS)
            first = False
            items, entry["tried"] = _github_topics(topics, opener, sleep, now)
            entry.update(ok=bool(items), items=items, fetched_from="https://api.github.com/search/repositories" if items else None)
            out.append(entry)
            continue
        if source.startswith("search:"):
            query = " ".join(source.split(":", 1)[1].split())[:200]
            if not search_url:
                entry["tried"].append({"url": source, "result": "no search engine (business.yml schedule_local.search_url)"})
            elif query:
                if not first:
                    sleep(PAUSE_SECONDS)
                first = False
                items, entry["tried"] = _search(query, search_url, opener)
                entry.update(ok=bool(items), items=items, fetched_from=source if items else None)
            out.append(entry)
            continue
        match = _REDDIT.match(source)
        if match and reddit:
            sub, sort = match.group(1), match.group(2) or "top"
            if not first:
                sleep(PAUSE_SECONDS)
            first = False
            shown = f"https://oauth.reddit.com/r/{sub}/{sort}"
            try:
                items = _reddit_oauth(sub, sort, reddit, opener)
                entry["tried"].append({"url": shown, "result": "ok" if items else "empty"})
                if items:
                    entry.update(fetched_from=shown, ok=True, items=items)
                    out.append(entry)
                    continue
            except urllib.error.HTTPError as error:
                entry["tried"].append({"url": shown, "result": f"HTTP {error.code}"})
            except (urllib.error.URLError, TimeoutError, OSError):
                entry["tried"].append({"url": shown, "result": "could not connect"})
            except (ValueError, KeyError, TypeError, AttributeError):
                entry["tried"].append({"url": shown, "result": "not a listing"})
        for url in candidates(source):
            if not public(url):
                entry["tried"].append({"url": url, "result": "not a public https address"})
                continue
            if url not in cache:
                if not first:
                    sleep(PAUSE_SECONDS)
                first = False
                try:
                    raw = _get(url, opener)
                    path = url.split("?")[0]
                    parsed = (parse_reddit_json(raw) if path.endswith(".json") else parse_lemmy_json(raw) if path.endswith("/api/v3/post/list")
                              else parse_feed(raw))
                    cache[url] = (parsed, "ok")
                except urllib.error.HTTPError as error:
                    cache[url] = ([], f"HTTP {error.code}")
                except (urllib.error.URLError, TimeoutError, OSError):
                    cache[url] = ([], "could not connect")
                except (ET.ParseError, ValueError, KeyError, TypeError, AttributeError):
                    cache[url] = ([], "not a feed")
            items, result = cache[url]
            entry["tried"].append({"url": url, "result": result if result != "ok" or items else "empty"})
            if result == "ok" and items:
                entry.update(fetched_from=url, ok=True, items=items)
                break
        out.append(entry)
    # What each item names, and the counts over all of them, in code.
    tools: dict = {}
    palettes: dict = {}
    for entry in out:
        for item in entry["items"]:
            if "tools" not in item:
                item["tools"], item["palettes"] = tools_in(f"{item.get('title', '')}\n{item.get('text', '')}", strict=True)
            for name in item["tools"]:
                tools[name] = tools.get(name, 0) + 1
            for name in item["palettes"]:
                palettes[name] = palettes.get(name, 0) + 1
    counts = {"tools": [{"tool": name, "family": family_of(name), "items": n} for name, n in sorted(tools.items(), key=lambda kv: (-kv[1], kv[0]))],
              "palettes": [{"palette": name, "items": n} for name, n in sorted(palettes.items(), key=lambda kv: (-kv[1], kv[0]))]}
    return {"schema": 2, "feeds": out, "counts": counts}
