"""Writes the config that Anagno.app copies to the user's folder on its first start (AMA-143).

    python anagno-config.py REPO OUT

Made from config/amadeus.yaml, so a new setting reaches the app without a second file to keep. Every replacement must fit
exactly once and the result is read back: a change in the source file that this script does not know stops the packaging.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

SUPPORT = "~/Library/Application Support/Anagno"
PORT = 12494
SCREEN_PORTS = {"brain": 12491, "mcp": 12492, "hook": 12493}
LINES = (  # (pattern of a whole line, the new line)
    (r"^  snapshot_file: .*$", f'  snapshot_file: "{SUPPORT}/calendar.json"   # written by the app (selected calendars only)'),
    (r"^  port: 12394 .*$", f"  port: {PORT}                    # always bound to 127.0.0.1; the app expects this port, do not change it"),
    (r"^  ports: \{brain: .*$", "  ports: {brain: %(brain)d, mcp: %(mcp)d, hook: %(hook)d}" % SCREEN_PORTS),
    (r"^  email_app: .*$", '  email_app: ""                  # "mail" / "email" means this app (a bundle id); "" = system default'),
    (r"^    fallback: sensevoice .*$", '\\g<0>\n    model_dir: "' + SUPPORT + '/models/sensevoice"   # for local recognition; not part of the app'),
    (r"^  engine: core\n  model: ", f'  engine: core\n  plugins_dir: "{SUPPORT}/plugins"\n  local_plugins_dir: null\n  model: '),
    (r"^  enabled: false +# off by default, .*$", f'\\g<0>\n  blocklist_file: "{SUPPORT}/blocklist.yaml"'),
    (r"^    bundled: .*$", '    bundled: "Anagno Focus"      # a shortcut of this name that you make yourself; input study|sleep|off'),
    (r"^screen: ", "hands:                           # control of other apps by a helper program: not part of this app\n  enabled: false\n\nscreen: "),
)
KEYS = """\
# API keys for Anagno, one NAME=value per line, without spaces around "=". Only this Mac reads this file.
# Remove the "#" in front of a line you fill in, then choose Restart Core in the menu bar.
#OPENROUTER_API_KEY=
#GEMINI_API_KEY=
#OPENAI_API_KEY=
#ANTHROPIC_API_KEY=
"""


def config(text: str) -> str:
    for pattern, new in LINES:
        text, n = re.subn(pattern, new, text, flags=re.MULTILINE)
        if n != 1:
            raise SystemExit(f"config/amadeus.yaml: {pattern!r} fits {n} times, not once")
    return re.sub(r"\bAmadeus(?:\.app)?\b", "Anagno", text)


def check(text: str) -> None:
    c = yaml.safe_load(text)
    want = {
        "port": (c["hub"]["port"], PORT), "voice": (c["voice"]["engine"], "core"), "hands": (c["hands"]["enabled"], False),
        "screen": (c["screen"]["enabled"], False), "ports": (c["screen"]["ports"], SCREEN_PORTS),
        "plugins": (c["dialogue"]["plugins_dir"], f"{SUPPORT}/plugins"),
        "local plugins": (c["dialogue"]["local_plugins_dir"], None), "persona": (c["paths"]["persona_dir"], None),
        "calendar": (c["calendar"]["snapshot_file"], f"{SUPPORT}/calendar.json"),
        "blocklist": (c["screen"]["blocklist_file"], f"{SUPPORT}/blocklist.yaml"),
        "models": (c["voice"]["asr"]["model_dir"], f"{SUPPORT}/models/sensevoice"),
    }  # fmt: skip
    wrong = [f"{k}: {got!r}, not {exp!r}" for k, (got, exp) in want.items() if got != exp]
    left = [w for w in ("Amadeus", "12394", "1248", "/Users/", "Developer") if w in text]
    if wrong or left:
        raise SystemExit(f"config template is wrong: {wrong} {left}")


def main(repo: Path, out: Path) -> None:
    text = config((repo / "config/amadeus.yaml").read_text(encoding="utf-8"))
    check(text)
    (out / "config").mkdir(parents=True, exist_ok=True)
    (out / "config/amadeus.yaml").write_text(text, encoding="utf-8")
    for name in ("llm.yaml", "today.example.json"):
        (out / "config" / name).write_bytes((repo / "config" / name).read_bytes())
    # the notes in the source file are about its author's own setup: only the lists go out
    rows = [r.split("#")[0].rstrip() for r in (repo / "macapp/blocklist.yaml").read_text(encoding="utf-8").splitlines()]
    blocks = "\n".join(r for r in rows if r) + "\n"
    if yaml.safe_load(blocks) != yaml.safe_load((repo / "macapp/blocklist.yaml").read_text(encoding="utf-8")):
        raise SystemExit("blocklist.yaml changed its meaning without the comments")
    (out / "blocklist.yaml").write_text("# What a study or sleep lock blocks: categories, sites and apps\n" + blocks, encoding="utf-8")
    (out / "keys.env").write_text(KEYS, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
