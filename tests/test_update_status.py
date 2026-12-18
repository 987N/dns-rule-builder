from datetime import date

from dns_rule_builder.update_status import update_status


def task(id, date, rules, status="blocked"):
    return {"id": id, "kind": "build", "status": status, "created_at": date,
            "payload": {"publish_review": {"publish_blockers": [{"reason": "shared", "rules": rules}]}}}


def test_consecutive_review_issues_keep_latest_evidence_and_count_days():
    rules = [{"domain": "a.example", "raw_sha256": "abc"}]
    result = update_status([task("new", "2026-12-17T00:00:00Z", rules),
                            task("old", "2026-12-15T00:00:00Z", rules)], {}, {"commit": "abc"}, today=date(2026, 12, 17))
    blocker = result["blockers"][0]
    assert blocker["days"] == 3
    assert blocker["task_id"] == "new"
    assert blocker["blocked_since"] == "2026-12-15T00:00:00Z"


def test_changed_source_signature_and_success_clear_history():
    first = task("new", "2026-12-17T00:00:00Z", [{"domain": "a.example", "raw_sha256": "new"}])
    old = task("old", "2026-12-15T00:00:00Z", [{"domain": "a.example", "raw_sha256": "old"}])
    assert update_status([first, old], {}, {}, today=date(2026, 12, 17))["blockers"][0]["days"] == 1
    assert not update_status([{**first, "status": "succeeded"}, old], {}, {}, today=date(2026, 12, 17))["blockers"]


def test_transient_failure_preserves_review_without_generic_duplicate():
    review = task("old", "2026-12-15T00:00:00Z", [{"domain": "a.example"}])
    review["payload"]["publish_review"]["publish_blockers"].append(
        {"reason": "rule or source review is required before publication"})
    failed = {"id": "fail", "kind": "build", "status": "failed",
              "created_at": "2026-12-17T00:00:00Z", "payload": {}}
    result = update_status([failed, review], {}, {}, today=date(2026, 12, 17))
    assert len(result["blockers"]) == 1
    assert result["blockers"][0]["task_id"] == "old"
    assert result["blockers"][0]["days"] == 3


def test_removed_issue_does_not_count_old_occurrences():
    tasks = [task("new", "2026-12-17T00:00:00Z", [{"domain": "a.example"}]),
             task("other", "2026-12-16T00:00:00Z", [{"domain": "b.example"}]),
             task("old", "2026-12-15T00:00:00Z", [{"domain": "a.example"}])]
    result = update_status(tasks, {}, {}, today=date(2026, 12, 17))
    assert result["blockers"][0]["days"] == 1


def test_review_days_use_local_calendar_date_across_midnight():
    rules = [{"domain": "a.example", "raw_sha256": "abc"}]
    # 16:00 UTC is midnight the following day in Asia/Shanghai.
    tasks = [task("new", "2026-12-17T16:00:00Z", rules),
             task("old", "2026-12-16T15:59:59Z", rules)]
    same_day = update_status(tasks, {}, {}, today=date(2026, 12, 18))
    next_day = update_status(tasks, {}, {}, today=date(2026, 12, 19))
    assert same_day["blockers"][0]["days"] == 3
    assert next_day["blockers"][0]["days"] == 4
