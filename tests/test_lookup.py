import json

import pytest

from dns_rule_builder.engine import BuildError, Builder, verify_manifest
from dns_rule_builder.lookup import lookup_domain, lookup_draft
from test_engine import make_project


def test_independent_policy_and_suffix_override(tmp_path):
    root, sources = make_project(tmp_path / "project")
    custom = {"rules": [
        {"domain": "example.com", "match_type": "SUFFIX", "category": "foreign_general", "policy_group": "AI"},
        {"domain": "api.example.com", "match_type": "EXACT", "category": "foreign_general"},
    ], "force_direct": []}
    (root / "data/custom-rules.yaml").write_text(json.dumps(custom))
    (sources / "rule/Surge/Demo/Demo.list").write_text("DOMAIN,sub.example.com\n")
    result = Builder(root, sources).build(tmp_path / "out")
    manifest = verify_manifest(result.output_dir)
    rows = manifest["identity_inputs"]["normalized_rules"]
    assert lookup_domain("sub.example.com", rows, manifest["provider_map"])["winner"]["policy_group"] == "AI"
    assert lookup_domain("api.example.com", rows, manifest["provider_map"])["winner"]["policy_group"] == "Foreign-General"
    preview = lookup_draft("sub.example.com", custom, manifest, root)
    assert preview["winner"]["policy_group"] == "AI"


def test_exact_rules_same_category_different_policies(tmp_path):
    root, sources = make_project(tmp_path / "project")
    rules = [{"domain": "one.example.net", "match_type": "EXACT", "category": "foreign_general", "policy_group": "AI"},
             {"domain": "two.example.net", "match_type": "EXACT", "category": "foreign_general"}]
    (root / "data/custom-rules.yaml").write_text(json.dumps({"rules": rules}))
    result = Builder(root, sources).build(tmp_path / "out")
    manifest = verify_manifest(result.output_dir)
    assert lookup_domain("one.example.net", manifest["identity_inputs"]["normalized_rules"], manifest["provider_map"])["winner"]["policy_group"] == "AI"
    rules[0]["policy_group"] = "Missing"
    (root / "data/custom-rules.yaml").write_text(json.dumps({"rules": rules}))
    with pytest.raises(BuildError, match="unknown policy_group"):
        Builder(root, sources).build(tmp_path / "bad")


def test_lookup_without_baseline_is_unreliable(tmp_path):
    assert lookup_draft("example.com", {}, None, tmp_path)["reliable"] is False
