"""V2 integration checks use an isolated local store and fixture GitHub service."""
import io
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import yaml
from fastapi.testclient import TestClient

from dns_rule_builder.controller import validate_release_zip
from dns_rule_builder.target_runtime import TargetRuntime, TargetRuntimeError
from dns_rule_builder.web import create_app, Settings
from test_controller_web import (FakeGitHubService, fixture_project, custom_state, secrets_for,
                                 write_candidate, DATA_SHA, CODE_SHA, PROJECT)


@pytest.fixture
def admin(tmp_path):
    project = fixture_project(tmp_path / "project")
    fake = FakeGitHubService(project)
    settings = Settings(project, tmp_path / "data", "test", "demo", *secrets_for(tmp_path), False,
                        PROJECT / "config/targets-v4.yaml")
    app = create_app(settings, client_factory=lambda: fake, start_worker=False)
    with TestClient(app) as client:
        login = client.post("/login", json={"password": "private-admin-password-123"})
        client.headers["X-CSRF-Token"] = login.json()["csrf"]
        yield client, app.state.store, fake, project


def test_revision_automation_and_old_draft(admin):
    client, store, fake, project = admin
    store.put("draft", {"state": custom_state(), "dirty": False})
    data = client.get("/api/state").json()
    token = {"If-Match": data["draft_revision"]}
    new = custom_state()
    new["rules"][0]["domain"] = "new.example.org"
    saved = client.put("/api/draft", json={"state": new}, headers=token)
    assert saved.status_code == 200
    assert saved.json()["draft_revision"] != data["draft_revision"]
    assert client.put("/api/draft", json={"state": custom_state()}, headers=token).status_code == 409
    assert client.post("/api/save", json={}, headers=token).status_code == 409
    assert store.get("draft")["state"]["rules"] == new["rules"]
    assert not store.tasks()
    assert client.put("/api/automation", json={"build": 1}).status_code == 422
    options = {"check": False, "build": True, "publish": False}
    assert client.put("/api/automation", json=options).status_code == 200
    assert client.get("/api/state").json()["automation"] == options
    client.cookies.clear()
    assert client.get("/api/lookup?domain=example.org").status_code == 401


def test_quick_state_skips_candidate_verification(admin, monkeypatch, tmp_path):
    client, store, fake, project = admin
    store.put("draft", {"state": custom_state(), "dirty": False})
    rid = "a" * 64
    (tmp_path / "data/candidate").symlink_to(tmp_path / "data/releases" / rid)
    calls = []

    def verify(path):
        calls.append(path)
        return {"deployment_blockers": [{"reason": "fixture"}]}

    monkeypatch.setattr("dns_rule_builder.web.verify_manifest", verify)
    quick = client.get("/api/state?view=quick")
    assert quick.status_code == 200
    assert quick.json()["deployment"]["candidate_blockers"] is None
    assert calls == []
    full = client.get("/api/state")
    assert full.json()["deployment"]["candidate_blockers"] == [{"reason": "fixture"}]
    assert calls == [tmp_path / "data/releases" / rid]


def test_quick_state_projects_release_metadata(admin, monkeypatch, tmp_path):
    client, store, fake, project = admin
    store.put("draft", {"state": custom_state(), "dirty": False})
    rid, old = "a" * 64, "b" * 64
    root = tmp_path / "data"
    (root / "candidate").symlink_to(root / "releases" / rid)
    manifest = {"statistics": {"rule_count": 123}, "category_status": {"demo": {"large": "x" * 10000}},
                "deployment_allowed": True, "deployment_blockers": []}
    for release_id in (rid, old):
        store.add_release(release_id, DATA_SHA, CODE_SHA, root / "releases" / release_id,
                          {"manifest": manifest, "origin": "手动生成", "completed_at": "2026-12-20T00:00:00Z"})
    monkeypatch.setattr("dns_rule_builder.web.verify_manifest", lambda _: {"deployment_blockers": []})
    response = client.get("/api/state?view=quick")
    assert response.status_code == 200
    releases = {r["release_id"]: r for r in response.json()["releases"]}
    projected = releases[rid]["metadata"]["manifest"]
    assert projected["statistics"]["rule_count"] == 123
    assert projected["category_count"] == 1
    assert projected["deployment_allowed"] is True
    assert "category_status" not in projected
    assert "large" not in response.text
    assert releases[old]["metadata"]["origin"] == "手动生成"
    assert "category_status" in client.get("/api/state").json()["releases"][0]["metadata"]["manifest"]


@pytest.mark.parametrize("endpoint", ["files", "state"])
def test_manifest_verification_does_not_block_other_requests(admin, monkeypatch, tmp_path, endpoint):
    client, store, fake, project = admin
    store.put("draft", {"state": custom_state(), "dirty": False})
    rid = "a" * 64
    (tmp_path / "data/candidate").symlink_to(tmp_path / "data/releases" / rid)
    entered, release = Event(), Event()

    def verify(_path):
        entered.set()
        if not release.wait(5):
            raise RuntimeError("verification test timed out")
        return {"deployment_blockers": [], "artifact_sha256": {}}

    monkeypatch.setattr("dns_rule_builder.web.verify_manifest", verify)
    url = f"/api/files/{rid}" if endpoint == "files" else "/api/state"
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(client.get, url)
        try:
            assert entered.wait(3)
            assert pool.submit(client.get, "/healthz").result(timeout=2).status_code == 200
        finally:
            release.set()
        assert slow.result(timeout=3).status_code == 200


def test_lookup_comparison_and_history_import(admin, tmp_path):
    client, store, fake, project = admin
    initial = client.get("/api/state").json()
    ids = []
    for index, host in enumerate(["example.net", "new.example.org"]):
        state = custom_state()
        state["rules"][0]["domain"] = host
        archive = write_candidate(project, state)
        unpacked, manifest = validate_release_zip(archive, tmp_path / f"incoming{index}")
        rid = manifest["release_id"]
        ids.append(rid)
        dest = tmp_path / "data/releases" / rid
        dest.parent.mkdir(exist_ok=True)
        shutil.move(unpacked, dest)
        store.add_release(rid, DATA_SHA, CODE_SHA, dest, {"manifest": manifest})
    store.put("target_actual_status", {"targets": dict.fromkeys(["vm104-main", "nas-backup"], ids[0])})
    result = client.get("/api/lookup?domain=EXAMPLE.net.&connections=true").json()
    assert result["targets"]["vm104-main"]["matches"][0]["policy"] == "Foreign-General"
    assert result["connection_error"]
    body = client.post("/api/lookup", json={"domain": "example.net"})
    assert body.status_code == 200 and body.headers["Cache-Control"] == "no-store"
    assert body.json()["targets"] == result["targets"]
    service = client.get("/api/releases/domains", params={"release_id": ids[0], "category": "foreign_general"})
    assert [row["domain"] for row in service.json()["rules"]] == ["example.net"]
    assert len(client.get("/api/state").json()["release_history"]) == 2
    assert client.get("/api/lookup?domain=https://example.com").status_code == 422
    diff = client.get("/api/releases/compare", params={"left": ids[0], "right": ids[1]}).json()
    assert diff["added_count"] == diff["removed_count"] == 1
    assert client.post("/api/releases/restore", json={"release_id": ids[0], "baseline_release_id": ids[0]}).status_code == 422
    fake.state_bytes = yaml.safe_dump(custom_state(), sort_keys=False).encode()
    fake.state_sha = fake._blob_sha(fake.state_bytes)
    headers = {"If-Match": initial["draft_revision"]}
    response = client.post("/api/releases/draft", json={"release_id": ids[0]}, headers=headers)
    assert response.status_code == 200, response.text
    assert store.get("draft")["dirty"] and not store.tasks()
    assert client.post("/api/releases/draft", json={"release_id": ids[1]}, headers=headers).status_code == 409


def test_connections_filtered_before_leaving_target(monkeypatch):
    runtime = object.__new__(TargetRuntime)
    snapshot = {"connections": [
        {"metadata": {"host": "other.example.net"}, "chains": ["private"]},
        {"metadata": {"host": "EXAMPLE.NET.", "sourceIP": "private"}, "rule": "RuleSet",
         "chains": ["Japan"], "id": "private"}]}
    monkeypatch.setattr(runtime, "_mihomo_request", lambda target, path: io.BytesIO(json.dumps(snapshot).encode()))
    target = {"services": ["mihomo"]}
    assert runtime._domain_connections(target, "example.net")["connections"] == [{"chains": ["Japan"], "rule": "RuleSet"}]
    with pytest.raises(TargetRuntimeError):
        runtime._domain_connections(target, "*.example.net")


def test_fixed_route_renders_only_requested_region(tmp_path):
    import hashlib
    from test_target_runtime import _config, _make_envelope, RID, bundle_bytes
    from pathlib import Path
    runtime, target = _config(tmp_path, primary=True)
    source = tmp_path / "release-files"
    envelope = _make_envelope(source, target, primary=True)
    envelope["provider_policy_map"]["Demo"] = "RouteJP"
    envelope["provider_map"][0]["policy_group"] = "RouteJP"
    rules = source / "mihomo/rules.yaml"
    rules.write_text(rules.read_text().replace(",AI", ",RouteJP"))
    envelope["files"]["mihomo/rules.yaml"] = hashlib.sha256(rules.read_bytes()).hexdigest()
    rid = envelope["release_id"]
    runtime.stage("test-target", RID, rid, {"target_id": "test-target", "envelope": envelope}, bundle_bytes(source, envelope))
    target = runtime._target("test-target")
    rendered, _ = runtime._mihomo_config(target, rid, Path(target["configs"]["mihomo"]).read_bytes(),
                                         Path(target["managed_root"]) / "releases" / rid, envelope)
    config = yaml.safe_load(rendered)
    entry = next(g for g in config["proxy-groups"] if g["name"] == "RouteJP")
    assert entry["proxies"] == ["日本自动策略"]
    assert "RouteJP" not in runtime._managed_policy_groups(config, {"RouteJP"})


def test_restore_prepares_then_activates_only_after_approval(tmp_path):
    from test_target_v4 import _verified_release
    from dns_rule_builder.target_v4 import DeploymentCoordinator, SimulatedTarget, load_target_specs

    project = fixture_project(tmp_path / "fixture")
    data = tmp_path / "data"
    historical = _verified_release(tmp_path)
    raw, manifest = validate_release_zip(write_candidate(project, custom_state()), tmp_path / "incoming")
    running = data / "releases" / manifest["release_id"]
    shutil.move(raw, running)
    config = yaml.safe_load((PROJECT / "config/targets-v4.yaml").read_text())
    config["maintenance_disabled"] = False
    target_file = tmp_path / "targets.yaml"
    target_file.write_text(yaml.safe_dump(config))
    _, specs = load_target_specs(target_file)
    targets = {spec.target_id: SimulatedTarget(spec.target_id, current=running.name) for spec in specs}
    settings = Settings(project, data, "test", "demo", *secrets_for(tmp_path), False, target_file)
    app = create_app(settings, start_worker=False, deployment_factory=lambda: coordinator)
    store = app.state.store
    coordinator = DeploymentCoordinator(store, data, specs, targets, deployment_enabled=True)
    for path in (historical, running):
        store.add_release(path.name, DATA_SHA, CODE_SHA, path, {})
    draft = {"state": custom_state(), "dirty": True}
    store.put("draft", draft)
    with TestClient(app) as client:
        login = client.post("/login", json={"password": "private-admin-password-123"})
        client.headers["X-CSRF-Token"] = login.json()["csrf"]
        response = client.post("/api/releases/restore", json={
            "release_id": historical.name, "baseline_release_id": running.name})
        assert response.status_code == 202, response.text
        prepare = response.json()
        app.state.runner.run_task(prepare["task_id"])
        assert store.task(prepare["task_id"])["status"] == "succeeded"
        assert all(t.current == running.name for t in targets.values())
        approved = client.post("/api/deployment/manual", json={"request_id": prepare["request_id"]})
        assert approved.status_code == 202, approved.text
        app.state.runner.run_task(approved.json()["task_id"])
        task = store.task(approved.json()["task_id"])
        assert task["status"] == "succeeded", task["message"]
        assert all(t.current == historical.name for t in targets.values())
        assert store.get("draft") == draft
        assert next(row for row in store.release_history() if row["release_id"] == historical.name)["deployed_at"]


def test_bulk_policy_preview_and_revert(admin):
    client, store, fake, project = admin
    initial = client.get("/api/state").json()
    lines = "example.org,EXACT,foreign_general,Proxy\ninvalid.example,EXACT,foreign_general,Unknown"
    preview = client.post("/api/import-preview", json={"lines": lines}).json()
    assert not preview["ok"] and preview["rules"][0]["policy_group"] == "Proxy"
    assert preview["errors"][0]["line"] == 2
    saved = client.put("/api/draft", json={"state": custom_state()}).json()
    reverted = client.put("/api/draft", json={"state": initial["state"]},
                          headers={"If-Match": saved["draft_revision"]}).json()
    assert not reverted["dirty"] and not store.get("draft")["dirty"]


def test_regional_release_refuses_old_agent(monkeypatch, tmp_path):
    from dns_rule_builder.ssh_transport import SSHTransport
    from dns_rule_builder.target_v4 import TargetV4Error, load_target_specs
    _, specs = load_target_specs(PROJECT / "config/targets-v4.yaml")
    transport = SSHTransport(next(item for item in specs if "mihomo" in item.services))
    operations = []
    def old_agent(operation, *args):
        operations.append(operation)
        return {"ok": True}
    monkeypatch.setattr(transport, "_call", old_agent)
    with pytest.raises(TargetV4Error, match="固定区域"):
        transport.stage("unused", {"provider_policy_map": {"Demo": "RouteJP"}}, tmp_path)
    assert operations == ["status"]


def test_dashboard_update_pins_synced_rules_and_rejects_changed_draft(admin):
    client, store, _, _ = admin
    draft = {"state": custom_state(), "dirty": False, "base_sha": "b" * 40}
    store.put("synced", {"commit": DATA_SHA})
    store.put("synced_state", draft["state"])
    store.put("draft", draft)
    assert client.get("/api/updates/status").json()["enabled"] is False
    assert client.post("/api/updates/run", json={"release_id": "wrong"}).status_code == 422
    assert client.post("/api/updates/run", json={}, headers={"If-Match": "stale"}).status_code == 409
    changed = custom_state()
    changed["rules"][0]["domain"] = "changed.example.org"
    store.put("draft", {**draft, "state": changed, "dirty": True})
    assert client.post("/api/updates/run", json={}).status_code == 409
    store.put("draft", draft)
    response = client.post("/api/updates/run", json={})
    assert response.status_code == 202, response.text
    task = store.task(response.json()["task_id"])
    assert task["payload"]["data_commit"] == DATA_SHA
    assert task["payload"]["draft_blob_sha"] == draft["base_sha"]
    assert task["payload"]["intent"] == "generate_and_apply"
    assert len(task["payload"]["draft_state_sha256"]) == 64
