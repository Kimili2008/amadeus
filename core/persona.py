"""Persona loading (system prompt, few-shots, emotion tags) and OLV prompt rendering.

Note on Open-LLM-VTuber: OLV appends its own emotion-tag instructions (built from
the Live2D model's emotionMap via its live2d expression prompt) to the persona
prompt. The OLV rendering below therefore only demonstrates the tags in examples
and does not repeat the JSON output contract, which is specific to this core.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

LANGUAGE_PLACEHOLDER = "{reply_language}"
OLV_PROMPT_FILE = "olv_persona_prompt.txt"


class FewShotReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    should_speak: StrictBool
    message: StrictStr


class FewShot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    topic: str
    situation: str
    input: str
    reply: FewShotReply

    def user_turn(self) -> str:
        return f"Situation: {self.situation}\nInput: {self.input}"

    def assistant_turn(self) -> str:
        return json.dumps(self.reply.model_dump(), ensure_ascii=False)


class PersonaMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    assistant_name: str = "Amadeus"
    user_name: str = "The user"
    emotion_tags: list[str]
    reply_language: str = "zh-CN"
    max_sentences: int = Field(3, ge=1)
    olv_few_shots: list[str] = Field(default_factory=list)


class Persona(BaseModel):
    meta: PersonaMeta
    system_prompt_template: str
    few_shots: list[FewShot]
    directory: Path

    def system_prompt(self, reply_language: str | None = None) -> str:
        language = reply_language or self.meta.reply_language
        return self.system_prompt_template.replace(LANGUAGE_PLACEHOLDER, language).strip()


def load_persona(directory: str | Path) -> Persona:
    d = Path(directory)
    meta = PersonaMeta.model_validate(yaml.safe_load((d / "persona.yaml").read_text(encoding="utf-8")))
    template = (d / "system_prompt.md").read_text(encoding="utf-8")
    raw_shots = yaml.safe_load((d / "few_shots.yaml").read_text(encoding="utf-8")) or {}
    shots = [FewShot.model_validate(item) for item in raw_shots.get("examples", [])]
    ids = [s.id for s in shots]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate few-shot ids")
    return Persona(meta=meta, system_prompt_template=template, few_shots=shots, directory=d)


def render_olv_prompt(persona: Persona, reply_language: str | None = None) -> str:
    """Single-file prompt for OLV's conf.yaml `persona_prompt`."""
    by_id = {s.id: s for s in persona.few_shots}
    chosen = [by_id[i] for i in persona.meta.olv_few_shots if i in by_id] or persona.few_shots[:10]
    lines = [persona.system_prompt(reply_language), "", "## Example exchanges", ""]
    lines.append(
        "These examples show tone only. They are written in English; reply in the language stated above."
    )
    lines.append("")
    for shot in chosen:
        if not shot.reply.should_speak:
            continue
        lines.append(f"({shot.situation})")
        lines.append(f"{persona.meta.user_name}: {shot.input}")
        lines.append(f"{persona.meta.assistant_name}: {shot.reply.message}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_olv_prompt(persona: Persona, out: str | Path | None = None, reply_language: str | None = None) -> Path:
    path = Path(out) if out else persona.directory / OLV_PROMPT_FILE
    path.write_text(render_olv_prompt(persona, reply_language), encoding="utf-8")
    return path
