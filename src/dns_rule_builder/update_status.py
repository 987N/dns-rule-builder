"""Summarize consecutive unresolved build review issues for the dashboard."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Asia/Shanghai")


def _day(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(LOCAL).date()
    except (AttributeError, ValueError, TypeError):
        return None


def update_status(tasks, automation, synced, *, today=None):
    """Tasks are newest first. Successful builds clear older review issues."""
    today = today or datetime.now(LOCAL).date()
    builds = [t for t in tasks if t.get("kind") in {"build", "generate_prepare"}
              and t.get("status") in {"succeeded", "blocked", "failed", "interrupted"}]
    latest = builds[0] if builds else None
    # A transient network failure does not resolve the last review issue.
    review_tasks = []
    for task in builds:
        if task.get("status") == "succeeded":
            break
        review = (task.get("payload") or {}).get("publish_review") or {}
        if review.get("publish_blockers"):
            review_tasks.append(task)
    blockers = {}
    active_keys = None
    for task in review_tasks:
        review = (task.get("payload") or {}).get("publish_review") or {}
        rows = [b for b in review.get("publish_blockers", []) if isinstance(b, dict)]
        if any(b.get("reason") != "rule or source review is required before publication" for b in rows):
            rows = [b for b in rows if b.get("reason") != "rule or source review is required before publication"]
        seen_keys = set()
        for b in rows:
            # Track each source signature separately when the set of rules changes.
            parts = [{**b, "rules": [rule]} for rule in b["rules"]] if b.get("rules") else [b]
            for part in parts:
                key = _key(part)
                seen_keys.add(key)
                if active_keys is not None and key not in active_keys:
                    continue
                if key not in blockers:
                    blockers[key] = {**part, "task_id": task.get("id"), "blocked_since": task.get("created_at"), "days": 1}
                else:
                    start = _day(task.get("created_at"))
                    if start:
                        blockers[key]["blocked_since"] = task["created_at"]
        active_keys = seen_keys if active_keys is None else active_keys & seen_keys
    for item in blockers.values():
        start = _day(item.get("blocked_since"))
        if start:
            item["days"] = max(1, (today - start).days + 1)
    return {"blockers": list(blockers.values()), "last_attempt": latest.get("created_at") if latest else None,
            "status": ("review_required" if blockers else latest.get("status") if latest else "unknown"),
            "message": latest.get("message") if latest and latest.get("status") != "succeeded" else None,
            "automation": automation, "synced_commit": (synced or {}).get("commit")}


def _key(blocker):
    # A changed source, raw signature, match scope or category is a new issue.
    rules = sorted((json.dumps(r, sort_keys=True, ensure_ascii=False) for r in blocker.get("rules", []) if isinstance(r, dict)))
    identity = {k: blocker.get(k) for k in ("reason", "category", "source_id", "detail")}
    identity["rules"] = rules
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
