"""BRIEF-D checks of the patched Freefall brain. Not collected by the core suite (the core venv has no Pillow / httpx):
tests/test_brief_d.py runs this file with Freefall's own Python. Offline: every model, screen and client is a fake."""

import asyncio
import json
import random
from io import BytesIO

import httpx
import pytest
from PIL import Image, ImageDraw

from freefall import amadeus_hook, amadeus_opt
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.amadeus_opt import CROP, FULL, LOW, Optimizer, Options
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import NORM1000, PIXELS, Command, LineParser, Rejected
from freefall.decide.fake import FakeDecider
from freefall.providers.base import Message, ProviderError
from freefall.providers.fake import FakeProvider
from freefall.providers.openrouter import OpenRouterProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import Frame

W, H = 1280, 832
ALL = {"delta": True, "batch": True, "caching": True, "settle_ms": 60}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(amadeus_hook.ENV_URL, "http://127.0.0.1:9/hook")  # nothing listens: events are dropped
    monkeypatch.setenv(amadeus_opt.ENV_OPT, json.dumps(ALL))
    monkeypatch.setattr(amadeus_opt, "_refused", set())
    monkeypatch.setattr(amadeus_hook, "carded", False)


def screen(marks=(), size=(W, H), base="white"):
    """A screen with some fixed texture and `marks`: (x, y, half side, colour) squares."""
    im = Image.new("RGB", size, base)
    d = ImageDraw.Draw(im)
    rnd = random.Random(7)
    for _ in range(120):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        d.rectangle((x, y, x + 30, y + 12), fill=(rnd.randrange(255),) * 3)
    for x, y, r, c in marks:
        d.rectangle((x - r, y - r, x + r, y + r), fill=c)
    b = BytesIO()
    im.save(b, "JPEG", quality=70)
    return b.getvalue()


def frame(marks=(), t=0.0, size=(W, H), **meta):
    return Frame(screen(marks, size), *size, t, meta=meta)


def second(prev, cur, *, acted=True, points=(), app="A", opt=None, **kw):
    o = Optimizer(opt or Options(delta=True))
    assert o.view(prev, app="A").kind == FULL
    o._acted, o._points = acted, list(points)
    return o, o.view(cur, app=app, **kw)


# ------------------------------------------------------------------------------------------------- the crop
def test_first_turn_is_a_full_frame_then_a_local_change_is_a_crop():
    _o, v = second(frame(), frame([(900, 600, 20, "red")]))
    assert v.kind == CROP and v.area <= 0.45
    x0, y0, x1, y1 = v.box
    assert x0 <= 880 - 48 and x1 >= 920 + 48 and y0 <= 580 - 48 and y1 >= 620 + 48  # padded
    assert (v.shown.width, v.shown.height) == (x1 - x0, y1 - y0) == Image.open(BytesIO(v.shown.jpeg)).size
    assert [i.label for i in v.images] == ["overview", "crop"] and max(v.images[0].width, v.images[0].height) == 512
    assert f"from {x0} {y0} to {x1} {y1} of the 1280x832" in v.note and "own coordinates" in v.note


@pytest.mark.parametrize("at", [(5, 5), (1275, 5), (5, 827), (1275, 827), (640, 416), (333, 700)])
def test_every_pixel_of_a_crop_maps_back_exactly(at):
    """The red square drawn on the screen is found in the crop image, clicked there, and hit on the screen."""
    _o, v = second(frame(), frame([(*at, 12, (255, 0, 0))]))
    assert v.kind == CROP
    im = Image.open(BytesIO(v.shown.jpeg)).convert("RGB")
    red = [(x, y) for x in range(im.width) for y in range(im.height)
           if (p := im.getpixel((x, y)))[0] > 200 and p[1] < 70 and p[2] < 70]
    cx = (min(x for x, _ in red) + max(x for x, _ in red)) // 2
    cy = (min(y for _, y in red) + max(y for _, y in red)) // 2
    (cmd,) = LineParser(width=v.shown.width, height=v.shown.height).feed(f"click {cx} {cy}\n")
    out = v.map(cmd, PIXELS)
    visible = (max(0, at[0] - 12) + min(W - 1, at[0] + 12)) // 2, (max(0, at[1] - 12) + min(H - 1, at[1] + 12)) // 2
    assert abs(out.args["x"] - visible[0]) <= 2 and abs(out.args["y"] - visible[1]) <= 2
    assert (out.args["x"], out.args["y"]) == (cx + v.box[0], cy + v.box[1])
    assert out.raw == f"click {out.args['x']} {out.args['y']}"  # the line the client gets


def test_frame_pixels_to_screen_points_with_an_offset_display():
    """Crop pixels -> frame pixels -> points: a 1512x982 pt display at (200, -100), captured at 1280x832 px."""
    _o, v = second(frame(display=1), frame([(900, 600, 20, "red")], display=1))
    (cmd,) = LineParser(width=v.shown.width, height=v.shown.height).feed("click 100 80\n")
    out = v.map(cmd, PIXELS)
    shows = {1: {"origin": [200, -100], "width_pt": 1512, "height_pt": 982}}
    px, py = amadeus_hook.screen_point(out.args["x"], out.args["y"], v.frame, shows)
    assert px == round(200 + (v.box[0] + 100) * 1512 / 1280, 1)
    assert py == round(-100 + (v.box[1] + 80) * 982 / 832, 1)


def test_grid_models_and_every_pointer_line():
    _o, v = second(frame(), frame([(900, 600, 20, "red")]))
    x0, y0, w, h = v.box[0], v.box[1], v.shown.width, v.shown.height
    p = LineParser(width=w, height=h, space=NORM1000)
    (cmd,) = p.feed("click 500 500\n")
    out = v.map(cmd, NORM1000)
    assert (out.args["x"], out.args["y"]) == (x0 + w // 2, y0 + h // 2)
    sx, sy = (int(n) for n in out.as_written.split()[1:3])  # history is on the whole-screen grid
    assert abs(sx * W / 1000 - out.args["x"]) <= 1 and abs(sy * H / 1000 - out.args["y"]) <= 1
    p = LineParser(width=w, height=h)
    got = [v.map(c, PIXELS).raw for c in p.feed("drag 1 2 30 40\nscroll 10 20 0 300\ninspect 5 6 70 80\ndouble 3 4\n"
                                                "copy 9 9 50 50\nmove 0 0\ntype \"a\"\npress return\n")]
    assert got == [f"drag {x0 + 1} {y0 + 2} {x0 + 30} {y0 + 40}", f"scroll {x0 + 10} {y0 + 20} 0 300",
                   f"inspect {x0 + 5} {y0 + 6} 70 80", f"double {x0 + 3} {y0 + 4}", f"copy {x0 + 9} {y0 + 9} 50 50",
                   f"move {x0} {y0}", 'type "a"', "press return"]
    assert isinstance(p.feed(f"click {w} 10\n")[0], Rejected)  # outside the crop: never guessed


@pytest.mark.parametrize("why,prev,cur,kw", [
    ("large change", {}, {"base": "black"}, {}),
    ("window changed", {}, {}, {"app": "B"}),
    ("window changed", {"windows": 1}, {"windows": 2}, {}),
    ("window changed", {"display": 1}, {"display": 2}, {}),
    ("no effect", {}, {}, {}),
    ("asked", {}, {}, {"force": "asked"}),
    ("feedback", {}, {}, {"force": "feedback"}),
])
def test_full_frame_fallbacks(why, prev, cur, kw):
    base = cur.pop("base", None)
    f = Frame(screen(base="black"), W, H, 0.0) if base else frame([] if why == "no effect" else [(900, 600, 20, "red")], **cur)
    _o, v = second(frame(**prev), f, **kw)
    assert (v.kind, v.why, len(v.images)) == (FULL, why, 1) and v.shown is f and not v.note


def test_other_frame_size_is_a_full_frame():
    assert second(frame(), frame(size=(1280, 720)))[1].kind == FULL


def test_the_place_just_clicked_is_always_in_the_picture():
    """A click that did nothing while a clock ticked far away must not show the clock."""
    clock = [(1200, 20, 8, "red")]
    _o, v = second(frame(), frame(clock), points=[(100, 700)])
    assert v.kind == FULL
    _o, v = second(frame(), frame([(300, 500, 60, "blue"), *clock]), points=[(300, 500)])
    assert v.kind == CROP and v.box[2] < 1000 and "small also changed elsewhere" in v.note


def test_no_change_after_only_waiting_is_a_cheap_picture_once():
    f = frame()
    o, v = second(f, f, acted=False)
    assert v.kind == LOW and max(v.shown.width, v.shown.height) == 512 and len(v.images) == 1
    assert isinstance(v.map(Command("click", {"x": 1, "y": 1, "button": "left", "count": 1}, "click 1 1"), PIXELS), Rejected)
    assert v.map(Command("press", {"keys": ["return"]}, "press return"), PIXELS).raw == "press return"
    assert o.view(f, app="A").kind == FULL  # repeated no change


def test_refresh_and_backing_off_after_crops_that_were_not_enough():
    o = Optimizer(Options(delta=True, refresh_turns=2))
    kinds = []
    for i in range(7):
        kinds.append(o.view(frame([(900, 600, 10 + 3 * i, "red")]), app="A").kind)
        o._acted = True
    assert kinds == [FULL, CROP, CROP, FULL, CROP, CROP, FULL]
    o = Optimizer(Options(delta=True))
    o.view(frame(), app="A")
    o.view(frame([(900, 600, 10, "red")]), app="A")
    assert o.end_turn(False) is True
    kinds = [o.view(frame([(900, 600, 14 + 3 * i, "red")]), app="A").kind for i in range(3)]
    assert kinds == [FULL, FULL, CROP]


# ------------------------------------------------------------------------------------------- whole brain runs
class Model(FakeProvider):
    def __init__(self, scripts, space=PIXELS):
        super().__init__(script=scripts, chunk=9)
        self.coordinate_space = space
        self.seen = []

    def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.seen.append((messages, list(images)))
        return super().stream(messages, images=images, tools=tools, max_tokens=max_tokens)


class Sink(Executor):
    """Runs nothing; `react(cmd)` may push a new frame, as the client would."""

    def __init__(self, clock, ks, react):
        super().__init__(DryRunBackend(), clock, ks)
        self.react, self.ran = react, []

    async def execute(self, cmd, frame):
        res = await super().execute(cmd, frame)
        self.ran.append(cmd.raw)
        out = self.react(cmd)
        if isinstance(out, str):
            res.error = out
        return res


class B(Brain):
    app = "A"
    stops_on_refused_line = False

    def frontmost_app(self):
        return self.app


def run(scripts, react=lambda cmd: None, first=None, turns=6):
    clock, ring, ks = SessionClock(), FrameRing(), KillSwitch()
    ring.push(Frame(first or screen(), W, H, clock.now()))
    model, sink = Model(scripts), Sink(clock, ks, react)
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    b = B(provider=model, decider=decider, ring=ring, executor=sink, gate=SafetyGate(decider), clock=clock, killswitch=ks,
          config=BrainConfig(max_turns=turns), printer=lambda m: None)
    sink.brain = b
    b.show = lambda marks=(), **k: ring.push(Frame(screen(marks, **k), W, H, clock.now()))
    react.__globals__["BRAIN"] = b
    return b, model, sink, asyncio.run(b.run("do it"))


def test_run_clicks_through_a_crop_on_the_right_place():
    def react(cmd):
        if cmd.raw == "click 900 600":
            BRAIN.show([(900, 600, 20, "red")])  # noqa: F821

    _b, m, s, r = run(["click 900 600\n", "click 200 150\n", 'done "ok"\n'], react)
    assert r.status == "done"
    assert len(m.seen[0][1]) == 1 and m.seen[0][1][0].width == W
    over, crop = m.seen[1][1]
    x, y = (int(v) for v in s.ran[1].split()[1:3])
    assert crop.width < W and s.ran[1] != "click 200 150"
    note = m.seen[1][0][1].content
    assert f"from {x - 200} {y - 150} to" in note and f"Screenshot: {crop.width}x{crop.height} px" in note
    assert "Earlier commands are listed in whole-screen coordinates" in note and "click 900 600" in note
    assert f"click {x} {y}" in m.seen[2][0][1].content  # history in whole-screen pixels


def test_a_target_outside_the_crop_runs_nothing_after_it_and_gets_the_whole_screen():
    def react(cmd):
        BRAIN.show([(900, 600, 20, "red")])  # noqa: F821

    _b, m, s, _r = run(["click 900 600\n", 'click 1200 20\ntype "x"\ndone "ok"\n', 'done "ok"\n'], react)
    assert s.ran[:1] == ["click 900 600"] and not any("type" in x for x in s.ran)
    assert len(m.seen) == 3 and [i.width for i in m.seen[2][1]] == [W]


def test_batch_runs_in_order_and_the_fifth_step_waits():
    lines = "click 100 100\ntype \"a\"\npress tab\ntype \"b\"\npress return\ndone \"ok\"\n"
    b, m, s, r = run([lines, 'done "ok"\n'])
    acts = [x for x in s.ran if not x.startswith("done")]
    assert acts == ["click 100 100", 'type "a"', "press tab", 'type "b"']
    assert r.status == "done" and len(m.seen) == 2  # the first `done` was planned on the fifth step
    assert "press return (not run: at most 4 steps per turn)" in m.seen[1][0][1].content
    assert "2 to 4 acting lines in one turn" in m.seen[0][0][0].content and "at most 6" not in m.seen[0][0][0].content


@pytest.mark.parametrize("why,do", [
    ("the user was just asked to confirm", lambda b: setattr(amadeus_hook, "carded", True)),
    ("another app came to the front", lambda b: setattr(b, "app", "B")),
    ("the next target changed", lambda b: b.show([(400, 400, 20, "red")])),
    ("a large part of the screen changed", lambda b: b.show(base="black")),
])
def test_batch_stops_early(why, do):
    def react(cmd):
        if cmd.raw == "click 100 100":
            do(BRAIN)  # noqa: F821

    b, m, s, _r = run(['click 100 100\nclick 400 400\ntype "x"\ndone "ok"\n', 'done "ok"\n'], react)
    assert [x for x in s.ran if not x.startswith("done")] == ["click 100 100"]
    assert f"(not run: {why})" in m.seen[1][0][1].content


def test_a_done_right_after_a_confirmed_step_still_counts():
    def react(cmd):
        amadeus_hook.carded = cmd.verb == "click"

    _b, m, _s, r = run(['click 100 100\ndone "ok"\n'], react)
    assert r.status == "done" and len(m.seen) == 1


def test_batch_stops_when_a_window_opens_or_a_line_is_rejected():
    clock, ring, ks = SessionClock(), FrameRing(), KillSwitch()
    f = frame(windows=1)
    ring.push(f)
    o = Optimizer(Options(batch=True, settle_ms=0))
    b = type("X", (), dict(ring=ring, killswitch=ks, interrupted=asyncio.Event(), _last_dispatch_t=None,
                           frontmost_app=lambda self: "A"))()
    o.start_batch(f, "A")
    o.steps = 1
    ring.push(frame(windows=2, t=clock.now()))
    press = Command("press", {"keys": ["return"]}, "press return")
    assert asyncio.run(o.before(press, b, f)) == "a window opened or closed"
    _b, m, s, _r = run(['click 5000 5000\npress return\n', 'done "ok"\n'])
    assert not any("press" in x for x in s.ran)


def test_open_may_bring_its_app_forward_and_held_input_is_always_let_go():
    def react(cmd):
        if cmd.verb == "open":
            BRAIN.app = "Notes"  # noqa: F821
            BRAIN.show(base="black")  # noqa: F821

    _b, _m, s, _r = run(['open "Notes"\npress cmd+n\ntype "x"\n', 'done "ok"\n'], react)
    assert s.ran[:3] == ['open "Notes"', "press cmd+n", 'type "x"']

    _b, _m, s, _r = run(["press a\npress b\npress c\nmove 50 50\nhold mouse\nmove 90 90\nrelease mouse\npress d\n",
                         'done "ok"\n'])
    assert s.ran[:7] == ["press a", "press b", "press c", "move 50 50", "hold mouse", "move 90 90", "release mouse"]
    assert "press d" not in s.ran


def test_switches_off_is_upstream(monkeypatch):
    monkeypatch.setenv(amadeus_opt.ENV_OPT, "{}")
    assert amadeus_opt.options() == Options()

    def react(cmd):
        BRAIN.show([(900, 600, 20, "red")])  # noqa: F821

    six = "".join(f"press {k}\n" for k in "abcdef")
    _b, m, s, _r = run([six, 'done "ok"\n'], react)
    assert len([x for x in s.ran if x.startswith("press")]) == 6
    assert [i.width for i in m.seen[1][1]] == [W] and "at most 6" in m.seen[0][0][0].content
    monkeypatch.setenv(amadeus_opt.ENV_OPT, json.dumps(ALL))
    monkeypatch.delenv(amadeus_hook.ENV_URL)
    assert amadeus_opt.options() == Options()  # never without the Amadeus hook


# --------------------------------------------------------------------------------------------- prompt caching
def router(monkeypatch, refuse=lambda body: None, usage=None):
    sent, fired = [], []

    def handler(req):
        body = json.loads(req.content)
        sent.append(body)
        if (code := refuse(body)) is not None:
            return httpx.Response(code, json={"error": {"message": "no"}})
        u = usage or {"prompt_tokens": 2800, "completion_tokens": 9,
                      "prompt_tokens_details": {"cached_tokens": 1536, "cache_write_tokens": 0}}
        ev = [{"choices": [{"delta": {"content": "wait 1\n"}}]}, {"choices": [], "usage": u}]
        return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in ev) + "data: [DONE]\n\n")

    from freefall.providers import _http

    monkeypatch.setattr(_http, "client", lambda *_a: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(amadeus_hook, "fire", lambda kind, p: fired.append((kind, p)))
    return sent, fired


def ask(model="some/model"):
    p = OpenRouterProvider(model, "k", "https://example.invalid/api/v1")

    async def go():
        return [c async for c in p.stream([Message("system", "rules"), Message("user", "task")], images=[frame()])]

    return asyncio.run(go())


def marked(body):
    return "cache_control" in json.dumps(body)


def test_marker_is_on_the_system_prompt_only_and_counts_are_reported(monkeypatch):
    sent, fired = router(monkeypatch)
    assert ask() == ["wait 1\n"]
    assert sent[0]["messages"][0]["content"] == [{"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}}]
    assert not marked(sent[0]["messages"][1:])
    (kind, u), = fired
    assert kind == "usage" and (u["input"], u["cached"], u["cache_write"]) == (2800, 1536, 0)


def test_a_model_that_refuses_the_marker_is_asked_once_more_and_remembered(monkeypatch):
    sent, _f = router(monkeypatch, refuse=lambda b: 400 if marked(b) else None)
    assert ask() == ["wait 1\n"] and [marked(b) for b in sent] == [True, False]
    ask()
    assert [marked(b) for b in sent] == [True, False, False]
    ask("other/model")
    assert marked(sent[3])


@pytest.mark.parametrize("code,calls", [(400, 2), (402, 1), (429, 1), (500, 1)])
def test_other_errors_are_raised_and_never_blamed_on_the_marker(monkeypatch, code, calls):
    sent, _f = router(monkeypatch, refuse=lambda b: code)
    with pytest.raises(ProviderError):
        ask()
    assert len(sent) == calls and not amadeus_opt._refused


def test_caching_off_and_unknown_counts(monkeypatch):
    monkeypatch.setenv(amadeus_opt.ENV_OPT, json.dumps({**ALL, "caching": False}))
    sent, fired = router(monkeypatch, usage={"prompt_tokens": 5, "completion_tokens": 1})
    ask()
    assert sent[0]["messages"][0]["content"] == "rules" and "cached" not in fired[0][1]
    assert amadeus_opt.cache_counts({"cache_read_input_tokens": 7, "cache_creation_input_tokens": 3}) == {
        "cached": 7, "cache_write": 3}


@pytest.mark.parametrize("vendor,caching,moved", [("openrouter", True, True), ("openrouter", False, False),
                                                  ("other", True, False)])
def test_the_stable_prefix_is_the_same_every_turn(monkeypatch, vendor, caching, moved):
    monkeypatch.setenv(amadeus_opt.ENV_OPT, json.dumps({**ALL, "caching": caching}))
    monkeypatch.setattr(Model, "vendor", vendor, raising=False)

    def react(cmd):
        BRAIN.show([(900, 600, 20, "red")])  # noqa: F821

    _b, m, _s, _r = run(["click 900 600\n", "press tab\n", 'done "ok"\n'], react)
    systems, users = [c[0][0].content for c in m.seen], [c[0][1].content for c in m.seen]
    assert len(systems) >= 2 and len(set(systems)) == 1
    assert ("Task: do it" in systems[0]) is moved and ("Task: do it" in users[0]) is not moved
    if moved:
        assert "Partial screenshot (the last image): " in users[1] and "own coordinates" not in users[1]
        assert "own coordinates" in systems[0]


def test_switches_off_asks_nothing_extra_of_the_client(monkeypatch):
    monkeypatch.delenv(amadeus_opt.ENV_OPT)
    assert not Optimizer().active and Optimizer(Options(batch=True)).active
