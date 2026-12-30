# Mem Reduct Zamak — 未发布产品化草案

**状态：仅为草案 — 本文档不创建版本号、tag、Release 或安装包。**

本草案记录 v0.3.0-beta.1 之后的 R21 产品化与 R22 准备收口工作。已验收的 production-release profile 与页缓存 gate 保持不变；跨进程、advise 与 workingset gate 仍默认关闭。

## 草案亮点

- **匿名页/ZRAM 回收为显式 opt-in**：快速清理与自动清理保持仅文件页。CLI 必须显式传入 `--allow-anon` 才启用有界匿名页回收；GUI 智能/深度确认页明确说明冷匿名页回收为 opt-in，只有点击执行后才启用；未指定策略时引擎默认关闭。
- **更清晰的审计与停止原因**：CLI 文本/JSON 报告增加 `anon_policy`、`allow_anon`、可读停止原因，以及既有候选审计字段（阶段、近期匿名页回读窗口/差值/速率/比例、`no_anon` 与 `telemetry_missing` 区分）。GUI 结果文案保留 R20 的 `refault_high` / `refault_unknown` 中英文说明。未知遥测继续保留为未知，不补零。
- **只读 anon/ZRAM 安装前预检**：`scripts/check-anon-preflight.sh` 只读报告 cgroup v2 能力、Swap 设备、ZRAM 健康与空间、`anon_runtime_ready`；缺失或不可读字段失败关闭，不写入系统。production-release preflight 摘要增加 `anon_policy=opt_in anon_default=off`。
- **R19 会计与实验分析收口**：file 回收写入成功但实测 scope 减少为 0 时不再报 `OK`（保持 `PARTIAL`，执行接受与实测减少分离）；`memory.current` 不可读按 `telemetry_missing` 失败关闭；`no_progress` 纳入 early-stop；R19-C `analyze` 对 Control 自身 host refault/swap 超限标记 `control_host_io_violation` 使 block invalid。
- **真实主机受控验证**：R19-C 改为在当前真实主机的用户委托 cgroup v2 `app.slice` 内运行；预检与 dry-run 已通过，未启动 workload、未修改 Swap/ZRAM。R19-C/R20 受控测量先记录原始数据再作结论，本草案不宣称净收益、压缩节省或延迟改善。

## 不宣称 / 当前边界

- R19-C 与 R20 当前真实主机受控测量（Issue #69）以原始数据记录；测量完成前本草案不宣称净收益、压缩节省或延迟改善。
- 本草案未执行宿主机 Swap/ZRAM 修改、PAGEOUT、全局 `drop_caches` 或系统文件安装。
- 与 Windows Mem Reduct 3.5.2 并非功能完全对等；PAGEOUT（M1）仍关闭，整页像素级对照仍 NOT PASS。

版本号、打包、校验和与公开发布需由 R22 单独决定并批准；当前 PR 堆叠盘点与发布前检查清单见 `docs/R22-RELEASE-READINESS.md`。本草案未创建版本号、tag、安装包或校验和。
