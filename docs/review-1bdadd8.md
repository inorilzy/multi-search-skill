# multi-search-skill 全仓多模型审查清单（1bdadd8）

> **文档性质说明（与现行规范区分）：** 本文件是针对提交 `1bdadd837fd244ac7efd76594d4c87e2afbe90fc` 的历史全仓审查清单与修复跟踪台账，仅作为问题来源、证据边界记录和批次处置跟踪，**不是现行产品或接口规范**。现行实现与契约请以 [仓库 README](../README.md)、[CONTEXT.md](../CONTEXT.md) 及 [文档索引](README.md) 中的「现行文档」为准。
>
> **冻结与跟踪边界：** 下文「一」至「十」保留审查基准 `1bdadd8` 时的原始结论、证据分级、位置引用、验证边界与建议，不随后续代码修改重写历史正文；实际修复与验证进展统一记录在下方独立的「处理状态跟踪」区。

**审查提交** `1bdadd837fd244ac7efd76594d4c87e2afbe90fc`

**审查结论**　建议优先修复三个可能造成用户数据丢失、登录身份隔离失效或现有配置失效的问题。其次处理凭据退出、并发写入、命令行副作用、桌面端与 CLI 契约差异，以及 Windows 签名发布流程。

本报告汇合四份独立审查、一次源码汇总复核和首轮独立验收反馈。所有审查均针对同一提交，并对关键实现与现行契约做了只读源码复核；审查过程未修改仓库代码，未访问真实外部服务。

## 处理状态跟踪

本区独立于下方历史审查快照，用于记录各批次的实际处理与验收状态。第一批处理 P0，第二批按对话约定处理 M01、M02、M03、M12，第三批自第二批已验收提交 `eefca6ee` 继续，处理 M04、M05、M07（M07a/b）、M08、M09（M09a/b）、M10（M10a/b）、M11（M11a/b/c）（排除 M06 及后续低优先级与待验证项）。其余项见本区末表。

> **第一批阶段记录：** 三个 P0 修复及补充加固提交均已合入集成分支（基准 `b4ddeef` 至 `98013ae`，共 12 个代码/测试变更文件及本跟踪清单，未混入 M01–M12、L01–L07 或 V01–V07 的后续批次代码修改）。H01/H03 的 macOS 本机 Rust 单元及集成测试已完成复测通过（158/158），Windows/Linux 平台专项与真实宿主端到端仍未运行；独立最终验收尚未完成，本区**不预宣告最终验收通过**。

### P0 修复跟踪（第一批）

| 编号 | 问题摘要 | 当前状态 | 变更位置与提交 | 回归测试位置 | 已运行结果与未验证限制 |
|---|---|---|---|---|---|
| **H01** | 受管 Skill 更新会遗漏并可能删除 `agents/` 下的用户文件（含卸载保留预览漏报） | 已提交修复与权限探测测试加固，macOS 本机 Rust 回归通过（Windows/Linux 与真实宿主未运行，待独立最终验收） | 修复提交 `05cc98d`（集成 `e021a08`）：`desktop/src-tauri/src/skill_common.rs` 新增 `managed_parent_dirs_from()` / `managed_parent_dirs()` 并在 `safe_managed_paths()` 统一校验全部受管父目录与祖先；`desktop/src-tauri/src/skill_manage.rs` 重构 `unknown_entries()` 递归清点全部受管父目录、复制用户文件前补建父目录、透传 `Unknown` 阻断原因，卸载按受管父目录由深到浅非递归删空目录。测试加固提交 `99f3467`（集成 `1d067e5`）：`desktop/src-tauri/tests/skill_manage.rs` 将两项 Unix 权限用例改为 `RestoreMode` 保护下的实际访问探测（`agents/` 改设为 `0o311` 并以 `fs::read_dir` 探测、用户文件以 `fs::read` 探测）：实际触发 `PermissionDenied` 时保留阻断/失败断言，特权进程（如 `root` / `CAP_DAC_READ_SEARCH`）或忽略 POSIX 权限位文件系统绕过时校验正常更新与权限恢复，遇到非预期 I/O 错误直接 panic | `desktop/src-tauri/src/skill_manage.rs` 单元测试（`unknown_entries_discovers_unmanaged_items_across_all_managed_parent_dirs`）；`desktop/src-tauri/tests/skill_manage.rs:550–1085`（8 项：过期更新、确认覆盖、卸载预览与保留、Unix 符号链接/链接目录、带实际权限探测的不可读目录/不可读文件、Windows junction） | **macOS 本机 Rust 测试通过**（基于 `98013ae`，`rustc 1.99.1` / `cargo 1.99.1` / Apple Clang `21.0.0`；注：此前 `a7fbbc3` 阶段因缺工具链曾记 `NOT_RUN`）：`--lib` 63/63 通过（含 H01 新增单测）；`--test skill_manage` 24/24 通过（含全部 7 项 macOS/Unix H01 集成用例；当前非特权用户 `uid=501` 下 `0o311`/`0o000` 均实测返回 `PermissionDenied`，命中受限阻断/中止路径）。**未验证限制（`NOT_RUN`，不计通过）**：两项权限探测用例的特权绕过路径（`root` / `CAP_DAC_READ_SEARCH`）未触发；Windows junction 用例 `linked_agents_junction_never_modifies_external_files`（`#[cfg(windows)]`）在 macOS 未编译执行；Linux/Windows 平台及真实 Tauri 宿主端到端未运行 |
| **H02** | X 帖子正文缓存未按实际登录身份隔离 | 已提交修复、一次快照加固并通过离线单测（待独立最终验收） | 初始修复 `7af8f82`（集成 `1024057`）：`multi_search_mcp/src/plugins/base.py` 新增 `PlatformScraperSpec.cache_identity` 与 `cache_scope()`；`multi_search_mcp/src/plugins/builtin/twitter.py` 新增 `_twitter_cache_identity()` 计算有效会话 SHA-256 不可逆指纹，身份不可靠返回 `None` 禁复用；`multi_search_mcp/src/scrape/fetch.py` 在 `_scope_keys()` 纳入匹配平台凭据并隔离缓存。一次快照加固 `2eab75e`（集成 `3713b39`）：`multi_search_mcp/src/plugins/base.py` 新增 `PlatformCredentialSnapshot` 与 `PlatformScraperSpec.resolve_credential_snapshot()` / `resolve_cache_context()`；`multi_search_mcp/src/plugins/builtin/twitter.py` 新增 `_twitter_credential_snapshot()` 一次读取并产出规范化 Cookie 副本与指纹；`multi_search_mcp/src/scrape/fetch.py` 与 `multi_search_mcp/src/scrape/service.py` 经 `platform_credential` 在单次请求内复用该快照（同步登记日志脱敏且不修改共享 `config`/`keys`），消除作用域计算与抓取之间文件轮换的 TOCTOU 串号缓存污染 | `tests/test_h02_twitter_cache_isolation.py`（14 项：原有 10 项覆盖直接 URL 与非 Twitter 来源 Cookie 轮换/删除、同路径原位覆写/删除、不可靠身份禁复用、等价规整与无关凭据轮换复用、旧版缓存不误复用、显式 `source_id` 历史读取、环境变量覆盖与默认路径、非 Twitter 通道不变、过期重抓；新增 4 项覆盖显式路径、默认 `~/.mcp-twikit/cookies.json`、显式 `keys` 优先级路径的请求中 A→B 轮换一次快照 TOCTOU 回归，以及作用域计算时缺 Cookie 后续出现不写入可复用缓存） | **离线单测通过**（使用本机随附 Python 3.12.14，基于 `3713b39` 实测）：`tests/test_h02_twitter_cache_isolation.py` 14/14 通过（含 4 项一次快照与请求中轮换回归）；联合 `test_fetch_url_cache.py`、`test_twitter_fetch_flow.py`、`test_config_db.py` 39/39 通过；`test_architecture_regressions.py` + `test_docs_sync.py` 22/22 通过。**限制**：仅离线合成 Cookie 与桩抓取器验证，未使用真实 X 凭据、真实受限帖子或外部网络 |
| **H03** | 首次导入 X Cookie 会遮蔽已有用户 JSON 设置 | 已提交修复与回归测试，macOS 本机 Rust 回归通过（Windows/Linux 与真实宿主未运行，待独立最终验收） | 提交 `93567b4`（集成 `7e90101`）：`desktop/src-tauri/src/settings.rs` 开放 `pub(crate) fn read_write_base()` 并在 `read_legacy_object()` 去除前导 UTF-8 BOM（`\u{feff}`）；`desktop/src-tauri/src/cookie.rs` 的 `set_configured()` 在 `IMMEDIATE` 事务内统一通过 `settings::read_write_base()` 继承已有 `~/.multi-search/multi-search-config.json`，首次导入即使路径相同也写入首条记录，无变更删除不新建记录 | `desktop/src-tauri/tests/cookies.rs:244–477`（4 项：含 UTF-8 BOM 用户 JSON 首次导入继承与原文件不变及同路径首次建行、已有 SQLite 记录优先、无/损坏 JSON 不改动原文件、`MULTI_SEARCH_CONFIG` 隔离及损坏库/触发器回滚与删除场景）；`desktop/src-tauri/tests/settings.rs:1419–1435`（`first_save_inherits_utf8_bom_user_json`） | **macOS 本机 Rust 测试通过**（基于 `98013ae`，`rustc 1.99.1` / `cargo 1.99.1` / Apple Clang `21.0.0`；注：此前 `a7fbbc3` 阶段因缺工具链曾记 `NOT_RUN`）：`--test cookies` 12/12 通过（含 H03 全部 4 项新增用例）；`--test settings` 59/59 通过（含 `first_save_inherits_utf8_bom_user_json`；补入 Python 3.12.14 `python` 入口后，2 项 `1bdadd8` 既有 Rust/Python 互操作用例一并通过）；此前另已离线通过 Python 侧 `tests/test_config_db.py` 9/9。**未验证限制（`NOT_RUN`，不计通过）**：Windows/Linux 平台 Rust 套件未运行；尚未在真实 Tauri 宿主执行导入及 `cookie::import` 写入后由真实 Python CLI 读取的端到端验收；另有下方单独记录的既有风险（受管 Cookie 文件替换/删除早于数据库提交、失败时回滚仅限数据库，对应 M03，不在 H03 已解决范围内） |

### 单独记录的原有风险与本轮未验证边界

- **第一批遗留风险 M03**　第一批静态复核 `desktop/src-tauri/src/cookie.rs:191–195`（`import`）及 `202–212`（`delete`）时，文件变更早于 SQLite 打开与提交，事务回滚仅覆盖数据库。H03 仅处理首次配置迁移。第二批已补充文件失败恢复，验证范围见下方 M03。
- **平台与未运行边界（`NOT_RUN` 不计通过）：** 早期诊断（`a7fbbc3`）时本机（`macOS 27.0` / `Darwin 27.0.0 arm64`）缺少 Rust 与 Xcode 命令行工具链，H01/H03 曾记 `NOT_RUN`。补装锁定工具链（`rustup 1.29.4`、`rustc 1.99.1`、`cargo 1.99.1`、Apple Clang `21.0.0`）后，macOS 本机适用的 H01/H03 Rust 单元及集成测试已全部通过（158/158）；但以下范围仍为 **`NOT_RUN`**：Windows 平台与 `#[cfg(windows)]` junction 用例（`linked_agents_junction_never_modifies_external_files`）、Linux 平台、Unix 特权进程（`root` / `CAP_DAC_READ_SEARCH`）权限绕过分支，以及完整 Tauri 桌面宿主端到端，详情见下节。
- **离线验证边界：** 本轮 Rust 编译仅允许 Cargo 正常获取 `Cargo.lock` 锁定依赖（缓存就绪后亦验证 `--offline` 全通过）；所有 Rust 与 Python 测试及 `git archive` 基线对照本身均在临时目录离线运行，未使用真实凭据、真实用户配置、真实浏览器会话、真实 Tauri 宿主界面或外部网络服务。

### 复验前提与基线对照诊断

#### 1. Rust 工具链复测记录（H01 / H03：macOS 通过，Windows/Linux `NOT_RUN`）

- **历史环境记录（保留基线）：** 在 `a7fbbc3` 诊断阶段，本机（`macOS 27.0 (Build 26A425)` / `Darwin 27.0.0 arm64`）尚未安装 `rustc`/`cargo`/`rustup`、Xcode Command Line Tools、Cargo 缓存与本地容器，H01 与 H03 全部 Rust 测试当时记为 `NOT_RUN`。
- **当前实测平台与工具版本（基于集成提交 `98013ae`）：**
  - **平台与用户权限：** `macOS 27.0 (Build 26A425)` / `Darwin 27.0.0 arm64`，普通非特权用户 `uid=501`（实测临时目录 `chmod 0311` 触发 `read_dir` `PermissionDenied`，临时文件 `chmod 0000` 触发 `read` `PermissionDenied`）。
  - **Rust / Cargo：** 仓库 `rust-toolchain.toml` 锁定通道 `1.99.1`。工具位于 `~/.cargo/bin`（GUI 默认 `PATH` 未刷新包含该目录，登录 shell `zsh -lc` 包含）：`rustup 1.29.4 (373310ae7 2026-12-15)`、`rustc 1.99.1 (58cf8f9c3 2026-10-13)`、`cargo 1.99.1 (5f94df478 2026-08-27)`，激活工具链 `1.99.1-aarch64-apple-darwin`（未修改全局默认工具链、配置文件或任何锁文件）。
  - **C 编译 / 链接工具：** `xcode-select -p` 返回 `/Library/Developer/CommandLineTools`，`cc`/`clang` 为 `Apple clang version 21.0.0 (clang-2100.5.3.3)`（`Target: arm64-apple-darwin27.0.0`），正常编译 `rusqlite` `bundled`（`libsqlite3-sys v0.30.1`）。
  - **Python 互操作依赖说明：** macOS 默认 `PATH` 仅含 `/usr/bin/python3`（`3.9.6`）而无 `python` 可执行文件；`desktop/src-tauri/tests/settings.rs:560,584,697` 中 2 项 `1bdadd8` 既有互操作用例直接调用 `Command::new("python")`（CI 经 `.venv/bin` 提供 Python 3.12）。首次仅将 `~/.cargo/bin` 加入 `PATH` 运行时，`--lib`（63/63）、`--test cookies`（12/12）、`--test skill_manage`（24/24）均通过，`--test settings` 57/59 通过（H03 新增 `first_save_inherits_utf8_bom_user_json` 通过，上述 2 项既有互操作用例报 `No such file or directory`）；在 `PATH` 中同步加入含 `python`（`Python 3.12.14`）的目录后，全部 4 个目标 100% 通过。
- **当前实测统计（共 158 passed / 0 failed / 0 ignored；含一次联网拉取锁定依赖运行与一次 `--offline` 复跑，结果一致）：**
  - `--lib`：**63 passed; 0 failed; 0 ignored**（含 H01 单测 `skill_manage::tests::unknown_entries_discovers_unmanaged_items_across_all_managed_parent_dirs`）
  - `--test skill_manage`：**24 passed; 0 failed; 0 ignored**（含 H01 全部 7 项 macOS/Unix 集成用例；两项权限探测用例实测走非特权 `PermissionDenied` 受限阻断/中止路径）
  - `--test cookies`：**12 passed; 0 failed; 0 ignored**（含 H03 全部 4 项新增集成用例）
  - `--test settings`：**59 passed; 0 failed; 0 ignored**（含 H03 新增 `first_save_inherits_utf8_bom_user_json` 及 2 项既有 Rust/Python 互操作用例 `builtin_route_descriptions_match_python_defaults`、`python_cli_reads_desktop_written_settings_and_rejects_future_versions`）
  - 本轮 H01/H03 未出现编译错误或回归失败，未改动任何 Rust 源码、测试源码或锁文件。
- **可复用复测命令（macOS / Unix）：**

```bash
# 确保 ~/.cargo/bin 与提供 Python 3.12 `python` 的目录（如项目 .venv/bin）在 PATH 中：
export PATH="$HOME/.cargo/bin:<python-3.12-bin-dir>:$PATH"

# 完整编译并执行 H01 / H03 适用单元与集成测试（首次可拉取 Cargo.lock 锁定依赖；缓存就绪后可加 --offline）：
cargo test --manifest-path desktop/src-tauri/Cargo.toml \
  --locked --no-default-features --features test-fixtures \
  --lib --test skill_manage --test cookies --test settings
```

- **未执行平台与边界（`NOT_RUN`，均不计通过）：**
  - **Windows 平台与 junction 专项（`NOT_RUN`）：** `desktop/src-tauri/tests/skill_manage.rs:1049–1085` 中的 `linked_agents_junction_never_modifies_external_files` 仅在 `#[cfg(windows)]` 下编译并调用 `cmd.exe /C mklink /J`，macOS 宿主未编译执行，须在 Windows 环境单独复测：

```powershell
cargo test --offline --locked --manifest-path desktop/src-tauri/Cargo.toml `
  --no-default-features --features test-fixtures `
  --test skill_manage linked_agents_junction_never_modifies_external_files
```

  - **Linux 平台（`NOT_RUN`）：** 本机为 macOS arm64，尚未在 Linux 环境执行 Rust 单元与集成测试。
  - **Unix 特权权限绕过路径（`NOT_RUN`）：** `unreadable_agents_dir_blocks_update_and_preserves_old_dir` 与 `unreadable_user_file_in_agents_aborts_update_and_preserves_old_dir` 在本机非特权用户下执行了受限路径，特权用户（`root` / `CAP_DAC_READ_SEARCH`）或忽略 POSIX 权限位文件系统的绕过分支未实测。
  - **真实 Tauri 宿主与默认特性构建（`NOT_RUN`）：** 以上测试使用 `--no-default-features --features test-fixtures`，未构建桌面 GUI 窗口或在真实 Tauri 宿主端到端验证。

#### 2. Python 基线对照（`1bdadd8` vs `98004d3`：`tests/test_mcp_architecture.py`）

使用 `git archive` 分别导出 `1bdadd8` 与 `98004d3` 至临时目录，在清空环境（`env -i`）+ 临时 `HOME` + 内置 `Python 3.12.14` 下离线对比（全程不接触真实凭据、用户配置或外部服务）；`git diff 1bdadd8..98004d3` 确认 `tests/test_mcp_architecture.py`、`multi_search_mcp/src/support/config.py`、`scripts/test_isolation.py`、`scripts/run_tests.py` 与 `multi-search-config.json` 均无变更。

| 运行条件 | `1bdadd8` 实测结果 | `98004d3` 实测结果 | 关键观察 |
|---|---|---|---|
| 临时空 `HOME` 整模块（`unittest tests.test_mcp_architecture`） | 76 项中 1 项失败（`exit 1`） | 76 项中 1 项失败（`exit 1`） | 唯一失败均为 `PluginEntryLayerTests.test_load_config_missing_default_returns_empty_without_raising` |
| 临时空 `HOME` 单跑重点用例 | 1/1 FAIL（`exit 1`） | 1/1 FAIL（`exit 1`） | `resolve_config_path_source()` 落回 `dev_fallback`（仓库根 `multi-search-config.json`），返回 9 键非空字典而非 `{}` |
| 仓库隔离入口整模块（`isolated_test_environment` + `assert_clean()`） | 76/76 OK（`exit 0`） | 76/76 OK（`exit 0`） | 网络隔离无违规 |
| 仓库隔离入口单跑重点用例 | 1/1 OK（`exit 0`） | 1/1 OK（`exit 0`） | `resolve_config_path_source()` 命中 `user`，读到隔离器预写的 `{}` |

- **根因与定性：** `tests/test_mcp_architecture.py:1358–1361` 仅 mock 了 `config_module.resolve_config_path`，但 `multi_search_mcp/src/support/config.py:168–177` 的 `load_config()` 直接调用 `resolve_config_path_source()`，导致 mock 未生效。临时空 `HOME` 下无用户 JSON/SQLite 时落回源码树 `multi-search-config.json`（`dev_fallback`）而断言失败；仓库隔离入口 `scripts/test_isolation.py:561–568`（被 `scripts/run_tests.py` 调用）会在临时 `$HOME/.multi-search/multi-search-config.json` 预写 `{}\n` 并初始化空 `settings` 表，因而命中 `source="user"` 并返回 `{}`。两提交实测完全一致，确认该现象为 **`1bdadd8` 基线既有测试/隔离行为**，非本轮 P0 修复引入的回归。
- **可复制复测命令：**

```bash
# 在临时目录用 git archive 导出目标提交（REV=1bdadd8 或 98004d3），使用内置 Python 离线复现：
TMP=$(mktemp -d) && mkdir -p "$TMP/repo" "$TMP/home"
git archive "$REV" | tar -x -C "$TMP/repo"
# 1) 临时空 HOME 整模块 / 单跑重点用例（预期均复现 dev_fallback 失败）
(cd "$TMP/repo" && env -i PATH="$PATH" HOME="$TMP/home" USERPROFILE="$TMP/home" \
  "$PY" -B -m unittest tests.test_mcp_architecture)
(cd "$TMP/repo" && env -i PATH="$PATH" HOME="$TMP/home" USERPROFILE="$TMP/home" \
  "$PY" -B -m unittest tests.test_mcp_architecture.PluginEntryLayerTests.test_load_config_missing_default_returns_empty_without_raising -v)
# 2) 仓库隔离入口整模块 / 单跑复测（预期 76/76 OK 与 1/1 OK）
(cd "$TMP/repo" && env -i PATH="$PATH" HOME="$TMP/home" USERPROFILE="$TMP/home" \
  "$PY" -B - <<'PY'
import sys, unittest
from pathlib import Path
root = Path.cwd()
sys.path.insert(0, str(root))
from scripts.test_isolation import isolated_test_environment
with isolated_test_environment(source_root=root) as iso:
    for target in (
        "tests.test_mcp_architecture",
        "tests.test_mcp_architecture.PluginEntryLayerTests.test_load_config_missing_default_returns_empty_without_raising",
    ):
        res = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromName(target))
        assert res.wasSuccessful(), target
    iso.assert_clean()
PY
)
```

### 第二批修复跟踪（基准 `56a32a9`）

四项修复已合入集成分支。下表记录各工单在 macOS 上使用临时数据和合成凭据的离线回归结果，套件有重叠，未合计。Windows、Linux、真实浏览器、外部服务及真实 Tauri 宿主端到端均未运行。第二批独立终验待完成。

| 编号与修复提交 | 行为与边界 | 工单回归证据 |
|---|---|---|
| M01 `66f6a73` | `logout` 指定 `brave_dashboard` 或 `exa_admin` 时默认仅清除本地 Web 会话，重复退出返回 `removed: false`。仅删除读取时匹配的会话，保留并发新登录。删除 Exa 管理 Key 需显式指定 `--credential exa_admin --method api`，无参数退出仍删除搜索 Key。 | Python 85 项通过，`tests/test_m01_logout.py` 覆盖重复退出、三进程竞争、会话替换及其他凭据保留。 |
| M02 `45466e4` | `jina_key`、`firecrawl_key` 按抓取实际使用的 `jina`、`firecrawl` 凭据池计算缓存摘要。轮换或移除 Key 后不复用旧正文，匿名通道和显式 `source_id` 历史读取保持原行为。 | Python 32 项通过，含 `tests/test_m02_backend_cache.py`、Exa 和 H02 回归。额外运行 `tests.test_mcp_architecture` 时，`test_load_config_missing_default_returns_empty_without_raising` 失败，在 `56a32a9` 临时副本也复现，未计入通过数。 |
| M03 `79d4b15` | 导入和删除先校验设置，在 SQLite 写事务内更新设置，再备份并变更受管文件。文件操作失败回滚设置，提交失败恢复原文件或移除新文件。恢复本身失败时提示文件状态及备份位置，该分支未实测。 | Rust 76 项通过，含 H03 及 `desktop/src-tauri/tests/m03.rs` 的首次写入被拒、延迟外键提交失败、文件删除失败等场景。 |
| M12 `a6bedeb` | Python `credential_lock` 和 Rust `keys_file::update` 从重读凭据到原子替换持续持锁，网络请求在锁外执行。Unix 锁定父目录（`flock`），Windows 独占创建关闭自动删除的锁文件，等待上限 5 秒。 | Python 128 项、Rust 107 项通过。`tests/test_m12_credential_concurrency.py` 与 `desktop/src-tauri/tests/m12_credential_lock.rs` 覆盖跨进程及跨语言写入、退出后旧刷新失效、损坏文件保护和失败释放锁。 |

#### 第二批离线复测命令（仓库根目录）

```sh
# M01
python3 -m unittest discover -s tests -p 'test_*' -k test_m01_logout -k test_login_api -k test_login_oauth -k test_login_chrome -k test_twitter_chrome_login
python3 -m multi_search_mcp.cli logout --help

# M02
python3.12 -m unittest tests.test_m02_backend_cache tests.test_fetch_url_cache tests.test_h02_twitter_cache_isolation tests.test_architecture_regressions

# M03
cargo test --manifest-path desktop/src-tauri/Cargo.toml --locked --offline --no-default-features --features test-fixtures --test cookies --test settings

# M12
python3 -m unittest discover -s tests -p 'test_*' -k test_accounts_store -k test_keys_file -k test_login_api -k test_login_chrome -k test_login_oauth -k test_twitter_chrome_login -k test_parallel_balance_refresh -k test_m12_credential_concurrency
cargo test --offline --manifest-path desktop/src-tauri/Cargo.toml --no-default-features --features test-fixtures --lib m12_credential_lock
cargo test --offline --manifest-path desktop/src-tauri/Cargo.toml --no-default-features --features test-fixtures --test credentials --test accounts --test settings --quiet
```

### 第三批修复跟踪（基准 `eefca6ee`）

七项修复（覆盖 12 个子项：`M04`、`M05`、`M07a`、`M07b`、`M08`、`M09a`、`M09b`、`M10a`、`M10b`、`M11a`、`M11b`、`M11c`）已合入集成分支 `integration/multi-search-batch3-eefca6ee`（基准 `eefca6ee` 至 `2ef6550a`，排除 `M06`、低影响 `L01–L07` 及待验证项 `V01–V07`）。下表记录在 macOS arm64 上基于集成提交 `2ef6550a` 使用临时数据、合成凭据与假 CLI/桩服务的离线回归实测证据及未测边界；**第三批独立最终验收及前两批联合回归尚未完成，本区不提前声明终验通过**。

| 编号 | 当前状态与提交 | 实际行为变更 | 回归测试位置与实测证据（基于 `2ef6550a`） | 边界与未测平台（`NOT_RUN`） |
|---|---|---|---|---|
| **M04** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `15de61a`（集成 `e01208b`） | `multi_search_mcp/src/providers/xkit.py` 新增 `resolve_twitter_cookies_path()` 并在 `load_twitter_cookies()` 与 `providers/xkit_session.py` 共用，统一展开显式 `~/…`（含 `PathLike`）及默认 `~/.mcp-twikit/cookies.json`，保留内联 Cookie 对象与空字典旁路；`state/runtime.py`、`state/keys.py`、`xkit_session.py` 对齐路径空白裁剪；`plugins/builtin/twitter.py` 共享 `_select_twitter_credential()` 给搜索与 H02 缓存快照。 | `tests/test_m04_twitter_cookie_paths.py` **7/7 通过**（Python 3.12 实测），覆盖 `config`、`TWITTER_COOKIES_PATH`、`keys.json`（含 `twitter_cookies` 别名）`~/…` 路径与 `cwd/~/…` 陷阱目录、轮换与删除、优先级、空白裁剪、默认路径、内联对象及 H02 单次读取 TOCTOU 快照。 | 仅 macOS arm64 离线合成 Cookie 与桩客户端；**Windows / Linux、真实 X 凭据、外部网络及 `~user` 跨用户路径未测（`NOT_RUN`）**。 |
| **M05** | 已合入集成分支，macOS 离线 Rust 回归通过（待独立终验）；提交 `87e33de`（集成 `48c61da`） | `desktop/src-tauri/src/diagnostics.rs` 提取 `select_skill_cli(&CliStatus, bool)` 与 `CliDiscovery::skill_cli()`，`skill.rs` 新增 `SkillManager::check_skill_cli()`，供 `skill_plan`、`skill_status`、`skill_update` 共用：优先已就绪用户 PATH CLI；仅在无可读用户 PATH 注册后端且已验证受管 `execution` CLI 就绪时回退受管 CLI；保留版本/能力校验与 H01 非受管文件保护。 | macOS Rust 离线实测：`--lib` **73/73**（含 `diagnostics::tests::select_skill_cli_*` 5 项）、`--test linux_skill_install` **8/8**（含 `managed_cli::*` 5 项覆盖安装、状态、过期更新、PATH 优先与不兼容阻断）、`--test skill_manage` **25/25**（含 `missing_or_unmanaged_cli_blocks_plan_status_and_update_consistently` 及 H01 回归）。 | 当前在 macOS arm64 以 `UnsupportedPathStore` 模拟 Linux 不可读用户 PATH 后端并走 macOS 受管目录布局；**真实 Linux 宿主/文件系统（`~/.local/share/MultiSearch/cli`）、Windows 平台及真实 Tauri 宿主未测（`NOT_RUN`）**。 |
| **M07a** | 已合入集成分支，macOS 离线 Rust 与 JS 回归通过（待独立终验）；提交 `d90d92b`（集成 `b4c4d31`） | `desktop/src-tauri/src/oauth_login.rs` 在 `OAuthLoginStatus` 与 `LoginEvent::Complete` 保留 `needs_search_key`、`path_conflict` 及脱敏 `message`（完成事件无 `message` 时保留前置 `notice`），发送前重读盘/环境秘密并脱敏内联凭据；`desktop/ui/oauth-login.js` 严格按 `phase === 'complete' && next?.needs_search_key === true` 显示搜索 Key 提醒并做内联脱敏兜底；同步更新 `payloads.js`、`types.d.ts`、`contract-map.d.ts`。 | macOS Rust 实测 `--test m07_login_events` **7/7**（含 Parallel 真实 JSONL `needs_search_key`、`false`/缺字段旧事件兼容与凭据脱敏）、`--test oauth_login` **7/7**、`--test ui_contract` **4/4**（`emit_types_d_ts` 默认 ignored）、`--lib` 含 `oauth_login::tests::*` 7 项；Node 24 运行 `desktop/tests/m07-login-events.test.js` **5/5 通过**；另见下方 `desktop-check` 全量 JS / `typecheck` / `emit_types_d_ts` 实测。 | 使用假 CLI JSONL 夹具与桩 DOM；**Windows / Linux、真实 Parallel OAuth 设备码授权及真实 Tauri WebView 宿主未测（`NOT_RUN`）**。 |
| **M07b** | 已合入集成分支，macOS 离线 Rust 与 JS 回归通过（待独立终验）；提交 `d90d92b`（集成 `b4c4d31`） | `desktop/src-tauri/src/dashboard_login.rs` 与 `window.rs` 将 `dashboard_login` IPC 返回升级为结构化 `DashboardLoginResult`（`completed`、`path_conflict`、`message`、`effective_source`）；`oauth_login.rs` 仅对 `(Chrome, "twitter")` 转发 `TWITTER_COOKIES_PATH` 以检测环境路径冲突；`resolve_twitter_source()` 区分 `env`/`settings`/`keys_file` 及不可读配置；`api.js` 与 `desktop/ui/dashboard-login.js` 兼容旧布尔返回并展示路径冲突告警、脱敏说明与当前生效来源。 | macOS Rust 实测 `--test m07_login_events` **7/7**（覆盖无冲突 `keys_file`、`settings` 冲突、`TWITTER_COOKIES_PATH` 环境冲突及优先级与隔离、旧完成事件缺字段回退与脱敏）、`--lib` 含 `dashboard_login::tests::*` 3 项、`--test ui_contract` **4/4**；Node 24 运行 `desktop/tests/m07-login-events.test.js` **5/5 通过**；另见下方 `desktop-check` 全量 JS / `typecheck` / `emit_types_d_ts` 实测。 | 使用假 CLI、合成环境与桩 DOM；**Windows / Linux、真实 Chrome CDP 会话及真实 Tauri WebView 宿主未测（`NOT_RUN`）**。 |
| **M08** | 已合入集成分支，macOS 离线 Rust 回归与 `desktop-check` UI 套件通过（待独立终验）；提交 `298ff9c`（集成 `d2f2b44`） | `desktop/src-tauri/src/execution.rs` 新增防溢出 `SearchTimeoutBudget` 与 `search_timeout_budget()`，按 CLI 配置优先级（`MULTI_SEARCH_CONFIG` > `config.sqlite` > 用户 JSON > 默认值）汇总 `search` + 已启用 `rrf_model` 重排（上限 60s）+ 抓取时限（默认 60s、上限 300s）+ 10s 启动开销，并以 600s 封顶；超时分支保留已收到的 `@@progress` 事件，保持及时取消与子进程组清理；`desktop/ui/diagnostics.js` 将标签明确为「搜索超时 / 秒」并增加多阶段总时限说明。 | macOS Rust 实测 `--lib` 含 `execution::m08_budget::*` **4/4**（配置优先级、阶段组合、数值溢出/极端值封顶、可控延迟通过/超时/取消），`--test execution` **25/25**（含 `m08_search_timeout::*` 3 项：合法多阶段超过旧 `timeout+10s` 存活、超预算超时清理、中途取消清理）。`desktop/tests/m08-diagnostics.test.js` 在无 `node_modules` 的工作树未直接运行，已由下方 `desktop-check` 隔离副本全量 JS 645/645（含实际 `happy-dom` 登录诊断 63 项）与 `typecheck` 实测覆盖。 | 使用可控延迟假 CLI 与受控子进程；**Windows Job Object 清理、Linux 宿主、真实慢网络及真实 Tauri WebView 宿主未测（`NOT_RUN`）**。 |
| **M09a** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `50e6e14`（集成 `5a7b646`） | `multi_search_mcp/src/state/site_memory.py` 的 `SiteScraperMemory.reorder_backends()` 分别读取 `channel_row` 与旧版 `provider_row`：优先采用已置顶的 `channel_row`（通道显式重新置顶覆盖提供方优先级），否则继承已置顶的 `provider_row`；未置顶时合并两行有效冷却，普通通道历史行不再遮蔽旧版提供方置顶、优先级或冷却，保持「置顶优先于冷却」。 | `tests/test_m09_site_memory_and_call_stats.py` 中 `M09SiteMemoryMergeTests` **7/7 通过**（Python 3.12 实测），覆盖普通通道历史不遮蔽提供方置顶与冷却、重复通道抓取保留提供方置顶、通道重新置顶覆盖优先级、提供方优先级更新透传、通道独立冷却及置顶高于冷却。 | 仅 macOS arm64 离线临时 SQLite 验证；**Windows / Linux 及高并发真实抓取未测（`NOT_RUN`）**。 |
| **M09b** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `50e6e14`（集成 `5a7b646`） | `multi_search_mcp/src/scrape/scrape.py` 用内部 `_LOCAL_SKIP_KEY` 标记发请求前的本地跳过（Jina 匿名冷却、Firecrawl 已配置但无可用 Key、零预算 deadline/耗尽），在 `_scrape_with_context()` 与 `_log_attempt()` 保留错误诊断和 debug 日志（`status="skipped"`），但 `record_usage=False` 不再计入 `usage.sqlite` 调用与失败统计；已发请求后再遇本地跳过时仍正常计数。 | `tests/test_m09_site_memory_and_call_stats.py` 中 `M09LocalSkipCallStatsTests` **11/11 通过**（Python 3.12 实测），覆盖 Jina 匿名冷却、Firecrawl 无可用 Key、deadline/reserve 跳过、回退到下一实际后端、旧版 `jina` 冷却与 Key 重试、实际成功/失败正常计数、状态关闭不写库及与 M02 缓存隔离共存。 | 仅离线桩抓取器验证本机统计；**不代表真实服务商计费，Windows / Linux 及真实网络未测（`NOT_RUN`）**。 |
| **M10a** | 已合入集成分支，macOS 离线 Rust 回归通过（待独立终验）；提交 `3c8bf4a`（集成 `2ef6550`） | `desktop/src-tauri/src/balance.rs` 新增 `credentials_for()` 按 catalog 插件声明的 `web`+`balance_only` 能力推导最小凭据集，`balance.rs` 与 `usage.rs` 仅向匹配的 Brave/Exa 或全量刷新子进程传递 `BRAVE_DASHBOARD_COOKIE` / `EXA_DASHBOARD_COOKIE`（隔离无关服务商 Key 及 `TWITTER_COOKIES_PATH`）；`process.rs` 的 `ENV_SECRET_MARKERS` 新增 `"COOKIE"` 阻止控制台 Cookie 跨基础环境泄露并纳入输出脱敏。 | macOS Rust 实测 `--test execution`（含 `m10_credentials::m10a_balance_*`、`m10a_usage_*`、`m10_dashboard_cookies_never_cross_base_env_and_are_redacted_if_echoed` 3 项）、`--test balance` **6/6**、`--test usage` **14/14**、`--lib` 含 `process::tests::*` 6 项。 | 使用合成环境变量与假 CLI 验证；**Windows / Linux、真实 Brave/Exa 控制台会话及真实 Tauri 宿主未测（`NOT_RUN`）**。 |
| **M10b** | 已合入集成分支，macOS 离线 Rust 回归通过（待独立终验）；提交 `3c8bf4a`（集成 `2ef6550`） | `desktop/src-tauri/src/execution.rs` 将 `TWITTER_COOKIES_PATH` 纳入 `FETCH_CREDENTIALS`，按 `SearchTimeoutBudget.fetch_secs > 0`（正文抓取启用）门控抓取凭据下传：非 Twitter 搜索源在启用正文抓取时获得 `TWITTER_COOKIES_PATH` 以支持跨源 X 帖子正文抓取；`scrape_timeout=0` 禁用抓取时不传 `FETCH_CREDENTIALS`（仅当 `twitter` 被选为搜索源时保留其搜索凭据），无关凭据保持隔离。 | macOS Rust 实测 `--test execution`（含 `m10_credentials::m10b_non_twitter_search_passes_twitter_cookies_path_only_when_body_fetch_is_enabled` 及原有 18 项）、`--test test_search_credentials` **5/5**。 | 使用合成环境变量与假 CLI 验证；**Windows / Linux、真实跨源 X 抓取及真实 Tauri 宿主未测（`NOT_RUN`）**。 |
| **M11a** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `8270129`（集成 `7d8842e`） | `multi_search_mcp/src/plugins/login.py` 在 `login(method="api")` 入口先校验 `output_format in {None, "json", "human", "markdown", "text"}`，对 `--format jsonl` 等不支持格式在账号查找、读取 stdin、写入 `keys.json` 及余额探测前即抛出 `LoginError`（CLI 退出码 2，无持久化或网络副作用）。 | `tests/test_m11_cli_login_config_errors.py` 中 `M11aApiLoginFormatTests` **3/3 通过**（Python 3.12 实测），含真实 CLI 子进程验证不创建/不改动已有及损坏 `keys.json`、不读 stdin、不探测余额，且保留常规 `json`/`human`/`markdown`/`text` 输出。 | 仅 macOS arm64 离线临时目录验证；**Windows / Linux 终端交互与真实余额探测未测（`NOT_RUN`）**。 |
| **M11b** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `8270129`（集成 `7d8842e`） | `multi_search_mcp/cli.py` 新增 `_is_streaming_login()` 与 `_emit_streaming_login_error()`，顶层异常处理对流式登录（`oauth`/`chrome`）或 `--format jsonl` 改走事件发射器输出结构化 `{"event":"error","error_kind":...,"message":...}`（退出码 1），不再调用 `_write_payload` 二次抛错；`plugins/login.py` 为 `chrome` 登录补充与 `oauth` 对齐的存储/中断/未知异常兜底与脱敏。 | `tests/test_m11_cli_login_config_errors.py` 中 `M11bStreamingLoginErrorTests` **6/6 通过**（Python 3.12 实测），覆盖 CLI 边界未转换异常（`jsonl`/`text`）、Chrome 未预期异常、Firecrawl OAuth 损坏 `keys.json`/写入失败/正常完成、真实 CLI 子进程损坏 `oauth.json` 输出可解析 JSONL 错误及普通 API 登录错误回归。 | 使用合成损坏存储与受控写入失败；**Windows / Linux、真实 OAuth/Chrome 浏览器与外部网络未测（`NOT_RUN`）**。 |
| **M11c** | 已合入集成分支，macOS 离线 Python 回归通过（待独立终验）；提交 `8270129`（集成 `7d8842e`） | `multi_search_mcp/src/support/config.py` 的 `config_list()` 与 `config_bool()` 不再把原始 `{value!r}` 拼入 `ConfigError`，改为仅报告字段名、期望类型及实际类型名（含列表非字符串元素类型），防止 `disabled_sources` 等字段误填未标记密钥时向 stdout、stderr 与调试日志回显原值。 | `tests/test_m11_cli_login_config_errors.py` 中 `M11cConfigListAndBoolSafeErrorTests` **2/2 通过**（Python 3.12 实测），验证 `config_list`/`config_bool` 错误不含用户原值，且真实 CLI 子进程执行 `routes` 时合成标记不出现在 stdout、stderr、`--debug-log` 及 `~/.multi-search/logs/runs/*.jsonl`。 | 仅 macOS arm64 离线合成配置与临时日志目录验证；**Windows / Linux 平台未测（`NOT_RUN`）**。 |

- **桌面前端与类型契约补充实测（`desktop-check`，基于集成提交 `2ef6550a`）：** 使用临时 `pnpm` 安装 `npm@11`，在隔离副本按锁文件执行 `npm ci --ignore-scripts`，在 Node 24 与 Python 3.12 前置 `PATH` 下运行桌面 JS 套件 **645/645 通过**（含实际 `happy-dom` 登录与诊断用例 63 项）、`typecheck` 通过；Rust `--test ui_contract` **4/4 通过**，另独立运行 `emit_types_d_ts` 生成结果与提交一致。**未测边界**：未在真实 WebView / Tauri 桌面窗口宿主运行（`NOT_RUN`）。
- **文档同步检查（基于 `2ef6550a` + 本跟踪更新）：** `tests/test_docs_sync.py` **13/13 通过**，`scripts/check_glossary_paths.py` 通过。

#### 第三批离线复测命令（仓库根目录）

```sh
# Python（M04 / M09 / M11 + 文档同步）
python3 -B -m unittest tests.test_m04_twitter_cookie_paths tests.test_m09_site_memory_and_call_stats tests.test_m11_cli_login_config_errors -v
python3 -B -m unittest tests.test_docs_sync -v
python3 -B scripts/check_glossary_paths.py

# Rust（M05 / M07 / M08 / M10；确保 ~/.cargo/bin 与 Python 3.12 `python` 在 PATH 中）
cargo test --offline --locked --manifest-path desktop/src-tauri/Cargo.toml \
  --no-default-features --features test-fixtures,ts \
  --lib --test linux_skill_install --test skill_manage \
  --test m07_login_events --test execution --test ui_contract \
  --test balance --test usage --test oauth_login --test test_search_credentials

# 桌面 JS（无依赖单测可直接用 Node 运行；完整 happy-dom 与 typecheck 需按锁安装 desktop 依赖）
node --test desktop/tests/m07-login-events.test.js
# 在已按锁执行 `npm ci --ignore-scripts` 的 desktop 目录中：
npm --prefix desktop test
npm --prefix desktop run typecheck
```

### 其余审查项跟踪（前三批未修）

| 分类 | 包含编号与子项 | 当前状态 | 说明 |
|---|---|---|---|
| **中影响（M06）** | M06（M06a、M06b、M06c） | 仅记录（第三批明确排除，暂不修改） | Windows 签名发布与权限配置，留待后续批次处理 |
| **低影响与维护（L01–L07）** | L01（L01a、L01b）、L02、L03（L03a、L03b）、L04、L05、L06（L06a、L06b、L06c、L06d、L06e、L06f、L06g、L06h）、L07 | 仅记录（暂不修改） | 留待后续批次处理 |
| **待验证风险（V01–V07）** | V01（V01a、V01b）、V02、V03（V03a、V03b）、V04、V05、V06、V07 | 仅记录（待专项验证） | 尚缺运行证据，本轮不改代码 |
| **排除项与分歧裁决（E01–E08）** | E01、E02、E03、E04、E05、E06、E07、E08 | 已归档（不作缺陷处理） | 保留裁决与范围澄清依据 |

## 一、结论与修复优先级

| 优先级 | 建议处理事项 | 主要影响 | 验证状态 |
|---|---|---|---|
| P0 | H01　受管 Skill 更新遗漏 `agents/` 中的非受管文件 | 正常更新成功后可能永久丢失用户文件 | 静态确认 |
| P0 | H02　X 正文缓存未按实际登录身份隔离 | 切换账号后可能返回上一账号的缓存正文 | 换凭据缓存命中已实测，其他边界静态确认 |
| P0 | H03　首次导入 Cookie 遮蔽原有 JSON 配置 | 自定义路由、禁用来源、抓取设置等停止生效 | 配置优先级已实测，桌面写入路径静态确认 |
| P1 | M01、M02、M03、M04、M10、M12 | 会话残留、抓取凭据失配、部分提交、并发更新丢失 | 部分实测 |
| P1 | M05、M07、M08、M09、M11 | Linux 更新受阻、登录提示缺失、超时、偏好和统计错误、CLI 副作用 | 部分实测 |
| P1 | M06、V01 | Windows 签名产物无法通过手动工作流交付，签名权限过宽 | 配置静态确认，实际构建待验证 |
| P2 | L01–L07 | 低影响功能问题、可用性、文档与维护问题 | 静态确认 |
| 专项验证 | V02–V07 | 时序、脱敏、性能和进程生命周期风险 | 尚缺运行证据 |

上述编号沿用汇总稿，后缀 `a`、`b` 等用于区分不同根因。原汇总中的 3 个高影响、12 个中影响、7 个低影响编号是**问题分组**，不能将 22 个分组直接当作独立缺陷总数。一些分组还包含设计限制、文档漂移和维护事项。

### 证据标记

- **实测**　审查阶段独立验收使用临时数据报告了对应行为；本清单冻结记录该结论，未重新执行这些实验。
- **静态**　依据指定提交的源码、配置、测试定义及现行文档判断。没有把测试文件存在等同于测试通过。
- **混合**　验收员确认了部分行为，其余环节来自源码。每项分别说明边界。
- **待验证**　已找到风险条件或防护缺口，但仍缺少足以确认实际损害的证据。
- **置信度**　高表示存在明确分支、契约或实验依据。中表示实际影响仍依赖环境、调用时序或产品语义。置信度和严重度分别评价。

## 二、来源与原编号映射

### 2.1 独立报告

| 代号 | 模型 | 原始报告特点 |
|---|---|---|
| A | `codex/gpt-6.3-astra` | 七项主要发现，附触发条件、反证、置信度及模块覆盖限制 |
| B | `agy-tui/gemini-4-neon` | 覆盖桌面管理、抓取、凭据、并发、发布流程和文档，发现较多独有问题 |
| C | `auto/claude-opus-5-5` | 对发布流程、CLI 和跨平台目录进行了重点检查，逐模块记录盲区 |
| D | `workbuddy/glm-5.4` | 深入 Python 核心、状态、HTTP、进程和凭据，区分确定缺陷与假设性观察 |
| 汇总 | `codex/gpt-6.3-astra` | 对四份报告进行去重、源码复核、严重度调整和范围裁决 |

### 2.2 全部原编号对照

| 来源 | 原编号 | 本报告去向 |
|---|---|---|
| A | A-01、A-02、A-03、A-04 | H02、H03、M01、M02 |
| A | A-05、A-06、A-07 | M03、M04、L06a |
| A | 补充观察　账号并发、过度脱敏、路由顺序、历史资料 | M12、L03b、E04、E05 |
| B | H1、H2、H3 | M05、H01、H03 |
| B | H4、H5、H6 | H02/M02、M01、M06a/L01a/V01 |
| B | M1、M2.1、M2.2、M2.3、M3 | L02、M07a、M07b、V02、M08 |
| B | M4、M5、M6.1、M6.2、M6.3、M7 | M09a、L03a、M10a、V03、M10b、M11b |
| B | M8.1、M8.2、M8.3、M8.4 | M12、V04、L04、V05 |
| B | M9.1、M9.2、M9.3 | L05、L07、M09b |
| B | 第四节重复赋值、版本、页码、超时、旧路径 | L06g、L06b、L06c、L06a、L06d |
| C | C-01、C-02、C-03、C-04 | M06a/V01、M06b/M06c、L01a、M11a |
| C | C-05、C-06、C-07、C-08、C-09 | L06e、L05、L01b、L06b/L06f、M10b |
| D | D-1、D-2、D-3 | M11a、M11c/E01、M12 |
| D | O-1、O-2、O-3、O-4、O-5、O-6 | V06、V03、V07、L06h、E02、E03 |

严重度根据触发条件、影响范围、恢复难度和现有保护措施统一复评。没有按审查员投票决定，也没有把某位审查员未发现问题当作否定其他审查证据的依据。

### 2.3 路径约定

下文使用仓库相对路径。为便于阅读，采用以下前缀。

| 前缀 | 仓库相对目录 |
|---|---|
| `P/` | `multi_search_mcp/src/` |
| `R/` | `desktop/src-tauri/src/` |
| `U/` | `desktop/ui/` |
| `CLI` | `multi_search_mcp/cli.py` |

例如 `P/scrape/fetch.py:69–85` 表示 `multi_search_mcp/src/scrape/fetch.py` 第 69 至 85 行。

## 三、高影响问题

### H01　受管 Skill 更新会遗漏并可能删除 `agents/` 下的用户文件

**高严重度｜B-H2｜静态｜置信度高**

**位置**

- `R/skill_common.rs:66–89`
- `R/skill_manage.rs:105–139,174–195,244–289,341–361,397–452`
- `R/skill_manage.rs:547–567,679–702`
- `CONTEXT.md:78`
- `desktop/src-tauri/tests/skill_manage.rs:317,351–360`

**触发条件**

用户在受管 Skill 安装目录的 `agents/` 中增加自定义文件或嵌套目录，随后执行一次能够正常完成的 Skill 更新。

**预期与实际**

现行契约要求安装、更新和移除只触碰本工具写入并记录的文件。

`FILES` 包含 `agents/interface.yaml` 和 `references/` 中的文件。`unknown_entries()` 首先将受管文件的顶层目录从普通未知项中排除，接着只进一步清点 `references/`，没有清点 `agents/`。

更新流程仅备份识别出的已修改受管文件，并将未知项清单中的内容复制到暂存目录。验证新目录成功后，第 452 行递归删除旧目录。未识别的 `agents/` 自定义文件没有进入新目录，也没有进入该备份。

**影响**

更新成功且旧目录清理成功时，用户自定义文件可能永久丢失。正常的版本过期更新即可触发，不要求用户修改受管文件。

**反证与范围**

卸载使用非递归 `remove_dir`，无法删除非空目录。卸载的确定问题是保留预览 `will_keep` 漏报这些文件。B-H2 原文已区分卸载预览漏报和更新删除风险。

**修复建议**

根据完整受管文件路径生成目录清单，递归清点所有受管父目录，明确保留非受管文件。清点或复制失败时终止替换。

**回归重点**

在临时安装目录分别覆盖普通更新、确认覆盖、卸载、嵌套目录和清点失败。检查文件内容、备份、保留预览及最终目录。

### H02　X 帖子正文缓存未按实际登录身份隔离

**高严重度｜A-01、B-H4｜混合｜置信度高**

**位置**

- `P/scrape/fetch.py:69–85,107–158,196–203,244–259`
- `P/plugins/builtin/twitter.py:43–52`
- `P/state/keys.py:325–348`
- `P/state/content_store.py:131–166`
- `P/search/capabilities.py:88–97,363–379`
- `tests/test_fetch_url_cache.py:32–62`
- `tests/test_twitter_fetch_flow.py:324–340`

**触发条件**

状态和正文缓存开启，直接抓取 X 帖子 URL，或通过不包含 Twitter 的来源获得该 URL。随后切换账号或 Cookie，在原缓存有效期内再次请求同一 URL。

**预期与实际**

影响正文可访问性和内容的凭据变化应当反映在缓存范围中。

`platform_scraper_for(url)` 已识别平台，但直接请求的来源为 `["direct"]`。`_scope_keys()` 根据搜索来源寻找平台凭据，没有使用已经识别出的实际抓取器。固定的 `twitter-detail-v1:` 前缀只区分正文类型，无法区分两个登录会话。

命中缓存后，流程在重新调用抓取器之前返回旧正文。

另一个独立边界是文件型 Cookie。运行时保存的是路径字符串，即使来源包含 Twitter，原位覆盖同一文件也可能保持相同的凭据范围。

**影响**

共享本机应用状态目录的不同登录身份之间可能复用正文。新身份可能看到旧身份先前获取的内容，或者得到与当前登录状态不一致的成功结果。

**验收证据**

首轮验收员使用临时数据确认 X 换凭据后仍命中正文缓存。Exa 换凭据的对照请求没有命中。

**范围限制**

未使用真实受限帖子验证访问权限变化。文件原位覆盖、删除凭据以及所有跨来源组合属于静态推断。没有证据表明可以跨越操作系统用户隔离。缓存过期或停用状态时不适用。

**修复建议**

由实际匹配的平台抓取器声明缓存依赖，对规范化后的有效会话计算安全指纹。无法可靠判断身份时停止跨请求复用。另行明确同一 `source_id` 的历史正文读取语义。

**回归重点**

覆盖合成 Cookie 对象轮换、文件原位替换、删除凭据、跨源 URL、相同身份正常复用和缓存过期。

### H03　首次导入 X Cookie 会遮蔽已有用户 JSON 设置

**高严重度｜A-02、B-H3｜混合｜置信度高**

**位置**

- `U/cookies.js:97–107`
- `R/window.rs:43–57`
- `R/cookie.rs:109–137,173–185`
- `R/settings.rs:830–849,918–927`
- `P/support/config.py:126–138,161–180`
- `desktop/src-tauri/COOKIE-PROTOCOL.md:21`
- `desktop/src-tauri/tests/cookies.rs:57–81`

**触发条件**

用户已经通过用户 JSON 配置自定义路由、禁用来源、排序或抓取链，SQLite 尚无 `settings` 记录，首次桌面持久化操作是导入 Cookie，且没有显式外部配置覆盖。

**预期与实际**

Cookie 导入应保留其他设置。常规设置保存使用 `read_write_base()` 读取首次迁移底稿。Cookie 导入使用另一套实现，在记录不存在时直接得到空对象，然后写入仅含 `twitter_cookies_path` 的设置记录。

Python 配置解析在数据库已有记录后优先使用 SQLite，原用户 JSON 不再参与默认选择。

**影响**

原 JSON 文件仍然存在，但自定义路由、禁用来源、排序和费用控制等设置可能整体停止生效。后续保存还可能继续使用这份不完整的数据库配置。

**验收证据**

首轮验收员确认了配置读取优先级。Cookie 导入创建不完整记录的过程来自 Rust 源码，未宣称真实桌面导入流程已经端到端实测。

**反证与范围**

已有 SQLite 记录时会保留现有字段。显式 `MULTI_SEARCH_CONFIG` 或调用参数指定的配置优先级更高。现有 Cookie 测试提前创建了设置记录，无法覆盖首次迁移。

**修复建议**

将首次配置底稿读取统一到共享的设置事务实现中。覆盖所有能够首次创建设置记录的入口。

**回归重点**

隔离用户目录，只放置带有自定义路由、禁用源和未知字段的 JSON。导入合成 Cookie 后同时检查数据库字段和 Python 实际读取结果。

## 四、中影响问题

### M01　Brave、Exa 的 Web 会话无法通过相应退出路径完整清除

**中严重度｜A-03、B-H5｜实测及静态｜置信度高**

**位置**　`CLI:293–303,720–725`，`P/plugins/login.py:55–61,273–298`，`P/plugins/chrome_login.py:151–164`，`P/plugins/builtin/brave.py:60–75,146–149`，`P/plugins/builtin/exa.py:40–49,72–77,128–132`，`P/plugins/oauth_store.py:97–111`，`README.md:307,328,338`。

**触发与影响**　Chrome 登录 Brave 后显式退出 `brave_dashboard`，或者退出 Exa 的 `exa_admin`。Web 会话存入 OAuth 存储，现有退出代码仅将纯 OAuth 凭据分派给专门流程，其余读取普通 Key 文件。Brave 可能返回未找到，Exa 可能删除 API Key 后仍保留 Web 会话。

**验收与范围**　首轮临时数据实测确认 Web 会话退出后残留。Exa 支持 API 和 Web 两种存储，默认退出是否应同时删除两者需要明确产品语义。Twitter Chrome 登录使用不同存储，不能直接类推。

**修复建议**　由认证方法明确声明存储位置及退出行为。混合凭据明确提供退出范围和各存储的删除结果。测试仅 Web、仅 API、两者共存、重复退出及保留其他账号。

### M02　Jina、Firecrawl 拆分通道遗漏实际抓取 Key 的缓存隔离

**中严重度｜A-04、B-H4｜实测及静态｜置信度高**

**位置**　`P/support/backends.py:20–37,57–59`，`P/plugins/builtin/jina.py:78–83`，`P/plugins/builtin/firecrawl.py:114–119`，`P/scrape/service.py:120–137`，`P/scrape/fetch.py:124–138,244–259`，`P/search/capabilities.py:241–250,342–348`，`P/scrape/scrape.py:739–746`。

**触发与影响**　普通 URL 使用 `jina_key` 或 `firecrawl_key` 时，抓取执行读取 `jina`、`firecrawl` 的真实凭据池，缓存范围生成却直接使用通道名查询提供方能力表。轮换 Key 后可能继续复用旧正文。缺 Key 时也可能在实际通道检查前命中缓存。

**验收与范围**　首轮验收员实测 Jina、Firecrawl 换凭据后仍命中，Exa 对照未命中。删除 Key 后绕过通道检查属于静态推断。旧版同名通道与拆分通道的行为不同。

**修复建议**　通过通道声明或 `backend_provider()` 解析真实凭据提供方，按通道实际需求确定缓存依赖，并避免匿名通道受无关凭据变化影响。扩展 `tests/test_fetch_url_cache.py:52–62` 的换 Key 用例。

### M03　Cookie 文件与设置数据库存在部分提交

**中严重度｜A-05｜静态｜置信度高**

**位置**　`R/cookie.rs:124–137,173–202`，`R/window.rs:49–73`，`U/cookies.js:97–108`，`U/api.js:139–155`。

**触发与影响**　覆盖导入或删除受管 Cookie 文件成功后，数据库打开、设置解析、事务启动或提交失败。调用返回错误，但文件已经被替换或删除。删除还可能保留指向不存在文件的路径。

**反证**　单文件原子替换和 SQLite 事务分别有保护。两者之间没有统一恢复流程。前端存在默认错误提示，也可能显示后端具体错误，不能断言所有失败均显示同一句文案。

**修复建议**　文件变更前确认数据库底稿有效，保留可恢复副本并建立失败补偿。补偿失败时明确告知实际持久化状态。增加损坏设置、数据库提交失败和删除失败测试。

### M04　X 会话检查与实际搜索抓取对 `~` 路径的处理不同

**中严重度｜A-06｜静态｜置信度高**

**位置**　`P/providers/xkit_session.py:179–186`，`P/providers/xkit.py:99–114`，`P/state/runtime.py:22–41`，`P/state/keys.py:340–348`，`P/search/searchers/twitter.py:27`，`P/scrape/scrapers/twitter.py:208`，`tests/test_twitter_session_status.py:115–119`。

**触发与影响**　配置或凭据文件使用 `~/…` 路径。会话检查使用 `expanduser`，实际加载器只展开默认路径。状态验证可能成功，搜索和抓取却找不到文件。特殊工作目录中还可能解析到不同文件。

**反证**　桌面自动导入通常生成绝对路径，已经由 shell 展开的路径也不触发。

**修复建议**　统一文件引用解析，使用同一合成文件验证状态、搜索和抓取的路径一致性。

### M05　Linux 仅有受管 CLI 且用户 PATH 无可用 CLI 时，Skill 状态和更新不一致

**中严重度｜B-H1｜静态｜置信度高**

**位置**　`R/skill.rs:154–173`，`R/diagnostics.rs:137–155,236–250`，`R/skill_manage.rs:341–353,601–616`，`CONTEXT.md:68`，`desktop/src-tauri/tests/linux_skill_install.rs:132–155`。

**触发与影响**　受管 CLI 可执行，系统没有可读取的用户 PATH 注册后端，进程 PATH 中也找不到兼容 CLI。安装计划允许使用 `execution` 结果，状态和更新却只检查 `user`。可能出现安装成功、随后状态不兼容、更新被拒绝的情况。

**反证与裁决**　用户 PATH 已包含兼容 CLI 时不适用。B-H1 正文已明确限定未将 CLI 加入 PATH 的情况。考虑触发范围和可恢复性，将原高严重度调整为中。

**修复建议**　三处共享同一个兼容 CLI 选择函数。扩展现有 Linux 安装测试，继续断言安装后状态和版本过期更新。

### M06　Windows 签名发布和权限配置

#### M06a　手动签名工作流没有保存或上传安装产物

**中严重度｜B-H6、C-01｜静态｜置信度高**

**位置**　`.github/workflows/release.yml:16–62`，`README.md:601`。

**触发与影响**　手动触发签名 Windows 发布工作流。最后一步执行 `npm run build`，没有安装包上传、Release 上传或其他持久化步骤。即便构建成功，也无法从该工作流取得持久化的下载产物。

**反证**　另一条桌面发布工作流有独立的准备和上传流程，不能将这一问题扩大到所有 Windows 发布途径。

**修复建议**　统一发布入口，或明确上传安装包、校验和与签名验证结果。静态测试应检查工作流的产物声明和步骤依赖。

#### M06b　签名证书和密码作用域过宽

**中严重度｜C-02｜静态｜配置事实置信度高，实际损害未验证**

**位置**　`.github/workflows/release.yml:19–24,36,61`，`.github/workflows/desktop-release.yml:59–64,82–104`。

**触发与影响**　配置了签名秘密时，job 级环境变量覆盖安装依赖、测试等无需签名的步骤。桌面发布矩阵中的非 Windows 任务也继承相关配置，扩大凭据可见范围。

**反证**　没有发现实际证书外泄证据。具体风险取决于秘密配置及依赖执行环境。

**修复建议**　只在 Windows 签名步骤提供必要证书和密码，尽量将依赖安装、测试和签名分离。

#### M06c　桌面发布工作流的仓库写权限范围过大

**中严重度｜C-02｜静态｜置信度高**

**位置**　`.github/workflows/desktop-release.yml:8–9,59–104`。

**触发与影响**　工作流级 `contents: write` 覆盖仅构建和测试的任务。后续构建步骤可能拥有超出其工作的仓库写权限。

**反证**　手动签名工作流声明 `contents: read`。D 对测试工作流的只读权限观察不能推广到桌面发布流程。未发现实际未授权写入。

**修复建议**　默认只读，仅给发布任务设置写权限。检查 checkout 凭据的持续保存设置，并尽量将产物上传与仓库发布分开。

### M07　桌面登录终端事件字段丢失

#### M07a　Parallel 登录完成后缺少搜索 Key 提醒

**中严重度｜B-M2.1｜静态｜置信度高**

**位置**　`P/plugins/oauth.py:656`，`R/oauth_login.rs:303,334,380–382`，`U/oauth-login.js:99–100`，`desktop/tests/providers-accounts.test.js:227,242–254`。

**触发与影响**　Parallel 登录成功但仍需搜索 Key。CLI 输出 `needs_search_key`，Rust 将完成事件解析为无字段枚举。前端已实现的提示分支无法通过真实桥接收到该字段。

**反证**　前端现有测试直接模拟带字段的完成事件，不能验证 Rust 到 UI 的完整传输。登录凭据本身仍可成功保存。

**修复建议**　保留完成事件的结构化字段，使用真实格式 JSONL 夹具验证 CLI、Rust 和 UI 的往返。

#### M07b　X Chrome 登录完成后路径冲突提醒丢失

**中严重度｜B-M2.2｜静态｜置信度高**

**位置**　`P/plugins/chrome_login.py:80–101,133–135,182–186`，`R/oauth_login.rs:148,334`，`R/dashboard_login.rs:39–65,86–97`，`U/dashboard-login.js:59–68`。

**触发与影响**　已有优先级更高的 Cookie 路径时，保存新 Chrome 会话未必改变实际使用的账号。CLI 可输出 `path_conflict` 和说明，桌面结果被转换为布尔值，界面仍显示会话已更新。

**范围**　通过设置文件产生的冲突可由代码建立路径。仅环境变量产生的冲突还可能因为登录子进程未获得相关变量而无法在 CLI 中识别。

**修复建议**　传递冲突标志、安全处理后的完成说明和当前生效来源。覆盖已有设置路径、环境路径和无冲突三种组合。

### M08　桌面测试搜索总时限短于 CLI 多阶段预算

**中严重度｜B-M3｜静态｜置信度高**

**位置**　`R/execution.rs:228–258,280–295`，`P/search/candidates.py:145,206–220`，`P/search_web.py:63–88`，`R/process.rs:359–363`，`U/diagnostics.js:22,258`。

**触发与影响**　桌面将搜索超时传给 CLI，又用 `timeout + 10` 秒限制整个子进程。CLI 搜索结束后可以另外执行模型重排和默认 60 秒的正文抓取。例如搜索接近 15 秒、后续抓取超过 10 秒时，CLI 仍在自身允许时间内，桌面就可能终止进程并丢失完整结果。

**反证**　独立的保护性总时限可以是合理设计，但现有提示只暴露搜索超时，未说明附加阶段的限制。未运行实际慢网络测试。

**修复建议**　结合启用的重排、抓取及进程启动开销计算总预算，或明确规定总时限并保留已经完成的结果。用不同阶段可控延迟的假 CLI 验证。

### M09　站点抓取偏好与调用统计

#### M09a　通道历史记录遮蔽旧版提供方偏好

**中严重度｜B-M4｜实测及静态｜置信度高**

**位置**　`P/state/site_memory.py:141–156,194–224`，`P/scrape/scrape.py:765–766,814–834`，`P/state/operations.py:35–48`，`tests/test_scrape_channels.py:90–97`。

**触发与影响**　已有 `firecrawl` 或 `jina` 提供方级置顶记录，同时存在 `firecrawl_key`、`jina_key` 等通道级普通记录。排序代码优先取得通道行，只有找不到时才读取父级行。通道行可以使旧版置顶失效。

**验收与范围**　首轮验收员确认偏好遮蔽。相同结构还会影响旧版冷却信息的选择，具体冷却组合属于静态推断。原有只包含父级记录的测试不能覆盖两类记录共存。

**修复建议**　分别解析通道和父级的置顶、优先级及冷却信息，明确覆盖关系，补充新旧记录并存和重新置顶测试。

#### M09b　未发出网络请求的本地跳过被记为失败调用

**中严重度｜B-M9.3｜混合｜置信度高**

**位置**　`P/scrape/scrape.py:394–405,482–489,785–814,839–854`，`CONTEXT.md:59`，`tests/test_call_stats.py:152`。

**触发与影响**　Jina 匿名通道处于本地冷却期，或 Firecrawl 已配置但没有可用 Key。两个分支均可以在发出请求前返回错误对象。调度器仅跳过 `None`，错误对象进入 `_log_attempt()`，启用状态时增加调用及失败计数。

**验收与范围**　首轮验收员确认冷却场景的误计。Firecrawl 无可用 Key 分支具有相同的静态记录路径，未单独声明该分支已实测。这里影响的是本机调用统计，无法据此认定真实服务产生计费。

**修复建议**　明确区分本地跳过与已经发出的请求。保留诊断信息，只对实际调用增加统计。分别覆盖冷却、无可用 Key、真实失败和状态关闭。

### M10　桌面子进程环境变量遗漏

#### M10a　余额和用量刷新漏传 Brave、Exa 控制台会话变量

**中严重度｜B-M6.1｜静态｜置信度高**

**位置**　`R/process.rs:102–113,154–175,282`，`R/balance.rs:155–169`，`R/usage.rs:204–218`，`desktop/source-catalog.json:30–57`，`P/plugins/oauth_store.py:153–161`，`README.md:307`。

**触发与影响**　只通过 `BRAVE_DASHBOARD_COOKIE` 或 `EXA_DASHBOARD_COOKIE` 指定有效控制台会话。桌面从 catalog 汇总传递变量，名单缺少上述两项，CLI 子进程可能读不到环境覆盖，导致余额不可用或使用其他已保存会话。

**修复建议**　让余额、用量刷新按相应能力声明所需的控制台变量。使用合成环境验证应传变量存在、无关凭据仍被隔离。

#### M10b　非 Twitter 来源的 X 正文抓取漏传 Cookie 路径

**中严重度｜B-M6.3、C-09｜静态｜置信度高**

**位置**　`R/execution.rs:31–74`，`P/search/candidates.py:255–262`，`P/search_web.py:95–108`，`P/scrape/scrape.py:710–734`。

**触发与影响**　桌面测试搜索使用不含 Twitter 的来源，结果包含 X 帖子，且 Cookie 仅由 `TWITTER_COOKIES_PATH` 指定。桌面仅在选中 Twitter 来源时加入该变量，实际抓取却根据 URL 优先进入 Twitter 平台处理器，可能读取不到指定路径或回退到其他身份。

**裁决**　C-09 原先作为待验证假设提出。平台 URL 分派和搜索正文阶段的调用链支持其可达性，因此提升为静态确认。没有运行真实 X 请求。

**修复建议**　依据正文抓取能力确定所需凭据，覆盖普通来源返回平台 URL 的场景，并保持其他无关凭据隔离。

### M11　CLI 格式校验、异常处理和配置输出

#### M11a　API 登录使用 JSONL 时，密钥已保存却退出 2

**中严重度｜C-04、D-1｜实测及静态｜置信度高**

**位置**　`CLI:274–279,440–447,466–468,824–844`，`P/plugins/login.py:238–269`。

**触发与影响**　API 登录指定 `--format jsonl`。参数解析接受该值，API 分支读取标准输入并保存 Key，部分插件还会查询余额。随后普通输出器拒绝 JSONL，命令以用法错误退出。调用者可能误以为保存失败并重复操作。

**验收证据**　首轮验收员确认保存成功后退出码为 2。没有将余额探测副作用扩大为所有插件均已实测。

**反证**　帮助文本限定 JSONL 用于 OAuth/Chrome。参数误用不应在凭据持久化后才被拒绝。`text` 具有其他处理分支。

**修复建议**　在读取标准输入和产生任何持久化副作用前按登录方式校验格式，或者正式支持对应输出。测试非法格式不写文件、不探测余额。

#### M11b　JSONL 登录遇到未转换异常时可能再次抛错

**中严重度｜B-M7｜静态｜置信度高**

**位置**　`P/plugins/login.py:34–45,120–127`，`CLI:469–485,701–717,824–844`。

**触发与影响**　登录时遇到无法解析的 Key 文件等异常，异常未被转换成 `LoginError`，进入 CLI 通用异常分支。该分支又以 `jsonl` 调用不支持这一格式的普通输出器，可能抛出第二个异常，调用方收不到结构化错误事件。

**反证**　正常 OAuth/Chrome 终端事件有专门输出逻辑，正常成功路径不受此项直接影响。

**修复建议**　为流式模式提供独立错误事件输出，保证错误处理自身不会再次失败。使用损坏存储、受控写入失败和普通格式回归测试。

#### M11c　列表配置类型错误可能回显误填的敏感值

**中严重度｜D-2，修正触发示例｜混合｜置信度高**

**位置**　`P/support/config.py:151–158,251–281`，`P/search/resolve.py:262–272,389–395`，`CLI:469–485,752–756`，`P/support/secrets.py:8–18,37–45`。

**触发与影响**　把一个无明显密钥格式标记的字符串误填进要求字符串列表的 `disabled_sources`。执行路由发现时，`config_list()` 直接将原值放进错误消息，通用脱敏无法保证识别此前未配置的任意字符串，可能进入命令输出和日志。

**验收修正**

- 原报告 D-2 给出的 `debug_log` 示例执行 `routes` 时退出 0，没有回显该合成值。
- 使用错误类型的 `disabled_sources` 才能复现这里描述的回显。
- `config_bool()` 确实存在包含原值的错误模板，但当前未找到对应的 `routes` 业务调用路径。

**修复建议**　沿用 `config_int()` 的做法，输出字段名、期望类型和错误原因，避免输出用户原值。对标准输出和标准错误同时断言合成标记不可见。

### M12　凭据文件读改写缺少跨调用、跨进程序列化

**中严重度｜A 补充、B-M8.1、D-3｜混合｜置信度高**

**位置**

- `R/window.rs:345–411,514–524`
- `R/keys_file.rs:73–94`
- `R/manager.rs:151,297–300`
- `P/plugins/login.py:120–127,282–297`
- `P/plugins/accounts.py:59–60,189–191`
- `P/plugins/oauth_store.py:97–111`
- `P/plugins/chrome_login.py:87–90`
- `P/state/mark_exhausted.py:15–53`
- `P/state/keys.py:15–43`
- `CONTEXT.md:74`

**触发与影响**

两个写入方在任何一方替换文件前读取相同旧对象，各自修改不同条目，再整体写回。后写入者可能覆盖先写入者的变化。可能出现新增凭据或账号消失，或者刚删除的条目重新出现。

桌面部分账号操作使用管理器锁，普通凭据和重排 Key 的入口没有全部共享该边界。Python 与 Rust 的文件读改写也没有共同的跨进程协议。

**验收证据**

首轮验收员使用临时数据确认两个并发写入均报告成功，最终只保留其中一项。未将该实验扩大为所有 Rust、Python、OAuth 和账号写入组合均已分别实测，也未测量生产环境发生概率。

**反证**

原子替换可以避免读取半个 JSON 文件，不能保证两个完整读改写操作都得到保留。账号模块注释已经记录这一设计限制。

**修复建议**

Python 和 Rust 采用一致的跨进程锁或事务协议，覆盖读取、修改、写回整个区间，同时保留原子替换。测试不同提供方同时新增、删除与新增交错、账号元数据及 OAuth 记录并发更新。

## 五、低影响问题及维护事项

### 5.1 输入处理、界面和持久化

| 编号、来源和证据 | 位置 | 触发条件与影响 | 修复和回归建议 |
|---|---|---|---|
| **L01a 低**　B-H6、C-03　静态，高 | `.github/workflows/release.yml:49–55` | 手动输入的版本直接插入 PowerShell 脚本源码，输入内容可以改变脚本的解释方式。触发者需要相应工作流权限，未观察到实际滥用。 | 通过步骤环境变量传入版本，并校验允许的版本格式。 |
| **L01b 低**　C-07　静态，高 | `P/state/mark_exhausted.py:59–66`，`README.md:261` | 维护命令以 argv 接收明文 Jina Key，可能进入本机进程列表和 shell 历史。 | 改用标准输入或本地已有凭据指纹，检查命令参数中不出现秘密。 |
| **L02 低**　B-M1　静态，高 | `U/diagnostics.js:113,137–141`，`P/search/candidate.py:236–245`，`P/search/candidates.py:293–299`，`CLI:534–558`，`P/search_web.py:123–159` | 正常 CLI 候选摘要字段为 `content`，界面只读取 `snippet`，测试搜索卡片不显示标准摘要。正文预览另在 `scrapes`。 | 优先读取 `content`，兼容旧字段。需要正文时按 `source_id` 关联。修正 `desktop/tests/errors.test.js:234–235` 的旧格式夹具。 |
| **L03a 低**　B-M5　静态，高 | `R/credential.rs:47–70,293–306`，`R/credential_commands.rs:163–177`，`P/state/keys.py:139–168,307–320`，`U/scrape.js:290–311`，`U/sources.js:266–270` | 无环境覆盖且文件条目格式非法时，例如非零数字型 Jina 条目，`unreadable` 仍可能对应 `file`，界面显示已配置，实际加载器忽略该值。 | 分开表示凭据来源和可用状态。覆盖不可识别条目、有效环境覆盖、有效文件和旧版来源回答。 |
| **L03b 低**　A 补充　静态，高 | `R/redaction.rs:7–33,46–80`，`R/execution.rs:132–144`，`P/state/keys.py:100–106` | Rust 递归收集文件内所有至少八个字符的字符串，包括账号元数据，再对输出全文替换。正常结果恰好包含账号名等字符串时可能被误遮盖。 | 依据凭据结构采集秘密，排除非秘密元数据。分别测试同名正常文本和真实凭据遮盖。 |
| **L04 低**　B-M8.3　静态，高 | `P/plugins/usage_store.py:135–170`，`tests/test_usage_store.py:317–345`，`CONTEXT.md:59` | 首次创建统计库时先出现空文件再建表，并发进程可能对尚未初始化的库执行校验，丢弃统计写入或暂时报不可读取。 | 协调首次建表和版本检查，区分正在初始化与真正损坏。测试首次并发写入和初始化中断。统计失败按契约不应中断搜索。 |
| **L05 低**　B-M9.1、C-06　静态，高 | `P/support/config.py:39–53,68,88`，`R/keys_file.rs:17–23`，`P/state/keys.py:243–254`，`P/plugins/oauth_store.py:36`，`P/providers/xkit.py:126`，`P/support/debug_log.py:49`，`P/state/backoff.py:23` | POSIX 下同时设置不同的 `USERPROFILE` 与 `HOME` 时，桌面和配置优先前者，部分 Python 凭据、会话和日志使用 `Path.home()`，可能读写不同目录。Windows 仅设 HOME 的表现还取决于其他系统变量。 | 建立共享目录解析契约，保留 `tests/test_config_db.py:21` 已有优先级约束，增加变量冲突、仅一个变量和缺失目录矩阵。 |
| **L07 低**　B-M9.2　静态，高 | `P/state/site_memory.py:53–90`，`P/state/operations.py:35–48`，`R/scrape_memory.rs:76–83,306,346,401` | Python 可以生成、保存裸 IPv6 站点键，桌面校验只接受 DNS 标签和约定的 GitHub 分类，无法对这些键正常置顶或重置。下划线主机的实际抓取可达性未验证。 | 两端统一合法站点键规则，并继续拒绝任意路径、端口等输入。测试 CLI 写入后由桌面读取和管理。 |

### 5.2 L06 文档、契约和代码维护明细

以下项目分别记录，避免将八个不同原因合并为一个缺陷。

| 编号、来源 | 位置 | 核对结果与影响 | 修复建议 | 证据 |
|---|---|---|---|---|
| **L06a 低**　A-07、B 第四节 | `docs/route-capability-table.md:36`，`P/search/resolve.py:50–52,244–251`，`R/settings.rs:33,594–596`，`tests/test_settings_contract.py:136` | 文档写路由超时 1–60 秒，Python 和 Rust 均接受 1–90 秒，可能误导设置 61–90 秒的用户。单后端和重排仍有独立的 60 秒限制。 | 同步路由文档，加入 60、61、90、91 秒边界检查。 | 静态，高 |
| **L06b 低**　B 第四节、C-08 | `README.md:14`，`skills/multi-search/references/cli.md:8`，`pyproject.toml:3`，`desktop/package.json:3`，`desktop/src-tauri/tauri.conf.json:4` | 使用说明仍写 0.4.1，当前包和桌面版本为 0.4.3。实际线上发布状态未核验。 | 统一版本来源，发布前检查随 Skill 分发的说明。 | 静态，高 |
| **L06c 低**　B 第四节 | `README.md:83,374,510,567`，`skills/multi-search/references/cli.md:212`，`U/pages.js:18–19` | 文档指向第 05 页搜索设置，实际第 05 页是用量，第 06 页是搜索设置。 | 同步编号，或使用稳定的页面名称。 | 静态，高 |
| **L06d 低**　B 第四节 | `docs/glossary.md:61,111`，`P/search/rerank.py:414–433`，`P/state/keys.py:243–254`，`README.md:215` | System One 术语说明仍引用旧凭据文件。当前使用新文件，旧文件仅参与首次复制。 | 统一术语表中的当前路径和迁移说明。 | 静态，高 |
| **L06e 低**　C-05 | `CONTEXT.md:70`，`R/install.rs:500–537,762–763` | 文档暗示旧版本可长期作为回滚引用。实现通常在新版本探测成功后删除备份，可能误导更新后的恢复预期。 | 写清备份保留期限及更新失败时的恢复范围，或实现持续保留策略。 | 静态，高 |
| **L06f 低**　C-08 | `.github/workflows/test.yml:100–101`，`CONTEXT.md:68,74` | 工作流注释仍按 Windows、DPAPI 专属描述桌面端，和当前跨平台及旧 DPAPI 数据停止读取的状态不一致。 | 更新注释和适用范围。Windows 专项测试本身仍有意义。 | 静态，高 |
| **L06g 维护**　B 第四节 | `P/search/resolve.py:156–157` | 连续两次执行相同的 `scrape_timeout` 赋值。未发现当前业务结果差异。 | 删除重复赋值，保留原有超时测试。 | 静态，高 |
| **L06h 维护**　D-O4 | `P/search_web.py:2–18,28` | 注解使用 `Callable` 却未导入。延迟注解使普通导入可以正常进行，主动解析类型提示时存在名称解析错误。未发现当前业务路径主动解析。 | 导入相应类型，并增加公开函数注解解析检查。 | 静态，高 |

## 六、待验证风险与加固建议

以下事项有明确的代码依据，但目前不足以认定实际故障范围。未计入已确认的运行时缺陷。

| 编号、来源、潜在影响 | 位置 | 已确认事实、反证及缺失证据 | 建议验证 |
|---|---|---|---|
| **V01a**　B-H6、C-01　潜在中高 | `.github/workflows/release.yml:26–62`，`scripts/build_cli_release.py:103–111`，`scripts/prepare_desktop_release.py:47–56` | 构建脚本执行 `uv pip install --offline`，手动工作流未显式准备 uv、依赖缓存和固定 Node 环境。缺少缓存时存在明确失败条件。未在干净 Windows runner 上构建，工具是否预装、缓存是否可用尚未验证。 | 使用隔离的 Windows 构建环境验证工具及依赖准备，不依赖机器预存状态。静态事实高置信，具体失败阶段中置信。 |
| **V01b**　B-H6、C-01　潜在中高 | `scripts/prepare_desktop_release.py:64–73`，`desktop/src-tauri/tauri.conf.json:53–59`，`desktop/package.json:11`，`.github/workflows/release.yml:56–62` | 仓库准备脚本说明带引号的内联签名命令可能破坏 NSIS 的 `!uninstfinalize`，另一路径使用覆盖配置。手动工作流直接构建，未确认当前工具链是否必然发生语法错误。 | 复用签名配置准备路径，在隔离环境检查最终 NSIS 配置和构建结果。中置信。 |
| **V02**　B-M2.3　潜在中 | `P/plugins/oauth.py:421–427`，`P/plugins/login.py:157–166`，`R/oauth_login.rs:437–444`，`R/process.rs:359–363` | 登录先保存凭据并发送完成事件，随后可能执行余额探测。桌面收到完成事件后可以结束进程，存在中断后续探测的窗口。凭据在完成事件前已经保存，不能断言登录数据丢失。 | 使用可控延迟余额探测，验证进程自然结束、缓存写入和取消。时序窗口高置信，发生频率未知。 |
| **V03a**　B-M6.2　潜在中 | `R/process.rs:118–130`，`R/redaction.rs:39–69`，`P/plugins/oauth_store.py:164–179` | Rust 的秘密变量识别没有明确覆盖 `EXA_SERVICE_KEY`、`STACKEXCHANGE_KEY`、部分 Cookie 名称。OAuth Cookie 头按整串收集，缺少 Python 侧对单个 Cookie 值的拆分。未确认真实敏感值进入输出。 | 使用合成变量、整串 Cookie 和分段返回值验证桌面输出脱敏。防护差异高置信，实际泄漏待证。 |
| **V03b**　D-O2　潜在中 | `CLI:469–485`，`P/support/http_errors.py:123–130`，`P/search_web.py:109–115` | CLI 通用异常处理未传入运行时密钥，若提供方错误内容含未被模式识别的凭据，存在回显风险。搜索正文路径另有主动脱敏，尚未找到足以确认真实泄漏的提供方响应。 | 用合成响应体和假提供方分别验证直接抓取、搜索、登录错误输出。静态差异高置信，影响中置信。 |
| **V04**　B-M8.2　潜在中 | `P/scrape/service.py:93–95`，`P/state/site_memory.py:105–122` | 创建站点记忆时先进入 `BEGIN IMMEDIATE` 再检查迁移标记，已完成迁移仍会请求写锁。没有吞吐、阻塞时长或失败比例数据。 | 并发抓取夹具测量锁等待和失败率，评估先只读查询、写事务内复查的方案。额外写锁高置信，性能影响待证。 |
| **V05**　B-M8.4　潜在中 | `P/search/searchers/serpapi.py:67–79,86–123,253` | 重定向解析使用普通 `ThreadPoolExecutor`，退出上下文会等待任务。HTTP 和等待代码已传递截止时间，不能直接推定进程必然挂起。 | 使用可控阻塞任务观察搜索截止、线程回收和进程退出时间。中置信。 |
| **V06**　D-O1　潜在中 | `R/redaction.rs:57–69`，`P/providers/xkit.py:105–114`，`R/cookie.rs:158–169` | 配置直接指定的 Cookie 路径在部分读取入口缺少明确大小限制。交互导入已经限制普通文件及 64 KiB。异常路径可能导致阻塞或过量读取，未观察到实际资源耗尽。 | 在隔离环境中使用有限大小的合成文件和可控读取超时，统一普通文件校验和读取上限。静态差异高置信。 |
| **V07**　D-O3　潜在低至中 | `R/process.rs:324–337` | Unix 终止流程依赖外部 `kill` 结束进程组，结果被忽略，随后仅确保结束直接子进程。工具缺失或调用失败时子孙进程清理保障不足。 | 在受控 Unix 子进程树中验证正常关闭、外部工具不可用和失败返回。实际残留中置信。 |

## 七、排除项、分歧及归因修正

| 编号 | 来源 | 裁决与证据 |
|---|---|---|
| **E01** | D-2 | 原 `debug_log` 复现示例不成立。首轮验收执行 `routes` 后退出 0，没有回显合成值。`P/support/config.py:251–257` 的布尔辅助函数包含原值，但没有找到该业务调用路径。`disabled_sources` 列表错误的可达回显保留为 M11c。 |
| **E02** | D-O5 | `P/diagnostics.py:73–85`、`P/state/state_store.py:187–191` 支持 `doctor --no-keys` 仍构造并可能迁移状态库。现行契约未明确承诺该选项完全无文件写入，保留为行为说明，不认定违约。 |
| **E03** | D-O6 | `P/support/http_errors.py:53–60` 的辅助函数对非有限数字不够健壮。当前源码中未发现 `reset_epoch_wait()` 的业务调用，不能据此确认当前搜索或抓取运行异常。 |
| **E04** | A 补充 | `R/settings.rs:338` 使用 `BTreeMap`，`P/search/resolve.py:262–288` 按当前配置顺序输出。`docs/route-capability-table.md:39` 对发现输出顺序有约定，但没有充分证据证明桌面导入、编辑和保存必须保持原始 JSON 插入顺序。暂不认定业务违约。 |
| **E05** | A 补充 | `docs/README.md:3–5,23–25` 区分现行契约和历史资料。历史审查、截图和已迁移删除的 MCP 入口未作为当前缺陷重新计入。 |
| **E06** | B-H2 的范围澄清 | B 原文指出卸载预览 `will_keep` 漏报，数据删除风险指向更新。`R/skill_manage.rs:452,547–567` 支持这一差异。不能归因成 B 主张卸载也会递归删除这些非受管文件。 |
| **E07** | B-H1 的范围澄清 | B 原报告标题较宽，正文已限定 Linux 受管 CLI 安装后没有手动加入 PATH。`R/skill.rs:158–165`、`R/skill_manage.rs:341–353,602–616` 支持这一条件。M05 保留具体故障，未扩大到全部 Linux 用户。 |
| **E08** | 汇总方法提醒 | C、D 对自身覆盖范围内的正面观察不能替代未覆盖模块的审查。这是汇总时的证据使用原则，C、D 原报告没有声称全仓绝无高风险。单文件原子替换与并发更新丢失、导入文件校验与首次配置迁移属于不同检查对象。 |

### 主要分歧的统一处理

- **A、B 关于缓存问题**　两份报告共同支持凭据遗漏。X 平台身份和拆分抓取通道需要不同的映射及修复，分别保留 H02 和 M02。
- **A、B 关于首次 Cookie 导入**　归并为 H03，表述为配置遮蔽。原 JSON 文件仍存在，未认定文件被直接覆盖或删除。
- **B、C 关于 Windows 发布**　产物未上传由工作流直接确认。依赖缓存和 NSIS 签名问题仍需实际构建，保留 V01。
- **B、C 关于跨源 Twitter 抓取**　C 的假设得到 B 的分派链及源码支持，保留 M10b。
- **C、D 关于 JSONL 登录**　正常 API 登录的格式错误与通用异常处理二次失败分别归入 M11a、M11b，避免把两个独立修复合并。
- **A、B、D 关于并发写入**　原子文件写入的正面证据成立。验收员确认并发更新丢失，故将原先的低影响观察提升为 M12。
- **D 关于配置回显**　保留真实可达的列表错误，排除未复现的布尔调用示例。

## 八、独立验收证据与范围

以下仅列审查阶段独立验收明确支持的运行行为，未自行扩展或重复执行这些实验。

| 验收事项 | 首轮临时数据观察 | 对应编号 | 不应扩大到的结论 |
|---|---|---|---|
| X 正文换凭据 | 换凭据后仍命中缓存 | H02 | 未验证真实受限帖子、跨系统用户或所有 Cookie 文件轮换组合 |
| Jina 换凭据 | 换凭据后仍命中缓存 | M02 | 未证明匿名通道或所有旧通道同样存在问题 |
| Firecrawl 换凭据 | 换凭据后仍命中缓存 | M02 | 未证明所有缺 Key、默认链组合均已执行 |
| Exa 缓存对照 | 换凭据后未命中原缓存 | H02、M02 | 只说明该对照行为，不能证明 Exa 所有缓存场景正确 |
| 配置读取优先级 | SQLite 设置记录优先于默认用户 JSON | H03 | 未运行真实 Tauri Cookie 导入完整流程 |
| Web 会话退出 | 指定凭据退出后 Web 记录仍有残留 | M01 | 未验证真实浏览器、外部会话撤销或所有混合凭据组合 |
| API 登录 JSONL | 已保存凭据，随后退出 2 | M11a | 未实测所有插件余额探测及 JSONL 异常路径 |
| 旧偏好遮蔽 | 通道记录存在时父级偏好不再按预期生效 | M09a | 未实测所有冷却和新旧通道排列 |
| 本地冷却统计 | 本地冷却产生错误调用计数 | M09b | 未验证真实计费，未将其他本地跳过类型标为全部实测 |
| 配置错误回显 | `debug_log` 示例退出 0 无回显，`disabled_sources` 可以复现 | M11c、E01 | 未证明所有布尔字段均有可达回显 |
| 并发写入 | 两次写入都成功，最终只保留一项 | M12 | 未测量生产发生率，未覆盖每个跨语言写入入口 |

其余问题均按静态证据或待验证风险处理。报告没有将待验证项写成已出现的真实事故，也没有把单个临时实验推及整个提供方和操作系统矩阵。

## 九、覆盖范围与审查限制

### 9.1 各审查员的覆盖差异

| 审查员 | 主要覆盖 | 明确限制 |
|---|---|---|
| A | Python CLI、搜索与抓取、正文缓存、登录退出、状态和配置、桌面 UI 与 Rust、启动器、跨平台构建、发布及契约 | 未执行实际网络、OAuth、Chrome、应用、跨进程竞争、文件系统故障和三平台安装。测试主要作为覆盖证据阅读。 |
| B | Python 核心、插件、凭据、抓取调度、状态、Tauri Skill 管理、桌面 UI、CI 和发布 | 原报告未逐模块列出已读范围与盲区，也未逐项给出置信度或系统性反证。其“全面审查”不能直接等同于逐文件覆盖。独有发现根据具体源码证据重新定级，未确认的运行表现保留为待验证。 |
| C | CLI、登录、Key 与状态存储、HTTP/URL、日志服务、部分桌面 Rust、UI 插值、三条工作流和部分发布脚本 | 未深入正文缓存、站点记忆、OAuth、账号、完整抓取和重排、Skill 管理、完整 UI、启动器及多数测试。 |
| D | CLI、搜索编排、抓取链、HTTP、并发、配置、状态、认证、日志、部分 Rust 进程与安全边界 | 未深入大多数具体搜索提供方、候选生成、完整重排、Chrome CDP、余额与用量、Skill 管理、设置和安装、发布工作流、完整前端及测试目录。 |
| 汇总复核 | 四份独立报告、汇总稿、问题调用链、契约、验收反馈及关键源码的定向复核 | 没有重新逐行阅读每个文件，没有独立重新执行首轮实验。无法对真实外部服务、签名和各平台发行产物作通过判断。 |

### 9.2 各模块的总体证据边界

| 模块 | 已有审查重点 | 仍存在的盲区 |
|---|---|---|
| CLI 与 Skill | 参数、格式、错误处理、登录退出、路由、现行使用说明 | 全部命令组合、实际 Agent 执行行为、不同 shell 的端到端差异 |
| 搜索与抓取 | 候选生成、平台优先分派、通道拆分、正文缓存、超时、站点记忆 | 所有提供方响应变体、真实排名质量、远端网络超时及实际费用 |
| 账号与凭据 | 文件存储、环境覆盖、Web/OAuth、Cookie、原子替换和并发 | 真实浏览器登录、第三方撤销行为、各平台文件权限与异常恢复 |
| 状态与统计 | SQLite 迁移、正文复用、配置优先级、调用统计 | 首次建库并发、长时间运行、锁争用、崩溃恢复和大型历史数据库 |
| 桌面 Rust | 受管 CLI、Skill 安装更新、子进程环境、登录事件、设置与 Cookie | 完整 Tauri 宿主交互、真实进程树终止、所有跨平台安装路径 |
| 桌面 UI | 搜索摘要、凭据状态、登录提示、设置交互和部分数据插值 | 完整 WebView 运行、可访问性、所有页面状态及真实错误提示 |
| HTTP、日志和安全边界 | URL 校验、重定向、响应限制、本地日志服务、凭据脱敏 | 未进行真实服务测试，未确认所有错误体和第三方行为 |
| 构建与发布 | 工作流、构建准备、签名配置、依赖和产物保存 | 干净 Windows 签名构建、真实发布、安装包签名验证及实际发行资产 |
| 文档和测试 | 现行契约、版本、页面、路由、部分回归测试 | 未逐个运行测试，历史审查资料未被用作当前行为证明 |

### 9.3 已观察到的有效保护

现有实现中有多项值得保留的保护措施。

- Python 和 Rust 的凭据文件写入具备单文件原子替换机制，解析失败时有保护逻辑。
- 交互式 Cookie 导入检查普通文件、大小、JSON 格式和 Cookie 内容。
- 桌面子进程采用环境变量筛选，避免将整个宿主环境直接交给 CLI。
- 状态数据库有版本和迁移保护，部分记录有专门的隐私清理。
- HTTP、URL 和本地日志服务已有多层输入与访问限制。
- 桌面权限清单、浏览器打开限制和部分 UI 数据展示采用了明确的安全边界。

这些观察适用于已检查的具体实现。它们不能消除本报告中关于跨文件一致性、缓存身份、并发写入和发布权限的独立问题。

## 十、建议修复顺序与回归验收

### 第一批　防止用户数据和身份隔离问题

1. **H01**　保证 Skill 更新和卸载预览完整识别所有非受管内容。
2. **H02、M02**　统一平台抓取器和通道凭据的缓存范围生成，补齐身份变化及无关凭据变化的对照测试。
3. **H03、M03**　统一首次配置迁移及 Cookie 文件与数据库间的失败恢复行为。
4. **M12**　为所有跨语言凭据读改写建立共同的序列化协议。

建议这一批的验收条件包括用户文件和设置内容逐项保留、无跨身份正文复用、双写均可观察以及失败后的文件和数据库状态一致。

### 第二批　恢复各入口的一致行为

1. **M01、M04、M07、M10**　修复实际凭据选择、会话退出和桌面登录状态反馈。
2. **M05、M08**　统一 Linux 受管 CLI 的发现策略和搜索阶段时间预算。
3. **M09**　修复旧偏好遮蔽与本地跳过误计。
4. **M11**　在副作用发生前完成格式校验，统一结构化错误输出并去除原始配置值回显。

建议使用临时 HOME、合成账户、假 CLI、可控延迟和结构化输出夹具完成回归，避免依赖真实服务。

### 第三批　发布与安全加固

1. **M06、L01a、V01**　统一 Windows 签名构建入口，补充产物保存，限制签名凭据及仓库权限。
2. **V02、V03、V06、V07**　验证登录完成后的进程生命周期、敏感字段脱敏、配置文件读取上限和进程树回收。
3. **V04、V05、L04**　补充高并发抓取、首次统计库创建及线程退出的可重复实验。

### 第四批　可用性和文档维护

处理 L01b、L02、L03、L05、L06 和 L07，补充 CLI 到桌面 UI 的真实载荷契约测试，以及版本、路由边界、路径和导航说明的同步检查。

---

**最终判断**　当前提交已有明确的高影响问题及部分可重复的运行行为，建议优先完成前三项高影响修复和相关回归，再评估发布。Windows 的具体构建失败阶段、真实服务授权变化、性能退化和进程残留仍需专项验证。本报告不对未执行的测试、未访问的服务或未构建的发行产物作通过声明。
