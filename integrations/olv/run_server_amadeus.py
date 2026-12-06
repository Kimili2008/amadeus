"""Start Open-LLM-VTuber with the Amadeus bridge.

Run from the Open-LLM-VTuber directory, inside its environment:

    cd ~/Developer/Open-LLM-VTuber
    uv run python ~/Developer/amadeus/integrations/olv/run_server_amadeus.py

Same behaviour as `uv run run_server.py` (accepts --verbose), plus the
/amadeus/speak and /amadeus/status endpoints from amadeus_bridge.py.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())  # OLV root: run_server.py and src/
sys.path.insert(1, str(Path(__file__).resolve().parent))

if not Path("run_server.py").exists():
    sys.exit("run this from the Open-LLM-VTuber directory (where run_server.py is)")

import run_server  # noqa: E402  (OLV's own launcher module)
import src.open_llm_vtuber.server as olv_server  # noqa: E402
from amadeus_bridge import init_client_ws_route_with_bridge  # noqa: E402

olv_server.init_client_ws_route = init_client_ws_route_with_bridge


def add_no_cache(cls: type) -> bool:
    """MINIFIX: OLV's static files carry no Cache-Control, so WebKit (Amadeus.app) reused old copies of the page
    scripts without asking the server. `no-cache` makes every load revalidate (a cheap 304 when unchanged).
    Idempotent; returns True when it patched `cls`."""
    original = cls.get_response
    if getattr(original, "_amadeus_no_cache", False):
        return False

    async def get_response(self, path, scope):  # type: ignore[no-untyped-def]
        response = await original(self, path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response

    get_response._amadeus_no_cache = True  # type: ignore[attr-defined]
    cls.get_response = get_response
    return True


add_no_cache(olv_server.CORSStaticFiles)  # the frontend, models, cache... (AvatarStaticFiles inherits it)

if __name__ == "__main__":
    args = run_server.parse_args()
    run_server.run(console_log_level="DEBUG" if args.verbose else "INFO")
