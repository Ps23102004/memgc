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

OBSERVER EFFECT: reading a memory's body into any session -- including this
tool printing it, a `cat`, a grep with visible output -- writes that text
into THAT session's transcript, where a later scan counts it as a body
recall. Inspecting a memory manufactures evidence that it was recalled. Two
mitigations, neither of which can fully eliminate this (see README
Limitations): filter_transcripts() excludes, by default, any transcript file
still being written to as of this run (its own session's transcript keeps
growing while memgc runs and reads it, so at minimum the run's own session
never contaminates its own measurement), plus optional --exclude-session /
--since / --before filters for a user's own prior inspection sessions. And
every body_recall now carries its own timestamp, specifically so a
suspiciously recent one is visible instead of buried in a bare count.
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


def filter_transcripts(paths, exclude_sessions=(), since_ts=None, before_ts=None, exclude_mtime_at_or_after=None):
    """exclude_sessions: session ids (a transcript's filename minus .jsonl) to drop entirely --
    e.g. a prior session where you `cat` or grepped a memory's body into your own terminal.
    since_ts/before_ts: epoch seconds; only keep transcripts last modified in [since, before].
    exclude_mtime_at_or_after: epoch seconds; drop any transcript modified at/after this instant --
    used to exclude the CURRENTLY RUNNING session by default (its file keeps growing for as long
    as memgc itself runs, so it always trips this)."""
    exclude_sessions = set(exclude_sessions)
    out = []
    for p in paths:
        base = os.path.basename(p)
        session_id = base[:-len(".jsonl")] if base.endswith(".jsonl") else base
        if session_id in exclude_sessions:
            continue
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            continue
        if exclude_mtime_at_or_after is not None and mtime >= exclude_mtime_at_or_after:
            continue
        if since_ts is not None and mtime < since_ts:
            continue
        if before_ts is not None and mtime > before_ts:
            continue
        out.append(p)
    return out


def scan_transcripts(transcript_paths, records):
    """records: the parsed Record list (needs .name and .phrase).
    Returns (hits, total_sessions). hits[name] = {"index_mentions": int,
    "body_recalls": int|None, "last_seen": str|None,
    "body_recall_dates": list[str]|None -- the transcript timestamp of EVERY
    body recall, not just the count, so a suspiciously recent one (e.g. from
    inspecting the memory yourself) is visible instead of hidden in a bare
    number. None (not []) whenever body_recalls is also None (undetermined)."""
    slug_set = {r.name for r in records}
    phrase_by_slug = {r.name: r.phrase for r in records if r.phrase}

    hits = {s: {"index_mentions": 0, "body_recalls": 0, "body_recall_dates": [], "last_seen": None}
            for s in slug_set}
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
                current_ts = None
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
                    ts = obj.get("timestamp")
                    if isinstance(ts, str):
                        current_ts = ts
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    for text in _iter_texts(msg.get("content")):
                        found_now = {s for s in remaining if relevant[s] in text}
                        for s in found_now:
                            hits[s]["body_recalls"] += 1
                            hits[s]["body_recall_dates"].append(current_ts)
                        remaining -= found_now
                        if not remaining:
                            break
        except OSError:
            continue

    for slug in slug_set - set(phrase_by_slug):
        hits[slug]["body_recalls"] = None  # too short to measure -- undetermined, not 0
        hits[slug]["body_recall_dates"] = None

    return hits, len(transcript_paths)
