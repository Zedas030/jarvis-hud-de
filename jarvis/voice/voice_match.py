"""
Does this sound like Nutzer? Speaker check for what the voice satellites hear.

Nutzer, 26.11.2026: "Wenn im Hintergrund der Fernseher läuft oder ein YouTube-Video, denkt er die ganze Zeit, mit
dem wird gesprochen." The satellites wake up on the TV, Whisper writes down whatever the TV says, and the model
answers it (19:28 that day: twelve seconds of a YouTube video, answered on the soundbar). Text alone cannot tell a
request from a TV line; the voice can. Like Alexa's voice profiles: a speaker embedding (WeSpeaker ResNet34,
VoxCeleb, ONNX on the onnxruntime faster-whisper already brings) of the speech in the clip, compared with the
embeddings of his own requests.

  check(pcm)        -> {"verdict": match|unsure|other|short|off, "score", "speech_s"}
  enrol(pcms)       seed the profile from clips that are certainly his (scripts/voice_enrol.py)
  learn(result)     a clip that matched very well joins the profile (newest LEARN_KEEP, the seeds stay)

The profile (numbers, no audio) lives in config/voice_profile.json, only on this machine. Without a profile or
without the model the check says "off" and nothing changes. JARVIS_VOICE_MATCH=0 turns it off (e.g. for guests).
"""
import json
import os
import pathlib
import threading
import time

import jarvis_log

log = jarvis_log.get("voice_match")

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENABLED = os.environ.get("JARVIS_VOICE_MATCH", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
MODEL = pathlib.Path(os.environ.get("JARVIS_VOICE_MATCH_MODEL", ROOT / "models" / "speaker" / "voxceleb_resnet34_LM.onnx"))
PROFILE = pathlib.Path(os.environ.get("JARVIS_VOICE_PROFILE", ROOT / "config" / "voice_profile.json"))
# Cosine to the profile's centre, measured on the 56 clips of 26.11.2026 (scripts/voice_enrol.py --score):
# his requests 0.25-0.82 (short ones scatter, long ones never below 0.52), TV and YouTube 0.05-0.27.
# A few seconds of speech make a steady embedding, so a long clip has to come closer to count as him.
REJECT = float(os.environ.get("JARVIS_VOICE_MATCH_REJECT", "0.22"))     # below: not him, dropped
REJECT_LONG = float(os.environ.get("JARVIS_VOICE_MATCH_REJECT_LONG", "0.38"))
LONG_S = float(os.environ.get("JARVIS_VOICE_MATCH_LONG_S", "4.0"))      # this much speech counts as long
ACCEPT = float(os.environ.get("JARVIS_VOICE_MATCH_ACCEPT", "0.42"))     # from here: him; between: unsure
LEARN = float(os.environ.get("JARVIS_VOICE_MATCH_LEARN", "0.60"))       # this sure: the clip joins the profile
LEARN_KEEP = int(os.environ.get("JARVIS_VOICE_MATCH_LEARN_KEEP", "30") or 30)
MIN_SPEECH_S = float(os.environ.get("JARVIS_VOICE_MATCH_MIN_S", "0.8"))  # shorter ("Ja.") is too little to judge
RATE = 16000
_LOCK = threading.Lock()
_STATE = {"session": None, "profile": None, "mtime": None}


# ── features: Kaldi-style log mel filterbank, as WeSpeaker computes it (torchaudio.compliance.kaldi.fbank) ──

def _mel(f):
    import numpy as np
    return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)


def _banks(n_mels=80, n_fft=512, low=20.0, high=RATE / 2):
    import numpy as np
    lo, hi = _mel(low), _mel(high)
    delta = (hi - lo) / (n_mels + 1)
    freqs = _mel(np.arange(n_fft // 2) * RATE / n_fft)       # Kaldi leaves out the Nyquist bin
    left = lo + np.arange(n_mels)[:, None] * delta
    centre, right = left + delta, left + 2 * delta
    up = (freqs - left) / (centre - left)
    down = (right - freqs) / (right - centre)
    return np.maximum(0.0, np.minimum(up, down)).astype(np.float32)


def fbank(samples):
    """int16-scaled float samples -> (frames, 80) log mel energies with the mean removed (CMN), 25/10 ms."""
    import numpy as np
    x = np.asarray(samples, dtype=np.float32)
    size, shift = 400, 160
    if x.size < size:
        return np.zeros((0, 80), dtype=np.float32)
    n = 1 + (x.size - size) // shift
    idx = np.arange(size)[None, :] + shift * np.arange(n)[:, None]
    frames = x[idx].astype(np.float64)
    frames -= frames.mean(axis=1, keepdims=True)                              # DC offset
    frames = np.concatenate([frames[:, :1] * 0.03, frames[:, 1:] - 0.97 * frames[:, :-1]], axis=1)   # pre-emphasis
    frames *= np.hamming(size)
    power = np.abs(np.fft.rfft(frames, n=512, axis=1)) ** 2
    feats = np.log(np.maximum(power[:, :256].astype(np.float32) @ _banks().T, np.finfo(np.float32).eps))
    return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)


def _speech(pcm):
    """Only the parts the VAD calls speech, glued together: the room's silence says nothing about the voice.
    A TV across the room is too quiet for the usual threshold (19:17 and 19:26 on 26.11.2026: no speech found,
    yet Whisper wrote a sentence), so a second, keener pass looks again before giving up."""
    import numpy as np
    raw = bytes(pcm or b"")
    a = np.frombuffer(raw[: len(raw) - len(raw) % 2], dtype=np.int16).astype(np.float32)
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except Exception:  # noqa: BLE001 — no VAD: the whole clip
        return a
    speech = a[:0]
    for threshold in (0.5, 0.15):
        stamps = get_speech_timestamps(a / 32768.0, VadOptions(threshold=threshold, min_speech_duration_ms=150,
                                                               min_silence_duration_ms=300, speech_pad_ms=100))
        if stamps:
            speech = np.concatenate([a[s["start"]:s["end"]] for s in stamps])
        if speech.size >= MIN_SPEECH_S * RATE:
            break
    return speech


def _session():
    if _STATE["session"] is None:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2               # the server shares its four cores with Claude and Whisper
        _STATE["session"] = ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])
    return _STATE["session"]


def embed(samples):
    """Speech samples -> unit vector (256) or None when there is too little."""
    import numpy as np
    feats = fbank(samples)
    if feats.shape[0] < 50:
        return None
    v = _session().run(None, {"feats": feats[None, :, :]})[0][0].astype(np.float64)
    norm = float(np.linalg.norm(v))
    return v / norm if norm else None


# ── the profile ───────────────────────────────────────────

def _load():
    try:
        mtime = PROFILE.stat().st_mtime
    except OSError:
        _STATE.update(profile=None, mtime=None)
        return None
    if _STATE["mtime"] != mtime:
        try:
            _STATE.update(profile=json.loads(PROFILE.read_text(encoding="utf-8")), mtime=mtime)
        except (OSError, ValueError) as e:
            log.warning("Stimmprofil unlesbar: %s", str(e)[:120])
            _STATE.update(profile=None, mtime=mtime)
    return _STATE["profile"]


def _save(profile):
    PROFILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(profile), encoding="utf-8")
    os.replace(tmp, PROFILE)
    _STATE.update(profile=profile, mtime=PROFILE.stat().st_mtime)


def centre(profile=None):
    import numpy as np
    profile = _load() if profile is None else profile
    vs = [e["v"] for e in (profile or {}).get("seeds", []) + (profile or {}).get("learned", [])]
    if not vs:
        return None
    c = np.mean(np.asarray(vs, dtype=np.float64), axis=0)
    return c / (np.linalg.norm(c) or 1.0)


def ready():
    return ENABLED and MODEL.exists() and centre() is not None


def enrol(pcms, replace=True):
    """Clips that are certainly Nutzer -> the profile's seeds. Returns how many were usable."""
    vs = []
    for pcm in pcms:
        v = embed(_speech(pcm))
        if v is not None:
            vs.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "v": [round(float(x), 5) for x in v]})
    with _LOCK:
        profile = (None if replace else _load()) or {"model": MODEL.name, "seeds": [], "learned": []}
        profile["seeds"] = (profile.get("seeds", []) if not replace else []) + vs
        _save(profile)
    return len(vs)


def check(pcm):
    """The verdict on one clip. Never raises: trouble means "off" and the clip goes on as before."""
    out = {"verdict": "off", "score": None, "speech_s": 0.0}
    if not ENABLED:
        return out
    try:
        c = centre()
        if c is None or not MODEL.exists():
            return out
        speech = _speech(pcm)
        out["speech_s"] = round(speech.size / RATE, 2)
        if out["speech_s"] < MIN_SPEECH_S:
            out["verdict"] = "short"
            return out
        v = embed(speech)
        if v is None:
            out["verdict"] = "short"
            return out
        score = float(v @ c)
        reject = REJECT_LONG if out["speech_s"] >= LONG_S else REJECT
        out.update(score=round(score, 3), vector=v,
                   verdict="match" if score >= ACCEPT else "other" if score < reject else "unsure")
    except Exception as e:  # noqa: BLE001 — the check must never cost him an answer
        log.warning("Stimmabgleich: %s", str(e)[:160])
        out = {"verdict": "off", "score": None, "speech_s": out["speech_s"]}
    return out


def learn(result):
    """A very sure match joins the profile: the microphone, the room and his voice on a hoarse day drift."""
    v = (result or {}).get("vector")
    if v is None or (result.get("score") or 0) < LEARN:
        return False
    with _LOCK:
        profile = _load()
        if not profile:
            return False
        learned = profile.get("learned", []) + [{"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                 "v": [round(float(x), 5) for x in v]}]
        profile["learned"] = learned[-LEARN_KEEP:]
        _save(profile)
    return True


def summary():
    p = _load() or {}
    return {"ready": ready(), "seeds": len(p.get("seeds", [])), "learned": len(p.get("learned", [])),
            "reject": REJECT, "reject_long": REJECT_LONG, "accept": ACCEPT}
