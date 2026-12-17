"""Read-only domain matching against verified release data and draft state."""

from __future__ import annotations

from typing import Any

from .engine import canonical_domain, load_yaml
from .provider_plan import compile_provider_plan


def lookup_domain(domain: str, normalized_rules: list[dict[str, Any]], provider_plan: dict | list | None = None) -> dict:
    """Return ordered matches. Pass a release's provider_map for actual ordering."""
    host = canonical_domain(domain)
    providers = provider_plan.get("providers", []) if isinstance(provider_plan, dict) else provider_plan or []
    ranks = {provider["name"]: rank for rank, provider in enumerate(providers)}
    names = {index: provider["name"] for provider in providers for index in provider.get("member_indices", [])}
    matches = []
    for index, rule in enumerate(normalized_rules):
        name = rule["domain"]
        if host == name or (rule["match_type"] == "SUFFIX" and host.endswith("." + name)):
            matches.append({**rule, "provider": names.get(index)})
    matches.sort(key=lambda r: (
        ranks.get(r["provider"], len(providers)),
        not (r.get("custom") and r["match_type"] == "EXACT"),
        not r.get("custom"), -len(r["domain"]), r["match_type"] != "EXACT",
        r.get("priority", 0), r.get("category", ""), r.get("line", 0),
    ))
    return {"domain": host, "winner": matches[0] if matches else None, "matches": matches, "reliable": True, "reasons": []}


def lookup_draft(domain: str, state: dict, manifest: dict | None, project_root) -> dict:
    """Project a draft onto the last verified upstream snapshot.

    Newly enabled categories and upstream changes need a build to establish
    their contents. The result is a preview, even when the snapshot is complete.
    """
    host = canonical_domain(domain)
    if not manifest or "normalized_rules" not in manifest.get("identity_inputs", {}):
        return {"domain": host, "winner": None, "matches": [], "reliable": False, "reasons": ["缺少已验证的运行版本规则"]}
    categories = load_yaml(project_root / "config/categories.yaml")["categories"]
    effective = {key: {**cfg, **state.get("categories", {}).get(key, {})} for key, cfg in categories.items()}
    baseline = manifest["identity_inputs"]["normalized_rules"]
    rules = []
    for row in baseline:
        category = row["category"]
        cfg = effective.get(category)
        if row.get("custom") or not cfg or not cfg.get("enabled"):
            continue
        rules.append({**row, "policy_group": cfg["policy_group"], "priority": cfg["priority"]})
    reasons = []
    identity = manifest["identity_inputs"]
    report = identity.get("exclusion_report")
    if report is None:
        reasons.append("运行版本缺少排除规则来源记录")
    else:
        old_exclusions = [r.get("exclusion") for r in report if r.get("origin") == "rules-data"]
        if old_exclusions != state.get("approved_exclusions", []):
            reasons.append("排除规则已变化，需要重新构建才能确认匹配")
    direct = identity.get("automatic_policy_inputs", {}).get("force_direct")
    if direct is None or sorted(state.get("force_direct", [])) != direct:
        reasons.append("直连范围已变化或缺少基准，需要重新构建确认")
    available = {row["category"] for row in baseline if not row.get("custom")}
    missing = [key for key, cfg in effective.items() if cfg.get("enabled") and cfg.get("source_file") and key not in available]
    if missing:
        reasons.append("运行版本未包含以下类别的来源规则：" + "、".join(missing))
    for index, item in enumerate(state.get("rules", []), 1):
        if not item.get("enabled", True):
            continue
        cfg = effective.get(item.get("category"))
        if not cfg or not cfg.get("enabled"):
            reasons.append("草稿包含未知或已停用类别")
            continue
        rules.append({"domain": item["domain"], "match_type": item["match_type"], "category": item["category"],
                      "policy_group": item.get("policy_group", cfg["policy_group"]), "priority": cfg["priority"],
                      "custom": True, "source": "custom", "source_file": "data/custom-rules.yaml",
                      "provider_name": cfg["provider_name"], "line": index})
    # Only overlapping rules can affect this host. Avoid compiling the entire
    # upstream snapshot for each interactive lookup.
    rules = [r for r in rules if host == r["domain"] or
             (r["match_type"] == "SUFFIX" and host.endswith("." + r["domain"]))]
    try:
        plan = compile_provider_plan(rules, effective)
        if plan["cycles"] or any(not row["resolved"] for row in plan["conflicts"]):
            reasons.append("草稿存在尚未解决的规则冲突")
        result = lookup_domain(host, rules, plan)
    except (ValueError, KeyError) as exc:
        reasons.append("草稿无法完成匹配排序：" + str(exc))
        result = lookup_domain(host, rules)
    result.update(reliable=not reasons, reasons=reasons, preview=True)
    return result
