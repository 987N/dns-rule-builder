# Sentry 共享域名手动排除修复部署记录 — 2026-12-10

本次按用户授权提交、推送并部署 DNS 规则台修复，再通过正式 API 发起构建并验证两个 Sentry 域名的手动排除。应用修复和部署已完成；正式构建因 GitHub 网络请求超时而失败，因此两个域名的 API 手动排除验收仍未完成。

## 应用修复与发布

- 应用实现提交 `d19692df10e71c6135a46e59d082e857f3693000`（短 SHA `d19692d`），已推送 `main`。更早的既有提交 `b499e0d Update HomeLab NAS installation references` 也在发布历史中。
- 修复定时任务未保存 `draft_blob_sha` 和 `draft_state_sha256` 的问题。共享域名报告现在与冻结的同步草稿绑定；旧任务缺少快照时会提示重新构建。
- 手动排除改为逐条确认，不再要求填写审核人或理由。服务端继续绑定任务报告、来源哈希和 `EXACT` 匹配范围，并保留创建时间与旧记录兼容。
- 主 Agent 对应用完整测试集独立验收：`109 passed`；JavaScript 语法检查和 `git diff --check` 通过。GitHub [CI 与镜像工作流](https://github.com/987N/dns-rule-builder/actions/runs/48547512660)通过，镜像架构为 `linux/amd64`。
- 发布镜像为 `ghcr.io/987n/dns-rule-builder@sha256:d215894de9e748748d8aff04b2fca4e657ddde0ad9aa713826ff2bbe11770959`，OCI revision 为 `d19692df10e71c6135a46e59d082e857f3693000`。NAS 无法直连 GHCR，本次通过一次性、一天有效的 CI artifact 转运该精确 digest；artifact SHA-256 为 `ffc3a8a88225e2b9277ce62584a6b37016af0113e892e0b1cd5daee23cdc3ac8`。转运工作流已删除并清理。
- NAS 镜像更新提交 `ab0aef6`；生产 Compose 使用 commit SHA 标签、`pull_policy: never` 与 `restart: always`。NAS 加载后 image ID 为 `sha256:20038f2a41682e6bbf85f4e385893a3e039158a780e3defcce6fe46c2878eeb8`。生产容器为 healthy/running，restart count 为 0；NAS loopback 与 `https://rules.lclwf.date/healthz` 均返回 `{"status":"ok"}`。
- 更新前回退材料在 NAS `/vol1/1000/DockerData/_compose/stacks/dns-rule-builder/pre-update-20261210-d19692d/`；SQLite 在线备份在 `/vol1/1000/DockerData/dns-rule-builder/backups/pre-update-20261210-d19692d/controller.sqlite3`，`PRAGMA integrity_check` 为 `ok`，SHA-256 为 `8664931235b704455fcd24c9b989b3f454d5a5e097e4d29e2ed3a3f9b1f500b9`。

## 网络恢复、正式构建与 Sentry 手动排除

- 首次正式构建任务 `6cdb4bc6-bdd2-411f-86dc-c567c0c46a6e` 因 NAS 到 GitHub 的网络请求超时失败，未创建 workflow。透明链路排查记录见 HomeLab `network/artifacts/network-audit-2026-12-10/vm104-tproxy-before-iprule-repair.md`。
- 根因证据指向 VM104 的 systemd-networkd 重启清除了未在 `.network` 中声明的 router-services fwmark 规则。持久源配置为 `network/automation/router-services/systemd/networkd-router-services.conf`，由 `scripts/router-services.py` 安装；设置 `[Network] ManageForeignRoutingPolicyRules=no`，继续由现有 `networking` 脚本统一管理 nft、table 100 与 pref 10010。安装测试通过（1 项），Python 编译检查通过。NAS 容器未配置显式代理。
- 在用户授权下恢复 `ip -4 rule add pref 10010 fwmark 0x1/0x1 lookup 100`，并只重启 `systemd-networkd.service` 验证规则保留。重启后 NAS 容器无代理调用 `https://api.github.com/rate_limit` 返回 HTTP 200；Mihomo `/connections` 采样观察到来自 NAS `10.77.0.4` 的 GitHub 连接为 TProxy，透明 Fake-IP 路径恢复。
- 恢复后通过正式 `POST /api/build` 创建任务 `b6d3d47d-af55-4e00-8385-83ab67c3238a`，绑定规则数据 commit `6892e98934ba28573fbbb939103842f5bb0edb43`。GitHub [Actions run 48563654856](https://github.com/987N/dns-rule-builder/actions/runs/48563654856) 已完成且成功，pytest、规则快照验证、上游源读取及已发布基线验证步骤均通过。任务进入 `blocked`，因为发布审核报告含有恰好两条 v2fly/openai 的 `EXACT` 来源规则：
  - `o207216.ingest.sentry.io`，SHA-256 `ab29c9d189ee87732f6d60658f7a150c9f887485214cfe0ea9ad6e99ce2993a4`。
  - `o207216.ingest.us.sentry.io`，SHA-256 `ea839e9191bc88237c91b00ffc4a643cc6268ea8e81ac8871fd8266363c477b5`。
- 使用同一认证 session 连续调用两次 `POST /api/exclusions`，payload 仅包含 `category=openai`、各自 `domain`、`match_type=EXACT` 与该 `blocked_task_id`。两次 API 均返回 HTTP 200、`ok=true`，请求未包含 `reviewer` 或 `reason`。主 Agent 随后只读核对 SQLite：draft `dirty=true`，两条排除均绑定该 build task，来源为 `v2fly/openai/data/openai` 且 hash 匹配，记录中没有 `reviewer` 或 `reason`。
- 两条排除保留在未保存的规则草稿中；没有执行保存、同步或双目标发布，也没有改变当前已发布网络规则。

## 验收结论

应用修复已部署，网络透明路径修复已跨 networkd 重启验证。正式 build 成功产出审核报告，两个 Sentry EXACT 来源规则已通过 API 逐条手动排除，均不要求填写审核人或理由；最终 draft 保持 dirty，尚未发布网络规则。
