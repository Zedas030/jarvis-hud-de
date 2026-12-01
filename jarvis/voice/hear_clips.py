"""
The last things the voice satellites heard, kept as audio for a while — to find out why a sentence was misheard.

Nutzer, 26.11.2026: "Er versteht mich teilweise nicht, und ich weiß nicht, was das Problem ist." Without the audio
nobody can tell whether the microphone, the room (TV, music), the satellite's Wi-Fi or Whisper is to blame.
remote_ask.hear hands every clip here; scripts/hear_replay.py plays them through the other ears again
(the PC's graphics card, Groq, the server's CPU model) and shows the sound level next to each.

  save(pcm, text, ear, ms)   one clip: logs/hear_clips/<time>.wav + a line in index.jsonl (text, ear, levels)
  recent(n)                  the newest index lines, oldest first
  levels(pcm)                {"seconds", "rms_db", "peak_db", "clipped"} of 16-bit PCM

Only on this machine (never sent anywhere, not in the nightly backup), the newest KEEP clips and none older than
KEEP_H hours. JARVIS_HEAR_CLIPS=0 keeps nothing.
"""
import json
import math
import os
import pathlib
import threading
import time
import wave

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENABLED = os.environ.get("JARVIS_HEAR_CLIPS", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
DIR = pathlib.Path(os.environ.get("JARVIS_HEAR_CLIPS_DIR", ROOT / "logs" / "hear_clips"))
KEEP = int(os.environ.get("JARVIS_HEAR_CLIPS_KEEP", "80") or 80)
KEEP_H = float(os.environ.get("JARVIS_HEAR_CLIPS_HOURS", "48") or 48)
RATE = 16000
_LOCK = threading.Lock()


def levels(pcm):
    """Loudness of 16-bit mono PCM in dB below full scale; `clipped` = share of samples at the limit."""
    import numpy as np
    raw = bytes(pcm or b"")
    a = np.frombuffer(raw[: len(raw) - len(raw) % 2], dtype=np.int16).astype(np.float64)
    if not a.size:
        return {"seconds": 0.0, "rms_db": -120.0, "peak_db": -120.0, "clipped": 0.0}

    def db(v):
        return round(20 * math.log10(v / 32768.0), 1) if v > 0 else -120.0
    return {"seconds": round(a.size / RATE, 2), "rms_db": db(float(np.sqrt(np.mean(a * a)))),
            "peak_db": db(float(np.max(np.abs(a)))), "clipped": round(float(np.mean(np.abs(a) >= 32700)), 4)}


def _prune(now):
    try:
        wavs = sorted(DIR.glob("*.wav"))
    except OSError:
        return
    old = [p for p in wavs if now - p.stat().st_mtime > KEEP_H * 3600]
    extra = wavs[: max(0, len(wavs) - KEEP)]
    for p in set(old) | set(extra):
        p.unlink(missing_ok=True)
    index = DIR / "index.jsonl"
    if (old or extra) and index.exists():
        left = {p.name for p in DIR.glob("*.wav")}
        rows = [r for r in index.read_text(encoding="utf-8").splitlines() if r.strip()
                and json.loads(r).get("file") in left]
        index.write_text("".join(r + "\n" for r in rows), encoding="utf-8")


def save(pcm, text, ear, ms, now=None, voice=None):
    """Keep one clip. Returns the index line, or None (off, empty, disk trouble — never a reason to fail hearing).
    `voice`: how much it sounded like him (voice_match score), None when not checked."""
    if not ENABLED or not pcm:
        return None
    now = time.time() if now is None else now
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}.wav"
    row = dict(at=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), file=name, ear=ear or "?",
               ms=int(ms), text=str(text or ""), **levels(pcm))
    if voice is not None:
        row["voice"] = round(float(voice), 3)
    try:
        with _LOCK:
            DIR.mkdir(parents=True, exist_ok=True)
            with wave.open(str(DIR / name), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(bytes(pcm)[: len(pcm) - len(pcm) % 2])
            with (DIR / "index.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            _prune(now)
    except OSError:
        return None
    return row


def recent(n=20):
    try:
        rows = [json.loads(r) for r in (DIR / "index.jsonl").read_text(encoding="utf-8").splitlines() if r.strip()]
    except (OSError, ValueError):
        return []
    return [r for r in rows if (DIR / r.get("file", "")).exists()][-n:]


def pcm_of(row):
    with wave.open(str(DIR / row["file"]), "rb") as w:
        return w.readframes(w.getnframes())
