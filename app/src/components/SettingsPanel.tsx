import React, { useCallback, useEffect, useState } from "react";
import {
  Cpu,
  Gauge,
  Lock,
  Power,
  RefreshCw,
  Server,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, isTauriRuntime, quitDesktopApp } from "../api/client";
import type {
  EngineHealth,
  LLMAuditConfig,
  LocalRuntimesOverview,
  OllamaDetectionResult,
} from "../types/maskdesk";
import { LocalModelManagerPanel } from "./LocalModelManagerModal";

interface SettingsPanelProps {
  health: EngineHealth | null;
  ollama: OllamaDetectionResult | null;
  llmConfig: LLMAuditConfig | null;
  quitOnClose: boolean;
  enableL3FullScan: boolean;
  selectedJudgeTarget: string;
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
  quitOnClose,
  enableL3FullScan,
  selectedJudgeTarget,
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

  const loadRuntimes = useCallback(async () => {
    try {
      const ov = await api.getLocalRuntimes();
      setRuntimes(ov);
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
  }, [loadRuntimes]);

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

      {/* Memory Control & Exit Behavior */}
      <section className="rounded-xl border border-stone-200 bg-white p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold text-stone-800">
              <Gauge className="h-4 w-4 text-teal-700" />
              内存管理与退出行为（专为 8–16GB 办公本优化）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              默认关闭窗口（×）即彻底退出并终止引擎进程，立省全部内存；也可随时手动卸载闲置 ONNX / OCR 模型。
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
            <span>关闭主窗口（×）时彻底退出并释放全部内存（推荐默认开启；取消勾选则最小化到系统托盘）</span>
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
