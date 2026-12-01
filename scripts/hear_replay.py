"""
Play the satellites' recent clips (logs/hear_clips, kept by hear_clips.py) through the ears again and compare.

    .venv/bin/python scripts/hear_replay.py              # on the server: the last 10 clips, Groq + CPU model
    .venv/bin/python scripts/hear_replay.py 25 --no-cloud
    .venv\\Scripts\\python.exe scripts\\hear_replay.py --dir <copied folder>   # on the PC: its graphics card

Per clip: when, which ear heard it then and what, the sound level (quiet below about -45 dB RMS, clipping
when the peak sits at 0 dB), then what each ear makes of it now. Nothing is switched or sent to Claude.
Groq gets the audio only with WHISPER_CLOUD_FALLBACK=groq and GROQ_API_KEY set (rate limit: one clip every 3.3 s).
"""
import argparse
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
_env = ROOT / ".env"                      # before any Jarvis module reads its settings
if _env.exists():
    for _line in _env.read_text(encoding="utf-8").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
import paths  # noqa: E402,F401


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("n", nargs="?", type=int, default=10)
    ap.add_argument("--dir", help="folder with index.jsonl and the .wav files (default logs/hear_clips)")
    ap.add_argument("--no-cloud", action="store_true", help="never send audio to Groq")
    ap.add_argument("--no-local", action="store_true", help="skip this machine's own model")
    args = ap.parse_args()
    import hear_clips
    if args.dir:
        hear_clips.DIR = pathlib.Path(args.dir)
    import voice
    import voice_config
    import voice_stt
    rec = voice_stt.Recognizer(voice_config.load().stt)
    vocab = rec.vocabulary()
    cloud = not args.no_cloud and voice.cloud_stt_ready()
    rows = hear_clips.recent(args.n)
    if not rows:
        print(f"Keine Aufnahmen in {hear_clips.DIR}.")
        return
    print(f"{len(rows)} Aufnahmen aus {hear_clips.DIR} · eigenes Modell: "
          f"{'aus' if args.no_local else os.environ.get('WHISPER_LOCAL_MODEL', 'Standard')} · Groq: {'ja' if cloud else 'nein'}\n")
    for r in rows:
        pcm = hear_clips.pcm_of(r)
        quiet = " LEISE" if r["rms_db"] < -45 else ""
        clip = " ÜBERSTEUERT" if r.get("clipped", 0) > 0.001 else ""
        print(f"── {r['at']}  {r['seconds']} s  Pegel {r['rms_db']} dB, Spitze {r['peak_db']} dB{quiet}{clip}")
        print(f"     damals ({r['ear']}, {r['ms']} ms): {r['text']!r}")
        speech = voice._speech_only(pcm)
        if len(speech) != len(pcm):
            print(f"     Sprache laut VAD: {len(speech) / 2 / 16000:.1f} von {r['seconds']} s")
        if not args.no_local:
            t = time.time()
            text = rec.clean(voice._whisper_pcm(pcm, rec.final_beam, True, vocab, True))
            print(f"     eigenes Modell ({int((time.time() - t) * 1000)} ms): {text!r}")
        if cloud:
            t = time.time()
            try:
                text = rec.clean(voice._whisper_groq(speech or pcm, voice._cloud_prompt(vocab), True))
            except Exception as e:  # noqa: BLE001
                text = f"Fehler: {str(e)[:80]}"
            print(f"     Groq ({int((time.time() - t) * 1000)} ms): {text!r}")
            time.sleep(3.3)


if __name__ == "__main__":
    main()
