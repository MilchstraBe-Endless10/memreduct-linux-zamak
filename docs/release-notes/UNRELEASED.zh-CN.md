# Mem Reduct Zamak — 未发布产品化草案

**状态：仅为草案 — 本文档不创建版本号、tag、Release 或安装包。**

本草案记录 v0.3.0-beta.1 之后的 R21 产品化工作。已验收的 production-release profile 与页缓存 gate 保持不变；跨进程、advise 与 workingset gate 仍默认关闭。

## 草案亮点

- **匿名页/ZRAM 回收为显式 opt-in**：快速清理与自动清理保持仅文件页。CLI 必须显式传入 `--allow-anon` 才启用有界匿名页回收；GUI 智能/深度确认页明确说明冷匿名页回收为 opt-in，只有点击执行后才启用；未指定策略时引擎默认关闭。
- **更清晰的审计与停止原因**：CLI 文本/JSON 报告增加 `anon_policy`、`allow_anon`、可读停止原因，以及既有候选审计字段（阶段、近期匿名页回读窗口/差值/速率/比例、`no_anon` 与 `telemetry_missing` 区分）。GUI 结果文案保留 R20 的 `refault_high` / `refault_unknown` 中英文说明。未知遥测继续保留为未知，不补零。
- **只读 anon/ZRAM 安装前预检**：`scripts/check-anon-preflight.sh` 只读报告 cgroup v2 能力、Swap 设备、ZRAM 健康与空间、`anon_runtime_ready`；缺失或不可读字段失败关闭，不写入系统。production-release preflight 摘要增加 `anon_policy=opt_in anon_default=off`。

## 不宣称 / 未执行

- R19-C 正式隔离效果实验（Issue #69）与 R20 真实匿名页/ZRAM 效果实验仍 **NOT RUN / BLOCKED**；本草案不宣称净收益、压缩节省或延迟改善。
- 本草案未执行宿主机 Swap/ZRAM 修改、PAGEOUT、全局 `drop_caches` 或系统文件安装。
- 与 Windows Mem Reduct 3.5.2 并非功能完全对等；PAGEOUT（M1）仍关闭，整页像素级对照仍 NOT PASS。

版本号、打包、校验和与公开发布需由 R22 单独决定并批准。
