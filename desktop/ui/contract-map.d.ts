// Hand-written bridge between the generated declarations (`types.d.ts`) and
// the runtime schema names in `payloads.js`. Keep the keys in lock-step with
// `schemas` in payloads.js — `cargo test --test ui_contract
// payloads_js_matches_rust_field_types` fails if a payload type is missing
// there, and this file is what gives `expect(name, payload)` its return type.
//
// No payload type may be added here without also appearing in schemas.
import type * as T from './types';

// Dedicated command arguments: scraping never round-trips search settings.
export interface ScrapeSettingsSaveArgs { backends: string[] }
// The key goes straight to ~/.multi-search/keys.json; it is never echoed back.
export interface RerankKeySaveArgs { key: string }
// Only the `debug_log` setting changes; the switch never goes through the settings draft.
export interface DebugLogSaveArgs { enabled: boolean }
// Only `scrape_backend_timeout` changes; the scrape-chain draft is not touched.
export interface ScrapeBackendTimeoutSaveArgs { seconds: number }
export interface CommandContracts {
  cookie_status: { args: Record<string, never>; result: T.CookieStatus };
  cookie_import: { args: { path: string; confirmed: boolean }; result: T.CookieStatus };
  cookie_delete: { args: { confirmed: boolean }; result: T.CookieStatus };
  twitter_session_status: { args: { verify: boolean }; result: T.TwitterSessionStatus };
  scrape_settings_save: { args: ScrapeSettingsSaveArgs; result: T.SettingsView };
  rerank_key_save: { args: RerankKeySaveArgs; result: T.SettingsView };
  debug_log_save: { args: DebugLogSaveArgs; result: T.SettingsView };
  log_viewer_open: { args: Record<string, never>; result: T.LogViewerInfo };
  scrape_backend_timeout_save: { args: ScrapeBackendTimeoutSaveArgs; result: T.SettingsView };
  balance_view: { args: { provider: string | null; refresh: boolean }; result: T.BalanceView };
  usage_view: { args: { provider: string | null; refresh: boolean }; result: T.UsageView };
  accounts_view: { args: { provider: string | null }; result: T.AccountsView };
  accounts_add: { args: { provider: string; name: string }; result: T.AccountMutation };
  accounts_rename: { args: { provider: string; accountId: string; name: string }; result: T.AccountMutation };
  accounts_remove: { args: { provider: string; accountId: string; deleteKeys: boolean }; result: T.AccountMutation };
  accounts_move_key: { args: { provider: string; fingerprint: string; accountId: string }; result: T.AccountMutation };
  oauth_login_start: { args: { provider: string }; result: number };
  oauth_login_poll: { args: { id: number }; result: T.OAuthLoginStatus };
  oauth_login_cancel: { args: { id: number }; result: T.OAuthLoginStatus };
  dashboard_login: { args: { provider: string }; result: T.DashboardLoginResult };
  dashboard_login_cancel: { args: { provider: string }; result: null };
}

export interface ContractMap {
  Discovery: T.Discovery;
  CliStatus: T.CliStatus;
  AppInfo: T.AppInfo;
  SearchOptions: T.SearchOptions;
  ExecutionStatus: T.ExecutionStatus;
  OAuthLoginStatus: T.OAuthLoginStatus;
  DashboardLoginResult: T.DashboardLoginResult;
  InstallPlan: T.InstallPlan;
  InstallStep: T.InstallStep;
  InstallOutcome: T.InstallOutcome;
  SkillPlan: T.SkillPlan;
  SkillInstall: T.SkillInstall;
  InstallState: T.InstallState;
  SkillStatus: T.SkillStatus;
  UpdatePlan: T.UpdatePlan;
  RemovePlan: T.RemovePlan;
  UpdateOutcome: T.UpdateOutcome;
  RemoveOutcome: T.RemoveOutcome;
  PathValue: T.PathValue;
  PathReceipt: T.PathReceipt;
  PathPlan: T.PathPlan;
  CookieStatus: T.CookieStatus;
  TwitterSessionStatus: T.TwitterSessionStatus;
  CredentialStatus: T.CredentialStatus;
  CredentialOverview: T.CredentialOverview;
  CredentialValue: T.CredentialValue;
  TestOutcome: T.TestOutcome;
  BalanceAuthMethod: T.BalanceAuthMethod;
  BalanceReport: T.BalanceReport;
  BalanceProvider: T.BalanceProvider;
  BalanceView: T.BalanceView;
  ProviderAccount: T.ProviderAccount;
  AccountsView: T.AccountsView;
  AccountMutation: T.AccountMutation;
  UsageQuotaTotal: T.UsageQuotaTotal;
  UsageAccountKey: T.UsageAccountKey;
  UsageAccount: T.UsageAccount;
  UsageHistoryPoint: T.UsageHistoryPoint;
  UsagePace: T.UsagePace;
  UsageTotal: T.UsageTotal;
  UsageCallCounts: T.UsageCallCounts;
  UsageDailyCalls: T.UsageDailyCalls;
  UsageCalls: T.UsageCalls;
  UsageProvider: T.UsageProvider;
  UsageView: T.UsageView;
  ProviderInfo: T.ProviderInfo;
  RouteConfig: T.RouteConfig;
  RankingInput: T.RankingInput;
  RankingState: T.RankingState;
  RerankKeyStatus: T.RerankKeyStatus;
  ScrapeBackendOption: T.ScrapeBackendOption;
  ScrapeMemoryRow: T.ScrapeMemoryRow;
  ScrapeMemoryView: T.ScrapeMemoryView;
  SettingsInput: T.SettingsInput;
  SettingsView: T.SettingsView;
  LogViewerInfo: T.LogViewerInfo;
}
