"""An interface that a plugin brings (`shell` in plugin.yaml of format 2): which one is in use, its parts, its files.

    <state_dir>/ui_shell.json    {"shell": "<plugin id>" | null, "before": "<plugin id>" | null, "parts": {"<plugin id>": {"boot": false, ...}}}
    <state_dir>/plugin_data/<plugin id>/    what the user gave that interface: values.json, and pictures and sounds

    GET  /plugins/shell                    the interface in use, those that are installed, and the switches of its parts
    POST /plugins/shell                    {"id": "<plugin id>" | null}     null = the built-in interface
    POST /plugins/shell/parts              {"boot"?: bool, ...}             of the interface in use
    POST /plugins/shell/data               {"key", "value"} a small JSON value, or {"key", "file": base64 | null} a picture or a sound
    GET  /api/plugins/<id>/assets/<path>   a file of the package     } only while <id> is the plugin whose
    GET  /api/plugins/<id>/data/<key>      a file the user gave it   } interface is in use

The interface is page code of the package and runs with the rights of the page. So it needs all of: a private package (no
catalog offers one), the plugin enabled, and the user's own choice here. Disabling the plugin ends it and forgets the choice.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import shutil
import threading
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote

from core.plugins.loader import PluginManager, PluginPersona
from core.plugins.manifest2 import AUDIO, IMAGE, MEDIA, media_ok

Reply = tuple[int, dict[str, Any]]
PARTS = ("boot", "avatar", "phone", "theme", "persona", "voice", "calls")
CAPS = {"voice": ("fish_tts",), "calls": ("calls", "idle_opener")}     # these two also need the user's grant (state.py)
TYPES = {**MEDIA, ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".woff2": "font/woff2", ".moc3": "application/octet-stream"}  # fmt: skip
MAX_FILE = 16 * 1024 * 1024
MAX_VALUE = 16 * 1024
MAX_KEYS = 32
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_SMALL = frozenset({"of", "the", "and", "a"})


def _bad(message: str, code: str = "bad_request", status: int = 400) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _title(stem: str) -> str:
    words = re.sub(r"^\d+[ _-]+", "", stem).replace("-", " ").replace("_", " ").split()
    return " ".join(w if i and w in _SMALL else w[:1].upper() + w[1:] for i, w in enumerate(words))


class UiShell:
    def __init__(self, manager: PluginManager, state_dir: str | Path, *, publish: Callable[[str, dict[str, Any]], Any] | None = None) -> None:
        self.manager, self.publish = manager, publish or (lambda event, data: None)
        self.path = Path(state_dir) / "ui_shell.json"
        self.data_dir = Path(state_dir) / "plugin_data"
        self._lock = threading.RLock()
        self.chosen: str | None = None
        self.before: str | None = None          # the plugin that was enabled before this interface enabled its own
        self._parts: dict[str, dict[str, bool]] = {}
        self._load()
        manager.part_on = self.part_on

    # --- the choice ---------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        self.chosen, self.before = (raw[k] if isinstance(raw.get(k), str) else None for k in ("shell", "before"))
        parts = raw.get("parts") if isinstance(raw.get("parts"), dict) else {}
        self._parts = {str(k): {n: v[n] for n in PARTS if isinstance(v.get(n), bool)} for k, v in parts.items() if isinstance(v, dict)}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"shell": self.chosen, "before": self.before, "parts": self._parts}, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def active(self) -> PluginPersona | None:
        """The plugin that draws the interface now."""
        p = self.manager.active
        return p if self.chosen is not None and p.id == self.chosen and p.shell else None

    def part_on(self, plugin_id: str, part: str) -> bool:
        """The switches count only while the interface they belong to is in use."""
        p = self.active()
        return p is None or p.id != plugin_id or self._parts.get(plugin_id, {}).get(part, True)

    def _has(self, p: PluginPersona) -> list[str]:
        have = {"boot": "boot" in p.shell, "avatar": "live2d" in p.shell, "phone": "phone" in p.shell, "theme": "theme" in p.shell,
                "persona": True, **{k: any(c in p.capabilities() for c in caps) for k, caps in CAPS.items()}}  # fmt: skip
        return [k for k in PARTS if have[k]]

    def _is_on(self, p: PluginPersona, part: str) -> bool:
        caps = [c for c in CAPS.get(part, ()) if c in p.capabilities()]
        return self.part_on(p.id, part) and all(self.manager.allowed(c) for c in caps)

    # --- routes -------------------------------------------------------------------------------------

    def get(self) -> dict[str, Any]:
        m = self.manager
        m.apply_pending()
        have = [{"id": d["id"], "name": d["name"]} for d in m.list_plugins() if d.get("valid") and d.get("shell")]
        p = self.active()
        return {"ok": True, "shells": have, "chosen": self.chosen, "pending": self.chosen is not None and p is None,
                "switching": m.pending_id is not None,      # the page asks again until it is done
                "active": self._info(p) if p else None,
                "parts": {k: self._is_on(p, k) for k in self._has(p)} if p else {}}  # fmt: skip

    def _info(self, p: PluginPersona) -> dict[str, Any]:
        s, base = p.shell, f"/api/plugins/{p.id}/assets/"

        def url(rel: str | None) -> str | None:
            return base + quote(rel) if rel else None

        def files(rel: str, kinds: Any) -> list[dict[str, str]]:
            found = sorted(f for f in (p.directory / rel).iterdir() if f.suffix.lower() in kinds) if p.directory else []
            return [{"key": f.stem, "name": _title(f.stem), "url": url(f"{rel}/{f.name}") or ""} for f in found]

        live, phone = s.get("live2d"), s.get("phone")
        return {"id": p.id, "name": p.name, "version": p.version, "base": base, "data": f"/api/plugins/{p.id}/data/",
                "script": url(s["script"]), "style": url(s["style"]), "html": url(s.get("html")), "boot": url(s.get("boot")),
                "live2d": {k: url(v) for k, v in live.items()} if live else None,
                "phone": {"wallpapers": files(phone["wallpapers"], IMAGE), "ringtones": files(phone["ringtones"], AUDIO)} if phone else None,
                "theme": {f"--{k}": v for k, v in s.get("theme", {}).items()}, "values": self._values(p.id),
                "files": self._own_files(p.id)}  # fmt: skip

    def choose(self, body: dict[str, Any]) -> Reply:
        """The interface and its plugin go together: choosing it enables the plugin, leaving it brings back what was enabled."""
        pid, m = body.get("id"), self.manager
        if set(body) != {"id"} or not (pid is None or isinstance(pid, str)):
            return _bad("id must be a plugin id, or null")
        if pid is not None and pid not in [d["id"] for d in m.list_plugins() if d.get("valid") and d.get("shell")]:
            return _bad("no installed plugin with this id brings an interface", "no_shell", 404)
        with self._lock:
            old = (self.chosen, self.before)
            if pid is None:
                back, leave = self.before, self.chosen is not None and self.chosen in (m.active.id, m.pending_id) and self.before is not None
                self.chosen = self.before = None
            else:
                now = m.pending_id or m.active.id      # a switch that waits for an idle moment counts as made
                back, leave = pid, now != pid
                if leave and self.chosen != pid:
                    self.before = now
                self.chosen = pid
            try:
                self._save()
            except OSError as exc:
                self.chosen, self.before = old
                return _bad(f"not saved ({type(exc).__name__})", "disk_error", 500)
        if leave:
            out = m.request_switch(back)
            if not out.get("ok"):       # what was enabled before is gone
                m.request_switch(None)
        self.changed()
        return 200, self.get()

    def leave(self, plugin_id: str | None = None) -> None:
        """The plugin is being disabled, or another one enabled: the built-in interface is back at once."""
        with self._lock:
            if self.chosen is None or self.chosen == plugin_id:
                return
            self.chosen = self.before = None
            self._save()
        self.changed()

    def parts(self, body: dict[str, Any]) -> Reply:
        p = self.active()
        if p is None:
            return _bad("no plugin interface is in use", "no_shell", 409)
        if not body or set(body) - set(self._has(p)) or not all(isinstance(v, bool) for v in body.values()):
            return _bad("one or more of " + ", ".join(self._has(p)) + ", each true or false")
        with self._lock:
            old = dict(self._parts.get(p.id, {}))
            self._parts[p.id] = {**old, **body}
            try:
                self._save()
                for part, on in body.items():
                    caps = [c for c in CAPS.get(part, ()) if c in p.capabilities()]
                    if on and caps:     # on means on: granted to this plugin and switched on in the core as well
                        store = self.manager.store
                        store.set_grants(p.id, [*store.grants(p.id), *caps])
                        store.set_modules(dict.fromkeys(caps, True))
            except OSError as exc:
                self._parts[p.id] = old
                return _bad(f"not saved ({type(exc).__name__})", "disk_error", 500)
        if "persona" in body and self.manager.on_change is not None:
            self.manager.on_change(self.manager.active)     # the languages and the subtitle marker of the page
        self.changed()
        return 200, self.get()

    def follow(self, modules: dict[str, bool]) -> None:
        """A capability was switched on on the Plugins page: its switch here goes on with it."""
        p = self.active()
        on = [part for part, caps in CAPS.items() if any(modules.get(c) for c in caps)]
        if p is not None and any(not self.part_on(p.id, x) for x in on):
            with self._lock:
                self._parts[p.id].update(dict.fromkeys(on, True))
                self._save()
            self.changed()

    def changed(self) -> None:
        self.publish("ui_shell", {"active": self.chosen})

    # --- what the user gave the interface ---------------------------------------------------------------

    def _values(self, plugin_id: str) -> dict[str, Any]:
        try:
            raw = json.loads((self.data_dir / plugin_id / "values.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _own_files(self, plugin_id: str) -> dict[str, str]:
        """key -> address. The time in it is for the page only: a new file under the same key is a new address."""
        folder = self.data_dir / plugin_id
        found = [f for f in folder.iterdir() if f.suffix in MEDIA] if folder.is_dir() else []
        return {f.stem: f"/api/plugins/{plugin_id}/data/{f.stem}?{int(f.stat().st_mtime * 1000)}" for f in sorted(found)}

    def _own_file(self, plugin_id: str, key: str) -> Path | None:
        return next((f for s in MEDIA if (f := self.data_dir / plugin_id / f"{key}{s}").is_file() and not f.is_symlink()), None)

    def data(self, body: dict[str, Any]) -> Reply:
        p, key = self.active(), body.get("key")
        if p is None:
            return _bad("no plugin interface is in use", "no_shell", 409)
        if not (isinstance(key, str) and _KEY.match(key)) or set(body) not in ({"key", "value"}, {"key", "file"}):
            return _bad("a key, and a value or a file")
        folder = self.data_dir / p.id
        with self._lock:
            if "value" in body:
                values = {**self._values(p.id), key: body["value"]}
                if len(json.dumps(body["value"])) > MAX_VALUE or len(values) > MAX_KEYS:
                    return _bad("too much for one value", "too_large", 413)
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    tmp = folder / "values.tmp"
                    tmp.write_text(json.dumps(values, indent=1), encoding="utf-8")
                    tmp.replace(folder / "values.json")
                except OSError as exc:
                    return _bad(f"not saved ({type(exc).__name__})", "disk_error", 500)
                return 200, {"ok": True}
            return self._keep_file(p.id, folder, key, body["file"])

    def _keep_file(self, plugin_id: str, folder: Path, key: str, encoded: Any) -> Reply:
        old = self._own_file(plugin_id, key)
        try:
            if encoded is None:
                if old:
                    old.unlink()
                return 200, {"ok": True, "url": None}
            raw = base64.b64decode(encoded, validate=True) if isinstance(encoded, str) else b""
            if not raw or len(raw) > MAX_FILE:
                return _bad(f"a file of up to {MAX_FILE // (1024 * 1024)} MB", "too_large" if raw else "bad_request", 413 if raw else 400)
            folder.mkdir(parents=True, exist_ok=True)
            if old is None and len(self._own_files(plugin_id)) >= MAX_KEYS:
                return _bad("too many files", "too_large", 413)
            for suffix in MEDIA:        # the type comes from the bytes, not from a name
                tmp = folder / f".new{suffix}"
                tmp.write_bytes(raw)
                if media_ok(tmp):
                    if old:
                        old.unlink()
                    tmp.replace(folder / f"{key}{suffix}")
                    return 200, {"ok": True, "url": self._own_files(plugin_id)[key]}
                tmp.unlink()
        except binascii.Error:
            return _bad("the file must be base64")
        except OSError as exc:
            return _bad(f"not saved ({type(exc).__name__})", "disk_error", 500)
        return _bad("only PNG, WebP, MP3, M4A and WAV files", "file_type", 422)

    def forget(self, plugin_id: str) -> None:
        """Uninstalled."""
        with self._lock:
            if self.chosen == plugin_id:
                self.leave()
            if self._parts.pop(plugin_id, None) is not None:
                self._save()
            shutil.rmtree(self.data_dir / plugin_id, ignore_errors=True)

    # --- files --------------------------------------------------------------------------------------

    def file(self, rest: list[str]) -> tuple[Path, str, str | None] | None:
        p = self.active()
        if p is None or p.directory is None or len(rest) < 3 or rest[0] != p.id:
            return None
        parts = [unquote(s) for s in rest[2:]]
        if any(s in ("", ".", "..") or s.startswith(".") or "/" in s or "\\" in s or "\0" in s or "%" in s for s in parts):
            return None
        if rest[1] == "data":
            own = self._own_file(p.id, parts[0]) if len(parts) == 1 and _KEY.match(parts[0]) else None
            return (own, MEDIA[own.suffix], None) if own else None
        path = p.directory.joinpath(*parts)
        kind = TYPES.get(PurePosixPath(parts[-1]).suffix.lower())
        root = p.directory.resolve()
        if rest[1] != "assets" or kind is None or not path.is_file() or path.resolve() != root.joinpath(*parts):    # no link anywhere on the way
            return None
        return path, kind, None

    def no_file(self, method: str, rest: list[str], body: dict[str, Any]) -> Reply:
        """What `file` did not serve: 403 for an attempt to leave the package, else 404."""
        if any(s in (".", "..") or "/" in s or "\\" in s for s in map(unquote, rest)):
            return _bad("forbidden", "forbidden", 403)
        return _bad("not found", "not_found", 404)
