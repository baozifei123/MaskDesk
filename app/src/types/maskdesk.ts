export type EntityCategory =
  | "COMPANY"
  | "PERSON"
  | "LOCATION"
  | "PHONE"
  | "ID_CARD"
  | "BANK_CARD"
  | "CREDIT_CODE"
  | "EMAIL"
  | "CONTRACT_NO"
  | "IP_ADDR"
  | "LICENSE_PLATE"
  | "PASSPORT"
  | "SECRET"
  | "AMOUNT"
  | "DATE"
  | "CUSTOM";

export type ImageMaskStyle = "mosaic" | "black" | "token_box";

export interface ManualRedactionBox {
  id?: string;
  file_path: string;
  page: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  label: string;
}

export type DetectionSource =
  | "L1_REGEX"
  | "L1_BUSINESS"
  | "L1_DICTIONARY"
  | "L1_EXCEL_COL"
  | "L2_NER"
  | "L3_LLM"
  | "MANUAL";

export type JudgeVerdict = "KEEP" | "UNCERTAIN" | "REJECT" | "FIXED" | "SKIPPED";

export type ScenarioPreset =
  | "business_contract"
  | "finance_audit"
  | "personal_pii";

export type MaskMode = "REVERSIBLE" | "IRREVERSIBLE";

export type FirewallMode = "smart" | "strict";

export const EPHEMERAL_PROJECT_ID = "__ephemeral__";
export const EPHEMERAL_PROJECT_NAME = "临时会话（用完即焚）";

export interface FirewallRuntimeState {
  active_project_id: string;
  active_project_name: string;
  firewall_mode: FirewallMode;
  silent_mode: boolean;
  preserve_macro_location: boolean;
}

export interface FirewallScanResult {
  project_id: string;
  project_name: string;
  firewall_mode: FirewallMode;
  preserve_macro_location: boolean;
  is_tsv: boolean;
  tsv_rows: number;
  tsv_cols: number;
  findings: ScanFinding[];
  existing_token_map: Record<string, string>;
}

export interface FirewallMaskResult {
  project_id: string;
  project_name: string;
  masked_text: string;
  replaced_count: number;
  scaled_cells: number;
  summary_tokens: string[];
  applied_mappings: EntityMapping[];
}

export interface FirewallRestoreResult {
  project_id: string;
  project_name: string;
  restored_text: string;
  replaced_count: number;
  unmatched_tokens: string[];
}

export interface EphemeralStats {
  project_id: string;
  name: string;
  entity_count: number;
  updated_at: string;
}

export interface ToastPayload {
  project_label: string;
  message: string;
  kind: "success" | "info" | "warn";
}

export interface UpstreamPreset {
  id: string;
  name: string;
  base_url: string;
  protocol: "openai" | "anthropic" | "both" | string;
  description: string;
}

export interface GatewayConfig {
  enabled: boolean;
  port: number;
  active_upstream_id: string;
  custom_upstream_urls: Record<string, string>;
  default_project_id: string;
  firewall_mode: FirewallMode;
  preserve_macro_location: boolean;
  allow_multimodal_passthrough: boolean;
  mcp_enabled: boolean;
  mcp_allowed_dirs: string[];
  mcp_allow_restore_text: boolean;
  mcp_expose_project_names: boolean;
}

export interface GatewayStatus {
  running: boolean;
  host: string;
  port: number;
  openai_base_url: string;
  anthropic_base_url: string;
  mcp_http_url: string;
  last_error?: string | null;
  config: GatewayConfig;
  presets: UpstreamPreset[];
}

export interface MaskedEntityNotice {
  text: string;
  token: string;
  category: string;
}

export interface ProxyAuditEntry {
  id: string;
  timestamp: string;
  protocol: "openai" | "anthropic" | "mcp" | string;
  upstream_id: string;
  model: string;
  project_id: string;
  project_name: string;
  status: "proxied" | "blocked_multimodal" | "blocked_sandbox" | "error" | string;
  stream: boolean;
  masked_count: number;
  restored_count: number;
  masked_entities: MaskedEntityNotice[];
  latency_ms: number;
  detail: string;
}

export interface GatewayUpstreamTestResult {
  ok: boolean;
  upstream_id: string;
  url: string;
  status_code: number;
  latency_ms: number;
  detail: string;
}

export interface RiskWarning {
  severity: "high" | "medium" | "info";
  code: string;
  location: string;
  message: string;
}

export interface ScanFinding {
  id: string;
  text: string;
  canonical_text: string;
  category: EntityCategory;
  source: DetectionSource;
  confidence: number;
  selected: boolean;
  occurrences: number;
  sample_contexts: string[];
  aliases: string[];
  source_files: string[];
  note?: string | null;
  judge_verdict?: JudgeVerdict | null;
  judge_prob?: number | null;
  judge_reason?: string | null;
}

export interface JudgeReport {
  model: string;
  provider: string;
  total_candidates: number;
  evaluated_count: number;
  skipped_strong_count: number;
  kept_count: number;
  uncertain_count: number;
  rejected_count: number;
  fixed_count: number;
  elapsed_ms: number;
  findings: ScanFinding[];
}

export interface LocalModelCatalogItem {
  id: string;
  name: string;
  filename: string;
  size_mb: number;
  ram_hint: string;
  description: string;
  recommended: boolean;
  installed: boolean;
  deletable?: boolean;
  source?: "catalog" | "imported" | "ollama_blob";
  local_path?: string | null;
  urls: string[];
}

export interface LMStudioDetectionResult {
  available: boolean;
  base_url: string;
  models: string[];
}

export interface VulkanDeviceInfo {
  id: string;
  name: string;
  total_mib: number;
  free_mib: number;
  is_discrete: boolean;
}

export interface ManagedLlamaStatus {
  binary_available: boolean;
  binary_path?: string | null;
  running: boolean;
  active_model_id?: string | null;
  active_device?: string | null;
  vulkan_devices?: VulkanDeviceInfo[];
  base_url?: string | null;
  models_dir: string;
  catalog: LocalModelCatalogItem[];
}

export interface LocalRuntimesOverview {
  ollama: OllamaDetectionResult;
  lm_studio: LMStudioDetectionResult;
  managed_llama: ManagedLlamaStatus;
  ready_for_judge: boolean;
  recommended_provider?: "ollama" | "lm_studio" | "managed_llama" | null;
  recommended_model?: string | null;
}

export interface ModelDownloadProgress {
  download_id: string;
  model_id: string;
  model_name: string;
  status: "running" | "done" | "cancelled" | "error";
  stage: string;
  downloaded_mb: number;
  total_mb: number;
  percent: number;
  speed_mb_s: number;
  cancelled: boolean;
  error?: string | null;
}

export interface JudgeAsyncJob {
  job_id: string;
  status: "running" | "done" | "cancelled" | "error";
  current: number;
  total: number;
  current_file: string;
  percent: number;
  result?: JudgeReport | null;
  error?: string | null;
}

export interface ExcelColumnSuggestion {
  sheet: string;
  col_letter: string;
  header: string;
  category: EntityCategory;
  sample_count: number;
  sample_values: string[];
  selected: boolean;
}

export interface EntityMapping {
  id: string;
  canonical_text: string;
  aliases: string[];
  category: EntityCategory;
  token: string;
  distinct_alias_tokens: boolean;
  irreversible_mask: string;
}

export interface CustomTerm {
  text: string;
  category: EntityCategory;
  aliases: string[];
}

export interface ProjectSummary {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  entity_count: number;
  custom_term_count: number;
  whitelist_count: number;
}

export interface ScanResult {
  source_type: string;
  source_name: string;
  preview_text: string;
  file_previews?: Record<string, string>;
  findings: ScanFinding[];
  warnings: RiskWarning[];
  excel_sheets: Record<string, string[]>;
  excel_column_suggestions: ExcelColumnSuggestion[];
  scanned_files: string[];
}

export interface SelfCheckHit {
  term: string;
  location: string;
  snippet: string;
}

export interface SelfCheckReport {
  passed: boolean;
  checked_terms: number;
  residual_hits: SelfCheckHit[];
  metadata_clean: boolean;
  metadata_issues: string[];
  warnings: RiskWarning[];
}

export interface MaskApplyResult {
  output_path?: string | null;
  companion_md_path?: string | null;
  audit_report_path?: string | null;
  masked_text?: string | null;
  applied_mappings: EntityMapping[];
  warnings: RiskWarning[];
  self_check: SelfCheckReport;
}

export interface BatchFileOutcome {
  input_path: string;
  output_path: string;
  companion_md_path?: string | null;
  self_check: SelfCheckReport;
  warnings: RiskWarning[];
  error?: string | null;
}

export interface BatchMaskResult {
  output_dir: string;
  total_files: number;
  succeeded_files: number;
  failed_files: number;
  all_self_checks_passed: boolean;
  audit_report_path?: string | null;
  applied_mappings: EntityMapping[];
  outcomes: BatchFileOutcome[];
}

export interface RestoreResult {
  output_path?: string | null;
  restored_text?: string | null;
  replaced_count: number;
  unmatched_tokens: string[];
}

export interface BatchRestoreOutcome {
  input_path: string;
  output_path: string;
  replaced_count: number;
  error?: string | null;
}

export interface BatchRestoreResult {
  output_dir: string;
  total_files: number;
  succeeded_files: number;
  failed_files: number;
  outcomes: BatchRestoreOutcome[];
}

export interface NumericOptions {
  enable_amount_scaling: boolean;
  enable_date_shift: boolean;
  excel_amount_columns: Record<string, string[]>;
}

export interface OllamaModelInfo {
  name: string;
  size_mb: number;
  recommended: boolean;
}

export interface OllamaDetectionResult {
  available: boolean;
  installed?: boolean;
  binary_path?: string | null;
  base_url: string;
  models: OllamaModelInfo[];
}

export interface LLMAuditConfig {
  provider: "ollama" | "openai_compatible";
  base_url: string;
  model: string;
  api_key?: string | null;
  timeout_seconds?: number;
}

export interface EngineHealth {
  status: string;
  version: string;
  l2_ner_available: boolean;
  l2_ner_status: string;
  ocr_available?: boolean;
  ocr_status?: string;
}

export interface BatchScanJob {
  job_id: string;
  status: "running" | "done" | "cancelled" | "error";
  current: number;
  total: number;
  current_file: string;
  percent: number;
  result?: ScanResult | null;
  error?: string | null;
}

export const CATEGORY_META: Record<
  EntityCategory,
  { label: string; tokenPrefix: string; bg: string; text: string; ring: string; highlight: string }
> = {
  COMPANY: {
    label: "公司/机构",
    tokenPrefix: "公司",
    bg: "bg-sky-50",
    text: "text-sky-800",
    ring: "ring-sky-200",
    highlight: "bg-sky-100 text-sky-950 border-b-2 border-sky-500",
  },
  PERSON: {
    label: "人物",
    tokenPrefix: "人物",
    bg: "bg-amber-50",
    text: "text-amber-800",
    ring: "ring-amber-200",
    highlight: "bg-amber-100 text-amber-950 border-b-2 border-amber-500",
  },
  LOCATION: {
    label: "地址/园区",
    tokenPrefix: "地址",
    bg: "bg-emerald-50",
    text: "text-emerald-800",
    ring: "ring-emerald-200",
    highlight: "bg-emerald-100 text-emerald-950 border-b-2 border-emerald-500",
  },
  PHONE: {
    label: "电话",
    tokenPrefix: "电话",
    bg: "bg-violet-50",
    text: "text-violet-800",
    ring: "ring-violet-200",
    highlight: "bg-violet-100 text-violet-950 border-b-2 border-violet-500",
  },
  ID_CARD: {
    label: "身份证",
    tokenPrefix: "证件",
    bg: "bg-rose-50",
    text: "text-rose-800",
    ring: "ring-rose-200",
    highlight: "bg-rose-100 text-rose-950 border-b-2 border-rose-500",
  },
  BANK_CARD: {
    label: "银行账户",
    tokenPrefix: "账户",
    bg: "bg-rose-50",
    text: "text-rose-800",
    ring: "ring-rose-200",
    highlight: "bg-rose-100 text-rose-950 border-b-2 border-rose-500",
  },
  CREDIT_CODE: {
    label: "统一信用代码",
    tokenPrefix: "税号",
    bg: "bg-indigo-50",
    text: "text-indigo-800",
    ring: "ring-indigo-200",
    highlight: "bg-indigo-100 text-indigo-950 border-b-2 border-indigo-500",
  },
  EMAIL: {
    label: "邮箱",
    tokenPrefix: "邮箱",
    bg: "bg-cyan-50",
    text: "text-cyan-800",
    ring: "ring-cyan-200",
    highlight: "bg-cyan-100 text-cyan-950 border-b-2 border-cyan-500",
  },
  CONTRACT_NO: {
    label: "合同/项目号",
    tokenPrefix: "编号",
    bg: "bg-orange-50",
    text: "text-orange-800",
    ring: "ring-orange-200",
    highlight: "bg-orange-100 text-orange-950 border-b-2 border-orange-500",
  },
  IP_ADDR: {
    label: "IP 地址",
    tokenPrefix: "IP",
    bg: "bg-slate-100",
    text: "text-slate-700",
    ring: "ring-slate-300",
    highlight: "bg-slate-200 text-slate-900 border-b-2 border-slate-500",
  },
  LICENSE_PLATE: {
    label: "车牌号",
    tokenPrefix: "车牌",
    bg: "bg-blue-50",
    text: "text-blue-800",
    ring: "ring-blue-200",
    highlight: "bg-blue-100 text-blue-950 border-b-2 border-blue-500",
  },
  PASSPORT: {
    label: "护照号",
    tokenPrefix: "护照",
    bg: "bg-fuchsia-50",
    text: "text-fuchsia-800",
    ring: "ring-fuchsia-200",
    highlight: "bg-fuchsia-100 text-fuchsia-950 border-b-2 border-fuchsia-500",
  },
  SECRET: {
    label: "密钥/口令",
    tokenPrefix: "密钥",
    bg: "bg-red-50",
    text: "text-red-800",
    ring: "ring-red-200",
    highlight: "bg-red-100 text-red-950 border-b-2 border-red-600",
  },
  AMOUNT: {
    label: "金额",
    tokenPrefix: "金额",
    bg: "bg-yellow-50",
    text: "text-yellow-800",
    ring: "ring-yellow-200",
    highlight: "bg-yellow-100 text-yellow-950 border-b-2 border-yellow-500",
  },
  DATE: {
    label: "日期",
    tokenPrefix: "日期",
    bg: "bg-stone-100",
    text: "text-stone-700",
    ring: "ring-stone-300",
    highlight: "bg-stone-200 text-stone-900 border-b-2 border-stone-500",
  },
  CUSTOM: {
    label: "自定义/语义",
    tokenPrefix: "敏感项",
    bg: "bg-teal-50",
    text: "text-teal-800",
    ring: "ring-teal-200",
    highlight: "bg-teal-100 text-teal-950 border-b-2 border-teal-500",
  },
};

export const SOURCE_LABELS: Record<DetectionSource, string> = {
  L1_REGEX: "L1 校验规则",
  L1_BUSINESS: "L1 商业识别",
  L1_DICTIONARY: "项目词库",
  L1_EXCEL_COL: "Excel 列感知",
  L2_NER: "L2 简体 NER",
  L3_LLM: "L3 AI 审计",
  MANUAL: "手动补录",
};

export const PRESET_META: Record<
  ScenarioPreset,
  { label: string; desc: string }
> = {
  business_contract: {
    label: "商务/合同通用",
    desc: "公司/简称、人名、联系方式、证照、合同号全覆盖",
  },
  finance_audit: {
    label: "财务/审计底稿",
    desc: "强化银行流水列感知、账号、关联方与金额比例缩放",
  },
  personal_pii: {
    label: "个人隐私 PII",
    desc: "聚焦自然人姓名、手机号、身份证、银行卡、地址与邮箱",
  },
};
