import json
import sqlite3
import stat

from dns_rule_builder.store import Store


def test_first_build_evidence_repairs_existing_names_once(tmp_path):
    path = tmp_path / "index.sqlite"
    store = Store(path)
    for rid in ("a", "b", "c"):
        store.add_release(rid, "data", "code", tmp_path, {"completed_at": "2026-11-16T01:00:00Z"})
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM kv WHERE key='first_build_names_v1'")
        for index, rid in enumerate(("b", "a")):
            time = f"2026-11-12T0{index}:00:00Z"
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)",
                       (rid, "build", "succeeded", "{}", json.dumps({"release_id": rid}), time, time, 0))
    migrated = Store(path)
    names = migrated.version_names()
    assert names["b"] == "2026.11.12-01"
    assert names["a"] == "2026.11.12-02"
    assert names["c"] == "2026.11.16-03"
    assert len(set(names.values())) == 3
    assert {r["release_id"]: r["version_time_source"] for r in migrated.releases()}["a"] == "first_successful_build"
    backups = list(tmp_path.glob("index.sqlite.pre-first-build-*.sqlite"))
    assert len(backups) == 1
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    assert Store(path).version_names() == names
    assert len(list(tmp_path.glob("index.sqlite.pre-first-build-*.sqlite"))) == 1


def test_new_workflow_creation_time_and_rebuild_stability(tmp_path):
    store = Store(tmp_path / "index.sqlite")
    store.add_release("a", "data", "code", tmp_path, {
        "workflow_created_at": "2026-11-12T15:59:00Z", "completed_at": "2026-11-12T16:01:00Z"})
    store.add_release("a", "data", "code", tmp_path, {
        "workflow_created_at": "2026-12-17T00:00:00Z"})
    assert store.version_names()["a"] == "2026.11.12-01"
    assert store.releases()[0]["version_time_source"] == "workflow_created_at"
