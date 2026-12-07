"""
Voice for JARVIS.

Step 1 of the build ships deliberately mute: the browser's own speechSynthesis
voice. That is the robotic default the Fish Audio segment replaces.

Step 2 drops a FISH_AUDIO_API_KEY into .env and this module starts serving real
audio from /api/speak instead. The key stays server-side — the browser only ever
receives mp3 bytes, so nothing leaks into devtools or a screen recording.

Contract verified against the live API: TTS is POST /v1/tts with the model in a
header and reference_id choosing the voice; ASR is POST /v1/asr with a multipart
field named `audio`. See .agents/skills/fish-audio-api for the full spec.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request

TTS_URL = os.environ.get("FISH_AUDIO_TTS_URL", "https://api.fish.audio/v1/tts")
ASR_URL = os.environ.get("FISH_AUDIO_ASR_URL", "https://api.fish.audio/v1/asr")
MODEL = os.environ.get("FISH_AUDIO_MODEL", "s2.1-pro-free")
VOICE_ID = os.environ.get("FISH_AUDIO_VOICE_ID", "").strip()

# ── ElevenLabs (alternative provider) ───────────────────────────
# Used for speech when no Fish Audio key is set, and for listening (Scribe).
# eleven_v3 performs [square bracket] audio tags like Fish does, so the
# delivery-tag style of the replies carries over unchanged.
EL_KEY = os.environ.get("ELEVENLABS_API_KEY", "").strip()
EL_VOICE = os.environ.get("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb").strip()
EL_MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_v3").strip()
EL_STT_MODEL = os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v1").strip()
EL_LANG = os.environ.get("ELEVENLABS_STT_LANG", "deu").strip()

# ── local speech-to-text ────────────────────────────────────────
# Listening is the one thing Fish Audio charges for, and the browser's own
# recogniser needs Google's service — which Brave ships without, so it fails
# with a bare "network". whisper.cpp sidesteps both: offline, free, ~1s for a
# short clip, and it works in any browser.
WHISPER_BIN = os.environ.get("WHISPER_BIN", "").strip() or shutil.which("whisper-cli") \
    or shutil.which("whisper-cpp") or ""
FFMPEG = os.environ.get("FFMPEG_BIN", "").strip() or shutil.which("ffmpeg") or ""


def _whisper_model():
    explicit = os.environ.get("WHISPER_MODEL", "").strip()
    if explicit and os.path.exists(os.path.expanduser(explicit)):
        return os.path.expanduser(explicit)
    for guess in ("~/.clawbot/models/ggml-base.bin",
                  "~/.cache/whisper/ggml-base.bin",
                  "/opt/homebrew/share/whisper-cpp/ggml-base.bin"):
        path = os.path.expanduser(guess)
        if os.path.exists(path):
            return path
    return ""


def whisper_ready():
    return bool(WHISPER_BIN and FFMPEG and _whisper_model())


def stt_kind():
    """Which listener is actually usable right now."""
    forced = os.environ.get("JARVIS_STT", "auto").strip().lower()
    if forced in ("local", "auto") and local_stt_available():
        return "local"
    if forced == "fish":
        return "fish" if fish_available() else "browser"
    if forced == "elevenlabs":
        return "elevenlabs" if EL_KEY else "browser"
    if whisper_ready():
        return "whisper"
    if EL_KEY:
        return "elevenlabs"
    return "fish" if fish_available() else "browser"


def describe_stt():
    kind = stt_kind()
    if kind == "whisper":
        return f"whisper.cpp local ({pathlib.Path(_whisper_model()).name})"
    if kind == "fish":
        return f"Fish Audio ASR ({MODEL})"
    if kind == "elevenlabs":
        return f"ElevenLabs Scribe ({EL_STT_MODEL})"
    if kind == "local":
        if pc_gpu_stt():
            return (f"Whisper auf der Grafikkarte des PCs ({LOCAL_STT_GPU_MODEL}); ist der PC aus: "
                    + (f"Groq ({GROQ_STT_MODEL}), sonst " if cloud_stt_ready() else "")
                    + f"{LOCAL_STT_MODEL} auf dem Server")
        if cloud_stt_ready():
            return f"Whisper bei Groq ({GROQ_STT_MODEL}), der PC ist aus; ohne Internet {LOCAL_STT_MODEL} auf dem Server"
        return f"Whisper lokal ({_WHISPER.get('name') or LOCAL_STT_MODEL}, kostenlos, offline)"
    return "browser speech recognition"


# Whisper narrates silence. On a near-silent clip the base model reliably
# invents one of these, which would fire a phantom turn in live mode. Deliberately
# NOT blocking yes/yeah/ok/sure — those are real confirmations in normal use.
_GHOSTS = {
    "you", "thank you", "thanks", "thanks for watching", "thank you for watching",
    "thanks for watching everyone", "bye", "goodbye", "bye bye", "please subscribe",
    "subscribe", "the", "uh", "um", "hmm", "mm", "mhm", "ah", "oh", "so", "and",
    "i", "a", "it", "he", "we", "yes yes yes",
}


def transcribe_local(audio, mime="audio/webm"):
    """Browser clip -> 16 kHz mono wav -> whisper.cpp -> text. Never leaves the machine."""
    model = _whisper_model()
    if not (WHISPER_BIN and FFMPEG and model):
        raise RuntimeError("whisper.cpp not available")
    ext = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".mp4",
           "audio/mpeg": ".mp3", "audio/wav": ".wav"}.get(mime.split(";")[0], ".webm")
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, "turn" + ext)
        wav = os.path.join(tmp, "turn.wav")
        with open(raw, "wb") as fh:
            fh.write(audio)
        conv = subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", raw,
                               "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav],
                              capture_output=True, text=True, timeout=60)
        if conv.returncode != 0 or not os.path.exists(wav):
            raise RuntimeError(f"audio convert failed: {(conv.stderr or '')[:160]}")
        out = subprocess.run([WHISPER_BIN, "-m", model, "-f", wav, "-nt", "-np",
                              "-t", "4", "-sns",
                              "-l", os.environ.get("WHISPER_LANG", "auto")],
                             capture_output=True, text=True, timeout=180)
        if out.returncode != 0:
            raise RuntimeError(f"whisper failed: {(out.stderr or '')[-160:]}")
        text = " ".join(out.stdout.split()).strip()
        # whisper narrates silence as [BLANK_AUDIO], [Music], (clicking) and
        # friends. Strip every such marker; if nothing real is left, say so with
        # an empty string so live mode simply keeps listening.
        text = re.sub(r"[\[(][^\])]{0,40}[\])]", " ", text)
        text = " ".join(text.split()).strip()
        if len(re.sub(r"[^A-Za-z0-9]", "", text)) < 2:
            return ""
        if re.sub(r"[^a-z ]", "", text.lower()).strip() in _GHOSTS:
            return ""
        return text


def fish_available():
    return bool(os.environ.get("FISH_AUDIO_API_KEY"))


def tts_kind():
    choice = os.environ.get("JARVIS_TTS", "auto").strip().lower()
    if choice == "elevenlabs" and EL_KEY:
        return "elevenlabs"
    if choice == "fish" and fish_available():
        return "fish"
    if choice in ("auto", "edge") and edge_available():
        return "edge"
    if fish_available():
        return "fish"
    return "elevenlabs" if EL_KEY else "browser"


def available():
    if os.environ.get("TTS_CHAIN", "").strip():
        import tts_chain
        return any(a.configured() for a in tts_chain.ADAPTERS.values())
    return tts_kind() != "browser"


def describe():
    if os.environ.get("TTS_CHAIN", "").strip():
        import tts_chain
        usable = [tts_chain.LABELS.get(n, n) for n in tts_chain.CHAIN
                  if n in tts_chain.ADAPTERS and tts_chain.ADAPTERS[n].configured()]
        return "Kette: " + " → ".join(usable)
    kind = tts_kind()
    if kind == "fish":
        return f"Fish Audio · {MODEL}" + (f" · {VOICE_ID[:8]}…" if VOICE_ID else " · default voice")
    if kind == "elevenlabs":
        return f"ElevenLabs · {EL_MODEL} · {EL_VOICE[:8]}…"
    if kind == "edge":
        return f"Microsoft Neural · {EDGE_VOICE} (kostenlos)"
    return "browser speechSynthesis (add FISH_AUDIO_API_KEY or ELEVENLABS_API_KEY for real voice)"


def short_name():
    if os.environ.get("TTS_CHAIN", "").strip():
        import tts_chain
        return tts_chain.status().get("active_label") or "Kette"
    return {"fish": "Fish Audio", "elevenlabs": "ElevenLabs", "edge": "Microsoft"}.get(tts_kind(), "browser")


def _strip_tags(text):
    return " ".join(re.sub(r"\[[^\][]{1,90}\]", " ", text).split())


def speak_elevenlabs(text):
    model = EL_MODEL
    if not model.startswith("eleven_v3"):
        text = _strip_tags(text)   # older models would read the tags aloud
    payload = {"text": text[:2500], "model_id": model,
               # Lower stability = livelier intonation; a little style keeps the dry butler tone.
               "voice_settings": {"stability": float(os.environ.get("ELEVENLABS_STABILITY", "0.4")),
                                  "similarity_boost": 0.8, "style": 0.25, "use_speaker_boost": True}}
    if not model.startswith(("eleven_v3", "eleven_multilingual")):
        payload["language_code"] = os.environ.get("ELEVENLABS_LANG", "de")
    req = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{EL_VOICE}?output_format=mp3_44100_128",
        data=json.dumps(payload).encode(), method="POST",
        headers={"content-type": "application/json", "accept": "audio/mpeg", "xi-api-key": EL_KEY})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ElevenLabs TTS HTTP {e.code}: {e.read(400).decode('utf-8','replace')}") from e


def transcribe_elevenlabs(audio, mime="audio/webm"):
    boundary = "----jarvis" + os.urandom(8).hex()
    b = boundary.encode()
    ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4",
           "audio/mpeg": "mp3", "audio/wav": "wav"}.get(mime.split(";")[0], "webm")
    fields = {"model_id": EL_STT_MODEL, "tag_audio_events": "false"}
    if EL_LANG:
        fields["language_code"] = EL_LANG
    parts = []
    for k, v in fields.items():
        parts += [b"--", b, b"\r\n", f'Content-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()]
    parts += [b"--", b, b"\r\n",
              f'Content-Disposition: form-data; name="file"; filename="turn.{ext}"\r\n'.encode(),
              f"Content-Type: {mime}\r\n\r\n".encode(), audio, b"\r\n", b"--", b, b"--\r\n"]
    req = urllib.request.Request(
        "https://api.elevenlabs.io/v1/speech-to-text", data=b"".join(parts), method="POST",
        headers={"content-type": f"multipart/form-data; boundary={boundary}", "xi-api-key": EL_KEY})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = (json.loads(r.read()).get("text") or "").strip()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"ElevenLabs STT HTTP {e.code}: {e.read(400).decode('utf-8','replace')}") from e
    text = " ".join(re.sub(r"[\[(][^\])]{0,40}[\])]", " ", text).split())
    return "" if len(re.sub(r"\W", "", text)) < 2 else text


def speak_full(text):
    """-> (audio bytes, mime, provider). Uses the provider chain (tts_chain.py)
    when TTS_CHAIN is set, otherwise the single-provider behaviour below."""
    import pronounce
    text = pronounce.apply(text)          # "NAS" -> "Nass", "kWh" -> "Kilowattstunden" ...
    if os.environ.get("TTS_CHAIN", "").strip():
        import tts_chain
        return tts_chain.speak(text)
    return speak(text), "audio/mpeg", tts_kind()


def speak_stream(text):
    """Like speak_full, but -> (iterator of audio chunks, mime, provider), so the
    browser can start playing before the provider has finished the sentence."""
    import pronounce
    text = pronounce.apply(text)
    if os.environ.get("TTS_CHAIN", "").strip():
        import tts_chain
        return tts_chain.speak_stream(text)
    return iter([speak(text)]), "audio/mpeg", tts_kind()


def speak(text):
    """Returns mp3 bytes, or raises. The caller decides what to do on failure."""
    if os.environ.get("TTS_CHAIN", "").strip():
        return speak_full(text)[0]
    if not available():
        raise RuntimeError("no voice key — browser voice is handling this")
    text = (text or "").strip()
    if not text:
        raise ValueError("empty text")
    if tts_kind() == "edge":
        return speak_edge(text)
    if tts_kind() == "elevenlabs":
        try:
            return speak_elevenlabs(text)
        except Exception as e:  # noqa: BLE001
            # Free plan out of credits or service down: keep talking with the free voice.
            if not edge_available():
                raise
            print(f"  ElevenLabs failed, using Microsoft voice: {str(e)[:120]}", flush=True)
            return speak_edge(text)

    payload = {"text": text[:2500], "format": "mp3", "latency": "normal"}
    if VOICE_ID:
        payload["reference_id"] = VOICE_ID

    req = urllib.request.Request(
        TTS_URL, data=json.dumps(payload).encode(), method="POST",
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {os.environ['FISH_AUDIO_API_KEY']}",
            "model": MODEL,
        })
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return r.read()
    except Exception as e:  # noqa: BLE001
        detail = e.read(400).decode("utf-8", "replace") if isinstance(e, urllib.error.HTTPError) else str(e)
        if not edge_available():
            raise RuntimeError(f"Fish Audio TTS failed: {detail[:200]}") from e
        print(f"  Fish Audio failed, using Microsoft voice: {detail[:120]}", flush=True)
        return speak_edge(text)


def transcribe(audio, mime="audio/webm"):
    """Speech to text. Prefers local whisper.cpp, falls back to Fish Audio ASR."""
    if not audio:
        raise ValueError("empty audio")
    if stt_kind() == "whisper":
        return transcribe_local(audio, mime)
    if stt_kind() == "local":
        return transcribe_whisper_local(audio)
    if stt_kind() == "elevenlabs":
        return transcribe_elevenlabs(audio, mime)
    if not fish_available():
        raise RuntimeError("no local whisper and no FISH_AUDIO_API_KEY")

    boundary = "----jarvis" + os.urandom(8).hex()
    b = boundary.encode()
    ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4",
           "audio/mpeg": "mp3", "audio/wav": "wav"}.get(mime.split(";")[0], "webm")
    body = b"".join([
        b"--", b, b"\r\n",
        f'Content-Disposition: form-data; name="audio"; filename="turn.{ext}"\r\n'.encode(),
        f"Content-Type: {mime}\r\n\r\n".encode(), audio, b"\r\n",
        b"--", b, b"--\r\n",
    ])
    req = urllib.request.Request(
        ASR_URL, data=body, method="POST",
        headers={"content-type": f"multipart/form-data; boundary={boundary}",
                 "authorization": f"Bearer {os.environ['FISH_AUDIO_API_KEY']}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return (json.loads(r.read()).get("text") or "").strip()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Fish Audio ASR HTTP {e.code}: {e.read(400).decode('utf-8','replace')}") from e


# ── free providers: Microsoft neural voices + local Whisper ─────
# Sprechen über edge-tts (die Vorlese-Stimmen von Microsoft Edge): kostenlos,
# kein Konto, ~1 s. Hören über faster-whisper lokal auf der CPU: kostenlos,
# offline, ~1 s für einen kurzen Satz, kein Ton verlässt den Rechner.
TTS_CHOICE = os.environ.get("JARVIS_TTS", "auto").strip().lower()      # auto|edge|elevenlabs|fish
EDGE_VOICE = os.environ.get("EDGE_VOICE", "de-DE-ConradNeural").strip()
EDGE_RATE = os.environ.get("EDGE_RATE", "+5%").strip()
LOCAL_STT_MODEL = os.environ.get("WHISPER_LOCAL_MODEL", "small").strip()
LOCAL_STT_LANG = os.environ.get("WHISPER_LOCAL_LANG", "de").strip() or None
# With an NVIDIA card the large model runs faster than "small" on the CPU.
LOCAL_STT_DEVICE = os.environ.get("WHISPER_LOCAL_DEVICE", "auto").strip().lower()   # auto|cuda|cpu
LOCAL_STT_GPU_MODEL = os.environ.get("WHISPER_LOCAL_GPU_MODEL", "large-v3-turbo").strip()
# Beam 5 costs a little time but gets noticeably more words right than greedy.
LOCAL_STT_BEAM = int(os.environ.get("WHISPER_LOCAL_BEAM", "5"))
# Words the user actually uses — Whisper spells names it has been primed with
# far more reliably ("Jarvis" instead of "Javas", "Spotify" instead of "Spottifei").
LOCAL_STT_PROMPT = os.environ.get(
    "WHISPER_LOCAL_PROMPT",
    "Jarvis, Sir, Spotify, Home Assistant, Raspberry Pi, Pi-hole, NAS, ElevenLabs, "
    "Claude, Briefing, Solaranlage.").strip()

# Boosted on every clip, not only primed: with the prompt alone a German "Jarvis" still came
# out as another word now and then, and the request was dropped as not meant for him.
LOCAL_STT_HOTWORDS = os.environ.get("WHISPER_LOCAL_HOTWORDS", "Jarvis").strip()

_WHISPER = {"model": None, "busy": 0, "last_use": 0.0}
_WHISPER_LOCK = __import__("threading").Lock()

# Whisper "hears" these in silence or noise (German subtitle credits it was trained on).
_GHOSTS_DE = re.compile(
    r"untertitel|amara\.org|vielen dank (fürs|für's|für das) zuschauen|bis zum nächsten mal|"
    r"swr \d{4}|zdf|copyright|^(danke|tschüss|ja|äh|ähm|hm+)\W*$", re.I)


def edge_available():
    try:
        import edge_tts  # noqa: F401
        return True
    except ImportError:
        return False


def local_stt_available():
    try:
        import faster_whisper  # noqa: F401
        import av  # noqa: F401
        return True
    except ImportError:
        return False


def _cuda_dlls():
    """pip's nvidia-cublas/cudnn wheels put their DLLs in site-packages/nvidia/*/bin,
    where Windows does not look on its own."""
    import glob
    import site
    for sp in site.getsitepackages():
        for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(d)


def _fw_model():
    with _WHISPER_LOCK:
        if _WHISPER["model"] is None:
            from faster_whisper import WhisperModel
            try:
                import resources
                gpu_ok = resources.gpu_allowed("whisper")     # the resource manager may keep it on the CPU
            except Exception:  # noqa: BLE001
                gpu_ok = True
            if LOCAL_STT_DEVICE in ("auto", "cuda") and gpu_ok:
                try:
                    _cuda_dlls()
                    import numpy as np
                    m = WhisperModel(LOCAL_STT_GPU_MODEL, device="cuda", compute_type="float16")
                    list(m.transcribe(np.zeros(16000, dtype=np.float32), language="de")[0])  # proves cuBLAS loads
                    _WHISPER.update(model=m, name=f"{LOCAL_STT_GPU_MODEL}, Grafikkarte")
                    return m
                except Exception as e:  # noqa: BLE001
                    print(f"  whisper on GPU failed, using CPU: {str(e)[:120]}", flush=True)
            _WHISPER.update(model=WhisperModel(LOCAL_STT_MODEL, device="cpu", compute_type="int8"),
                            name=f"{LOCAL_STT_MODEL}, CPU")
        return _WHISPER["model"]


def unload_stt():
    """Frees the GPU copy of Whisper when nobody is listening; the next clip loads it again
    (on the CPU while the resource manager says so). True if something was freed."""
    import gc
    import time as _t
    with _WHISPER_LOCK:
        name = _WHISPER.get("name") or ""
        if _WHISPER["model"] is None or "Grafikkarte" not in name or _WHISPER["busy"]:
            return False
        if _t.time() - _WHISPER["last_use"] < 30:
            return False
        _WHISPER.update(model=None, name="")
    gc.collect()
    return True


def preload_local_stt():
    """Load the Whisper model in the background at startup so the first
    sentence is not slow."""
    if stt_kind() == "local":
        try:
            _fw_model()
        except Exception as e:  # noqa: BLE001
            print(f"  whisper preload failed: {e}", flush=True)


def _decode_16k(audio):
    import io
    import av
    import numpy as np
    out = []
    rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(io.BytesIO(audio)) as c:
        for frame in c.decode(audio=0):
            for f in rs.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
        for f in rs.resample(None):
            out.append(f.to_ndarray().reshape(-1))
    if not out:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(out).astype(np.float32) / 32768.0


# â”€â”€ Whisper on the PC's graphics card â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# Jarvis on the server has no GPU. While the user's PC is on, its agent (agent/pc_agent.py) runs
# the big model on the graphics card and the server only sends the audio; PC off, asleep or too slow:
# the server's own CPU model takes the same clip. Same prompt, same hot words, same filters.
PC_STT_TIMEOUT = float(os.environ.get("JARVIS_PC_STT_TIMEOUT", "8") or 8)


def pc_gpu_stt():
    """Jarvis runs on the server and the PC is on with Whisper on its graphics card."""
    import pc_link
    return pc_link.REMOTE and bool(pc_link.state("stt_gpu", False))


def _whisper_pcm(pcm16, beam, vad, prompt, drop_ghosts=False):
    """Raw 16 kHz mono 16-bit PCM -> text, on this machine's model."""
    import time as _t
    import numpy as np
    audio = np.frombuffer(pcm16[: len(pcm16) - len(pcm16) % 2], dtype=np.int16).astype(np.float32) / 32768.0
    _WHISPER["busy"] += 1
    try:
        segs, _ = _fw_model().transcribe(audio, language=LOCAL_STT_LANG, beam_size=int(beam),
                                         vad_filter=bool(vad), condition_on_previous_text=False,
                                         initial_prompt=prompt or None,
                                         hotwords=LOCAL_STT_HOTWORDS or None)
        if drop_ghosts:
            import voice_stt
            return " ".join(s.text.strip() for s in segs if not voice_stt._ghost_segment(s)).strip()
        return " ".join(s.text.strip() for s in segs).strip()
    finally:
        _WHISPER["busy"] -= 1
        _WHISPER["last_use"] = _t.time()


# ── Whisper in the cloud, between the PC's graphics card and this machine's CPU ──
# A server without a GPU only runs the small model in time, and that hears noticeably worse. With
# WHISPER_CLOUD_FALLBACK=groq a finished sentence goes to Groq's Whisper large-v3 instead while the PC is
# off. Off by default: the recording leaves the house (data_flows.py, row groq_stt). No answer within
# WHISPER_CLOUD_TIMEOUT, no key, no internet: this machine's own model takes the same clip.
CLOUD_STT = os.environ.get("WHISPER_CLOUD_FALLBACK", "").strip().lower()
CLOUD_STT_TIMEOUT = float(os.environ.get("WHISPER_CLOUD_TIMEOUT", "5") or 5)
# large-v3, not the turbo: replayed 05.12.2026 on 40 of his satellite clips (bedroom, mumbled short commands)
# turbo wrote "Lest an", "Musik, va?", "Wohnzimmer, Hetzel, Hetzel", "Stand timer for 30 Minuten" where
# large-v3 heard "Licht an", "Musik an", "Wohnzimmer Heizung aus", "Stell den Timer für 30 Minuten" — about
# 50 ms slower (250–350 ms). Its one weakness, reciting the prompt on noise, is caught by _prompt_echo.
GROQ_STT_MODEL = os.environ.get("WHISPER_GROQ_MODEL", "whisper-large-v3").strip()
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_CLOUD_STT = {"down_until": 0.0, "last": ""}     # after a failure the cloud is skipped for a minute
# What Groq is primed with. The local model gets the vocabulary as a comma list plus hotwords and cuts
# silence with its own VAD; Groq got the same list on the raw clip and, with the PC off (25.11.2026 in the
# bedroom), answered in lists of invented words ("Prodez, Jawa, Strat, Dibutonat, Pottino.") and "Guten Tag"
# for "Gute Nacht". Measured 26.11. on the server (synthetic commands with room noise): list prompt 4 of 6
# right ("Musicals" for "Musik aus"), a spoken-style sentence on the speech-only clip 6 of 6.
CLOUD_STT_PROMPT = os.environ.get(
    "WHISPER_CLOUD_PROMPT",
    "Jarvis, gute Nacht. Licht an, TV an, Musik aus, mach den Fernseher im Schlafzimmer an.").strip()
CLOUD_STT_VAD = os.environ.get("WHISPER_CLOUD_VAD", "1").strip().lower() not in ("0", "false", "off", "nein")


def _cloud_prompt(vocabulary):
    """The fixed command sentence, then the names from the house (rooms, aliases) in one short tail —
    not the whole jargon list, which made Whisper continue a list instead of hearing a sentence."""
    import voice_stt
    names = [n for n in voice_stt.home_names() if n.lower() not in CLOUD_STT_PROMPT.lower()][:14]
    tail = ", ".join(names)
    return f"{CLOUD_STT_PROMPT} {tail}." if tail else CLOUD_STT_PROMPT


CLOUD_VAD_THRESHOLD = float(os.environ.get("WHISPER_CLOUD_VAD_THRESHOLD", "0.3") or 0.3)


def _phrases(text):
    return [p for p in (re.sub(r"[^\wäöüß ]", "", x.strip().lower()).strip() for x in re.split(r"[,.;!?]", text or "")) if p]


def _prompt_echo(text, prompt):
    """Whisper reciting its prompt instead of hearing: large-v3 answered pure room noise with the tail of house
    names ("Wohnzimmer, Gaming, Groove, Groove, Bad-LED, Badlicht, Wohnzimmerlicht.", 05.12.2026). Three or more
    names that are word for word items of the prompt's name tail and at least half of what came back, or four
    pieces of its command sentence ("Licht an, Musik aus, TV an" stays a real request): nothing was said."""
    said = _phrases(text)
    sentence = set(_phrases(CLOUD_STT_PROMPT))
    names = set(_phrases(prompt)) - sentence
    hits = sum(1 for p in said if p in names)
    return (hits >= 3 and hits >= 0.5 * len(said)) or sum(1 for p in said if p in sentence) >= 4


def _speech_only(pcm16):
    """The clip without the silence and room noise before the first and after the last word (Silero VAD,
    the same that faster-whisper uses locally); the pauses in between stay, so no word is cut. When the VAD
    hears no speech the whole clip goes: on 26.11.2026 a short answer to a follow-up question (0.7 s of
    speech by the satellite's own VAD) was thrown away unheard at the default threshold."""
    try:
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except Exception:  # noqa: BLE001 — no faster-whisper here: send the clip as it is
        return pcm16
    a = np.frombuffer(pcm16[: len(pcm16) - len(pcm16) % 2], dtype=np.int16)
    stamps = get_speech_timestamps(a.astype(np.float32) / 32768.0,
                                   VadOptions(threshold=CLOUD_VAD_THRESHOLD, min_speech_duration_ms=100,
                                              min_silence_duration_ms=500, speech_pad_ms=400))
    if not stamps:
        return pcm16
    return a[stamps[0]["start"]:stamps[-1]["end"]].tobytes()


def _cloud_pause(err):
    """Seconds to leave Groq alone after a failure: its own Retry-After on a rate limit (free tier:
    20 clips a minute), else a minute."""
    try:
        if getattr(err, "code", None) == 429:
            return max(5.0, min(60.0, float(err.headers.get("retry-after") or 20)))
    except (TypeError, ValueError, AttributeError):
        pass
    return 60.0


def cloud_stt_ready():
    import time as _t
    return (CLOUD_STT == "groq" and bool(os.environ.get("GROQ_API_KEY", "").strip())
            and _t.time() >= _CLOUD_STT["down_until"])


def _whisper_groq(pcm16, prompt, drop_ghosts=False):
    """Raw 16 kHz mono 16-bit PCM -> text from Groq's hosted Whisper. Raises on any failure."""
    import io
    import types
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm16[: len(pcm16) - len(pcm16) % 2])
    fields = {"model": GROQ_STT_MODEL, "response_format": "verbose_json", "temperature": "0"}
    if LOCAL_STT_LANG:
        fields["language"] = LOCAL_STT_LANG
    if prompt:
        fields["prompt"] = prompt[:800]          # Groq cuts the prompt at 224 tokens
    boundary = "----jarvis" + os.urandom(8).hex()
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="satz.wav"\r\n'
                 f'Content-Type: audio/wav\r\n\r\n'.encode() + buf.getvalue() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        GROQ_STT_URL, data=b"".join(parts), method="POST",
        headers={"content-type": f"multipart/form-data; boundary={boundary}", "user-agent": "jarvis-hud",
                 "authorization": f"Bearer {os.environ.get('GROQ_API_KEY', '').strip()}"})
    with urllib.request.urlopen(req, timeout=CLOUD_STT_TIMEOUT) as r:
        data = json.loads(r.read())
    segs = data.get("segments")
    if not isinstance(segs, list) or not segs:
        return (data.get("text") or "").strip()
    if drop_ghosts:
        import voice_stt
        segs = [s for s in segs if not voice_stt._ghost_segment(types.SimpleNamespace(
            no_speech_prob=s.get("no_speech_prob", 0), avg_logprob=s.get("avg_logprob", 0),
            compression_ratio=s.get("compression_ratio", 0)))]
    return " ".join((s.get("text") or "").strip() for s in segs).strip()


def whisper_run(pcm16, beam, vad, prompt, drop_ghosts=False):
    """The one way to Whisper for everything that listens (HUD clips, the engine, /api/hear):
    the PC's graphics card while the PC is on, else the cloud if the user chose one, else this machine."""
    if pc_gpu_stt():
        import pc_link
        try:
            _CLOUD_STT["last"] = "pc"
            return pc_link.call("voice.whisper_pcm", bytes(pcm16), beam, vad, prompt, drop_ghosts,
                                timeout=PC_STT_TIMEOUT)
        except (pc_link.Offline, pc_link.Failed) as e:
            print(f"  Whisper auf dem PC nicht erreichbar, der Server hört selbst: {str(e)[:100]}", flush=True)
    if int(beam) > 1 and cloud_stt_ready() and len(pcm16) >= 16000:      # finished sentences only, never partials
        import time as _t
        try:
            speech = _speech_only(pcm16) if CLOUD_STT_VAD else pcm16
            if not speech:
                _CLOUD_STT["last"] = "groq"
                return ""                              # only noise: nothing to invent a sentence from
            cue = _cloud_prompt(prompt)
            text = _whisper_groq(speech, cue, drop_ghosts)
            if _prompt_echo(text, cue):
                print(f"  Whisper bei Groq hat nur den Hinweis wiederholt, verworfen: {text[:80]!r}", flush=True)
                text = ""
            _CLOUD_STT["last"] = "groq"
            return text
        except Exception as e:  # noqa: BLE001 — limit, timeout, no internet: the own model is always there
            _CLOUD_STT["down_until"] = _t.time() + _cloud_pause(e)
            print(f"  Groq-Whisper nicht erreichbar, der Server hört selbst: {str(e)[:100]}", flush=True)
    _CLOUD_STT["last"] = "local"
    return _whisper_pcm(pcm16, beam, vad, prompt, drop_ghosts)


def warm_stt():
    """Have the model loaded before the clip arrives: the PC's while it is on, else this machine's."""
    if pc_gpu_stt():
        import pc_link
        pc_link.notify("voice.warm_stt")
        return
    if _WHISPER.get("model") is None and local_stt_available():
        __import__("threading").Thread(target=_fw_model, daemon=True, name="hear-warm").start()


def _register_pc():
    import pc_link
    pc_link.REGISTRY["voice.whisper_pcm"] = _whisper_pcm
    pc_link.REGISTRY["voice.warm_stt"] = warm_stt


_register_pc()


def transcribe_whisper_local(audio):
    pcm = _decode_16k(audio)
    if pcm.size < 16000 * 0.3:
        return ""
    import numpy as np
    pcm16 = np.clip(np.rint(pcm * 32768.0), -32768, 32767).astype(np.int16).tobytes()
    text = whisper_run(pcm16, LOCAL_STT_BEAM, True, LOCAL_STT_PROMPT, False)
    if not text or _GHOSTS_DE.search(text) and len(text) < 60:
        return ""
    return text if len(re.sub(r"\W", "", text)) >= 2 else ""


def speak_edge(text):
    import asyncio
    import edge_tts
    text = _strip_tags(text)
    if not text:
        raise ValueError("empty text")

    async def run():
        data = bytearray()
        async for chunk in edge_tts.Communicate(text[:3000], EDGE_VOICE, rate=EDGE_RATE).stream():
            if chunk["type"] == "audio":
                data += chunk["data"]
        return bytes(data)

    # Microsoft's endpoint occasionally answers 403 for a single request; a
    # quick retry almost always goes through.
    last = None
    for attempt in range(3):
        try:
            data = asyncio.run(run())
            if data:
                return data
        except Exception as e:  # noqa: BLE001
            last = e
        __import__("time").sleep(0.25 * (attempt + 1))
    raise RuntimeError(f"Microsoft-Stimme nicht erreichbar: {last}")
