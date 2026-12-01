"""
Try the day digest (jarvis/memory/day_digest.py) on real days, without waiting for the night.

    .venv/bin/python scripts/day_digest_probe.py --pending              # which days still need a digest
    .venv/bin/python scripts/day_digest_probe.py 2026-11-26             # sum up one day, print only
    .venv/bin/python scripts/day_digest_probe.py 2026-11-26 --write     # ... and write the note

Runs the local model on the CPU (a minute or two per day): not while Whisper is busy.
"""
import argparse
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("days", nargs="*")
    ap.add_argument("--pending", action="store_true")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    import paths  # noqa: F401 — the jarvis/<group> folders
    import day_digest
    day_digest.log.info = lambda msg, *args: print("  [log]", msg % args)    # show what the check drops
    todo = {d: (talk, short_n, h) for d, talk, short_n, h in day_digest.pending()}
    if a.pending:
        print(f"{len(todo)} Tage offen:", ", ".join(f"{d} ({len(v[0])})" for d, v in todo.items()))
    every = day_digest.days()
    for day in a.days:
        talk, short_n = day_digest._split(every.get(day, []))
        h = day_digest._digest_hash(every.get(day, []))
        print(f"\n=== {day}: {len(talk)} Wortwechsel, {short_n} kurze Befehle, "
              f"{len(day_digest._material(talk))} Zeichen an {day_digest.model_name()}")
        t0 = time.time()
        digest = day_digest.summarize(talk)
        print(f"  ({time.time() - t0:.0f} s)")
        for p in digest["themen"]:
            print("  -", p)
        for p in digest["offen"]:
            print("  offen:", p)
        if a.write:
            print("  →", day_digest.write(day, digest, len(talk), short_n, h))


if __name__ == "__main__":
    main()
