"""Contradiction detection: embed each memory's description + first 200 chars
of body with nomic-embed-text, find pairs above a cosine threshold, then ask
gemma4:e2b-mlx a tight yes/no. Embeddings and LLM verdicts are cached to
.memgc-cache.json so repeat runs don't re-hit Ollama.

Degrades gracefully: if Ollama is unreachable, contradiction detection is
skipped rather than crashing (embed()/llm_yesno() return None on any error).

NOTE ON MODEL CHOICE: gemma4:e4b-mlx measured ~20-30s per /api/generate call
on this machine even "warm" (most of it unexplained overhead, not actual
eval time) -- checking a few dozen pairs would take minutes. gemma4:e2b-mlx
with thinking disabled answers the same yes/no prompt in under a second.
Also: without think=False, these models spend the whole token budget on
hidden reasoning and return an empty response -- that reads as "no
contradiction" unless you check for it, so llm_yesno() below treats an
empty/unparseable response as "undetermined", never as a silent "no".
"""
import hashlib
import json
import math
import os
import urllib.error
import urllib.request

OLLAMA_HOST = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
LLM_MODEL = "gemma4:e2b-mlx"


def _post(path, payload, timeout):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(OLLAMA_HOST + path, data=data,
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def embed(text, timeout=20):
    try:
        return _post("/api/embeddings", {"model": EMBED_MODEL, "prompt": text}, timeout).get("embedding")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return None


def llm_yesno(prompt, timeout=20):
    """Returns True/False for a clear yes/no, or None if Ollama is unreachable
    OR the model gave an empty/unparseable answer (undetermined -- NOT "no")."""
    payload = {"model": LLM_MODEL, "prompt": prompt, "stream": False, "think": False,
               "options": {"num_predict": 16, "temperature": 0}}
    try:
        resp = _post("/api/generate", payload, timeout).get("response", "").strip().lower()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return None
    if resp.startswith("y"):
        return True
    if resp.startswith("n"):
        return False
    return None


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _load_cache(cache_path):
    if os.path.exists(cache_path):
        try:
            with open(cache_path) as fh:
                return json.load(fh)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_cache(cache_path, cache):
    with open(cache_path, "w") as fh:
        json.dump(cache, fh)


def find_contradictions(records, cache_path, threshold=0.80, max_llm_calls=60,
                         embed_fn=embed, llm_fn=llm_yesno):
    """Returns (flagged_pairs, degraded, undetermined). flagged_pairs is a list
    of dicts with a, b, similarity, quote_a, quote_b. degraded is True if
    Ollama was unreachable (no embeddings could be produced at all).
    undetermined counts candidate pairs where the LLM gave an empty/unparseable
    answer -- reported separately so it's never silently folded into "no"."""
    cache = _load_cache(cache_path)
    embeddings_cache = cache.setdefault("embeddings", {})
    pairs_cache = cache.setdefault("pairs", {})

    vecs = {}
    embed_failed = 0
    for r in records:
        text = (r.description + " " + r.body[:200]).strip()
        text_hash = hashlib.md5(text.encode()).hexdigest()
        cached = embeddings_cache.get(r.name)
        if cached and cached.get("text_hash") == text_hash:
            vecs[r.name] = cached["vector"]
            continue
        vec = embed_fn(text)
        if vec is None:
            embed_failed += 1
            continue
        embeddings_cache[r.name] = {"text_hash": text_hash, "vector": vec}
        vecs[r.name] = vec
    _save_cache(cache_path, cache)

    if not vecs:
        return [], True, 0

    names = list(vecs.keys())
    scored_pairs = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            sim = cosine(vecs[a], vecs[b])
            if sim >= threshold:
                scored_pairs.append((sim, a, b))
    scored_pairs.sort(reverse=True)
    scored_pairs = scored_pairs[:max_llm_calls]

    by_name = {r.name: r for r in records}
    flagged = []
    undetermined = 0
    for sim, a, b in scored_pairs:
        pair_key = "|".join(sorted([a, b]))
        quote_a, quote_b = by_name[a].description, by_name[b].description
        answer = pairs_cache.get(pair_key)
        if answer is None:
            prompt = (
                "Two memory notes from an AI agent's memory store. Answer with exactly "
                "one word, YES or NO: do these two claims contradict each other (both "
                "cannot be true/current at once)?\n\n"
                f"Memory A ({a}): {quote_a}\n\nMemory B ({b}): {quote_b}\n\nAnswer:"
            )
            result = llm_fn(prompt)
            if result is None:
                undetermined += 1
                continue  # not cached -- worth retrying on the next run
            answer = "yes" if result else "no"
            pairs_cache[pair_key] = answer
        if answer == "yes":
            flagged.append({"a": a, "b": b, "similarity": round(sim, 3),
                             "quote_a": quote_a, "quote_b": quote_b})
    _save_cache(cache_path, cache)
    return flagged, embed_failed > 0 and not vecs, undetermined
