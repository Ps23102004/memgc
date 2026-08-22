"""Recall signal: two separate counts per memory, not one.

- index_mentions: how many transcript sessions the memory's name slug appears
  in at all. This is the metric feature 2 originally shipped with, and on a
  Claude Code corpus it's misleading on its own: this user's MEMORY.md index
  bullets out most memory names, and that index gets pasted into every
  session's system prompt -- so index_mentions tests "does the index exist",
  not "was this memory used". Kept because it's still useful context (a
  0-index-mention memory truly never came up at all).
- body_recalls: how many sessions actually surfaced a distinctive phrase FROM
  THE MEMORY'S OWN BODY (not just its name) -- see parse.distinctive_phrase().
  This survives the auto-injected index, because the index only ever quotes a
  short paraphrase, not a verbatim 40+ char line from the body. A memory too
  short to yield a distinctive phrase gets body_recalls=None (undetermined,
  never treated as evictable -- see score.py).

Two passes, not 209 (or 416) separate ones:
  Pass 1 -- exactly the original one-pass slug scan: a single regex pulls
    hyphenated-slug-shaped tokens out of every text/thinking block and checks
    each against a hash set of known names. This also records, per transcript
    file, which slugs it mentioned at all.
  Pass 2 -- only re-reads files that had >=1 slug hit in pass 1, and for each
    such file only checks the handful of body-phrases belonging to slugs that
    actually hit THERE (not all ~200 phrases against all ~2000 files). This is
    what keeps body-recall checking cheap instead of an O(files * memories)
    scan.
"""
import json
import os
import re

# Memory names are lowercase hyphenated slugs (verified against the real
# corpus: 208/208 names match this shape). Requires >=1 hyphen so we don't
# accidentally match ordinary English words.
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+(?:\.md)?")


def _iter_texts(content):
    """Flatten a message.content value (str, or list of blocks) into text chunks.
    Recurses one level into tool_result blocks, whose own content is itself a
    list of blocks."""
    if isinstance(content, str):
        yield content
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        for key in ("text", "thinking"):
            val = block.get(key)
            if isinstance(val, str):
                yield val
        if block.get("type") == "tool_result":
            yield from _iter_texts(block.get("content"))


def find_transcripts(root):
    paths = []
    for dirpath, _dirs, filenames in os.walk(root):
        for fn in filenames:
            if fn.endswith(".jsonl"):
                paths.append(os.path.join(dirpath, fn))
    return paths


def scan_transcripts(transcript_paths, records):
    """records: the parsed Record list (needs .name and .phrase).
    Returns (hits, total_sessions). hits[name] = {"index_mentions": int,
    "body_recalls": int|None, "last_seen": str|None}."""
    slug_set = {r.name for r in records}
    phrase_by_slug = {r.name: r.phrase for r in records if r.phrase}

    hits = {s: {"index_mentions": 0, "body_recalls": 0, "last_seen": None} for s in slug_set}
    file_slugs = {}  # path -> set of slugs mentioned in that file (only entries with >=1 hit)

    # Pass 1: index_mentions, exactly as before.
    for path in transcript_paths:
        seen_in_file = set()
        last_ts = None
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    ts = obj.get("timestamp")
                    if isinstance(ts, str):
                        last_ts = ts
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    for text in _iter_texts(msg.get("content")):
                        for m in TOKEN_RE.finditer(text):
                            tok = m.group()
                            if tok.endswith(".md"):
                                tok = tok[:-3]
                            if tok in slug_set:
                                seen_in_file.add(tok)
        except OSError:
            continue

        for slug in seen_in_file:
            hits[slug]["index_mentions"] += 1
            if last_ts and (hits[slug]["last_seen"] is None or last_ts > hits[slug]["last_seen"]):
                hits[slug]["last_seen"] = last_ts
        if seen_in_file:
            file_slugs[path] = seen_in_file

    # Pass 2: body_recalls, scoped to (file, slug) pairs pass 1 already flagged.
    for path, slugs_in_file in file_slugs.items():
        relevant = {s: phrase_by_slug[s] for s in slugs_in_file if s in phrase_by_slug}
        if not relevant:
            continue
        remaining = set(relevant)
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not remaining:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    for text in _iter_texts(msg.get("content")):
                        found_now = {s for s in remaining if relevant[s] in text}
                        for s in found_now:
                            hits[s]["body_recalls"] += 1
                        remaining -= found_now
                        if not remaining:
                            break
        except OSError:
            continue

    for slug in slug_set - set(phrase_by_slug):
        hits[slug]["body_recalls"] = None  # too short to measure -- undetermined, not 0

    return hits, len(transcript_paths)
