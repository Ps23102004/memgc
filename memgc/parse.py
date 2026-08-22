"""Parse a memory directory (frontmatter + body) into Record objects.

Frontmatter is hand-rolled line parsing (no PyYAML): a top-level
``key: value`` block, where ``metadata:`` introduces one level of
2-space-indented nested keys. Quoted values (``"..."``) are unquoted;
everything else is used as-is.
"""
import os
import re
from dataclasses import dataclass, field

WIKILINK_RE = re.compile(r"\[\[([A-Za-z0-9_-]+)\]\]")


@dataclass
class Record:
    name: str
    description: str
    mem_type: str
    modified: str | None
    body: str
    wikilinks: list = field(default_factory=list)
    tokens_est: int = 0
    path: str = ""
    phrase: str | None = None


def distinctive_phrase(body):
    """Pick a stable line from the body for genuine-recall matching (not just
    the memory's name): the longest line of 40+ chars that isn't a heading, a
    bare URL, or a line made of nothing but a [[wikilink]]. None if no line
    qualifies (memory too short/thin to measure -- see score.py, this must
    never be silently treated as "0 recalls")."""
    best = None
    for raw_line in body.split("\n"):
        line = raw_line.strip()
        if len(line) < 40 or line.startswith("#") or line.startswith("http://") or line.startswith("https://"):
            continue
        if not WIKILINK_RE.sub("", line).strip("*_ -"):
            continue  # line is nothing but wikilink(s) plus markdown punctuation
        if best is None or len(line) > len(best):
            best = line
    return best


def _unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return value[1:-1]
    return value


def parse_frontmatter(text):
    """Return (meta_dict, body_str). meta_dict has flat top-level keys plus
    a nested dict under 'metadata' for the indented block."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, text

    meta = {}
    current_nested = None
    for line in lines[1:end]:
        if not line.strip() or ":" not in line:
            continue
        indent = len(line) - len(line.lstrip(" "))
        key, _, val = line.strip().partition(":")
        key, val = key.strip(), val.strip()
        if indent == 0:
            if val == "":
                current_nested = key
                meta[key] = {}
            else:
                meta[key] = _unquote(val)
                current_nested = None
        elif current_nested:
            meta.setdefault(current_nested, {})[key] = _unquote(val)

    body = "\n".join(lines[end + 1:]).lstrip("\n")
    return meta, body


def load_records(memory_dir):
    """Parse every memory *.md file in memory_dir (skips the MEMORY.md index)."""
    records = []
    for fname in sorted(os.listdir(memory_dir)):
        if not fname.endswith(".md") or fname == "MEMORY.md":
            continue
        path = os.path.join(memory_dir, fname)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        meta, body = parse_frontmatter(raw)
        nested = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
        records.append(Record(
            name=meta.get("name") or fname[:-3],
            description=meta.get("description", ""),
            mem_type=nested.get("type", "unknown"),
            modified=nested.get("modified"),
            body=body,
            wikilinks=WIKILINK_RE.findall(body),
            tokens_est=max(1, len(raw) // 4),
            path=path,
            phrase=distinctive_phrase(body),
        ))
    return records
