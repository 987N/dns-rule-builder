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

## 正式构建与 Sentry 手动排除

- 部署后，通过规则台正式 `POST /api/build` 发起重建，任务 ID 为 `6cdb4bc6-bdd2-411f-86dc-c567c0c46a6e`。任务失败：`GitHub request failed: URLError`；`run_id` 和 `request_id` 均为空，没有创建 GitHub 规则构建 workflow。
- NAS 主机和规则台容器对 `api.github.com` 的 Fake-IP `198.18.0.71` 解析成功，但直接 HTTPS 请求超时。通过 VM104 现行 Mihomo 活动配置只读认证 controller `/version` 和 `/connections` 成功。与 NAS 10 秒请求并行，以 0.35 秒间隔轮询 11 秒时没有观察到 GitHub/Fake-IP 连接；VM104 `eth0` 上针对 `198.18.0.71:443` 的 11 秒 tcpdump 窗口也没有捕获数据包。
- NAS 主机到 Fake-IP 的路由查询为 `via 10.77.0.1`；VM104 到 Fake-IP 的路由查询为 `via 10.255.50.1`。VM104 TProxy nft 规则包含 `198.18.0.0/16` 转发至本地 `:7893`，但本次没有包到达 VM104。现有证据表明这次请求没有到达 Mihomo VM，不能进一步断定是 OPNsense 静态路由、策略路由还是防火墙的哪项配置导致。
- 排查期间未在生产容器配置代理变量，未更改 OPNsense、路由、防火墙、Mihomo、SmartDNS 或 DNS 规则。NAS 工作树中一组未提交的临时代理环境变量已清除；既有 WUD 标签改动保留。
- 本次未对 `o207216.ingest.sentry.io` 与 `o207216.ingest.us.sentry.io` 调用排除 API，也未保存或发布任何网络规则。正式构建失败时草稿仍干净，因此没有产生可绑定的成功任务报告，也没有可验证的两条排除结果。

## 结论与后续验收

应用代码、CI 和生产部署已完成；应用健康检查通过。由于生产 GitHub HTTPS 请求未建立，本轮没有完成用户要求的正式重建和两个 Sentry 域名的手动排除验收。恢复 NAS 经 OPNsense/Mihomo 的 Fake-IP 数据路径后，应通过 `/api/build` 重新构建，再对两个 EXACT 来源规则逐条调用排除 API，不传 `reviewer` 或 `reason`，确认连续成功且保持草稿状态，不发布网络规则。
