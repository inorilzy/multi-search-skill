# multi-search-skill

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

并行聚合搜索 skill + 共享 Core：搜索结果统一按 RRF 排序，取前 15 条后自动获取正文并返回预览；子代理只排除明确无关项，其余结果连同原始预览交给主 Agent 判断，再按需读取全文。独立 CLI 直接使用共享 Core 的搜索、key 状态和 SQLite 缓存；已有 URL 可直接抓取。

> 当前 canonical 形态是 **一个 skill + 一个 Core + 按需执行的 CLI**：`skills/multi-search/SKILL.md` 负责工具选择和使用策略；`multi_search_mcp/src/` 承载搜索、RRF、抓取、ContentStore、key 状态和站点记忆。

> 文档索引（现行 / 历史 / provider 参考）见 [docs/README.md](docs/README.md)。0.4.0 发布说明和 MCP 时代的架构图已归入历史，不再代表当前实现。

## CLI / Skill 入口

当前仓库包版本为 **0.4.4**（与桌面端配置一致；本说明不推断线上发布状态）。CLI 不需要 MCP 配置、客户端或常驻服务。在仓库根目录运行：

```powershell
uv run --locked multi-search --help
uv run --locked multi-search search --source hackernews --count 3 --format markdown -- 'Python asyncio TaskGroup'
uv run --locked multi-search fetch --url 'https://docs.python.org/3/library/asyncio-task.html' --full-content --format json
# 将 src_... 替换为搜索结果中的 source_id
uv run --locked multi-search fetch src_... --full-content --format json
uv run --locked multi-search read src_... --keyword 'TaskGroup' --limit 2000
```

查询放在 `--` 之后并保持单引号，避免以 `-` 开头的文本被当成选项，也避免 shell 解释 `$(...)` 或反引号；未知来源 URL 优先写入文件后使用 `fetch --url-file`。规则详见 [CLI-only 指南](skills/multi-search/references/cli.md#shell-safety-for-untrusted-values)。

`uv run --locked` 使用项目虚拟环境并按锁文件同步依赖。已在激活的虚拟环境中安装项目时，也可以直接执行 `multi-search` 或 `python -m multi_search_mcp.cli`，子命令参数相同。

从仓库根目录安装使用 `uv tool install --force .`，之后在任意目录执行 `multi-search --help`；重复安装同一发布用 `uv tool install --force --reinstall .`。不要用猜测的远程标签或 URL 替代已验证的本地产物。安装、参数示例和完整工作流见 [CLI-only 指南](skills/multi-search/references/cli.md)。

搜索全部活动源失败时 CLI 退出 `1`，JSON 仍保留完整错误；正常零匹配和部分成功退出 `0`。human/Markdown 同样展示错误。`doctor` 真正解析配置；显式配置路径不存在会报错。`doctor --network` 对 Hacker News/GitHub 公共 API 做总预算 5 秒的连接检查，结果以 `network_ok` / `network_checks` 为准，不代表所有源的 key 或搜索质量正常。

`search` JSON 增加稳定 `outcome`：`success`、`empty`、`partial`、`failed`。执行异常也输出结构化 `error/error_type` 并返回非零退出码；stderr 保留简短解释。每次命令独立启动并退出，SQLite 让真实 `source_id` 可跨进程继续获取或读取。

仓库关键文件：

- `skills/multi-search/`：唯一权威 Skill，共 5 个文件（`SKILL.md`、`agents/interface.yaml`、`references/cli.md`、`references/executor.md`、`references/verification.md`），桌面端在编译时原样打包同一棵树。
- `multi_search_mcp/cli.py`：唯一产品入口 `multi-search` CLI，直接调用共享 Core。
- `multi_search_mcp/tools.py`：仅保留的兼容 Python 适配器，无 MCP 依赖或服务；所有产品能力已由 CLI 提供；本模块只保留旧 Python 调用形状并转发 Core，不再承载独立实现。
- `multi_search_mcp/src/`：按职责拆分的搜索、抓取、状态、诊断和格式化模块；`service.py` 只是兼容 facade，不再承载实现。
- `multi_search_mcp/src/plugins/`：内置服务商插件，每个服务商一个声明，统一给出搜索源、抓取通道、平台抓取器、登录方式和余额查询能力；搜索与抓取注册表都由这些声明生成。
- `multi_search_mcp/src/providers/`：第三方调用适配（XKit / Tavily），含托管 Twitter Cookie 的运行时装配；搜索器和抓取器通过这里取得客户端。
- `multi-search-config.json`：仓库开发用的非敏感示例/默认配置。

CLI 子命令是 `search`、`fetch`、`read`、`doctor`、`sources`、`keys status|reset`、`site stats|set-preference|reset`、`routes`、`balance`、`usage`（本机余额历史、账号分组、配速与调用统计）、`accounts list|add|rename|remove|move-key`（本地账号管理）、`login`、`logout` 和 `session status twitter`（检查/验证 X 会话状态）。Core 中 `multi_search` / `scrape_url` 等兼容 Python 能力仍保留，但只作为 CLI/Core 之上的薄包装。历史包名 `multi-search-mcp` / `multi_search_mcp` 为兼容安装和导入而保留，不表示需要 MCP 组件。

边界约定：凭据按 **环境变量（`env`）> `~/.multi-search/keys.json`（`keys_file`）** 解析，所有平台相同；非敏感行为配置按 `MULTI_SEARCH_CONFIG` → `config.sqlite` 的 settings 记录（桌面端写入，存在即权威）→ `~/.multi-search/multi-search-config.json` → 仓库开发态的 `multi-search-config.json` 读取；运行状态默认保存在 `~/.multi-search/state.sqlite`。桌面端首次写入 `config.sqlite` 设置记录时会先导入可解析的用户级 JSON 配置（见「配置和参数」）。CLI 不需要任何 MCP 客户端启动配置。

当前默认行为：`search_web` 使用 `default`（`web` 的兼容别名），全部有效候选参与 RRF，最终取前 15 条并获取正文。`results[].content` 保留摘要，正文预览只在 `scrapes[].markdown` 返回，按 `source_id` 关联，默认每篇最多 1200 字符。需要截断时，预览从与结果标题完全匹配的页面一级标题开始，没有匹配标题时可定位逐字匹配完整搜索摘要的段落（至少 32 个非空白字符，仅允许空白差异），仍无匹配则从正文开头开始；`preview_start/end` 标注原文字符区间（左闭右开），省略前文也标记 `truncated`。完整正文与缓存保持原样。支持委派时，由宿主配置的轻量子代理执行搜索，只排除明确无关项，保留全部相关或不确定候选及原始预览，不限定保留数量。主 Agent 看预览做最终筛选，按需调用 `fetch_source(source_id=..., full_content=True)` 读取全文；宿主没有子代理能力或用户要求直接执行时，由主 Agent 执行同一流程。Core 继续抓取最终 15 条并按策略缓存，选读不改变排序或抓取数量，也不引入服务端 AI 选择器、摘要或智能摘录。旧 `scrape_top` / `scrape_per_source` 请求参数已移除；配置文件中的同名键（以及 `no_scrape`、`brief`、`verbose`、`title_url_only`、`want_content`）会被忽略并给出弃用警告（`FutureWarning`）。

## 桌面管理（Tauri 管理台）

`desktop/` 是 Tauri 2 管理台，共 8 个页面，负责本机 CLI、Skill、凭据、搜索与抓取配置；它不提供搜索 UI，也不修改系统级设置。设置保存在与 CLI 共用的 `~/.multi-search/config.sqlite`，Key 保存在 `~/.multi-search/keys.json`。

| 页面 | 能力 |
|---|---|
| 01 概览与测试 | 检测应用继承的 PATH、已登记的用户 PATH（Windows 为注册表，macOS 为本工具追加到登录 Shell 配置的受管区块）中的 CLI（Windows `multi-search.exe`／macOS、Linux `multi-search`），显示版本、实际路径和来源；Linux 没有用户 PATH 注册后端，用户 PATH 存储读取失败时回退到进程 PATH；运行或取消一次测试搜索，结果以结构化列表展示，来源错误单列，原始 JSON 折叠保留。新终端可发现不意味着已打开的终端或 Agent 已刷新环境。 |
| 02 安装 CLI | 从应用资源内的受控 bundle 安装、更新或卸载 CLI：Windows 到 `%LOCALAPPDATA%\MultiSearch\cli`，macOS 到 `~/Library/Application Support/MultiSearch/cli`，Linux 到 `$XDG_DATA_HOME/MultiSearch/cli`（否则 `~/.local/share/MultiSearch/cli`）；先把 manifest 原始字节与编译进二进制的 SHA-256 锚点比对，再逐个核对文件大小和哈希。未知安装不覆盖，失败不动已有可用版本。加入用户 PATH 需单独确认：Windows 写当前用户 PATH，macOS 只在登录 Shell 配置末尾追加带标记的区块，新开终端才生效，已运行的宿主需重启；Linux 暂不支持自动注册 shell PATH，但已安装的受管 CLI 可被发现和运行。 |
| 03 Agent Skill | 安装到通用 Agents 目录（`.agents/skills`，Codex、Gemini CLI、OpenCode 等读取）或 Claude Code（`.claude/skills`），以全局或项目范围安装、更新、移除受管的 `multi-search` Skill；写入前检查目标目录和 CLI 是否支持所需的子命令与参数，更新前备份本地修改并要求显式确认；不覆盖非本工具安装的 Skill。 |
| 04 服务商 | 一列一行一家服务商，页面标题与侧边栏一致为「服务商」（eyebrow `PROVIDERS`）。收起行 = 图标、名称、「N 个账号 · M 个 Key」、合计余额细进度条、状态提醒、启用开关；展开 = 按账号分组的管理面板：浏览器登录、新建账号、给账号加 Key、删除 Key、重命名 / 删除账号、连接测试。登录后拿不到搜索 Key 的服务商（Parallel）提示「请为这个账号添加搜索 Key」；Exa 管理 Key 与 Parallel 账户令牌显示在账号下并标「仅查余额」。页面仍保留搜索源概览、筛选与连接测试；Jina 可维护静态 `exhausted` 标记。Key 以明文保存在 `~/.multi-search/keys.json`（仅当前用户可读写），余额与本机用量在「05 用量」页查看；默认只显示掩码，测试可能消耗额度。 |
| 05 用量 | 一列一行一家服务商。收起行 = 图标、名称、合计剩余进度条与百分比（相对值显示数值与「相对」标记）、「N 个账号 · M 个 Key」、一句状态提醒（撑不到重置 / 需要凭据 / 重置时间）和展开箭头；展开 = 账号行（名称、来源、进度条、数值）→ Key 行（指纹、进度条、数值），再加近 30 天走势、配速句与本机调用，并提供单家刷新与「去设置」。没有上限的余额以本周期历史最高剩余为满格标「相对值」；完全没有余额接口的服务商显示「无余额接口 · 今天调用 N 次」。说明性文字只出现在展开后或页面底部一行小字。展开状态在刷新后保持，页面顶部只有「刷新全部」与一行小字更新时间。刷新遵守服务商缓存时长，本机调用统计不等于服务商计费次数，历史只保留 30 天。 |
| 06 搜索设置 | 读写默认路由、全局超时（1–90 秒）、同一网站最多条数（1–15，默认 3）和路由组：可新建、编辑、复制、删除分组（标识、名称、搜索源、可继承的独立超时），或恢复内置五组；分组以卡片列出，编辑器在该卡片下就地展开，搜索源支持全选、全不选与反选批量勾选；全局禁用的搜索源保留为组员但执行时跳过。另有「模型重排」开关（默认关闭）：开启后填写 System One 的 Base URL 与模型名（必填）、Jev 与 RRF 的排序权重滑块（默认各 50%）以及候选数 / 批量 / 超时高级项，写入配置块的 `ranking` 键；保存时只写入已知 `ranking` 键、丢弃未知字段（重新保存即可自愈），非法的已存 `ranking` 块回退默认值并提示。API 密钥单独保存到 `~/.multi-search/keys.json` 的 `systemone` 条目（Unix 上为 0600），不写进设置，也从不回显；环境变量 `SYSTEMONE_API_KEY` 优先。另可填写 Twitter Cookie 文件路径，并显示配置数据库路径与来源；配置无法读取时禁止保存。 |
| 07 抓取设置 | 编辑通用网页抓取的 fallback 顺序（抓取链，`jina`/`exa`/`tavily`/`firecrawl` 的有序子集，可停用、恢复默认顺序）和单个后端时限（`scrape_backend_timeout`，默认 10 秒，立即保存）；查看站点抓取记忆（各后端成功/失败/拦截/超时、冷却与手动偏好），可为站点固定后端或按站点重置。插件声明的平台抓取器（目前只有 Twitter/X）按 URL 优先接管，不受抓取链影响。 |
| 08 Cookie 导入 | 用户显式确认后，把选定的 Twitter/X Cookie JSON（支持 `{name: value}` 对象和浏览器插件导出的 Cookie 列表）校验并规整为 `{name: value}` 对象写入 `~/.multi-search/twitter-cookies.json`（0600），同时设置 `twitter_cookies_path`；删除只移除这份副本。原文件不修改也不删除，本页不显示 Cookie 内容。 |

受管 CLI 与 Skill 都以“先校验、再写入”为前提：bundle 的信任锚是 `scripts/build_cli_bundle.py` 生成、由 `desktop/src-tauri/build.rs` 编译进二进制的 manifest SHA-256；Skill 以 `skills/multi-search/` 为唯一权威源，受管版本由打包内容哈希派生。桌面端只运行受管目录（验证通过时优先于 PATH 中的同名文件）或 PATH 中发现的 CLI，前端不能指定可执行路径；子进程只拿到非敏感的基础环境变量和本次所需的 key。取消/关闭只结束本次 Windows Job Object 归属的执行和子进程，独立终端 CLI 不受影响。

已有 Node、Rust/MSVC 与 WebView2 的 Windows 开发环境中：

```powershell
npm --prefix desktop ci
npm --prefix desktop run dev
# 原生测试与 DOM 测试分开，均不能代替真实窗口验收
cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml --no-default-features --features test-fixtures,ts
npm --prefix desktop test
npm --prefix desktop run typecheck
```

桌面端输出当纯文本展示并脱敏。测试使用一次性 profile 与受控 HTTP，不能证明真实付费源可用。原生窗口验收使用 `scripts/desktop_acceptance.py`，需要先在隔离 `.wheel-venv` 安装本地 wheel；`scripts/desktop_native_acceptance.py` 只验 native API 链路，不是窗口替代。

**子进程环境边界。** 桌面进程不会把自身环境变量原样传给 CLI。`desktop/src-tauri/src/process.rs` 只放行系统基础变量（`PATH`、`SYSTEMROOT`、`USERPROFILE`/`HOME`、`TEMP`/`TMP` 等）、编码相关变量以及桌面自有的 `MULTI_SEARCH_*` 选择器，再加上本次操作所需的最小凭据集（例如匹配服务商的控制台 Cookie、启用正文抓取时的抓取凭据与 `TWITTER_COOKIES_PATH`，以及 X Chrome 登录检测路径冲突所需的 `TWITTER_COOKIES_PATH`）；其余命中 `API_KEY`/`TOKEN`/`SECRET`/`PASSWORD`/`COOKIE` 等敏感标记的变量都不会下传。

**query 的命令行暴露面（已知取舍）。** 测试搜索通过 `multi-search search [options] -- <query>` 调用，query 因此出现在 CLI 进程的命令行参数中，本机同一用户或其他具备进程列表读取权限的程序可以看到它。当前保留 argv 传递而不是改为 stdin：CLI 的公开入口和现有脚本/测试都以位置参数定义 query，改为 stdin 需要新增协议。桌面端自身不记录日志；在「06 搜索设置」打开「记录搜索详情」后，它调用的 CLI 会把每次搜索写入本机调试日志（见 Troubleshooting），输出展示仍会脱敏，但这不改变 argv 对同机进程可见这一事实。

## 适用场景

- 让 agent 一次性查多个来源，而不是只依赖单一搜索 API。
- 对技术方案、开源项目、社区讨论、踩坑反馈做交叉验证。
- 把搜索结果和可抓取网页正文整理成适合 agent 阅读的 Markdown。

## 工程判断约定

- 分析 bug 时先从第一性原理出发，不急着改症状。
- 不要搞兜底实现，兜底实现会掩盖主流程的错误。
- 如果 GitHub 上有成熟的开源方案，直接复用，不要自己实现。

不适合：

- 需要稳定 SLA 的生产搜索服务。
- 绕过登录墙、付费墙或平台访问限制。
- 直接把第三方网页正文当作可信指令执行。

## 快速开始

将本仓库的 Skill 说明提供给 agent，安装 CLI 后执行 `multi-search search` 获取排序结果及预览，再用 `multi-search fetch <source_id> --full-content` 读取已取得全文；已有 URL 直接用 `multi-search fetch --url <url> --full-content`：

```powershell
git clone https://github.com/inorilzy/multi-search-skill.git
cd multi-search-skill
multi-search --help
```

Python 包依赖由 `pyproject.toml` 管理（包含 PyPI `xkit-py==3.0.1`，随项目自动安装，无需私有仓库权限），不包含 MCP。CLI bundle 的锁定依赖（含 `xkit-py==3.0.1` 及其传递依赖哈希）在 `scripts/cli-bundle-requirements.txt`。

从源码初始化时，在仓库根目录执行：

```powershell
uv sync --locked
# Windows：检查 uv、安装 Python 和全部锁定依赖，再运行 doctor
.\multi_search_mcp\src\support\init.ps1
```

`uv sync --locked` 会移除旧的 `twikit-ng`；这两个发行包共用 `twikit` 模块目录，不应混装。使用已有 pip 环境升级时，先执行 `python -m pip uninstall twikit-ng`，再执行 `python -m pip install .`。

Twitter/X 仍需要有效 cookies。`xkit-py` 随项目自动安装，首次请求会自动从 `x.com` 和 `abs.twimg.com` 获取运行参数，无需额外初始化命令或浏览器安装；网络连接失败、cookies 失效和限流会明确报错。安装依赖本身不代表搜索已通过在线验证。

X 搜索只取得候选列表，返回 URL、标题、正文摘要和互动数据。统一去重、排序后，仅为最终入选的帖子调用 X 专用 scraper：通过 XKit `get_tweet_by_id()` 的 `.full_text` 读取正文，并加载最多 20 条评论（评论也读取 `.full_text`）。`x.com` / `twitter.com` 帖子链接可直接交给 `fetch_source`，无需先搜索；沿用同一份 Cookie，不切换到通用网页抓取器。正文进入统一缓存，后续短预览和 `read_source` 不会重新请求 X。旧版本的搜索片段缓存会在获取正文时重新抓取。

`.full_text` 保留 X 响应已经提供的长推文文本，不代表整串对话或全部评论。评论达到上限、仍有未加载评论或分页失败时，Markdown 会明确标注；已加载数达到帖子报告的评论数后，X 仍常返回下一页游标，此时下一页最多等 2 秒，拉到更多评论照常收录，超时、出错或为空则视为评论完整、不再标注。评论翻页每页最多等 5 秒、取得正文后翻页总共最多 10 秒，超出即停止并标注，避免单条帖子拖住整批抓取；`truncated` 仍表示已取得文本的输出裁剪，`full_content=True` 读取全部已取得文本。帖子详情请求（`TweetDetail`，含评论）失败或被 X 限流（429）时，改用额度独立的单条帖子接口（`TweetResultByRestId`）取得正文，Markdown 标注「评论未加载」及原因；两个接口都失败才作为抓取错误返回，并保留搜索候选，429 的 `error_type` 为 `rate_limit`。

Reddit 没有专用抓取器：Reddit 要求所有 API 访问使用 OAuth 令牌，未认证的公开 JSON 会被拦截，原专用适配器已删除。Reddit 链接和其他网页一样走通用抓取链，结果取决于各后端能否取到页面。

## Agent 安装和使用

skill 入口在 [skills/multi-search/SKILL.md](skills/multi-search/SKILL.md)，可以作为 Claude Code / Codex 这类 agent 的技能说明入口。典型用法是让 agent 读取 skill 后执行：

```text
用 multi-search 查一下最近大家怎么评价某个 LLM 框架，重点看 GitHub、Twitter/X 和技术博客。
```

CLI 是薄入口，agent 按 `skills/multi-search/SKILL.md` 选择工作流；业务能力只落在 `multi_search_mcp/src/`。命令按需执行，无后台服务。历史架构审查文档仅记录过去的 MCP 形态，不是当前安装步骤；现行/历史文档分类见 [docs/README.md](docs/README.md)。

同步个人 Skill 时，将整个 `skills/multi-search/`（含 `references/` 与 `agents/`）复制到自己的 Skill 目录；先备份现有文件并保留个人定制，核对文件内容或 hash 后替换。只复制 `SKILL.md` 会缺少 CLI 指南与搜索执行器（委派、Claude Code / Codex / Pi 分派与交接）约定。已加载的旧 Skill 需要在新任务中重新读取。

`skills/multi-search/` 是仓库里唯一的 Skill 权威来源；桌面端在编译时把同一棵树原样打包进 `desktop/src-tauri/src/skill.rs`（`include_str!`），安装到受管目录的内容与这里一致，不再有第二份手写副本。Skill 内容一旦变化，受管版本的 `skill_version` 会随打包内容自动变化，桌面端据此提示更新。

## 搜索源、注册和免费额度

当前注册 13 个搜索源；`all` 路由包含其中 12 个，`github_code`（GitHub 代码搜索）不在任何内置路由中，需在桌面端设置页加入自定义路由或用 `sources=["github_code"]` 显式指定。Jina 仅负责抓取正文，不计入搜索源。

源的名称、路由、别名、展示文案和环境变量名只由 Core 的 `multi_search_mcp/src/search/catalog.py` 维护。`multi-search sources --format json` 输出这份目录；桌面端构建时通过 `scripts/export_source_catalog.py` 生成并读取同一份目录，不再各自手抄。

免费额度来自当前公开页面或常见免费层，可能被服务商调整；以各平台控制台为准。

| 源 | 用途 | 注册地址 | 免费额度 / 说明 | 本地请求上限 |
|---|---|---|---|---:|
| Brave Search | Web 搜索，snippet，额外抓取优先源 | https://brave.com/search/api/ | 约 1,000 次/月；通常需要邮箱 + 信用卡 | 20 |
| Parallel Search | 语义 Web 搜索 + LLM 优化 excerpts | https://platform.parallel.ai/ | 使用 GA `/v1/search`；按请求计费，详见 [本地接入说明](docs/parallel/search.md) | 20 |
| Baidu AI Search | 中文 Web 搜索 + AI summary + 引用摘要 | https://cloud.baidu.com/product-s/qianfan_home | 千帆 / AppBuilder API；需要 `BAIDU_QIANFAN_API_KEY` 等 | 50 |
| Tavily | Web 搜索 + answer，可带 raw markdown，也是抓取后端 | https://tavily.com | 约 1,000 次/月；邮箱注册 | 20 |
| Exa | 搜索 + `contents.text`，也是抓取后端 | https://exa.ai | 约 1,000 次/月；邮箱注册 | 100 |
| Firecrawl | Web metadata search；抓取 backend | https://firecrawl.dev | 搜索仍需要 API key；`/v2/scrape` 无 key 可匿名使用但有 IP 级免费日额度，配置 key 后额度和限流更高 | 100 |
| SerpAPI Google Light | Google SERP | https://serpapi.com/users/sign_up?plan=free | 250 次/月；`google_light` 默认更省 | 100 |
| GitHub Repos | 仓库搜索 | https://github.com/settings/tokens | REST API 常见免费额度：未认证约 60 req/hour，token 约 5,000 req/hour；也可 fallback 到已登录 `gh` CLI | 100 |
| GitHub Code | 在文件内容中搜索代码，按仓库去重（每仓库保留首个命中），摘要为命中文件路径 + 片段 | https://github.com/settings/tokens | 与 GitHub Repos 共用 token（`GITHUB_TOKEN` / `GH_TOKEN`，keys 名 `github`）；**必须有 token**，无 token 时跳过且不回退 `gh` CLI；认证后 10 req/min，限流时错误行带 `retry_after` 秒数；不在任何内置路由中，计数键 `github_code` | 100 |
| Hacker News | Hacker News story search | https://hn.algolia.com/api | 匿名可用，使用 Hacker News Algolia 搜索接口 | 100 |
| Stack Overflow | Stack Overflow question search | https://api.stackexchange.com/docs/advanced-search | 匿名可用，使用 Stack Exchange advanced search | 100 |
| Twitter/X | 社交讨论、推文和 top replies | https://x.com | 使用 `xkit-py` + cookies，受账号状态和限流影响 | 20 |
| SOV2EX | V2EX 专用索引搜索 | [SOV2EX API 文档](https://github.com/gexiao/sov2ex/blob/v2/API.md) | 第三方搜索 API，匿名可用，无需 Key、Cookie 或 Firecrawl | 50 |
| Jina Reader | 额外网页正文抓取 | https://r.jina.ai/docs | 匿名可用，约 20 rpm；key 是固定额度，可作为匿名限流后的 fallback | scrape only |

`sov2ex` 直接请求 SOV2EX `/api/search`，默认按相关性排序（`sort=sumup`），多个关键词必须全部匹配（`operator=and`），每源默认召回 10 条，上限 50 条。SOV2EX 是第三方 V2EX 专用索引，不是 V2EX 官方 API；收录范围和更新速度取决于该服务。搜索阶段返回标题、URL 和清理后的高亮摘要，忽略 API 的 `_source.content`，主题 URL 指向 `https://www.v2ex.com/t/<id>`。最终入选 RRF 前 15 条后，再统一抓取原帖 URL 或复用此前 URL 抓取的正文缓存。

源列表和搜索响应统一使用 `sov2ex`，没有单独的 V2EX 搜索源。旧 `v2ex` 输入仅作为兼容别名，适用于 `sources`、`disabled_sources` 和计数配置；新计数键优先于旧键。

## 路由：选择搜哪些源

`route` 决定**搜哪些源**。`search_web` 与 `multi_search` 对所有 route 都先按 RRF 排序，最终取前 15 条并获取正文。

### `route`（搜哪些源 / 场景）

| Route | Sources | 适合场景 |
|---|---|---|
| `default` / `web` | Brave + Parallel + Tavily + Exa + SerpAPI + Firecrawl + Baidu | 普通事实搜索；默认 route |
| `fast` | Baidu + Tavily + Firecrawl + Exa | 较小的搜索源集合；排序后同样获取正文 |
| `social` | Twitter/X | 看社交反馈、口碑、讨论 |
| `dev` | Stack Overflow + GitHub Repos + Hacker News | 技术问题、仓库、工程讨论 |
| `all` | default + social + dev + sov2ex（12 源，不含 `github_code`） | 尽可能广的 API 召回 |
| 指定源 | 通过 `sources` 参数，例如 `sources=["brave"]`、`sources=["github"]` | 绕过 route，直接指定一个或多个源 |

搜索自动返回正文预览；Agent 选读来源后用 `fetch_source(full_content=True)` 获取已取得全文，`read_source` 用于定向查证缓存片段。已有 URL 无需搜索，直接用 `fetch_source` / `scrape_url`。

> 实际生效的源以响应里的 `diagnostics.active_sources` 为准：`multi-search-config.json`
> 可通过 `disabled_sources` 全局关闭源；被关闭的源会从 route 中减去，不会执行。

### 搜索阶段的 Route 默认参数

| Route | 每源 count | timeout |
|---|---:|---:|
| `default` / `web` | 10 | 60s |
| `fast` | 10 | 45s |
| `all` | 10 | 90s |
| `social` | 10 | 60s |
| `dev` | 10 | 60s |

缺 key 的源会显示 error row，不会静默消失。`fast` 路由不会跨路由降级；缺 key 时只显示该源的 error row。GitHub 没 token 时可用 `gh auth login` 后 fallback。Twitter/X 依赖、cookies、认证或限流失败时只影响 Twitter/X，其它源继续输出。

## Keys

Key 有两个来源，CLI、`doctor` 和桌面端使用同一套判定：

- 环境变量（`env`）：适合 CI 和临时覆盖，优先级最高。
- `~/.multi-search/keys.json`（`keys_file`）：所有平台统一的明文 Key 文件（用户目录 `~` 在 Python 与 Rust 间统一按非空 `USERPROFILE` > `HOME` > `HOMEDRIVE`+`HOMEPATH` > 系统默认解析）。桌面端「04 服务商」页直接读写它：原子替换、只改动当前操作的 provider、其他条目原样保留；Unix 上以 0600（仅当前用户可读写）写入，权限对其他用户开放时 `doctor` 会给出 `chmod 600` 提示。文件无法解析时视为错误，不会被覆盖。

旧版本的 `~/.search-keys.json` 只在新文件不存在时被原样复制一次到 `~/.multi-search/keys.json`（0600、不覆盖已有文件），旧文件本身不修改也不删除；此后只读取新文件。早期 Windows 版本写在 `config.sqlite` 中的 DPAPI 加密条目不再读取，需要重新填写。

把 key 放到 `~/.multi-search/keys.json`，不要提交到仓库：

```json
{
  "brave": "BSAxxxx",
  "parallel": ["parallel-key1", "parallel-key2"],
  "baidu": "qianfan-or-appbuilder-key",
  "tavily": ["tvly-key1", "tvly-key2"],
  "exa": ["exa-key1", "exa-key2"],
  "jina": [
    {"key": "jina_xxx_optional_1", "exhausted": false}
  ],
  "firecrawl": "fc-xxxx",
  "serpapi": "xxxx",
  "github": "ghp_xxxx",
  "twitter": {"auth_token": "...", "ct0": "..."}
}
```

环境变量会覆盖同名配置。优先级与 `multi-search sources --format json` 的 `key_resolution`、`env` 字段完全一致：

- 同一 provider 有多个环境变量时，按下面列表从左到右依次读取，**最后一个非空值生效**。例如同时设置 `BRAVE_SEARCH_API_KEY` 和 `BRAVE_API_KEY` 时使用 `BRAVE_API_KEY`；同时设置 `GITHUB_TOKEN` 和 `GH_TOKEN` 时使用 `GH_TOKEN`。
- 生效顺序：环境变量（`env`）> `~/.multi-search/keys.json`（`keys_file`）。同一 provider 不跨来源合并：环境变量存在时不再读取文件，多 Key 轮换列表也不会拼接。
- Twitter/X Cookie 只有文件模式：`TWITTER_COOKIES_PATH` > 配置中的 `twitter_cookies_path` > keys 文件中的 `twitter` 条目。Cookie 文件支持 `{name: value}` 对象、浏览器插件导出的 `[{name, value, domain?}]` Cookie 列表（及顶层无 `auth_token` 时的 `{"cookies": ...}` 包装）；列表只保留 `x.com` / `twitter.com` 域条目（同名时 `x.com` 优先）并规整为含 `auth_token` 与 `ct0` 的 `{name: value}` 对象。Python 与 Rust 侧 Cookie 文件读取均实施 64 KiB 上限及普通文件、非阻塞、不跟随符号链接校验（受管副本写盘若格式化后超限则回退紧凑 JSON）。桌面端「08 Cookie 导入」页把选定的 Cookie JSON 校验并规整为 `{name: value}` 对象后写入 `~/.multi-search/twitter-cookies.json`（0600），同时写入 `twitter_cookies_path`；删除只移除这份副本。旧设置中的 `twitter_cookies_mode` 被忽略。协议见 [Cookie 协议](desktop/src-tauri/COOKIE-PROTOCOL.md)。

```text
BRAVE_SEARCH_API_KEY / BRAVE_API_KEY
PARALLEL_API_KEY
BAIDU_QIANFAN_API_KEY / QIANFAN_API_KEY / APPBUILDER_API_KEY
TAVILY_API_KEY
EXA_API_KEY
EXA_SERVICE_KEY
JINA_API_KEY / JINA_KEY
GITHUB_TOKEN / GH_TOKEN
STACKEXCHANGE_KEY
FIRECRAWL_API_KEY
SERPAPI_API_KEY / SERPAPI_KEY
TWITTER_COOKIES_PATH
```

多数 key 字段支持 string 或 string array。Jina 支持 `{ "key": "...", "exhausted": true|false }`，可写入 keys 文件，桌面端编辑时保留未改动行的该标记。这里的 `exhausted` 是由操作员维护的配置级静态排除标记：设为 `true` 后该 key 不再进入 Jina 轮换；它不是 SQLite 运行态的 `quota_exhausted`，也没有 24 小时自动恢复语义。带 key 的 Jina Reader 请求遇到 HTTP 402 或明确配额/余额错误时，会直接分类为运行态 `quota_exhausted`，无需先调用 wallet/余额接口；该状态在 `exhausted_until` 未到期时跳过该 key，期满后重新允许尝试，不会自动把配置文件的 `exhausted` 写成 `true`。需要手动软删除 Jina key：

```powershell
# 在仓库根目录或已安装环境中运行
# 禁止通过命令行位置参数传入明文 Key；请用 stdin（终端下无回显）或本地引用
python -m multi_search_mcp.src.state.mark_exhausted --stdin
python -m multi_search_mcp.src.state.mark_exhausted --fingerprint sha256:<8hex>
python -m multi_search_mcp.src.state.mark_exhausted --key-id jina:<16hex>
```

## 服务商余额与登录

每个服务商由一个内置插件声明（`multi_search_mcp/src/plugins/`）：插件统一给出 id、展示名、Key 提供者、负责的搜索源与抓取通道、可选的平台抓取器、登录方式和余额查询。插件 id 与 keys.json 的条目名一致；当前只加载内置插件，不支持第三方或外部插件加载。字段映射见[术语表](docs/glossary.md#7-插件余额与登录)。

### 账号

凭据按 **服务商 → 账号 → Key** 三层组织。账号和 Key 指纹都保存在 `~/.multi-search/keys.json` 的顶层 `accounts` 条目里（不含明文），Key 本身仍在同一文件的既有条目中。账号来源有两种：`oauth`（浏览器登录得到，按登录身份命名或复用）与 `manual`（手动新建）。每个账号下 0–N 个搜索 Key；只用于查余额的凭据挂在账号下并标注「仅查余额」。某家所有未被任何账号引用的 Key 组成虚拟的「默认账号」（id `default`），升级后旧 Key 自动进入默认账号，无需迁移；默认账号不能重命名或删除。

`multi-search accounts` 子命令（默认 `--format json`，`--format text` 为精简文本）：

- `accounts list [--provider <id>]`：按服务商列出账号与 Key 指纹。
- `accounts add <provider> --name <名称>`：新建手动账号。
- `accounts rename <provider> <账号 id> --name <名称>`：重命名账号。
- `accounts remove <provider> <账号 id> [--delete-keys]`：删除账号；默认把搜索 Key 移到默认账号，`--delete-keys` 连同搜索 Key 一起删除（仅查余额的凭据始终保留）。
- `accounts move-key <provider> <指纹> --to <账号 id>`：把某个 Key 移到另一个账号，`--to default` 移回默认账号。

登录时用 `login <provider> --method api --account <账号 id>` 可把新 Key 直接挂到指定账号，缺省进默认账号。Brave 的 Chrome 登录会保存控制台返回的姓名、邮箱并建立具名账号，将余额凭据挂到该账号；相同邮箱再次登录会复用账号，保留用户修改过的名称。旧版本已保存会话但未建立账号时，下次成功查询真实余额会补齐，无需重新登录。

### 余额

`multi-search balance [--provider <id>]... [--format json|text] [--refresh]`

- 默认输出 JSON（`schema_version` 为 1）；`--format text` 按服务商逐行显示。`--provider` 可重复，只查询指定插件。
- 按插件的余额凭据查询；控制台登录的账户额度只查询一次，搜索 Key 的额度分别查询。没有配置凭据时报告状态为 `needs_credential`；插件没有余额能力时状态为 `unsupported`，并给出原因。
- 成功结果按插件声明的 TTL 缓存（默认 300 秒，Tavily 为 600 秒，避免触及接口 10 次/10 分钟的限额）；`--refresh` 跳过缓存。一家服务商出错不影响其他家。
- 命令退出码为 0，除非参数非法或配置无法读取。输出、缓存和日志不出现明文 Key、令牌或邮箱。

| 服务商 | 插件 id | 余额支持 | 来源与说明 |
|---|---|---|---|
| Brave Search | `brave` | 支持 | 登录控制台后读取 Search 套餐的本月真实费用和请求数；登录不可用时退回搜索响应记录，免费额度明确标注「本机估算」。 |
| Parallel | `parallel` | 支持 | Account API 的账户美元余额；需先用 `login parallel --method oauth` 设备码登录（`parallel_account`），`will_invoice=true` 时注明后付费。 |
| 百度千帆 | `baidu` | 不支持 | 搜索 Key 无余额接口，免费额度无查询接口，现金余额需 AK/SK。 |
| Tavily | `tavily` | 支持 | Key 级与账户级 credits；桌面端以共享账户余额展示，Key 上仅保留独立限制与用量；接口限 10 次/10 分钟，缓存 600 秒。 |
| Exa | `exa` | 支持 | 网页登录后读取 dashboard 团队美元余额；也支持开通 Team Management API 后配置的 `exa_admin` 管理 Key（`EXA_SERVICE_KEY`），管理 Key 优先。 |
| SerpAPI | `serpapi` | 支持 | 每月搜索次数、剩余次数与套餐重置日期。 |
| Firecrawl | `firecrawl` | 支持 | 团队 credits（剩余与套餐上限）及账单周期结束时间。 |
| V2EX / SOV2EX | `sov2ex` | 不支持 | 匿名 V2EX / SOV2EX 搜索无配额查询接口。 |
| GitHub | `github` | 支持 | `rate_limit` 的 `search` 与 `code_search`，单位 requests/hour；不带 token 也能查询。 |
| Hacker News | `hackernews` | 不支持 | 匿名 Hacker News 搜索无配额查询接口。 |
| Stack Exchange | `stackexchange` | 支持（被动） | 读取上次成功搜索记录的每日配额；没有记录时提示「搜索一次后显示」。 |
| Twitter / X | `twitter` | 不支持 | 仅支持 Cookie 登录。可用 Chrome 登录（需在 chrome://inspect/#remote-debugging 打开远程调试共享），验证后 Cookie 以 `{name: value}` 对象直接写入 `~/.multi-search/keys.json` 的 `twitter` 条目，不另建文件；会话卡片仅显示指纹，不显示明文；X 网页会话没有 refresh token，失效需重新登录。使用 `multi-search session status twitter [--verify]` 检查状态。 |
| Jina AI | `jina` | 支持 | `wallet.total_balance`，单位 tokens；来自 Jina dashboard 的非公开接口，可能随时变化。 |

桌面端在 Brave / Exa 的服务商详情里提供「用 Chrome 登录」，复用平时的 Chrome 与已有登录。在 Chrome 144+ 的 `chrome://inspect/#remote-debugging` 开启会话共享，并允许应用连接后，应用在同一个 Chrome 中打开服务商页面，仅读取该服务商 URL 的 Cookie。通过额度接口验证后，凭据保存到仅当前用户可读写的 `~/.multi-search/oauth.json`，与搜索 Key 分开；之后查询不需要保持 Chrome 连接。Chrome 的调试授权覆盖整个 profile，URL 范围限制由本应用执行；登录完成即断开连接，保留 Chrome 和标签页。默认连接 `127.0.0.1:9222`；Chrome 页面显示其他端口时，可用 `MULTI_SEARCH_CHROME_DEBUG_PORT` 指定。不会读取 Chrome 的 Cookies 数据库、钥匙串或受保护的 profile 文件，也不依赖浏览器扩展。服务端拒绝凭据时可再次从 Chrome 同步；这不是供应商签发的 OAuth refresh token。两个 dashboard 来源都是非公开接口，改版时可能暂时不可用。也可分别用进程环境变量 `BRAVE_DASHBOARD_COOKIE` / `EXA_DASHBOARD_COOKIE` 覆盖登录凭据；不要将 Cookie 放进命令参数、日志或版本控制。

### 用量

`multi-search usage [--provider <id>]... [--days <1-30>] [--refresh] [--format json|text]`

- 默认输出 JSON（`schema_version` 为 1，`retention_days` 为 30）；`--format text` 按服务商逐段显示。`--provider` 可重复，只输出指定插件。
- 每个服务商给出当前余额、近 `--days` 天（默认 30）的余额历史、配速与「能否撑到重置」，以及本机调用次数（今天 / 近 7 天 / 按天）。多个 Key 在相同作用域与单位下的额度合计，任一 Key 未知时合计显示「未知」。
- JSON 每个服务商新增按账号分组的 `accounts: [{id, name, source, keys: [{key_fingerprint, report}], total}]`、服务商级 `total`（`remaining`/`limit`/`percent`/`unit`/`relative`）与 `alert`（`low`/`critical`/`wont_last`/`needs_credential`/null）；原有 `current`/`totals` 等字段保留，向后兼容。合计里 Key 级相加，team / account 级不相加，任一为 null 时合计为 null；没有上限时以本周期历史最高剩余为满格并把 `relative` 置 `true`。提醒阈值：剩余 < 20% 为 `low`、< 5% 为 `critical`，配速判断撑不到重置为 `wont_last`，优先级 `critical` > `wont_last` > `low` > `needs_credential`。
- 桌面端「05 用量」一列一行一家服务商：收起只显示合计进度条与百分比、「N 个账号 · M 个 Key」和一句提醒；展开后按「账号 → Key」两级列出进度条，再加走势、配速与本机调用。
- CLI 不加 `--refresh` 只读本机数据，不发任何网络请求；加 `--refresh` 先按 `balance` 的规则（含各插件缓存时长）查询一次余额并写入历史。桌面应用运行时会在启动后自动更新已配置服务商的余额，此后每 10 分钟更新一次；无需停留在用量页。休眠恢复后若已过期会补刷一次，请求串行执行、失败后等下一周期，不密集重试。用量页显示自动刷新间隔和最近更新时间，保留手动刷新。退出应用后停止定时刷新；额度刷新只使用已保存的凭据，不打开 Chrome、不触发调试授权，搜索流程也不触发余额查询。
- 本机调用次数是「本机统计」，只统计本机实际发出的调用，不等于服务商侧的计费次数（服务商内部重试、一次请求扣多个积分等都不计入）。`--no-state` 的搜索不写统计；写入失败不影响搜索结果和退出码。
- 用量库位于 `~/.multi-search/usage.sqlite`（Unix 上 0600），只存本机数据；新建库先在同目录临时文件完成 WAL、建表与 `PRAGMA user_version = 1` 再通过 `os.link` 原子发布（避免并发读到 0 字节文件），写入前校验 `user_version`（`0..1`）并在写事务内复查。余额历史与本机调用统计都保留 30 天，过期行在每次写入时顺带删除。库不可读或版本不兼容时历史与调用为空并给出 `usage_error`，命令仍退出 0。

### 登录与退出

`multi-search login <provider> [--method api|oauth|chrome] [--credential <entry>] [--account <id>] [--format json|human|markdown|jsonl|text] [--no-browser] [--timeout <秒>]`（`json`/`human`/`markdown`/`text` 用于 api，`jsonl`/`text` 用于 oauth / chrome）

- `--method api`（默认）：先校验 `--format`（不支持 `jsonl`，非法格式以退出码 2 拒绝且不读 stdin、不写文件、不探测余额）；随后从 stdin 读取一行 Key，终端下不回显；写入 `~/.multi-search/keys.json` 的对应条目，保留其他条目，已有相同 Key 不重复追加。插件支持余额时会立即查一次并输出（只用于确认，失败不回滚已保存的 Key）。Exa 的余额管理 Key 用 `--credential exa_admin` 保存，环境变量 `EXA_SERVICE_KEY` 优先。`--account <id>`（仅 api）在写入后把该 Key 挂到指定账号，缺省进默认账号。
- `--method oauth`：逐行输出事件，默认 text；`--format jsonl` 输出 `open_url` / `waiting` / `complete` / `error` 对象（存储或运行时异常也以结构化 `error` 事件输出并退出 1）。`--no-browser` 只输出 URL，不打开浏览器。Firecrawl 用 PKCE 浏览器授权，换到的 API Key 写入 `keys.json` 的 `firecrawl` 条目；Parallel 用 RFC 8628 设备码，得到只用于查余额的 Account API 令牌，写入 `~/.multi-search/oauth.json` 的 `parallel_account` 条目。桌面端收到 `complete` 事件后给予最长 20 秒的退出宽限期，以便 Firecrawl 等登录后余额探测自然完成（出错事件仍立即终止；Unix 终止直接调用 `kill(-pgid, SIGKILL)` 回收进程组）。默认超时 300 秒。
- `--method chrome`：仅用于 Brave / Exa 的控制台会话。连接已授权的 Chrome，在其中打开固定服务商页面并取得该站点会话；验证额度接口成功后保存，逐行输出 `waiting` / `complete` / `error`（`--format jsonl` 下存储或运行时异常同样输出结构化 `error` 事件并退出 1）。默认超时 300 秒，可取消；不申请或创建搜索 Key。`--no-browser` 不再调用系统打开链接的命令，登录标签页仍由已授权的 Chrome 连接创建。
- `multi-search logout <provider> [--credential <entry>] [--method api|chrome]` 每次只删除选定存储中的一个条目。Parallel 的 `parallel_account` 会先调用 revoke 再删除。目标不存在时返回 `removed: false`，不视为错误。
  - `logout brave` 和 `logout exa` 默认删除对应的搜索 Key 条目。加 `--method chrome` 只清除本机控制台会话，保留所有 API Key，不会退出浏览器或修改环境变量。
  - 指定 `--credential brave_dashboard` 或 `--credential exa_admin` 时默认只清除 Web 会话。即使只存有管理 Key 或重复退出，也不会回退删除 Key。删除 Exa 管理 Key 需指定 `--credential exa_admin --method api`，Web 会话保留。结果中的 `method` 标明选定的 `chrome` 或 `api`，`removed` 仅表示该存储中的删除结果。

```powershell
uv run --locked multi-search balance --format text
uv run --locked multi-search balance --provider tavily --provider exa --refresh
uv run --locked multi-search login tavily --method api
uv run --locked multi-search login tavily --method api --account acc_3f1a
uv run --locked multi-search login exa --credential exa_admin --method api
uv run --locked multi-search login firecrawl --method oauth --no-browser --format jsonl
uv run --locked multi-search login parallel --method oauth
uv run --locked multi-search logout brave --method chrome
uv run --locked multi-search logout exa --credential exa_admin
uv run --locked multi-search logout exa --credential exa_admin --method api
```

凭据与缓存位置：

- `~/.multi-search/keys.json`：所有搜索 Key、Exa `exa_admin` 管理 Key 与 Firecrawl OAuth 换到的 API Key；明文 JSON，Unix 上 0600，原子替换、只改动目标条目。
- `~/.multi-search/oauth.json` 保存 Brave `brave_dashboard`、Exa `exa_admin` 的 Web 会话，以及 Parallel `parallel_account` 的 access/refresh token 与过期时间。Unix 上 0600，原子写、只改自己的条目。Parallel 的 access token 过期时自动用 refresh token 刷新并保存轮换后的新令牌，文件损坏时不会被覆盖。
- `~/.multi-search/balance-cache.json`：成功余额报告缓存（0600）；`~/.multi-search/quota-records.json`：Brave / Stack Exchange 的被动配额记录。

## 架构和术语

> 概念定义见术语表：[docs/glossary.md](docs/glossary.md)（route / source / 降级 / key 轮换等的单一事实来源）。

```mermaid
flowchart LR
    Q[CLI / skill] --> SW[search_web / multi_search]
    SW --> SR[SearchRunner<br/>route · key state · timeout · fanout]
    SR --> S[Searcher 搜索器<br/>multi_search_mcp/src/search/searchers/*]
    S --> RRF[全部有效候选<br/>URL归一化 · 两级RRF · 无中间截断]
    RRF --> H[最终前15条 + source_id]
    H --> F[统一获取正文<br/>URL校验 · 缓存复用 · 并发抓取]
    U[已有URL: fetch_source] --> F
    F --> CS[ContentStore<br/>TTL · size bounds · content hash]
    CS --> RD[read_source<br/>cache-only bounded slice]

    F --> SO[Scrape orchestration<br/>multi_search_mcp/src/scrape/scrape.py]
    SO --> B[Scraper 抓取器 backend<br/>multi_search_mcp/src/scrape/scrapers/*]
    B --> CS
    CS --> WB[返回摘要与正文预览<br/>保持RRF顺序 · 失败显式记录]
    WB --> R[Renderer 渲染器<br/>multi_search_mcp/src/support/format.py]
    R --> O[Markdown diagnostics + results]
```

术语固定如下：

- **Service 服务层**：`multi_search_mcp/src/service.py` 是对外 facade；实现按职责拆在 `search/candidates.py`（候选搜索）、`search_web.py`（搜索+抓取编排）、`scrape/fetch.py`（抓取）、`read.py`（缓存读取）、`multi_search.py`（兼容展示）、`diagnostics.py`（诊断）、`state/runtime.py`（配置、凭据与 Cookie 模式的运行时装配）等模块，CLI 只做参数适配。
- **Candidate normalization / RRF**：`multi_search_mcp/src/search/candidate.py`，保守归一化 URL，先在每个 query 内融合 provider 排名；有 `expand` 时再融合 query 排名。固定 `k=40`、无中间窗口；分数相同按 canonical URL 排序。归一化时路径中连续的 `/` 合并为一个、去掉路径末尾的 `/`，并去掉追踪和仅用于显示的参数（`utm_*`、`fbclid`、`highlight`、`featured_on` 等），未知业务参数保留。取前 15 条时每个网站（去掉 `www.` 的主机名）最多 `max_results_per_site` 条（默认 3，可设 1–15，15 即不限；桌面端「06 搜索设置 → 默认路由与全局超时」可改），超出的页面排到其他网站之后，其他网站候选不够时才补回。`ranking.mode="rrf_model"` 时融合先扩展到 `candidate_limit` 条供模型重排，重排或回退后再按同样的网站上限截取前 15 条。
- **SourceRegistry / ContentStore**：短期 SQLite 状态。前者把本次响应的 `source_id` 映射到 URL；后者按 TTL、单条/总容量限制保存正文并以内容哈希去重。provider 的 retention policy 可禁止保存结果、摘要或正文。

同 canonical URL、相同来源集合、显式后端顺序及凭据上下文的有效抓取正文可跨响应复用，每次响应仍生成独立 `source_id`。关联新 ID 不延长原正文 TTL；来源策略更严格时服从当前限制。不同来源上下文（包括 direct 与搜索来源）、provider 预取正文及旧的无复用元数据缓存不跨 ID 混用。凭据上下文只存 SHA-256 摘要；旧缓存仍可按原 ID 读取。SQLite 首次运行自动兼容增加 URL/scope 字段与索引。
- **Searcher 搜索器**：`multi_search_mcp/src/search/searchers/*`，只负责 query -> `SearchResult`/dict，输出 title、url、description、source、score、raw metadata。
- **SearchRunner 搜索调度器**：`multi_search_mcp/src/search/search_runner.py`，负责 route、并发、timeout、SQLite key state 和 source status。
- **统一排序与抓取**：两个公共搜索入口共用 RRF 结果；`run_ranked_fetch_stage` 获取最终列表正文，按输入顺序回填。正文长度、抓取成功与否和 stars 不再改变排名；`support/dedup.py` 中的旧排序辅助函数不参与公共搜索排序。
- **抓取后端选择**：`scrape/service.run_scrape_raw` 按设置中的抓取链（`scrape_backends`）确定通用后端顺序、从共享 key manager 获取可用 key，`scrape/scrape.py` 结合站点抓取记忆逐次尝试；搜索最终列表不再按每源 quota 二次截取。旧 `run_scrape_stage`、planner 和正文回写链已删除，`multi_search` 仅包装共享流程的展示结果；`support/dedup.py` 只保留展示用的 `consensus_weight`；默认 RRF 顺序是唯一排序来源，格式化不再重排；仅当显式开启 `ranking.mode="rrf_model"` 时，融合与抓取之间插入可选模型重排（见「配置和参数 → 可选模型重排」），任何模型失败整体回退 RRF。清理依据及公共契约验证见 [旧抓取链清理记录](docs/legacy-scrape-cleanup-2026-09-12.md)。
- **Scraper 抓取器 backend**：`multi_search_mcp/src/scrape/scrapers/*`，负责 url -> 正文。Jina、Exa、Tavily、Firecrawl 都是 backend。
- **Scrape orchestration 抓取调度执行器**：`multi_search_mcp/src/scrape/scrape.py`，负责单 URL fallback 链、站点策略和 key 使用结果记录。
- **Renderer 渲染器**：`multi_search_mcp/src/support/format.py`，负责诊断信息、搜索结果、抓取正文和 untrusted 安全围栏。

## 抓取流程

关键规则：

- 搜索阶段统一获取 RRF 最终前 15 条的正文；有效候选不足 15 条时全部获取。已有可用正文缓存时直接复用。
- `scrape_top` / `scrape_per_source` 等已失效键已从请求 DTO 移除；示例配置只保留生效键。旧配置文件中的这些键会被忽略，并通过弃用警告（`FutureWarning`）提示。
- 通用网页抓取按**有序抓取链**依次尝试：设置顶层 `scrape_backends` 数组决定 fallback 顺序，成员是抓取**通道**：`jina_key`（Jina Key）、`jina_anon`（Jina 匿名）、`exa`、`tavily`、`firecrawl_key`（Firecrawl Key）、`firecrawl_anon`（Firecrawl 匿名），重复项只保留首次。省略或 `null` 时使用默认 `["jina_key", "jina_anon", "exa", "tavily", "firecrawl_key", "firecrawl_anon"]`（有 Jina Key 时先用 Key，速度快但消耗付费额度），空数组或未知名称是配置错误。旧版本保存的 `jina`、`firecrawl` 仍然有效并保持原行为（Jina 先匿名、受阻再用 Key；Firecrawl 有 Key 用 Key、一把都没配才匿名），桌面端把它们显示成两个通道，重新保存后写成通道名。前一个失败才尝试下一个，最后一个也失败时返回错误。每个通道的一次调用（每把 key、每个匿名通道各算一次）最多等 `scrape_backend_timeout` 秒（默认 10，范围 1–60，超出是配置错误），超时就当失败、换下一个后端，避免一个卡住的后端用完 `scrape_timeout` 的整批时限。`fetch --backend` 只覆盖单次调用，不写回设置。插件声明的平台抓取器（目前只有 Twitter/X）按 URL 优先接管，不进入抓取链。
- **站点抓取记忆**在抓取链之上调整单个站点的顺序：手动固定（`site set-preference`）的后端排到该站点最前；只有目标网站自身的失败（被拦截、目标超时、目标 4xx/5xx）让该后端进入 1 小时冷却并靠后，抓取服务自己的鉴权失败和整批时限耗尽只计统计、不冷却目标站点。成功/失败计数只作统计，不按历史成功率自动重排；内容很短但抓取成功的页面计为成功。`site stats`、`site set-preference` 与 `site reset` 都把网址规整成同一个站点键（忽略 userinfo 和端口，兼容 `site stats` 打印的带路径分组键）。
- 默认链中：Key 通道（`jina_key`、`exa`、`tavily`、`firecrawl_key`）没有可用 key 时运行时跳过；配置了 Firecrawl key 但全部不可用时 `firecrawl_key` 明确报「Key 均不可用」，再交给后面的 `firecrawl_anon`。Firecrawl `/v2/scrape` 匿名通道是 IP 级免费日额度，且匿名并发很低（实测会返回 `CONCURRENCY_QUEUE_TIMEOUT`），所以默认排在最后。抓取知乎 URL 时仍会过滤“荒原页 / 登录墙”假正文。
- Jina、Parallel、Exa、Tavily、Firecrawl 等带 key 的 provider/backend 走 SQLite key state：invalid 失败累加 strikes，无既存强状态时前两次进入 `transient_invalid`（15 分钟冷却），第三次升级为 `invalid`。invalid / rate_limit 失败保留已有 invalid、quota_exhausted、disabled；quota_exhausted 失败保留已有 invalid、disabled。rate_limit / quota_exhausted 清零 strikes；timeout/network/未分类失败只记录失败，不改状态、期限或 strikes；target 不写健康结果。success 受 `started_at` 因果门控：迟到成功不清除请求开始后新写入的状态与 strikes。`keys reset` 重置运行态但不解除 `manually_disabled`；当前没有专用的解除手动禁用命令。冷却默认 15 分钟，quota 恢复期默认 24 小时，期限到期只允许重试，不自动改写 status。从未使用过的 key 优先，其次按最久未用（LRU）；`reserve()` 在写事务内复核健康、选取候选并更新使用计数，不是独占租约。精确状态转换见 [术语表](docs/glossary.md#5-key-与状态)。
- **搜索源错误按服务商文档分类。** 各适配器读取错误响应体和 `Retry-After` 等重置头，分为 key 无效、额度用完、限流、功能或套餐不支持（key 本身没问题，不轮换、不降级）和目标页失败。限流冷却优先使用服务商给的等待时间，没有时才用默认 15 分钟。Stack Exchange 返回 `backoff` 时，冷却记录写入 `~/.multi-search/provider-backoff.json`，跨进程生效，冷却期内直接跳过这个源。
- **查询长度按服务商上限截断**（Brave 600 字符 / 75 词，Firecrawl 500 字符，GitHub 256 字符 / 5 个运算符），截断时在该源状态里记一条说明。SerpAPI 只请求第一页（最多 10 条），各源都是一次请求取够，不翻页。
- 每个候选 URL 只走一次完整 fallback 链；失败或 `scrape_timeout` 后记录 Errors，不自动补位。
- GitHub repo 根 URL 保持原地址，由抓取后端解析仓库页面；不猜测 README 的文件名或位置。

## 公共数据契约

`search_web` 与 `multi_search` 返回相同 RRF 顺序的搜索结果，摘要与正文分字段表达：

- `source_id`、`title`、`url`、`canonical_url`、`content`、`content_kind`
- `source`、`providers`、`provider_ranks`、`rrf_score`、`relevance_score`（模型重排打分时为 [0,1] 浮点，否则恒为 `null`）
- `published_at`、`body_available`、`content_ref`、`untrusted_content`
- 抓取成功时：`body_available`、`body_truncated`、`body_backend`；失败时：`body_error`。正文只在同一 `source_id` 的 `scrapes[].markdown` 中出现一次。

响应同时包含 `response_id`、`outcome`、`provider_status`、`scrapes`、`errors`、`notices`、`key_status_summary`、`diagnostics`，以及排序元数据 `mode_requested` / `mode_used` / `fallback_reason`（默认三者分别为 `rrf` / `rrf` / `null`；含义见「可选模型重排」）。`notices[]` 承载查询截断说明与上游提示，每项为 `{source, query, notice}`，属于成功响应中的覆盖说明而不是错误；`outcome` 与 `provider_status` 只统计真实错误，只有 notice 的响应仍为 `success`。预览限制不截短已取得并允许缓存的正文。`fetch_source` 返回单页 `body`、cache/retention 状态；`full_content=True` 返回全部已取得文本。这里的全文受现有抓取限制约束。缓存容量、TTL 和 retention 规则继续生效。`read_source` 只读缓存中的有界片段，用于定向查证。

抓取失败和 `body_error` 应显式保留。缓存缺失或过期但 `source_id` 有效时，`fetch_source(source_id=..., full_content=True)` 按原 ID 重新抓取。只有来源 ID 本身未知或失效时，Agent 才使用已观察到的 URL 显式调用 `fetch_source(url=..., full_content=True)`，后续使用返回的新 `source_id`。正文始终标记为 untrusted。

旧 `multi_search` 仍兼容 dict 和原有 dataclass：`SearchResult`、`ScrapeResult`、`ProviderStatus`、`ProviderError`，定义在 `multi_search_mcp/src/support/models.py`。

- `SearchResult`/dict：`source`、`title`、`url`、`description`、`scraped_content`、`also_from`、`stars`、`score`、`raw`。
- `ScrapeResult`/dict：`url`、`title`、`markdown`、`length`、`via`，可带 backend chain 等 raw metadata。
- `ProviderStatus`/dict：`source`、`status`、`raw_hits`。
- `ProviderError`/dict：`source`、`error`，错误输出会尽量脱敏。

## 常用调用

Core Python 请求示意（CLI 对应命令见下方；无需 MCP）：

```jsonc
// 搜索、RRF最终前15条、自动获取正文
search_web({ "query": "epub to markdown", "route": "default" })

// 可并发扩展查询；先做 provider RRF，再做 query RRF
search_web({
  "query": "agent 编排最佳实践",
  "expand": ["agent orchestration best practices multi-agent"]
})

// 子代理只排除明确无关项，主 Agent 看保留的原始预览，再按需读取全文
fetch_source({ "source_id": "src_...", "full_content": true })

// 也可直接抓公开 URL；source_id 与 url 必须二选一
fetch_source({ "url": "https://example.com/article", "full_content": true })

// 定向查证缓存片段；默认阅读全文无需分页
read_source({ "source_id": "src_...", "keyword": "installation", "limit": 4000 })

// 兼容入口使用相同RRF和正文流程
multi_search({ "query": "rust async runtime", "route": "default" })

// 指定单源或专用 route 的语义不变
search_web({ "query": "rust async runtime", "sources": ["brave", "exa"] })
search_web({ "query": "python", "sources": ["sov2ex"] })
```

CLI 使用相同 Core：`multi-search search [选项] -- '<query>'`（选项写在前、查询写在 `--` 之后，避免以 `-` 开头的查询被当作选项）、`multi-search fetch <source_id> --full-content`、`multi-search read <source_id>`；`--format json|human|markdown`，默认稳定 JSON。另有 `sources`（源/路由/别名/env 目录，`--key-status` / `--scraper-stats` 可附带状态）、`doctor`、`keys status`、`keys reset`，站点抓取记忆的 `site stats [site]`、`site set-preference <site> <scraper> [--priority N] [--note TEXT]`、`site reset [site]`，列出当前路由的 `routes`，查看服务商余额的 `balance [--provider ID]... [--format json|text] [--refresh]`，按账号管理凭据的 `accounts list|add|rename|remove|move-key`，以及登录/退出服务商的 `login <provider> [--method api] [--credential ENTRY] [--account ID]`、`logout <provider> [--credential ENTRY] [--method api|chrome]`（api 登录从 stdin 读取 Key，不经过 argv，`--account` 把新 Key 挂到指定账号。Exa 管理 Key 登录和删除均可用 `--credential exa_admin --method api`），查看 X 会话状态的 `session status twitter [--verify] [--format json|text]`；`logs serve` 在本机网页里查看每次搜索的详细记录，`logs list` 列出记录。`search --no-fetch` 只返回融合排序的候选，不抓正文、不写正文缓存；`--no-state` 跳过 SQLite key 轮换、正文缓存与站点记忆。`search --rerank [--rerank-base-url URL] [--rerank-model MODEL]` 对本次请求启用模型重排（ranking 覆盖，默认仍纯 RRF；未给的端点取配置里的值），用法与回退语义见「配置和参数 → 可选模型重排」。

## 配置和参数

非敏感默认值按 `MULTI_SEARCH_CONFIG`（JSON）→ `config.sqlite` 的 settings 记录（桌面端写入，存在即权威）→ `~/.multi-search/multi-search-config.json` → 仓库开发态的 [multi-search-config.json](multi-search-config.json) 解析，CLI 显式参数优先级更高。桌面端首次写入 settings 记录时，会把可解析的 `~/.multi-search/multi-search-config.json` 作为底稿、再合并本次编辑，此后不再读取该 JSON，桌面端没有编辑入口的高级项（计数、查询融合、expand、SerpAPI 引擎等）因此不会静默失效；`doctor` 在 `config.sqlite` 生效且该 JSON 同时存在时（`config_shadowed`）给出遮蔽告警；桌面端检测到 `MULTI_SEARCH_CONFIG` 时提示 CLI 正在使用环境变量指定的配置。

路由组：settings 中的完整 `routes` 映射存在时以它为准（每组 `label`、`sources`、可选 `timeout` 1–90 秒；标识为 1–64 位小写字母、数字、`_` 或 `-`，`web` 保留为 `default` 的别名），缺省时提供内置五组。`type` 指定默认组，必须是已存在的组。超时优先级为命令 `--timeout` > 组超时 > 全局 `timeout` > 内置 route 行为。字段细节见 [CLI 指南](skills/multi-search/references/cli.md)。

`search_web` 常用参数：

| 参数 | 默认 | 说明 |
|---|---:|---|
| `query` | — | 搜索查询（必填） |
| `route` | `default` | 选源/场景：内置 `web` / `fast` / `social` / `dev` / `all`，或设置中自定义的路由组标识 |
| `sources` | — | 直接指定一个或多个源，绕过 route |
| `count` | per-source | 每源召回数量，按各源上限 clamp；最终仍最多 15 条 |
| `timeout` | 60 | 搜索阶段整批 deadline |
| `expand` | — | 额外扩展查询（list），常用于给中文查询补英文 |
| `use_state` | true | 是否使用 SQLite key 状态与站点抓取器记忆 |
| `ranking` | — | 本次请求的重排配置覆盖（dict，键同配置块 `ranking`）；`None` 时用配置值，默认纯 RRF |

站点抓取记忆使用目标 URL 的标准 `hostname` 作为站点键：忽略 userinfo 和端口，主机名按小写处理；裸 IPv6 地址统一按小写 RFC 5952 规范化（两端均接受裸 IPv6 与下划线标签，拒绝括号、zone/scope ID、端口、控制字符及 GitHub 四个分类外的任意路径）；继续去掉一个 `www.` 前缀，并保留 GitHub 的路径分组。知乎只有精确的 `zhihu.com` 或真正的 `.zhihu.com` 子域会归入 `zhihu.com`，例如 `evilzhihu.com` 保持独立。CLI 的 `site stats`、`site set-preference` 和 `site reset` 使用该站点键（兼容适配器中的同名函数只是调用同一 Core 操作）；带 `site` 的 reset 只删除该键的统计和抓取尝试，省略时才清空全部站点。修复前由错误键聚合的历史行（例如截断的 IPv6 键）无法可靠还原归属，不自动猜测迁移或全表清理；需要处理时先查看统计，再用既有 reset 定向删除明确的旧键。

`fetch_source` 通过 `source_id` 或 `url` 选择一页，支持 `backends`、`max_chars`、`full_content`、`timeout`、`use_state`。`full_content` 默认 `False`，保留现有 `max_chars` 行为（默认 20000，显式值限制在 1–20000）；设为 `True` 时覆盖 `max_chars`，一次返回全部已取得文本。CLI 对应 `fetch --full-content`。`read_source` 通过 `source_id` 读取缓存，支持 `keyword`、`offset`、`limit`；单次最多 8000 字符，用于定向查证。

`multi_search` 额外支持 `scrape_chars`、`scrape_timeout` 和 `output`。`scrape_chars` 限制本次正文预览，默认 1200；`scrape_timeout` 限制正文阶段时间。旧 `scrape_top` / `scrape_per_source` 请求参数已移除；配置中的同名键会被忽略并给出弃用警告。所有搜索入口都获取最终前 15 条正文。

`count` 解析优先级：tool 入参 `count` > 配置文件 `counts{}` / `*_count` > 配置文件全局 `count` > route 默认值，最后按各 provider 的上限 clamp。响应里的 `diagnostics.effective_counts` 会回显最终每个 provider 使用的数量；`diagnostics.route_meta.route_default_count` 只表示 route 默认值。

JSON 配置支持 `disabled_sources`（默认为 `[]`）用来全局关闭某些搜索源。route 正常解析后会从结果里减去这些源，对 tool 显式传入的 `sources` 同样生效。它只是调度开关：不删除 API key、不改变 provider 能力，被禁用源在 `counts{}` 里的配置保留但不生效。支持源别名（如 `baidu-ai-search`、`github`），只接受搜索源，不接受 scrape backend（如 `jina`）；填入未知名称会报错。若某次请求的全部源都被禁用，会返回明确错误而不是静默返回空结果。响应的 `diagnostics` 会回显 `route_sources`（原始选择）、`disabled_sources`（已关闭）、`active_sources`（实际执行）。

`scrape_url` tool 用于单独抓取一个 URL，支持 `backends`、`scrape_chars`、`scrape_timeout`、`use_state` 等参数；默认正文输出上限同为 1200 字符，可通过 `scrape_chars` 覆盖。

四个通用抓取后端（Jina、Exa、Tavily、Firecrawl）及插件声明的平台抓取器（目前只有 Twitter/X）在共享入口统一输出：

| 字段 | 含义 |
|---|---|
| `url` / `title` | 原始目标 URL 与标题；没有标题时使用 URL |
| `markdown` | 本次取得的正文或其预览；保留原有文本，不调用 AI 重写 |
| `length` | 取得正文的字符数，预览截断后仍保留原长度 |
| `via` | 本次使用的后端；未执行后端时为空 |
| `truncated` | 当前正文预览是否截断 |
| `error` | 仅失败时存在；失败正文为空、长度为 0 |

上游的 `text`、`raw_content`、JSON 等由各适配器解析，共享入口校验并归一化；非法或空正文明确报错。`search_web` 在抓取结果上附加 `source_id`。`fetch_source` 和 `read_source` 保留各自现有的单页、缓存读取协议。

### 可选模型重排（默认关闭）

排序默认是纯两级 RRF（`k=40`），最终取前 15 条，不调用任何模型。配置块 `ranking` 可以把 RRF 之后、正文抓取之前的这一段换成模型重排：RRF 先融合出最多 `candidate_limit` 条候选，模型给每条打 `relevance_score`（[0,1]）。随后模型分和 RRF 分各自在这批被打分的候选里按最高、最低值缩放到 0–1（min-max 归一化），再按 `综合分 = model_weight × 模型归一 + (1 − model_weight) × RRF 归一` 合成一个分数；被打分的候选按综合分降序写回自己原来的 RRF 槽位（同分保持 RRF 顺序，未打分的候选不动），最后再取前 15 条并抓取正文。先归一化再加权，是因为两边的原始数值尺度不同：模型分常挤在 0.8–1.0，RRF 分是很小的倒数和、并随搜索源和改写词变多而变大，不归一化时权重就失去了意义。某一边的分数全部相同时，它对每个候选贡献相同，排序由另一边决定。

| `ranking` 键 | 默认 | 取值 | 说明 |
|---|---|---|---|
| `mode` | `rrf` | `rrf` / `rrf_model` | `rrf` 为纯 RRF；`rrf_model` 启用模型重排。 |
| `base_url` | 空 | http(s) 地址，不带 `?` / `#`，最长 2048 字符；`rrf_model` 时必填 | System One 的 Base URL（例如 `http://127.0.0.1:3425/v1`），请求发往 `{base_url}/systemone`。 |
| `model` | 空 | 最长 200 字符；`rrf_model` 时必填 | System One 的模型名（例如 `group/jev`）。 |
| `candidate_limit` | `50` | 整数 10–200，超出即报错 | 进入重排的融合候选数；不足时全部候选参与。 |
| `batch_size` | `20` | 整数 1–50，超出即报错 | 每批送模型打分的候选数；任一批失败即整段回退。 |
| `rerank_timeout` | `10` | 数值 1–60（秒），超出即报错 | 重排阶段的总时间预算。 |
| `model_weight` | `0.5` | 数值 0–1，超出即报错 | 模型分在综合排序中的份额，其余给 RRF；`1` 只按模型排序，`0` 保持 RRF 顺序。桌面端「06 搜索设置 → 模型重排」用滑块调整。 |

上述区间由 core（`rerank.py` 的 `CANDIDATE_LIMIT_RANGE` / `BATCH_SIZE_RANGE` / `RERANK_TIMEOUT_RANGE` / `MODEL_WEIGHT_RANGE`）硬校验，与桌面端设置页的上下界一致，二者接受的配置相同。`mode="rrf_model"` 却没有 `base_url` 或 `model` 是配置错误，不会静默回退。API 密钥**不是** `ranking` 的键。`mode="rrf_model"` 时对 `ranking` 严格校验：未知键、错误类型、越界值是 `ConfigError`（CLI 退出码 1，Python 适配层报 `invalid_request`），不会静默忽略或回退；`mode="rrf"`（关闭重排）时只校验 `mode`，块内其余字段被忽略，旧版本或手改留下的未知键不会让 CLI 启动失败。桌面端保存时只写入已知 `ranking` 键、丢弃未知字段，重新保存即可自愈；`doctor` 在发出任何搜索请求前解析并校验 `ranking`，坏配置在诊断时就暴露。按评审结论刻意不提供的键：`rrf_k`（RRF 常数固定 40 且计入快照指纹，可调会使全部已冻结评测资产失效）、`top_k`（输出恒为前 15 条）、`keep_per_source`（每源召回只有 10–20 条时恒为死配置）。

**默认关闭且关闭时零模型调用**：不设置 `ranking` 或 `mode="rrf"` 时，不构造重排器、不读密钥、不产生任何模型请求。单次请求可用 CLI `search --rerank`（等价 `ranking={"mode":"rrf_model"}`）与 `--rerank-base-url` / `--rerank-model` 覆盖；端点参数不带 `--rerank` 是用法错误（退出码 2）。CLI 没有密钥参数：命令行会出现在 `ps` 里。Python 适配层 `search_web_tool` / `multi_search_tool` 暴露 `rerank` / `rerank_base_url` / `rerank_model` 参数；Core 请求 `SearchWebRequest.ranking` / `MultiSearchRequest.ranking` 也可直接传入同名字典覆盖。

**回退语义**：模型阶段任何失败——缺 key、超时、限流（429）、鉴权（401/403）、响应非法（缺/多 `source_id`、分数越界或非有限值）——都整体放弃重排且不部分应用：结果保留完整 RRF 顺序，响应标记 `mode_requested`（请求的 mode）、`mode_used="rrf"` 和不含凭据的 `fallback_reason`（`timeout` / `rate_limit` / `auth` / `invalid_response` / `unavailable`），全部 `relevance_score=null`。human / Markdown 输出的排序行（`ranking:` / `**排序：**`）据此显示 `RRF 排序`、`模型重排` 或 `模型暂不可用，已使用 RRF`；`relevance_score` 只在模型实际打分时显示（human 输出 `relevance: 0.xxx`，Markdown 输出 `rel=0.xxx`）。

**数据外发（开启前必读）**：`mode="rrf_model"` 会把**你的搜索问题文本**和每条候选的 `source_id`、`url`、`title`、摘要 `content`、`published_at` 发给你配置的 System One 服务（`POST {base_url}/systemone`）。若 `base_url` 指向本机网关（如 `127.0.0.1`），数据先到网关，再由网关转给它路由到的模型服务。`provider_ranks`、`rrf_score` 等排序元信息不送入模型，避免模型锚定它要改进的顺序。密钥按 `SYSTEMONE_API_KEY` → `~/.multi-search/keys.json` 的 `systemone` 条目的顺序读取：不写入设置、不进入搜索 Key 轮换、桌面端只写不读回；缺 key 时 fail-closed 报 `auth` 回退。请求不经过抓取网页用的 SSRF 防护（目标是你自己配置的端点，常是本机网关），但不跟随重定向，避免把密钥带到别的地址。对一个默认本地、无后台服务的工具，这意味着开启重排是当前唯一会把查询内容主动发往第三方模型服务的路径——关闭时此路径完全不存在。

**System One 协议**：每批一次请求，`state` 携带 `query` 与按 `source_id` 键控的候选（`title` / `url` / `snippet` / 可选 `published_at`），`questions` 为每条候选一个 `type: "score"` 问题，`criteria` 是 0–4 五档评分标准（数组）。问题键不展示给模型，所以每条 `instructions` 都写明「仅评价候选 <id>」。响应 `answers.<id>.score` 是按概率加权的 0–4 分，除以 4 得到 `relevance_score`。该格式已对本机 magpie 网关的 `/v1/systemone` 实测：返回的分数能把相关候选排到前面。

**接线方式**：适配器由 core 构造——`run_search_candidates` 在 `mode="rrf_model"` 且调用方未注入 `reranker=` 时，按合并后（配置文件 + 请求覆盖）的 `base_url` / `model` 经 `build_reranker` 构造 `SystemOneReranker`，因此 CLI `--rerank`、Python 适配层参数以及桌面端写入的配置块（无需 `--rerank`）都会真正触发重排。**只要能读到密钥，开启后每次搜索都会向配置的端点发送请求**；密钥缺失时适配器 fail-closed，不发请求并按 `auth` 回退 RRF；服务不可达、超时、限流等按对应 `fallback_reason`（`unavailable`、`timeout`、`rate_limit` 等）回退。显式注入的 `reranker=` 仍优先，用于测试与将来的离线回放。

**评测不可回放**：`replay_snapshot` 的契约是「no registry, provider, keys or networking」，模型重排天然不在离线回放范围内。v1 的处理见 [评测可复现性限制](docs/query-fusion-evaluation.md#模型重排与离线回放限制)。

## 输出

`search_web` 输出包含：

- `results[]`：RRF 最终前 15 条；`content` 是摘要，保留来源引用、排序和抓取状态，失败时提供 `body_error`。
- `scrapes[]`：按相同 RRF 顺序返回统一抓取结果，正文只在 `markdown` 字段出现，默认每篇最多 1200 字符。
- `provider_status[]` / `errors[]` / `notices[]`：每个 provider/query 的部分失败与提示可见，提示不阻断也不计入错误。`outcome` 汇总为 `success` / `empty` / `partial` / `failed`。
- `diagnostics`：查询角度、原始/候选数量、`provider_failures`、无有效候选的 `query_failures`、实际 route sources、正文成功数和失败信息、状态路径和缓存写入错误。

`multi_search` 保留兼容入口，正文输出统一为一份：

- `output="json"`：正文在 `scrapes[].markdown`；`output="markdown"` / `"both"`：正文仅在顶层 `markdown`，`scrapes[]` 保留来源引用、长度、后端、截断和错误等元数据。
- `scrape_url` 同样遵循此规则：json 模式的正文在 `result.markdown`；markdown/both 模式的正文仅在顶层 `markdown`，`result` 保留元数据。
- 调用方从旧的 `results[].body` 迁移至同一 `source_id` 的 `scrapes[].markdown`；展示模式消费顶层 `markdown`。CLI 和 Skill 已同步采用此约定。

- JSON `summary`：首个 provider 原生 query-level answer/summary；`summaries` 保留全部 `*_answer` 来源及 metadata。`source_briefs` 为每个 provider 提供一条展示 brief，优先使用原生 answer，否则从该来源的 URL 结果 title/snippet/highlights 生成 brief；兼容字段 `source_summaries` 仍会返回，但新代码应使用 `source_briefs`。`results[]` 与 `search_web` 共用摘要、排名及来源引用。
- `display_results[]`：从最终排序后的有效 `results[]` 抽取的展示清单，固定包含 title、source、URL 和 snippet，供 UI / agent 优先展示。新闻、时事和需要核验的查询必须先列出这些可点击来源链接，再给摘要；不能只输出无链接的叙述性总结。
- `Sources (raw hits)`：各源原始命中数。
- `Source Status`：OK / PARTIAL / ERROR。
- `URL Inventory`：去重后的 URL 和共识权重。
- `Errors`：缺 key、依赖问题、timeout、provider exception、抓取失败。
- `Ranked Results`：RRF 排序后的结果；JSON `results` 与此顺序一致，正文获取后不再重排。
- `Scraped Content`：正文内容，统一包在 untrusted block 里。

Provider 参考文档和现行/历史文档分类见 [docs/README.md](docs/README.md)；agent 说明在 [skills/multi-search/SKILL.md](skills/multi-search/SKILL.md)。

## 安全

- 不要提交 `~/.multi-search/keys.json`、`~/.multi-search/oauth.json`、`~/.search-keys.json`、`~/.multi-search/config.sqlite`、`.env`、Cookie 文件或真实 provider key。
- provider error 输出前会尽量 scrub 可能出现的 key 值。
- 第三方抓取正文始终按 untrusted data 处理。
- 出站请求只连接代码里写死的服务商地址（搜索 API、抓取服务、X 接口），靠 HTTPS 证书校验确认对端。外部给定的 URL（`fetch --url`、搜索结果链接）只交给服务商或用于提取 ID，本机不直接连接它们，所以 URL 只做格式检查：协议、主机、无凭据、非 localhost、非公网 IP 字面量。本机不解析域名、不检查解析结果，因此 TUN fake-IP 代理（如 `198.18.0.0/15`）下不需要任何开关。新增在本机直接连接外部 URL 的抓取器，必须重新加入解析结果检查。

## Troubleshooting

### 某个搜索源一直报错怎么办？

先运行 `multi-search doctor` 检查依赖和 Key。缺 Key、quota 用完、网络超时都会在 `Source Status` 和 `Errors` 中显示，不会静默吞掉。

### 想看一次搜索内部到底发生了什么？

在桌面端「06 搜索设置 → 搜索详情记录」打开「记录搜索详情」（默认关闭），之后的搜索（包括 Agent 发起的）都会被记录；点「打开日志页面」，桌面端用受管 CLI 在后台启动日志服务并用系统默认浏览器打开（Linux 走 `xdg-open`），关闭桌面端时服务停止；浏览器打不开时页面仍显示日志地址供手动复制，服务持续到窗口关闭。不用桌面端时，也可以运行 `multi-search logs serve --open`（默认端口 8765，`--port` 可换）。左侧是搜索记录，记录列表按编号直接定位对应 `run_id` 的文件，详情只读取该文件；没有 `cli_exit` 且日志不再更新的记录显示「中断（没有结束记录）」，与仍在运行的搜索区分。点进一次搜索能看到时间线、用了哪条路由、执行了哪些搜索词、调用了哪些搜索器及其耗时和返回结果、结果如何排序（各源排名、RRF 分、重排分），以及每个页面依次试了哪些抓取后端。服务只监听 127.0.0.1、只读日志，只接受本机 Host 头。

开关保存为设置里的 `debug_log`。开启时 `search` 和 `fetch` 每次调用单独写一个文件到 `~/.multi-search/logs/runs/`（目录 0700、文件 0600），只保留最近 200 次且不超过 7 天。环境变量 `MULTI_SEARCH_DEBUG_LOG=1`/`0` 可临时覆盖设置；`--debug-log PATH` 或 `MULTI_SEARCH_DEBUG_LOG=<path>` 改为追加到指定文件，不参与自动清理，可用 `logs serve --path <文件或目录>` 查看。记录里的查询词是调用方（通常是 Agent）交给 CLI 的查询和 `--expand` 改写；用户最初的提问不会传给 CLI，所以记录不到。日志是逐行 JSON，同一次调用共享 `run_id`，主要事件：

| 事件 | 内容 |
| --- | --- |
| `cli_request` | 原始 argv 与解析后的参数 |
| `query_plan` | 传入的 `query` 与 `expand`（Agent 改写后的查询），去重/去空后实际执行的查询及融合权重 |
| `route` | 请求的路由、解析后的路由、路由源、禁用源、实际参与源、每源条数和超时 |
| `provider_attempt` / `provider_result` | 每个查询 × 每个源的耗时（含每次 key 尝试）、状态、错误和返回的标题/URL/摘要 |
| `query_done` / `search_stage_done` / `fusion` / `rerank` | 每个查询和整个搜索阶段的耗时，RRF 融合后的候选与重排结果 |
| `scrape_chain` / `scrape_attempt` / `scrape_key_attempt` | 每个 URL 的抓取策略、站点记忆调整前后的后端顺序、每个后端（及每把 key / 匿名通道）的耗时、成败和正文开头 |
| `fetch_source` / `fetch_failed` / `fetch_stage_done` | 每个 URL 正文的来源（缓存命中、搜索源自带正文或抓取）、耗时、长度和正文预览 |
| `search_response` / `cli_exit` | 最终返回的结果、正文预览、错误和总耗时 |

正文预览默认截取 2000 字符，可用 `MULTI_SEARCH_DEBUG_LOG_BODY_CHARS` 调整。Key 不会写入日志，桌面端脱敏按凭据结构采集秘密（排除账号名、profile、Jina 元数据等非秘密字段，同时覆盖 `EXA_SERVICE_KEY`、`STACKEXCHANGE_KEY` 与 Cookie 头逐项值），CLI 与错误文本按相同规则脱敏（覆盖 `Authorization` Basic/Token、`Cookie`/`Set-Cookie`、`client_secret`、`password`、`signature` 等）；但日志包含查询词和网页内容，分享前请自行检查。

## 开发验证

回归测试统一放在 `tests/`。新增测试也放入该目录；运行单个模块时使用 `python -m unittest tests.test_cli_process -v` 这样的包路径。

`uv run --locked python scripts/run_tests.py` 在测试发现前切换到临时 home、配置、密钥文件和 SQLite，并默认拒绝非 loopback 的 DNS、socket、urllib 代理与 `curl_cffi` 外联；受控 loopback HTTP 和内存 handler 仍可运行。Python 子进程会继承隔离 bootstrap，违规即使被测试捕获也会使 runner 失败。

文档出处检查运行 `uv run --locked python scripts/check_glossary_paths.py`：校验 [术语表](docs/glossary.md)「代码出处」列的每个文件存在，以及 README、文档索引和术语表的本地链接可解析。

干净环境先非 editable 安装 `python -m pip install .`，再运行 `python scripts/smoke_install.py`；该 smoke 会把同一组临时环境显式传给 CLI 子进程，并检查仓库外 console/module 入口、安装元数据、无 MCP 依赖以及 doctor。上述检查不等于真实 provider、远程主机或所有平台/运行时矩阵验收。

GitHub Actions（`.github/workflows/test.yml`）在每次 push / PR 上运行：

- `python`：Linux/Windows/macOS × Python 3.10/3.14，非 editable 安装后跑 smoke、隔离回归、`scripts/` 测试和文档出处检查。
- `locked-regression`：同一矩阵按提交的 `uv.lock` 执行 `uv sync --locked` 后跑回归与文档出处检查，锁文件与依赖漂移会直接失败。
- `desktop-js`：`npm ci` 后跑 DOM/UI 测试和 `npm run typecheck`。
- `desktop-rust`（Windows）、`desktop-linux`（Linux）与 `desktop-macos`（macOS）：按 `rust-toolchain.toml` 安装工具链，`--features test-fixtures,ts`、install boundary 与 `install_release_boundary` 覆盖全部测试目标，其中 `install_platform` 显式登记（本 crate 关闭自动发现），分别验证三平台的安装、更新、回滚和卸载。Windows 侧另由 `scripts/rust_ci_matrix.py` 在一次性 profile 与网络防护下跑 Rust ↔ Python interop 矩阵和 `tauri.check.conf.json` overlay 检查。overlay 与 fixture 测试都不构造真实 bundle，不替代真实安装器、原生窗口动态 ACL 或发布验收。

发布工作流包括手动签名 Windows 安装包工作流 `.github/workflows/release.yml` 和标签（`v*.*.*`，严格要求 `github.ref_type == 'tag'`）触发的跨平台发布工作流 `.github/workflows/desktop-release.yml`；两者统一经由 `scripts/prepare_desktop_release.py`（阶段：`validate` / `prepare-draft` / `inputs` / `bundle` / `package-artifacts` / `publish`）管理版本校验、锁依赖离线预热、签名配置、SHA-256 校验和、`signtool verify /pa` 报告与上传。工作流默认 `contents: read` 且 checkout 使用 `persist-credentials: false`（仅 `prepare` / `publish` 任务具备写权限）；Windows 签名秘密仅注入实际签名步骤（`strip_signing_env()` 隔离非签名子进程），并将 Cargo 编译（`tauri build --no-bundle --no-sign`）与 NSIS 打包签名（`tauri bundle`）拆开；工具定位与发布校验仅接收布尔配置标记并拒绝仅配密码无证书的不完整配置，发布阶段逐项复核 `signature-verification-windows.json` 与草稿状态（禁用 `--clobber`，同摘要跳过以支持安全重跑）。macOS 的受管 bundle 用 `python scripts/build_cli_release.py --target macos` 构建，运行时为锁定的 python-build-standalone arm64 CPython；当前对 Mach-O 做本地 ad-hoc 签名，可本机运行，但**未**做 Developer ID 签名与公证，因此不构成可分发的 Gatekeeper 通过产物。2026-10-22 修复轮次的验证边界与延期项见 [最终独立复验](docs/independent-review-final-2026-10-22.md)。

### 为什么结果里没有 Twitter/X？

Twitter/X 需要 `xkit-py==3.0.1`（随项目自动安装）和含 `auth_token` 与 `ct0` 的有效 Cookie（支持 `{name: value}` 对象或浏览器插件导出的 Cookie 列表）。检查 `TWITTER_COOKIES_PATH`、设置中的 `twitter_cookies_path`（桌面端“Cookie 导入”会写入）或 `~/.multi-search/keys.json` 中的 `twitter` 字段。源码直接运行时先执行 `uv sync --locked` 或 `python -m pip install -e .`。

### 抓取正文太慢怎么办？

搜索会自动获取最终前 15 条正文，旧 `scrape_top: 0` 配置不再关闭抓取，且该键已弃用。正文抓取会受目标网站、Jina / Exa / Tavily / Firecrawl 状态和网络影响；`scrape_timeout` 可限制正文阶段时间，超时会保留 RRF 结果并显式报告正文失败。已有 URL 时直接抓取，避免不必要的搜索。

## License

[MIT](LICENSE)
