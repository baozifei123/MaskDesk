import type {
  BatchMaskResult,
  BatchRestoreResult,
  BatchScanJob,
  CustomTerm,
  EngineHealth,
  EntityCategory,
  EntityMapping,
  EphemeralStats,
  FirewallMaskResult,
  FirewallMode,
  FirewallRestoreResult,
  FirewallRuntimeState,
  FirewallScanResult,
  GatewayConfig,
  GatewayStatus,
  GatewayUpstreamTestResult,
  ImageMaskStyle,
  ProxyAuditEntry,
  ToastPayload,
  JudgeAsyncJob,
  JudgeReport,
  LLMAuditConfig,
  LocalModelCatalogItem,
  LocalRuntimesOverview,
  ManualRedactionBox,
  MaskApplyResult,
  MaskMode,
  ModelDownloadProgress,
  NumericOptions,
  OllamaDetectionResult,
  ProjectSummary,
  RestoreResult,
  ScanFinding,
  ScanResult,
  ScenarioPreset,
} from "../types/maskdesk";

interface EngineConnection {
  baseUrl: string;
  token: string;
  startupError?: string | null;
}

let cachedConn: EngineConnection | null = null;

export function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

async function resolveConnection(): Promise<EngineConnection> {
  if (cachedConn) return cachedConn;

  if (isTauriRuntime()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      const info = await invoke<{
        host: string;
        port: number;
        token: string;
        error?: string | null;
      }>("get_engine_info");
      if (info.error) {
        throw new Error(info.error);
      }
      cachedConn = {
        baseUrl: `http://${info.host}:${info.port}`,
        token: info.token || "",
        startupError: null,
      };
      return cachedConn;
    } catch (err) {
      if (err instanceof Error && err.message) {
        throw err;
      }
    }
  }

  cachedConn = {
    baseUrl: import.meta.env.VITE_ENGINE_URL || "http://127.0.0.1:8765",
    token: import.meta.env.VITE_ENGINE_TOKEN || "",
  };
  return cachedConn;
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const conn = await resolveConnection();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init?.headers as Record<string, string> | undefined),
  };
  if (conn.token) {
    headers["X-MaskDesk-Token"] = conn.token;
  }

  const resp = await fetch(`${conn.baseUrl}${path}`, {
    ...init,
    headers,
  });

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (data?.detail) detail = String(data.detail);
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export async function pickOpenFile(
  filters?: { name: string; extensions: string[] }[]
): Promise<string | null> {
  if (!isTauriRuntime()) return null;
  const { open } = await import("@tauri-apps/plugin-dialog");
  const selected = await open({
    multiple: false,
    directory: false,
    filters: filters ?? [
      { name: "支持脱敏的文档", extensions: ["docx", "xlsx", "pptx", "pdf", "md", "txt"] },
    ],
  });
  return typeof selected === "string" ? selected : null;
}

export async function pickOpenFiles(
  filters?: { name: string; extensions: string[] }[]
): Promise<string[]> {
  if (!isTauriRuntime()) return [];
  const { open } = await import("@tauri-apps/plugin-dialog");
  const selected = await open({
    multiple: true,
    directory: false,
    filters: filters ?? [
      {
        name: "支持脱敏的文档与图片",
        extensions: ["docx", "xlsx", "pptx", "pdf", "png", "jpg", "jpeg", "bmp", "webp", "md", "txt"],
      },
    ],
  });
  if (Array.isArray(selected)) return selected;
  if (typeof selected === "string") return [selected];
  return [];
}

export async function readSystemClipboard(): Promise<string> {
  if (isTauriRuntime()) {
    const { readText } = await import("@tauri-apps/plugin-clipboard-manager");
    return (await readText()) ?? "";
  }
  return (await navigator.clipboard.readText()) ?? "";
}

export async function writeSystemClipboard(text: string): Promise<void> {
  if (isTauriRuntime()) {
    const { writeText } = await import("@tauri-apps/plugin-clipboard-manager");
    await writeText(text);
    return;
  }
  await navigator.clipboard.writeText(text);
}

export async function takeInitialOpenFiles(): Promise<string[]> {
  if (!isTauriRuntime()) return [];
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string[]>("take_initial_open_files");
  } catch {
    return [];
  }
}

export async function quitDesktopApp(): Promise<void> {
  if (!isTauriRuntime()) return;
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("quit_app");
}

export async function setQuitOnClose(quitOnClose: boolean): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("set_quit_on_close", { quitOnClose });
  } catch {
    // ignore outside tauri
  }
}

export async function getFirewallRuntimeState(): Promise<FirewallRuntimeState | null> {
  if (!isTauriRuntime()) return null;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<FirewallRuntimeState>("get_firewall_state");
  } catch {
    return null;
  }
}

export async function updateFirewallRuntimeState(next: FirewallRuntimeState): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("update_firewall_state", { next });
  } catch {
    // ignore outside tauri
  }
}

export async function hideHudAndRestoreFocus(): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("hide_hud_and_restore_focus");
  } catch {
    // ignore outside tauri
  }
}

export async function openMainWindow(): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("open_main_window_cmd");
  } catch {
    // ignore
  }
}

export async function showNativeToast(
  projectLabel: string,
  message: string,
  kind: "success" | "info" | "warn" = "success"
): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("show_native_toast", { projectLabel, message, kind });
  } catch {
    // ignore
  }
}

export async function getLatestToast(): Promise<ToastPayload | null> {
  if (!isTauriRuntime()) return null;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<ToastPayload | null>("get_latest_toast");
  } catch {
    return null;
  }
}

export async function openInExplorer(path: string): Promise<void> {
  if (!isTauriRuntime() || !path) return;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("open_in_explorer", { path });
  } catch {
    // ignore outside tauri
  }
}

export async function pickFolder(): Promise<string | null> {
  if (!isTauriRuntime()) return null;
  const { open } = await import("@tauri-apps/plugin-dialog");
  const selected = await open({
    multiple: false,
    directory: true,
  });
  return typeof selected === "string" ? selected : null;
}

export async function pickSaveFile(
  defaultPath?: string,
  filters?: { name: string; extensions: string[] }[]
): Promise<string | null> {
  if (!isTauriRuntime()) return null;
  const { save } = await import("@tauri-apps/plugin-dialog");
  const selected = await save({
    defaultPath,
    filters,
  });
  return typeof selected === "string" ? selected : null;
}

export const api = {
  health: () => apiFetch<EngineHealth>("/api/health"),

  maintenanceStats: () =>
    apiFetch<{ rss_mb: number; active_jobs: number; cached_jobs: number }>(
      "/api/maintenance/stats"
    ),

  trimMemory: () =>
    apiFetch<{ trimmed: boolean; rss_mb: number }>("/api/maintenance/trim", {
      method: "POST",
    }),

  detectOllama: (baseUrl = "http://127.0.0.1:11434") =>
    apiFetch<OllamaDetectionResult>(
      `/api/llm/detect-ollama?base_url=${encodeURIComponent(baseUrl)}`
    ),

  startOllama: (baseUrl = "http://127.0.0.1:11434") =>
    apiFetch<OllamaDetectionResult>(
      `/api/llm/start-ollama?base_url=${encodeURIComponent(baseUrl)}`,
      { method: "POST" }
    ),

  getLocalRuntimes: (ollamaUrl = "http://127.0.0.1:11434") =>
    apiFetch<LocalRuntimesOverview>(
      `/api/llm/runtimes?ollama_url=${encodeURIComponent(ollamaUrl)}`
    ),

  startDownloadModel: (modelId: string) =>
    apiFetch<ModelDownloadProgress>("/api/llm/models/download", {
      method: "POST",
      body: JSON.stringify({ model_id: modelId }),
    }),

  getDownloadProgress: (dlId: string) =>
    apiFetch<ModelDownloadProgress>(`/api/llm/models/download/${encodeURIComponent(dlId)}`),

  cancelDownload: (dlId: string) =>
    apiFetch<{ cancelled: boolean }>(
      `/api/llm/models/download/${encodeURIComponent(dlId)}/cancel`,
      { method: "POST" }
    ),

  importLocalGguf: (filePath: string) =>
    apiFetch<LocalModelCatalogItem>("/api/llm/models/import", {
      method: "POST",
      body: JSON.stringify({ file_path: filePath }),
    }),

  deleteLocalModel: (modelId: string) =>
    apiFetch<{ deleted: boolean }>(
      `/api/llm/models/${encodeURIComponent(modelId)}`,
      { method: "DELETE" }
    ),

  stopManagedLlama: () =>
    apiFetch<{ stopped: boolean }>("/api/llm/managed/stop", { method: "POST" }),

  judgeFindings: (
    projectId: string,
    payload: {
      findings: ScanFinding[];
      llm_config?: LLMAuditConfig | null;
      managed_model_id?: string | null;
    }
  ) =>
    apiFetch<JudgeReport>(`/api/projects/${projectId}/judge`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  judgeFindingsAsync: (
    projectId: string,
    payload: {
      findings: ScanFinding[];
      llm_config?: LLMAuditConfig | null;
      managed_model_id?: string | null;
      keep_threshold?: number;
      uncheck_threshold?: number;
      reject_threshold?: number;
    }
  ) =>
    apiFetch<{ job_id: string; model: string; provider: string }>(
      `/api/projects/${projectId}/judge-async`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),

  getJudgeJobStatus: (jobId: string) =>
    apiFetch<JudgeAsyncJob>(`/api/jobs/${jobId}`),

  listProjects: () => apiFetch<ProjectSummary[]>("/api/projects"),

  createProject: (name: string) =>
    apiFetch<ProjectSummary>("/api/projects", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),

  wipeProject: (projectId: string) =>
    apiFetch<{ wiped: boolean }>(`/api/projects/${projectId}`, {
      method: "DELETE",
    }),

  listEntities: (projectId: string) =>
    apiFetch<EntityMapping[]>(`/api/projects/${projectId}/entities`),

  deleteEntity: (projectId: string, entityId: string) =>
    apiFetch<{ deleted: boolean }>(
      `/api/projects/${projectId}/entities/${encodeURIComponent(entityId)}`,
      { method: "DELETE" }
    ),

  getPreviewPageMeta: (filePath: string) =>
    apiFetch<{ pages: number; is_visual: boolean; kind: string }>(
      `/api/preview/page-meta?file_path=${encodeURIComponent(filePath)}`
    ),

  fetchPreviewPageImage: async (
    filePath: string,
    page = 1
  ): Promise<{ blobUrl: string; totalPages: number }> => {
    const conn = await resolveConnection();
    const headers: Record<string, string> = {};
    if (conn.token) headers["X-MaskDesk-Token"] = conn.token;
    const resp = await fetch(
      `${conn.baseUrl}/api/preview/page-image?file_path=${encodeURIComponent(filePath)}&page=${page}`,
      { headers }
    );
    if (!resp.ok) {
      throw new Error(`加载预览页失败 (HTTP ${resp.status})`);
    }
    const totalPages = Number(resp.headers.get("X-Total-Pages") || "1") || 1;
    const blob = await resp.blob();
    return { blobUrl: URL.createObjectURL(blob), totalPages };
  },

  mergeEntities: (projectId: string, primaryId: string, secondaryId: string) =>
    apiFetch<EntityMapping>(`/api/projects/${projectId}/entities/merge`, {
      method: "POST",
      body: JSON.stringify({ primary_id: primaryId, secondary_id: secondaryId }),
    }),

  getGlossary: (projectId: string) =>
    apiFetch<{ custom_terms: CustomTerm[]; whitelist: string[] }>(
      `/api/projects/${projectId}/glossary`
    ),

  addCustomTerm: (
    projectId: string,
    text: string,
    category: EntityCategory,
    aliases: string[] = []
  ) =>
    apiFetch<CustomTerm>(`/api/projects/${projectId}/custom-terms`, {
      method: "POST",
      body: JSON.stringify({ text, category, aliases }),
    }),

  removeCustomTerm: (projectId: string, text: string) =>
    apiFetch<{ removed: string }>(
      `/api/projects/${projectId}/custom-terms?text=${encodeURIComponent(text)}`,
      { method: "DELETE" }
    ),

  addWhitelist: (projectId: string, text: string) =>
    apiFetch<{ added: string }>(`/api/projects/${projectId}/whitelist`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),

  addWhitelistBatch: (projectId: string, texts: string[]) =>
    apiFetch<{ added_count: number }>(`/api/projects/${projectId}/whitelist/batch`, {
      method: "POST",
      body: JSON.stringify({ texts }),
    }),

  removeWhitelist: (projectId: string, text: string) =>
    apiFetch<{ removed: string }>(
      `/api/projects/${projectId}/whitelist?text=${encodeURIComponent(text)}`,
      { method: "DELETE" }
    ),

  exportGlossary: (projectId: string, password: string) =>
    apiFetch<{ bundle_json: string }>(`/api/projects/${projectId}/glossary/export`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),

  importGlossary: (projectId: string, bundleJson: string, password: string) =>
    apiFetch<{ custom_terms: number; whitelist_terms: number }>(
      `/api/projects/${projectId}/glossary/import`,
      {
        method: "POST",
        body: JSON.stringify({ bundle_json: bundleJson, password }),
      }
    ),

  importGlossarySpreadsheet: (
    projectId: string,
    filePath: string,
    target: "custom_terms" | "whitelist"
  ) =>
    apiFetch<{ target: string; imported_count: number }>(
      `/api/projects/${projectId}/glossary/import-spreadsheet`,
      {
        method: "POST",
        body: JSON.stringify({ file_path: filePath, target }),
      }
    ),

  scanText: (
    projectId: string,
    payload: {
      text: string;
      source_name?: string;
      enable_l2: boolean;
      enable_l3: boolean;
      preset?: ScenarioPreset | null;
      llm_config?: LLMAuditConfig | null;
    },
    signal?: AbortSignal
  ) =>
    apiFetch<ScanResult>(`/api/projects/${projectId}/scan/text`, {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    }),

  scanFile: (
    projectId: string,
    payload: {
      file_path: string;
      enable_l2: boolean;
      enable_l3: boolean;
      preset?: ScenarioPreset | null;
      llm_config?: LLMAuditConfig | null;
    }
  ) =>
    apiFetch<ScanResult>(`/api/projects/${projectId}/scan/file`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  scanBatch: (
    projectId: string,
    payload: {
      file_paths: string[];
      enable_l2: boolean;
      enable_l3: boolean;
      enable_ocr?: boolean;
      preset?: ScenarioPreset | null;
      llm_config?: LLMAuditConfig | null;
    }
  ) =>
    apiFetch<ScanResult>(`/api/projects/${projectId}/scan/batch`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  scanBatchAsync: (
    projectId: string,
    payload: {
      file_paths: string[];
      enable_l2: boolean;
      enable_l3: boolean;
      enable_ocr?: boolean;
      preset?: ScenarioPreset | null;
      llm_config?: LLMAuditConfig | null;
    }
  ) =>
    apiFetch<{ job_id: string }>(`/api/projects/${projectId}/scan/batch-async`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getJobStatus: (jobId: string) => apiFetch<BatchScanJob>(`/api/jobs/${jobId}`),

  cancelJob: (jobId: string) =>
    apiFetch<{ cancelled: boolean }>(`/api/jobs/${jobId}/cancel`, {
      method: "POST",
    }),

  maskText: (
    projectId: string,
    payload: {
      text: string;
      findings: ScanFinding[];
      mode: MaskMode;
      distinct_alias_tokens: boolean;
      numeric_options?: NumericOptions | null;
    }
  ) =>
    apiFetch<MaskApplyResult>(`/api/projects/${projectId}/mask/text`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  maskFile: (
    projectId: string,
    payload: {
      input_path: string;
      output_path: string;
      findings: ScanFinding[];
      mode: MaskMode;
      distinct_alias_tokens: boolean;
      numeric_options?: NumericOptions | null;
      pdf_output_format?: string;
      export_companion_md?: boolean;
      generate_audit_report?: boolean;
      used_l3_llm?: boolean;
      llm_model?: string | null;
      image_mask_style?: ImageMaskStyle;
      enable_ocr?: boolean;
      manual_boxes?: ManualRedactionBox[];
    }
  ) =>
    apiFetch<MaskApplyResult>(`/api/projects/${projectId}/mask/file`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  maskBatch: (
    projectId: string,
    payload: {
      input_paths: string[];
      output_dir: string;
      findings: ScanFinding[];
      mode: MaskMode;
      distinct_alias_tokens: boolean;
      numeric_options?: NumericOptions | null;
      pdf_output_format?: string;
      export_companion_md?: boolean;
      generate_audit_report?: boolean;
      used_l3_llm?: boolean;
      llm_model?: string | null;
      image_mask_style?: ImageMaskStyle;
      enable_ocr?: boolean;
      manual_boxes?: ManualRedactionBox[];
    }
  ) =>
    apiFetch<BatchMaskResult>(`/api/projects/${projectId}/mask/batch`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  restoreText: (
    projectId: string,
    payload: { text: string; reverse_amounts: boolean; reverse_dates: boolean }
  ) =>
    apiFetch<RestoreResult>(`/api/projects/${projectId}/restore/text`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  restoreFile: (
    projectId: string,
    payload: {
      input_path: string;
      output_path: string;
      reverse_amounts: boolean;
      reverse_dates: boolean;
      excel_amount_columns?: Record<string, string[]> | null;
    }
  ) =>
    apiFetch<RestoreResult>(`/api/projects/${projectId}/restore/file`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  restoreBatch: (
    projectId: string,
    payload: {
      input_paths: string[];
      output_dir: string;
      reverse_amounts: boolean;
      reverse_dates: boolean;
    }
  ) =>
    apiFetch<BatchRestoreResult>(`/api/projects/${projectId}/restore/batch`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // ---- v0.7.0 High-Frequency Firewall & Global Whitelist APIs ----
  firewallScan: (payload: {
    project_id: string;
    text: string;
    firewall_mode: FirewallMode;
    preserve_macro_location: boolean;
  }) =>
    apiFetch<FirewallScanResult>("/api/firewall/scan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  firewallMask: (payload: {
    project_id: string;
    text: string;
    findings: ScanFinding[];
    mode?: MaskMode;
    scale_tsv_amounts?: boolean;
  }) =>
    apiFetch<FirewallMaskResult>("/api/firewall/mask", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  firewallSilentMask: (payload: {
    project_id: string;
    text: string;
    firewall_mode: FirewallMode;
    preserve_macro_location: boolean;
    mode?: MaskMode;
    scale_tsv_amounts?: boolean;
  }) =>
    apiFetch<FirewallMaskResult>("/api/firewall/silent-mask", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  firewallRestore: (payload: { project_id: string; text: string }) =>
    apiFetch<FirewallRestoreResult>("/api/firewall/restore", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  ephemeralStats: () => apiFetch<EphemeralStats>("/api/firewall/ephemeral/stats"),

  ephemeralClear: () =>
    apiFetch<{ cleared: number }>("/api/firewall/ephemeral/clear", { method: "POST" }),

  getGlobalWhitelist: () => apiFetch<{ items: string[] }>("/api/global-whitelist"),

  addGlobalWhitelist: (text: string) =>
    apiFetch<{ items: string[] }>("/api/global-whitelist", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),

  removeGlobalWhitelist: (text: string) =>
    apiFetch<{ items: string[] }>(
      `/api/global-whitelist?text=${encodeURIComponent(text)}`,
      { method: "DELETE" }
    ),

  // ---- v0.8.0 Local AI Privacy Gateway & MCP APIs ----
  gatewayStatus: () => apiFetch<GatewayStatus>("/api/gateway/status"),

  gatewayUpdateConfig: (cfg: GatewayConfig) =>
    apiFetch<GatewayStatus>("/api/gateway/config", {
      method: "POST",
      body: JSON.stringify(cfg),
    }),

  gatewayStart: () =>
    apiFetch<GatewayStatus>("/api/gateway/start", { method: "POST" }),

  gatewayStop: () =>
    apiFetch<GatewayStatus>("/api/gateway/stop", { method: "POST" }),

  gatewayAudit: (limit = 80) =>
    apiFetch<{ entries: ProxyAuditEntry[] }>(`/api/gateway/audit?limit=${limit}`),

  gatewayAuditClear: () =>
    apiFetch<{ cleared: number }>("/api/gateway/audit/clear", { method: "POST" }),

  gatewayTestUpstream: (payload: { upstream_id?: string | null; custom_url?: string | null }) =>
    apiFetch<GatewayUpstreamTestResult>("/api/gateway/test-upstream", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
