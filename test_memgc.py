"""Plain-assert test suite for memgc. Run with: python3 test_memgc.py

Uses a synthetic memory dir under a temp dir -- never touches the real
~/.claude memory store. No network: embeddings/LLM calls are stubbed.
"""
import os
import shutil
import tempfile
from datetime import datetime, timezone

from memgc.cli import build_plan, do_apply
from memgc.contradiction import cosine, find_contradictions
from memgc.parse import load_records, parse_frontmatter
from memgc.recall import scan_transcripts
from memgc.staleness import check_paths, extract_paths

MEM_A = '''---
name: mem-a
description: "SUPERSEDED — old fix: the cockpit backend is now LM Studio (:1234), not Ollama"
metadata:
  node_type: memory
  type: project
  originSessionId: aaaaaaaa-0000-0000-0000-000000000000
  modified: 2020-01-01T00:00:00.000Z
---

References a dead path `/Users/parthsingh/this-does-not-exist-anywhere-xyz`
and a live path {live_path}.
'''

MEM_B = '''---
name: mem-b
description: "a reference memory nobody ever recalls"
metadata:
  node_type: memory
  type: reference
  originSessionId: bbbbbbbb-0000-0000-0000-000000000000
  modified: 2020-01-01T00:00:00.000Z
---

Never mentioned in any transcript.
'''

MEM_C = '''---
name: mem-c
description: "a precious user memory, recalled recently"
metadata:
  node_type: memory
  type: user
  originSessionId: cccccccc-0000-0000-0000-000000000000
  modified: {today}
---

This one gets recalled.
'''


def make_memory_dir(tmp):
    live_path = os.path.abspath(__file__)
    (tmp / "mem-a.md").write_text(MEM_A.format(live_path=live_path))
    (tmp / "mem-b.md").write_text(MEM_B)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    (tmp / "mem-c.md").write_text(MEM_C.format(today=today))
    (tmp / "MEMORY.md").write_text("- some index bullets, no frontmatter\n")


def make_transcript(tmp):
    """One fake transcript session that mentions mem-c but not mem-a/mem-b."""
    path = tmp / "fake-session.jsonl"
    path.write_text(
        '{"type":"other-no-message"}\n'
        '{"timestamp":"2026-08-20T00:00:00.000Z","message":{"role":"user","content":"talking about mem-c today"}}\n'
        'not even json\n'
    )
    return [str(path)]


def test_frontmatter_quoted_colon():
    meta, body = parse_frontmatter(MEM_A)
    assert meta["name"] == "mem-a"
    assert meta["description"] == (
        "SUPERSEDED — old fix: the cockpit backend is now LM Studio (:1234), not Ollama"
    ), meta["description"]
    assert meta["metadata"]["type"] == "project"
    assert "dead path" in body
    print("ok: frontmatter parsing handles quoted description with a colon")


def test_zero_recall_and_dead_path():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        records = load_records(str(tmp))
        assert {r.name for r in records} == {"mem-a", "mem-b", "mem-c"}

        transcripts = make_transcript(tmp)
        hits, total = scan_transcripts(transcripts, [r.name for r in records])
        assert hits["mem-a"]["sessions"] == 0
        assert hits["mem-b"]["sessions"] == 0
        assert hits["mem-c"]["sessions"] == 1
        assert total == 1
        print("ok: zero-recall detection (mem-a, mem-b never recalled; mem-c recalled once)")

        rec_a = next(r for r in records if r.name == "mem-a")
        checked = check_paths(extract_paths(rec_a.body), vault_root="/nonexistent-vault")
        dead = [raw for raw, _k, exists in checked if not exists]
        live = [raw for raw, _k, exists in checked if exists]
        assert any("this-does-not-exist" in p for p in dead)
        assert any(os.path.abspath(__file__) in p or p == os.path.abspath(__file__) for p in live)
        print("ok: dead path flagged, live path not flagged")


def test_apply_dry_run_changes_nothing():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        before = sorted(os.listdir(tmp))
        before_contents = {f: (tmp / f).read_text() for f in before}

        cache_path = str(tmp / ".memgc-cache.json")
        do_apply(str(tmp), yes=False, transcripts_dir=str(tmp), vault_root="/nonexistent-vault",
                  skip_embeddings=True, cache_path=cache_path)

        after = sorted(f for f in os.listdir(tmp) if f != ".memgc-cache.json")
        assert after == before, f"apply without --yes must not touch disk: {before} vs {after}"
        for f in before:
            assert (tmp / f).read_text() == before_contents[f]
        assert not (tmp / ".memgc-trash").exists()
        print("ok: apply without --yes changes nothing on disk")


def test_apply_yes_moves_only_evicted():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        cache_path = str(tmp / ".memgc-cache.json")
        plan = do_apply(str(tmp), yes=True, transcripts_dir=str(tmp), vault_root="/nonexistent-vault",
                         skip_embeddings=True, cache_path=cache_path)
        evicted_names = {r["name"] for r in plan["rows"] if r["verdict"] == "evict"}
        assert evicted_names, "expected at least one eviction in this fixture"
        assert "mem-c" not in evicted_names, "precious recently-recalled user memory must survive"

        remaining = set(os.listdir(tmp))
        for name in evicted_names:
            assert f"{name}.md" not in remaining
        trash_root = tmp / ".memgc-trash"
        assert trash_root.exists()
        moved_files = {p.name for sub in trash_root.iterdir() for p in sub.iterdir()}
        assert moved_files == {f"{n}.md" for n in evicted_names}
        print(f"ok: apply --yes moved only evicted files ({evicted_names}), mem-c untouched")


def test_contradiction_stubbed_no_network():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        records = load_records(str(tmp))

        def fake_embed(text, timeout=10):
            # mem-a and mem-b get near-identical vectors; mem-c is different.
            if "mem-a" in text or "SUPERSEDED" in text or "reference memory" in text:
                return [1.0, 0.0, 0.0]
            return [0.0, 1.0, 0.0]

        def fake_llm(prompt, timeout=20):
            return True  # always says "contradicts"

        cache_path = str(tmp / ".memgc-cache.json")
        pairs, degraded, undetermined = find_contradictions(records, cache_path, threshold=0.5,
                                                              embed_fn=fake_embed, llm_fn=fake_llm)
        assert not degraded
        assert undetermined == 0
        assert any({"mem-a", "mem-b"} == {p["a"], p["b"]} for p in pairs)
        print(f"ok: contradiction detection works fully stubbed (no network): {len(pairs)} pair(s)")


def test_contradiction_undetermined_not_counted_as_no():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        records = load_records(str(tmp))

        def same_vec(text, timeout=10):
            return [1.0, 0.0]

        def fake_llm_empty(prompt, timeout=20):
            return None  # simulates an empty/unparseable model response

        cache_path = str(tmp / ".memgc-cache.json")
        pairs, degraded, undetermined = find_contradictions(records, cache_path, threshold=0.5,
                                                              embed_fn=same_vec, llm_fn=fake_llm_empty)
        assert not degraded
        assert pairs == [], "an undetermined answer must never be silently treated as 'no'"
        assert undetermined > 0
        print(f"ok: undetermined LLM answers are reported separately, not folded into 'no' "
              f"({undetermined} undetermined)")


def test_cosine():
    assert abs(cosine([1, 0], [1, 0]) - 1.0) < 1e-9
    assert abs(cosine([1, 0], [0, 1]) - 0.0) < 1e-9
    assert cosine([0, 0], [1, 1]) == 0.0
    print("ok: cosine similarity")


if __name__ == "__main__":
    test_frontmatter_quoted_colon()
    test_zero_recall_and_dead_path()
    test_apply_dry_run_changes_nothing()
    test_apply_yes_moves_only_evicted()
    test_contradiction_stubbed_no_network()
    test_contradiction_undetermined_not_counted_as_no()
    test_cosine()
    print("\nALL TESTS PASSED")
