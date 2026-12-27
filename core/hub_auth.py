"""Client authorization of the hub (core/hub.py): a random secret for each start of the core.

Loopback and Origin checks do not tell one local process from another: any of them could read a pending confirm id
from /events and answer it. So every route needs the session secret, except a short list. A client sends it as

- the header `X-Anagno-Token: <secret>` (the Swift shell, the CLI, scripts of the user), or
- the HttpOnly, SameSite=Strict cookie `anagno_hub_<port>`, set with the pages of /ui (the web UI: fetch, EventSource
  and <img> send it by themselves, and no script can read it).

The secret is in `hub.token_file` (default `<state_dir>/hub-token`), mode 0600, rewritten at each start.

`hub.client_auth`:
- `strict`  only /health, the static files of /ui and OPTIONS are open. /ui gives the cookie only to a request that has
            the header already, so the shell loads the page with it.
- `compat`  for a shell that does not know the secret yet. /ui gives the cookie to every loopback client, the few
            calls that shell makes stay open (COMPAT_*), and an unauthorized /events stream carries no confirm ids.
            This stops blind requests, not a determined local process: that one can fetch /ui and read the cookie.
"""

from __future__ import annotations

import hmac
import os
import secrets
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any

HEADER = "X-Anagno-Token"
COOKIE = "anagno_hub_"
MODES = ("strict", "compat")
REFUSED = {"error": "client not authorized", "code": "auth_required"}

# What the shell of today calls without a secret. Nothing here answers a confirm card, starts a task or installs anything.
COMPAT_GET = frozenset({"events", "state", "study/status", "lock/status", "settings/screen"})
COMPAT_POST = frozenset({"overlay/clear", "hud/toggle", "voice/mic", "voice/idle", "settings/language", "settings/screen",
                         "lock/presence", "lock/started", "lock/failed", "lock/declined", "lock/ended", "lock/call",
                         "lock/sleep_rule", "lock/sleep", "turn"})  # fmt: skip
# The events an unauthorized client gets in compat mode: none has a confirm id or the user's words.
COMPAT_EVENTS = frozenset({"state", "action", "screen.state", "voice.audio"})
_CONFIRM_RANK = {"off": 0, "risky": 1, "every": 2}


class HubAuth:
    def __init__(self, token: str | None = None, *, mode: str = "strict") -> None:
        if mode not in MODES:
            raise ValueError("hub.client_auth must be strict or compat")
        self.token = token or secrets.token_urlsafe(32)
        self.mode = mode

    # --- the secret ---------------------------------------------------------------------------------

    def write(self, path: str | Path) -> Path:
        """Save the secret for the user's own clients. The file is 0600 from its first byte."""
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(self.token)
        os.replace(tmp, p)
        return p

    def matches(self, value: str | None) -> bool:
        return isinstance(value, str) and hmac.compare_digest(value.encode("utf-8", "replace"), self.token.encode("ascii"))

    def authorized(self, headers: Any, port: int) -> bool:
        return self.matches(headers.get(HEADER)) or self.matches(self._cookie(headers.get("Cookie"), port))

    @staticmethod
    def _cookie(raw: str | None, port: int) -> str | None:
        if not raw:
            return None
        try:
            jar: SimpleCookie = SimpleCookie(raw)
        except CookieError:
            return None
        morsel = jar.get(f"{COOKIE}{port}")
        return morsel.value if morsel is not None else None

    def set_cookie(self, port: int) -> str:
        """Cookies do not keep ports apart, so the name does."""
        return f"{COOKIE}{port}={self.token}; Path=/; HttpOnly; SameSite=Strict"

    def gives_cookie(self, authorized: bool) -> bool:
        return authorized or self.mode == "compat"

    # --- without the secret -------------------------------------------------------------------------

    @staticmethod
    def host_ok(host: str | None, port: int) -> bool:
        """A page of another site whose name was pointed at 127.0.0.1 sends that name here (DNS rebinding)."""
        return host is None or host.lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def open_to_all(self, method: str, route: str, body: dict[str, Any], confirm_policy: Callable[[], Any]) -> bool:
        """May a client without the secret call this? `confirm_policy()` is the screen confirm policy in force."""
        if self.mode != "compat":
            return False
        if method == "GET":
            return route in COMPAT_GET
        if method != "POST":
            return False
        if route == "turn":                        # a call or idle opening only: words could answer a confirm card
            return body.get("proactive") is True and "text" not in body
        if route == "settings/screen" and "confirm" in body:    # never fewer questions than now
            new, now = _CONFIRM_RANK.get(str(body["confirm"])), _CONFIRM_RANK.get(str(confirm_policy()))
            return new is not None and now is not None and new >= now
        return route in COMPAT_POST


def read_token(path: str | Path) -> str | None:
    """The secret of the running core, for a client of the same user. None = no file."""
    try:
        return Path(path).expanduser().read_text(encoding="ascii").strip() or None
    except (OSError, UnicodeDecodeError):
        return None
