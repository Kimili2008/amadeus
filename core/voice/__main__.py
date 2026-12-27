"""Voice-only hub for probes (V85S1): `python -m core.voice --port 12495`.

Starts a bare hub with the voice routes as if `voice.engine` were `core` (TTS, audio ASR, GET /voice/engine).
No event sources, no dialogue model, nothing written under data/. /voice/turn answers 503 here
(no dialogue). Stops on SIGTERM / SIGINT.

V85S2: `--dialogue --data DIR` also builds the core dialogue loop (real model from config/llm.yaml), with every
runtime path (window, audits, state) under DIR and no memory, lock, hands or sources, so a typed POST /turn is
spoken through SSE voice.audio. `--ui` serves the /ui bundle on the same port (for a headless browser).
"""

from __future__ import annotations

import argparse
import signal
import threading
from pathlib import Path
from typing import Any

from core.config import load_config
from core.hub import Hub
from core.voice.service import build_voice_service
from core.voice_bridge import VoiceBridge


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.voice")
    ap.add_argument("--port", type=int, default=12495)
    ap.add_argument("--config", default=None)
    ap.add_argument("--dialogue", action="store_true", help="also run the core dialogue loop (needs --data)")
    ap.add_argument("--data", default=None, help="runtime data folder for --dialogue (never the live one)")
    ap.add_argument("--ui", action="store_true", help="serve the /ui bundle")
    args = ap.parse_args(argv)
    if args.port in (12393, 12394):
        ap.error(f"{args.port} is a live port; use another one")
    if args.dialogue and not args.data:
        ap.error("--dialogue needs --data DIR")
    cfg = load_config(args.config, base_dir=Path(__file__).resolve().parents[2])  # a config copy: repo paths
    cfg.voice.engine = "core"
    hub = Hub(args.port, heartbeat_s=cfg.hub.heartbeat_s).start()
    if args.ui:
        hub.serve_ui(cfg.resolve(cfg.ui.bundle_dir))
    bridge = VoiceBridge().register(hub)
    dialogue = _dialogue(cfg, hub, args.data) if args.dialogue else None
    svc = build_voice_service(cfg, hub, relay=bridge, dialogue=dialogue, warm=True)
    print(f"voice hub on {hub.url}", flush=True)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    done.wait()
    if svc is not None:
        svc.asr.close()
    hub.stop()
    return 0


def _dialogue(cfg: Any, hub: Hub, data: str) -> Any:
    from core.app import build_dispatcher
    from core.clock import SystemClock
    from core.dialogue.service import build_dialogue_service

    root = Path(data).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    p = cfg.paths
    p.data_dir, p.today_file, p.log_dir = str(root), str(root / "today.json"), str(root / "logs")
    p.audit_file, p.actions_audit_file = str(root / "llm_usage.jsonl"), str(root / "actions.jsonl")
    p.state_dir = str(root / "state")
    cfg.dialogue.engine = "core"
    clock = SystemClock()
    return build_dialogue_service(cfg, clock, hub, build_dispatcher(cfg, clock, [])).register(hub)


if __name__ == "__main__":
    raise SystemExit(main())
