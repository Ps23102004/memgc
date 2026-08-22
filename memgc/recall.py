"""Recall signal: how many distinct transcript sessions ever surfaced each
memory's name slug, and when it was last seen.

Does this in ONE pass over the transcripts: for every text/thinking block in
every line of every transcript, a single regex pulls out hyphenated-slug-shaped
tokens and checks each against a set of known memory names (O(1) lookup) --
instead of grepping the corpus once per memory (209 separate passes).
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


def scan_transcripts(transcript_paths, slugs):
    """Returns (hits, total_sessions) where hits[name] = {"sessions": int, "last_seen": str|None}."""
    slug_set = set(slugs)
    hits = {s: {"sessions": 0, "last_seen": None} for s in slug_set}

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
            hits[slug]["sessions"] += 1
            if last_ts and (hits[slug]["last_seen"] is None or last_ts > hits[slug]["last_seen"]):
                hits[slug]["last_seen"] = last_ts

    return hits, len(transcript_paths)
