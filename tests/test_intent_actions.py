"""LLM-decided actions (integrations/olv/llm_actions.py) and the expanded keyword fallback.

OLV is not imported: its agent, LLM stream and loguru are replaced by small fakes (the same
approach as test_olv_bridge.py). CJK strings are written as hex code points (see `z`).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from datetime import timedelta

import pytest

from core.clock import FakeClock
from core.config import REPO_ROOT
from core.lights_out import SPEECH_ALLOWED, speech_action_route

from tests.test_lights_out import Rig, at

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))  # llm_actions does `import intent`, as inside OLV


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, OLV_DIR / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


acts = _load("amadeus_llm_actions", "llm_actions.py")
intent = sys.modules["intent"]


def z(codes: str) -> str:
    """CJK text from hex code points (the repo bans CJK literals)."""
    return intent._k(codes)[0]


def kind(text):
    m = intent.match_intent(text)
    return m and m["intent"]


def sync_runner(fn):
    fn()


def make_turn(text="", sent=None, **kw):
    sent = [] if sent is None else sent
    return acts.Turn(text, send=sent.append, runner=sync_runner, **kw), sent


# --- keyword fallback -------------------------------------------------------------------------

FALLBACK_POSITIVE = [
    # English, incl. paraphrases from the brief
    ("make the window bigger", "grow"),
    ("zoom in", "grow"),
    ("can you zoom in a bit", "grow"),
    ("could you please make the whole window a little bit bigger, it's hard to read", "grow"),
    ("make yourself smaller", "shrink"),
    ("zoom out", "shrink"),
    ("go back to normal size", "reset"),
    ("reset the window", "reset"),
    ("put the window back", "restore"),
    ("bring that window back please", "restore"),
    ("get that window out of my way", "dismiss"),
    ("ugh this thing is in the way, push it away please", "dismiss"),
    ("move the window aside", "dismiss"),
    ("dim the screen", "dim"),
    ("turn the brightness down", "dim"),
    ("it's too bright", "dim"),
    ("It" + chr(0x2019) + "s too bright!", "dim"),
    ("turn the lights off", "dim"),
    ("hey amadeus, could you please turn the brightness down a little, my eyes are really tired tonight", "dim"),
    ("lights on", "lights"),
    ("brighten", "lights"),
    ("turn the lights back on", "lights"),
    ("un-dim the screen", "lights"),
    ("the screen is too dark", "lights"),
    ("can you turn the brightness back up", "lights"),
    # Chinese
    (z("628a 5c4f 5e55 8c03 6697 4e00 70b9"), "dim"),  # dim the screen a bit
    (z("592a 4eae 4e86"), "dim"),  # too bright
    (z("5f00 706f"), "lights"),  # turn on the light
    (z("5c4f 5e55 592a 6697 4e86"), "lights"),  # the screen is too dark
    (z("6062 590d 539f 6765 7684 5927 5c0f"), "reset"),  # back to the original size
    (z("628a 7a97 53e3 632a 8d70"), "dismiss"),  # move the window away
    (z("628a 90a3 4e2a 7a97 53e3 653e 56de 6765"), "restore"),  # put that window back
    # long Chinese: "my eyes are a bit tired, could you turn the screen brightness down a little"
    (z("6211 773c 775b 6709 70b9 7d2f 4e86 ff0c 4f60 80fd 4e0d 80fd 5e2e 6211 628a 5c4f 5e55 7684 4eae 5ea6"
       " 8c03 4f4e 4e00 70b9 554a").replace(" ", ""), "dim"),
    # Japanese
    (z("753b 9762 3092 6697 304f 3057 3066"), "dim"),  # make the screen darker
    (z("660e 308b 304f 3057 3066"), "lights"),  # make it brighter
    (z("96fb 6c17 3064 3051 3066"), "lights"),  # turn the light on
    (z("30a6 30a3 30f3 30c9 30a6 3092 3069 304b 3057 3066"), "dismiss"),  # move the window out of the way
    (z("5143 306e 5927 304d 3055 306b 623b 3057 3066"), "reset"),  # back to the original size
    (z("30ba 30fc 30e0 30a4 30f3"), "grow"),  # zoom in
    # mixed
    (z("5e2e 6211") + " dim the screen", "dim"),  # "help me" + English
    (z("628a") + " window " + z("653e 5927 4e00 70b9"), "grow"),  # put the window bigger
    ("please " + z("628a 5c4f 5e55 8c03 4eae"), "lights"),  # please brighten the screen
]


@pytest.mark.parametrize(("text", "want"), FALLBACK_POSITIVE)
def test_fallback_positive(text, want):
    assert kind(text) == want


FALLBACK_NEGATIVE = [
    "push notification settings are broken",
    "git push origin main",
    "I need to push the code before the deadline",
    "this is smaller than I expected",
    "let's look at the bigger picture",
    "switch to dark mode",
    "turn on dark mode please",
    "I like a darker theme",
    "how do plants grow",
    "don't dim the screen",
    "please don't make it bigger",
    "make the text bigger",
    "hide your window",  # her own window: never a dismiss
    z("8fd9 4e2a 63a8 7406 8fc7 7a0b 4e0d 5bf9"),  # "this reasoning is wrong" (contains the push char)
    z("63a8 7406"),  # reasoning
    z("63a8 9001 901a 77e5"),  # push notification
    z("628a 95e8 63a8 5f00"),  # push the door open
    z("5b57 4f53 653e 5927 4e00 70b9"),  # make the font bigger
    z("58f0 97f3 5927 4e00 70b9"),  # louder
    z("4e0d 8981 8c03 6697"),  # don't dim
    z("6697 3044 306d"),  # JA: it's dark, isn't it (no request)
    "x" * 500,
]


@pytest.mark.parametrize("text", FALLBACK_NEGATIVE)
def test_fallback_negative(text):
    assert intent.match_intent(text) is None


# --- streaming stripper -----------------------------------------------------------------------

REPLY = '<act>[{"name":"dim","args":{"level":0.5}}]</act>[thinking] A. ||EN|| B.\nC <formula>x<y</formula> ||EN|| D.'
CLEAN = "[thinking] A. ||EN|| B.\nC <formula>x<y</formula> ||EN|| D."


def run_stripper(chunks):
    s = acts.ActStripper()
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    return out, s.take_payloads()


def test_stripper_whole():
    out, payloads = run_stripper([REPLY])
    assert out == CLEAN
    assert json.loads(payloads[0]) == [{"name": "dim", "args": {"level": 0.5}}]


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7])
def test_stripper_any_chunk_split(size):
    out, payloads = run_stripper([REPLY[i : i + size] for i in range(0, len(REPLY), size)])
    assert out == CLEAN and len(payloads) == 1


def test_stripper_every_two_way_split():
    for i in range(len(REPLY) + 1):
        out, payloads = run_stripper([REPLY[:i], REPLY[i:]])
        assert out == CLEAN, i
        assert len(payloads) == 1


def test_stripper_streaming_never_leaks_markup():
    s = acts.ActStripper()
    seen = ""
    for ch in REPLY:
        seen += s.feed(ch)
        assert "<act" not in seen.lower() and "name" not in seen and "</a" not in seen
    assert seen + s.flush() == CLEAN


def test_stripper_tag_mid_reply_case_spacing_and_stray_close():
    out, payloads = run_stripper(["Ok. < ACT >", '["lights"]</Act >\nDone.</act> end'])
    assert out == "Ok. Done. end"
    assert payloads == ['["lights"]']


def test_stripper_unclosed_block_is_swallowed_and_parsed():
    out, payloads = run_stripper(["[neutral] hi <act>", '[{"name":"shrink"}]'])
    assert out == "[neutral] hi "
    assert payloads == ['[{"name":"shrink"}]']


def test_stripper_releases_lone_angle_bracket():
    assert run_stripper(["a <", "b"]) == ("a <b", [])
    assert run_stripper(["a <ac"]) == ("a <ac", [])


def test_stripper_drops_oversized_block():
    out, payloads = run_stripper(["<act>" + "x" * 2000 + "</act>ok"])
    assert out == "ok" and payloads == [None]


# --- parser and validation --------------------------------------------------------------------


def test_parse_valid_actions_and_mapping():
    got, drops = acts.parse_payload(
        '[{"name":"grow"},{"name":"shrink","args":{"step":0.3}},"reset",{"name":"dismiss","args":{}},'
        '{"name":"restore"},{"name":"dim","args":{"level":0.95,"fade_ms":800}},{"name":"LIGHTS"}]'
    )
    assert drops == []
    assert got == [
        {"type": "window_self", "op": "grow", "scale": 1.25, "intent": "grow"},
        {"type": "window_self", "op": "shrink", "scale": 0.7, "intent": "shrink"},
        {"type": "window_self", "op": "reset", "intent": "reset"},
        {"type": "dismiss_window", "intent": "dismiss"},
        {"type": "window_restore", "intent": "restore"},
        {"type": "dim", "level": 0.85, "fade_ms": 800, "intent": "dim"},  # capped like the core
        {"type": "clear_overlay", "intent": "lights"},
    ]
    assert {a["type"] for a in got} <= SPEECH_ALLOWED
    assert acts.parse_payload('{"name":"dim"}')[0] == [{"type": "dim", "level": 0.55, "fade_ms": 1200, "intent": "dim"}]
    assert acts.parse_payload('```json\n["lights"]\n```')[0][0]["intent"] == "lights"


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ('[{"name":"dim"', "malformed JSON"),
        ("", "empty block"),
        (None, "block too long"),
        ('[{"name":"crt_off"}]', "unknown action"),
        ('[{"name":"rm -rf"}]', "unknown action"),
        ('[{"type":"dim"}]', "unknown keys"),
        ('[{"name":"dim","args":{"level":1.5}}]', "outside"),
        ('[{"name":"dim","args":{"level":-0.1}}]', "outside"),
        ('[{"name":"dim","args":{"level":"0.5"}}]', "must be a number"),
        ('[{"name":"dim","args":{"level":true}}]', "must be a number"),
        ('[{"name":"dim","args":{"fade_ms":99999}}]', "outside"),
        ('[{"name":"grow","args":{"step":3}}]', "outside"),
        ('[{"name":"shrink","args":{"step":0}}]', "outside"),
        ('[{"name":"dismiss","args":{"window":"Finder"}}]', "unknown args"),
        ('[{"name":"grow","args":[1]}]', "args must be an object"),
        ("[42]", "not an object"),
    ],
)
def test_parse_rejects(payload, reason):
    got, drops = acts.parse_payload(payload)
    assert got == [] and len(drops) == 1 and reason in drops[0]


# --- turn: cap, dedupe, fallback, never both ---------------------------------------------------


def test_turn_caps_and_dedupes():
    turn, sent = make_turn("whatever")
    turn.on_payload('["grow","grow","dim","lights","dismiss"]')
    assert [a["intent"] for a in sent] == ["grow", "dim", "lights"]
    turn.on_payload('["dim","restore"]')  # a second block in the same turn: still capped
    assert len(sent) == 3
    assert turn.finish() is None and len(sent) == 3


def test_llm_action_suppresses_fallback():
    turn, sent = make_turn("make the window bigger")
    turn.on_payload('[{"name":"grow","args":{"step":0.1}}]')
    turn.finish()
    assert sent == [{"type": "window_self", "op": "grow", "scale": 1.1, "intent": "grow"}]


def test_fallback_runs_when_llm_emitted_nothing_or_only_invalid():
    turn, sent = make_turn("turn the brightness down")
    assert turn.finish()["intent"] == "dim"
    assert sent == [{"type": "dim", "level": 0.55, "fade_ms": 1200, "intent": "dim"}]
    turn, sent = make_turn("turn the brightness down")
    turn.on_payload('[{"name":"explode"}]')
    turn.finish()
    assert [a["intent"] for a in sent] == ["dim"]


def test_finish_is_idempotent_and_quiet_without_match():
    turn, sent = make_turn("tell me about Descartes")
    assert turn.finish() is None and turn.finish() is None and sent == []
    turn, sent = make_turn("dim the screen")
    turn.finish()
    turn.finish()
    assert len(sent) == 1


def test_proactive_turn_never_acts():
    turn, sent = make_turn("dim the screen", allow_actions=False)
    turn.on_payload('["dim"]')
    turn.finish()
    assert sent == []


def test_logs_reason_and_short_prefix_only():
    lines = []

    class Log:
        def warning(self, msg):
            lines.append(msg)

        def info(self, msg):
            lines.append(msg)

    old, acts.log = acts.log, Log()
    try:
        secret = "please dim it, my bank password is hunter2 and more private words"
        turn, _ = make_turn(secret)
        turn.on_payload('[{"name":"dim","args":{"level":9}}]')
    finally:
        acts.log = old
    assert any("outside" in line for line in lines)
    assert not any("hunter2" in line for line in lines)


# --- stream filter and agent install (fake OLV agent) -------------------------------------------


async def agen(events):
    for e in events:
        yield e


async def collect(stream):
    return [e async for e in stream]


def test_filter_stream_str_tokens_and_passthrough():
    turn, sent = make_turn("dim it please")
    token = acts._TURN.set(turn)
    try:
        tool_calls = [object()]
        events = ["[neutral] <a", 'ct>["dim"]</a', "ct>Hai.", tool_calls, "__API_NOT_SUPPORT_TOOLS__", " end <"]
        out = asyncio.run(collect(acts.filter_stream(agen(events))))
    finally:
        acts._TURN.reset(token)
    assert out == ["[neutral] ", "Hai.", tool_calls, "__API_NOT_SUPPORT_TOOLS__", " end ", "<"]
    assert [a["intent"] for a in sent] == ["dim"]


def test_filter_stream_claude_events():
    turn, sent = make_turn("x")
    token = acts._TURN.set(turn)
    try:
        events = [{"type": "text_delta", "text": "<act>[\"restore\"]"}, {"type": "text_delta", "text": "</act>Ok <"},
                  {"type": "message_stop"}]  # fmt: skip
        out = asyncio.run(collect(acts.filter_stream(agen(events))))
    finally:
        acts._TURN.reset(token)
    assert out == [{"type": "text_delta", "text": "Ok "}, {"type": "text_delta", "text": "<"}, {"type": "message_stop"}]
    assert [a["intent"] for a in sent] == ["restore"]


class FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks

    async def chat_completion(self, messages, system, tools=None):
        for c in self.chunks:
            await asyncio.sleep(0)
            yield c


class FakeAgent:
    """Mimics BasicMemoryAgent: `chat` is an instance attribute built from a closure that
    reads self._llm at call time, and the assembled reply goes into memory."""

    def __init__(self, chunks):
        self._llm = FakeLLM(chunks)
        self._memory = []
        self.chat = self._factory()

    def _factory(self):
        async def chat_with_memory(input_data):
            full = ""
            async for tok in self._llm.chat_completion([], "sys"):
                full += tok
                yield tok  # the real agent yields SentenceOutput built from these tokens
            self._memory.append({"role": "assistant", "content": full})

        return chat_with_memory


def batch(text, proactive=False):
    src = types.SimpleNamespace(value="input")
    return types.SimpleNamespace(texts=[types.SimpleNamespace(source=src, content=text)],
                                 metadata={"proactive_speak": True} if proactive else None)  # fmt: skip


def run_agent(chunks, text, proactive=False):
    sent = []
    agent = FakeAgent(chunks)
    assert acts.install_on_agent(agent, send=sent.append, runner=sync_runner)
    assert acts.install_on_agent(agent, send=sent.append, runner=sync_runner)  # idempotent
    out = asyncio.run(collect(agent.chat(batch(text, proactive))))
    return "".join(out), agent._memory, sent


LLM_CHUNKS = ['<act>[{"na', 'me":"dismiss"}]</a', "ct>\n[neutral] ", "OK. ||EN|| Fine, ", "I'll move it."]


def test_agent_llm_action_clean_text_and_memory():
    text, memory, sent = run_agent(LLM_CHUNKS, "get that window out of my way")
    assert text == "[neutral] OK. ||EN|| Fine, I'll move it."
    assert memory == [{"role": "assistant", "content": text}]
    assert sent == [{"type": "dismiss_window", "intent": "dismiss"}]  # once: no keyword fallback


def test_agent_fallback_when_llm_forgets_the_tag():
    _, _, sent = run_agent(["[neutral] ", "OK."], "get that window out of my way")
    assert sent == [{"type": "dismiss_window", "intent": "dismiss"}]


def test_agent_proactive_strips_but_never_acts():
    text, _, sent = run_agent(LLM_CHUNKS, "dim the screen", proactive=True)
    assert "<act" not in text and "dismiss" not in text and sent == []


def test_agent_interrupted_turn_still_finishes():
    sent = []
    agent = FakeAgent(["[neutral] a", "b", "c"])
    acts.install_on_agent(agent, send=sent.append, runner=sync_runner)

    async def first_only():
        gen = agent.chat(batch("dim the screen"))
        await gen.__anext__()
        await gen.aclose()  # OLV cancels the turn when the user interrupts

    asyncio.run(first_only())
    assert [a["intent"] for a in sent] == ["dim"]
    assert acts.current_turn() is None


def test_install_skips_agents_without_llm():
    assert not acts.install_on_agent(types.SimpleNamespace(chat=lambda x: x))


# --- bridge wiring (fake OLV modules) -----------------------------------------------------------


def test_bridge_installs_on_existing_and_future_agents(monkeypatch):
    bridge = _load("amadeus_bridge_for_actions", "amadeus_bridge.py")
    loguru = types.ModuleType("loguru")
    loguru.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    class AgentFactory:
        @staticmethod
        def create_agent(*args, **kwargs):
            return FakeAgent(["hi"])

    factory_mod = types.ModuleType("src.open_llm_vtuber.agent.agent_factory")
    factory_mod.AgentFactory = AgentFactory
    for name, mod in {"loguru": loguru, "src.open_llm_vtuber.agent.agent_factory": factory_mod,
                      "src": types.ModuleType("src"), "src.open_llm_vtuber": types.ModuleType("src.open_llm_vtuber"),
                      "src.open_llm_vtuber.agent": types.ModuleType("src.open_llm_vtuber.agent")}.items():  # fmt: skip
        monkeypatch.setitem(sys.modules, name, mod)
    sys.modules["src.open_llm_vtuber.agent"].agent_factory = factory_mod
    import llm_actions

    monkeypatch.setattr(llm_actions, "log", llm_actions.log)

    assert bridge.install_llm_actions(types.SimpleNamespace(agent_engine=None)) is False
    later = AgentFactory.create_agent()
    assert getattr(later.chat, "_amadeus_act", False) and bridge.LLM_ACTIONS["active"]
    existing = FakeAgent(["x"])
    assert bridge.install_llm_actions(types.SimpleNamespace(agent_engine=existing))
    assert getattr(existing._llm.chat_completion, "_amadeus_act", False)
    bridge.install_llm_actions(None)  # second call does not double-wrap the factory
    assert getattr(AgentFactory.create_agent, "_amadeus_act", False)


# --- core side: whitelist route and late-night lights-out -----------------------------------------


class HubPoster:
    """Routes the sender's POSTs to the real core handlers (no network)."""

    def __init__(self, rig):
        self.route = speech_action_route(rig.dispatcher)
        self.policy = rig.policy
        self.calls = []

    def __call__(self, url, body, timeout_s):
        self.calls.append(url)
        if url.endswith("/intent/action"):
            return self.route(body)[0]
        if url.endswith("/lights/snooze"):
            return self.policy.snooze(body)[0]
        return 404


def send_via(poster):
    return lambda action: intent.send_intent(action, poster=poster)


def test_llm_actions_pass_core_speech_whitelist(tmp_path):
    rig = Rig(tmp_path, FakeClock(at(2, 14, 0)))
    poster = HubPoster(rig)
    turn = acts.Turn("x", send=send_via(poster), runner=sync_runner)
    turn.on_payload('["shrink",{"name":"dim","args":{"level":0.4}},"dismiss"]')
    assert rig.target.kinds == ["window_self", "dim", "dismiss_window"]
    rows = [json.loads(line) for line in (tmp_path / "actions.jsonl").read_text().splitlines()]
    assert {r["source"] for r in rows} == {"speech"}


def test_late_night_dim_still_runs_and_llm_lights_snoozes_it(tmp_path):
    clock = FakeClock(at(2, 1, 0))
    rig = Rig(tmp_path, clock)
    assert rig.policy.tick()  # auto-dim nudge is due at night
    rig2 = Rig(tmp_path / "b", clock)
    turn = acts.Turn("turn the lights back on", send=send_via(HubPoster(rig2)), runner=sync_runner)
    turn.on_payload('[{"name":"lights"}]')
    turn.finish()
    assert rig2.target.kinds == ["clear_overlay", "clear_overlay"]  # the action, then the snooze clear
    assert rig2.policy.tick() == []  # snoozed: no nudge
    assert rig2.ledger.snoozed(clock.now()) and not rig2.ledger.snoozed(clock.now() + timedelta(minutes=61))


def test_keyword_fallback_lights_also_snoozes(tmp_path):
    clock = FakeClock(at(2, 1, 0))
    rig = Rig(tmp_path, clock)
    poster = HubPoster(rig)
    turn = acts.Turn(z("5f00 706f"), send=send_via(poster), runner=sync_runner)  # "turn on the light"
    assert turn.finish()["intent"] == "lights"
    assert poster.calls == ["http://127.0.0.1:12394/intent/action", "http://127.0.0.1:12394/lights/snooze"]
    assert rig.policy.tick() == []
