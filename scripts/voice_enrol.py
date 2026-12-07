"""
Teach Jarvis des Nutzers voice and look at how the satellites' clips score against it (voice_match.py).

    .venv/bin/python scripts/voice_enrol.py score                 # every kept clip (logs/hear_clips): score, text
    .venv/bin/python scripts/voice_enrol.py seed --since "2026-11-26 13:00" --skip 13:52:57,19:28:27
    .venv/bin/python scripts/voice_enrol.py seed <clip.wav> ...    # only these clips
    .venv/bin/python scripts/voice_enrol.py seed --add --only 20:11:52,20:12:05   # add to the seeds, keep the old ones
    .venv/bin/python scripts/voice_enrol.py info

`seed` replaces the profile's seeds with the clips given (`--add` keeps the old seeds: the clips they came from are
deleted after 48 h, so a new satellite or room is added this way) (default: every kept clip since --since, minus the times
in --skip — leave out anything the TV said). Use only clips that are certainly him; the learned part keeps
growing from very sure matches by itself. The profile holds numbers only, never audio:
config/voice_profile.json (JARVIS_VOICE_PROFILE). Run it on the server, where the clips and the profile live.
"""
import argparse
import json
import os
import pathlib
import sys
import wave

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
import hear_clips  # noqa: E402
import voice_match  # noqa: E402


def _pcm(path):
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


def _rows():
    index = hear_clips.DIR / "index.jsonl"
    if not index.exists():
        return []
    return [json.loads(r) for r in index.read_text(encoding="utf-8").splitlines() if r.strip()]


def score(_args):
    if not voice_match.ready():
        print("Kein Stimmprofil oder kein Modell – erst `seed`.")
        return 1
    for r in _rows():
        res = voice_match.check(_pcm(hear_clips.DIR / r["file"]))
        s = "  -  " if res["score"] is None else f"{res['score']:.3f}"
        print(f"{r['at']}  {s}  {res['verdict']:6}  {res['speech_s']:4.1f}s  {r.get('text', '')[:80]}")
    return 0


def seed(args):
    if args.clips:
        files = [pathlib.Path(c) for c in args.clips]
    else:
        skip = {s.strip() for s in (args.skip or "").split(",") if s.strip()}
        only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
        files = [hear_clips.DIR / r["file"] for r in _rows()
                 if r["at"] >= (args.since or "") and r["at"][11:] not in skip and r.get("text")
                 and (not only or r["at"][11:] in only or r["at"] in only)]
    n = voice_match.enrol([_pcm(f) for f in files], replace=not args.add)
    print(f"Stimmprofil: {n} von {len(files)} Aufnahmen übernommen → {voice_match.PROFILE}")
    return 0 if n else 1


def info(_args):
    print(json.dumps(voice_match.summary(), ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("score")
    sub.add_parser("info")
    s = sub.add_parser("seed")
    s.add_argument("clips", nargs="*")
    s.add_argument("--since", default="")
    s.add_argument("--skip", default="", help="Uhrzeiten HH:MM:SS, durch Komma getrennt")
    s.add_argument("--only", default="", help="nur diese Uhrzeiten (HH:MM:SS oder 'YYYY-MM-DD HH:MM:SS'), Komma")
    s.add_argument("--add", action="store_true", help="zu den bisherigen Stimmproben dazu, statt sie zu ersetzen")
    args = ap.parse_args()
    return {"score": score, "seed": seed, "info": info}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
