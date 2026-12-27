"""The hub routes of the plugins: what the future Plugin Catalog page calls. The contract with examples is in
briefs/ANAGNO-PLUGIN-V2-REPORT.md.

    GET  /plugins                      installed plugins, the active one, grants, module switches
    GET  /plugins/active               the active plugin: look, identity, sounds as /plugin-assets addresses
    GET  /plugins/catalog              the catalog, or why there is none
    POST /plugins/enable               {"id"}                      POST /plugins/disable {}
    POST /plugins/grant                {"id", "capabilities": []}  the whole list for this plugin
    POST /plugins/modules              {"calls"?: bool, "idle_opener"?: bool, "fish_tts"?: bool}
    POST /plugins/install              {"catalog_id"} or {"url", "sha256"?}
    POST /plugins/import               {"path", "sha256"?}         a .zip on this Mac
    POST /plugins/verify               {"id"}                      checks the installed files again; changes nothing
    POST /plugins/uninstall            {"id"}
    GET  /plugin-assets/<id>/<key>     a sound or image of the active plugin
    /plugins/shell...                  the interface a plugin brings: core/plugins/shell.py

Every route needs the session secret (core/hub_auth.py). An installed plugin is neither enabled nor granted anything.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.plugins.loader import IGNORED_NAMES, PluginError, PluginManager, PluginPersona, load_plugin
from core.plugins.manifest2 import MEDIA, media_ok
from core.plugins.packages import MAX_CATALOG_BYTES, PackageError, PluginInstaller, fetch, parse_catalog
from core.plugins.shell import MAX_FILE, UiShell
from core.plugins.state import CAPABILITIES

Reply = tuple[int, dict[str, Any]]
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")


def _error(code: str, message: str, status: int) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def files_digest(root: Path) -> str:
    """One SHA-256 over the names and the bytes of all files of an installed (validated) plugin."""
    out = hashlib.sha256()
    for p in sorted((p for p in root.rglob("*") if p.is_file() and p.name not in IGNORED_NAMES), key=lambda p: p.relative_to(root).as_posix()):
        with p.open("rb") as f:
            out.update(f"{p.relative_to(root).as_posix()}\0{hashlib.file_digest(f, 'sha256').hexdigest()}\n".encode())
    return out.hexdigest()


class PluginApi:
    def __init__(self, manager: PluginManager, installer: PluginInstaller, *, catalog_url: str | None = None,
                 timeout_s: float = 30.0, fetch: Callable[..., bytes] = fetch, shell: UiShell | None = None) -> None:  # fmt: skip
        self.manager, self.installer, self.catalog_url = manager, installer, catalog_url
        self.timeout_s, self.fetch, self.shell = timeout_s, fetch, shell

    @classmethod
    def from_config(cls, cfg: Any, manager: PluginManager) -> PluginApi:
        p = cfg.plugins
        installer = PluginInstaller(cfg.dialogue.plugins_dir, max_zip_bytes=p.max_zip_mb * 1024 * 1024)
        shell = UiShell(manager, cfg.resolve(cfg.paths.state_dir))
        return cls(manager, installer, catalog_url=p.catalog_url, timeout_s=p.timeout_s, shell=shell)

    def register(self, hub: Any) -> PluginApi:
        hub.on_get("plugins", self.list)
        hub.on_get("plugins/active", self.active)
        hub.on_get("plugins/catalog", self.catalog)
        for name in ("enable", "disable", "grant", "modules", "install", "import", "verify", "uninstall"):
            hub.on(f"plugins/{name}", self._guarded(getattr(self, "import_zip" if name == "import" else name)))
        hub.on_tree("plugin-assets", self.no_asset)
        hub.on_files("plugin-assets", self.asset)
        if self.shell is not None:
            sh = self.shell
            sh.publish = hub.publish
            hub.shell_on = lambda: sh.active() is not None
            hub.on_get("plugins/shell", sh.get)
            for route, fn in (("", sh.choose), ("/parts", sh.parts), ("/data", sh.data)):
                hub.on("plugins/shell" + route, self._guarded(fn))
            hub.allow_body("plugins/shell/data", MAX_FILE * 4 // 3 + 1024)
            hub.on_tree("api/plugins", sh.no_file)
            hub.on_files("api/plugins", sh.file)
        return self

    @staticmethod
    def _guarded(fn: Callable[[dict[str, Any]], Reply]) -> Callable[[dict[str, Any]], Reply]:
        def call(body: dict[str, Any]) -> Reply:
            try:
                return fn(body)
            except PackageError as exc:
                return _error(exc.code, str(exc), exc.status)
            except OSError as exc:
                return _error("disk_error", f"not saved ({type(exc).__name__})", 500)

        return call

    # --- reading ------------------------------------------------------------------------------------

    def list(self) -> dict[str, Any]:
        m = self.manager
        m.apply_pending()
        out = []
        for p in m.list_plugins():
            folder = m.find(p["id"])
            out.append({**p, "removable": folder is not None and folder.parent == self.installer.dir})
        return {"ok": True, "plugins": out, "active": m.active.id, "pending": m.pending_id, "error": m.last_error,
                "modules": m.store.modules(), "catalog": self.catalog_url is not None}  # fmt: skip

    def active(self) -> dict[str, Any]:
        self.manager.apply_pending()
        p = self.manager.active
        url = {k: f"/plugin-assets/{p.id}/{k}" for k in sorted(p.assets)}
        return {"ok": True, "id": p.id, "name": p.name, "version": p.version, "builtin": p.source == "default",
                "identity": dict(p.identity), "look": {**p.theme_info(), "assets": {k[5:]: v for k, v in url.items() if k.startswith("look.")}},
                "sounds": {k[6:]: v for k, v in url.items() if k.startswith("sound.")},
                "voice": p.voice.provider if p.voice is not None else None,
                "capabilities": self.manager.capability_info(p)}  # fmt: skip

    def catalog(self) -> dict[str, Any]:
        """Always 200: `status` is ok, unconfigured or unavailable (then `code` and `error` say why)."""
        if not self.catalog_url:
            return {"ok": True, "status": "unconfigured", "plugins": []}
        try:
            entries = self._catalog()
        except PackageError as exc:
            return {"ok": False, "status": "unavailable", "plugins": [], "error": str(exc), "code": exc.code}
        have = {p["id"]: p.get("version") for p in self.manager.list_plugins()}
        shown = [{**{k: v for k, v in e.items() if k != "url"}, "installed": have.get(e["id"])} for e in entries]
        return {"ok": True, "status": "ok", "plugins": shown}

    def _catalog(self) -> list[dict[str, Any]]:
        return parse_catalog(self.fetch(self.catalog_url, max_bytes=MAX_CATALOG_BYTES, timeout_s=self.timeout_s))

    # --- choosing -----------------------------------------------------------------------------------

    def _known(self, body: dict[str, Any]) -> PluginPersona:
        """The installed, valid plugin that `id` names."""
        pid = body.get("id")
        folder = self.manager.find(pid) if isinstance(pid, str) else None
        if folder is None:
            raise PackageError("not_installed", "no such plugin", 404)
        try:
            return load_plugin(folder.parent, folder.name)
        except PluginError as exc:
            raise PackageError("invalid_plugin", str(exc)) from None

    def _switch(self, plugin_id: str | None) -> Reply:
        if self.shell is not None:
            self.shell.leave(plugin_id)
        out = self.manager.request_switch(plugin_id)
        if not out.get("ok"):
            return _error("invalid_plugin", str(out.get("error")), 422)
        return 200, {**out, "error": self.manager.last_error}

    def enable(self, body: dict[str, Any]) -> Reply:
        """`applied` false = at the next idle moment (no turn, call or card open)."""
        return self._switch(self._known(body).id)

    def disable(self, body: dict[str, Any]) -> Reply:
        return self._switch(None)

    def grant(self, body: dict[str, Any]) -> Reply:
        p, caps = self._known(body), body.get("capabilities")
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            return _error("bad_request", "capabilities must be a list", 400)
        if extra := [c for c in caps if c not in p.capabilities()]:
            return _error("not_requested", f"the plugin does not ask for {extra[0][:40]}", 422)
        self.manager.store.set_grants(p.id, caps)
        return 200, {"ok": True, "id": p.id, "capabilities": self.manager.capability_info(p)}

    def modules(self, body: dict[str, Any]) -> Reply:
        if not body or set(body) - set(CAPABILITIES) or not all(isinstance(v, bool) for v in body.values()):
            return _error("bad_request", "one or more of " + ", ".join(CAPABILITIES) + ", each true or false", 400)
        self.manager.store.set_modules(body)
        if self.shell is not None:
            self.shell.follow(body)
        return 200, {"ok": True, "modules": self.manager.store.modules()}

    # --- installing ---------------------------------------------------------------------------------

    @staticmethod
    def _sha(body: dict[str, Any]) -> str | None:
        sha = body.get("sha256")
        if sha is not None and not (isinstance(sha, str) and _SHA.match(sha)):
            raise PackageError("bad_request", "sha256 must be 64 hex digits", 400)
        return sha

    def install(self, body: dict[str, Any]) -> Reply:
        """From the catalog the hash is required (parse_catalog). For another address it is the user's to give."""
        cid, url, sha = body.get("catalog_id"), body.get("url"), self._sha(body)
        if isinstance(cid, str) == isinstance(url, str):
            return _error("bad_request", "catalog_id or url", 400)
        if isinstance(cid, str):
            if not self.catalog_url:
                return _error("no_catalog", "no catalog is configured", 409)
            entry = next((e for e in self._catalog() if e["id"] == cid), None)
            if entry is None:
                return _error("not_in_catalog", "the catalog has no such plugin", 404)
            url, sha = entry["url"], entry["sha256"]
        data = self.fetch(url, max_bytes=self.installer.max_zip_bytes, timeout_s=self.timeout_s)
        return self._install(data, sha, "catalog" if isinstance(cid, str) else "url", cid if isinstance(cid, str) else None)

    def import_zip(self, body: dict[str, Any]) -> Reply:
        raw, sha = body.get("path"), self._sha(body)
        path = Path(raw).expanduser() if isinstance(raw, str) and raw else None
        if path is None or not path.is_absolute() or path.suffix.lower() != ".zip":
            return _error("bad_request", "path must be the full path of a .zip file", 400)
        if not path.is_file():
            return _error("not_found", "no such file", 404)
        with path.open("rb") as f:
            data = f.read(self.installer.max_zip_bytes + 1)     # install() refuses the one byte more
        return self._install(data, sha, "file", None)

    def _install(self, data: bytes, sha: str | None, source: str, expected_id: str | None) -> Reply:
        p = self.installer.install(data, sha256=sha, expected_id=expected_id, public=source == "catalog")
        self.manager.reload(p.id)
        zip_sha = hashlib.sha256(data).hexdigest()
        try:
            self.manager.store.set_receipt(p.id, sha256=zip_sha, verified=sha is not None, files=files_digest(self.installer.dir / p.id))
        except OSError:
            pass    # installed all the same: `verify` then has nothing to compare with, and says so
        return 200, {"ok": True, "id": p.id, "name": p.name, "version": p.version, "source": source, "verified": sha is not None,
                     "sha256": zip_sha, "enabled": self.manager.active.id == p.id,
                     "capabilities": self.manager.capability_info(p)}  # fmt: skip

    def verify(self, body: dict[str, Any]) -> Reply:
        """The installed files, validated again and compared with what was installed. `verified` is true only when the .zip
        matched an expected hash then and no file has changed since. `unchanged` null = there is no record to compare with.
        `sha256` is the .zip's while the files are still the ones in it, else null; `files_sha256` is the files' own digest."""
        p = self._known(body)
        now = files_digest(p.directory) if p.directory is not None else ""
        was = self.manager.store.receipt(p.id)
        same = None if was is None else was["files"] == now
        return 200, {"ok": True, "id": p.id, "name": p.name, "version": p.version, "unchanged": same,
                     "verified": bool(same and was and was["verified"]), "sha256": was["sha256"] if was and same else None,
                     "files_sha256": now}  # fmt: skip

    def uninstall(self, body: dict[str, Any]) -> Reply:
        pid, m = body.get("id"), self.manager
        folder = m.find(pid) if isinstance(pid, str) else None
        if folder is None:
            return _error("not_installed", "no such plugin", 404)
        if folder.parent != self.installer.dir:
            return _error("not_removable", "this plugin is not in the user plugins folder", 409)
        if m.active.id == pid or m.pending_id == pid:
            m.request_switch(None)
            if m.active.id == pid:
                return _error("busy", "the plugin is in use; try again in a moment", 409)
        if not self.installer.uninstall(folder.name):
            return _error("not_removable", "the plugin folder is a link", 409)
        m.store.forget(folder.name)
        if self.shell is not None:
            self.shell.forget(folder.name)
        return 200, {"ok": True, "id": pid, "active": m.active.id}

    # --- assets -------------------------------------------------------------------------------------

    def asset(self, rest: list[str]) -> tuple[Path, str, str | None] | None:
        """Only a key of the active plugin's manifest is ever turned into a path."""
        p = self.manager.active
        rel = p.assets.get(rest[1]) if len(rest) == 2 and rest[0] == p.id else None
        if rel is None or p.directory is None:
            return None
        path = p.directory / rel
        kind = MEDIA.get(path.suffix.lower())
        if kind is None or path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(p.directory.resolve()):
            return None
        return (path, kind, None) if media_ok(path) else None

    def no_asset(self, method: str, rest: list[str], body: dict[str, Any]) -> Reply:
        """What `asset` did not serve: 403 for an attempt to leave the package, else 404."""
        escape = len(rest) != 2 or any(s in ("", ".", "..") or "%" in s or "\\" in s for s in rest)
        return _error("forbidden", "forbidden", 403) if escape else _error("not_found", "not found", 404)
