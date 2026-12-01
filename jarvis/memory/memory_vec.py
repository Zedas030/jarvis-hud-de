"""
Meaning search over the memory: every note and every exchange as a vector (embedding), next to the full-text index.

Nutzer, 26.11.2026: "Gedächtnis mit Embeddings bauen". The FTS5 index (memory_index.py) finds words; "Was hab ich
dir über meinen Rücken erzählt?" missed the exchange about "Schmerzen beim Bücken". A local embedding model
(Ollama on the server, JARVIS_EMBED_MODEL, default embeddinggemma — nothing leaves the house) turns each piece of
memory into 768 numbers; pieces that mean the same lie close together, whatever the words.

  source    the rows of memory_index (notes, and every exchange — also those whose diary file is long gone);
            notes are cut into paragraphs of about CHUNK chars, an exchange is one piece
  sync()    embeds what is new or changed, drops what is gone (background loop, at most RUN_S seconds a run)
  search()  the pieces closest in meaning to a question: [{title, kind, day, ref, text, score}];
            memory_index.describe (the tool memory_search) merges them with the word hits

Not in every turn's context on purpose (measured 26.11.2026 on the real memory): repeated commands match their
old copies best ("Wie wird das Wetter morgen?" 0.58 to last week's forecast), real topics lie lower (0.38–0.46),
so an automatic recall would mostly repeat stale answers. Claude asks with memory_search when it needs the past.

Work topics never get in: memory_index already leaves them out. The vectors are derived data and can be
rebuilt at any time (delete the file); a missing model or Ollama only means: words only, as before.

  JARVIS_MEMORY_VEC=0          off
  JARVIS_MEMORY_VEC_DB         path of the database (logs/memory_vec.sqlite)
  JARVIS_EMBED_MODEL           Ollama model (embeddinggemma); a new model re-embeds everything by itself
  OLLAMA_URL                   as for the fallback model (http://127.0.0.1:11434)
"""
import hashlib
import json
import os
import pathlib
import sqlite3
import threading
import time
import urllib.request

import jarvis_log

log = jarvis_log.get(__name__)

ROOT = pathlib.Path(__file__).resolve().parents[2]
ENABLED = os.environ.get("JARVIS_MEMORY_VEC", "1").strip().lower() not in ("0", "false", "no", "off", "aus")
PATH = pathlib.Path(os.environ.get("JARVIS_MEMORY_VEC_DB", ROOT / "logs" / "memory_vec.sqlite"))
MODEL = os.environ.get("JARVIS_EMBED_MODEL", "embeddinggemma").strip()
URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/")
KEEP_ALIVE = os.environ.get("JARVIS_EMBED_KEEP_ALIVE", "24h").strip()   # 0.6 GB in RAM, a cold load costs ~0.8 s
CHUNK = 700
TURN_CHARS = 1200
BATCH = 16
RUN_S = float(os.environ.get("JARVIS_MEMORY_VEC_RUN_S", "120") or 120)
MIN_SCORE = float(os.environ.get("JARVIS_MEMORY_VEC_MIN", "0.35") or 0.35)        # memory_search: below is noise
_LOCK = threading.Lock()
_CACHE = {"key": None, "meta": [], "mat": None}


# ── the model ───────────────────────────────────────────────────
def _prompt(text, query):
    # embeddinggemma was trained with these task prefixes; other models get the plain text
    if "gemma" in MODEL.lower():
        return f"task: search result | query: {text}" if query else f"title: none | text: {text}"
    return text


def embed(texts, query=False, timeout=60):
    """One vector per text (list of float lists). Raises OSError/ValueError when Ollama or the model is missing."""
    body = json.dumps({"model": MODEL, "input": [_prompt(t, query) for t in texts], "keep_alive": KEEP_ALIVE,
                       "truncate": True}).encode()
    req = urllib.request.Request(URL + "/api/embed", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        vecs = json.loads(r.read().decode()).get("embeddings") or []
    if len(vecs) != len(texts):
        raise ValueError(f"{len(vecs)} vectors for {len(texts)} texts")
    return vecs


# ── the store ───────────────────────────────────────────────────
def _db():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(PATH, timeout=10)
    con.execute("CREATE TABLE IF NOT EXISTS chunks (h TEXT PRIMARY KEY, ref TEXT, kind TEXT, day TEXT, title TEXT, "
                "text TEXT, vec BLOB)")
    return con


def _pieces(title, body, kind):
    """A note as paragraphs of about CHUNK chars (a long note would blur into one meaning), an exchange as one."""
    body = (body or "").strip()
    if kind == "turn":
        return [body[:TURN_CHARS]] if body else []
    out, cur = [], ""
    for para in [p.strip() for p in body.split("\n\n") if p.strip()]:
        while len(para) > CHUNK:                          # one huge paragraph: cut at a line or a space
            cut = max(para.rfind("\n", 0, CHUNK), para.rfind(" ", 0, CHUNK))
            cut = cut if cut > CHUNK // 3 else CHUNK
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if cur and len(cur) + len(para) + 2 > CHUNK:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        out.append(cur)
    return [p for p in out if len(p) >= 20] or ([body[:CHUNK]] if body else [])


def _wanted():
    import memory_index
    out = {}
    for title, body, kind, day, ref in memory_index.rows():
        for piece in _pieces(title, body, kind):
            # the title rides along in the vector: "Golf" in a note called Golf says what the paragraph is about
            text = piece if kind == "turn" else f"{title}: {piece}"
            h = hashlib.sha1(f"{MODEL}\n{text}".encode("utf-8")).hexdigest()
            out[h] = (ref, kind, day, title, text)
    return out


def sync(run_s=RUN_S):
    """Embeds new pieces, drops gone ones. Returns (added, removed, left). Never runs twice at once."""
    if not ENABLED or not _LOCK.acquire(blocking=False):
        return 0, 0, 0
    try:
        import array
        wanted = _wanted()
        con = _db()
        try:
            have = {h for (h,) in con.execute("SELECT h FROM chunks")}
            gone = have - set(wanted)
            if gone:
                con.executemany("DELETE FROM chunks WHERE h = ?", [(h,) for h in gone])
                con.commit()
            todo = [h for h in wanted if h not in have]
            t0, added = time.time(), 0
            for i in range(0, len(todo), BATCH):
                if time.time() - t0 > run_s:
                    break
                part = todo[i:i + BATCH]
                vecs = embed([wanted[h][4] for h in part])
                con.executemany("INSERT OR REPLACE INTO chunks (h, ref, kind, day, title, text, vec) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(h, *wanted[h], array.array("f", v).tobytes()) for h, v in zip(part, vecs)])
                con.commit()
                added += len(part)
            return added, len(gone), len(todo) - added
        finally:
            con.close()
    finally:
        _LOCK.release()


def _matrix():
    """All vectors as one normalised numpy matrix, cached until the file changes."""
    import numpy as np
    try:
        st = PATH.stat()
    except OSError:
        return [], None
    key = (st.st_mtime_ns, st.st_size)
    if _CACHE["key"] != key:
        con = _db()
        try:
            rows = con.execute("SELECT ref, kind, day, title, text, vec FROM chunks").fetchall()
        finally:
            con.close()
        if rows:
            mat = np.stack([np.frombuffer(r[5], dtype=np.float32) for r in rows])
            mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9
        else:
            mat = None
        _CACHE.update(key=key, meta=[r[:5] for r in rows], mat=mat)
    return _CACHE["meta"], _CACHE["mat"]


def search(query, limit=8, kind=None, min_score=None, timeout=5):
    """[{title, kind, day, ref, text, score}] closest in meaning first; [] when off, empty or Ollama is away."""
    import numpy as np
    query = (query or "").strip()
    if not ENABLED or not query:
        return []
    meta, mat = _matrix()
    if mat is None:
        return []
    try:
        q = np.asarray(embed([query], query=True, timeout=timeout)[0], dtype=np.float32)
    except (OSError, ValueError) as e:
        log.info("memory_vec: keine Einbettung (%s)", str(e)[:80])
        return []
    sims = mat @ (q / (np.linalg.norm(q) + 1e-9))
    today = time.strftime("%Y-%m-%d")
    floor = MIN_SCORE if min_score is None else min_score
    best = {}
    for i in np.argsort(-sims)[:limit * 6]:
        ref, k, day, title, text = meta[i]
        if kind and k != kind:
            continue
        score = float(sims[i])
        if k == "turn":                              # facts a little before chat, a recent exchange before an old one
            import memory_index
            score -= 0.02 + 0.03 * min(memory_index._days_between(day, today) / 180, 2)
        if score < floor:
            continue
        key = (ref, title)                           # one hit per note or exchange: its best paragraph
        if key not in best or score > best[key]["score"]:
            best[key] = dict(title=title, kind=k, day=day, ref=ref, text=text, score=round(score, 3))
    return sorted(best.values(), key=lambda r: -r["score"])[:limit]


def stats():
    try:
        con = _db()
        try:
            return dict(con.execute("SELECT kind, count(*) FROM chunks GROUP BY kind").fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def start():
    """Keeps the vectors in step with the index, after it (memory_index refreshes every 10 minutes)."""
    import background

    def step():
        try:
            added, removed, left = sync()
            if added or removed:
                log.info("memory_vec: %d neu, %d entfernt, %d offen", added, removed, left)
        except (OSError, ValueError, sqlite3.Error) as e:
            log.info("memory_vec: %s", str(e)[:120])
    if ENABLED:
        background.loop("memory_vec", 600, step, pausable=False)
