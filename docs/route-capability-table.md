# multi-search 路由能力表

这份文档描述当前 route、搜索器能力和公共结果契约：

- 每个 search provider 到底能返回什么？
- 哪些 provider 适合快速模式？
- 搜索器摘要与排序后获取的 URL 正文如何区分？
- 哪些 provider 用于发现链接或社区讨论？
- 哪些 key 能被 SQLite 状态管理轮换，哪些不能？

## 路由发现与设置维护

当前可用路由以 `multi-search routes --format json` 为准。它读取当前设置，不访问网络或密钥库，也不写状态。Agent 按 `description`（何时使用）选路由；无描述时参考 `label` 和 `sources`。不传 `search --route` 时使用输出中的 `default_route`。参数与取值范围通过 `multi-search <command> --help` 查询。

路由组保存在非敏感设置的完整 `routes` 映射中，例如：

```json
{
  "type": "research",
  "routes": {
    "research": {
      "label": "研究",
      "description": "查找技术资料、项目与实现方案时使用",
      "sources": ["hackernews", "github_repos", "stackoverflow"],
      "timeout": 30
    }
  }
}
```

- `routes` 必须是非空对象；显式提供时作为完整映射，被删除的内置路由不会自动恢复。省略时提供内置 5 组及其默认描述。
- 路由 id 为 1–64 个 ASCII 小写字母、数字、`_` 或 `-`，`web` 保留为 `default` 的别名。以 `-` 开头的 id 用 `--route=-focus` 这样的等号形式传入。
- `label` 必须是字符串，trim 后为 1–80 字符。
- `description` 是可选的“何时使用”说明：省略、`null`、空字符串或纯空白均规范化为无描述；字符串 trim 后非空时须为 1–120 字符。其他类型或超过 120 字符是配置错误。自定义路由无描述时保持无描述，不用 label 或内置描述填充。
- `sources` 必须是非空字符串数组，使用搜索源 id；兼容别名（如 `github`、`v2ex`）归一化，重复项保留首次出现的顺序。未知源与未知路由字段均报错。抓取后端不属于搜索源。
- `timeout` 省略或为 `null` 表示继承，否则须为 1–60 的整数。超时优先级为请求 `--timeout` → 路由组 `timeout` → 全局设置 `timeout` → 内置路由行为；自定义 id 继承 `default` 的行为参数。
- 顶层 `type` 指定默认路由，缺省或 `null` 时为 `default`，必须能解析为现有路由；不会从剩余路由中任取一组。

发现输出按设置顺序列出路由，每组包含 `id`、`label`、`description`、`is_default`、`sources`、`disabled_sources` 和 `timeout`。`sources` 扣除全局禁用源；`disabled_sources` 只列该组被全局禁用的源（无则为 `[]`），两个数组均保持组内顺序。这是配置参与范围，不保证凭据、配额或网络可用。`timeout` 保留组自身值，不展开最终生效值。JSON 中无描述为 `null`；human 输出在无描述时显示 label。

设置非法时命令退出码为 1，stdout JSON 包含 `error` / `error_type`，stderr 给出简短说明。桌面路由编辑器保存同一结构及可选描述。`multi-search sources` 的路由归属同样反映当前设置；下方内置组合表只供维护默认值时参考。

## 路由模式定义

| 模式 | 产品目标 | 典型输出 | scrape 阶段 | 适合场景 |
|---|---|---|---|---|
| 快速模式 | 用较少搜索源获取信息 | 排序 URL + 摘要 + 正文预览 | RRF 最终前 15 条统一获取 | 新闻速览、快速查询、当前背景、初步调研 |
| 专家模式 | 给出更可审计的答案 | URL 清单 + 正文预览 + 选读已取得全文 | 同上，结合扩展查询和选读 | 技术决策、方案比较、事实核查、架构 review、争议问题 |
| 发现模式 | 找候选来源，不强制总结 | 排序 URL、摘要、正文预览 | RRF 最终前 15 条统一获取 | 找项目、找资料源、找 repo、找文章 |
| 讨论模式 | 找社区/社交反馈 | 讨论链接、摘要、正文预览 | RRF 最终前 15 条统一获取 | 大家怎么说、用户反馈、社区评价、踩坑经验 |

## 统一结果字段

这部分是所有 search provider 的对外统一契约。不同官方文档会把字段叫作 `content`、`snippet`、`description`、`raw_content`、`markdown`，但进入 multi-search 后必须归一：

| 统一字段 | 含义 | 当前代码字段 | 后续用途 |
|---|---|---|---|
| `summary` | provider 针对整个 query 生成的直接答案/总结 | answer 行的 `answer` | 快速搜索直接回答；作为深搜线索 |
| `title` | 单条搜索结果标题 | `title` | 展示、抓正文标题 |
| `url` | 单条搜索结果链接 | `url` | 后续 scrape 的入口 |
| `content` | 单条搜索结果摘要/snippet/highlight，不是网页全文 | `description` | 快速预览、证据选择；不额外参与相关性评分 |
| `content_kind` | `metadata/content/excerpt/body/answer` 的显式语义 | `content_kind` | capability 驱动的正文/抓取决策 |
| `markdown` | RRF 后获取的正文预览，默认每篇最多 1200 字符 | `scrapes[].markdown`；展示模式为顶层 `markdown` | 阅读证据；完整取得的正文按策略缓存 |
| `source_id` | 一次 `response_id` 内 canonical URL 的稳定引用 | `SearchHit.source_id` | `fetch_source` / `read_source` |
| `provider_ranks` / `rrf_score` | provider 原始名次与跨源 RRF 共识分 | `SearchHit` | 与完成顺序、正文长度解耦的排序 |

`search_web` 与 `multi_search` 共用候选召回、两级 RRF 和正文获取流程。所有有效原始名次参与融合，不在源内或查询内截断 15 条；最终取前 15 条获取正文。成功时在候选上附 `body_available` / `body_truncated` / `body_backend`，失败保留原排名并附 `body_error`。正文只在关联的 `scrapes[].markdown` 中出现；展示模式将正文移至顶层 `markdown`。`content` 始终保留摘要，允许留存的完整正文进入短期 ContentStore。Agent 根据问题和预览选 3–5 篇，逐篇调用 `fetch_source(source_id=..., full_content=True)` 一次读取已取得全文，可并发；少于 3 篇合格来源时读取可用数量并说明。Core 的 15 条排序和抓取流程不变，选读由调用工具的 Agent 完成，不引入服务端 AI 选择器、摘要或智能摘录。

## 通用搜索能力矩阵

| Provider | Docs 原始字段 | `summary` | `content` | `title/url` | API 正文能力 | 当前搜索调用 | 排序后正文 | 建议路由 | 说明 |
|---|---|---:|---:|---:|---:|---|---|---|---|
| baidu | `choices[].message.content`、`references[].title/url/snippet/content` | 是 | 是 | 是 | 需启用全文，当前未启用 | `web_summary` | 统一获取 | 快速、专家、中文 Web | answer 行用于 `summary`；当前请求未启用 `enable_full_content`，引用 `content`/`snippet` 都是摘要，正文由统一抓取阶段取得。 |
| tavily | `answer`、`results[].title/url/content/raw_content` | 是 | 是 | 是 | 是 | `search_depth=basic`、basic answer、`include_raw_content=false` | 统一获取 | 快速、专家 | `content` 是摘要；`raw_content` 是正文能力，公共召回阶段不请求。 |
| exa | `results[].title/url/highlights/text/summary`、Contents API `text/highlights/summary` | 否 | 是 | 是 | 是 | `type=auto`、highlights | 统一获取 | 快速、专家、发现 | highlights 作为摘要；全文通过排序后的抓取流程获取。 |
| brave | `web.results[].title/url/description/extra_snippets` | 否 | 是 | 是 | 否 | 启用 `extra_snippets` | 统一获取 | 发现、专家 | `description` 和 `extra_snippets` 都是摘要/片段，不是正文。 |
| deepseek | `results[].title/url/summary/snippet/date/rerank_score` | 否 | 是 | 是 | 是 | `need_content=false` | 统一获取 | 仅显式选择 | [独立 Search API](https://api-docs.deepseek.com/zh-cn/api/search/)，`summary` 是网页摘要，不是模型回答。 |
| parallel | `results[].title/url/publish_date/excerpts` | 否 | 是 | 是 | 否 | 固定 Search API `mode=fast` | 统一获取 | 默认、发现、专家 | `excerpts` 是压缩摘录，不是完整正文；使用 GA `/v1/search`。 |
| serpapi | `organic_results[].title/link/snippet`、`knowledge_graph.description` | 有时 | 是 | 是 | 否 | 使用配置的 engine | 统一获取 | 快速、新闻、发现 | `link` 归一到 `url`，`snippet` 归一到摘要；Knowledge Graph 可形成 `summary`。 |
| firecrawl | `web[].title/url/description/snippet`、`markdown` with `scrapeOptions` | 否 | 是 | 是 | 是 | Search 不携带 `scrapeOptions` | 统一获取 | 专家、域名搜索 | 搜索只请求候选；全文通过后续抓取获取。 |

## 专用搜索能力矩阵

下表的 candidate / prefetch 描述搜索器原始返回能力；公共流程始终对最终 RRF 前 15 条调用统一正文获取，有可用缓存时复用，不按该分类跳过最终结果。

| Provider | `summary` | `content` | `title/url` | 搜索器正文能力 | 原始返回策略 | 认证方式 | 当前 key 轮换 | 建议路由 | 说明 |
|---|---:|---:|---:|---:|---|---|---|---|---|
| github-repos | 否 | 是 | 是 | 否 | candidate | 可选 api_key | 已配置 token 使用共享 key 池与健康状态（`github`） | 发现、技术 | 无 token 时使用既有 gh 认证；已配置但全部不可用时报错。repo description/metadata 进 `content`，README 正文靠后续 scrape。 |
| github-code | 否 | 是 | 是 | 否 | candidate | api_key（必需） | 与 github-repos 共用 `github` key 池与健康状态 | 不在内置路由；自定义路由或 `sources=["github_code"]` | `GET /search/code`（text-match），按仓库去重，`content` 为「文件路径: 首个片段」。无 token 时跳过，不回退 gh CLI；10 req/min，限流行带 `retry_after`。计数键 `github_code`，上限 100。 |
| twitter | 否 | 是 | 是 | 否 | candidate | cookie | 不接入 SQLite key 轮换 | 讨论 | 搜索只返回 URL、标题、正文摘要和互动数据；入选后由 XKit 专用 scraper 读取 `.full_text` 与最多 20 条已加载评论，并注明评论缺失。 |
| hackernews | 否 | 是 | 是 | 否 | candidate | 无 | 无 key | 讨论、技术 | HN 标题、URL、points/comments 适合发现讨论源。 |
| stackoverflow | 否 | 是 | 是 | 否 | candidate | 无 | 无 key | 技术 | Q&A 发现源，正文靠 scrape 或 StackExchange API 扩展。 |
| sov2ex | 否 | 是 | 是 | 否 | candidate | 无 | 无 key | `all` 或显式 `sources=["sov2ex"]` | SOV2EX 第三方专用索引 API；只返回标题、URL 和高亮摘要，忽略索引正文。默认 10 条，上限 50 条。`v2ex` 仅作兼容别名。 |
| jina | 否 | 否 | 否 | 是 | scraper | 可选 api_key | 仅 active key 池 | 专家模式抓正文阶段 | 不是搜索 provider，只负责 URL -> Markdown/text。 |

## want_content 行为与注意事项

`level`（fast/normal）维度已删除。`want_content` 只保留为搜索器函数的兼容参数；公共搜索不再暴露该配置/路由开关，召回固定不请求内联正文，先融合候选，再统一获取最终前 15 条正文。

- **作用范围**：`want_content` 只保留为历史兼容字段，不再作为正文开关。
- **Tavily / Exa / Firecrawl**：召回时不向这些 provider 请求正文，公共入口在 RRF 后统一获取正文。
- **Baidu**：仍可返回 answer + 引用 snippet，随后与其他候选一样进入 RRF 和正文获取。
- **V2EX / SOV2EX**：匿名 `GET /api/search`，使用 `sort=sumup` 按相关性召回；搜索阶段忽略 `_source.content`，仅返回标题、URL 和清理后的高亮摘要。最终入选 RRF 前 15 条后，再统一抓取原帖 URL 或复用此前 URL 抓取的正文缓存。此源不依赖 Firecrawl 搜索，也不是 V2EX 官方 API；索引收录和更新由第三方服务决定。
- **已有 URL**：直接走 `fetch_source(url=..., full_content=True)` / `scrape_url`；`read_source` 用于定向查证缓存片段。缓存缺失或过期但 `source_id` 有效时，fetch 按原 ID 重新抓取；只有 ID 本身未知或失效时，才显式按已观察到的 URL 重新 fetch 并使用新 `source_id`。保留原错误。

## 最终 Route 设计

> 下表列出 `search_runner.py` 的 `ROUTE_PROFILES` / `ROUTE_META` 内置默认值，
> 当前设置可覆盖这些组合；实际路由以 `multi-search routes` 为准。原设计稿（收窄 `default`、`expert`等）见
> `docs/route-redesign-plan.md` 顶部「实际落地差异」。

| Route | Provider 组合 | 最终正文上限 | 行为目标 |
|---|---|---:|---|
| `default` / `web` | `brave`, `parallel`, `tavily`, `exa`, `serpapi`, `firecrawl`, `baidu` | 15 | 默认事实搜索；广 web 召回。 |
| `fast` | `baidu`, `tavily`, `firecrawl`, `exa` | 15 | 使用较少搜索源，排序后同样获取正文。缺 key 时记录错误，不跨路由降级。 |
| `all` | `default` 的源 + `twitter`, `stackoverflow`, `github_repos`, `hackernews`, `sov2ex` | 15 | 尽可能广的 API 召回。 |
| `social` | `twitter` | 15 | 社交反馈、用户评价、讨论热度。 |
| `dev` | `github_repos`, `stackoverflow`, `hackernews` | 15 | 技术资料、项目、实现方案搜索。默认不要混入纯社交源。 |

当前共注册 14 个搜索源，`all` 包含其中 12 个；`github_code` 和 `deepseek` 不属于任何内置路由，需在设置页加入分组或用 `sources` 显式指定。单 provider 调用不再放进 `ROUTE_PROFILES`，统一走 `sources` 参数，例如 `sources=["brave"]`、`sources=["github"]` 或 `sources=["sov2ex"]`。

上表同时适用于 `search_web` 与 `multi_search`。`count` 仅控制每源召回；`scrape_top` / `scrape_per_source` 等失效键已从请求移除；旧配置中的同名键会被忽略并给出弃用警告。

## 直接总结 vs 抓正文后总结

### Provider 直接总结

可作为定位线索；当前公共流程仍获取最终结果正文。

优点：

- 延迟低，链路短，失败点少。
- 很适合新闻速览、当前背景、快速了解一个问题。
- Baidu、Tavily 可以直接返回答案和引用 URL，供后续核对正文。
- 成本更低，也更少遇到网页反爬、正文抽取失败、超时等问题。

风险：

- Provider 已经替主模型筛选和压缩了一次网页，主模型看到的是二手总结。
- 如果正文获取失败，主模型无法只凭 provider 总结完整核查证据。
- 引用 URL 不一定完全支撑 provider 的总结。
- 出错时更难 debug，因为错误可能发生在 provider 的内部搜索/总结过程中。

### 抓 URL 正文后由主模型总结

当前所有公共搜索 route 都使用此流程；Agent 根据问题选择来源并读取已取得全文，需要更深入核查时可扩展查询或定向查证。

优点：

- 更可审计：主模型能直接看到网页正文。
- 更适合高风险判断、技术方案比较、事实核查和争议问题。
- dedup、跨来源一致性、引用证据会更有意义。
- 最终回答更容易说明“这个结论来自哪些原文”。

风险：

- 更慢、更贵。
- 失败模式更多：网页被拦、正文抽取质量差、scraper 超时、页面噪声大。
- 占用更多上下文。
- 最终质量依赖 scrape 选择和正文抽取质量。

## 建议

摘要和预览用于选择来源，结论结合选读的已取得全文核实。

推荐默认行为：

| 模式 | 默认行为 |
|---|---|
| 普通 / 快速 | `search_web` 返回 RRF 前 15 条与每篇最多 1200 字符预览；Agent 选 3–5 篇，用 `fetch_source(full_content=True)` 逐篇读取已取得全文。 |
| 专家模式 | `search_web` 扩展查询后同样取最终前 15 条正文；按同一选读流程读取关键来源，`read_source` 用于定向查证。 |
| 新闻模式 | 不单独设 route；查询包含时间语义，保留 provider failure diagnostics，并为主要结论读取可点击来源。 |

实践规则：

- 用户问“发生了什么 / 快速总结 / 最新情况 / news”：`search_web(route=fast)`，按预览选读来源。
- 用户问“比较 / 决策 / 验证 / 架构 review / 为什么 / 给证据”：`search_web(route=default, expand=[...])`，选读关键来源并追查原始材料。
- 用户问“给我链接 / 找来源”：`search_web(route=web)`；明确找 repo/Q&A/HN 时走 `dev`。
- 用户问“大家怎么说 / 评价 / 社区反馈 / 踩坑”：走 `social`；V2EX 讨论可显式指定 `sources=["sov2ex"]`。

## 已确定边界

| 问题 | 结论 |
|---|---|
| route 是否表达读取深度？ | 否。route 选源；搜索统一取最终前 15 条正文，Agent 再选 3–5 篇读取已取得全文。 |
| 何时使用批量 scrape？ | 两个公共搜索入口都在 RRF 后自动执行；已有 URL 直接单页抓取。 |
| body 如何进入上下文？ | 默认返回正文开头最多 1200 字符预览；选读时 `fetch_source(full_content=True)` 一次返回全部已取得文本并覆盖 `max_chars`。省略或设为 `False` 时保留默认 20000 字符及显式预览限制。全文受现有抓取限制约束；缓存容量和 retention 继续生效。 |
