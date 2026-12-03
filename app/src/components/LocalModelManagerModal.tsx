import React, { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Cpu,
  Download,
  FolderOpen,
  HardDrive,
  Loader2,
  Power,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api, isTauriRuntime, pickOpenFile } from "../api/client";
import type {
  LocalRuntimesOverview,
  ModelDownloadProgress,
} from "../types/maskdesk";

interface LocalModelManagerPanelProps {
  overview: LocalRuntimesOverview | null;
  selectedJudgeTarget?: string;
  onSelectJudgeTarget?: (target: string) => void;
  onRefresh: () => Promise<void>;
  onStartOllama?: () => Promise<void>;
  onReadyAction?: () => void;
  readyActionLabel?: string;
}

export const LocalModelManagerPanel: React.FC<LocalModelManagerPanelProps> = ({
  overview,
  selectedJudgeTarget = "auto",
  onSelectJudgeTarget,
  onRefresh,
  onStartOllama,
  onReadyAction,
  readyActionLabel,
}) => {
  const [probing, setProbing] = useState(false);
  const [startingOllama, setStartingOllama] = useState(false);
  const [activeDl, setActiveDl] = useState<ModelDownloadProgress | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [importing, setImporting] = useState(false);
  const [manualGgufPath, setManualGgufPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const pollDownload = useCallback(
    async (dlId: string) => {
      while (true) {
        try {
          const st = await api.getDownloadProgress(dlId);
          setActiveDl(st);
          if (st.status === "done") {
            setNotice(`模型「${st.model_name}」已下载就绪，可随时离线用于 AI 智能复判！`);
            await onRefresh();
            return;
          }
          if (st.status === "cancelled") {
            setNotice("已暂停/取消下载（断点已保留，下次点击可续传）。");
            return;
          }
          if (st.status === "error") {
            setError(st.error || "下载失败，请检查网络或改用离线导入 .gguf");
            return;
          }
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
          return;
        }
        await new Promise((r) => setTimeout(r, 450));
      }
    },
    [onRefresh]
  );

  const handleStartDownload = async (modelId: string) => {
    setError(null);
    setNotice(null);
    try {
      const initial = await api.startDownloadModel(modelId);
      setActiveDl(initial);
      void pollDownload(initial.download_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCancelDownload = async () => {
    if (!activeDl) return;
    await api.cancelDownload(activeDl.download_id);
  };

  const handleDeleteModel = async (modelId: string, name: string) => {
    setError(null);
    setNotice(null);
    setBusyId(modelId);
    try {
      await api.deleteLocalModel(modelId);
      setNotice(`已删除本地模型「${name}」，磁盘空间已释放。`);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleImportFile = async (pathArg?: string) => {
    setError(null);
    setNotice(null);
    let targetPath = pathArg?.trim() || "";
    if (!targetPath) {
      if (isTauriRuntime()) {
        const picked = await pickOpenFile([
          { name: "GGUF 量化模型", extensions: ["gguf"] },
        ]);
        if (!picked) return;
        targetPath = picked;
      } else {
        targetPath = manualGgufPath.trim().replace(/^["']|["']$/g, "");
      }
    }
    if (!targetPath) return;

    setImporting(true);
    try {
      const item = await api.importLocalGguf(targetPath);
      setManualGgufPath("");
      setNotice(`已导入离线模型「${item.name}」（${item.size_mb} MB），全程零联网可用！`);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setImporting(false);
    }
  };

  const handleStopManaged = async () => {
    await api.stopManagedLlama();
    setNotice("已停止内置 llama.cpp 推理进程，内存已全部释放（0 MB 后台常驻）。");
    await onRefresh();
  };

  const handleRefresh = async () => {
    setProbing(true);
    try {
      await onRefresh();
    } finally {
      setProbing(false);
    }
  };

  const managed = overview?.managed_llama;
  const ollama = overview?.ollama;
  const lms = overview?.lm_studio;

  return (
    <div className="space-y-4">
      {/* Privacy & Architecture Summary */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3.5 py-2.5 text-xs text-emerald-950">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-700" />
          <span>
            <strong>100% 本地离线复判（绝不上传云端）</strong>：优先复用本机 Ollama / LM Studio；未安装时使用内置轻量 <span className="font-mono">llama.cpp</span>，仅在点击复判时按需启动、闲置 2 分钟自动退出释放全部内存。
          </span>
        </div>
        <button
          type="button"
          disabled={probing}
          onClick={handleRefresh}
          className="inline-flex shrink-0 items-center gap-1 rounded-md border border-emerald-300 bg-white px-2.5 py-1 text-[11px] font-medium text-emerald-900 hover:bg-emerald-50"
        >
          <RefreshCw className={`h-3 w-3 ${probing ? "animate-spin" : ""}`} />
          重新探测
        </button>
      </div>

      {/* 3 Local Runtime Cards */}
      <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3 text-xs">
        {/* Ollama */}
        <div
          className={`rounded-lg border p-3 ${
            ollama?.available
              ? "border-emerald-300 bg-emerald-50/60"
              : ollama?.installed
                ? "border-amber-300 bg-amber-50/60"
                : "border-stone-200 bg-stone-50"
          }`}
        >
          <div className="flex items-center justify-between font-semibold text-stone-800">
            <span>① 本机 Ollama</span>
            {ollama?.available ? (
              <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] text-emerald-800">
                已就绪 ({ollama.models.length})
              </span>
            ) : ollama?.installed ? (
              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] text-amber-800">
                已安装未启动
              </span>
            ) : (
              <span className="rounded bg-stone-200/80 px-1.5 py-0.5 text-[10px] text-stone-500">
                未安装
              </span>
            )}
          </div>
          <p className="mt-1 text-[11px] text-stone-600">
            {ollama?.available
              ? `可直接复用 ${ollama.models.find((m) => m.recommended)?.name ?? ollama.models[0]?.name ?? ""}，无需额外下载。`
              : ollama?.installed
                ? "检测到本机已装 Ollama，点击下方按钮即可一键拉起。"
                : "普通办公本无需专门安装 Ollama，直接使用右侧内置轻量引擎即可。"}
          </p>
          {ollama?.installed && !ollama?.available && onStartOllama && (
            <button
              type="button"
              disabled={startingOllama}
              onClick={async () => {
                setStartingOllama(true);
                try {
                  await onStartOllama();
                  await onRefresh();
                } finally {
                  setStartingOllama(false);
                }
              }}
              className="mt-2 inline-flex items-center gap-1 rounded-md bg-amber-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-amber-700 disabled:opacity-60"
            >
              <Sparkles className={`h-3 w-3 ${startingOllama ? "animate-spin" : ""}`} />
              {startingOllama ? "正在启动…" : "一键启动 Ollama"}
            </button>
          )}
        </div>

        {/* LM Studio */}
        <div
          className={`rounded-lg border p-3 ${
            lms?.available
              ? "border-emerald-300 bg-emerald-50/60"
              : "border-stone-200 bg-stone-50"
          }`}
        >
          <div className="flex items-center justify-between font-semibold text-stone-800">
            <span>② 本机 LM Studio</span>
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] ${
                lms?.available
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-stone-200/80 text-stone-500"
              }`}
            >
              {lms?.available ? `已就绪 (${lms.models.length})` : "未运行"}
            </span>
          </div>
          <p className="mt-1 text-[11px] text-stone-600">
            {lms?.available
              ? `自动复用本机 1234 端口已加载模型：${lms.models[0]}`
              : "若你常用 LM Studio，开启其 Local Server (1234) 后自动免配置复用。"}
          </p>
        </div>

        {/* Built-in Managed llama.cpp */}
        <div
          className={`rounded-lg border p-3 ${
            managed?.catalog.some((m) => m.installed)
              ? "border-teal-300 bg-teal-50/60"
              : "border-stone-200 bg-stone-50"
          }`}
        >
          <div className="flex items-center justify-between font-semibold text-stone-800">
            <span className="flex items-center gap-1">
              <Cpu className="h-3.5 w-3.5 text-teal-700" />
              ③ 内置 llama.cpp
            </span>
            <span
              className={`rounded px-1.5 py-0.5 text-[10px] ${
                managed?.running
                  ? "bg-teal-700 text-white"
                  : managed?.binary_available
                    ? "bg-teal-100 text-teal-900"
                    : "bg-stone-200/80 text-stone-500"
              }`}
            >
              {managed?.running
                ? "推理中"
                : managed?.binary_available
                  ? "引擎就绪 · 0MB待机"
                  : "下载模型时自动准备"}
            </span>
          </div>
          <p className="mt-1 text-[11px] text-stone-600">
            {managed?.active_device
              ? `当前加速：${managed.active_device}`
              : (managed?.vulkan_devices?.length ?? 0) > 0
                ? `Vulkan GPU 就绪：${managed!.vulkan_devices!.find((d) => d.is_discrete)?.name ?? managed!.vulkan_devices![0].name}（自动单卡加速）`
                : "无需安装任何第三方软件，自动兼容纯 CPU 模式。"}
            {" · 已就绪模型 "}
            <strong>{managed?.catalog.filter((m) => m.installed).length ?? 0}</strong> 个。
          </p>
          {managed?.running && (
            <button
              type="button"
              onClick={handleStopManaged}
              className="mt-2 inline-flex items-center gap-1 rounded-md border border-rose-200 bg-white px-2 py-0.5 text-[11px] font-medium text-rose-700 hover:bg-rose-50"
            >
              <Power className="h-3 w-3" />
              立即休眠释放内存
            </button>
          )}
        </div>
      </div>

      {/* Live Download Progress */}
      {activeDl && activeDl.status === "running" && (
        <div className="rounded-xl border border-teal-300 bg-teal-50 p-3.5 text-xs">
          <div className="flex items-center justify-between gap-2 font-semibold text-teal-950">
            <span className="flex items-center gap-1.5">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-700" />
              {activeDl.stage}
            </span>
            <div className="flex items-center gap-2 font-mono text-[11px] text-teal-800">
              <span>
                {activeDl.downloaded_mb} / {activeDl.total_mb} MB ({activeDl.percent}%)
              </span>
              {activeDl.speed_mb_s > 0 && <span>· {activeDl.speed_mb_s} MB/s</span>}
              <button
                type="button"
                onClick={handleCancelDownload}
                className="rounded bg-white px-2 py-0.5 font-sans text-[11px] text-rose-700 ring-1 ring-rose-200 hover:bg-rose-50"
              >
                暂停取消
              </button>
            </div>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-teal-200">
            <div
              className="h-full rounded-full bg-teal-700 transition-all duration-300"
              style={{ width: `${activeDl.percent}%` }}
            />
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900">
          {notice}
        </div>
      )}

      {/* Curated & Auto-Discovered GGUF Small Models Catalog (1-Click Switchable!) */}
      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-semibold text-stone-800">
            本地可用模型与按需下载（点击「选用此模型」可随时切换）
          </span>
          <div className="flex items-center gap-2">
            {selectedJudgeTarget !== "auto" && onSelectJudgeTarget && (
              <button
                type="button"
                onClick={() => {
                  onSelectJudgeTarget("auto");
                  setNotice("已切换回「自动智能选择」（运行中 Ollama 优先，否则内置 llama.cpp Vulkan GPU）。");
                }}
                className="rounded-md bg-stone-100 px-2 py-0.5 text-[11px] font-medium text-stone-700 hover:bg-stone-200"
              >
                恢复自动选择
              </button>
            )}
            {managed?.models_dir && (
              <span className="max-w-[260px] truncate font-mono text-[10.5px] text-stone-400" title={managed.models_dir}>
                存放目录：{managed.models_dir}
              </span>
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
          {(managed?.catalog ?? []).map((item) => {
            const isDownloading = activeDl?.status === "running" && activeDl.model_id === item.id;
            const targetKey = `managed::${item.id}`;
            const isSelected = selectedJudgeTarget === targetKey;
            return (
              <div
                key={item.id}
                className={`flex flex-col justify-between rounded-xl border p-3.5 text-xs transition-colors ${
                  isSelected
                    ? "border-amber-500 bg-amber-50/70 ring-1 ring-amber-300"
                    : item.installed
                      ? "border-teal-300 bg-teal-50/40"
                      : "border-stone-200 bg-white"
                }`}
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div className="font-semibold text-stone-900">{item.name}</div>
                    <div className="flex shrink-0 items-center gap-1">
                      {isSelected && (
                        <span className="rounded bg-amber-600 px-1.5 py-0.5 text-[10px] font-semibold text-white">
                          ✓ 当前选用
                        </span>
                      )}
                      {!isSelected && item.recommended && (
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                          推荐
                        </span>
                      )}
                      {!isSelected && item.installed && (
                        <span className="inline-flex items-center gap-0.5 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-800">
                          <CheckCircle2 className="h-3 w-3" />
                          已就绪
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="mt-1 flex items-center gap-2 text-[11px] text-stone-500">
                    <span className="inline-flex items-center gap-1 font-mono">
                      <HardDrive className="h-3 w-3" />
                      {(item.size_mb / 1024).toFixed(2)} GB
                    </span>
                    <span>·</span>
                    <span>{item.ram_hint}</span>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-4 text-stone-600">{item.description}</p>
                </div>

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                  {item.installed ? (
                    <>
                      <div className="flex items-center gap-1.5">
                        {onSelectJudgeTarget && (
                          <button
                            type="button"
                            onClick={() => {
                              onSelectJudgeTarget(targetKey);
                              setNotice(`已切换 AI 复判模型为：内置 llama.cpp · ${item.filename}`);
                            }}
                            className={`rounded-lg px-3 py-1 text-[11px] font-semibold transition-colors ${
                              isSelected
                                ? "bg-amber-600 text-white"
                                : "bg-teal-700 text-white hover:bg-teal-800"
                            }`}
                          >
                            {isSelected ? "✓ 当前复判模型" : "选用此模型"}
                          </button>
                        )}
                      </div>
                      {item.deletable === false || item.source === "ollama_blob" ? (
                        <span className="shrink-0 rounded bg-sky-50 px-2 py-0.5 text-[10.5px] font-medium text-sky-800 ring-1 ring-sky-200">
                          复用本机 Ollama 文件
                        </span>
                      ) : (
                        <button
                          type="button"
                          disabled={busyId === item.id}
                          onClick={() => void handleDeleteModel(item.id, item.name)}
                          className="inline-flex shrink-0 items-center gap-1 rounded-md border border-stone-200 bg-white px-2.5 py-1 text-[11px] text-stone-600 hover:border-rose-300 hover:bg-rose-50 hover:text-rose-700"
                        >
                          <Trash2 className="h-3 w-3" />
                          删除释放空间
                        </button>
                      )}
                    </>
                  ) : (
                    <button
                      type="button"
                      disabled={Boolean(activeDl && activeDl.status === "running")}
                      onClick={() => void handleStartDownload(item.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-3 py-1.5 text-[11px] font-semibold text-white hover:bg-teal-800 disabled:bg-stone-300"
                    >
                      {isDownloading ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Download className="h-3.5 w-3.5" />
                      )}
                      {isDownloading ? "下载中…" : `一键下载（${(item.size_mb / 1024).toFixed(2)} GB）`}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Offline .gguf Import Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-dashed border-stone-300 bg-stone-50/80 px-3.5 py-2.5 text-xs">
        <div>
          <div className="font-semibold text-stone-800">纯内网断网环境？支持 U 盘离线导入 .gguf 模型</div>
          <div className="text-[11px] text-stone-500">
            任意 Qwen3 / Qwen2.5 / Gemma 等 GGUF 文件，导入后立刻由内置 llama.cpp 驱动。
          </div>
        </div>
        <div className="flex items-center gap-2">
          {!isTauriRuntime() && (
            <input
              type="text"
              value={manualGgufPath}
              onChange={(e) => setManualGgufPath(e.target.value)}
              placeholder="粘贴本地 .gguf 文件路径"
              className="w-56 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-teal-600"
            />
          )}
          <button
            type="button"
            disabled={importing}
            onClick={() => void handleImportFile()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60"
          >
            {importing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <FolderOpen className="h-3.5 w-3.5" />
            )}
            导入离线 .gguf 文件
          </button>
        </div>
      </div>

      {/* Ready Action Footer */}
      {overview?.ready_for_judge && onReadyAction && (
        <div className="flex justify-end pt-1">
          <button
            type="button"
            onClick={onReadyAction}
            className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-4 py-2 text-xs font-semibold text-white shadow-xs hover:bg-amber-700"
          >
            <Sparkles className="h-3.5 w-3.5" />
            {readyActionLabel ?? "立即使用本地模型开始 AI 智能复判"}
          </button>
        </div>
      )}
    </div>
  );
};

interface LocalModelManagerModalProps {
  open: boolean;
  selectedJudgeTarget?: string;
  onSelectJudgeTarget?: (target: string) => void;
  onClose: () => void;
  onReadyAndRunJudge: () => void;
  onStartOllama?: () => Promise<void>;
}

export const LocalModelManagerModal: React.FC<LocalModelManagerModalProps> = ({
  open,
  selectedJudgeTarget = "auto",
  onSelectJudgeTarget,
  onClose,
  onReadyAndRunJudge,
  onStartOllama,
}) => {
  const [overview, setOverview] = useState<LocalRuntimesOverview | null>(null);

  const load = useCallback(async () => {
    try {
      const ov = await api.getLocalRuntimes();
      setOverview(ov);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    if (open) {
      void load();
    }
  }, [open, load]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/50 p-4 backdrop-blur-xs">
      <div className="flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-stone-200 bg-[#F9F8F5] shadow-2xl">
        <div className="flex items-center justify-between border-b border-stone-200 bg-white px-5 py-3.5">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-bold text-stone-900">
              <Sparkles className="h-4 w-4 text-amber-600" />
              启用本地 AI 智能复判（零云端 · 按需启动不占内存）
            </h3>
            <p className="mt-0.5 text-xs text-stone-500">
              AI 复判员采用单 Token 校准概率机制，自动筛掉表头/产品词等误报，并将不确定的项置顶交给你确认。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-stone-400 hover:bg-stone-100 hover:text-stone-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5">
          <LocalModelManagerPanel
            overview={overview}
            selectedJudgeTarget={selectedJudgeTarget}
            onSelectJudgeTarget={onSelectJudgeTarget}
            onRefresh={load}
            onStartOllama={onStartOllama}
            onReadyAction={() => {
              onClose();
              onReadyAndRunJudge();
            }}
            readyActionLabel="模型已就绪，立即开始 AI 智能复判 →"
          />
        </div>

        <div className="flex items-center justify-between border-t border-stone-200 bg-white px-5 py-3 text-xs">
          <span className="text-stone-500">
            不想下载模型？L1 规则 + L2 简体 NER 已内置在软件中，完全可以离线正常脱敏。
          </span>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-stone-200 bg-white px-3.5 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
          >
            暂不安装，继续仅用 L1+L2
          </button>
        </div>
      </div>
    </div>
  );
};
