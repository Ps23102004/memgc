"""Reality-drift check: does a memory reference a file/directory/vault path
that no longer exists on disk? Read-only (os.path.exists) -- never touches
anything.
"""
import os
import re

UNIX_ROOTS = ("/Users/", "/home/", "/tmp/", "/var/", "/opt/", "/etc/", "/mnt/", "/srv/", "/working_dir/")
FS_PATH_RE = re.compile(r"~(?:/[^\s`)]+)+|/(?:Users|home|tmp|var|opt|etc|mnt|srv|working_dir)/[^\s`)]+")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
VAULT_RE = re.compile(r"vault `([^`\n]+)`")


def _clean(raw):
    """Trim punctuation and a trailing :NN line-number reference (e.g. '~/.zshrc:33')."""
    raw = raw.rstrip(".,;:")
    return re.split(r":\d", raw)[0]


def extract_paths(body):
    """Returns a set of (kind, raw_path) tuples, kind in {"fs", "vault"}."""
    found = set()
    for m in FS_PATH_RE.finditer(body):
        raw = _clean(m.group())
        if "*" not in raw and "{" not in raw:  # skip glob/brace-expansion patterns
            found.add(("fs", raw))
    for m in BACKTICK_RE.finditer(body):
        val = _clean(m.group(1))
        # Require a real ~/ or /Users/ prefix (not just any leading slash) so
        # slash-commands and API routes like `/model` or `/api/models` aren't
        # mistaken for filesystem paths.
        if (val.startswith("~/") or val.startswith(UNIX_ROOTS)) and "*" not in val and "{" not in val:
            found.add(("fs", val))
    for m in VAULT_RE.finditer(body):
        raw = _clean(m.group(1))
        if "*" not in raw and "{" not in raw:
            found.add(("vault", raw))
    return found


def check_paths(paths, vault_root):
    """Returns a list of (raw_path, kind, exists_bool)."""
    results = []
    for kind, raw in paths:
        if kind == "vault":
            # No vault configured (MEMGC_VAULT_ROOT / --vault-root): we cannot tell
            # whether the note exists, so skip rather than report a false dead path.
            if not vault_root:
                continue
            target = os.path.join(vault_root, raw)
        else:
            target = os.path.expanduser(raw)
        results.append((raw, kind, os.path.exists(target)))
    return results
