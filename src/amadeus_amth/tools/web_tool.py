"""Web tools: search through a self-hosted SearXNG, and read pages.

  * web_search   queries SEARXNG_URL's JSON API (the instance needs `json`
                 listed under search.formats in its settings.yml).
  * web_fetch    downloads a page and returns its readable text.

Hardening, because a failed search mid-research wastes a whole tool round:

  * every request retries with backoff on timeouts, dropped connections,
    429s and 5xx responses;
  * Tailscale DNS fallback: if SEARXNG_URL's hostname won't resolve (a
    MagicDNS name, while the resolver flaps or from a container without
    100.100.100.100), the host is looked up with `tailscale ip -4` instead,
    since tailscaled knows its peers' addresses without DNS, and the request
    goes to that IP. Meant for a plain-http tailnet service; an https URL's
    certificate won't match a bare IP.
"""

import functools
import os
import socket
import subprocess
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit

import requests

SEARXNG_URL = (os.getenv("SEARXNG_URL") or "").rstrip("/")

RETRIES = 3
_TIMEOUT = 20
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RESULTS = 10
MAX_PAGE_CHARS = 12_000

# Some sites refuse the default python-requests agent outright.
_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"}


class WebError(Exception):
    """Reported to the model as an ordinary "Error: ..." string."""


def _tool(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except WebError as e:
            return f"Error: {e}"
        except requests.RequestException as e:
            return f"Error: {fn.__name__} failed after {RETRIES} attempts: {e}"

    return wrapper


def _tailscale_ip(host: str) -> str | None:
    """The tailnet IPv4 address of `host`, asked of tailscaled rather than
    DNS. None when it isn't a peer or the CLI isn't there."""
    peer = host.split(".")[0]  # "searx.tailnet.ts.net" -> "searx"
    try:
        found = subprocess.run(["tailscale", "ip", "-4", peer], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = found.stdout.split()
    return lines[0] if found.returncode == 0 and lines else None


def _tailscale_fallback(url: str) -> str:
    """`url` with its hostname swapped for the peer's Tailscale IP when the
    name won't resolve through DNS. Otherwise unchanged: a public site that
    won't resolve is left for the request's own retries to report."""
    parts = urlsplit(url)
    try:
        socket.getaddrinfo(parts.hostname, None)
        return url
    except socket.gaierror:
        ip = _tailscale_ip(parts.hostname)
    if ip is None:
        return url
    print(f"[web] DNS failed for {parts.hostname}; using its Tailscale IP {ip}")
    netloc = ip + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def _get(url: str, params: dict | None = None) -> requests.Response:
    """GET with retries and exponential backoff (1 s, 2 s) on failures worth
    retrying. Anything else, a 404 say, fails at once."""
    for attempt in range(1, RETRIES + 1):
        try:
            response = requests.get(url, params=params, headers=_HEADERS, timeout=_TIMEOUT)
            if response.status_code not in RETRY_STATUS:
                response.raise_for_status()
                return response
            error = requests.HTTPError(f"HTTP {response.status_code}", response=response)
        except (requests.ConnectionError, requests.Timeout) as e:
            error = e
        print(f"[web] attempt {attempt}/{RETRIES} for {url} failed: {error}")
        if attempt < RETRIES:
            time.sleep(2 ** (attempt - 1))
    raise error


@_tool
def web_search(query: str, max_results: int = 6, time_range: str = "") -> str:
    print(f"[web] web_search: {query!r}")
    if not SEARXNG_URL:
        raise WebError("web search isn't set up: add SEARXNG_URL (your SearXNG instance) to .env.")
    params = {"q": query, "format": "json"}
    if time_range:
        params["time_range"] = time_range
    response = _get(_tailscale_fallback(SEARXNG_URL) + "/search", params)
    results = response.json().get("results", [])[: max(1, min(max_results, MAX_RESULTS))]
    if not results:
        return f"No results for {query!r}."
    lines = []
    for n, result in enumerate(results, 1):
        lines.append(f"{n}. {result.get('title', '').strip()}\n   {result.get('url', '')}")
        if result.get("publishedDate"):
            lines.append(f"   published {result['publishedDate'][:10]}")
        if result.get("content"):
            lines.append(f"   {' '.join(result['content'].split())}")
    return "\n".join(lines)


class _TextExtractor(HTMLParser):
    """Visible text of an HTML page, with block elements on their own lines
    and scripts, styles and site chrome left out."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.title = [], ""
        self._skipping = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skipping += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data.strip()
        elif not self._skipping:
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


@_tool
def web_fetch(url: str, max_chars: int = 8000) -> str:
    print(f"[web] web_fetch: {url}")
    if not url.startswith(("http://", "https://")):
        raise WebError("url must start with http:// or https://")
    response = _get(_tailscale_fallback(url))
    kind = response.headers.get("Content-Type", "")
    if "html" in kind:
        extractor = _TextExtractor()
        extractor.feed(response.text)
        title, text = extractor.title, extractor.text()
    elif kind.startswith("text/") or "json" in kind:
        title, text = "", response.text
    else:
        raise WebError(f"{url} is {kind or 'an unknown type'}, not a page with readable text.")

    limit = max(500, min(max_chars, MAX_PAGE_CHARS))
    cut = f"\n[cut at {limit} of {len(text)} characters]" if len(text) > limit else ""
    return f"Title: {title or '(none)'}\nURL: {response.url}\n\n{text[:limit]}{cut}"


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Searches the web and returns the top results: title, URL, date "
                "when known, and a snippet. Snippets aren't sources: open the "
                "ones that matter with web_fetch before relying on them."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search query."},
                    "max_results": {
                        "type": "integer",
                        "description": f"How many results, 1 to {MAX_RESULTS}. Defaults to 6.",
                    },
                    "time_range": {
                        "type": "string",
                        "enum": ["day", "week", "month", "year"],
                        "description": "Only results from this recent period. Omit for any time.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Downloads a web page and returns its readable text, without scripts or site navigation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "The full http(s) URL."},
                    "max_chars": {
                        "type": "integer",
                        "description": f"How much text to return, up to {MAX_PAGE_CHARS}. Defaults to 8000.",
                    },
                },
                "required": ["url"],
            },
        },
    },
]

FUNCTIONS = {"web_search": web_search, "web_fetch": web_fetch}
