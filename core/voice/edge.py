"""The neural voices of Microsoft Edge (its "read aloud"): free, no key, online. Standard library only.

The text goes over a WebSocket to speech.platform.bing.com and comes back as MP3, which macOS turns into PCM. The service is
the browser's and not a documented API: it can refuse at any time, so every wait here is short, and after a failure `ready()`
is False for a minute, which lets the next voice of the chain (core/voice/router.py) speak at once.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import os
import queue
import re
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from html import escape
from pathlib import Path
from typing import Any

from core.voice.edge_token import CLIENT_TOKEN, sec_ms_gec
from core.voice.tts import MAX_TEXT, Audio, TTSError, wav_info

HOST = "speech.platform.bing.com"
PATH = "/consumer/speech/synthesize/readaloud/edge/v1"
BROWSER = "143.0.3650.75"
SAMPLE_RATE = 24000
FORMAT = "audio-24khz-48kbitrate-mono-mp3"
PIECE = 1000              # characters in one request: the service takes about 4 KB
MAX_MP3 = 8_000_000
# one calm female voice for each language
VOICES = {"zh": "zh-CN-XiaoxiaoNeural", "en": "en-US-JennyNeural", "ja": "ja-JP-NanamiNeural"}
# absolute paths: an app opened from the Dock has a short PATH. afconvert is part of macOS
AFCONVERT = "/usr/bin/afconvert"
FFMPEG = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


class Refused(TTSError):
    """The service did not open the WebSocket. `date` = its clock (Unix time), when it told."""

    def __init__(self, status: int, date: float | None) -> None:
        super().__init__(f"edge: HTTP {status}")
        self.status, self.date = status, date


def spoken_language(text: str, language: str | None = None) -> str:
    """The language to read `text` in: the voice language, unless the text is clearly in another one. A foreign term or a
    few ideographs in a sentence do not change the voice."""
    from core.language import _HAN, code_of, detect

    seen, want = detect(text), code_of(language)
    if seen is None or want is None or seen == want:
        return want or seen or "en"
    if seen == "en":
        return seen if len(re.findall(r"[A-Za-z]{2,}", text)) >= 3 else want
    if seen == "zh" and want == "ja":       # a short line without kana may be Japanese
        return seen if len(_HAN.findall(text)) >= 6 else want
    return seen


class _Socket:
    """The client side of one WebSocket (RFC 6455): text out, whole messages in."""

    def __init__(self, connect_s: float, stall_s: float, skew_s: float) -> None:
        self.conn = http.client.HTTPSConnection(HOST, timeout=connect_s, context=ssl.create_default_context())
        try:
            self._open(skew_s)
            self.conn.sock.settimeout(stall_s)
        except BaseException:
            self.close()
            raise

    def _open(self, skew_s: float) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        major = BROWSER.split(".")[0]
        self.conn.request("GET", f"{PATH}?TrustedClientToken={CLIENT_TOKEN}&ConnectionId={uuid.uuid4().hex}"
                          f"&Sec-MS-GEC={sec_ms_gec(time.time() + skew_s)}&Sec-MS-GEC-Version=2-{BROWSER}", headers={
            "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": key,
            "Origin": "chrome-extension://jdiccldimpdaibmpdkjnbmckianbfold", "Pragma": "no-cache", "Cache-Control": "no-cache",
            "User-Agent": f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0"
                          f" Safari/537.36 Edg/{major}.0.0.0",
            "Accept-Language": "en-US,en;q=0.9", "Cookie": f"muid={secrets.token_hex(16).upper()};"})  # fmt: skip
        resp = self.conn.getresponse()
        if resp.status != 101:
            try:
                date = parsedate_to_datetime(resp.getheader("Date") or "").timestamp()
            except ValueError:
                date = None
            raise Refused(resp.status, date)
        accept = hashlib.sha1(f"{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".encode(), usedforsecurity=False).digest()
        if resp.getheader("Sec-WebSocket-Accept") != base64.b64encode(accept).decode():
            raise TTSError("edge: not a WebSocket")
        self.read = resp.fp.read        # buffered: it may hold the first frame already

    def send(self, data: bytes, opcode: int = 1) -> None:
        n, mask = len(data), os.urandom(4)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + n.to_bytes(2, "big") if n < 65536 else b"\xff" + n.to_bytes(8, "big")
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.conn.sock.sendall(bytes([0x80 | opcode]) + size + mask + body)

    def _exactly(self, n: int) -> bytes:
        data = self.read(n)
        if len(data) != n:
            raise TTSError("edge: the connection closed early")
        return data

    def receive(self) -> tuple[bool, bytes]:
        """(is it binary?, the message)."""
        kind, message = 0, b""
        while True:
            head, size = self._exactly(2)
            opcode, n = head & 15, size & 127
            if n > 125:
                n = int.from_bytes(self._exactly(2 if n == 126 else 8), "big")
            if size & 128 or n > MAX_MP3:
                raise TTSError("edge: bad frame")
            data = self._exactly(n)
            if opcode == 8:
                raise TTSError(f"edge: closed by the service ({int.from_bytes(data[:2], 'big')})")
            if opcode == 9:
                self.send(data, 10)
            elif opcode < 3:
                kind, message = opcode or kind, message + data
                if head & 128:
                    return kind == 2, message

    def close(self) -> None:
        self.conn.close()


def _headers(raw: bytes) -> dict[str, str]:
    pairs = (line.partition(":") for line in raw.decode("utf-8", "replace").split("\r\n"))
    return {k.strip().lower(): v.strip() for k, _, v in pairs}


def fetch_mp3(text: str, voice: str, *, connect_s: float = 4.0, stall_s: float = 5.0, skew_s: float = 0.0) -> bytes:
    """One request. Raises TTSError or OSError; audio that stops before the end is an error too."""
    ws = _Socket(connect_s, stall_s, skew_s)
    try:
        now = time.strftime("%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)", time.gmtime())
        ws.send((f"X-Timestamp:{now}\r\nContent-Type:application/json; charset=utf-8\r\nPath:speech.config\r\n\r\n"
                 '{"context":{"synthesis":{"audio":{"metadataoptions":{"sentenceBoundaryEnabled":"false",'
                 f'"wordBoundaryEnabled":"false"}},"outputFormat":"{FORMAT}"}}}}}}}}\r\n').encode())  # fmt: skip
        ws.send((f"X-RequestId:{uuid.uuid4().hex}\r\nContent-Type:application/ssml+xml\r\nX-Timestamp:{now}Z\r\nPath:ssml\r\n\r\n"
                 f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{voice[:5]}'><voice name='{voice}'>"
                 f"{escape(_CONTROL.sub(' ', text))}</voice></speak>").encode())  # fmt: skip
        out = bytearray()
        while True:
            binary, message = ws.receive()
            if not binary:
                if _headers(message.partition(b"\r\n\r\n")[0]).get("path") == "turn.end":
                    return bytes(out)
                continue
            at = 2 + int.from_bytes(message[:2], "big")
            if _headers(message[2:at]).get("path") == "audio":
                out += message[at:]
            if len(out) > MAX_MP3:
                raise TTSError("edge: too much audio")
    finally:
        ws.close()


def mp3_to_wav(mp3: bytes, *, run: Any = subprocess.run, timeout_s: float = 8.0) -> bytes:
    """16-bit mono WAV at SAMPLE_RATE, by afconvert of macOS, else ffmpeg."""
    why = "no decoder"
    with tempfile.TemporaryDirectory(prefix="edge-") as d:
        src, out = Path(d) / "a.mp3", Path(d) / "a.wav"
        src.write_bytes(mp3)
        for args in ([AFCONVERT, "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", str(src), str(out)],
                     *([f, "-nostdin", "-v", "error", "-y", "-i", str(src), "-ac", "1", "-ar", str(SAMPLE_RATE),
                        "-c:a", "pcm_s16le", str(out)] for f in FFMPEG)):  # fmt: skip
            if not Path(args[0]).exists():
                continue
            try:
                done = run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout_s)
            except (OSError, subprocess.SubprocessError) as exc:
                why = f"{Path(args[0]).name}: {type(exc).__name__}"
                continue
            if done.returncode == 0 and out.is_file():
                return out.read_bytes()
            why = f"{Path(args[0]).name}: exit {done.returncode}"
    raise TTSError(f"edge: MP3 not decoded ({why})")


def _within(fn: Callable[[], bytes], seconds: float) -> bytes:
    """The result of `fn`, or TTSError after `seconds`. A name lookup has no timeout of its own, so `fn` runs aside."""
    box: queue.SimpleQueue[Any] = queue.SimpleQueue()

    def run() -> None:
        try:
            box.put(fn())
        except Exception as exc:  # noqa: BLE001 - raised below
            box.put(exc)

    threading.Thread(target=run, daemon=True, name="edge-tts").start()
    try:
        got = box.get(timeout=max(0.01, seconds))
    except queue.Empty:
        raise TTSError("edge: timeout") from None
    if isinstance(got, TTSError):
        raise got
    if isinstance(got, Exception):
        raise TTSError(f"edge: {type(got).__name__}") from None
    return got


class EdgeTTS:
    name = "edge"
    sample_rate = SAMPLE_RATE

    def __init__(self, voices: dict[str, str] | None = None, *, timeout_s: float = 8.0, rest_s: float = 60.0,
                 fetch: Callable[..., bytes] = fetch_mp3, decode: Callable[[bytes], bytes] = mp3_to_wav,
                 now: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.voices = VOICES if voices is None else voices
        self.timeout_s, self.rest_s, self.fetch, self.decode, self.now = timeout_s, rest_s, fetch, decode, now
        self._skew = 0.0              # the clock of the service less ours: the token depends on the time
        self._rest_until: float | None = None

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "voices": dict(self.voices), "sample_rate": self.sample_rate, "ready": self.ready()}

    def ready(self) -> bool:
        return self._rest_until is None or self.now() >= self._rest_until

    def _ask(self, text: str, voice: str) -> bytes:
        try:
            return self.fetch(text, voice, skew_s=self._skew)
        except Refused as exc:
            if exc.status != 403 or exc.date is None:
                raise
            self._skew = exc.date - time.time()
            return self.fetch(text, voice, skew_s=self._skew)

    def synth(self, text: str, language: str | None = None) -> Audio:
        text = text[:MAX_TEXT].strip()
        voice = self.voices[spoken_language(text, language)]
        pieces = re.findall(rf".{{1,{PIECE}}}(?=\s|$)|.{{1,{PIECE}}}", text, re.S)
        try:       # a long text gets a little more time; a silent connection is given up sooner (stall_s)
            mp3 = _within(lambda: b"".join(self._ask(p, voice) for p in pieces if p.strip()), self.timeout_s + len(text) / 100)
        except TTSError:
            self._rest_until = self.now() + self.rest_s
            raise
        self._rest_until = None
        if not mp3:
            raise TTSError("edge: no audio for this text")
        wav = self.decode(mp3)
        rate, seconds = wav_info(wav)
        return Audio(wav, rate, seconds)
