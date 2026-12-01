"""
Dry run of the nightly mishearing search (jarvis/voice/heard_learn.py): what it would propose, and why.

    .venv/bin/python scripts/heard_learn_probe.py              # on the server: the last 14 days
    .venv/bin/python scripts/heard_learn_probe.py --days 30
    .venv/bin/python scripts/heard_learn_probe.py --usage <copied usage.jsonl> --heard <copied heard.json>

Lists every candidate with its examples, the score and whether he repeated it locally right after; wordings
asked before are marked. Nothing is proposed, written or switched.
"""
import argparse
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--usage", help="another usage.jsonl")
    ap.add_argument("--heard", help="another heard.json")
    a = ap.parse_args()
    if a.usage:
        os.environ["JARVIS_HEARD_LEARN_USAGE"] = a.usage
    if a.heard:
        os.environ["JARVIS_HEARD_FIX"] = a.heard
    import paths  # noqa: F401 — the jarvis/<group> folders
    import heard_learn
    asked = heard_learn._state().get("asked", {})
    found = heard_learn.find(a.days)
    if not found:
        print(f"Keine Kandidaten in {a.days} Tagen.")
    for c in found:
        mark = " (schon gefragt)" if c["key"] in asked else ""
        print(f"„{c['key']}“ → „{c['meant']}“  Ziel „{c['target']}“  Score {c['score']}"
              f"{'  wiederholt' if c['retry'] else ''}{mark}")
        for ex in c["examples"]:
            print(f"    {ex['at']}  {ex['message']!r}  {ex.get('ms')} ms")


if __name__ == "__main__":
    main()
