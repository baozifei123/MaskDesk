import React, { useState } from "react";
import {
  AlertCircle,
  ArrowRightLeft,
  Check,
  ClipboardCopy,
  ClipboardPaste,
  FileUp,
  Flame,
  FolderInput,
  FolderOpen,
  Loader2,
  RotateCcw,
  X,
} from "lucide-react";
import {
  api,
  isTauriRuntime,
  pickFolder,
  pickOpenFiles,
  pickSaveFile,
  readSystemClipboard,
  writeSystemClipboard,
} from "../api/client";
import {
  EPHEMERAL_PROJECT_ID,
  type BatchRestoreResult,
  type RestoreResult,
} from "../types/maskdesk";

interface RestoreStudioProps {
  projectId: string;
}

function fileNameOnly(p: string): string {
  const clean = p.replace(/[/\\]+$/, "");
  const idx = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

export const RestoreStudio: React.FC<RestoreStudioProps> = ({ projectId }) => {
  const [mode, setMode] = useState<"text" | "file">("text");
  const [useEphemeralVault, setUseEphemeralVault] = useState(false);
  const [inputText, setInputText] = useState("");
  const [reverseAmounts, setReverseAmounts] = useState(false);
  const [reverseDates, setReverseDates] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RestoreResult | null>(null);
  const [batchResult, setBatchResult] = useState<BatchRestoreResult | null>(null);
  const [copied, setCopied] = useState(false);

  // Single / Batch file restore state
  const [queuedFiles, setQueuedFiles] = useState<string[]>([]);
  const [manualFileInput, setManualFileInput] = useState("");
  const [outputFile, setOutputFile] = useState("");
  const [outputDir, setOutputDir] = useState("");

  const isBatchRestore =
    queuedFiles.length > 1 ||
    (queuedFiles.length === 1 && !/\.(docx|xlsx|pptx|md|txt)$/i.test(queuedFiles[0].trim()));

  const handleRestoreText = async (overrideText?: string) => {
    setError(null);
    setLoading(true);
    try {
      const textToRestore = overrideText !== undefined ? overrideText : inputText;
      if (!textToRestore.trim()) throw new Error("请先粘贴外部 AI 返回的脱敏文本");
      if (useEphemeralVault) {
        const fwRes = await api.firewallRestore({
          project_id: EPHEMERAL_PROJECT_ID,
          text: textToRestore,
        });
        setResult({
          restored_text: fwRes.restored_text,
          replaced_count: fwRes.replaced_count,
          unmatched_tokens: fwRes.unmatched_tokens,
        });
      } else {
        const res = await api.restoreText(projectId, {
          text: textToRestore,
          reverse_amounts: reverseAmounts,
          reverse_dates: reverseDates,
        });
        setResult(res);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const handlePasteAndRestore = async () => {
    setError(null);
    try {
      const clip = await readSystemClipboard();
      if (!clip.trim()) {
        setError("当前剪贴板为空，请先复制 AI 回复内容");
        return;
      }
      setInputText(clip);
      await handleRestoreText(clip);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const addFiles = (paths: string[]) => {
    setQueuedFiles((prev) => {
      const merged = Array.from(new Set([...prev, ...paths.filter(Boolean)]));
      if (merged.length === 1 && merged[0].includes(".")) {
        const p = merged[0];
        const dot = p.lastIndexOf(".");
        setOutputFile(
          dot > 0 ? `${p.slice(0, dot)}_还原${p.slice(dot)}` : `${p}_还原`
        );
      } else if (merged.length > 0 && !outputDir) {
        const first = merged[0].replace(/[/\\]+$/, "");
        const sep = Math.max(first.lastIndexOf("\\"), first.lastIndexOf("/"));
        setOutputDir(`${sep > 0 ? first.slice(0, sep) : first}\\MaskDesk_还原输出`);
      }
      return merged;
    });
    setResult(null);
    setBatchResult(null);
  };

  const handlePickFiles = async () => {
    const picked = await pickOpenFiles([
      { name: "可还原的交付文件", extensions: ["docx", "xlsx", "pptx", "md", "txt"] },
    ]);
    if (picked.length > 0) addFiles(picked);
  };

  const handlePickFolder = async () => {
    const folder = await pickFolder();
    if (folder) addFiles([folder]);
  };

  const handleRestoreFiles = async () => {
    setError(null);
    setLoading(true);
    try {
      if (queuedFiles.length === 0) {
        throw new Error("请先添加一个或多个待还原文件");
      }
      if (isBatchRestore) {
        if (!outputDir.trim()) throw new Error("请先指定批量还原输出目录");
        const res = await api.restoreBatch(projectId, {
          input_paths: queuedFiles,
          output_dir: outputDir.trim(),
          reverse_amounts: reverseAmounts,
          reverse_dates: reverseDates,
        });
        setBatchResult(res);
        setResult(null);
      } else {
        if (!outputFile.trim()) throw new Error("请先指定还原后导出路径");
        const res = await api.restoreFile(projectId, {
          input_path: queuedFiles[0],
          output_path: outputFile.trim(),
          reverse_amounts: reverseAmounts,
          reverse_dates: reverseDates,
        });
        setResult(res);
        setBatchResult(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  const handleCopy = async () => {
    if (!result?.restored_text) return;
    await writeSystemClipboard(result.restored_text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="flex h-full flex-col gap-4 overflow-hidden p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-stone-200 bg-white p-3.5">
        <div className="inline-flex rounded-lg bg-stone-100 p-0.5 text-xs font-medium">
          <button
            type="button"
            onClick={() => {
              setMode("text");
              setResult(null);
              setBatchResult(null);
            }}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ${
              mode === "text" ? "bg-white text-stone-900 shadow-xs" : "text-stone-600"
            }`}
          >
            <ArrowRightLeft className="h-3.5 w-3.5" />
            AI 回复文本一键还原
          </button>
          <button
            type="button"
            onClick={() => {
              setMode("file");
              setResult(null);
              setBatchResult(null);
            }}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ${
              mode === "file" ? "bg-white text-stone-900 shadow-xs" : "text-stone-600"
            }`}
          >
            <FileUp className="h-3.5 w-3.5" />
            单文件 / 批量交付文件还原（DOCX / XLSX / PPTX / MD）
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs text-stone-700">
          {mode === "text" && (
            <button
              type="button"
              onClick={() => {
                setUseEphemeralVault((v) => !v);
                setResult(null);
              }}
              className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                useEphemeralVault
                  ? "border-indigo-300 bg-indigo-50 text-indigo-900"
                  : "border-stone-200 bg-white text-stone-600 hover:bg-stone-50"
              }`}
            >
              <Flame className="h-3.5 w-3.5 text-indigo-600" />
              {useEphemeralVault ? "当前使用：临时会话映射" : "切到临时会话还原"}
            </button>
          )}
          <label
            className={`flex items-center gap-1.5 ${mode === "text" && useEphemeralVault ? "cursor-not-allowed opacity-45" : "cursor-pointer"}`}
            title={
              mode === "text" && useEphemeralVault
                ? "临时会话模式仅还原代号，不自动反算金额"
                : "Excel 文件会自动按该项目记录的缩放列反算；AI 文本回复若含 AI 新建议的数字，反算后请核对"
            }
          >
            <input
              type="checkbox"
              disabled={mode === "text" && useEphemeralVault}
              checked={mode === "text" && useEphemeralVault ? false : reverseAmounts}
              onChange={(e) => setReverseAmounts(e.target.checked)}
              className="accent-teal-700"
            />
            反算等比例缩放金额（Excel 自动匹配已缩放列）
          </label>
          <label
            className={`flex items-center gap-1.5 ${mode === "text" && useEphemeralVault ? "cursor-not-allowed opacity-45" : "cursor-pointer"}`}
          >
            <input
              type="checkbox"
              disabled={mode === "text" && useEphemeralVault}
              checked={mode === "text" && useEphemeralVault ? false : reverseDates}
              onChange={(e) => setReverseDates(e.target.checked)}
              className="accent-teal-700"
            />
            还原平移日期
          </label>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {mode === "text" ? (
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-stone-200 bg-white">
            <div className="flex items-center justify-between border-b border-stone-200 bg-stone-50/80 px-3.5 py-2 text-xs">
              <span className="font-medium text-stone-700">
                粘贴含代号（如 [公司_01]、[人物_01]）的 AI 回复
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void handlePasteAndRestore()}
                  className="inline-flex items-center gap-1 rounded-lg border border-teal-200 bg-teal-50 px-2.5 py-1 font-medium text-teal-900 hover:bg-teal-100 disabled:opacity-60"
                >
                  <ClipboardPaste className="h-3.5 w-3.5" />
                  粘贴并还原
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void handleRestoreText()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-3.5 py-1 font-semibold text-white hover:bg-teal-800 disabled:opacity-60"
                >
                  {loading ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="h-3.5 w-3.5" />
                  )}
                  一键还原
                </button>
              </div>
            </div>
            <textarea
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              placeholder="例如：经核查，[公司_01] 与法定代表人 [人物_01] 的合同履约正常..."
              className="flex-1 resize-none p-4 text-[13.5px] leading-7 text-stone-800 outline-none"
            />
          </div>

          <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-stone-200 bg-white">
            <div className="flex items-center justify-between border-b border-stone-200 bg-stone-50/80 px-3.5 py-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="font-medium text-stone-700">还原后的真实文本</span>
                {result && (
                  <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-800">
                    已还原 {result.replaced_count} 处
                  </span>
                )}
              </div>
              {result?.restored_text && (
                <button
                  type="button"
                  onClick={handleCopy}
                  className="inline-flex items-center gap-1 rounded-md border border-stone-200 bg-white px-2.5 py-1 text-stone-700 hover:bg-stone-100"
                >
                  {copied ? (
                    <Check className="h-3.5 w-3.5 text-emerald-600" />
                  ) : (
                    <ClipboardCopy className="h-3.5 w-3.5" />
                  )}
                  {copied ? "已复制" : "复制结果"}
                </button>
              )}
            </div>
            <div className="flex-1 overflow-y-auto whitespace-pre-wrap p-4 text-[13.5px] leading-7 text-stone-800">
              {result?.restored_text ?? (
                <span className="text-xs text-stone-400">
                  点击“一键还原”后，系统将按当前项目的本地加密映射表还原全部代号。
                </span>
              )}
            </div>
            {result && result.unmatched_tokens.length > 0 && (
              <div className="border-t border-amber-200 bg-amber-50 px-3.5 py-2 text-xs text-amber-900">
                提示：以下代号未在当前项目映射表中找到（可能属于其他项目）：{" "}
                <span className="font-mono font-semibold">
                  {result.unmatched_tokens.join(", ")}
                </span>
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="max-w-3xl space-y-4 overflow-y-auto rounded-xl border border-stone-200 bg-white p-5">
          <div>
            <h3 className="text-sm font-semibold text-stone-800">
              单文件 / 批量还原 AI 交付文档
            </h3>
            <p className="mt-1 text-xs text-stone-500">
              支持 .docx、.xlsx、.pptx、.md、.txt 文件；多选文件或选择文件夹时自动批量还原到输出目录。
            </p>
          </div>

          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              {isTauriRuntime() && (
                <>
                  <button
                    type="button"
                    onClick={handlePickFiles}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-teal-200 bg-teal-50/70 px-3 py-1.5 font-medium text-teal-900 hover:bg-teal-100"
                  >
                    <FolderOpen className="h-3.5 w-3.5" />
                    选择文件（可多选）
                  </button>
                  <button
                    type="button"
                    onClick={handlePickFolder}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-stone-200 px-3 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
                  >
                    <FolderInput className="h-3.5 w-3.5" />
                    选择整个文件夹
                  </button>
                </>
              )}
              <input
                type="text"
                value={manualFileInput}
                onChange={(e) => setManualFileInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && manualFileInput.trim()) {
                    addFiles([manualFileInput.trim().replace(/^["']|["']$/g, "")]);
                    setManualFileInput("");
                  }
                }}
                placeholder="或粘贴待还原文件/文件夹路径后回车"
                className="flex-1 rounded-lg border border-stone-200 bg-stone-50 px-3 py-1.5 outline-none focus:border-teal-600 focus:bg-white"
              />
            </div>

            {queuedFiles.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {queuedFiles.map((f) => (
                  <span
                    key={f}
                    className="inline-flex items-center gap-1 rounded-md bg-stone-100 px-2 py-1 text-[11px] font-medium text-stone-700"
                  >
                    {fileNameOnly(f)}
                    <button
                      type="button"
                      onClick={() => setQueuedFiles((prev) => prev.filter((x) => x !== f))}
                      className="text-stone-400 hover:text-rose-600"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}

            <div>
              <label className="mb-1 block font-medium text-stone-700">
                {isBatchRestore ? "批量还原输出目录" : "还原后导出路径"}
              </label>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={isBatchRestore ? outputDir : outputFile}
                  onChange={(e) =>
                    isBatchRestore
                      ? setOutputDir(e.target.value)
                      : setOutputFile(e.target.value)
                  }
                  placeholder={isBatchRestore ? "输出文件夹路径" : "输出新文件路径"}
                  className="w-full rounded-lg border border-stone-200 bg-stone-50 px-3 py-2 outline-none focus:border-teal-600 focus:bg-white"
                />
                {isTauriRuntime() && (
                  <button
                    type="button"
                    onClick={async () => {
                      if (isBatchRestore) {
                        const d = await pickFolder();
                        if (d) setOutputDir(d);
                      } else {
                        const p = await pickSaveFile(outputFile);
                        if (p) setOutputFile(p);
                      }
                    }}
                    className="shrink-0 rounded-lg border border-stone-200 px-3 py-2 font-medium text-stone-700 hover:bg-stone-50"
                  >
                    {isBatchRestore ? "选目录" : "另存为"}
                  </button>
                )}
              </div>
            </div>

            <button
              type="button"
              disabled={loading || queuedFiles.length === 0}
              onClick={handleRestoreFiles}
              className="inline-flex items-center gap-2 rounded-lg bg-teal-700 px-5 py-2 font-semibold text-white hover:bg-teal-800 disabled:opacity-60"
            >
              {loading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <RotateCcw className="h-4 w-4" />
              )}
              {isBatchRestore ? "执行批量文件还原" : "执行文件还原"}
            </button>
          </div>

          {result?.output_path && (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900">
              还原完成（共替换 {result.replaced_count} 处）：{" "}
              <span className="font-mono font-semibold">{result.output_path}</span>
            </div>
          )}

          {batchResult && (
            <div className="space-y-2 rounded-lg border border-emerald-200 bg-emerald-50/70 p-3 text-xs">
              <div className="font-semibold text-emerald-900">
                批量还原完成：{batchResult.succeeded_files}/{batchResult.total_files} 成功 →{" "}
                <span className="font-mono">{batchResult.output_dir}</span>
              </div>
              <div className="space-y-1 text-[11px]">
                {batchResult.outcomes.map((o) => (
                  <div key={o.input_path} className="flex justify-between rounded bg-white px-2 py-1">
                    <span>
                      {fileNameOnly(o.input_path)} → {fileNameOnly(o.output_path)}
                    </span>
                    <span className={o.error ? "text-rose-700" : "text-emerald-700"}>
                      {o.error ? `失败：${o.error}` : `还原 ${o.replaced_count} 处`}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
