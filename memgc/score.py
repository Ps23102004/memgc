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
    points = 0
    reasons = []

    sessions = recall_info.get("sessions", 0)
    if sessions == 0:
        points += 3
        reasons.append(f"0 recalls in {total_sessions} sessions")
    elif sessions <= 2:
        points += 1
        reasons.append(f"only {sessions} recall(s) in {total_sessions} sessions")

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

    if points >= 4:
        verdict = "evict"
    elif points >= 2:
        verdict = "review"
    else:
        verdict = "keep"

    return verdict, "; ".join(reasons) if reasons else "no evict signals", points
