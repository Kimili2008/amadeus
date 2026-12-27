"""Web search through the Claude Code CLI on this Mac: one short headless run whose only tool is WebSearch.

Only the tool's own results are read: the `Links: [...]` list in each tool result. What the model writes is thrown away,
so it cannot make up a link.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any

from core.llm.providers.local_cli import READY, child_env, cli_status, find_cli

MODEL = "haiku"          # it only passes the queries on
TIMEOUT_S = 40.0
PER_QUERY = 8
SYSTEM = "You run web searches exactly as given."
PROMPT = "Run each of these web searches once, all in one step, exactly as written. Then answer only: done\n"
ARGS = ("--print", "--model", MODEL, "--effort", "low", "--system-prompt", SYSTEM, "--tools", "WebSearch", "--allowedTools",
        "WebSearch", "--safe-mode", "--restricted", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
        "--permission-mode", "dontAsk", "--output-format", "stream-json", "--verbose")  # fmt: skip


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


def parse(out: str) -> list[list[dict[str, str]]]:
    """stream-json -> one list of results per search. `about` is the search's own summary of what it found."""
    lists = []
    for row in out.splitlines():
        try:
            event = json.loads(row)
            blocks = event["message"]["content"] if event["type"] == "user" else []
        except (ValueError, KeyError, TypeError):
            continue
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result" or block.get("is_error"):
                continue
            _, mark, rest = _text(block.get("content")).partition("Links: ")
            try:
                links, end = json.JSONDecoder().raw_decode(rest) if mark else ([], 0)
            except ValueError:
                continue
            about = rest[end:].strip()
            lists.append([{"title": str(hit.get("title") or ""), "url": hit["url"], "snippet": "", "about": about}
                          for hit in links if isinstance(hit, dict) and str(hit.get("url", "")).startswith(("http://", "https://"))
                          ][:PER_QUERY])  # fmt: skip
    return [found for found in lists if found]


def claude_search(queries: list[str], path: Callable[[], str] = lambda: "", timeout_s: float = TIMEOUT_S) -> list[list[dict[str, str]]]:
    """[] when the CLI is missing, signed out, too slow or finds nothing: the caller then searches another way."""
    exe = find_cli("claude", path())
    if exe is None or not queries or cli_status("claude", path()) != READY:
        return []
    prompt = PROMPT + "\n".join(f"- {q}" for q in queries)
    with tempfile.TemporaryDirectory(prefix="amadeus-search-", ignore_cleanup_errors=True) as work:
        try:
            proc = subprocess.Popen([exe, *ARGS], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    env=child_env(exe), cwd=work, start_new_session=True)  # fmt: skip
        except OSError:
            return []
        try:
            out, _ = proc.communicate(prompt.encode("utf-8"), timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)     # our own child leads its own group
            except OSError:
                proc.kill()
            out, _ = proc.communicate()                 # searches that did finish are still good
    return parse(out.decode("utf-8", "replace"))
