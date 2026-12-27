"""Is a link alive? HEAD first, a small GET when a server does not answer HEAD properly.

ok          200-399
restricted  the site is there but does not let a program look (401, 403, 429, a timeout)
unverified  something else went wrong (a 5xx, a TLS problem): neither good nor surely dead
dropped     404, 410, no such host, or a page that now only leads to the site's front page

Links come from public search results, so a check never goes to this Mac or the local network, not even by a redirect.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

OK, RESTRICTED, UNVERIFIED, DROPPED = "ok", "restricted", "unverified", "dropped"
USER_AGENT = "Mozilla/5.0 (compatible; StudyLinkCheck/1.0)"
TIMEOUT_S = 5.0
WORKERS = 12
_LOCAL = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "::/128",
    "fc00::/7", "fe80::/10"))  # fmt: skip


class LocalAddress(Exception):
    pass


def guard(url: str) -> None:
    """Raises for a URL that is not public http(s). (198.18.0.0/15 stays allowed: VPN clients answer DNS with it.)"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        raise LocalAddress(url)
    for info in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(info[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if any(ip in net for net in _LOCAL if net.version == ip.version):
            raise LocalAddress(url)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        guard(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.method = req.get_method()     # urllib turns a redirected HEAD into a GET
        return new


def fetch(method: str, url: str, timeout_s: float) -> tuple[int, str]:
    """(status, final URL). Raises OSError (URLError, a timeout, ...) when there is no HTTP answer."""
    guard(url)
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if method == "GET":
        headers["Range"] = "bytes=0-2047"
    safe = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    req = urllib.request.Request(safe.split("#", 1)[0], method=method, headers=headers)
    try:
        with urllib.request.build_opener(_Redirects()).open(req, timeout=timeout_s) as resp:
            return resp.status, resp.url
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.url or url


def _youtube(url: str) -> str | None:
    """A removed video still answers 200; YouTube's oEmbed address tells the truth. None = not a video link."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "youtu.be" or (host == "youtube.com" and parts.path in ("/watch", "/playlist")):
        return "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": url, "format": "json"})
    return None


def _front_page(asked: str, got: str) -> bool:
    a, b = urllib.parse.urlsplit(asked), urllib.parse.urlsplit(got)
    return a.path.strip("/") != "" and b.path.strip("/") == "" and not b.query


Fetch = Callable[[str, str, float], tuple[int, str]]


def check(url: str, *, get: Fetch = fetch, timeout_s: float = TIMEOUT_S) -> str:
    """One of OK, RESTRICTED, UNVERIFIED, DROPPED. Never raises."""
    asked = _youtube(url)
    verdict = UNVERIFIED
    for method in ("GET",) if asked else ("HEAD", "GET"):
        try:
            code, final = get(method, asked or url, timeout_s)
        except LocalAddress:
            return DROPPED
        except (OSError, http.client.HTTPException, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, socket.gaierror):
                return DROPPED
            verdict = RESTRICTED if isinstance(reason, TimeoutError) else UNVERIFIED
            if verdict == RESTRICTED and method == "GET":
                return verdict
            continue
        if 200 <= code < 400:
            return DROPPED if not asked and _front_page(url, final) else OK
        # A 400 / 404 to HEAD can be the server's dislike of HEAD, so GET has the last word.
        if asked and code == 400:
            return DROPPED
        verdict = DROPPED if code in (404, 410) else RESTRICTED if code in (401, 403, 429) else UNVERIFIED
    return verdict


def check_all(urls: Iterable[str], one: Callable[[str], str] = check) -> dict[str, str]:
    todo = list(dict.fromkeys(urls))
    if not todo:
        return {}
    with ThreadPoolExecutor(min(WORKERS, len(todo)), thread_name_prefix="link-check") as pool:
        return dict(zip(todo, pool.map(one, todo), strict=True))


def get_json(url: str, timeout_s: float = TIMEOUT_S) -> Any:
    """A public JSON API (Open Library, Wikipedia, OpenAlex)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - fixed https hosts only
        return json.loads(resp.read(2_000_000).decode("utf-8", "replace"))
