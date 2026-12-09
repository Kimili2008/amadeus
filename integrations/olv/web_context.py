"""AMA-22 M1: web search results for the OLV conversation LLM, per turn.

Mirrors agenda_context.py: no tool calling and no second LLM call. If the user's own words in
this turn look like a search-type question (weather, news, prices, "who is", "look up",
...; English, Chinese, some Japanese), the bridge asks the core hub (GET /search?q=, which
queries DuckDuckGo with its own cache) and appends the returned block to the system prompt
of the same completion. The block is delimited and labelled as untrusted data (built in
core/search.py). Total wait <= TIMEOUT_S; on any problem nothing is appended.

The fetch runs in a worker thread (asyncio.to_thread in llm_actions), never on OLV's loop.
Standard library only (also imported by the Amadeus test suite). CJK words are written as
code points (the repository is ASCII only).
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

log: Any = logging.getLogger("amadeus.web")

HUB_URL = "http://127.0.0.1:12394"
TIMEOUT_S = 3.0
MAX_TEXT = 300  # longer input (pasted text) never triggers a search
MAX_CHARS = 3000
EXPECTED_HEADER = "## Web search results"


def _k(*codes: str) -> tuple[str, ...]:
    return tuple("".join(chr(int(c, 16)) for c in word.split()) for word in codes)


EN_SEARCH = re.compile(
    r"\b(weather|forecast|temperature outside|rain(ing)? (today|tomorrow)|news|headlines?"
    r"|who (is|was|are|wrote|invented|founded|won|directed)|who's|author of|written by"
    r"|what('s| is) the latest|latest|current events"
    r"|search( for| the web| online)?|look (it |this |that )?up|google"
    r"|price( of)?|how much (is|does|are)|cost of|stock price|exchange rate"
    r"|release date|what happened)\b"
)
EN_NOT_SEARCH = re.compile(r"\b(don'?t|do not|no need to) (search|look)")
CJK_SEARCH = _k(
    "5929 6c14", "6c14 6e29", "4e0b 96e8",  # weather, temperature, rain
    "65b0 95fb", "6700 65b0",  # news, latest
    "641c 7d22", "641c 4e00 4e0b", "67e5 4e00 4e0b", "67e5 67e5", "4e0a 7f51 67e5",  # search, look up x3, look up online
    "4ef7 683c", "591a 5c11 94b1", "6c47 7387", "80a1 4ef7", "6bd4 5206",  # price, how much, rate, stock price, score
    "8c01 662f", "662f 8c01", "4f5c 8005",  # who is x2, author
    "5929 6c17", "30cb 30e5 30fc 30b9", "691c 7d22",  # weather (JA), news (JA), search (JA)
)


def is_search_query(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    t = " ".join(text.lower().split())
    if not t or len(t) > MAX_TEXT:
        return False
    if EN_NOT_SEARCH.search(t):
        return False
    return bool(EN_SEARCH.search(t)) or any(k in t for k in CJK_SEARCH)


def http_get_json(url: str, timeout_s: float) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    with opener.open(url, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def search_block(
    query: str, *, fetch: Callable[[str, float], dict[str, Any]] = http_get_json,
    hub_url: str = HUB_URL, timeout_s: float = TIMEOUT_S,
) -> str:  # fmt: skip
    """The core's delimited results block for `query`, or "" (never raises)."""
    try:
        url = f"{hub_url}/search?{urllib.parse.urlencode({'q': query[:MAX_TEXT]})}"
        text = fetch(url, timeout_s).get("text")
    except Exception as exc:  # noqa: BLE001 - never disturb the conversation
        log.info(f"Amadeus web search unavailable ({type(exc).__name__}); answering without it")
        return ""
    if not isinstance(text, str) or not text.startswith(EXPECTED_HEADER):
        return ""
    return text[:MAX_CHARS]


def append_block(system: Any, block: str) -> Any:
    """System prompt + block; unchanged if there is no block or `system` is not text."""
    if not block or (system is not None and not isinstance(system, str)):
        return system
    return f"{system or ''}\n\n{block}".lstrip()
