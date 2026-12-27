"""ASR worker (V85S1): runs SenseVoice with sherpa-onnx in an interpreter that has it.

Started by core/voice/asr.py as `python -I asr_worker.py '<settings json>'`. Protocol, one JSON object per line:
  out {"ready": true} | {"ready": false, "error"}      once the model is loaded
  in  {"rate": 16000, "audio": base64 float32 mono}    -> out {"text"} | {"error"}
It exits when stdin closes. Imports only sherpa_onnx, numpy and the standard library.
"""

import base64
import json
import sys


def main() -> int:
    out = sys.stdout
    try:
        import numpy as np
        import sherpa_onnx

        s = json.loads(sys.argv[1])
        rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=s["model"], tokens=s["tokens"], num_threads=int(s.get("num_threads", 4)),
            use_itn=bool(s.get("use_itn", True)), provider="cpu")
    except Exception as exc:  # noqa: BLE001
        out.write(json.dumps({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:300]}) + "\n")
        out.flush()
        return 1
    out.write(json.dumps({"ready": True}) + "\n")
    out.flush()
    for line in sys.stdin:
        try:
            msg = json.loads(line)
            audio = np.frombuffer(base64.b64decode(msg["audio"]), dtype=np.float32)
            stream = rec.create_stream()
            stream.accept_waveform(int(msg["rate"]), audio)
            rec.decode_streams([stream])
            reply = {"text": stream.result.text}
        except Exception as exc:  # noqa: BLE001
            reply = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        out.write(json.dumps(reply) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
