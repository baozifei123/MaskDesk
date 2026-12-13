import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Ban,
  Cpu,
  Flame,
  Gauge,
  Lock,
  Plus,
  Power,
  RefreshCw,
  Server,
  ShieldCheck,
  Sparkles,
  Trash2,
  Zap,
} from "lucide-react";
import { api, isTauriRuntime, quitDesktopApp } from "../api/client";
import {
  EPHEMERAL_PROJECT_ID,
  EPHEMERAL_PROJECT_NAME,
  type EngineHealth,
  type EphemeralStats,
  type FirewallMode,
  type LLMAuditConfig,
  type LocalRuntimesOverview,
  type OllamaDetectionResult,
  type ProjectSummary,
} from "../types/maskdesk";
import { LocalModelManagerPanel } from "./LocalModelManagerModal";

interface SettingsPanelProps {
  health: EngineHealth | null;
  ollama: OllamaDetectionResult | null;
  llmConfig: LLMAuditConfig | null;
  projects: ProjectSummary[];
  hudProjectId: string;
  firewallMode: FirewallMode;
  silentMode: boolean;
  preserveMacroLocation: boolean;
  quitOnClose: boolean;
  enableL3FullScan: boolean;
  selectedJudgeTarget: string;
  onSelectHudProjectId: (pid: string) => void;
  onSelectFirewallMode: (mode: FirewallMode) => void;
  onToggleSilentMode: (val: boolean) => void;
  onTogglePreserveMacroLocation: (val: boolean) => void;
  onSelectJudgeTarget: (target: string) => void;
  onToggleEnableL3FullScan: (val: boolean) => void;
  onToggleQuitOnClose: (val: boolean) => void;
  onRefreshOllama: () => Promise<void>;
  onStartOllama?: () => Promise<void>;
  onSaveLlmConfig: (cfg: LLMAuditConfig | null) => void;
}

export const SettingsPanel: React.FC<SettingsPanelProps> = ({
  health,
  ollama,
  llmConfig,
  projects,
  hudProjectId,
  firewallMode,
  silentMode,
  preserveMacroLocation,
  quitOnClose,
  enableL3FullScan,
  selectedJudgeTarget,
  onSelectHudProjectId,
  onSelectFirewallMode,
  onToggleSilentMode,
  onTogglePreserveMacroLocation,
  onSelectJudgeTarget,
  onToggleEnableL3FullScan,
  onToggleQuitOnClose,
  onRefreshOllama,
  onStartOllama,
  onSaveLlmConfig,
}) => {
  const [probing, setProbing] = useState(false);
  const [startingOllama, setStartingOllama] = useState(false);
  const [rssMb, setRssMb] = useState<number | null>(null);
  const [trimming, setTrimming] = useState(false);
  const [trimNotice, setTrimNotice] = useState<string | null>(null);
  const [runtimes, setRuntimes] = useState<LocalRuntimesOverview | null>(null);
  const [ephemeralStats, setEphemeralStats] = useState<EphemeralStats | null>(null);
  const [globalWhitelist, setGlobalWhitelist] = useState<string[]>([]);
  const [newWlTerm, setNewWlTerm] = useState("");
  const [fwNotice, setFwNotice] = useState<string | null>(null);

  const loadRuntimes = useCallback(async () => {
    try {
      const ov = await api.getLocalRuntimes();
      setRuntimes(ov);
    } catch {
      // ignore
    }
  }, []);

  const loadFirewallMeta = useCallback(async () => {
    try {
      const [ep, wl] = await Promise.all([
        api.ephemeralStats(),
        api.getGlobalWhitelist(),
      ]);
      setEphemeralStats(ep);
      setGlobalWhitelist(wl.items ?? []);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    void api
      .maintenanceStats()
      .then((s) => setRssMb(s.rss_mb))
      .catch(() => {});
    void loadRuntimes();
    void loadFirewallMeta();
  }, [loadRuntimes, loadFirewallMeta]);

  const handleClearEphemeral = async () => {
    const res = await api.ephemeralClear();
    setFwNotice(`已焚毁临时会话映射（清理 ${res.cleared} 项）`);
    await loadFirewallMeta();
  };

  const handleAddGlobalWl = async (e: React.FormEvent) => {
    e.preventDefault();
    const t = newWlTerm.trim();
    if (!t) return;
    const res = await api.addGlobalWhitelist(t);
    setGlobalWhitelist(res.items ?? []);
    setNewWlTerm("");
  };

  const handleRemoveGlobalWl = async (term: string) => {
    const res = await api.removeGlobalWhitelist(term);
    setGlobalWhitelist(res.items ?? []);
  };

  const handleTrimMemory = async () => {
    setTrimming(true);
    setTrimNotice(null);
    try {
      const res = await api.trimMemory();
      setRssMb(res.rss_mb);
      setTrimNotice(`已释放闲置模型与缓存，当前引擎物理内存占用：${res.rss_mb} MB（下次扫描自动按需唤醒）`);
    } finally {
      setTrimming(false);
    }
  };
  const [provider, setProvider] = useState<"ollama" | "openai_compatible">(
    llmConfig?.provider ?? "ollama"
  );
  const [baseUrl, setBaseUrl] = useState(
    llmConfig?.base_url ?? ollama?.base_url ?? "http://127.0.0.1:11434"
  );
  const [model, setModel] = useState(
    llmConfig?.model ??
      ollama?.models.find((m) => m.recommended)?.name ??
      "qwen3:4b"
  );
  const [apiKey, setApiKey] = useState(llmConfig?.api_key ?? "");
  const [savedNotice, setSavedNotice] = useState(false);

  const handleProbe = async () => {
    setProbing(true);
    try {
      await onRefreshOllama();
    } finally {
      setProbing(false);
    }
  };

  const handleSave = () => {
    onSaveLlmConfig({
      provider,
      base_url: baseUrl.trim(),
      model: model.trim(),
      api_key: apiKey.trim() || null,
    });
    setSavedNotice(true);
    setTimeout(() => setSavedNotice(false), 1800);
  };

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-5">
      {/* Local Privacy Pledge & Engine Status */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex items-center gap-2 text-sm font-semibold text-stone-800">
          <Lock className="h-4 w-4 text-teal-700" />
          本地零外联与三层引擎运行状态
        </div>
        <p className="mt-1.5 text-xs leading-5 text-stone-600">
          MaskDesk 默认 100% 离线运行，不收集任何遥测日志。项目映射表在本地 SQLite 中采用 AES-256-GCM 静态加密，默认绑定当前 Windows 账户 DPAPI 保护。仅当你在工作台手动勾选“L3 AI 二道审计”时，才会向你指定的本机 Ollama 或公司内网地址发起请求。
        </p>

        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-3">
          <div className="rounded-lg border border-emerald-200 bg-emerald-50/70 p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-900">
              <ShieldCheck className="h-4 w-4" />
              L1 确定性规则引擎
            </div>
            <p className="mt-1 text-[11px] text-emerald-800">
              已就绪（v{health?.version ?? "0.1.0"}）· 身份证/信用代码/银行卡校验 + 商业实体简称归并
            </p>
          </div>

          <div className="rounded-lg border border-stone-200 bg-stone-50 p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-stone-800">
              <Cpu className="h-4 w-4 text-sky-700" />
              L2 离线轻量 CPU NER
            </div>
            <p className="mt-1 text-[11px] text-stone-600">
              {health?.l2_ner_status ?? "检查中..."}
            </p>
          </div>

          <div className="rounded-lg border border-stone-200 bg-stone-50 p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-stone-800">
              <Sparkles className="h-4 w-4 text-amber-600" />
              L3 AI 二道审计员（可选）
            </div>
            <p className="mt-1 text-[11px] text-stone-600">
              {ollama?.available
                ? `已连接本机 Ollama（${ollama.models.length} 个模型）`
                : ollama?.installed
                  ? "本机已安装 Ollama，但当前未启动（可下方一键拉起）"
                  : "未检测到本机 Ollama（普通低配电脑无需安装）"}
            </p>
          </div>
        </div>
      </section>

      {/* High-Frequency Clipboard Privacy Firewall (v0.7.0) */}
      <section className="rounded-xl border border-teal-200/90 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-900">
              <Zap className="h-4 w-4 text-teal-700" />
              高频剪贴板隐私防火墙（v0.7.0）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              在任意 Word / Excel / 微信 / 浏览器中按 <kbd className="rounded border border-stone-300 bg-stone-100 px-1 font-mono text-[10px]">Ctrl+Shift+M</kbd> 呼出独立轻量浮窗脱敏，按 <kbd className="rounded border border-stone-300 bg-stone-100 px-1 font-mono text-[10px]">Ctrl+Shift+R</kbd> 静默还原并弹 2 秒无焦点提示。
            </p>
          </div>
          {ephemeralStats && (
            <button
              type="button"
              onClick={() => void handleClearEphemeral()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-900 hover:bg-indigo-100"
            >
              <Flame className="h-3.5 w-3.5 text-indigo-700" />
              焚毁临时会话（当前 {ephemeralStats.entity_count} 实体）
            </button>
          )}
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
            <div className="font-semibold text-stone-800">默认剪贴板目标槽位</div>
            <p className="mt-0.5 text-[11px] text-stone-500">
              日常零散提问建议停留在「临时会话（用完即焚）」，避免把 B 客户误混入 A 客户项目库；在浮窗内按 Tab 可随时秒切。
            </p>
            <select
              value={hudProjectId}
              onChange={(e) => onSelectHudProjectId(e.target.value)}
              className="mt-2 w-full rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-800 outline-none focus:border-teal-600"
            >
              <option value={EPHEMERAL_PROJECT_ID}>⚡ {EPHEMERAL_PROJECT_NAME}</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  📁 {p.name}（{p.entity_count} 实体）
                </option>
              ))}
            </select>
          </div>

          <div className="rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
            <div className="font-semibold text-stone-800">无感拦截风控档位</div>
            <p className="mt-0.5 text-[11px] text-stone-500">
              智能平衡兼顾未入库新实体防漏；写代码或严谨提示词可一键切「精准词库」实现零误伤。
            </p>
            <div className="mt-2 flex gap-2">
              <button
                type="button"
                onClick={() => onSelectFirewallMode("smart")}
                className={`flex-1 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                  firewallMode === "smart"
                    ? "border-teal-700 bg-teal-800 text-white"
                    : "border-stone-300 bg-white text-stone-700 hover:bg-stone-50"
                }`}
              >
                智能平衡（推荐）
              </button>
              <button
                type="button"
                onClick={() => onSelectFirewallMode("strict")}
                className={`flex-1 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                  firewallMode === "strict"
                    ? "border-teal-700 bg-teal-800 text-white"
                    : "border-stone-300 bg-white text-stone-700 hover:bg-stone-50"
                }`}
              >
                精准词库（零误伤）
              </button>
            </div>
          </div>
        </div>

        <div className="mt-3 space-y-2 rounded-lg border border-stone-200 bg-stone-50/60 p-3 text-xs">
          <label className="flex cursor-pointer items-center gap-2 font-medium text-stone-800">
            <input
              type="checkbox"
              checked={silentMode}
              onChange={(e) => onToggleSilentMode(e.target.checked)}
              className="h-4 w-4 accent-teal-700"
            />
            <span>极速静默档：按 Ctrl+Shift+M 不弹确认浮窗，直接静默脱敏并弹 2 秒无焦点提示条</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2 font-medium text-stone-800">
            <input
              type="checkbox"
              checked={preserveMacroLocation}
              onChange={(e) => onTogglePreserveMacroLocation(e.target.checked)}
              className="h-4 w-4 accent-teal-700"
            />
            <span>保留省市宏观背景（推荐）：不脱敏纯省/市名，仅脱敏具体街道门牌号，避免云端 AI 丧失地域法规语境</span>
          </label>
        </div>

        {/* Global Permanent Whitelist */}
        <div className="mt-4 rounded-lg border border-stone-200 bg-white p-3 text-xs">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 font-semibold text-stone-800">
              <Ban className="h-3.5 w-3.5 text-stone-500" />
              全局永久放行白名单（跨项目生效，已内置监管机构与主流技术词）
            </div>
            <span className="text-[11px] text-stone-400">{globalWhitelist.length} 个自定义放行词</span>
          </div>
          <form onSubmit={handleAddGlobalWl} className="mt-2 flex gap-2">
            <input
              type="text"
              value={newWlTerm}
              onChange={(e) => setNewWlTerm(e.target.value)}
              placeholder="输入不想被脱敏的公开词或专有术语，回车添加…"
              className="flex-1 rounded-lg border border-stone-300 px-2.5 py-1.5 text-xs outline-none focus:border-teal-600"
            />
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-lg bg-teal-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-900"
            >
              <Plus className="h-3.5 w-3.5" />
              永久放行
            </button>
          </form>
          {globalWhitelist.length > 0 && (
            <div className="mt-2.5 flex flex-wrap gap-1.5">
              {globalWhitelist.map((term) => (
                <span
                  key={term}
                  className="inline-flex items-center gap-1 rounded-md border border-stone-200 bg-stone-50 px-2 py-0.5 text-[11px] text-stone-700"
                >
                  {term}
                  <button
                    type="button"
                    onClick={() => void handleRemoveGlobalWl(term)}
                    className="rounded p-0.5 text-stone-400 hover:bg-rose-50 hover:text-rose-600"
                    title="移出全局白名单"
                  >
                    <Trash2 className="h-3 w-3" />
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>

        {/* Cloud Clipboard Security Tip */}
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
          <span>
            <strong>安全提醒：</strong>如开启了 Windows 跨设备剪贴板同步或第三方输入法（搜狗/微信/百度输入法）的「云剪贴板」，在您按下 Ctrl+C 原文时即可能被输入法同步。建议在系统与输入法设置中关闭云剪贴板。
          </span>
        </div>

        {fwNotice && <div className="mt-2 text-xs font-medium text-emerald-700">{fwNotice}</div>}
      </section>

      {/* Memory Control & Exit Behavior */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-800">
              <Gauge className="h-4 w-4 text-teal-700" />
              托盘常驻与内存管理（专为 8–16GB 办公本优化）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              默认关闭主窗口（×）时最小化到系统托盘常驻，确保 Ctrl+Shift+M/R 随时可用；引擎闲置 3 分钟后自动释放重型 OCR 与本地大模型内存。
            </p>
          </div>
          {rssMb !== null && rssMb > 0 && (
            <span className="rounded-full bg-stone-100 px-3 py-1 font-mono text-xs font-semibold text-stone-700">
              当前引擎物理内存：{rssMb} MB
            </span>
          )}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-stone-200 bg-stone-50/70 p-3 text-xs">
          <label className="flex cursor-pointer items-center gap-2 font-medium text-stone-800">
            <input
              type="checkbox"
              checked={quitOnClose}
              onChange={(e) => onToggleQuitOnClose(e.target.checked)}
              className="h-4 w-4 accent-teal-700"
            />
            <span>关闭主窗口（×）时直接彻底退出并关闭托盘（默认不勾选，保持托盘常驻以支持全局快捷键）</span>
          </label>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-2.5 text-xs">
          <button
            type="button"
            disabled={trimming}
            onClick={handleTrimMemory}
            className="inline-flex items-center gap-1.5 rounded-lg border border-teal-200 bg-teal-50 px-3.5 py-1.5 font-medium text-teal-900 hover:bg-teal-100 disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${trimming ? "animate-spin" : ""}`} />
            立即休眠释放闲置模型内存
          </button>
          {isTauriRuntime() && (
            <button
              type="button"
              onClick={() => void quitDesktopApp()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-1.5 font-medium text-rose-800 hover:bg-rose-100"
            >
              <Power className="h-3.5 w-3.5" />
              立即彻底退出 MaskDesk
            </button>
          )}
          {trimNotice && <span className="text-emerald-700">{trimNotice}</span>}
        </div>
      </section>

      {/* Local AI Judge Runtimes & On-Demand GGUF Small Model Manager (v0.5.0) */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="mb-3">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-800">
            <Sparkles className="h-4 w-4 text-amber-600" />
            本地 AI 智能复判运行时与小模型管理（v0.5.0）
          </h3>
          <p className="mt-0.5 text-xs text-stone-500">
            用于在复核阶段通过单 Token 校准概率自动去误报、修剪脏边界，并将不确定项置顶。仅限本地运行，绝不上传云端。
          </p>
        </div>
        <LocalModelManagerPanel
          overview={runtimes}
          selectedJudgeTarget={selectedJudgeTarget}
          onSelectJudgeTarget={onSelectJudgeTarget}
          onRefresh={async () => {
            await onRefreshOllama();
            await loadRuntimes();
          }}
          onStartOllama={onStartOllama}
        />
      </section>

      {/* Optional L3 Ollama / Intranet LLM Configuration */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-800">
              <Server className="h-4 w-4 text-amber-600" />
              可选增强：本地 Ollama / 内网大模型二道审计配置
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              大模型严格只做“漏网敏感词与隐含语义风险审计”，绝不直接改写原文档，所有发现统一汇总至人工复核清单。
            </p>
          </div>
          <div className="flex items-center gap-2">
            {ollama?.installed && !ollama?.available && (
              <button
                type="button"
                disabled={startingOllama}
                onClick={async () => {
                  setStartingOllama(true);
                  try {
                    await onStartOllama?.();
                  } finally {
                    setStartingOllama(false);
                  }
                }}
                className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-60"
              >
                <Sparkles className={`h-3.5 w-3.5 ${startingOllama ? "animate-spin" : ""}`} />
                {startingOllama ? "正在启动 Ollama…" : "一键启动本机 Ollama"}
              </button>
            )}
            <button
              type="button"
              onClick={handleProbe}
              disabled={probing}
              className="inline-flex items-center gap-1.5 rounded-lg border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${probing ? "animate-spin" : ""}`} />
              重新探测本机 Ollama
            </button>
          </div>
        </div>

        {/* Auto-detected Ollama Models */}
        {ollama?.available && ollama.models.length > 0 && (
          <div className="mt-4">
            <div className="mb-2 text-xs font-medium text-stone-700">
              本机 Ollama 已安装模型（点击即选）：
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {ollama.models.map((m) => {
                const selected = provider === "ollama" && model === m.name;
                return (
                  <button
                    key={m.name}
                    type="button"
                    onClick={() => {
                      setProvider("ollama");
                      setBaseUrl(ollama.base_url);
                      setModel(m.name);
                      onSaveLlmConfig({
                        provider: "ollama",
                        base_url: ollama.base_url,
                        model: m.name,
                      });
                    }}
                    className={`flex items-center justify-between rounded-lg border p-2.5 text-left text-xs transition-colors ${
                      selected
                        ? "border-teal-600 bg-teal-50/70 text-teal-950"
                        : "border-stone-200 bg-stone-50/50 text-stone-700 hover:bg-stone-100"
                    }`}
                  >
                    <div>
                      <div className="font-mono font-semibold">{m.name}</div>
                      <div className="mt-0.5 text-[11px] text-stone-500">
                        约 {(m.size_mb / 1024).toFixed(1)} GB
                      </div>
                    </div>
                    {m.recommended && (
                      <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                        推荐审计
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Custom / Intranet API Form */}
        <div className="mt-4 grid grid-cols-1 gap-3 border-t border-stone-100 pt-4 text-xs md:grid-cols-2">
          <div>
            <label className="mb-1 block font-medium text-stone-700">接入协议</label>
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value as "ollama" | "openai_compatible")}
              className="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-2 outline-none focus:border-teal-600"
            >
              <option value="ollama">本地 Ollama（自动关闭长思考 + JSON 约束）</option>
              <option value="openai_compatible">内网 / LM Studio OpenAI 兼容接口</option>
            </select>
          </div>

          <div>
            <label className="mb-1 block font-medium text-stone-700">服务地址 (Base URL)</label>
            <input
              type="text"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="http://127.0.0.1:11434 或内网 GPU 服务地址"
              className="w-full rounded-lg border border-stone-200 px-2.5 py-2 font-mono outline-none focus:border-teal-600"
            />
          </div>

          <div>
            <label className="mb-1 block font-medium text-stone-700">模型名称</label>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder="如 qwen3:4b / qwen3.5:9b"
              className="w-full rounded-lg border border-stone-200 px-2.5 py-2 font-mono outline-none focus:border-teal-600"
            />
          </div>

          <div>
            <label className="mb-1 block font-medium text-stone-700">
              API Key（本地 Ollama 留空即可）
            </label>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="内网服务需要鉴权时填写"
              className="w-full rounded-lg border border-stone-200 px-2.5 py-2 font-mono outline-none focus:border-teal-600"
            />
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-xs">
          <label className="flex cursor-pointer items-start gap-2 text-stone-800">
            <input
              type="checkbox"
              checked={enableL3FullScan}
              onChange={(e) => onToggleEnableL3FullScan(e.target.checked)}
              className="mt-0.5 h-4 w-4 accent-amber-600"
            />
            <span>
              <strong className="text-amber-950">
                高级可选：预扫阶段启用旧版 L3 全文逐段扫漏（默认关闭）
              </strong>
              <span className="mt-0.5 block text-[11px] text-amber-900/80">
                开启后会把全部文档按 1,800 字切块逐段送入本地大模型，多文件耗时极长（仅建议处理极少数短篇绝密合同时临时开启）。日常请保持关闭，直接使用极速的 L1+L2 预扫 + 第 ② 步「AI 智能复判去误报」。
              </span>
            </span>
          </label>
        </div>

        <div className="mt-4 flex items-center gap-3">
          <button
            type="button"
            onClick={handleSave}
            className="rounded-lg bg-teal-700 px-4 py-1.5 text-xs font-semibold text-white hover:bg-teal-800"
          >
            保存审计引擎配置
          </button>
          {savedNotice && (
            <span className="text-xs font-medium text-emerald-700">配置已保存</span>
          )}
        </div>
      </section>
    </div>
  );
};
