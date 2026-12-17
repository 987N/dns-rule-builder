import hashlib
from pathlib import Path

import pytest
import yaml

from dns_rule_builder.controller import state_fingerprint
from dns_rule_builder.engine import BuildError, Builder, verify_manifest
from dns_rule_builder.history_draft import load_history_draft
from test_engine import make_project


ROOT = Path(__file__).resolve().parents[1]
COMMIT = "a" * 40


def fixture_data():
    state = {"schema_version": 1, "categories": {}, "rules": [
        {"domain": "example.com", "match_type": "SUFFIX", "category": "foreign_general"}
    ], "force_direct": [], "approved_exclusions": [], "shared_domain_reviews": []}
    custom = yaml.safe_dump({"rules": state["rules"], "force_direct": []}, allow_unicode=True, sort_keys=False).encode()
    manifest = {"data_revision": COMMIT, "identity_inputs": {
        "data_revision": COMMIT, "custom_rules_sha256": hashlib.sha256(custom).hexdigest()}}
    raw = yaml.safe_dump(state, allow_unicode=True, sort_keys=False).encode()
    sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    return state, manifest, raw, sha


class Client:
    def __init__(self, raw, sha):
        self.raw, self.sha = raw, sha

    def get_contents(self, path, ref):
        assert path == "rules-data/state.yaml" and ref == COMMIT
        return self.raw, self.sha


def test_load_history_from_pinned_commit():
    state, manifest, raw, sha = fixture_data()
    result = load_history_draft(manifest, ROOT, Client(raw, sha))
    assert result["data_commit"] == COMMIT
    assert result["state_sha256"] == state_fingerprint(result["state"], ROOT)
    assert result["state"]["rules"] == state["rules"]
    with pytest.raises(BuildError, match="Git blob"):
        load_history_draft(manifest, ROOT, Client(raw, "0" * 40))
    manifest["identity_inputs"]["custom_rules_sha256"] = "0" * 64
    with pytest.raises(BuildError, match="构建指纹"):
        load_history_draft(manifest, ROOT, Client(raw, sha))


def test_local_history_requires_matching_fingerprint():
    state, manifest, raw, sha = fixture_data()
    stored = load_history_draft(manifest, ROOT, Client(raw, sha))
    assert load_history_draft(manifest, ROOT, None, stored) == stored
    stored["state_sha256"] = "0" * 64
    with pytest.raises(BuildError, match="指纹"):
        load_history_draft(manifest, ROOT, None, stored)
