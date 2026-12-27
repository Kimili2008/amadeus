"""Plugin packages: the catalog, a download, a local .zip, and the user plugins folder.

A package is a .zip with `plugin.yaml` at its root (or in one top folder). Nothing in it is ever run: every entry is
checked before it is written, the result is validated like any plugin (core/plugins/loader.py), and only then does it
take its place, `<plugins_dir>/<id>/`, by a rename. On any error the version installed before stays.

Downloads are HTTPS on port 443 from a public address only. The name is resolved once, every address of it must be
public, and the connection goes to the address that was checked; each redirect starts from the beginning.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import json
import re
import shutil
import socket
import ssl
import stat
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

from core.plugins.loader import IGNORED_NAMES, MAX_TOTAL_BYTES, PluginError, PluginPersona, allowed_file, validate_plugin_dir

MAX_FILES = 500
MAX_REDIRECTS = 3
MAX_CATALOG_BYTES = 1024 * 1024
MAX_CATALOG = 500
CHUNK = 64 * 1024
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CATALOG_KEYS = {"id": 100, "name": 80, "version": 20, "description": 500, "homepage": 300, "content_rating": 10}


class PackageError(Exception):
    """`code` is stable for the UI; the text says why, in words."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.status = code, status


# --- download ----------------------------------------------------------------------------------------

def public_address(ip: str) -> bool:
    """A public unicast address. An IPv6 address that carries an IPv4 one (mapped, NAT64, 6to4, Teredo) is refused: it can
    lead to a private address."""
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address):
        nat64 = a in ipaddress.ip_network("64:ff9b::/96") or a in ipaddress.ip_network("64:ff9b:1::/48")
        if a.ipv4_mapped is not None or a.sixtofour is not None or a.teredo is not None or nat64 or a.is_site_local:
            return False
    return a.is_global and not (a.is_multicast or a.is_reserved or a.is_unspecified or a.is_loopback or a.is_link_local)


def _resolve(host: str) -> list[str]:
    return list(dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))


def checked_target(url: str, resolve: Callable[[str], list[str]] = _resolve) -> tuple[str, str, str]:
    """(host, address to connect to, path and query) of a URL that may be fetched. Raises PackageError."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise PackageError("bad_url", "not a valid address", 400) from None
    host = (parts.hostname or "").rstrip(".")
    if parts.scheme != "https" or not host or parts.username is not None or parts.password is not None or port not in (None, 443):
        raise PackageError("bad_url", "only https addresses on the usual port, without a user name", 400)
    if any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise PackageError("bad_url", "the address has characters that are not allowed", 400)
    try:
        addresses = resolve(host)
    except (OSError, UnicodeError):
        raise PackageError("offline", "the server was not found (offline?)", 502) from None
    if not addresses or not all(public_address(a) for a in addresses):
        raise PackageError("unsafe_address", "the address does not lead to a public server", 400)
    return host, addresses[0], (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


class _PinnedHTTPS(http.client.HTTPSConnection):
    """TLS for `host`, on a connection to the address that was checked (a second lookup could give another one)."""

    def __init__(self, host: str, address: str, timeout: float) -> None:
        self._context_ = ssl.create_default_context()
        super().__init__(host, 443, timeout=timeout, context=self._context_)
        self._address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), self.timeout)
        try:
            self.sock = self._context_.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def fetch(url: str, *, max_bytes: int, timeout_s: float, resolve: Callable[[str], list[str]] = _resolve,
          connect: Callable[[str, str, float], Any] = _PinnedHTTPS) -> bytes:  # fmt: skip
    """The body of an HTTPS address. `timeout_s` is for all of it, redirects included."""
    end = time.monotonic() + timeout_s
    for _ in range(MAX_REDIRECTS + 1):
        host, address, target = checked_target(url, resolve)
        conn = connect(host, address, max(0.1, min(15.0, end - time.monotonic())))
        try:
            conn.request("GET", target, headers={"User-Agent": "plugin-installer", "Accept": "*/*", "Accept-Encoding": "identity"})
            res = conn.getresponse()
            if res.status in (301, 302, 303, 307, 308):
                url = urljoin(url, res.getheader("Location") or "")
                continue
            if res.status != 200:
                raise PackageError("http_error", f"the server answered {res.status}", 502)
            length = res.getheader("Content-Length")
            if length is not None and length.isdigit() and int(length) > max_bytes:
                raise PackageError("too_large", f"larger than {max_bytes // (1024 * 1024)} MB", 413)
            out = bytearray()
            while chunk := res.read(CHUNK):
                out += chunk
                if len(out) > max_bytes:
                    raise PackageError("too_large", f"larger than {max_bytes // (1024 * 1024)} MB", 413)
                if time.monotonic() > end:
                    raise PackageError("timeout", "the download took too long", 504)
            if length is not None and length.isdigit() and len(out) != int(length):
                raise PackageError("offline", "the download was cut short", 502)
            return bytes(out)
        except TimeoutError:
            raise PackageError("timeout", "the download took too long", 504) from None
        except (OSError, http.client.HTTPException) as exc:
            raise PackageError("offline", f"the download failed ({type(exc).__name__})", 502) from None
        finally:
            conn.close()
    raise PackageError("bad_url", "too many redirects", 400)


# --- catalog -----------------------------------------------------------------------------------------

def parse_catalog(raw: bytes) -> list[dict[str, Any]]:
    """{"format": 1, "plugins": [{"id", "name", "version", "url", "sha256", ...}]} -> the entries that can be installed.
    An entry that is private, incomplete or without a hash is left out."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PackageError("bad_catalog", "the catalog is not JSON", 502) from None
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("plugins"), list):
        raise PackageError("bad_catalog", "the catalog has an unknown format", 502)
    out: dict[str, dict[str, Any]] = {}
    for e in data["plugins"][:MAX_CATALOG]:
        if not isinstance(e, dict) or e.get("distribution") == "private":
            continue
        sha, url = str(e.get("sha256") or "").lower(), e.get("url")
        entry = {k: e[k][:n] for k, n in _CATALOG_KEYS.items() if isinstance(e.get(k), str)}
        if {"id", "name", "version"} <= set(entry) and _SHA.match(sha) and isinstance(url, str) and url.startswith("https://"):
            size = e.get("size")
            out.setdefault(entry["id"], {**entry, "url": url, "sha256": sha, "size": size if isinstance(size, int) else None})
    return list(out.values())


# --- unpack ------------------------------------------------------------------------------------------

def _entries(z: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, PurePosixPath]]:
    """The files of the zip with their place in the package. Raises PackageError for anything that is not plain data."""
    files: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
    total = 0
    for info in z.infolist():
        name = info.orig_filename       # as stored: ZipInfo.filename is already cut at a NUL
        path = PurePosixPath(name)
        if ("\\" in name or "\0" in name or name.startswith("/") or path.is_absolute() or ".." in path.parts or ":" in name
                or any(ord(c) < 32 for c in name) or len(name) > 240):  # fmt: skip
            raise PackageError("unsafe_zip", "the package has a path that leads out of its folder")
        mode = info.external_attr >> 16
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise PackageError("unsafe_zip", f"links and special files are not allowed ({name})")
        if info.flag_bits & 0x1:
            raise PackageError("unsafe_zip", "the package is encrypted")
        if info.is_dir() or path.parts[:1] == ("__MACOSX",) or path.name in IGNORED_NAMES:
            continue
        total += info.file_size
        if total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
            raise PackageError("too_large", "the unpacked package is too large", 413)
        files.append((info, path))
    if PurePosixPath("plugin.yaml") not in {p for _, p in files}:
        tops = {p.parts[0] for _, p in files}
        if len(tops) != 1 or PurePosixPath(*tops, "plugin.yaml") not in {p for _, p in files}:
            raise PackageError("invalid_plugin", "plugin.yaml is missing")
        files = [(i, PurePosixPath(*p.parts[1:])) for i, p in files]
    if len({str(p).casefold() for _, p in files}) != len(files):       # the disk of a Mac does not tell a.md from A.md
        raise PackageError("unsafe_zip", "the package has the same file twice")
    if bad := next((p for _, p in files if not allowed_file(p)), None):
        raise PackageError("file_type", f"file type not allowed: {bad}")
    return files


def unpack(data: bytes, dest: Path) -> None:
    """The package into the new, empty folder `dest`. Sizes are counted while reading: a zip can lie about them."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            left = MAX_TOTAL_BYTES
            for info, rel in _entries(z):
                target = dest.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, target.open("xb") as out:
                    while chunk := src.read(CHUNK):
                        left -= len(chunk)
                        if left < 0:
                            raise PackageError("too_large", "the unpacked package is too large", 413)
                        out.write(chunk)
                target.chmod(0o644)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, EOFError, RuntimeError, OSError, ValueError) as exc:
        raise PackageError("bad_zip", f"not a usable .zip ({type(exc).__name__})") from None


# --- the plugins folder --------------------------------------------------------------------------------

class PluginInstaller:
    def __init__(self, plugins_dir: str | Path, *, max_zip_bytes: int = 100 * 1024 * 1024) -> None:
        self.dir = Path(plugins_dir).expanduser()
        self.max_zip_bytes = max_zip_bytes
        self._lock = threading.Lock()

    def install(self, data: bytes, *, sha256: str | None = None, expected_id: str | None = None,
                public: bool = False) -> PluginPersona:  # fmt: skip
        """Check, unpack, validate, put in place. `public` = it came from the catalog: a private package is refused."""
        if len(data) > self.max_zip_bytes:
            raise PackageError("too_large", f"larger than {self.max_zip_bytes // (1024 * 1024)} MB", 413)
        if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256.lower():
            raise PackageError("hash_mismatch", "the file is not the expected one (SHA-256 differs)")
        with self._lock:
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                # in the same folder, so the last step is a rename; the dot keeps it out of the plugin list
                staging = Path(tempfile.mkdtemp(prefix=".install-", dir=self.dir))
            except OSError as exc:
                raise PackageError("disk_error", f"the plugins folder cannot be written ({type(exc).__name__})", 500) from None
            try:
                new = staging / "new"
                new.mkdir()
                unpack(data, new)
                try:
                    p = validate_plugin_dir(new)
                except PluginError as exc:
                    raise PackageError("invalid_plugin", str(exc)) from None
                if expected_id is not None and p.id != expected_id:
                    raise PackageError("invalid_plugin", f"the package is {p.id}, not {expected_id}")
                if public and p.distribution == "private" and p.format != 1:
                    raise PackageError("private_plugin", "this package is marked private; a catalog may not offer it")
                self._swap(new, self.dir / p.id, staging / "old")
                return p
            except OSError as exc:
                raise PackageError("disk_error", f"not installed ({type(exc).__name__})", 500) from None
            finally:
                shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _swap(new: Path, target: Path, old: Path) -> None:
        if target.is_symlink():
            raise PackageError("disk_error", "the plugin folder is a link", 409)
        had = target.exists()
        if had:
            target.rename(old)
        try:
            new.rename(target)
        except OSError:
            if had:
                old.rename(target)
            raise

    def uninstall(self, plugin_id: str) -> bool:
        """Only from the user plugins folder. False = it is not there."""
        target = self.dir / plugin_id
        with self._lock:
            if target.is_symlink() or not target.is_dir() or target.resolve().parent != self.dir.resolve():
                return False
            try:
                trash = Path(tempfile.mkdtemp(prefix=".remove-", dir=self.dir))
                target.rename(trash / "old")
            except OSError as exc:
                raise PackageError("disk_error", f"not removed ({type(exc).__name__})", 500) from None
            shutil.rmtree(trash, ignore_errors=True)
            return True
