"""Load a verified historical release's editable data without changing the draft."""

import hashlib
import re

import yaml

from .controller import state_fingerprint, validate_state
from .engine import BuildError


def load_history_draft(manifest, project_root, client, stored=None):
    """Return validated state and fingerprint. Caller must verify the manifest first.

    Optional stored data must have data_commit, state and state_sha256. Otherwise
    read the immutable data commit from GitHub and verify the returned Git blob.
    """
    commit = manifest.get("data_revision")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise BuildError("历史版本缺少有效的数据提交")
    identity = manifest.get("identity_inputs", {})
    if identity.get("data_revision") != commit:
        raise BuildError("历史版本的数据提交与身份记录不一致")
    if stored is not None:
        if not isinstance(stored, dict) or stored.get("data_commit") != commit or not stored.get("state_sha256"):
            raise BuildError("本地历史草稿缺少完整的提交与指纹记录")
        state = validate_state(stored.get("state"), project_root)
        if state_fingerprint(state, project_root) != stored["state_sha256"]:
            raise BuildError("本地历史草稿指纹不匹配")
    else:
        raw, blob_sha = client.get_contents("rules-data/state.yaml", commit)
        if len(raw) > 2 * 1024 * 1024:
            raise BuildError("历史草稿超过大小限制")
        actual = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        if not isinstance(blob_sha, str) or actual != blob_sha:
            raise BuildError("历史草稿 Git blob 指纹不匹配")
        try:
            state = validate_state(yaml.safe_load(raw), project_root)
        except yaml.YAMLError as exc:
            raise BuildError("历史草稿 YAML 无效") from exc
    # apply_state writes this exact YAML representation into the build input.
    custom = yaml.safe_dump({"rules": state["rules"], "force_direct": state["force_direct"]},
                            allow_unicode=True, sort_keys=False).encode("utf-8")
    expected = identity.get("custom_rules_sha256")
    if not isinstance(expected, str) or hashlib.sha256(custom).hexdigest() != expected:
        raise BuildError("历史草稿自定义规则与版本构建指纹不匹配")
    return {"state": state, "state_sha256": state_fingerprint(state, project_root), "data_commit": commit}
