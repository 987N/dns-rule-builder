"""Local operational index; the GitHub YAML remains the published rule source."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._backup_before_migration()
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
                    payload TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS releases (
                    release_id TEXT PRIMARY KEY, data_commit TEXT NOT NULL, code_commit TEXT NOT NULL,
                    path TEXT NOT NULL, created_at TEXT NOT NULL, metadata TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS release_names (
                    release_id TEXT PRIMARY KEY, display_version TEXT NOT NULL UNIQUE,
                    version_time TEXT NOT NULL, version_time_source TEXT NOT NULL
                );
            """)
        self._backfill_release_names()
        self._migrate_first_build_times()

    def _backup_before_migration(self):
        """Snapshot an existing pre-name database using SQLite's WAL-aware backup."""
        if not self.path.is_file() or not self.path.stat().st_size:
            return
        source = sqlite3.connect(self.path)
        try:
            tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "releases" not in tables or "release_names" in tables:
                return
            fd, name = tempfile.mkstemp(prefix=self.path.name + ".pre-migration-", suffix=".sqlite", dir=self.path.parent)
            os.close(fd)
            target = sqlite3.connect(name)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()

    @staticmethod
    def _version_time(metadata, created_at):
        for source, value in (("workflow_created_at", metadata.get("workflow_created_at")),
                              ("workflow_completed_at", metadata.get("completed_at")), ("local_created_at", created_at)):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is not None:
                    return parsed, source
            except (AttributeError, TypeError, ValueError):
                pass
        return None, "unknown"

    def _migrate_first_build_times(self):
        """Repair names using the earliest successful build evidence once."""
        with self._lock, self.connect() as db:
            if db.execute("SELECT 1 FROM kv WHERE key='first_build_names_v1'").fetchone():
                return
            # Keep the original index and names available for recovery.
            if db.execute("SELECT 1 FROM releases LIMIT 1").fetchone():
                fd, name = tempfile.mkstemp(prefix=self.path.name + ".pre-first-build-", suffix=".sqlite", dir=self.path.parent)
                os.close(fd)
                backup = sqlite3.connect(name)
                try:
                    db.backup(backup)
                finally:
                    backup.close()
            db.execute("BEGIN IMMEDIATE")
            evidence = {}
            for task in db.execute("SELECT message,updated_at FROM tasks WHERE kind IN ('build','generate_prepare') AND status='succeeded' ORDER BY updated_at"):
                try:
                    result = json.loads(task["message"])
                    rid = result.get("release_id")
                    moment = datetime.fromisoformat(task["updated_at"].replace("Z", "+00:00"))
                    if isinstance(rid, str) and moment.tzinfo is not None:
                        evidence.setdefault(rid, (moment, "first_successful_build"))
                except (AttributeError, TypeError, ValueError):
                    continue
            changes = []
            for row in db.execute("SELECT r.release_id,r.metadata,r.created_at,n.display_version,n.version_time FROM releases r LEFT JOIN release_names n USING(release_id)"):
                metadata = json.loads(row["metadata"])
                moment, source = self._version_time(metadata, row["created_at"])
                observed = evidence.get(row["release_id"])
                if not observed and not metadata.get("workflow_created_at"):
                    continue
                if observed and (source != "workflow_created_at" or moment is None or observed[0] < moment):
                    moment, source = observed
                if moment is None:
                    continue
                day = moment.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y.%m.%d")
                if row["display_version"] and row["display_version"].startswith(day + "-"):
                    db.execute("UPDATE release_names SET version_time=?,version_time_source=? WHERE release_id=?", (moment.isoformat(), source, row["release_id"]))
                else:
                    changes.append((moment, source, day, row["release_id"]))
            for _, _, _, rid in changes:
                db.execute("DELETE FROM release_names WHERE release_id=?", (rid,))
            for moment, source, day, rid in sorted(changes):
                names = db.execute("SELECT display_version FROM release_names WHERE display_version LIKE ?", (day + "-%",)).fetchall()
                sequence = max((int(row[0].rsplit("-", 1)[1]) for row in names), default=0) + 1
                db.execute("INSERT INTO release_names VALUES(?,?,?,?)", (rid, f"{day}-{sequence:02d}", moment.isoformat(), source))
            db.execute("INSERT INTO kv VALUES('first_build_names_v1','true')")

    @staticmethod
    def _assign_name(db, release_id, metadata, created_at):
        if db.execute("SELECT 1 FROM release_names WHERE release_id=?", (release_id,)).fetchone():
            return
        moment, source = Store._version_time(metadata, created_at)
        if moment is None:
            return
        day = moment.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y.%m.%d")
        names = db.execute("SELECT display_version FROM release_names WHERE display_version LIKE ?", (day + "-%",)).fetchall()
        sequence = max((int(row[0].rsplit("-", 1)[1]) for row in names), default=0) + 1
        db.execute("INSERT INTO release_names VALUES(?,?,?,?)", (release_id, f"{day}-{sequence:02d}", moment.isoformat(), source))

    def _backfill_release_names(self):
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT r.* FROM releases r LEFT JOIN release_names n ON r.release_id=n.release_id WHERE n.release_id IS NULL").fetchall()
            def order(row):
                moment, _ = self._version_time(json.loads(row["metadata"]), row["created_at"])
                return (moment.timestamp() if moment else float("inf"), row["release_id"])
            for row in sorted(rows, key=order):
                self._assign_name(db, row["release_id"], json.loads(row["metadata"]), row["created_at"])

    def version_names(self):
        with self._lock, self.connect() as db:
            return {row["release_id"]: row["display_version"] for row in db.execute("SELECT release_id,display_version FROM release_names")}

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def get(self, key: str, default=None):
        with self._lock, self.connect() as db:
            row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def put(self, key: str, value) -> None:
        with self._lock, self.connect() as db:
            db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, ensure_ascii=False)))

    def replace_draft(self, expected, updated) -> bool:
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM kv WHERE key='draft'").fetchone()
            current = json.loads(row["value"]) if row else None
            if current != expected:
                return False
            db.execute("INSERT INTO kv(key,value) VALUES('draft',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(updated, ensure_ascii=False),))
            return True

    def get_prefix(self, prefix: str) -> dict[str, object]:
        with self._lock, self.connect() as db:
            rows = db.execute("SELECT key,value FROM kv WHERE substr(key,1,?)=? ORDER BY key", (len(prefix), prefix)).fetchall()
            return {row["key"]: json.loads(row["value"]) for row in rows}

    def create_task(self, kind: str, payload: dict, *, dedupe_key: str | None = None, dedupe_terminal: bool = False, exclusive: bool = False) -> str:
        task_id = (str(uuid.uuid5(uuid.NAMESPACE_URL, f"dns-rule-builder:{kind}:daily:{payload['schedule_date']}"))
                   if payload.get("daily") and payload.get("schedule_date") else
                   str(uuid.uuid5(uuid.NAMESPACE_URL, f"dns-rule-builder:{kind}:{dedupe_key}")) if dedupe_key and dedupe_terminal else str(uuid.uuid4()))
        now = utc_now()
        with self._lock, self.connect() as db:
            if exclusive:
                active = db.execute("SELECT id,kind,payload FROM tasks WHERE status IN ('queued','running','polling','downloading') ORDER BY created_at LIMIT 1").fetchone()
                if active:
                    active_payload = json.loads(active["payload"])
                    same = active["kind"] == kind and (not dedupe_key or active_payload.get("dedupe_key") == dedupe_key)
                    if same:
                        return active["id"]
                    raise ValueError("已有规则更新或目标操作正在运行")
            if dedupe_key and dedupe_terminal:
                existing = db.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
                if existing:
                    return existing["id"]
            if dedupe_key:
                payload = {**payload, "dedupe_key": dedupe_key}
            db.execute("INSERT OR IGNORE INTO tasks(id,kind,status,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)", (task_id, kind, "queued", json.dumps(payload, ensure_ascii=False), now, now))
        return task_id

    def task(self, task_id: str):
        with self._lock, self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return self._task_dict(row) if row else None

    def has_running_task(self) -> bool:
        with self._lock, self.connect() as db:
            return db.execute("SELECT 1 FROM tasks WHERE status IN ('running','polling','downloading') LIMIT 1").fetchone() is not None

    def tasks(self, limit: int = 100):
        with self._lock, self.connect() as db:
            return [self._task_dict(row) for row in db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))]

    def next_queued_task(self):
        with self._lock, self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created_at ASC LIMIT 1").fetchone()
            return self._task_dict(row) if row else None

    @staticmethod
    def _task_dict(row):
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result

    def update_task(self, task_id: str, status: str, message: str = "", attempts: int | None = None):
        now = utc_now()
        with self._lock, self.connect() as db:
            if attempts is None:
                db.execute("UPDATE tasks SET status=?,message=?,updated_at=? WHERE id=?", (status, message[:1000], now, task_id))
            else:
                db.execute("UPDATE tasks SET status=?,message=?,attempts=?,updated_at=? WHERE id=?", (status, message[:1000], attempts, now, task_id))

    def update_task_payload(self, task_id: str, payload: dict):
        with self._lock, self.connect() as db:
            db.execute("UPDATE tasks SET payload=?,updated_at=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), utc_now(), task_id))

    def recover_interrupted(self):
        with self._lock, self.connect() as db:
            rows = db.execute("SELECT id,kind,payload FROM tasks WHERE status IN ('running','polling','downloading')").fetchall()
            for row in rows:
                payload = json.loads(row["payload"])
                resumable = (
                    row["kind"] == "build" and payload.get("phase") in {"dispatching", "polling", "downloading", "applying"}
                    or row["kind"] == "generate_prepare" and (isinstance(payload.get("state"), dict) or isinstance(payload.get("request_id"), str))
                    or row["kind"] in {"prepare_deploy", "manual_deploy", "rollback"}
                    and isinstance(payload.get("request_id"), str)
                    and isinstance(payload.get("release_id"), str)
                )
                status = "queued" if resumable else "interrupted"
                message = ("容器重启后将依据持久化请求和目标实际状态恢复；不会盲目激活" if row["kind"] in {"prepare_deploy", "manual_deploy", "rollback", "generate_prepare"} else "容器重启后恢复已有 GitHub 任务；不会重复触发") if resumable else "容器重启时任务未完成；请检查状态后重试"
                db.execute("UPDATE tasks SET status=?,message=?,updated_at=? WHERE id=?", (status, message, utc_now(), row["id"]))

    def add_release(self, release_id: str, data_commit: str, code_commit: str, path: Path, metadata: dict):
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT created_at,metadata FROM releases WHERE release_id=?", (release_id,)).fetchone()
            created_at = existing["created_at"] if existing else utc_now()
            if existing:
                old = json.loads(existing["metadata"])
                metadata = {**metadata, **{key: old[key] for key in ("summary", "origin") if key in old}}
            db.execute("INSERT OR REPLACE INTO releases(release_id,data_commit,code_commit,path,created_at,metadata) VALUES(?,?,?,?,?,?)", (release_id, data_commit, code_commit, str(path), created_at, json.dumps(metadata, ensure_ascii=False)))
            self._assign_name(db, release_id, metadata, created_at)

    def releases(self, limit=100):
        with self._lock, self.connect() as db:
            rows = db.execute("SELECT r.*,n.display_version,n.version_time,n.version_time_source FROM releases r LEFT JOIN release_names n ON r.release_id=n.release_id ORDER BY r.created_at DESC LIMIT ?", (limit,)).fetchall()
            return [{**dict(row), "metadata": json.loads(row["metadata"])} for row in rows]

    def dashboard_releases(self, candidate_id, limit=10):
        """Return only the release fields used by the dashboard."""
        with self._lock, self.connect() as db:
            rows = db.execute("""
                SELECT r.release_id, r.data_commit, r.created_at, n.display_version,
                       n.version_time, n.version_time_source,
                       json_extract(r.metadata, '$.completed_at') AS completed_at,
                       json_extract(r.metadata, '$.origin') AS origin,
                       CASE WHEN r.release_id=? THEN json_extract(r.metadata, '$.manifest.statistics.rule_count') END AS rule_count,
                       CASE WHEN r.release_id=? THEN
                         (SELECT count(*) FROM json_each(r.metadata, '$.manifest.category_status')) END AS category_count,
                       CASE WHEN r.release_id=? THEN json_extract(r.metadata, '$.manifest.deployment_allowed') END AS deployment_allowed,
                       CASE WHEN r.release_id=? THEN json_extract(r.metadata, '$.manifest.deployment_blockers') END AS blockers
                FROM releases r LEFT JOIN release_names n USING(release_id)
                ORDER BY r.created_at DESC LIMIT ?
            """, (candidate_id, candidate_id, candidate_id, candidate_id, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            manifest = {
                "statistics": {"rule_count": item.pop("rule_count")},
                "category_count": item.pop("category_count"),
                "deployment_allowed": bool(item.pop("deployment_allowed")),
                "deployment_blockers": json.loads(item.pop("blockers") or "[]"),
            }
            item["metadata"] = {
                "completed_at": item.pop("completed_at"),
                "origin": item.pop("origin"),
                "manifest": manifest,
            }
            result.append(item)
        return result

    def release_record(self, release_id):
        with self._lock, self.connect() as db:
            row = db.execute("SELECT path, data_commit FROM releases WHERE release_id=?", (release_id,)).fetchone()
            return dict(row) if row else None

    def release_history(self):
        with self._lock, self.connect() as db:
            rows = db.execute("""
                SELECT r.release_id, r.created_at, r.data_commit, n.display_version,
                       n.version_time, n.version_time_source, json_extract(r.metadata,'$.origin') AS origin,
                       json_extract(r.metadata,'$.summary') AS summary
                FROM releases r LEFT JOIN release_names n USING(release_id)
                ORDER BY r.created_at DESC, r.release_id DESC
            """).fetchall()
            deployed = dict(db.execute("""
                SELECT json_extract(payload, '$.release_id'), MAX(updated_at) FROM tasks
                WHERE status='succeeded' AND (kind='manual_deploy' OR
                      json_extract(payload, '$.application_result.phase')='auto_deployed')
                GROUP BY json_extract(payload, '$.release_id')
            """))
        return [{**dict(row), "summary": json.loads(row["summary"]) if row["summary"] else None,
                 "origin": row["origin"] or "历史记录", "deployed_at": deployed.get(row["release_id"])}
                for row in rows]
