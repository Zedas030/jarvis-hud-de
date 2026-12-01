"""
Compare the word search (FTS5) and the meaning search (embeddings) of the memory on a few questions.

    .venv/bin/python scripts/memory_vec_probe.py "Was hab ich über mein Knie erzählt?" "Wann spiele ich Golf?"
    .venv/bin/python scripts/memory_vec_probe.py --sync          # embed what is missing first

Per question: the top hits of both with their scores, and what memory_search would answer now (both merged).
Reads only; --sync writes the vector file (logs/memory_vec.sqlite), as the background job would.
"""
import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("questions", nargs="*")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("-n", type=int, default=4)
    a = ap.parse_args()
    import paths  # noqa: F401 — the jarvis/<group> folders
    import memory_index
    import memory_vec
    if a.sync:
        print("sync:", memory_vec.sync(run_s=3600), memory_vec.stats())
    for q in a.questions:
        print(f"\n=== {q}")
        for h in memory_index.search(q, a.n):
            print(f"  W {h['score']:6.2f}  {h['title'][:40]:40}  {h['snippet'][:90]}")
        for h in memory_vec.search(q, a.n, min_score=0):
            print(f"  B {h['score']:6.3f}  {h['title'][:40]:40}  {' '.join(h['text'].split())[:90]}")
        print("  → memory_search:", memory_index.describe(q)[:200].replace("\n", " | ") or "—")


if __name__ == "__main__":
    main()
