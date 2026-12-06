"""MINIFIX: OLV's static files get Cache-Control: no-cache (stale page scripts in WebKit)."""

from __future__ import annotations

import ast
import asyncio

from core.config import REPO_ROOT

SRC = (REPO_ROOT / "integrations" / "olv" / "run_server_amadeus.py").read_text(encoding="utf-8")


def load_add_no_cache():
    """Only the helper (the module itself imports OLV, which is not installed here)."""
    tree = ast.parse(SRC)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "add_no_cache")
    ns: dict = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "run_server_amadeus.py", "exec"), ns)  # noqa: S102
    return ns["add_no_cache"]


class FakeResponse:
    def __init__(self):
        self.headers = {"Access-Control-Allow-Origin": "*"}


class FakeStatic:
    async def get_response(self, path, scope):
        return FakeResponse()


def test_no_cache_header_is_added_and_idempotent():
    add_no_cache = load_add_no_cache()
    assert add_no_cache(FakeStatic) is True
    r = asyncio.run(FakeStatic().get_response("amadeus-ui/amadeus.js", {}))
    assert r.headers["Cache-Control"] == "no-cache" and r.headers["Access-Control-Allow-Origin"] == "*"
    assert add_no_cache(FakeStatic) is False


def test_launcher_applies_it_to_olv_static_files():
    assert "add_no_cache(olv_server.CORSStaticFiles)" in SRC
