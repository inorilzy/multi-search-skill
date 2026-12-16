//! 桌面搜索设置只保存在 config.sqlite 的 settings JSON 中；设置记录不存在时
//! 预览用户级 JSON，并在首次写入时以它为底，之后不再读取旧 JSON/env/dev 文件。
//! 保存前完整校验动态路由，并在 Immediate 事务内保留所有未知字段。

use crate::provider;
use crate::RuntimeEnvironment;
use rusqlite::OptionalExtension;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
};

pub const CONFIG_ENV: &str = crate::config_db::DB_ENV;
/// CLI 的显式 JSON 配置选择器；桌面端只用于提示，绝不把它写进 SQLite。
pub const CLI_CONFIG_ENV: &str = "MULTI_SEARCH_CONFIG";

/// Canonical source name lookup; routes and disabled_sources are stored under
/// the underscore form (`github_repos`, `github_code`, `sov2ex`). Aliases accepted on save
/// are owned by `provider::PROVIDERS` — adding an alias only requires editing
/// that table.
fn source_name(raw: &str) -> Result<&'static str, String> {
    provider::resolve(raw).map(|entry| entry.source)
}

const MAX_PATH_BYTES: usize = 1024;

/// Smallest timeout the desktop accepts.
pub const TIMEOUT_MIN: u32 = 1;
/// Largest timeout the desktop accepts: the longest route default the CLI itself uses (`all`).
/// Keep equal to `max(ROUTE_META[*]["timeout"])`; a Python contract test checks the two agree.
pub const TIMEOUT_MAX: u32 = 90;

/// 通用网页抓取后端的出厂 fallback 链；顺序即默认尝试顺序。
/// 抓取链的可选通道，顺序即出厂顺序（与 core 的 `KNOWN_BACKENDS` 一致）：Jina 与
/// Firecrawl 各拆成 Key 通道和匿名通道，Jina Key 排第一以求速度。
pub const SCRAPE_BACKENDS: &[&str] =
    &["jina_key", "jina_anon", "exa", "tavily", "firecrawl_key", "firecrawl_anon"];
/// 旧版本保存的单一名称及其原执行顺序（Jina 先匿名，Firecrawl 先 Key）。读取时展开成
/// 通道显示，保存时写成通道名；与 core 的 `LEGACY_BACKENDS` 一致。
pub const LEGACY_SCRAPE_BACKENDS: &[(&str, &[&str])] = &[
    ("jina", &["jina_anon", "jina_key"]),
    ("firecrawl", &["firecrawl_key", "firecrawl_anon"]),
];

/// 一个保存值对应的通道（旧名展开），未知名称返回空。
pub fn scrape_channels(name: &str) -> Vec<&'static str> {
    if let Some((_, channels)) = LEGACY_SCRAPE_BACKENDS.iter().find(|(legacy, _)| *legacy == name) {
        return channels.to_vec();
    }
    SCRAPE_BACKENDS.iter().copied().filter(|known| *known == name).collect()
}
/// 单个抓取后端一次调用的时限（秒，设置键 `scrape_backend_timeout`）；与 core 的
/// `SCRAPE_BACKEND_TIMEOUT_DEFAULT` / `SCRAPE_BACKEND_TIMEOUT_MAX` 保持一致。
pub const SCRAPE_BACKEND_TIMEOUT_DEFAULT: u32 = 10;
pub const SCRAPE_BACKEND_TIMEOUT_MIN: u32 = 1;
pub const SCRAPE_BACKEND_TIMEOUT_MAX: u32 = 60;
/// 最终 15 条里同一网站最多几条（设置键 `max_results_per_site`）；与 core 的
/// `MAX_RESULTS_PER_SITE_DEFAULT/MIN/MAX` 一致。15 等于不限。
pub const MAX_RESULTS_PER_SITE_DEFAULT: u32 = 3;
pub const MAX_RESULTS_PER_SITE_MIN: u32 = 1;
pub const MAX_RESULTS_PER_SITE_MAX: u32 = 15;

/// 模型重排的可编辑边界（与 core 的 `ranking` 配置键一致）。
/// mode 只允许 "rrf" / "rrf_model"；开启时必须同时配置 System One 的 base_url 与 model。
pub const RANKING_MODES: &[&str] = &["rrf", "rrf_model"];
pub const RANKING_CANDIDATE_LIMIT_MIN: u32 = 10;
pub const RANKING_CANDIDATE_LIMIT_MAX: u32 = 200;
pub const RANKING_BATCH_SIZE_MIN: u32 = 1;
pub const RANKING_BATCH_SIZE_MAX: u32 = 50;
pub const RANKING_RERANK_TIMEOUT_MIN: u32 = 1;
pub const RANKING_RERANK_TIMEOUT_MAX: u32 = 60;
/// Jev（模型）在混合排序中的权重，其余给 RRF；与 core 的 `MODEL_WEIGHT_RANGE` 一致。
pub const RANKING_MODEL_WEIGHT_MIN: f64 = 0.0;
pub const RANKING_MODEL_WEIGHT_MAX: f64 = 1.0;
pub const RANKING_MODEL_WEIGHT_DEFAULT: f64 = 0.5;
/// 与 core 的 `BASE_URL_MAX` / `MODEL_MAX` 一致（按字符计）。
pub const RANKING_BASE_URL_MAX: usize = 2048;
pub const RANKING_MODEL_MAX: usize = 200;
/// `~/.multi-search/keys.json` 里 System One 密钥的条目名；与 core 的 `SYSTEMONE_KEY_NAME` 一致。
pub const SYSTEMONE_KEY_NAME: &str = "systemone";
/// 覆盖 keys 文件的环境变量；与 core 的 `SYSTEMONE_KEY_ENV` 一致。
pub const SYSTEMONE_KEY_ENV: &str = "SYSTEMONE_API_KEY";
const SYSTEMONE_KEY_MAX: usize = 4096;

/// core 的出厂 `ranking` 块；配置缺失或整体非法时作为回退值展示。
fn default_ranking() -> RankingState {
    RankingState {
        mode: "rrf".into(),
        base_url: String::new(),
        model: String::new(),
        candidate_limit: 50,
        batch_size: 20,
        rerank_timeout: 10,
        model_weight: RANKING_MODEL_WEIGHT_DEFAULT,
    }
}

fn model_weight_valid(value: f64) -> bool {
    value.is_finite() && (RANKING_MODEL_WEIGHT_MIN..=RANKING_MODEL_WEIGHT_MAX).contains(&value)
}

/// 与 core `_valid_base_url` 同义：http(s)、有主机、无 query 与 fragment、前后无空白。
fn base_url_valid(value: &str) -> bool {
    if value.is_empty() {
        return true;
    }
    if value.chars().count() > RANKING_BASE_URL_MAX || value != value.trim() {
        return false;
    }
    let rest = if let Some(rest) = value.strip_prefix("https://") {
        rest
    } else if let Some(rest) = value.strip_prefix("http://") {
        rest
    } else {
        return false;
    };
    if rest.contains('?') || rest.contains('#') || rest.chars().any(char::is_whitespace) {
        return false;
    }
    let authority = rest.split('/').next().unwrap_or("");
    let host = authority.rsplit('@').next().unwrap_or("");
    let host = if host.starts_with('[') {
        host.split(']').next().map(|h| h.trim_start_matches('[')).unwrap_or("")
    } else {
        host.split(':').next().unwrap_or("")
    };
    !host.is_empty()
}

fn model_valid(value: &str) -> bool {
    value.chars().count() <= RANKING_MODEL_MAX && value == value.trim()
}

/// 宽容读取已保存的 `ranking`：块缺失或为 null 时回落默认且不报错；
/// 块存在但任一已知键非法时回落默认并标记 invalid，供 UI 提示而不是假装有效。
/// 未知的同级键读取时忽略，保存时丢弃。
fn ranking_state(object: &Map<String, Value>) -> (RankingState, bool) {
    let value = match object.get("ranking") {
        None | Some(Value::Null) => return (default_ranking(), false),
        Some(value) => value,
    };
    let Some(map) = value.as_object() else {
        return (default_ranking(), true);
    };
    let defaults = default_ranking();
    // 缺省键按 core 的默认值理解（core 也是这样合并的）；存在但类型不对才算非法。
    fn text<'a>(map: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
        match map.get(key) {
            None => Some(None),
            Some(Value::String(s)) => Some(Some(s.as_str())),
            Some(_) => None,
        }
    }
    fn number(map: &Map<String, Value>, key: &str) -> Option<Option<u64>> {
        match map.get(key) {
            None => Some(None),
            Some(value) => value.as_u64().map(Some),
        }
    }
    fn fraction(map: &Map<String, Value>, key: &str) -> Option<Option<f64>> {
        match map.get(key) {
            None => Some(None),
            // A JSON bool is not a number here, matching core's rejection of True/False.
            Some(Value::Number(n)) => n.as_f64().map(Some),
            Some(_) => None,
        }
    }
    let Some(model_weight) = fraction(map, "model_weight") else {
        return (defaults, true);
    };
    let (Some(mode), Some(base_url), Some(model), Some(candidate_limit), Some(batch_size), Some(rerank_timeout)) = (
        text(map, "mode"),
        text(map, "base_url"),
        text(map, "model"),
        number(map, "candidate_limit"),
        number(map, "batch_size"),
        number(map, "rerank_timeout"),
    ) else {
        return (defaults, true);
    };
    let state = RankingState {
        mode: mode.unwrap_or(&defaults.mode).to_string(),
        base_url: base_url.unwrap_or_default().to_string(),
        model: model.unwrap_or_default().to_string(),
        candidate_limit: candidate_limit.unwrap_or(defaults.candidate_limit as u64).min(u32::MAX as u64) as u32,
        batch_size: batch_size.unwrap_or(defaults.batch_size as u64).min(u32::MAX as u64) as u32,
        rerank_timeout: rerank_timeout.unwrap_or(defaults.rerank_timeout as u64).min(u32::MAX as u64) as u32,
        model_weight: model_weight.unwrap_or(defaults.model_weight),
    };
    let enabled = state.mode == "rrf_model";
    let valid = RANKING_MODES.contains(&state.mode.as_str())
        && base_url_valid(&state.base_url)
        && model_valid(&state.model)
        && (!enabled || (!state.base_url.is_empty() && !state.model.is_empty()))
        && (RANKING_CANDIDATE_LIMIT_MIN..=RANKING_CANDIDATE_LIMIT_MAX).contains(&state.candidate_limit)
        && (RANKING_BATCH_SIZE_MIN..=RANKING_BATCH_SIZE_MAX).contains(&state.batch_size)
        && (RANKING_RERANK_TIMEOUT_MIN..=RANKING_RERANK_TIMEOUT_MAX).contains(&state.rerank_timeout)
        && model_weight_valid(state.model_weight);
    if valid {
        (state, false)
    } else {
        (defaults, true)
    }
}

pub fn scrape_backend_label(name: &str) -> &'static str {
    match name {
        "jina_key" => "Jina Reader（Key）",
        "jina_anon" => "Jina Reader（匿名）",
        "exa" => "Exa",
        "tavily" => "Tavily",
        "firecrawl_key" => "Firecrawl（Key）",
        "firecrawl_anon" => "Firecrawl（匿名）",
        _ => "",
    }
}

fn default_scrape_backends() -> Vec<String> {
    SCRAPE_BACKENDS.iter().map(|name| (*name).into()).collect()
}

fn scrape_backend_options() -> Vec<ScrapeBackendOption> {
    SCRAPE_BACKENDS
        .iter()
        .map(|name| ScrapeBackendOption {
            name: (*name).into(),
            label: scrape_backend_label(name).into(),
        })
        .collect()
}

/// 宽容读取已保存的链：忽略未知/重复项；全部无效或缺失时回落出厂默认。
/// 第二个返回值标记“已保存值非法”，供 UI 显示警示，而不是假装是有效设置。
fn scrape_chain(object: &Map<String, Value>) -> (Vec<String>, bool) {
    let value = match object.get("scrape_backends") {
        None | Some(Value::Null) => return (default_scrape_backends(), false),
        Some(value) => value,
    };
    let Value::Array(items) = value else {
        return (default_scrape_backends(), true);
    };
    let mut chain = Vec::new();
    let mut invalid = false;
    for item in items {
        let Some(raw) = item.as_str() else {
            invalid = true;
            continue;
        };
        let channels = scrape_channels(raw.trim());
        if channels.is_empty() {
            invalid = true;
            continue;
        }
        for name in channels {
            if !chain.iter().any(|saved| saved == name) {
                chain.push(name.to_string());
            }
        }
    }
    if items.is_empty() {
        invalid = true;
    }
    if chain.is_empty() {
        (default_scrape_backends(), invalid)
    } else {
        (chain, invalid)
    }
}

#[derive(Clone, Debug, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct ScrapeBackendOption {
    pub name: String,
    pub label: String,
}

/// 保存时提交的 `ranking` 块；字段名与 core 的配置键严格一致。
/// 密钥不在这里：它单独写进 `~/.multi-search/keys.json`（见 `save_systemone_key`）。
#[derive(Clone, Debug, Deserialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RankingInput {
    /// 只允许 "rrf" / "rrf_model"。
    pub mode: String,
    /// System One 的 Base URL，例如 `http://127.0.0.1:3425/v1`；请求发往 `{base_url}/systemone`。
    pub base_url: String,
    pub model: String,
    pub candidate_limit: u32,
    pub batch_size: u32,
    pub rerank_timeout: u32,
    /// Jev 分数在混合排序中的权重（0–1），RRF 占 `1 - model_weight`；两边先各自归一化。
    pub model_weight: f64,
}

/// `SettingsView` 回传的当前生效 `ranking`；非法存储值被回退成出厂默认并伴随
/// `ranking_invalid` 标志。
#[derive(Clone, Debug, PartialEq, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RankingState {
    pub mode: String,
    pub base_url: String,
    pub model: String,
    pub candidate_limit: u32,
    pub batch_size: u32,
    pub rerank_timeout: u32,
    pub model_weight: f64,
}

/// System One 密钥的来源（只报来源，绝不回传值）。
#[derive(Clone, Debug, PartialEq, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RerankKeyStatus {
    /// env | keys_file | none | unreadable, or a new value added later; UI must fall back to a raw string.
    pub source: String,
    /// 密钥文件路径（非密钥），供 UI 说明保存位置。
    pub keys_file: Option<String>,
    pub env_var: String,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[serde(deny_unknown_fields)]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct RouteConfig {
    pub label: String,
    #[serde(default)]
    pub description: Option<String>,
    pub sources: Vec<String>,
    #[serde(default)]
    pub timeout: Option<u32>,
}

pub type RouteMap = BTreeMap<String, RouteConfig>;

fn route(label: &str, description: &str, sources: &[&str]) -> RouteConfig {
    RouteConfig {
        label: label.into(),
        description: Some(description.into()),
        sources: sources.iter().map(|source| (*source).into()).collect(),
        timeout: None,
    }
}

pub fn builtin_routes() -> RouteMap {
    BTreeMap::from([
        (
            "default".into(),
            route(
                "默认（网页综合）",
                "默认使用；普通网页综合搜索。",
                &[
                    "brave",
                    "parallel",
                    "tavily",
                    "exa",
                    "serpapi",
                    "firecrawl",
                    "baidu",
                ],
            ),
        ),
        (
            "fast".into(),
            route("快速", "需要快速出结果时使用；源较少、延迟较低。", &["baidu", "tavily", "firecrawl", "exa"]),
        ),
        (
            "all".into(),
            route(
                "全部",
                "需要尽可能全面召回时使用；查询全部源，耗时最长。",
                &[
                    "brave",
                    "parallel",
                    "tavily",
                    "exa",
                    "serpapi",
                    "baidu",
                    "firecrawl",
                    "twitter",
                    "stackoverflow",
                    "github_repos",
                    "hackernews",
                    "sov2ex",
                ],
            ),
        ),
        ("social".into(), route("社交（Twitter）", "查 Twitter / X 上的讨论和反馈时使用。", &["twitter"])),
        (
            "dev".into(),
            route(
                "开发者（Stack Overflow / GitHub / Hacker News）",
                "搜索开发项目、代码、技术问答和开发者讨论时使用（GitHub / Stack Overflow / Hacker News）。",
                &["stackoverflow", "github_repos", "hackernews"],
            ),
        ),
    ])
}

/// Sparse settings patch. Omitted or null fields preserve the stored value (including absence).
/// An empty Cookie path clears it. A ranking edit replaces the block with its known keys.
/// Source toggles use expected_disabled_sources to reject concurrent list changes.
#[derive(Clone, Debug, Deserialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct SettingsInput {
    pub route: Option<String>,
    pub timeout: Option<u32>,
    pub disabled_sources: Option<Vec<String>>,
    pub expected_disabled_sources: Option<Vec<String>>,
    pub routes: Option<RouteMap>,
    pub twitter_cookies_path: Option<String>,
    pub scrape_backends: Option<Vec<String>>,
    pub ranking: Option<RankingInput>,
    pub max_results_per_site: Option<u32>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct Validated {
    pub route: Option<String>,
    pub timeout: Option<u32>,
    pub disabled_sources: Option<Vec<String>>,
    pub routes: Option<RouteMap>,
    pub twitter_cookies_path: Option<String>,
    pub scrape_backends: Option<Vec<String>>,
    pub ranking: Option<RankingState>,
    pub max_results_per_site: Option<u32>,
}

#[derive(Clone, Debug, Serialize)]
#[cfg_attr(feature = "ts", derive(ts_rs::TS))]
#[cfg_attr(feature = "ts", ts(export_to = "types.d.ts"))]
pub struct SettingsView {
    pub config_path: Option<String>,
    pub path_source: String,
    pub file_present: bool,
    pub read_source: String,
    pub route: String,
    pub timeout: u32,
    pub timeout_configured: bool,
    /// Editable bounds; a stored value outside them is still shown and preserved unchanged.
    pub timeout_min: u32,
    pub timeout_max: u32,
    /// True when the stored timeout is outside `timeout_min..=timeout_max`. Only an edited value
    /// must be in range.
    pub timeout_out_of_range: bool,
    // Internal watchdog fallback for older CLIs that do not report stage budgets.
    #[serde(skip)]
    #[cfg_attr(feature = "ts", ts(skip))]
    pub(crate) scrape_timeout: u64,
    pub effective_timeout: u32,
    pub effective_timeouts: BTreeMap<String, u32>,
    pub routes: RouteMap,
    pub builtin_routes: RouteMap,
    pub disabled_sources: Vec<String>,
    /// Entries in `disabled_sources` the desktop does not recognise. Never dropped on save.
    pub unknown_disabled_sources: Vec<String>,
    pub twitter_cookies_path: Option<String>,
    /// 当前生效的抓取 fallback 链（settings 缺失/非法时回退出厂默认）。
    pub scrape_backends: Vec<String>,
    /// 已保存的 `scrape_backends` 非法（空数组、非数组、含非字符串或未知后端）；
    /// 此时 `scrape_backends` 是回退值，CLI 会报配置错误，UI 必须提示。
    pub scrape_backends_invalid: bool,
    pub builtin_scrape_backends: Vec<String>,
    pub scrape_backend_options: Vec<ScrapeBackendOption>,
    /// 单个抓取后端一次调用最多等待的秒数；缺失时为出厂值 10。
    pub scrape_backend_timeout: u32,
    /// 已保存的值不是 1–60 的整数；此时 `scrape_backend_timeout` 是出厂值，CLI 会报配置错误。
    pub scrape_backend_timeout_invalid: bool,
    pub scrape_backend_timeout_min: u32,
    pub scrape_backend_timeout_max: u32,
    /// 最终结果里同一网站最多几条（1–15，15 = 不限）；缺失时为出厂值 3。
    pub max_results_per_site: u32,
    /// 已保存的值不是 1–15 的整数；此时显示出厂值，CLI 会报配置错误。
    pub max_results_per_site_invalid: bool,
    pub max_results_per_site_min: u32,
    pub max_results_per_site_max: u32,
    pub active_sources: Vec<String>,
    /// 当前生效的 `ranking` 块（缺失/非法时回退出厂默认）。
    pub ranking: RankingState,
    /// 已保存的 `ranking` 块非法（非对象、未知 mode、Base URL/模型名非法、开启却未配置端点、数值越界）；
    /// 此时 `ranking` 是回退值，UI 必须提示而不是假装有效。
    pub ranking_invalid: bool,
    /// `ranking` 数值键的可编辑上下界；越界的已存值仍以原样展示并保留。
    pub ranking_candidate_limit_min: u32,
    pub ranking_candidate_limit_max: u32,
    pub ranking_batch_size_min: u32,
    pub ranking_batch_size_max: u32,
    pub ranking_rerank_timeout_min: u32,
    pub ranking_rerank_timeout_max: u32,
    /// System One 密钥的来源；值本身永不进入 SettingsView。
    pub rerank_key: RerankKeyStatus,
    /// 「记录搜索详情」开关（设置键 `debug_log`，缺失或非布尔视为关闭）。开启后 CLI 把每次
    /// search/fetch 的详细过程写到 `~/.multi-search/logs/runs/`，供日志页面查看。
    pub debug_log: bool,
    /// ok | config_unreadable | no_active_source, or a new value added later; UI must fall back to a raw string.
    pub status: String,
    pub message: String,
}

pub fn config_path(environment: &RuntimeEnvironment) -> Option<PathBuf> {
    crate::config_db::path(&environment.variables)
}

/// 用户级 JSON 配置的位置，与 CLI 的 `USER_CONFIG_PATH` 一致；只在首次写入前导入。
pub fn user_config_path(environment: &RuntimeEnvironment) -> Option<PathBuf> {
    crate::config_db::home_directory(&environment.variables)
        .map(|home| home.join(".multi-search/multi-search-config.json"))
}

// CLI_CONFIG_ENV points to a separate CLI-only file, never a desktop import target.
fn read_source(environment: &RuntimeEnvironment, base: &'static str) -> &'static str {
    if environment.variables.get(CLI_CONFIG_ENV).is_some_and(|value| !value.is_empty()) {
        "cli_env"
    } else {
        base
    }
}

fn route_id_valid(id: &str) -> bool {
    (1..=64).contains(&id.len())
        && id != "web"
        && id.bytes().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'_' || byte == b'-'
        })
}

fn canonical_route_id(raw: &str) -> String {
    if raw == "web" { "default" } else { raw }.to_string()
}

/// Mirrors the per-route `timeout` defaults in `ROUTE_META` (search_runner.py). The CLI uses
/// these when the config has no `timeout`; the desktop reports them so it never invents a value.
pub fn route_default_timeout(route: &str) -> u32 {
    match route {
        "fast" => 45,
        "all" => 90,
        _ => 60,
    }
}

fn normalize_routes(routes: &RouteMap) -> Result<RouteMap, String> {
    if routes.is_empty() {
        return Err("至少需要一个搜索路由分组".into());
    }
    let mut normalized = RouteMap::new();
    for (id, route) in routes {
        if !route_id_valid(id) {
            return Err(
                "路由标识必须是 1 到 64 个 ASCII 小写字母、数字、下划线或连字符，且不能使用 web"
                    .into(),
            );
        }
        let label = route.label.trim();
        if !(1..=80).contains(&label.chars().count()) {
            return Err("路由名称必须是 1 到 80 个字符".into());
        }
        let description = route
            .description
            .as_deref()
            .map(str::trim)
            .filter(|text| !text.is_empty());
        if description.is_some_and(|text| text.chars().count() > 120) {
            return Err("路由的何时使用描述不能超过 120 个字符".into());
        }
        if route.sources.is_empty() {
            return Err("每个路由至少需要一个搜索源".into());
        }
        let mut sources = Vec::new();
        for raw in &route.sources {
            let source = source_name(raw)?.to_string();
            if !sources.contains(&source) {
                sources.push(source);
            }
        }
        if route
            .timeout
            .is_some_and(|timeout| !(TIMEOUT_MIN..=TIMEOUT_MAX).contains(&timeout))
        {
            return Err(format!("路由超时时间必须在 {TIMEOUT_MIN} 到 {TIMEOUT_MAX} 秒之间"));
        }
        normalized.insert(
            id.clone(),
            RouteConfig {
                label: label.into(),
                description: description.map(str::to_string),
                sources,
                timeout: route.timeout,
            },
        );
    }
    Ok(normalized)
}

fn routes_from_object(object: &Map<String, Value>) -> Result<RouteMap, String> {
    let Some(value) = object.get("routes") else {
        return Ok(builtin_routes());
    };
    let routes: RouteMap = serde_json::from_value(value.clone())
        .map_err(|_| "routes 必须是完整且有效的路由对象".to_string())?;
    normalize_routes(&routes)
}

fn selected_route(object: &Map<String, Value>, routes: &RouteMap) -> Result<String, String> {
    let route = match object.get("type") {
        None | Some(Value::Null) => "default".to_string(),
        Some(Value::String(route)) => canonical_route_id(route),
        Some(_) => return Err("type 必须是有效的路由标识".into()),
    };
    if !routes.contains_key(&route) {
        return Err("type 引用的路由不存在".into());
    }
    Ok(route)
}

fn config_routes(object: &Map<String, Value>) -> Result<(RouteMap, String), String> {
    let routes = routes_from_object(object)?;
    let route = selected_route(object, &routes)?;
    Ok((routes, route))
}

pub fn validate(input: &SettingsInput) -> Result<Validated, String> {
    let route = input.route.as_deref().map(canonical_route_id);
    if route.as_ref().is_some_and(|id| !route_id_valid(id)) {
        return Err("不支持的搜索路由".into());
    }
    if input
        .timeout
        .is_some_and(|timeout| !(TIMEOUT_MIN..=TIMEOUT_MAX).contains(&timeout))
    {
        return Err(format!("超时时间必须在 {TIMEOUT_MIN} 到 {TIMEOUT_MAX} 秒之间"));
    }
    let routes = input.routes.as_ref().map(normalize_routes).transpose()?;
    if routes
        .as_ref()
        .zip(route.as_ref())
        .is_some_and(|(routes, id)| !routes.contains_key(id))
    {
        return Err("当前路由不能被删除，请先切换到其他路由".into());
    }
    let disabled = input.disabled_sources.as_ref().map(|names| {
        let mut values = names.iter().map(|raw| source_name(raw).map(str::to_string))
            .collect::<Result<Vec<_>, _>>()?;
        values.sort();
        values.dedup();
        Ok::<_, String>(values)
    }).transpose()?;
    let twitter = match input.twitter_cookies_path.as_deref().map(str::trim) {
        None => None,
        Some(path) => {
            if path.len() > MAX_PATH_BYTES || path.contains('\0') || inline_cookie(path) {
                return Err("Twitter cookie 文件路径无效".into());
            }
            Some(path.to_string())
        }
    };
    let scrape_backends = match &input.scrape_backends {
        None => None,
        Some(items) => {
            let mut chain: Vec<String> = Vec::new();
            for raw in items {
                let name = raw.trim();
                let channels = scrape_channels(name);
                if channels.is_empty() {
                    return Err(format!("不支持的抓取后端：{name}"));
                }
                for channel in channels {
                    if !chain.iter().any(|saved| saved == channel) {
                        chain.push(channel.to_string());
                    }
                }
            }
            if chain.is_empty() {
                return Err("抓取顺序至少要保留一个后端".into());
            }
            Some(chain)
        }
    };
    let ranking = input.ranking.as_ref().map(validate_ranking).transpose()?;
    if let Some(cap) = input.max_results_per_site {
        if !(MAX_RESULTS_PER_SITE_MIN..=MAX_RESULTS_PER_SITE_MAX).contains(&cap) {
            return Err(format!(
                "同一网站最多条数需为 {MAX_RESULTS_PER_SITE_MIN} 到 {MAX_RESULTS_PER_SITE_MAX} 之间的整数"
            ));
        }
    }
    Ok(Validated {
        route,
        timeout: input.timeout,
        disabled_sources: disabled,
        routes,
        twitter_cookies_path: twitter,
        scrape_backends,
        ranking,
        max_results_per_site: input.max_results_per_site,
    })
}

/// 校验提交的 `ranking` 块：mode 白名单、Base URL 与模型名、三个数值各自的上下界。
/// 开启重排时 Base URL 与模型名都必填。错误文案与 `timeout` 一样用中文说明合法范围。
fn validate_ranking(input: &RankingInput) -> Result<RankingState, String> {
    let mode = input.mode.trim();
    if !RANKING_MODES.contains(&mode) {
        return Err("重排模式必须是 rrf 或 rrf_model".into());
    }
    let base_url = input.base_url.trim().trim_end_matches('/');
    if !base_url_valid(base_url) || url_has_credentials(base_url) {
        return Err("Base URL 必须是 http(s) 地址，例如 http://127.0.0.1:3425/v1，且不能带 ? 或 #".into());
    }
    let model = input.model.trim();
    if !model_valid(model) {
        return Err(format!("模型名不能超过 {RANKING_MODEL_MAX} 个字符"));
    }
    if mode == "rrf_model" && (base_url.is_empty() || model.is_empty()) {
        return Err("开启模型重排需要填写 Base URL 与模型名".into());
    }
    if !(RANKING_CANDIDATE_LIMIT_MIN..=RANKING_CANDIDATE_LIMIT_MAX)
        .contains(&input.candidate_limit)
    {
        return Err(format!(
            "候选数必须在 {RANKING_CANDIDATE_LIMIT_MIN} 到 {RANKING_CANDIDATE_LIMIT_MAX} 之间"
        ));
    }
    if !(RANKING_BATCH_SIZE_MIN..=RANKING_BATCH_SIZE_MAX).contains(&input.batch_size) {
        return Err(format!(
            "重排批量必须在 {RANKING_BATCH_SIZE_MIN} 到 {RANKING_BATCH_SIZE_MAX} 之间"
        ));
    }
    if !(RANKING_RERANK_TIMEOUT_MIN..=RANKING_RERANK_TIMEOUT_MAX).contains(&input.rerank_timeout)
    {
        return Err(format!(
            "重排超时必须在 {RANKING_RERANK_TIMEOUT_MIN} 到 {RANKING_RERANK_TIMEOUT_MAX} 秒之间"
        ));
    }
    if !model_weight_valid(input.model_weight) {
        return Err("Jev 权重必须在 0 到 1 之间".into());
    }
    Ok(RankingState {
        mode: mode.to_string(),
        base_url: base_url.to_string(),
        model: model.to_string(),
        candidate_limit: input.candidate_limit,
        batch_size: input.batch_size,
        rerank_timeout: input.rerank_timeout,
        model_weight: input.model_weight,
    })
}

/// `~/.multi-search/keys.json` 的位置；与 CLI 和凭据编辑器读写的是同一个文件。
pub fn keys_file_path(environment: &RuntimeEnvironment) -> Option<PathBuf> {
    crate::keys_file::path(&environment.variables)
}

/// 只报来源、不回传值：环境变量优先于 keys 文件，和 core 的读取顺序一致。
pub fn rerank_key_status(environment: &RuntimeEnvironment) -> RerankKeyStatus {
    let path = keys_file_path(environment);
    let env_set = environment
        .variables
        .get(SYSTEMONE_KEY_ENV)
        .is_some_and(|v| !v.trim().is_empty());
    let source = if env_set {
        "env"
    } else if path.is_none() {
        "none"
    } else {
        match crate::keys_file::prepare(&environment.variables).and_then(|p| crate::keys_file::read(&p)) {
            Ok(map) if map.get(SYSTEMONE_KEY_NAME).and_then(Value::as_str).is_some_and(|v| !v.trim().is_empty()) => "keys_file",
            Ok(_) => "none",
            Err(_) => "unreadable",
        }
    };
    RerankKeyStatus {
        source: source.into(),
        keys_file: path.map(|p| p.to_string_lossy().into_owned()),
        env_var: SYSTEMONE_KEY_ENV.into(),
    }
}

/// 写入（或在 `key` 为空时删除）`~/.multi-search/keys.json` 的 `systemone` 条目。
/// 其它条目原样保留；文件以 0600 原子替换（Unix），绝不经过设置数据库。
pub fn save_systemone_key(environment: &RuntimeEnvironment, key: &str) -> Result<SettingsView, String> {
    let key = key.trim();
    if key.chars().count() > SYSTEMONE_KEY_MAX || key.chars().any(char::is_control) {
        return Err("API 密钥格式无效".into());
    }
    if key.is_empty() {
        // 清空一个不存在的条目不创建文件。
        let path = crate::keys_file::prepare(&environment.variables)?;
        if !crate::keys_file::read(&path)?.contains_key(SYSTEMONE_KEY_NAME) {
            return Ok(view(environment));
        }
    }
    let value = (!key.is_empty()).then(|| Value::String(key.into()));
    crate::keys_file::update(&environment.variables, SYSTEMONE_KEY_NAME, |_| Ok((value, ())))?;
    Ok(view(environment))
}

// A record, even {}, is authoritative. A credentials-only DB is not a settings record.
// The same selection happens for previews and inside every IMMEDIATE write transaction.
type Base = (Map<String, Value>, &'static str);

fn effective_base(
    connection: Option<&rusqlite::Connection>,
    environment: &RuntimeEnvironment,
) -> Result<Base, String> {
    if let Some(connection) = connection {
        let text: Option<String> = connection
            .query_row("SELECT data FROM settings WHERE id=1", [], |row| row.get(0))
            .optional()
            .map_err(|_| "无法读取配置数据库设置".to_string())?;
        if let Some(text) = text {
            let Ok(Value::Object(map)) = serde_json::from_str(&text) else {
                return Err("现有设置不是有效 JSON 对象，未保存".into());
            };
            return Ok((map, "sqlite"));
        }
    }
    let Some(path) = user_config_path(environment) else {
        return Ok((Map::new(), "defaults"));
    };
    let text = match std::fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound =>
            return Ok((Map::new(), "defaults")),
        Err(_) => return Err("无法读取用户配置 multi-search-config.json，未保存".into()),
    };
    let Ok(Value::Object(map)) = serde_json::from_str(text.trim_start_matches('\u{feff}')) else {
        return Err("用户配置 multi-search-config.json 不是有效 JSON 对象，未保存".into());
    };
    // Do not copy a keys file, inline cookies or a nested credential into plaintext settings.
    // Keep unknown non-secret settings intact rather than silently discarding future CLI options.
    if map.iter().any(|(key, value)| {
        key.eq_ignore_ascii_case(SYSTEMONE_KEY_NAME) || key.eq_ignore_ascii_case("exa_admin")
            || provider::entries().iter().any(|p| {
                p.provider.is_some_and(|name| key.eq_ignore_ascii_case(name))
                    || key.eq_ignore_ascii_case(p.source)
            })
            // Route IDs are free-form (e.g. "key"); their schema rejects arbitrary fields.
            || (key != "routes" && credential_field(key, value))
    }) {
        return Err("用户配置 multi-search-config.json 含凭据字段，请移到密钥或 Cookie 文件后重试".into());
    }
    Ok((map, "user"))
}

fn inline_cookie(text: &str) -> bool {
    text.trim_start().starts_with(['{', '[']) || text.contains("auth_token=") || text.contains("ct0=")
}

fn url_has_credentials(text: &str) -> bool {
    text.split_once("://").is_some_and(|(_, rest)| {
        rest.split('/').next().is_some_and(|host| host.contains('@')) || rest.contains(['?', '#'])
    })
}

fn credential_field(name: &str, value: &Value) -> bool {
    let key = name.to_ascii_lowercase().replace('-', "_");
    let suffix = key.rsplit('_').next().unwrap_or_default();
    if matches!(suffix, "key" | "keys" | "token" | "secret" | "password" | "cookie" | "cookies"
        | "ct0" | "authorization" | "credentials" | "credential" | "pat")
        || ["apikey", "apikeys", "authtoken", "accesstoken"].iter().any(|s| key.ends_with(s))
    {
        return true;
    }
    match value {
        Value::Object(map) => map.iter().any(|(k, v)| credential_field(k, v)),
        Value::Array(items) => items.iter().any(|v| credential_field("", v)),
        Value::String(text) if key == "base_url" => url_has_credentials(text),
        Value::String(text) if key == "twitter_cookies_path" => inline_cookie(text),
        _ => false,
    }
}

fn validate_base(object: &Map<String, Value>) -> Result<(RouteMap, String), String> {
    if object.get("disabled_sources").is_some_and(|v| !v.is_null() && !v.is_array())
        || object.get("twitter_cookies_path").is_some_and(|v| !v.is_null() && !v.is_string())
    {
        return Err("搜索源禁用列表或 Cookie 文件路径无效，未保存".into());
    }
    config_routes(object)
}

fn preview(environment: &RuntimeEnvironment) -> Result<Base, String> {
    let connection = match config_path(environment) {
        Some(path) if path.try_exists().map_err(|_| "无法读取配置数据库")? =>
            Some(crate::config_db::open(&path)?),
        _ => None,
    };
    effective_base(connection.as_ref(), environment)
}

pub(crate) fn cookie_settings(environment: &RuntimeEnvironment) -> Result<Map<String, Value>, String> {
    let (object, _) = preview(environment)?;
    validate_base(&object)?;
    Ok(object)
}

pub(crate) fn read_write_base(
    connection: &rusqlite::Connection,
    environment: &RuntimeEnvironment,
) -> Result<Map<String, Value>, String> {
    let (object, _) = effective_base(Some(connection), environment)?;
    validate_base(&object)?;
    Ok(object)
}

fn known_disabled(object: &Map<String, Value>) -> Vec<String> {
    let mut disabled = object.get("disabled_sources").and_then(Value::as_array)
        .into_iter().flatten().filter_map(Value::as_str)
        .filter_map(|raw| source_name(raw).ok().map(str::to_string))
        .collect::<Vec<_>>();
    disabled.sort();
    disabled.dedup();
    disabled
}

fn merge(mut map: Map<String, Value>, valid: &Validated) -> Map<String, Value> {
    if let Some(route) = &valid.route {
        map.insert("type".into(), Value::String(route.clone()));
    }
    if let Some(timeout) = valid.timeout {
        map.insert("timeout".into(), Value::from(timeout));
    }
    if let Some(cap) = valid.max_results_per_site {
        map.insert("max_results_per_site".into(), Value::from(cap));
    }
    if let Some(names) = &valid.disabled_sources {
        // Preserve unrecognised entries, including values from a newer CLI.
        let mut disabled: Vec<_> = names.iter().cloned().map(Value::String).collect();
        if let Some(items) = map.get("disabled_sources").and_then(Value::as_array) {
            disabled.extend(items.iter()
                .filter(|item| item.as_str().is_none_or(|raw| source_name(raw).is_err()))
                .cloned());
        }
        map.insert("disabled_sources".into(), Value::Array(disabled));
    }
    if let Some(routes) = &valid.routes {
        map.insert(
            "routes".into(),
            serde_json::to_value(routes).expect("validated routes serialize"),
        );
    }
    if let Some(path) = &valid.twitter_cookies_path {
        if path.is_empty() {
            map.remove("twitter_cookies_path");
        } else {
            map.insert("twitter_cookies_path".into(), Value::String(path.clone()));
        }
    }
    if let Some(chain) = &valid.scrape_backends {
        map.insert("scrape_backends".into(), serde_json::json!(chain));
    }
    if let Some(ranking) = &valid.ranking {
        // 只写已知键：旧版本或手改留下的未知键会在保存时丢弃，否则 CLI 会拒绝整份配置。
        let mut block = Map::new();
        block.insert("mode".into(), Value::String(ranking.mode.clone()));
        block.insert("base_url".into(), Value::String(ranking.base_url.clone()));
        block.insert("model".into(), Value::String(ranking.model.clone()));
        block.insert("candidate_limit".into(), Value::from(ranking.candidate_limit));
        block.insert("batch_size".into(), Value::from(ranking.batch_size));
        block.insert("rerank_timeout".into(), Value::from(ranking.rerank_timeout));
        block.insert("model_weight".into(), Value::from(ranking.model_weight));
        map.insert("ranking".into(), Value::Object(block));
    }
    map
}

pub fn save(
    environment: &RuntimeEnvironment,
    input: &SettingsInput,
) -> Result<SettingsView, String> {
    let valid = validate(input)?;
    if valid == Validated::default() {
        // A click with no edits must not start shadowing a live JSON file.
        let current = view(environment);
        return if current.status == "config_unreadable" { Err(current.message) } else { Ok(current) };
    }
    let path = config_path(environment).ok_or("无法定位配置数据库")?;
    let mut connection = crate::config_db::open(&path)?;
    let transaction = connection
        .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|_| "配置数据库事务失败".to_string())?;
    let existing = read_write_base(&transaction, environment)?;
    if input.expected_disabled_sources.as_ref().is_some_and(|expected| *expected != known_disabled(&existing)) {
        return Err("搜索源设置已改变，请刷新后重试".into());
    }
    let object = merge(existing, &valid);
    config_routes(&object).map_err(|_| "当前路由不能被删除，请先切换到其他路由".to_string())?;
    let body = serde_json::to_string(&object).map_err(|_| "无法序列化设置".to_string())?;
    transaction
        .execute(
            "INSERT INTO settings(id,data) VALUES(1,?1) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            [body],
        )
        .map_err(|_| "保存失败，原设置未改变".to_string())?;
    transaction
        .commit()
        .map_err(|_| "保存失败，原设置未改变".to_string())?;
    Ok(view(environment))
}

/// Patch only scrape_backends while holding the database write lock.
pub fn save_scrape_backends(environment: &RuntimeEnvironment, backends: &[String]) -> Result<SettingsView, String> {
    let mut chain: Vec<String> = Vec::new();
    for raw in backends {
        let name = raw.trim();
        let channels = scrape_channels(name);
        if channels.is_empty() { return Err(format!("不支持的抓取后端：{name}")); }
        for channel in channels {
            if !chain.iter().any(|saved| saved == channel) { chain.push(channel.to_string()); }
        }
    }
    if chain.is_empty() { return Err("抓取顺序至少要保留一个后端".into()); }
    let path = config_path(environment).ok_or("无法定位配置数据库")?;
    let mut connection = crate::config_db::open(&path)?;
    let transaction = connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|_| "配置数据库事务失败".to_string())?;
    let mut existing = read_write_base(&transaction, environment)?;
    existing.insert("scrape_backends".into(), serde_json::json!(chain));
    let body = serde_json::to_string(&existing).map_err(|_| "无法序列化设置".to_string())?;
    transaction.execute("INSERT INTO settings(id,data) VALUES(1,?1) ON CONFLICT(id) DO UPDATE SET data=excluded.data", [body])
        .map_err(|_| "保存失败，原设置未改变".to_string())?;
    transaction.commit().map_err(|_| "保存失败，原设置未改变".to_string())?;
    Ok(view(environment))
}

fn max_per_site_state(object: &Map<String, Value>) -> (u32, bool) {
    match object.get("max_results_per_site") {
        None | Some(Value::Null) => (MAX_RESULTS_PER_SITE_DEFAULT, false),
        Some(value) => match value.as_u64() {
            Some(cap) if (MAX_RESULTS_PER_SITE_MIN as u64..=MAX_RESULTS_PER_SITE_MAX as u64).contains(&cap) => {
                (cap as u32, false)
            }
            _ => (MAX_RESULTS_PER_SITE_DEFAULT, true),
        },
    }
}

fn backend_timeout_state(object: &Map<String, Value>) -> (u32, bool) {
    match object.get("scrape_backend_timeout") {
        None | Some(Value::Null) => (SCRAPE_BACKEND_TIMEOUT_DEFAULT, false),
        Some(value) => match value.as_u64() {
            Some(seconds) if (SCRAPE_BACKEND_TIMEOUT_MIN as u64..=SCRAPE_BACKEND_TIMEOUT_MAX as u64).contains(&seconds) => {
                (seconds as u32, false)
            }
            _ => (SCRAPE_BACKEND_TIMEOUT_DEFAULT, true),
        },
    }
}

/// 只改 `scrape_backend_timeout` 一个键（持有数据库写锁），抓取顺序等其余设置原样保留。
pub fn save_scrape_backend_timeout(environment: &RuntimeEnvironment, seconds: u32) -> Result<SettingsView, String> {
    if !(SCRAPE_BACKEND_TIMEOUT_MIN..=SCRAPE_BACKEND_TIMEOUT_MAX).contains(&seconds) {
        return Err(format!(
            "单个后端时限需为 {SCRAPE_BACKEND_TIMEOUT_MIN} 到 {SCRAPE_BACKEND_TIMEOUT_MAX} 秒之间的整数"
        ));
    }
    let path = config_path(environment).ok_or("无法定位配置数据库")?;
    let mut connection = crate::config_db::open(&path)?;
    let transaction = connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|_| "配置数据库事务失败".to_string())?;
    let mut existing = read_write_base(&transaction, environment)?;
    existing.insert("scrape_backend_timeout".into(), Value::from(seconds));
    let body = serde_json::to_string(&existing).map_err(|_| "无法序列化设置".to_string())?;
    transaction.execute("INSERT INTO settings(id,data) VALUES(1,?1) ON CONFLICT(id) DO UPDATE SET data=excluded.data", [body])
        .map_err(|_| "保存失败，原设置未改变".to_string())?;
    transaction.commit().map_err(|_| "保存失败，原设置未改变".to_string())?;
    Ok(view(environment))
}

/// 只改 `debug_log` 一个键（持有数据库写锁），其余设置原样保留；开关立即生效，不进草稿。
pub fn save_debug_log(environment: &RuntimeEnvironment, enabled: bool) -> Result<SettingsView, String> {
    let path = config_path(environment).ok_or("无法定位配置数据库")?;
    let mut connection = crate::config_db::open(&path)?;
    let transaction = connection.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
        .map_err(|_| "配置数据库事务失败".to_string())?;
    let mut existing = read_write_base(&transaction, environment)?;
    existing.insert("debug_log".into(), Value::Bool(enabled));
    let body = serde_json::to_string(&existing).map_err(|_| "无法序列化设置".to_string())?;
    transaction.execute("INSERT INTO settings(id,data) VALUES(1,?1) ON CONFLICT(id) DO UPDATE SET data=excluded.data", [body])
        .map_err(|_| "保存失败，原设置未改变".to_string())?;
    transaction.commit().map_err(|_| "保存失败，原设置未改变".to_string())?;
    Ok(view(environment))
}

// 保留测试注入缝；旧开发 JSON 路径不参与正常解析。
pub fn save_with_dev(
    environment: &RuntimeEnvironment,
    input: &SettingsInput,
    _: &Path,
) -> Result<SettingsView, String> {
    save(environment, input)
}

pub fn view_with_dev(environment: &RuntimeEnvironment, _: &Path) -> SettingsView {
    view(environment)
}

fn unreadable_view(path: Option<PathBuf>, environment: &RuntimeEnvironment, reason: String) -> SettingsView {
    let present = path.as_ref().is_some_and(|path| path.exists());
    SettingsView {
        config_path: path.map(|path| path.to_string_lossy().into_owned()),
        path_source: if environment
            .variables
            .get(CONFIG_ENV)
            .is_some_and(|value| !value.is_empty())
        {
            "env"
        } else {
            "user"
        }
        .into(),
        file_present: present,
        read_source: read_source(environment, "unreadable").into(),
        route: String::new(),
        timeout: 60,
        timeout_configured: false,
        timeout_min: TIMEOUT_MIN,
        timeout_max: TIMEOUT_MAX,
        timeout_out_of_range: false,
        scrape_timeout: crate::execution::body_timeout(None),
        effective_timeout: 60,
        effective_timeouts: BTreeMap::new(),
        routes: RouteMap::new(),
        builtin_routes: builtin_routes(),
        disabled_sources: vec![],
        unknown_disabled_sources: vec![],
        twitter_cookies_path: None,
        scrape_backends: default_scrape_backends(),
        scrape_backends_invalid: false,
        builtin_scrape_backends: default_scrape_backends(),
        scrape_backend_options: scrape_backend_options(),
        scrape_backend_timeout: SCRAPE_BACKEND_TIMEOUT_DEFAULT,
        scrape_backend_timeout_invalid: false,
        scrape_backend_timeout_min: SCRAPE_BACKEND_TIMEOUT_MIN,
        scrape_backend_timeout_max: SCRAPE_BACKEND_TIMEOUT_MAX,
        max_results_per_site: MAX_RESULTS_PER_SITE_DEFAULT,
        max_results_per_site_invalid: false,
        max_results_per_site_min: MAX_RESULTS_PER_SITE_MIN,
        max_results_per_site_max: MAX_RESULTS_PER_SITE_MAX,
        active_sources: vec![],
        ranking: default_ranking(),
        ranking_invalid: false,
        ranking_candidate_limit_min: RANKING_CANDIDATE_LIMIT_MIN,
        ranking_candidate_limit_max: RANKING_CANDIDATE_LIMIT_MAX,
        ranking_batch_size_min: RANKING_BATCH_SIZE_MIN,
        ranking_batch_size_max: RANKING_BATCH_SIZE_MAX,
        ranking_rerank_timeout_min: RANKING_RERANK_TIMEOUT_MIN,
        ranking_rerank_timeout_max: RANKING_RERANK_TIMEOUT_MAX,
        rerank_key: rerank_key_status(environment),
        debug_log: false,
        status: "config_unreadable".into(),
        message: format!("{reason}。保存已被阻止。"),
    }
}

pub fn view(environment: &RuntimeEnvironment) -> SettingsView {
    let path = config_path(environment);
    let present = path.as_ref().is_some_and(|path| path.exists());
    let (object, source) = match preview(environment) {
        Ok(base) => base,
        Err(reason) => return unreadable_view(path, environment, reason),
    };
    let (routes, route) = match validate_base(&object) {
        Ok(state) => state,
        Err(reason) => return unreadable_view(path, environment, reason),
    };
    // Legacy config accepts integer strings. A configured zero is an
    // out-of-range preview, not permission to silently substitute 60 seconds.
    let configured_timeout = object.get("timeout").and_then(|v| {
        let value = match v {
            Value::String(s) => s.trim().parse::<i64>().ok()?,
            Value::Number(n) => n.as_i64()?,
            _ => return None,
        };
        u32::try_from(value.max(0)).ok()
    });
    let timeout_configured = configured_timeout.is_some();
    let timeout = configured_timeout.unwrap_or_else(|| route_default_timeout(&route));
    // Non-string entries are reported in their JSON spelling so the UI can show them.
    let raw_disabled: Vec<String> = object
        .get("disabled_sources")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .map(|item| match item {
                    Value::String(text) => text.clone(),
                    other => other.to_string(),
                })
                .collect()
        })
        .unwrap_or_default();
    let unknown_disabled_sources: Vec<String> = raw_disabled
        .iter()
        .filter(|raw| source_name(raw).is_err())
        .cloned()
        .collect();
    let disabled_sources = known_disabled(&object);
    let effective_timeouts: BTreeMap<String, u32> = routes
        .iter()
        .map(|(id, config)| {
            (
                id.clone(),
                config
                    .timeout
                    .or(configured_timeout)
                    .unwrap_or_else(|| route_default_timeout(id)),
            )
        })
        .collect();
    let selected = routes.get(&route).expect("selected route was validated");
    let effective_timeout = effective_timeouts[&route];
    let active_sources: Vec<String> = selected
        .sources
        .iter()
        .filter(|source| !disabled_sources.contains(source))
        .cloned()
        .collect();
    let (status, message) = if active_sources.is_empty() {
        (
            "no_active_source",
            format!("当前路由 {route} 的全部搜索源已被禁用，搜索不会运行。"),
        )
    } else {
        ("ok", String::new())
    };
    let (scrape_backends, scrape_backends_invalid) = scrape_chain(&object);
    let (ranking, ranking_invalid) = ranking_state(&object);
    let (scrape_backend_timeout, scrape_backend_timeout_invalid) = backend_timeout_state(&object);
    let (max_results_per_site, max_results_per_site_invalid) = max_per_site_state(&object);
    SettingsView {
        config_path: path.map(|path| path.to_string_lossy().into_owned()),
        path_source: if environment
            .variables
            .get(CONFIG_ENV)
            .is_some_and(|value| !value.is_empty())
        {
            "env"
        } else {
            "user"
        }
        .into(),
        file_present: present,
        read_source: read_source(environment, source).into(),
        timeout_min: TIMEOUT_MIN,
        timeout_max: TIMEOUT_MAX,
        timeout_out_of_range: !(TIMEOUT_MIN..=TIMEOUT_MAX).contains(&timeout),
        route,
        timeout,
        timeout_configured,
        scrape_timeout: crate::execution::body_timeout(object.get("scrape_timeout")),
        effective_timeout,
        effective_timeouts,
        routes,
        builtin_routes: builtin_routes(),
        disabled_sources,
        unknown_disabled_sources,
        twitter_cookies_path: object
            .get("twitter_cookies_path")
            .and_then(Value::as_str)
            .filter(|path| !path.trim().is_empty())
            .map(str::to_string),
        scrape_backends,
        scrape_backends_invalid,
        builtin_scrape_backends: default_scrape_backends(),
        scrape_backend_options: scrape_backend_options(),
        scrape_backend_timeout,
        scrape_backend_timeout_invalid,
        scrape_backend_timeout_min: SCRAPE_BACKEND_TIMEOUT_MIN,
        scrape_backend_timeout_max: SCRAPE_BACKEND_TIMEOUT_MAX,
        max_results_per_site,
        max_results_per_site_invalid,
        max_results_per_site_min: MAX_RESULTS_PER_SITE_MIN,
        max_results_per_site_max: MAX_RESULTS_PER_SITE_MAX,
        active_sources,
        ranking,
        ranking_invalid,
        ranking_candidate_limit_min: RANKING_CANDIDATE_LIMIT_MIN,
        ranking_candidate_limit_max: RANKING_CANDIDATE_LIMIT_MAX,
        ranking_batch_size_min: RANKING_BATCH_SIZE_MIN,
        ranking_batch_size_max: RANKING_BATCH_SIZE_MAX,
        ranking_rerank_timeout_min: RANKING_RERANK_TIMEOUT_MIN,
        ranking_rerank_timeout_max: RANKING_RERANK_TIMEOUT_MAX,
        rerank_key: rerank_key_status(environment),
        debug_log: object.get("debug_log").and_then(Value::as_bool).unwrap_or(false),
        status: status.into(),
        message,
    }
}
