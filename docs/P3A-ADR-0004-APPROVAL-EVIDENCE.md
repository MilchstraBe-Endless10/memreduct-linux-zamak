# P3A / ADR-0004 正式批准材料（条款对照表）

- **日期：**2026-12-11（本轮增量见文末「六、第二轮增量（2026-12-12）：恢复入口 GUI 接线」）
- **作者：**Agent B（P3A / ADR-0004 完整收尾），worktree 分支 `dev/b-p3a-adr-closure`（基线 `14a4abb`）；第二轮增量由 Agent A（恢复入口 GUI 接线）在 `dev/a-p3a-recovery-gui`（基于 PR #24 的 `accd575`）上完成。
- **目的：**为 ADR-0004 从 PROPOSED 转入正式批准提供逐条对照证据。本文件**不构成批准**；签署权在产品负责人（及 ChatGPT 独立复审）。
- **证据分级：**[T] = 自动化测试（`python3 -m unittest tests.test_preferences_store`，43/43 PASS）；[R] = 真机证据（2026-12-11 真实 Hyprland 会话，main 构建产物）；[C] = 代码审查定位（文件:行为）。
- **测试基线：**`tests/test_preferences_store.py` 43/43 PASS；全量 `python3 -m unittest discover -s tests` 672 OK（6 skipped、1 expected failure）；`zam check .` OK；`zam test .` 118/0；`zam build .` OK。Xvfb/XTEST 车道本机 NOT RUN（本机无 Xvfb），由 CI 车道覆盖。

## 一、安全条款对照

| ADR-0004 条款 | 实现位置 | 测试 / 证据 |
|---|---|---|
| §1.1 XDG→HOME 解析；词法 `.`/`..` 拒绝；选中 XDG 不可用时不回退 HOME | `resolve_config_root` + `path_is_lexically_safe`（native/preferences_store.c） | [T] `TestProductionPathResolution` 7 项（XDG 优先/相对 XDG 回退/缺失不回退/`..` 拒绝/unsafe XDG 拒绝/symlinked XDG 验证后接受） |
| §1.1 根目录 fd 校验（类型/UID/非 group-world-writable）；符号链接根目录打开后按 fd 验证 | `open_config_root`（open+fstat，UID/写位检查） | [T] `test_symlinked_xdg_root_is_allowed_after_target_validation`、`test_selected_unsafe_xdg_does_not_fall_back_to_home` |
| §1.2 openat2 `RESOLVE_BENEATH|NO_MAGICLINKS|NO_SYMLINKS`；仅 ENOSYS 退到 `openat+O_NOFOLLOW`；EINVAL 等失败关闭 | `safe_openat` | [T] `test_temp_residue_is_ignored_and_openat_fallback_is_used_only_on_enosys`（含 fallback 车道）；[C] EINVAL/权限错误不回退 |
| §1.2 app 目录严格 0700、euid、真实目录、非 symlink；`mkdirat(0700)`+EEXIST 重开重验 | `open_app_directory` + `directory_metadata_status` | [T] `test_app_directory_and_lock_symlink_are_never_followed`；[C] EEXIST→循环重验 inode |
| §1.2 配置/锁文件严格 0600、普通文件、nlink=1、euid；不自动 chmod 修复既有对象 | `leaf_metadata_status`；fchmod 仅用于本进程刚创建并验证的 inode（锁/临时/备份） | [T] `test_symlink_nonregular_and_permissions_are_distinguished_and_preserved`（0644 保持不改）、`test_lock_mode_type_and_link_count_are_rejected_without_repair` |
| §1.2 锁：`O_CREAT|O_EXCL` 新建可 fchmod；已存在对象绝不 chmod；`flock` 序列化；**永不 unlink 锁文件**；锁后 inode 复验 | `open_lock_file` | [T] `test_lock_is_private_and_persistent_across_transactions`（inode 持久、0600）、`test_two_process_updates_merge_under_persistent_flock`（双进程 flock 串行 + 字段合并） |
| §1.2 错误反馈不含绝对路径/内容/敏感环境变量 | 全部状态为数值枚举；UI 文案见 src/main.zm `preferences_*_feedback`（固定字符串） | [C]；[T] 枚举值断言贯穿全部测试 |
| §1.3 格式：ASCII 单行 key/value、≤4 KiB、重复/缺失/非法枚举/控制字节/畸形 = CORRUPT | `parse_preferences` | [T] `test_corrupt_configurations_block_writes_without_replacement`（6 类畸形） |
| §1.3 未知键忽略不进状态；显式保存时规范化 | `parse_preferences` + 序列化 | [T] `test_valid_read_and_unknown_keys_are_canonicalized_only_on_explicit_save`（`auto_clean=1`/`helper=/bin/sh` 无任何动作且被规范化清除） |
| §1.3/§5 未知更高 schema = UNSUPPORTED_SCHEMA，禁止降级覆盖 | `parse_schema` | [T] `test_unknown_future_schema_is_not_downgraded_by_reset_or_set` |
| §1.3/§6 test-only synthetic v0（`locale=`/`dark=`）纯迁移函数；生产不含 schema 0 | `mr_preferences_test_migrate_v0`（仅 `MR_PREFERENCES_TESTING` 编译） | [T] `test_synthetic_schema0_migration_is_a_pure_v1_mapping`、`test_production_loader_never_treats_schema0_as_supported`；[T] 生产 `nm -D` 无该符号（`test_production_library_contains_no_test_injection_symbol`） |

## 二、行为条款对照

| ADR-0004 条款 | 实现位置 | 测试 / 证据 |
|---|---|---|
| §2.1 类型化 Load/Store 状态（8 LoadStatus + 7 StoreStatus + 阶段/错误/rename/readback 内省） | `native/preferences_store.h` 枚举 + `last_*` 访问器 | [T] 全部状态码有独立断言，未合并为"缺省" |
| §2.2 保存事务：锁内重读→合并→`NO_CHANGE` 幂等→随机 0600 临时→短写/EINTR 循环→文件 fsync→`renameat`→目录 fsync | `store_transaction`（14 阶段） | [T] `test_short_write_and_eintr…`、`test_preferences_are_restored_in_a_fresh_process`；NO_CHANGE 幂等在多个测试断言 |
| §2.2/§2.3 rename 前失败 = FAILED_UNCHANGED + 仅清本事务 inode 临时文件 | `write_temp` + `remove_temp_if_owned` | [T] `test_write_and_file_fsync_failures_keep_old_file_and_clean_owned_temp`、`test_rename_before_failure…` |
| §2.2/§2.3 rename 失败 → 锁内安全回读后判定，不按 errno 猜 | `store_transaction` RENAME 阶段 | [T] `test_rename_before_failure_is_unchanged_and_rename_after_is_uncertain` |
| §2.2/§2.3 rename 后目录 fsync 失败 = VISIBLE_DURABILITY_UNCERTAIN + 回读协调；摘要匹配时仅重试目录 fsync | `store_transaction` + `pending_directory_sync` 路径 | [T] `test_directory_fsync_failure_reads_back_visible_value`（含同 inode 仅 fsync 重试成功） |
| §2.4/§4 非协作外部修改检测（pre-rename 重读比较）；残留 temp 不被读取不覆盖 | `PRE_RENAME_CHECK` 阶段；loader 只认固定名 | [T] `test_temp_residue_is_ignored…` |
| §3 启动 ABSENT 用默认值且不创建文件；损坏/不可读/未来 schema 运行默认值 + 状态显示 + 禁保存 + 不动原件 | `mr_preferences_load` + `adopt_absent_defaults(0)` | [T] `test_absent_uses_en_light_without_creating_config`、损坏/未来 schema 系列测试；[R] 真机 `load_status=1`（合法 0600 文件加载）与 `load_status=6`（权限不安全正确拒绝） |
| §3 损坏/未来 schema 的「备份并恢复默认值」：随机唯一 0600 `.preferences.bak.*` 精确备份（流式 ≤64 KiB、文件+目录 fsync）后才写默认值；>64 KiB / unsafe / unreadable / 权限不符 = RECOVERY_REQUIRED 且绝不触碰；备份失败不改原件 | `mr_preferences_recover` + `backup_original_bytes`（**本轮新增**） | [T] `test_recover_from_corrupt_backs_up_exact_bytes_then_writes_defaults`、`test_recover_from_future_schema_preserves_original_in_backup`、`test_recover_refuses_unsafe_and_unreadable_objects_without_touching_them`、`test_recover_refuses_sources_over_64_kib`、`test_recover_on_valid_or_absent_is_no_change`、`test_recover_backup_io_failure_keeps_original_and_cleans_up`、`test_recovered_state_survives_a_fresh_process` |
| §4 多实例：字段合并在锁内 last-writer-wins；锁跨事务持久、进程退出由内核释放 | `store_transaction` 锁覆盖全程 | [T] `test_two_process_updates_merge_under_persistent_flock`（language/theme 双进程各改一字段，最终两值并存） |
| §6 语言/主题四组合重启恢复（en/zh × light/dark） | 存储层子进程探针 | [T] `test_preferences_are_restored_in_a_fresh_process`（4 子测试）；GUI 层四组合由 CI Xvfb 车道 `scripts/ci/p3a-preferences-xvfb.sh`（本机 NOT RUN，无 Xvfb） |
| §7 UI 一致性：启动读一次、单一状态源、失败不先改 UI、状态应用仅当存储允许 | src/main.zm `apply_stored_preferences`/`preferences_store_may_apply`（本轮未改） | [C] + [T] CI 标记 `CI_PREFERENCE_SAVE` / `CI_PREFERENCES` 断言在 GUI/真机车道 |

## 三、待产品负责人批准的签署点（ADR-0004 仍为 PROPOSED，以下均未获批）

1. **ADR-0004 整体批准**：实现与条款对照如上；需 ChatGPT 独立复审 + 产品所有者签署，ADR 状态才能从 PROPOSED → ACCEPTED。
2. **产品默认语言/主题**：运行时默认为 `en + light`；ADR 建议默认 `zh-CN + light`。二者不一致，需所有者二选一并写入 ADR（未确认前不得描述为已批准的产品决定）。
3. **GUI 恢复入口接线**：`mr_preferences_recover` 存储层 API 与测试已就绪；`src/main.zm` / `src/settings_ui.zm` 的恢复按钮/二次确认文案未接线（该文件本轮由 Return 键修复线单写者占用，避免合并冲突）。接线属于独立后续轮次。
4. **未来 schema 降级的专门二次确认文案**：结构上由「独立恢复入口」承担，具体 UI 文案待批准时一并确认。
5. **ADR 修订记录**（同日新增，见 ADR-0004 文末）：schema 2 演进（含 F-05 稀疏写规则）、恢复 API、v0 test-only 迁移、generation/digest→整字节快照比较的实现同步——语义未改，需复审确认无越权改写。

## 四、本轮变更清单

- `native/preferences_store.c/.h`：新增 `mr_preferences_recover`（§3 备份恢复事务，新阶段 `STAGE_BACKUP=15`）、test-only `mr_preferences_test_migrate_v0` 纯迁移函数。
- `tests/test_preferences_store.py`：新增 9 项测试（恢复流程 7 项 + v0 迁移 2 项），34→43，全部 PASS；生产符号检查扩展。
- `docs/ADR/0004-user-preferences-persistence.md`：新增「修订记录」小节（事实同步，不改决策语义）。
- 本文件。

## 五、已知限制（如实声明）

- 本机无 Xvfb：Xvfb/XTEST GUI 车道 NOT RUN，由 CI 车道执行后为准。
- 恢复流程的 rename 后目录 fsync 失败分支与 `store_transaction` 共享故障注入原语，但因备份阶段会先消耗一次性目录 fsync 注入，该分支由代码审查（与已测的正常保存同构逻辑）背书，无独立注入测试。
- 两实例「同字段按锁顺序」「Reset 串行化」由 flock 串行化 + 锁内重读结构保证，已有双进程测试覆盖不同字段合并；同字段顺序竞争未单独构造确定性测试。
- 真机证据（load_status=1/6）来自 main 上的既有构建；本轮新增恢复 API 尚未经真机 GUI 验证（入口未接线，见签署点 3）。

## 六、第二轮增量（2026-12-12）：恢复入口 GUI 接线（签署点 3/4 的处置）

- **作者：**Agent A（P3A 集成与恢复入口研发），分支 `dev/a-p3a-recovery-gui`（基线 `accd575`，即 PR #24 键桥修复之上的堆叠分支；本 PR base=main，PR #24 合并后自然对齐）。
- **与 PR #21 的关系：**本分支按文件迁移了 513b92a（PR #21 head）中 `native/preferences_store.c/.h`、`tests/test_preferences_store.py`、ADR-0004 修订节与本文件的全部内容，落在干净的 #24 基线上。**本 PR 替代 PR #21 的内容**；#21 合并进 main 后即可关闭，无需保留。
- **接线内容（src/settings_ui.zm、src/main.zm）：**
  - 设置窗 Reset 模态（资源 701/702，焦点 106）确认为恢复入口：`load_status` 镜像进对话框（`set_load_status`）；ABSENT/VALID（0/1）走普通 `mr_preferences_reset`；CORRUPT/UNREADABLE/UNSAFE_OBJECT/OWNERSHIP_OR_MODE/PATH_UNAVAILABLE（2/3/5/6/7）确认后调用 `mr_preferences_recover`（CI 标记 `CI_RECOVER_CONFIRMED` → `CI_PREFERENCES_RECOVERED status=... error=... stage=...`）。
  - **未来 schema 专门二次确认：**`load_status=4`（UNSUPPORTED_SCHEMA）时，第一次确认只打开独立的第二次确认模态（`CI_RECOVER_SECOND_CONFIRMATION reason=future-schema`，文案「配置由更新版本创建。仍要恢复默认值？」+「恢复将先备份当前配置，并丢弃此版本无法读取的字段。」）；取消（702/Escape/点外部）不产生任何 I/O（`CI_RECOVER_CANCELLED no_system_change=true`），只有第二次确认才触发恢复。绝不静默覆盖/降级。
  - **成功后重载：**`status=0` 时重读存储值并刷新全部画布（`apply_stored_preferences` + `CI_LOCALE`），状态行显示「已备份原配置并恢复默认值。/ Original settings backed up; defaults restored.」。
  - **失败保留原文件：**存储层保证失败不触碰原件；UI 按状态码+错误类别区分中英文原因——无备份可恢复（对象不安全/权限不符，error 3/4）、备份校验失败（error 8 冲突）、IO 失败（error 7 过大/不可读；status=2 FAILED_UNCHANGED）、环境阻止（status=3）。
- **测试：**`src/settings_ui.zm` 新增 5 项内建断言（reset_note 文案、corrupt→恢复动作、未来 schema 二次确认全流程含键盘/取消、VALID/ABSENT 保持普通重置、不安全状态路由到恢复）；新增 `scripts/ci/p3a-recovery-gui-xvfb.sh`（Xvfb 三场景：corrupt→status=0+0600 备份、future schema→二次确认先取消后确认、symlink→status=5 原件不动，全部键盘注入）与 `scripts/ci/p3a-recovery-gui-hyprland.sh`（真机 Hyprland 车道，同样的安全约束）。
- **验证：**`zam check` OK；`zam test` 124/0；`python3 -m unittest discover -s tests` 681 OK（6 skipped、1 expected failure）；`zam build` OK（fresh ZAMAK_CACHE_DIR，#24 描述的缓存缺陷仍在，见下）。Xvfb 车道三场景 PASS（真实键盘注入）。真机 Hyprland（Wayland）R1/R2 PASS：真实键盘 F2/Tab/Return 经 PR #24 键桥到达设置窗，恢复成功与拒绝路径均有截图与 `CI_PREFERENCES_RECOVERED` 标记（status=0 error=0 stage=14；status=5 error=3 stage=5）。
- **签署点更新：**签署点 3（GUI 恢复入口接线）本轮已完成，待复审；签署点 4（二次确认文案）已按上文文案实现，同样待批准。ADR-0004 保持 **PROPOSED**，本文件不构成批准，签署权不变。**产品默认语言/主题之争（en+light vs zh-CN+light）维持 OPEN**：本轮未改变代码默认（en+light），亦未采纳 ADR 建议（zh-CN+light），留待所有者在批准时决定。
- **本轮已知限制：**`zam build/test` 在复用缓存目录时会链接失败（undefined reference），必须用 fresh `ZAMAK_CACHE_DIR`（与 PR #24 相同的工具链缺陷，本轮未修，属 zam 工具链文件域）；真机 Hyprland 的 `hyprctl dispatch` 在本机被 lua 处理层破坏（连 `dispatch workspace 7` 都报 lua 语法错误），车道因此依赖合成器映射自动聚焦 + 逐键前 PID/标题校验，关闭用 SIGTERM 兜底；未使用任何 root/清理路径。
