"""Windows hosts file blocker with fenced block and original-hosts backup."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

DEFAULT_HOSTS_PATH = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
BEGIN_MARKER = "# >>> AMADEUS-LOCK-BEGIN >>>"
END_MARKER = "# <<< AMADEUS-LOCK-END <<<"

_FENCE_RE = re.compile(
    rf"(?ms)^[ \t]*{re.escape(BEGIN_MARKER)}.*?{re.escape(END_MARKER)}\r?\n?".encode("ascii")
)


def flush_dns() -> bool:
    try:
        kwargs: dict[str, object] = {"capture_output": True, "timeout": 10.0, "check": False}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(["ipconfig", "/flushdns"], **kwargs)  # type: ignore[arg-type]
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _strip_fence(raw: bytes) -> bytes:
    """Remove our section only. The rest stays byte for byte: hosts may be in any ANSI code page (e.g. GBK)."""
    return _FENCE_RE.sub(b"", raw)


def render_fence(domains: list[str]) -> str:
    lines = [BEGIN_MARKER, "# Managed by Amadeus WinLock. Do not edit manually while locked."]
    seen: set[str] = set()
    for d in domains:
        host = d.strip().lower()
        if not host or host in seen:
            continue
        seen.add(host)
        lines.append(f"0.0.0.0 {host}")
        lines.append(f":: {host}")
        if not host.startswith("www.") and host.count(".") >= 1:
            lines.append(f"0.0.0.0 www.{host}")
            lines.append(f":: www.{host}")
    lines.append(END_MARKER)
    return "\n".join(lines) + "\n"


class HostsBlocker:
    """Applies and removes the Amadeus fenced section in `hosts`."""

    def __init__(
        self,
        hosts_path: Path | None = None,
        backup_path: Path | None = None,
        *,
        do_flush_dns: bool = True,
    ) -> None:
        self.hosts_path = Path(hosts_path) if hosts_path else DEFAULT_HOSTS_PATH
        self.backup_path = Path(backup_path) if backup_path else None
        self.do_flush_dns = do_flush_dns

    def ensure_backup(self) -> None:
        if self.backup_path is None or self.backup_path.exists():
            return
        if self.hosts_path.is_file():
            self.backup_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.hosts_path, self.backup_path)

    def block(self, domains: list[str]) -> int:
        self.ensure_backup()
        existing = self.hosts_path.read_bytes() if self.hosts_path.is_file() else b""
        base = _strip_fence(existing)
        eol = b"\r\n" if os.name == "nt" else b"\n"
        if base and not base.endswith(b"\n"):
            base += eol
        fence = render_fence(domains).encode("utf-8").replace(b"\n", eol)
        _atomic_write(self.hosts_path, base + fence)
        if self.do_flush_dns:
            flush_dns()
        return len(domains)

    def unblock(self) -> bool:
        if not self.hosts_path.is_file():
            return False
        existing = self.hosts_path.read_bytes()
        cleaned = _strip_fence(existing)
        if cleaned == existing:
            return False
        _atomic_write(self.hosts_path, cleaned)
        if self.do_flush_dns:
            flush_dns()
        return True
