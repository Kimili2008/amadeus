"""An API key that the process which started the core did not pass on.

An app opened from the Dock or Finder has no shell environment, so a key that the user keeps in `~/.zshrc` reaches the core
only when the launcher exports that very key. A provider that finds its key missing asks here, once for each name. The
value goes into the environment of this process only; it is never logged or returned.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

ZSHRC = Path.home() / ".zshrc"      # tests point this at a missing file
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_lock = threading.Lock()
_asked: set[str] = set()


def ensure_key(name: str, log: Callable[[str], Any] = print) -> bool:
    """Is `name` in the environment of this process, if need be after a look at what `~/.zshrc` exports?"""
    if (os.environ.get(name) or "").strip():
        return True
    if not _NAME.match(name):
        return False
    with _lock:
        if name in _asked or not ZSHRC.exists():
            return bool((os.environ.get(name) or "").strip())
        _asked.add(name)
        try:
            out = subprocess.run(["/bin/zsh", "-c", f'source "$1" >/dev/null 2>&1; printf %s "${name}"', "zsh", str(ZSHRC)],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False).stdout.strip()  # fmt: skip
        except Exception:  # noqa: BLE001 - no such shell, a slow one: the key stays missing
            return False
        if not out:
            return False
        os.environ[name] = out
    log(f"keys: {name} loaded from ~/.zshrc")
    return True
