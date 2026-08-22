"""Combine recall, staleness, and contradiction signals into a keep/review/evict
verdict per memory, weighted by type (a 'user' memory is more precious than a
'reference' one)."""
from datetime import datetime

# Higher discount = harder to evict.
TYPE_DISCOUNT = {"user": -3, "project": -1, "feedback": 0, "reference": 0}


def _parse_modified(modified):
    if not modified:
        return None
    try:
        return datetime.fromisoformat(modified.replace("Z", "+00:00"))
    except ValueError:
        return None


def score_record(rec, recall_info, dead_path_count, in_contradiction, total_sessions, now):
    """recall_info: {"index_mentions": int, "body_recalls": int|None, "last_seen": ...}.
    body_recalls is the real "was this actually used" signal -- index_mentions
    alone is defeated by an auto-injected memory index (see recall.py). A
    memory whose body was too short to measure (body_recalls is None) is
    NEVER scored toward "evict" on this axis -- unmeasured is not evictable."""
    points = 0
    reasons = []
    undetermined_recall = recall_info.get("body_recalls") is None

    if undetermined_recall:
        reasons.append("too short for a distinctive body phrase -- recall undetermined")
    else:
        body_recalls = recall_info["body_recalls"]
        index_mentions = recall_info.get("index_mentions", 0)
        if body_recalls == 0:
            points += 3
            reasons.append(f"listed in the index {index_mentions} time(s) but its body never surfaced once "
                            f"in {total_sessions} sessions")
        elif body_recalls <= 2:
            points += 1
            reasons.append(f"body recalled only {body_recalls} time(s) (indexed {index_mentions})")

    modified_dt = _parse_modified(rec.modified)
    age_days = (now - modified_dt).days if modified_dt else None
    if age_days is not None and age_days > 30:
        points += 1
        reasons.append(f"{age_days} days since modified")

    if dead_path_count:
        points += dead_path_count
        reasons.append(f"references {dead_path_count} path(s) that no longer exist")

    if in_contradiction:
        points += 2
        reasons.append("flagged in a contradiction pair")

    points += TYPE_DISCOUNT.get(rec.mem_type, 0)

    if undetermined_recall:
        verdict = "review" if points >= 2 else "keep"  # never evict what we couldn't measure
    elif points >= 4:
        verdict = "evict"
    elif points >= 2:
        verdict = "review"
    else:
        verdict = "keep"

    return verdict, "; ".join(reasons) if reasons else "no evict signals", points
