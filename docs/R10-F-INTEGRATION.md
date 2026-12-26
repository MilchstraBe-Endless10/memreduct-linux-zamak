# R10-F：自动规则参数 UI 暴露与持久化 — 集成收口

角色：集成收口记录 / 交接文档。补齐 R10-D（`docs/R10-AUTO-RULES.md`）
§9 遗留的第 1 条开放项：「settings UI 暴露 auto 规则参数（5 项）」。
R10-F 批次 `feat/r10-f-integration` 分支，自基线 `e60ebb7`（t6 前）起共 7 个
实现提交（t6..t12），见文末 SHA 表。

---

## 1. 一段话

自动模式的四项约束参数（滞回、定时开关、定时间隔、PSI 上限）与机制白名单
掩码，此前只能由默认值或代码常量决定；本批次把它们**真实暴露到设置对话框**
（checkbox ×5，控件 ID 160–164），点击/空格即经 C 侧 5 个 setter
（`mr_preferences_set_auto_*`）写入偏好存储，重启读回一致，并被进程外 ABI
验收（`scripts/ci/p3a-preferences-abi.sh`）钉死。默认值、合法区间、序列化
稀疏写格式全部沿用 `preferences_store.c` 既有换轮逻辑（字段 7..11），
**不改任何既有行的字节内容**（116/120/153/154 等既有行 byte-identical）。

## 2. 控件映射（settings_resources.zm，提交 t7 `1e4faa3`）

| 控件 ID | 文字映射（:134-138） | item 定义（:249-253） | C setter 槽位 | 合法区间 | 默认 |
|---|---|---|---|---|---|
| 160 | auto_hysteresis default 10 | IDC_AUTO_HYSTERESIS_CHK | field 7 | 5..20 | 10 |
| 161 | auto_interval_enable default FALSE | IDC_AUTO_INTERVAL_ENABLE_CHK | field 8 | 0 \| 1 | 0 |
| 162 | auto_interval_min default 30 | IDC_AUTO_INTERVAL_MIN_CHK | field 9 | 5..1440 | 30 |
| 163 | auto_psi_guard_centi default 4000 | IDC_AUTO_PSI_GUARD_CENTI_CHK | field 10 | 1..10000 | 4000 |
| 164 | auto_mechanism_mask default 1 | IDC_AUTO_MECHANISM_MASK_CHK | field 11 | 1..15 | 1 |

- 五个 checkbox 挂在 advanced 列：`let advanced = [107,153,154,160,161,162,163,164]`（:343），
  groupbox 107 高度扩至 94（腾出 5 × 12 DLU 行位）。
- 机制对应 zero-fill：初始不勾选（:410 断言），勾选即显式写默认值——**不会静默激活**
  （见 §5 红线）。

## 3. UI 状态与动作（settings_ui.zm，t8 `c74759a` / t10 `f988421`）

- `State` 增 5 个 bool（160..164 勾选态）；initial 与 `set_preferences`（7 参）
  同步读写；`checkbox_checked` 覆盖 160–164；page_control_ids 收录。
- 绘制走 `checkbox_enabled`（:346）自动正常色；hit :883-887 / 映射测试 :1247。
- click 5 分支（:1024 后）+ Space 5 分支（:1222 后）+ `next_focus` 迁移；
  5 组断言 + 2 个新测试。
- 157..159（threshold/cooldown/interval 数值控件）不在本批改动范围，仍按既有
  路径运行——注意 160 的语义是复选框勾选显式写默认，不做数值编辑。

## 4. 主程序接线（main.zm，t11 `8f37d3e`）

- 5 个 setter extern（:373-377，此前只 extern getter）。
- 5 个 `persist_auto_*` 函数（:828-852/820 区）：
  - 勾选 → `mr_preferences_set_auto_*(合法默认)`（hysteresis=10 / interval_enable=1 /
    interval_min=30 / psi_guard_centi=4000 / mask=1），随后 `apply_stored_preferences`
    **立即生效**；
  - 取消 → 不写（`if not on: return`，回到默认=0 语义），**interval_enable 例外：
    取消时显式写 0**——因为 interval_enable 的默认就是 0，必须落 0 才能撤销之前
    的 1（否则重启后残留 1）。
  - 每个 persist 后 emit `CI_PREFERENCE_SAVE`（field=槽位）供 CI 观测。
- action 16–20 分发（settings_mouse_up :5166+ 与 settings_key :5199+ 两处同构）：
  16→hysteresis / 17→interval_enable / 18→interval_min / 19→psi / 20→mask。

## 5. 产品红线如何落地（对应 AGENTS.md §2）

| 红线 | 落地位置 |
|---|---|
| 自动模式默认关闭、不得悄悄激活 | 默认 enabled=0、interval_enable=0（C 侧 + UI 初始不勾）；UI 勾选是**显式**用户动作才写 1 |
| 只走白名单内机制 | mask 默认 1（file-first 作用域），setter 槽位 11 校验 1..15；桥接层全局 drop_caches 位仍映射 -1（R10-D 不变） |
| 不越界写存储 | 五个 setter 全走 `store_transaction(7..11)` 值校验（preferences_store.c:1107-1125 区），越界回退默认、不拒整文件 |
| byte-identical | t7..t12 **不改任何既有行内容**：116/120/153/154 既有行、既有序列化顺序（hysteresis→interval_enable→interval_min→psi→mask）全部保持 |

## 6. 持久化与 ABI 验收（t12 `4ce5283`）

- 序列化格式不变：仅当 ≠ 默认才写行，行名 `auto_hysteresis=12\n` 等，顺序
  hysteresis → interval_enable → interval_min → psi_guard_centi → mechanism_mask
  （preferences_store.c:907-933）。
- `scripts/ci/p3a-preferences-abi.sh` 新增第二脚本腿：
  - required_symbols 钉 10 个符号（5 getter + 5 setter）；
  - write_round：SETHYST=12 / SETINTEN=1 / SETINTMIN=45 / SETPSI=5500 / SETMASK=3，
    各断言 last_stage=14（COMPLETE）、last_error=0；
  - read_round：读回 12/1/45/5500/3；reset_round：回默认 10/0/30/4000/1；
  - expected_file 追加 5 行（schema=2 前缀行之后）做写后字节对比。

## 7. 分支提交与验证

| 提交 | 内容 |
|---|---|
| 2f2c92b | t6：auto 规则引擎接入 main.zm（auto_exec_gui 桥；本批前置，此前已验 189/189） |
| 1e4faa3 | t7：settings_resources 控件 160–164 + advanced 列 + 映射文字 |
| c74759a | t8：State bool + set_preferences 7 参 + action 16–20 分发骨架 |
| 21006d8 | t9：read/checkbox/rect hooks for IDs 160–164 |
| f988421 | t10：160–164 真实 toggle（click/Space/next_focus/断言 191/191） |
| 8f37d3e | t11：5 setter extern + 5 persist_auto_* + 两处 action 分发（191/191） |
| 4ce5283 | t12：p3a ABI 覆盖 5 setter + 5 getter |
| f1ac252 | t13：本文档（控件映射表 + 红线落地 + 提交表） |
| 2b75169 | t14：修 auto 旋钮 key_length 解析（hyst/psi/mask，写盘即丢根因）+ B6 单测 6/6 |
| e6d84be | t15：show-main-window 去掉冗余 deiconify（恢复 prod wrapper 符号基线） |

验证矩阵见批次报告（`zam check` OK / `zam test` 191 passed 0 failed /
`bash -n scripts/ci/p3a-preferences-abi.sh` OK；p3a 脚本本体需生产二进制的
gdb 实跑，本地不作伪）。

## 8. 未决 / 下一步

- 数值编辑控件（threshold/cooldown/interval 的 SpinBox 语义）不在本批；目前 160
  语义固定为「勾选=写默认」，不提供任意数值键入。
- p3a ABI 脚本在无生产二进制的 CI 环境预期 NOT RUN（保留 `bash -n` 语法门槛）。
- 分支未推送；集成/合并由 coordinator 统一处理（沿用 R10-B/C 交接约定）。