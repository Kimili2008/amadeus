"""Append-only JSONL audit of every LLM call (provider, model, tokens, outcome)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from core.llm.base import Usage


class UsageAudit:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def record(
        self,
        *,
        ts: datetime,
        provider: str,
        model: str,
        usage: Usage | None,
        ok: bool,
        batch_id: str | None = None,
        error: str | None = None,
    ) -> None:
        u = usage or Usage()
        entry = {
            "ts": ts.isoformat(),
            "provider": provider,
            "model": model,
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "total_tokens": u.total_tokens,
            "ok": ok,
            "batch_id": batch_id,
            "error": error,
        }
        for key in ("cached_tokens", "cache_write_tokens"):  # BRIEF-D: only when the provider reported it
            if getattr(u, key, None) is not None:
                entry[key] = getattr(u, key)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
