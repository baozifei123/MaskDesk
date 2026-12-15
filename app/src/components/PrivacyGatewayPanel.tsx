import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Ban,
  Check,
  Copy,
  FolderLock,
  FolderPlus,
  Link2,
  Loader2,
  Lock,
  Power,
  Radio,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  Wifi,
} from "lucide-react";
import { api, isTauriRuntime, pickFolder, writeSystemClipboard } from "../api/client";
import {
  EPHEMERAL_PROJECT_ID,
  EPHEMERAL_PROJECT_NAME,
  type FirewallMode,
  type GatewayConfig,
  type GatewayStatus,
  type GatewayUpstreamTestResult,
  type ProjectSummary,
  type ProxyAuditEntry,
} from "../types/maskdesk";

interface PrivacyGatewayPanelProps {
  projects: ProjectSummary[];
  hudProjectId?: string;
  onGatewayRunningChange?: (running: boolean) => void;
}

export const PrivacyGatewayPanel: React.FC<PrivacyGatewayPanelProps> = ({
  projects,
  hudProjectId,
  onGatewayRunningChange,
}) => {
  const [status, setStatus] = useState<GatewayStatus | null>(null);
  const [audit, setAudit] = useState<ProxyAuditEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [toggling, setToggling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [manualDirInput, setManualDirInput] = useState("");
  const [customUrlDraft, setCustomUrlDraft] = useState("");
  const [portDraft, setPortDraft] = useState("18765");
  const [testingUpstream, setTestingUpstream] = useState(false);
  const [upstreamProbe, setUpstreamProbe] = useState<GatewayUpstreamTestResult | null>(null);
  const [auditFilter, setAuditFilter] = useState<"all" | "blocked" | "proxied" | "error">("all");
  const [auditQuery, setAuditQuery] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const [st, au] = await Promise.all([api.gatewayStatus(), api.gatewayAudit(80)]);
      setStatus(st);
      setAudit(au.entries ?? []);
      setPortDraft(String(st.config.port));
      const activeId = st.config.active_upstream_id;
      const presetDefault =
        st.presets.find((p) => p.id === activeId)?.base_url ?? "https://api.deepseek.com";
      setCustomUrlDraft(st.config.custom_upstream_urls?.[activeId] || presetDefault);
      onGatewayRunningChange?.(st.running);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [onGatewayRunningChange]);

  useEffect(() => {
    void loadAll();
    const timer = window.setInterval(() => {
      void api
        .gatewayAudit(80)
        .then((au) => setAudit(au.entries ?? []))
        .catch(() => {});
    }, 2500);
    return () => window.clearInterval(timer);
  }, [loadAll]);

  const showNotice = useCallback((msg: string) => {
    setNotice(msg);
    window.setTimeout(() => {
      setNotice((cur) => (cur === msg ? null : cur));
    }, 3200);
  }, []);

  const copyText = useCallback(
    async (key: string, text: string) => {
      try {
        await writeSystemClipboard(text);
        setCopiedKey(key);
        setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1600);
      } catch {
        showNotice("复制失败，请手动选中复制");
      }
    },
    [showNotice]
  );

  const saveConfig = useCallback(
    async (patch: Partial<GatewayConfig>, successMsg?: string) => {
      if (!status) return;
      setSaving(true);
      setError(null);
      try {
        const merged: GatewayConfig = { ...status.config, ...patch };
        const next = await api.gatewayUpdateConfig(merged);
        setStatus(next);
        onGatewayRunningChange?.(next.running);
        if (successMsg) showNotice(successMsg);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setSaving(false);
      }
    },
    [status, onGatewayRunningChange, showNotice]
  );

  const handleToggleRunning = async () => {
    if (!status || toggling) return;
    setToggling(true);
    setError(null);
    try {
      const next = status.running ? await api.gatewayStop() : await api.gatewayStart();
      setStatus(next);
      onGatewayRunningChange?.(next.running);
      showNotice(
        next.running
          ? `本机隐私代理与 MCP 已在 127.0.0.1:${next.port} 启动`
          : "本机隐私代理与 MCP 已停止"
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setToggling(false);
    }
  };

  const handleSelectPreset = async (presetId: string) => {
    if (!status) return;
    const presetDefault =
      status.presets.find((p) => p.id === presetId)?.base_url ?? "https://api.deepseek.com";
    const resolvedUrl = status.config.custom_upstream_urls?.[presetId] || presetDefault;
    setCustomUrlDraft(resolvedUrl);
    await saveConfig({ active_upstream_id: presetId }, `默认上游已切换至 ${presetId}`);
  };

  const handleSaveCustomUrl = async () => {
    if (!status) return;
    const cleaned = customUrlDraft.trim().replace(/\/+$/, "");
    if (!cleaned.startsWith("http://") && !cleaned.startsWith("https://")) {
      setError("上游地址必须以 http:// 或 https:// 开头");
      return;
    }
    const activeId = status.config.active_upstream_id;
    const nextMap = { ...status.config.custom_upstream_urls, [activeId]: cleaned };
    await saveConfig({ custom_upstream_urls: nextMap }, "上游 Base URL 已更新");
  };

  const handleTestUpstream = async () => {
    if (!status || testingUpstream) return;
    setTestingUpstream(true);
    setUpstreamProbe(null);
    setError(null);
    try {
      const res = await api.gatewayTestUpstream({
        upstream_id: status.config.active_upstream_id,
        custom_url: customUrlDraft.trim() || null,
      });
      setUpstreamProbe(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setTestingUpstream(false);
    }
  };

  const handleSavePort = async () => {
    const p = Number.parseInt(portDraft, 10);
    if (Number.isNaN(p) || p < 1024 || p > 65535) {
      setError("端口需在 1024 - 65535 之间");
      return;
    }
    await saveConfig({ port: p }, `本机监听端口已更新为 ${p}`);
  };

  const handleAddAllowedDir = async () => {
    if (!status) return;
    let folder: string | null = null;
    if (isTauriRuntime()) {
      folder = await pickFolder();
    } else if (manualDirInput.trim()) {
      folder = manualDirInput.trim();
    }
    if (!folder) return;
    const existing = status.config.mcp_allowed_dirs ?? [];
    if (existing.includes(folder)) {
      showNotice("该目录已在授权白名单中");
      return;
    }
    setManualDirInput("");
    await saveConfig(
      { mcp_allowed_dirs: [...existing, folder] },
      `已授权 MCP 访问目录：${folder}`
    );
  };

  const handleRemoveAllowedDir = async (dir: string) => {
    if (!status) return;
    const nextDirs = (status.config.mcp_allowed_dirs ?? []).filter((d) => d !== dir);
    await saveConfig({ mcp_allowed_dirs: nextDirs }, "已移除 MCP 授权目录");
  };

  const handleAllowEntityPermanently = async (term: string) => {
    try {
      await api.addGlobalWhitelist(term);
      showNotice(`已将「${term}」加入全局白名单，后续代理与剪贴板将永久放行`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const selectedProjectName = useMemo(() => {
    if (!status) return EPHEMERAL_PROJECT_NAME;
    const pid = status.config.default_project_id;
    if (pid === EPHEMERAL_PROJECT_ID) return EPHEMERAL_PROJECT_NAME;
    return projects.find((p) => p.id === pid)?.name ?? EPHEMERAL_PROJECT_NAME;
  }, [status, projects]);

  const mcpHttpConfigJson = useMemo(() => {
    const url = status?.mcp_http_url ?? "http://127.0.0.1:18765/mcp";
    return JSON.stringify(
      {
        mcpServers: {
          maskdesk: {
            type: "http",
            url,
          },
        },
      },
      null,
      2
    );
  }, [status]);

  const totalMasked = useMemo(
    () => audit.reduce((acc, e) => acc + (e.masked_count || 0), 0),
    [audit]
  );
  const totalRestored = useMemo(
    () => audit.reduce((acc, e) => acc + (e.restored_count || 0), 0),
    [audit]
  );

  const filteredAudit = useMemo(() => {
    const q = auditQuery.trim().toLowerCase();
    return audit.filter((entry) => {
      const blocked =
        entry.status === "blocked_multimodal" || entry.status === "blocked_sandbox";
      if (auditFilter === "blocked" && !blocked) return false;
      if (auditFilter === "proxied" && entry.status !== "proxied") return false;
      if (auditFilter === "error" && entry.status !== "error") return false;
      if (!q) return true;
      return (
        entry.project_name.toLowerCase().includes(q) ||
        entry.model.toLowerCase().includes(q) ||
        entry.detail.toLowerCase().includes(q) ||
        entry.masked_entities.some(
          (m) => m.text.toLowerCase().includes(q) || m.token.toLowerCase().includes(q)
        )
      );
    });
  }, [audit, auditFilter, auditQuery]);

  if (loading || !status) {
    return (
      <div className="flex h-full items-center justify-center gap-2 text-xs text-stone-500">
        <Loader2 className="h-4 w-4 animate-spin text-teal-700" />
        正在加载本地隐私代理与 MCP 状态…
      </div>
    );
  }

  const cfg = status.config;
  const pinnedProjectExample =
    cfg.default_project_id !== EPHEMERAL_PROJECT_ID
      ? `http://127.0.0.1:${status.port}/p/${encodeURIComponent(selectedProjectName)}/v1`
      : `http://127.0.0.1:${status.port}/p/某客户项目/v1`;

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-5">
      {/* Section 1: Hero Gateway Toggle & Security Isolation */}
      <section className="rounded-xl border border-teal-200/90 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Radio
                className={`h-4 w-4 ${status.running ? "text-emerald-600" : "text-stone-400"}`}
              />
              <h2 className="text-sm font-bold text-stone-900">
                本机透明隐私代理 & MCP Server（v0.8.0）
              </h2>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                  status.running
                    ? "bg-emerald-100 text-emerald-800"
                    : "bg-stone-100 text-stone-500"
                }`}
              >
                {status.running
                  ? `运行中 · 127.0.0.1:${status.port}`
                  : "已停止（默认关闭）"}
              </span>
            </div>
            <p className="mt-1 text-xs text-stone-500">
              在 <code className="rounded bg-stone-100 px-1 font-mono">127.0.0.1</code> 拦截出站 API 请求，自动按项目词典替换敏感实体，SSE 流式返回时实时拼回原名；独立端口严格隔离管理接口，拒绝跨站 Origin 与非回环 Host，API Key 仅透传绝不落盘。
            </p>
          </div>

          <button
            type="button"
            disabled={toggling}
            onClick={() => void handleToggleRunning()}
            className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-xs font-semibold shadow-xs transition-colors disabled:opacity-60 ${
              status.running
                ? "border border-rose-200 bg-rose-50 text-rose-800 hover:bg-rose-100"
                : "bg-teal-800 text-white hover:bg-teal-900"
            }`}
          >
            {toggling ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Power className="h-4 w-4" />
            )}
            {status.running ? "停止本地隐私网关" : "一键启动本地隐私网关"}
          </button>
        </div>

        {error && (
          <div className="mt-3 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}
        {notice && (
          <div className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-800">
            {notice}
          </div>
        )}

        {/* Core Policy Controls */}
        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-3">
          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold text-stone-800">默认绑定项目</span>
              {hudProjectId && hudProjectId !== cfg.default_project_id && (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() =>
                    void saveConfig(
                      { default_project_id: hudProjectId },
                      "已同步为剪贴板当前激活项目"
                    )
                  }
                  className="inline-flex items-center gap-1 rounded bg-teal-50 px-1.5 py-0.5 text-[10px] font-medium text-teal-800 ring-1 ring-teal-200 hover:bg-teal-100"
                >
                  <Link2 className="h-3 w-3" />
                  同步剪贴板项目
                </button>
              )}
            </div>
            <select
              value={cfg.default_project_id}
              disabled={saving}
              onChange={(e) =>
                void saveConfig({ default_project_id: e.target.value }, "代理默认绑定项目已更新")
              }
              className="mt-2 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-800 outline-none focus:border-teal-600"
            >
              <option value={EPHEMERAL_PROJECT_ID}>⚡ {EPHEMERAL_PROJECT_NAME}</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  📁 {p.name}（{p.entity_count} 实体）
                </option>
              ))}
            </select>
            <p className="mt-1 text-[10px] text-stone-400">
              也可在 Base URL 中用 <code>/p/项目名/v1</code> 为每个客户端固定绑定不同客户。
            </p>
          </div>

          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
            <div className="font-semibold text-stone-800">自动拦截风控档位</div>
            <div className="mt-2 flex gap-1.5">
              {(["smart", "strict"] as FirewallMode[]).map((m) => (
                <button
                  key={m}
                  type="button"
                  disabled={saving}
                  onClick={() =>
                    void saveConfig(
                      { firewall_mode: m },
                      `代理风控已切换为${m === "smart" ? "智能平衡" : "精准词库"}`
                    )
                  }
                  className={`flex-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                    cfg.firewall_mode === m
                      ? "border-teal-700 bg-teal-800 text-white"
                      : "border-stone-300 bg-white text-stone-700 hover:bg-stone-50"
                  }`}
                >
                  {m === "smart" ? "智能平衡" : "精准词库"}
                </button>
              ))}
            </div>
            <p className="mt-1 text-[10px] text-stone-400">
              写代码推荐「精准词库」零误伤；商务合同与问答推荐「智能平衡」。
            </p>
          </div>

          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
            <div className="font-semibold text-stone-800">监听端口（仅 127.0.0.1）</div>
            <div className="mt-2 flex gap-1.5">
              <input
                type="number"
                min={1024}
                max={65535}
                value={portDraft}
                onChange={(e) => setPortDraft(e.target.value)}
                className="w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 font-mono text-xs outline-none focus:border-teal-600"
              />
              <button
                type="button"
                disabled={saving}
                onClick={() => void handleSavePort()}
                className="shrink-0 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-100"
              >
                应用
              </button>
            </div>
          </div>
        </div>

        {/* Red-Team Hardening Toggles */}
        <div className="mt-3 flex flex-wrap gap-4 rounded-lg border border-stone-200 bg-stone-50/50 px-3.5 py-2.5 text-xs">
          <label className="flex cursor-pointer items-center gap-2 font-medium text-stone-800">
            <input
              type="checkbox"
              checked={!cfg.allow_multimodal_passthrough}
              onChange={(e) =>
                void saveConfig(
                  { allow_multimodal_passthrough: !e.target.checked },
                  e.target.checked
                    ? "已启用默认拦截未脱敏图片/附件（推荐）"
                    : "警告：已允许图片/附件直通上游"
                )
              }
              className="h-4 w-4 accent-teal-700"
            />
            <span>默认拦截未脱敏图片与 PDF 附件（防多模态直传穿孔，推荐开启）</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2 font-medium text-stone-800">
            <input
              type="checkbox"
              checked={cfg.preserve_macro_location}
              onChange={(e) =>
                void saveConfig({ preserve_macro_location: e.target.checked })
              }
              className="h-4 w-4 accent-teal-700"
            />
            <span>保留省市级宏观地名背景</span>
          </label>
        </div>
      </section>

      {/* Section 2: Multi-Upstream Routing & Client Quick-Copy */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-900">
              <Terminal className="h-4 w-4 text-teal-700" />
              多上游路由与客户端一键接入（OpenAI + Anthropic 双协议）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              客户端照常填写您自己的云端 API Key（MaskDesk 透传不存储），仅需把 Base URL 指向下方本机地址。
            </p>
          </div>
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-800">
            <Lock className="h-3 w-3" />
            API Key 零落盘
          </span>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          {status.presets.map((p) => {
            const active = cfg.active_upstream_id === p.id;
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => void handleSelectPreset(p.id)}
                className={`rounded-lg border p-2.5 text-left transition-all ${
                  active
                    ? "border-teal-700 bg-teal-50/90 ring-1 ring-teal-700/30"
                    : "border-stone-200 bg-white hover:border-stone-300 hover:bg-stone-50"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate text-xs font-semibold text-stone-900">{p.name}</span>
                  <span className="rounded bg-stone-100 px-1 py-0.5 font-mono text-[9px] text-stone-500 uppercase">
                    {p.protocol}
                  </span>
                </div>
                <div className="mt-1 truncate font-mono text-[10px] text-stone-500">
                  {cfg.custom_upstream_urls?.[p.id] || p.base_url}
                </div>
              </button>
            );
          })}
        </div>

        <div className="mt-3 flex flex-wrap gap-2">
          <input
            type="text"
            value={customUrlDraft}
            onChange={(e) => setCustomUrlDraft(e.target.value)}
            placeholder="自定义当前上游的 Base URL（如 https://api.deepseek.com 或公司内网中转地址）"
            className="min-w-[260px] flex-1 rounded-lg border border-stone-300 px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-600"
          />
          <button
            type="button"
            disabled={testingUpstream}
            onClick={() => void handleTestUpstream()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-teal-200 bg-teal-50 px-3 py-1.5 text-xs font-medium text-teal-900 hover:bg-teal-100 disabled:opacity-60"
          >
            {testingUpstream ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Wifi className="h-3.5 w-3.5" />
            )}
            测试连通性
          </button>
          <button
            type="button"
            disabled={saving}
            onClick={() => void handleSaveCustomUrl()}
            className="rounded-lg bg-stone-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-stone-800"
          >
            保存上游地址
          </button>
        </div>

        {upstreamProbe && (
          <div
            className={`mt-2 flex items-center justify-between rounded-lg border px-3 py-1.5 text-[11px] ${
              upstreamProbe.ok
                ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                : "border-rose-200 bg-rose-50 text-rose-800"
            }`}
          >
            <span>
              {upstreamProbe.ok ? "✓" : "✕"} {upstreamProbe.detail}（HTTP {upstreamProbe.status_code || "无响应"} · {upstreamProbe.latency_ms} ms）
            </span>
            <span className="font-mono text-[10px] opacity-75">{upstreamProbe.url}</span>
          </div>
        )}

        {/* Client Quick Copy Cards */}
        <div className="mt-4 grid grid-cols-1 gap-2.5 lg:grid-cols-3">
          {[
            {
              key: "openai",
              title: "Cherry Studio / Chatbox / Cursor (OpenAI)",
              value: status.openai_base_url,
              hint: `自动跟随「${selectedProjectName}」`,
            },
            {
              key: "pinned",
              title: "按项目固定绑定 URL（多客户并行）",
              value: pinnedProjectExample,
              hint: "不同对话窗口可同时绑定不同客户词库",
            },
            {
              key: "anthropic",
              title: "Claude Code (ANTHROPIC_BASE_URL)",
              value: `http://127.0.0.1:${status.port}/u/anthropic`,
              hint: "原生转发 /v1/messages，SSE 实时还原",
            },
          ].map((card) => (
            <div
              key={card.key}
              className="flex flex-col justify-between rounded-lg border border-stone-200 bg-stone-50/80 p-3"
            >
              <div className="text-[11px] font-semibold text-stone-800">{card.title}</div>
              <div className="mt-1.5 flex items-center justify-between gap-1.5 rounded border border-stone-200 bg-white px-2 py-1 font-mono text-[11px] text-teal-900">
                <span className="truncate select-all">{card.value}</span>
                <button
                  type="button"
                  onClick={() => void copyText(card.key, card.value)}
                  className="shrink-0 rounded p-1 text-stone-500 hover:bg-stone-100 hover:text-teal-800"
                  title="复制地址"
                >
                  {copiedKey === card.key ? (
                    <Check className="h-3.5 w-3.5 text-emerald-600" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
              <div className="mt-1 text-[10px] text-stone-500">{card.hint}</div>
            </div>
          ))}
        </div>
      </section>

      {/* Section 3: Sandboxed Zero-Leak MCP Server */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-900">
              <FolderLock className="h-4 w-4 text-teal-700" />
              安全读写代理型 MCP Server（防提示词注入沙箱）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              提供 <code className="rounded bg-stone-100 px-1">mask_read_file</code>（本地解析 Word/Excel/PDF 脱敏后吐给 Agent）、<code className="rounded bg-stone-100 px-1">restore_write_file</code>（本地还原真名写盘）、<code className="rounded bg-stone-100 px-1">mask_text</code>、<code className="rounded bg-stone-100 px-1">restore_text</code>、<code className="rounded bg-stone-100 px-1">list_projects</code>。
            </p>
          </div>
          <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs font-medium text-stone-800">
            <input
              type="checkbox"
              checked={cfg.mcp_enabled}
              onChange={(e) =>
                void saveConfig(
                  { mcp_enabled: e.target.checked },
                  e.target.checked ? "MCP Server 已启用" : "MCP Server 已停用"
                )
              }
              className="h-4 w-4 accent-teal-700"
            />
            <span>启用 /mcp 端点</span>
          </label>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* Sandbox Directory Whitelist */}
          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-stone-800">
                授权工作目录白名单（必须显式添加）
              </span>
              {isTauriRuntime() && (
                <button
                  type="button"
                  onClick={() => void handleAddAllowedDir()}
                  className="inline-flex items-center gap-1 rounded-lg bg-teal-800 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-teal-900"
                >
                  <FolderPlus className="h-3.5 w-3.5" />
                  添加授权目录
                </button>
              )}
            </div>

            {!isTauriRuntime() && (
              <div className="mt-2 flex gap-1.5">
                <input
                  type="text"
                  value={manualDirInput}
                  onChange={(e) => setManualDirInput(e.target.value)}
                  placeholder="输入允许 MCP 读写的工作目录路径…"
                  className="flex-1 rounded-lg border border-stone-300 bg-white px-2.5 py-1 text-xs"
                />
                <button
                  type="button"
                  onClick={() => void handleAddAllowedDir()}
                  className="rounded-lg bg-teal-800 px-2.5 py-1 text-xs font-medium text-white"
                >
                  添加
                </button>
              </div>
            )}

            <div className="mt-2.5 space-y-1.5">
              {(cfg.mcp_allowed_dirs ?? []).length === 0 ? (
                <div className="rounded-lg border border-dashed border-amber-300 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900">
                  尚未配置授权目录。为防止提示词注入越权读取，未添加目录前 <code>mask_read_file</code> 与 <code>restore_write_file</code> 默认全部拒绝。
                </div>
              ) : (
                cfg.mcp_allowed_dirs.map((dir) => (
                  <div
                    key={dir}
                    className="flex items-center justify-between gap-2 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 font-mono text-[11px] text-stone-700"
                  >
                    <span className="truncate">{dir}</span>
                    <button
                      type="button"
                      onClick={() => void handleRemoveAllowedDir(dir)}
                      className="rounded p-1 text-stone-400 hover:bg-rose-50 hover:text-rose-600"
                      title="移出授权白名单"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>

            <div className="mt-2.5 space-y-1.5 rounded-lg border border-stone-200 bg-white px-2.5 py-2 text-[11px]">
              <label className="flex cursor-pointer items-center gap-2 text-stone-700">
                <input
                  type="checkbox"
                  checked={Boolean(cfg.mcp_expose_project_names)}
                  onChange={(e) =>
                    void saveConfig(
                      { mcp_expose_project_names: e.target.checked },
                      e.target.checked
                        ? "已允许 MCP list_projects 返回真实项目名称"
                        : "已启用 MCP 项目名称匿名化（推荐）"
                    )
                  }
                  className="h-3.5 w-3.5 accent-teal-700"
                />
                <span>允许向 MCP 暴露真实项目名称（默认关闭，以防向云端泄露客户名单）</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-stone-700">
                <input
                  type="checkbox"
                  checked={Boolean(cfg.mcp_allow_restore_text)}
                  onChange={(e) =>
                    void saveConfig(
                      { mcp_allow_restore_text: e.target.checked },
                      e.target.checked
                        ? "已开启 MCP restore_text（仅建议搭配本地离线模型使用）"
                        : "已关闭 MCP restore_text（推荐，仅允许本地还原写盘）"
                    )
                  }
                  className="h-3.5 w-3.5 accent-teal-700"
                />
                <span>允许 MCP restore_text 返回明文（默认关闭，仅限本地离线模型；云端请用 restore_write_file）</span>
              </label>
            </div>

            <div className="mt-2.5 flex items-start gap-1.5 text-[10px] text-stone-500">
              <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
              <span>
                硬编码安全护栏：永不读取 <code>.ssh / .env / 密钥库 / 浏览器凭据</code>；拦截 Windows NTFS 备用数据流；永不写入 <code>.exe / .bat / .ps1 / .py</code> 等可执行后缀；默认输出 <code>_restored</code> 新文件。
              </span>
            </div>
          </div>

          {/* One-Click MCP Config Copy */}
          <div className="flex flex-col justify-between rounded-lg border border-stone-200 bg-stone-50/70 p-3.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-stone-800">
                Claude Code / Cursor / Cherry Studio 接入配置
              </span>
              <button
                type="button"
                onClick={() => void copyText("mcp_json", mcpHttpConfigJson)}
                className="inline-flex items-center gap-1 rounded-lg border border-stone-300 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100"
              >
                {copiedKey === "mcp_json" ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                复制 JSON
              </button>
            </div>
            <pre className="mt-2 overflow-x-auto rounded-lg border border-stone-200 bg-stone-900 p-3 font-mono text-[11px] leading-4 text-teal-100 select-all">
              {mcpHttpConfigJson}
            </pre>
            <div className="mt-2 text-[10px] text-stone-500">
              Streamable HTTP 端点：<code className="font-mono text-stone-700">{status.mcp_http_url}</code>（仅 stdio 宿主可使用 <code>maskdesk-engine.exe --mcp-stdio</code> 桥接）。
            </div>
          </div>
        </div>
      </section>

      {/* Section 4: Real-Time Privacy Interception Audit Feed */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-900">
              <Activity className="h-4 w-4 text-teal-700" />
              实时隐私拦截流水（仅内存展示 · 不落盘）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              本会话累计拦截出站敏感词 <strong>{totalMasked}</strong> 处 · 自动流式/本地还原 <strong>{totalRestored}</strong> 处。发现误脱词条可直接点 <code>⊘</code> 永久放行。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void loadAll()}
              className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-xs text-stone-600 hover:bg-stone-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              刷新
            </button>
            <button
              type="button"
              onClick={async () => {
                await api.gatewayAuditClear();
                setAudit([]);
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-xs text-stone-600 hover:bg-rose-50 hover:text-rose-700"
            >
              <Trash2 className="h-3.5 w-3.5" />
              清空流水
            </button>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex rounded-lg border border-stone-200 bg-stone-50 p-0.5 text-[11px]">
            {(
              [
                ["all", "全部"],
                ["blocked", "已拦截"],
                ["proxied", "已代理"],
                ["error", "异常"],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setAuditFilter(k)}
                className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                  auditFilter === k
                    ? "bg-white text-teal-900 shadow-xs"
                    : "text-stone-500 hover:text-stone-800"
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-stone-400" />
            <input
              type="text"
              value={auditQuery}
              onChange={(e) => setAuditQuery(e.target.value)}
              placeholder="筛选模型 / 项目 / 实体词…"
              className="w-56 rounded-lg border border-stone-200 bg-white py-1 pr-2.5 pl-7 text-xs outline-none focus:border-teal-600"
            />
          </div>
        </div>

        <div className="mt-3 space-y-2">
          {filteredAudit.length === 0 ? (
            <div className="rounded-lg border border-dashed border-stone-200 bg-stone-50 py-8 text-center text-xs text-stone-400">
              {audit.length === 0
                ? "暂无拦截记录。开启网关并在 Cherry Studio / Cursor / Claude Code 发起一次请求，这里会实时展示敏感实体拦截与还原记录。"
                : "当前筛选条件下暂无匹配的拦截流水。"}
            </div>
          ) : (
            filteredAudit.map((entry) => {
              const blocked =
                entry.status === "blocked_multimodal" || entry.status === "blocked_sandbox";
              const isErr = entry.status === "error";
              return (
                <div
                  key={entry.id}
                  className={`rounded-lg border p-3 text-xs ${
                    blocked
                      ? "border-amber-300 bg-amber-50/60"
                      : isErr
                        ? "border-rose-200 bg-rose-50/50"
                        : "border-stone-200 bg-stone-50/50"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase ${
                          entry.protocol === "mcp"
                            ? "bg-indigo-100 text-indigo-800"
                            : entry.protocol === "anthropic"
                              ? "bg-amber-100 text-amber-900"
                              : "bg-teal-100 text-teal-900"
                        }`}
                      >
                        {entry.protocol}
                      </span>
                      <span className="rounded bg-white px-1.5 py-0.5 text-[11px] font-medium text-stone-700 ring-1 ring-stone-200">
                        {entry.project_name}
                      </span>
                      {entry.model && (
                        <span className="font-mono text-[11px] text-stone-600">
                          {entry.model}
                        </span>
                      )}
                      {blocked && (
                        <span className="inline-flex items-center gap-1 rounded bg-amber-200/80 px-1.5 py-0.5 text-[10px] font-semibold text-amber-950">
                          <ShieldAlert className="h-3 w-3" />
                          已拦截
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2 text-[11px] text-stone-500">
                      <span className="text-teal-800 font-medium">
                        脱敏 {entry.masked_count}
                      </span>
                      <span>·</span>
                      <span className="text-emerald-800 font-medium">
                        还原 {entry.restored_count}
                      </span>
                      <span>·</span>
                      <span className="font-mono">{entry.latency_ms}ms</span>
                      <span>·</span>
                      <span className="font-mono">
                        {new Date(entry.timestamp).toLocaleTimeString()}
                      </span>
                    </div>
                  </div>

                  {entry.detail && (
                    <div className="mt-1 text-[11px] text-stone-600">{entry.detail}</div>
                  )}

                  {entry.masked_entities.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {entry.masked_entities.map((ent, idx) => (
                        <span
                          key={`${entry.id}-${idx}`}
                          className="inline-flex items-center gap-1 rounded-md border border-teal-200 bg-white px-2 py-0.5 text-[11px] text-stone-700"
                        >
                          <span className="max-w-[160px] truncate font-medium">{ent.text}</span>
                          <span className="text-stone-400">→</span>
                          <span className="font-mono font-semibold text-teal-800">{ent.token}</span>
                          <button
                            type="button"
                            title={`永久放行「${ent.text}」`}
                            onClick={() => void handleAllowEntityPermanently(ent.text)}
                            className="ml-0.5 rounded p-0.5 text-stone-400 hover:bg-stone-100 hover:text-rose-600"
                          >
                            <Ban className="h-3 w-3" />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </section>
    </div>
  );
};
