"""Plain-assert test suite for memgc. Run with: python3 test_memgc.py

Uses a synthetic memory dir under a temp dir -- never touches the real
~/.claude memory store. No network: embeddings/LLM calls are stubbed.
"""
import os
import tempfile
from datetime import datetime, timezone

from memgc.cli import build_plan, do_apply
from memgc.contradiction import cosine, find_contradictions
from memgc.parse import load_records, parse_frontmatter
from memgc.recall import filter_transcripts, scan_transcripts
from memgc.staleness import check_paths, extract_paths

# mem-a: dead path + never touched by any transcript at all (index_mentions=0, body_recalls=0).
MEM_A = '''---
name: mem-a
description: "SUPERSEDED — old fix: the cockpit backend is now LM Studio (:1234), not Ollama"
metadata:
  node_type: memory
  type: project
  originSessionId: aaaaaaaa-0000-0000-0000-000000000000
  modified: 2020-01-01T00:00:00.000Z
---

Distinctive mem-a body phrase that is definitely at least forty characters long.
Dead: `/Users/parthsingh/this-does-not-exist-anywhere-xyz`
Live: {live_path}
'''

# mem-b: every line under 40 chars -> no distinctive phrase -> recall undetermined.
# Carries 3 dead paths + old modified date so non-recall signals ALONE would hit
# "evict" (3 + 1 = 4 points) if the undetermined guard didn't cap it at "review".
MEM_B = '''---
name: mem-b
description: "a thin reference memory, too short to fingerprint"
metadata:
  node_type: memory
  type: reference
  originSessionId: bbbbbbbb-0000-0000-0000-000000000000
  modified: 2020-01-01T00:00:00.000Z
---

Thin.
D1 `/Users/parthsingh/xno1`
D2 `/Users/parthsingh/xno2`
D3 `/Users/parthsingh/xno3`
'''

# mem-c: genuinely recalled -- both its slug AND its body phrase show up in a transcript.
MEM_C = '''---
name: mem-c
description: "a precious user memory, actually recalled recently"
metadata:
  node_type: memory
  type: user
  originSessionId: cccccccc-0000-0000-0000-000000000000
  modified: {today}
---

This distinctive mem-c body phrase actually gets pasted into a real transcript.
'''

# mem-d: the auto-injected-index scenario -- its slug is mentioned (e.g. bulleted in an
# index) but its body phrase never surfaces anywhere. index_mentions>=1, body_recalls=0.
MEM_D = '''---
name: mem-d
description: "listed in an index but never actually read"
metadata:
  node_type: memory
  type: project
  originSessionId: dddddddd-0000-0000-0000-000000000000
  modified: {today}
---

This distinctive mem-d body phrase should never appear in any transcript ever.
'''


def make_memory_dir(tmp):
    live_path = os.path.abspath(__file__)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    (tmp / "mem-a.md").write_text(MEM_A.format(live_path=live_path))
    (tmp / "mem-b.md").write_text(MEM_B)
    (tmp / "mem-c.md").write_text(MEM_C.format(today=today))
    (tmp / "mem-d.md").write_text(MEM_D.format(today=today))
    (tmp / "MEMORY.md").write_text("- some index bullets, no frontmatter\n")


def make_transcript(tmp):
    """One fake session: mentions mem-c's slug AND its body phrase (genuine recall),
    and mem-d's slug only, as if bulleted in an auto-injected index (index-only).
    mem-a and mem-b are never mentioned at all."""
    path = tmp / "fake-session.jsonl"
    path.write_text(
        '{"type":"other-no-message"}\n'
        '{"timestamp":"2026-08-20T00:00:00.000Z","message":{"role":"user","content":'
        '"talking about mem-c today: This distinctive mem-c body phrase actually gets '
        'pasted into a real transcript."}}\n'
        '{"timestamp":"2026-08-20T00:00:01.000Z","message":{"role":"user","content":'
        '"index bullet: mem-d.md -- listed but not read"}}\n'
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
    assert "Distinctive mem-a" in body
    print("ok: frontmatter parsing handles quoted description with a colon")


def test_recall_signals_and_dead_path():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        records = load_records(str(tmp))
        assert {r.name for r in records} == {"mem-a", "mem-b", "mem-c", "mem-d"}

        transcripts = make_transcript(tmp)
        hits, total = scan_transcripts(transcripts, records)
        assert total == 1

        assert hits["mem-a"]["index_mentions"] == 0 and hits["mem-a"]["body_recalls"] == 0, hits["mem-a"]
        assert hits["mem-b"]["body_recalls"] is None, "too-thin body must be undetermined, not 0"
        assert hits["mem-c"]["index_mentions"] >= 1 and hits["mem-c"]["body_recalls"] == 1, hits["mem-c"]
        assert hits["mem-d"]["index_mentions"] >= 1 and hits["mem-d"]["body_recalls"] == 0, (
            "mem-d's slug is mentioned (like an index bullet) but its body never surfaces -- "
            "this is the exact case naive slug-matching can't distinguish from genuine recall"
        )
        print("ok: index_mentions vs body_recalls separates 'genuinely recalled' (mem-c) from "
              "'merely listed' (mem-d) from 'never touched' (mem-a) from 'undetermined' (mem-b)")

        # Every body_recall carries its own timestamp (not just a bare count) --
        # a suspiciously-recent single hit should be visible, not hidden.
        assert hits["mem-c"]["body_recall_dates"] == ["2026-08-20T00:00:00.000Z"], hits["mem-c"]
        assert hits["mem-a"]["body_recall_dates"] == [], "0 recalls -- an empty list, not None"
        assert hits["mem-b"]["body_recall_dates"] is None, "undetermined pairs with None, not []"
        print("ok: body_recall_dates reports the timestamp of every hit, not just a count")

        rec_a = next(r for r in records if r.name == "mem-a")
        checked = check_paths(extract_paths(rec_a.body), vault_root="/nonexistent-vault")
        dead = [raw for raw, _k, exists in checked if not exists]
        live = [raw for raw, _k, exists in checked if exists]
        assert any("this-does-not-exist" in p for p in dead)
        assert any(os.path.abspath(__file__) in p or p == os.path.abspath(__file__) for p in live)
        print("ok: dead path flagged, live path not flagged")


def test_filter_transcripts_excludes_active_session():
    """The observer effect: reading a memory into a session writes it into that
    session's transcript, which a later scan then counts as a recall. The one
    case memgc can mitigate unconditionally is its OWN run -- the session it's
    running in keeps growing for as long as it runs, so excluding anything
    modified at/after the scan's start time always drops it."""
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        old = tmp / "old-session.jsonl"
        active = tmp / "active-session.jsonl"
        old.write_text('{"timestamp":"2020-01-01T00:00:00.000Z"}\n')
        active.write_text('{"timestamp":"2026-08-21T00:00:00.000Z"}\n')
        cutoff = os.path.getmtime(active)  # simulates "the scan started right as this file was touched"
        os.utime(old, (cutoff - 60, cutoff - 60))

        kept = filter_transcripts([str(old), str(active)], exclude_mtime_at_or_after=cutoff)
        assert str(old) in kept and str(active) not in kept, (
            "a transcript modified at/after the scan's own start time must be excluded by default"
        )

        kept2 = filter_transcripts([str(old), str(active)], exclude_sessions=["old-session"])
        assert kept2 == [str(active)], "--exclude-session must drop a named session regardless of its age"
        print("ok: filter_transcripts excludes the active (still-growing) session by mtime, "
              "and a named session by --exclude-session")


def test_undetermined_recall_never_evicted():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        cache_path = str(tmp / ".memgc-cache.json")
        plan = build_plan(str(tmp), transcripts_dir=str(tmp), vault_root="/nonexistent-vault",
                           skip_embeddings=True, cache_path=cache_path)
        rows = {r["name"]: r for r in plan["rows"]}
        mem_b = rows["mem-b"]
        assert mem_b["body_recalls"] is None
        assert mem_b["points"] >= 4, "fixture should earn evict-level points from dead-paths+age alone"
        assert mem_b["verdict"] != "evict", (
            f"a memory with unmeasured recall must never be proposed for eviction, got {mem_b['verdict']}"
        )
        assert "undetermined" in mem_b["reason"]
        print(f"ok: mem-b earned {mem_b['points']} points (would be 'evict') but is capped at "
              f"'{mem_b['verdict']}' because recall is undetermined")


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
        assert "mem-b" not in evicted_names, "unmeasured recall must never be evicted"

        remaining = set(os.listdir(tmp))
        for name in evicted_names:
            assert f"{name}.md" not in remaining
        trash_root = tmp / ".memgc-trash"
        assert trash_root.exists()
        moved_files = {p.name for sub in trash_root.iterdir() for p in sub.iterdir()}
        assert moved_files == {f"{n}.md" for n in evicted_names}
        print(f"ok: apply --yes moved only evicted files ({evicted_names}), mem-b/mem-c untouched")


def test_contradiction_stubbed_no_network():
    import pathlib
    with tempfile.TemporaryDirectory() as d:
        tmp = pathlib.Path(d)
        make_memory_dir(tmp)
        records = load_records(str(tmp))

        def fake_embed(text, timeout=10):
            # mem-a and mem-b get near-identical vectors; everything else differs.
            if "SUPERSEDED" in text or "thin reference memory" in text:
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
    test_recall_signals_and_dead_path()
    test_filter_transcripts_excludes_active_session()
    test_undetermined_recall_never_evicted()
    test_apply_dry_run_changes_nothing()
    test_apply_yes_moves_only_evicted()
    test_contradiction_stubbed_no_network()
    test_contradiction_undetermined_not_counted_as_no()
    test_cosine()
    print("\nALL TESTS PASSED")
