import sqlite3
import stat
import uuid
from types import SimpleNamespace

import pytest

from dns_rule_builder.controller import TaskRunner, validate_state
from dns_rule_builder.engine import BuildError
from dns_rule_builder.history import compare_history
from dns_rule_builder.store import Store
from test_controller_web import fixture_project, custom_state
from test_deployment_policy import manifest, changed


def test_names_are_stable_and_use_shanghai_day(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    a, b, c = ("a" * 64, "b" * 64, "c" * 64)
    for rid, timestamp in [(a, "2026-12-16T16:00:00Z"), (b, "2026-12-17T01:00:00Z"), (c, "2026-12-17T16:00:00Z")]:
        store.add_release(rid, "data", "code", tmp_path, {"completed_at": timestamp})
    store.add_release(a, "data", "code", tmp_path, {"completed_at": "2026-12-18T00:00:00Z"})
    assert store.version_names() == {a: "2026.12.17-01", b: "2026.12.17-02", c: "2026.12.18-01"}
    assert Store(tmp_path / "index.sqlite").version_names() == store.version_names()
    assert all(row["version_time_source"] == "workflow_completed_at" for row in store.releases())


def test_legacy_backfill_and_local_fallback(tmp_path):
    path = tmp_path / "index.sqlite"
    Store(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO releases VALUES(?,?,?,?,?,?)", ("b", "d", "c", "p", "2026-12-17T01:00:00Z", "{}"))
        db.execute("INSERT INTO releases VALUES(?,?,?,?,?,?)", ("a", "d", "c", "p", "2026-12-17T00:00:00Z", "{}"))
    store = Store(path)
    assert store.version_names() == {"a": "2026.12.17-01", "b": "2026.12.17-02"}
    assert store.releases()[0]["version_time_source"] == "local_created_at"


def test_legacy_database_is_backed_up_privately(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE releases(release_id TEXT PRIMARY KEY, data_commit TEXT, code_commit TEXT, path TEXT, created_at TEXT, metadata TEXT)")
        db.execute("INSERT INTO releases VALUES('a','d','c','p','2026-12-17T00:00:00Z','{}')")
    Store(path)
    backups = list(tmp_path.glob("legacy.sqlite.pre-migration-*.sqlite"))
    assert len(backups) == 1
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    with sqlite3.connect(backups[0]) as db:
        assert db.execute("SELECT release_id FROM releases").fetchone() == ("a",)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='release_names'").fetchone()
    Store(path)
    assert len(list(tmp_path.glob("legacy.sqlite.pre-migration-*.sqlite"))) == 1


def test_draft_compare_and_swap(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    assert store.replace_draft(None, {"state": 1})
    assert not store.replace_draft(None, {"state": 2})
    assert not store.replace_draft({"state": 0}, {"state": 2})
    assert store.replace_draft({"state": 1}, {"state": 2})
    assert store.get("draft") == {"state": 2}


def test_history_does_not_truncate():
    left = manifest(100)
    right = changed(left, 60)
    result = compare_history(left, right)
    assert result["added_count"] == len(result["added_rules"]) == 60
    assert not result["truncated"]["added_rules"]


def test_rule_policy_validation(tmp_path):
    root = fixture_project(tmp_path)
    state = custom_state()
    state["rules"][0]["policy_group"] = "Proxy"
    assert validate_state(state, root)["rules"][0]["policy_group"] == "Proxy"
    state["rules"][0]["policy_group"] = "missing"
    with pytest.raises(BuildError, match="未知策略组"):
        validate_state(state, root)


def test_automation_options_are_independent(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    runner = TaskRunner(store, tmp_path, tmp_path, lambda: None, start_thread=False)
    assert runner._automation_option("check")
    store.put("automation", {"check": False, "build": True, "publish": False})
    assert not runner._automation_option("check")
    assert runner._automation_option("build")
    assert not runner._automation_option("publish")
    runner._maybe_start_remote_check()


def test_restore_rejects_drift_before_and_after_preparation(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    old, new, target = "a" * 64, "b" * 64, "c" * 64
    current = [old]
    calls = []
    def prepare(*args):
        calls.append(args)
        current[0] = new
        return {"phase": "validated"}
    coordinator = SimpleNamespace(handlers={"main": SimpleNamespace(current_release=lambda: current[0])}, prepare=prepare)
    runner = TaskRunner(store, tmp_path, tmp_path, lambda: None, start_thread=False, deployment_factory=lambda: coordinator)
    request = str(uuid.uuid4())
    payload = {"release_id": target, "request_id": request, "restore_baseline": {"main": old}}
    current[0] = new
    with pytest.raises(BuildError, match="版本已变化"):
        runner._run_deployment_task("prepare_deploy", payload)
    assert not calls
    current[0] = old
    with pytest.raises(BuildError, match="版本已变化"):
        runner._run_deployment_task("prepare_deploy", payload)
    assert len(calls) == 1
    with pytest.raises(BuildError, match="版本已变化"):
        runner._run_deployment_task("manual_deploy", {"release_id": target, "request_id": request})


def test_started_restore_delegates_recovery_to_coordinator(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    release, old = "a" * 64, "b" * 64
    request = str(uuid.uuid4())
    store.put(f"restore-baseline:{request}", {"release_id": release, "targets": {"main": old}})
    store.put(f"deployment:{request}", {"phase": "rolling_back"})
    coordinator = SimpleNamespace(handlers={"main": SimpleNamespace(current_release=lambda: release)},
                                  run=lambda *args: {"phase": "succeeded"})
    runner = TaskRunner(store, tmp_path, tmp_path, lambda: None, start_thread=False, deployment_factory=lambda: coordinator)
    assert runner._run_deployment_task("manual_deploy", {"release_id": release, "request_id": request})["phase"] == "succeeded"
