"""Import over the real hub, with all writes confined to a temporary store."""

import json
import shutil
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from core.curriculum.importer import LIMIT
from core.curriculum.service import CurriculumService
from core.hub import Hub


@pytest.fixture
def api(tmp_path):
    hub = Hub(port=0)
    service = CurriculumService(tmp_path, lambda: []).register(hub)
    hub.start()

    def request(path="curriculum/import", data=None, content_type="application/json"):
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        req = Request(f"http://127.0.0.1:{hub.port}/api/{path}", data=data, headers={"Content-Type": content_type})
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    try:
        yield request, service
    finally:
        hub.stop()


def test_real_pack(api, tmp_path):
    request, service = api
    source = Path(__file__).resolve().parents[1] / "data/curricula/quantitative-finance.json"
    original = tmp_path / source.name
    shutil.copyfile(source, original)
    raw = original.read_bytes()
    pack = json.loads(raw)
    for n in (2, 3):
        code, out = request(data=raw)
        assert code == 200 and out["ok"]
        assert out["id"] == f"{source.stem}-{n}" and out["title"] == pack["subject"]
        assert out["topic_count"] == len(pack["topics"])
        saved = service.store.get(out["id"])
        assert saved["categories"] == pack["categories"] and saved["answers"] == pack["answers"]
        for before, after in zip(pack["topics"], saved["topics"], strict=True):
            assert all(after[key] == value for key, value in before.items() if key != "problems")
            for problem, stored in zip(before.get("problems", []), after.get("problems", []), strict=True):
                assert all(stored[key] == value for key, value in problem.items())
        assert request("curriculum/" + out["id"]) == (200, out["curriculum"])
        assert out["id"] in {item["id"] for item in request("curricula")[1]["curricula"]}
    assert original.read_bytes() == raw


@pytest.mark.parametrize("alias", ["name", "title"])
def test_wrapped_and_path_safe(api, alias):
    request, service = api
    pack = {"id": "../escape", alias: "Test pack", "topics": [{"title": "Start", "mastery": {"bad": True}}]}
    code, out = request(data={"curriculum": pack, "filename": "../../escape.json"})
    assert code == 200 and out["id"] == "test-pack"
    doc = service.store.get(out["id"])
    topic = doc["topics"][0]
    assert topic["category_id"] == doc["categories"][0]["id"]
    assert topic["mastery"] == "todo" and topic["teach_prompt"] and doc["stage"] == "skeleton"
    assert not (service.store.root.parent / "escape.json").exists()


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"subject":"Math"}', b'{"topics":[{}]}',
                                 b'{"title":"Math","topics":[{"title":" " }]}', b" " * (LIMIT + 1)])
def test_invalid_request(api, raw):
    request, service = api
    code, out = request(data=raw)
    assert code == 400 and out["error"]
    assert service.store.all() == []


def test_multipart(api):
    request, _ = api
    raw = (b'--pack\r\nContent-Disposition: form-data; name="file"; filename="../../pack.json"\r\n'
           b'Content-Type: application/json\r\n\r\n{"subject":"Math","topics":[{"title":"One"}]}\r\n--pack--\r\n')
    assert request(data=raw, content_type="multipart/form-data; boundary=pack")[1]["id"] == "math"
