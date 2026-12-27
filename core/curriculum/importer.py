"""Read portable topic lists without trusting filenames or local file references."""

from __future__ import annotations

import json
import re
import unicodedata
from email.message import Message
from email.parser import BytesHeaderParser
from pathlib import PureWindowsPath
from typing import Any

from core.curriculum.problems import new_problem
from core.curriculum.schema import (
    ID, MASTERY, CurriculumError, goal_of, now, repair_graph, scope_of, slug, star_of, tasks_of, teach_prompt,
)

LIMIT = 5 * 1024 * 1024
FORM_OVERHEAD = 8192
ROUTE = "api/curriculum/import"


def decode_upload(raw: bytes, headers: Message) -> dict:
    filename = ""
    if headers.get_content_type() == "multipart/form-data":
        boundary = headers.get_boundary()
        if not boundary or len(boundary) > 70 or not boundary.isascii() or not boundary.isprintable():
            raise CurriculumError("The upload needs a valid multipart boundary.")
        marker = b"--" + boundary.encode("ascii")
        ending = b"\r\n" + marker + b"--"
        if raw.endswith(b"\r\n"):
            raw = raw[:-2]
        if not raw.startswith(marker + b"\r\n") or not raw.endswith(ending):
            raise CurriculumError("The file upload is incomplete.")
        part = raw[len(marker) + 2:-len(ending)]
        cut = part.find(b"\r\n\r\n", 0, FORM_OVERHEAD)
        if cut < 0 or b"\r\n" + marker in part:
            raise CurriculumError("Upload one JSON file at a time.")
        info = BytesHeaderParser().parsebytes(part[:cut])
        filename = info.get_filename() or ""
        if info.get_content_disposition() != "form-data" or not filename.lower().endswith(".json"):
            raise CurriculumError("Choose a .json file.")
        raw = part[cut + 4:]
    if len(raw) > LIMIT:
        raise CurriculumError("The curriculum exceeds the 5 MB limit.")
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        # Ensure even escaped strings can be stored as UTF-8 and returned to browsers.
        json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise CurriculumError("The file must contain valid UTF-8 JSON.") from None
    if not isinstance(doc, dict):
        raise CurriculumError("The curriculum must be a JSON object.")
    return {"curriculum": doc, "filename": filename} if filename and "curriculum" not in doc else doc


def rows(doc: dict, key: str, kind: type) -> list:
    values = doc.get(key, [])
    if not isinstance(values, list) or not all(isinstance(v, kind) for v in values):
        raise CurriculumError(f"Invalid {key}. Expected a list of {kind.__name__} values.")
    return values


def name(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def entry_id(entry: dict, title: str, taken: set[str]) -> str:
    given = name(entry.get("id"))
    if given:
        if not ID.fullmatch(given) or given in taken:
            raise CurriculumError("Topic and category IDs must be safe, unique names.")
        result = given
    else:
        base = result = slug(title)
        n = 2
        while result in taken:
            result = f"{base}-{n}"
            n += 1
    taken.add(result)
    return result


def normalize(body: dict) -> dict:
    pack = body.get("curriculum", body)
    if not isinstance(pack, dict):
        raise CurriculumError("The curriculum must be a JSON object.")
    subject = next((name(pack.get(k)) for k in ("subject", "title", "name") if name(pack.get(k))), "")
    if not subject:
        raise CurriculumError("Give the curriculum a subject, title or name.")
    topics = rows(pack, "topics", dict)
    if not topics:
        raise CurriculumError("Include at least one topic.")
    given = name(pack.get("id"))
    filename = PureWindowsPath(name(body.get("filename"))).stem
    seed = subject
    if given and "/" not in given and not any(ch in given for ch in ("\\", ".")):
        seed = given
    if filename and not re.search("[a-zA-Z0-9]", unicodedata.normalize("NFKD", seed)):
        seed = filename
    cid = slug(seed)
    goal, detail = goal_of(pack.get("goal"), pack.get("goal_detail"))
    scope, scope_detail = scope_of(pack.get("scope"), pack.get("scope_detail"))
    at = now()
    level = name(pack.get("level"))
    categories = []
    cat_ids: set[str] = set()
    for c in rows(pack, "categories", dict):
        title = name(c.get("title"))
        if not title:
            raise CurriculumError("Every category needs a title.")
        categories.append({"id": entry_id(c, title, cat_ids), "title": title})
    if not categories:
        categories.append({"id": "topics", "title": "Topics"})
    category_ids = {c["id"] for c in categories}
    topic_ids: set[str] = set()
    normalized = []
    for raw in topics:
        title = name(raw.get("title"))
        if not title:
            raise CurriculumError("Every topic needs a title.")
        resources = rows(raw, "resources", dict)
        status = raw.get("resources_status")
        if status not in ("done", "error", "pending"):
            status = "done" if resources else "pending"
        category = name(raw.get("category_id"))
        topic = dict(id=entry_id(raw, title, topic_ids), title=title, category_id=category if category in category_ids else categories[0]["id"],
                     summary=name(raw.get("summary")), importance=raw.get("importance", 2), difficulty=raw.get("difficulty", 2),
                     mastery=raw.get("mastery") if raw.get("mastery") in MASTERY else "todo", resources_status=status,
                     resources=resources, practice_prompts=rows(raw, "practice_prompts", str), prereqs=rows(raw, "prereqs", str),
                     teach_prompt=name(raw.get("teach_prompt")), tasks=tasks_of(raw), **star_of(raw))
        for key in ("importance", "difficulty"):
            if type(topic[key]) is not int:
                topic[key] = 2
        for key in ("problem_searches", "marking"):
            if key in raw:
                topic[key] = rows(raw, key, str)
        if "problems" in raw:
            topic["problems"] = []
            for p in rows(raw, "problems", dict):
                if "id" in p and not ID.fullmatch(name(p["id"])):
                    raise CurriculumError("Every problem needs a safe ID.")
                topic["problems"].append(new_problem(**{**p, "crop_path": ""}))
        normalized.append(topic)
    repair_graph(normalized)
    titles = {t["id"]: t["title"] for t in normalized}
    for t in normalized:
        if not t["teach_prompt"]:
            t["teach_prompt"] = teach_prompt(t, titles, subject, detail or goal, level)
    answers = []
    for a in rows(pack, "answers", dict):
        if not ID.fullmatch(name(a.get("id"))) or name(a.get("topic_id")) not in topic_ids:
            raise CurriculumError("Each saved answer needs an ID and a topic in this list.")
        answers.append({**a, "id": name(a["id"]), "topic_id": name(a["topic_id"]), "problem_id": name(a.get("problem_id")),
                        "title": name(a.get("title")), "note": a.get("note") if isinstance(a.get("note"), str) else "",
                        "image": "", "source_id": name(a.get("source_id")), "url": name(a.get("url")), "page": a.get("page")})
    return dict(id=cid, subject=subject, goal=goal, goal_detail=detail, scope=scope, scope_detail=scope_detail, level=level,
                created_at=name(pack.get("created_at")) or at, updated_at=name(pack.get("updated_at")) or at,
                categories=categories, topics=normalized, answers=answers)
