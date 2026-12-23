// Boundary validator for the Rust ↔ UI contract, hand-written and kept in
// lock-step with `types.d.ts` by `cargo test -p multi-search-desktop --test
// ui_contract`. It checks ONLY the structural shape of each invoke payload —
// required fields, primitive kind, optionality — never the exact set of
// `status`/`state`/`result`/`kind` strings. When Rust adds a new status
// variant the UI must keep working; that is the entire point of the
// `statusLabels[status] || status` fallback pattern.
//
// Schemas use a tiny type tag vocabulary:
//   's'  = string
//   'n'  = finite number (i32/f64/u32 are all fine; u64 must NOT be used here)
//   'b'  = boolean
//   'sn' = string | null
//   'nn' = number | null
//   'bn' = boolean | null
//   'sa' = Array<string>
//   'san' = Array<string> | null
//   'a'  = Array<unknown>     (any array, contents untyped)
//   'o'  = plain object
//   'x'  = any non-undefined value (e.g. JsonValue payloads)
//   'xn' = any value including null (e.g. Option<JsonValue>)
//   'so' / 'no' / 'bo' = optional string / number / boolean (`field?:` in types.d.ts;
//                        absent or undefined is fine, a present value must have the kind)
//
// Compound tags name another schema ('Discovery', 'InstallStep[]'), so the
// runtime resolves them by lookup. Type tags are written as string literals
// (not constants) because `tests/ui_contract.rs` parses this table to prove
// each field's kind and nullability matches the generated `types.d.ts`.

const schema = (fields) => ({ fields });

// One entry per public command payload type emitted by tests/ui_contract.rs.
// Keep comments OUT of the schema({ ... }) bodies: ui_contract.rs splits each body on commas.
// CredentialOverview.usable/env_var/file_key_count are optional in Rust (`?:`) and
// present only when the backend can judge them; SettingsInput.timeout null keeps the stored value.
// Field order matches `types.d.ts`. Adding a new status variant in Rust does
// NOT require updating this file — only adding a *field* does.
export const schemas = {
  Discovery: schema({ status: 's', path: 'sn', version: 'sn', reason: 's' }),
  CliStatus: schema({ app: 'Discovery', user: 'Discovery', restart_required: 'b', execution: 'Discovery', managed: 'b' }),
  AppInfo: schema({ app_version: 's', bundled_cli_version: 'sn' }),
  SearchOptions: schema({ query: 's', route: 's', sources: 'sa', timeout: 'n' }),
  ExecutionStatus: schema({ id: 'n', status: 's', exit_code: 'nn', payload: 'xn', error: 's', progress: 'a' }),
  OAuthLoginStatus: schema({ id: 'n', provider: 's', phase: 's', url: 'so', user_code: 'so', message: 'so', needs_search_key: 'bo', path_conflict: 'bo' }),
  DashboardLoginResult: schema({ completed: 'b', path_conflict: 'bo', message: 'so', effective_source: 'so' }),
  InstallPlan: schema({
    status: 's', root: 's', bin: 's', version: 'sn', current_version: 'sn', source: 'sn',
    compatibility: 's', compatibility_reason: 's', reason: 's', path_hint: 's',
  }),
  InstallStep: schema({ name: 's', ok: 'b', detail: 's' }),
  InstallOutcome: schema({
    status: 's', steps: 'InstallStep[]', version: 'sn', bin: 'sn', path_hint: 's', reason: 's',
  }),
  SkillPlan: schema({
    host: 's', scope: 's', target: 'sn', status: 's', reason: 's', files: 'sa', can_install: 'b',
  }),
  SkillInstall: schema({
    status: 's', target: 'sn', verified: 'b', reason: 's', files: 'sa',
  }),
  // InstallState is a plain string union in the wire format. We accept any
  // string and let the UI degrade; that is the contract for forward-compat.
  InstallState: schema({}),
  SkillStatus: schema({
    host: 's', scope: 's', target: 'sn', state: 's', installed_version: 'sn',
    release_version: 's', cli_requirements: 's', cli_compatible: 'b',
    compatibility_reason: 's', can_update: 'b',
    managed_files: 'sa', modified_files: 'sa', unknown_entries: 'sa', reason: 's',
  }),
  UpdatePlan: schema({
    status: 's', reason: 's', state: 's', backup_required: 'b',
    modified_files: 'sa', unknown_entries: 'sa', can_update: 'b',
  }),
  RemovePlan: schema({
    status: 's', reason: 's', will_delete: 'sa', will_keep: 'sa', can_remove: 'b',
  }),
  UpdateOutcome: schema({ status: 's', verified: 'b', backup: 'sn', reason: 's' }),
  RemoveOutcome: schema({ status: 's', deleted: 'sa', kept: 'sa', reason: 's' }),
  PathValue: schema({ text: 's', kind: 'n', exists: 'b' }),
  PathReceipt: schema({ before: 'PathValue', after: 'PathValue', entry: 's' }),
  PathPlan: schema({
    status: 's', directory: 's', reason: 's', can_add: 'b', can_remove: 'b', warning: 's',
  }),
  CookieStatus: schema({ present: 'b', mode: 's', path: 'sn', configured_path: 'sn' }),
  TwitterSessionStatus: schema({
    configured: 'b', source: 's', path_display: 'sn', auth_token_fp: 'sn', ct0_fp: 'sn',
    screen_name: 'sn', user_id: 'sn', name: 'sn', auth_token_expires_at: 'nn', verified_at: 'nn',
    status: 's', error: 'so', session_source: 'so',
  }),
  CredentialStatus: schema({ state: 's', saved_at: 'nn', error: 's' }),
  CredentialOverview: schema({
    source: 's', store: 'CredentialStatus', effective_source: 's',
    usable: 'bo', env_var: 'so', file_key_count: 'no',
    key_application_available: 'b', key_application_open_supported: 'b', key_application_url: 'so',
  }),
  CredentialValue: schema({ value: 's', snapshot: 's' }),
  TestOutcome: schema({ result: 's', message: 's' }),
  BalanceAuthMethod: schema({ type: 's', label: 's', credential: 's', purpose: 's' }),
  BalanceReport: schema({
    provider: 's', status: 's', scope: 's', unit: 's',
    remaining: 'nn', limit: 'nn', used: 'nn', resets_at: 'sn', period: 'sn',
    key_fingerprint: 'sn', error_kind: 'sn', message: 's', fetched_at: 's',
  }),
  BalanceProvider: schema({
    id: 's', label: 's', auth_methods: 'BalanceAuthMethod[]',
    balance_supported: 'b', balance_note: 's', reports: 'BalanceReport[]',
  }),
  BalanceView: schema({ schema_version: 'n', providers: 'BalanceProvider[]' }),
  ProviderAccount: schema({ id: 's', name: 's', source: 's', login_identity: 'so', keys: 'sa', balance_credentials: 'StringMap' }),
  AccountsView: schema({ status: 's', message: 's', accounts: 'AccountMap' }),
  AccountMutation: schema({ status: 's', message: 's', provider: 's', account: 'ProviderAccountN', removed: 'b' }),
  UsageQuotaTotal: schema({ remaining: 'nn', limit: 'nn', percent: 'nn', unit: 'sn', relative: 'b' }),
  UsageAccountKey: schema({ key_fingerprint: 's', report: 'BalanceReportN' }),
  UsageAccount: schema({ id: 's', name: 's', source: 's', keys: 'UsageAccountKey[]', total: 'UsageQuotaTotal' }),
  UsageHistoryPoint: schema({ key_fingerprint: 'sn', scope: 's', unit: 's', remaining: 'nn', limit: 'nn', fetched_at: 's' }),
  UsagePace: schema({ key_fingerprint: 'sn', scope: 's', unit: 's', rate_per_day: 'nn', projected_empty_at: 'sn', lasts_until_reset: 'bn', reason: 'sn' }),
  UsageTotal: schema({ scope: 's', unit: 's', key_count: 'n', message: 's', remaining: 'nn', limit: 'nn' }),
  UsageCallCounts: schema({ search: 'no', scrape: 'no', failures: 'no' }),
  UsageDailyCalls: schema({ day: 's', search: 'n', scrape: 'n', failures: 'n' }),
  UsageCalls: schema({ today: 'UsageCallCounts', last_7_days: 'UsageCallCounts', daily: 'UsageDailyCalls[]' }),
  UsageProvider: schema({
    id: 's', label: 's', balance_supported: 'b', balance_note: 's', current: 'BalanceReport[]',
    totals: 'UsageTotal[]', history: 'UsageHistoryPoint[]', pace: 'UsagePace[]', calls: 'UsageCalls',
    accounts: 'UsageAccount[]', total: 'UsageQuotaTotal', alert: 'sn',
  }),
  UsageView: schema({ status: 's', message: 's', schema_version: 'n', retention_days: 'n', providers: 'UsageProvider[]', usage_error: 'so' }),
  ProviderInfo: schema({
    source: 's', cliSource: 's', provider: 'sn', label: 's',
    keyed: 'b', search: 'b', cookie: 'b', aliases: 'sa',
  }),
  RouteConfig: schema({ label: 's', description: 'sn', sources: 'sa', timeout: 'nn' }),
  RankingInput: schema({ mode: 's', base_url: 's', model: 's', candidate_limit: 'n', batch_size: 'n', rerank_timeout: 'n', model_weight: 'n' }),
  RankingState: schema({ mode: 's', base_url: 's', model: 's', candidate_limit: 'n', batch_size: 'n', rerank_timeout: 'n', model_weight: 'n' }),
  RerankKeyStatus: schema({ source: 's', keys_file: 'sn', env_var: 's' }),
  ScrapeBackendOption: schema({ name: 's', label: 's' }),
  ScrapeMemoryRow: schema({
    site: 's', scraper: 's', success_count: 'n', failure_count: 'n',
    blocked_count: 'n', timeout_count: 'n', avg_content_length: 'nn',
    last_success_at: 'sn', last_failure_at: 'sn', last_error_type: 'sn',
    last_error_message: 'sn', cooldown_until: 'sn', sample_url: 'sn',
    manually_pinned: 'b', manual_priority: 'nn', in_cooldown: 'b',
  }),
  ScrapeMemoryView: schema({ available: 'b', path: 'sn', reason: 's', rows: 'ScrapeMemoryRow[]' }),
  SettingsInput: schema({
    route: 's', timeout: 'nn', disabled_sources: 'sa', routes: 'RouteMapN',
    twitter_cookies_path: 'sn', scrape_backends: 'san', ranking: 'RankingInputN',
    max_results_per_site: 'nn',
  }),
  SettingsView: schema({
    config_path: 'sn', path_source: 's', file_present: 'b', read_source: 's',
    route: 's', timeout: 'n', timeout_configured: 'b', effective_timeout: 'n',
    timeout_min: 'n', timeout_max: 'n', timeout_out_of_range: 'b',
    effective_timeouts: 'NumMap', routes: 'RouteMap', builtin_routes: 'RouteMap',
    disabled_sources: 'sa', unknown_disabled_sources: 'sa',
    twitter_cookies_path: 'sn', scrape_backends: 'sa',
    scrape_backends_invalid: 'b',
    builtin_scrape_backends: 'sa', scrape_backend_options: 'ScrapeBackendOption[]',
    scrape_backend_timeout: 'n', scrape_backend_timeout_invalid: 'b',
    scrape_backend_timeout_min: 'n', scrape_backend_timeout_max: 'n',
    max_results_per_site: 'n', max_results_per_site_invalid: 'b',
    max_results_per_site_min: 'n', max_results_per_site_max: 'n',
    active_sources: 'sa', ranking: 'RankingState', ranking_invalid: 'b',
    ranking_candidate_limit_min: 'n', ranking_candidate_limit_max: 'n',
    ranking_batch_size_min: 'n', ranking_batch_size_max: 'n',
    ranking_rerank_timeout_min: 'n', ranking_rerank_timeout_max: 'n',
    rerank_key: 'RerankKeyStatus', debug_log: 'b', status: 's', message: 's',
  }),
  LogViewerInfo: schema({ url: 's', reused: 'b' }),
};

// Map<T> helpers for `BTreeMap<String, _>` payloads.
const isRecord = v => v !== null && typeof v === 'object' && !Array.isArray(v);

function typeOk(tag, value) {
  if (tag === 's') return typeof value === 'string';
  if (tag === 'n') return typeof value === 'number' && Number.isFinite(value);
  if (tag === 'b') return typeof value === 'boolean';
  if (tag === 'sn') return value === null || typeof value === 'string';
  if (tag === 'nn') return value === null || (typeof value === 'number' && Number.isFinite(value));
  if (tag === 'bn') return value === null || typeof value === 'boolean';
  if (tag === 'sa') return Array.isArray(value) && value.every(v => typeof v === 'string');
  if (tag === 'san') return value === null || typeOk('sa', value);
  if (tag === 'a') return Array.isArray(value);
  if (tag === 'o') return isRecord(value);
  if (tag === 'x') return value !== undefined;
  if (tag === 'xn') return true;
  if (tag === 'so') return value === undefined || typeof value === 'string';
  if (tag === 'no') return value === undefined || (typeof value === 'number' && Number.isFinite(value));
  if (tag === 'bo') return value === undefined || typeof value === 'boolean';
  if (tag === 'StringMap') return isRecord(value) && Object.values(value).every(v => typeof v === 'string');
  if (tag === 'AccountMap') return isRecord(value) && Object.values(value).every(v => typeOk('ProviderAccount[]', v));
  if (tag === 'ProviderAccountN') return value === null || checkShape(schemas.ProviderAccount.fields, value) === null;
  if (tag === 'BalanceReportN') return value === null || checkShape(schemas.BalanceReport.fields, value) === null;
  if (tag === 'NumMap') return isRecord(value) && Object.values(value).every(v => typeof v === 'number' && Number.isFinite(v));
  if (tag === 'RouteMap') return isRecord(value) && Object.values(value).every(v => checkShape(schemas.RouteConfig.fields, v) === null);
  if (tag === 'RouteMapN') return value === null || typeOk('RouteMap', value);
  if (tag === 'RankingInputN') return value === null || checkShape(schemas.RankingInput.fields, value) === null;
  if (tag.endsWith('[]')) {
    const inner = tag.slice(0, -2);
    if (!Array.isArray(value)) return false;
    const innerSchema = schemas[inner];
    if (!innerSchema) return false;
    return value.every(v => checkShape(innerSchema.fields, v) === null);
  }
  const nested = schemas[tag];
  if (nested) return checkShape(nested.fields, value) === null;
  return false;
}

function checkShape(fields, value, prefix = '') {
  if (!isRecord(value)) return 'payload is not an object';
  for (const [field, tag] of Object.entries(fields)) {
    const v = value[field];
    if (typeOk(tag, v)) continue;
    const path = prefix ? `${prefix}.${field}` : field;
    // Surface the nested reason when the failure is inside a named schema, so
    // a bad `app.version` reads as such rather than "app is wrong".
    const nested = schemas[tag];
    if (nested && isRecord(v)) {
      const nestedReason = checkShape(nested.fields, v, path);
      if (nestedReason) return nestedReason;
    }
    return `field "${path}" expected ${tag}, got ${describe(v)}`;
  }
  return null;
}

function describe(value) {
  if (value === null) return 'null';
  if (Array.isArray(value)) return `Array(${value.length})`;
  return typeof value;
}

/**
 * Validate `payload` against `schemas[typeName]`. Returns `null` on success
 * or a short English reason on failure (the caller decides whether to throw).
 * @param {string} typeName
 * @param {unknown} payload
 * @returns {string|null}
 */
export function check(typeName, payload) {
  const entry = schemas[typeName];
  if (!entry) return `unknown payload type ${typeName}`;
  return checkShape(entry.fields, payload);
}

/**
 * Throw a descriptive error when `payload` does not satisfy `schemas[typeName]`.
 * api.js calls this for every invoke result so a malformed backend response
 * blows up at the boundary instead of corrupting page state.
 *
 * The template binds the schema name to its generated TypeScript type through
 * `contract-map.d.ts`, so `expect('CliStatus', raw)` returns `CliStatus`.
 * `// @ts-check` in api.js therefore constrains what `invoke` may return
 * instead of relying on an unchecked cast.
 *
 * @template {keyof import('./contract-map').ContractMap} K
 * @param {K} typeName
 * @param {unknown} payload
 * @returns {import('./contract-map').ContractMap[K]}
 */
export function expect(typeName, payload) {
  const reason = check(typeName, payload);
  if (reason !== null) {
    throw new TypeError(`IPC payload for ${typeName} violated the contract: ${reason}`);
  }
  // The runtime check above is the boundary; this single assertion hands the
  // caller the generated type.
  return /** @type {import('./contract-map').ContractMap[K]} */ (payload);
}
