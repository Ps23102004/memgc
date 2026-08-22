"""memgc: a garbage collector for agent memory.

    python3 -m memgc plan <memory_dir> [--json]
    python3 -m memgc apply <memory_dir> [--yes] [--json]
"""
import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

from .contradiction import find_contradictions
from .parse import load_records
from .recall import filter_transcripts, find_transcripts, scan_transcripts
from .score import score_record
from .staleness import check_paths, extract_paths

HOME = os.path.expanduser("~")
DEFAULT_TRANSCRIPTS_DIR = os.path.join(HOME, ".claude", "projects")
# Memories may cite notes in a personal knowledge vault as `vault \`Some/Note.md\``.
# Point MEMGC_VAULT_ROOT at that vault (or pass --vault-root) to have those
# references dead-path checked too; unset, vault citations are simply skipped.
DEFAULT_VAULT_ROOT = os.environ.get("MEMGC_VAULT_ROOT", "")
DEFAULT_CACHE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  ".memgc-cache.json")


def parse_date_arg(s):
    """Accepts 'YYYY-MM-DD' or a full ISO timestamp; returns epoch seconds."""
    return datetime.fromisoformat(s).timestamp()


def build_plan(memory_dir, transcripts_dir=DEFAULT_TRANSCRIPTS_DIR, vault_root=DEFAULT_VAULT_ROOT,
               skip_embeddings=False, cache_path=DEFAULT_CACHE_PATH,
               exclude_sessions=(), since=None, before=None):
    records = load_records(memory_dir)

    scan_start = time.time()  # exclude THIS run's own (still-growing) session transcript by default
    transcripts = find_transcripts(transcripts_dir) if transcripts_dir and os.path.isdir(transcripts_dir) else []
    transcripts = filter_transcripts(transcripts, exclude_sessions=exclude_sessions, since_ts=since,
                                      before_ts=before, exclude_mtime_at_or_after=scan_start)
    recall_hits, total_sessions = scan_transcripts(transcripts, records)

    dead_counts, dead_detail = {}, {}
    for r in records:
        checked = check_paths(extract_paths(r.body), vault_root)
        dead = [raw for raw, _kind, exists in checked if not exists]
        dead_counts[r.name] = len(dead)
        dead_detail[r.name] = dead

    contradiction_pairs, embeddings_degraded, contradiction_undetermined = ([], True, 0)
    if not skip_embeddings:
        contradiction_pairs, embeddings_degraded, contradiction_undetermined = find_contradictions(records, cache_path)
    in_contradiction = {p["a"] for p in contradiction_pairs} | {p["b"] for p in contradiction_pairs}

    now = datetime.now(timezone.utc)
    rows = []
    for r in records:
        recall_info = recall_hits.get(r.name, {"index_mentions": 0, "body_recalls": None,
                                                "body_recall_dates": None, "last_seen": None})
        verdict, reason, points = score_record(
            r, recall_info, dead_counts[r.name], r.name in in_contradiction, total_sessions, now)
        rows.append({
            "name": r.name, "type": r.mem_type, "tokens": r.tokens_est,
            "index_mentions": recall_info["index_mentions"], "body_recalls": recall_info["body_recalls"],
            "body_recall_dates": recall_info["body_recall_dates"], "last_seen": recall_info["last_seen"],
            "dead_paths": dead_counts[r.name], "dead_path_list": dead_detail[r.name],
            "verdict": verdict, "reason": reason, "points": points,
        })

    return {
        "rows": rows,
        "total_sessions": total_sessions,
        "contradiction_pairs": contradiction_pairs,
        "contradiction_undetermined": contradiction_undetermined,
        "embeddings_degraded": embeddings_degraded,
        "memory_count": len(records),
    }


def _body_recalls_str(r):
    return "?" if r["body_recalls"] is None else str(r["body_recalls"])


def _reason_with_last_body_recall(r):
    """Appends the most recent body_recall date to the reason string so a
    suspiciously-recent single hit (e.g. from inspecting the memory yourself)
    is visible right next to the count, not just buried in --json output."""
    dates = r["body_recall_dates"]
    if not dates:
        return r["reason"]
    return f"{r['reason']} [most recent body recall: {max(dates)}]"


def print_report(plan):
    rows = sorted(plan["rows"], key=lambda r: (-r["points"], r["name"]))
    print(f"{'NAME':45} {'TYPE':10} {'IDX':>4} {'BODY':>4} {'DEAD':>5} {'VERDICT':7}  REASON")
    for r in rows:
        print(f"{r['name'][:45]:45} {r['type']:10} {r['index_mentions']:>4} {_body_recalls_str(r):>4} "
              f"{r['dead_paths']:>5} {r['verdict']:7}  {_reason_with_last_body_recall(r)}")

    evict = [r for r in rows if r["verdict"] == "evict"]
    review = [r for r in rows if r["verdict"] == "review"]
    never_recalled = [r for r in rows if r["body_recalls"] == 0]
    undetermined_recall = [r for r in rows if r["body_recalls"] is None]
    dead_path_memories = [r for r in rows if r["dead_paths"] > 0]
    tokens_total = sum(r["tokens"] for r in rows)
    tokens_evicted = sum(r["tokens"] for r in evict)
    pct = round(100 * tokens_evicted / tokens_total) if tokens_total else 0

    print()
    print(f"{plan['memory_count']} memories, {tokens_total // 1000}k tokens loaded every session.")
    print(f"{len(never_recalled)} were listed in the index but their body never surfaced once, "
          f"across {plan['total_sessions']} sessions ({len(undetermined_recall)} too short to measure).")
    print(f"{sum(r['dead_paths'] for r in rows)} reference paths that no longer exist "
          f"(across {len(dead_path_memories)} memories).")
    print(f"{len(plan['contradiction_pairs'])} contradiction pairs"
          + (f" ({plan['contradiction_undetermined']} candidate pair(s) undetermined -- "
             f"model gave no parseable answer)." if plan["contradiction_undetermined"] else "."))
    print(f"Proposed: evict {len(evict)} (review {len(review)} more) -> {pct}% smaller.")
    if plan["embeddings_degraded"]:
        print("(Ollama embeddings/LLM unavailable -- contradiction detection skipped.)")


def do_apply(memory_dir, yes=False, **plan_kwargs):
    plan = build_plan(memory_dir, **plan_kwargs)
    evict_rows = [r for r in plan["rows"] if r["verdict"] == "evict"]

    if not yes:
        print(f"DRY RUN -- would move {len(evict_rows)} file(s) to "
              f"{memory_dir}/.memgc-trash/<timestamp>/:")
        for r in evict_rows:
            print(f"  {r['name']}.md  ({r['reason']})")
        print("\nNothing was changed. Re-run with --yes to actually move these files.")
        return plan

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    trash_dir = os.path.join(memory_dir, ".memgc-trash", ts)
    os.makedirs(trash_dir, exist_ok=True)
    moved = []
    for r in evict_rows:
        src = os.path.join(memory_dir, r["name"] + ".md")
        if not os.path.isfile(src):
            continue
        shutil.move(src, os.path.join(trash_dir, r["name"] + ".md"))
        moved.append(r["name"] + ".md")

    print(f"Moved {len(moved)} file(s) to {trash_dir}/")
    print("To undo:")
    print(f"  mv {trash_dir}/*.md {memory_dir}/")
    return plan


def _add_common_args(sub):
    sub.add_argument("memory_dir")
    sub.add_argument("--json", action="store_true", help="machine-readable output")
    sub.add_argument("--transcripts-dir", default=DEFAULT_TRANSCRIPTS_DIR)
    sub.add_argument("--vault-root", default=DEFAULT_VAULT_ROOT)
    sub.add_argument("--skip-embeddings", action="store_true",
                      help="skip the Ollama embedding/contradiction stage")
    sub.add_argument("--exclude-session", default="", metavar="ID[,ID...]",
                      help="comma-separated transcript session id(s) to exclude from recall "
                           "(e.g. a session where you inspected a memory's body yourself)")
    sub.add_argument("--since", default=None, metavar="DATE",
                      help="only scan transcripts modified on/after this date (YYYY-MM-DD or ISO timestamp)")
    sub.add_argument("--before", default=None, metavar="DATE",
                      help="only scan transcripts modified on/before this date (YYYY-MM-DD or ISO timestamp)")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="memgc", description="A garbage collector for agent memory.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="read-only: print the eviction plan")
    _add_common_args(p_plan)

    p_apply = sub.add_parser("apply", help="move evict-verdict files to .memgc-trash (dry-run by default)")
    _add_common_args(p_apply)
    p_apply.add_argument("--yes", action="store_true", help="actually move files (default: dry-run)")

    args = parser.parse_args(argv)
    exclude_sessions = [s.strip() for s in args.exclude_session.split(",") if s.strip()]
    plan_kwargs = dict(transcripts_dir=args.transcripts_dir, vault_root=args.vault_root,
                        skip_embeddings=args.skip_embeddings, exclude_sessions=exclude_sessions,
                        since=parse_date_arg(args.since) if args.since else None,
                        before=parse_date_arg(args.before) if args.before else None)

    if args.command == "plan":
        plan = build_plan(args.memory_dir, **plan_kwargs)
        print(json.dumps(plan, indent=2)) if args.json else print_report(plan)
    elif args.command == "apply":
        plan = do_apply(args.memory_dir, yes=args.yes, **plan_kwargs)
        if args.json:
            print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
