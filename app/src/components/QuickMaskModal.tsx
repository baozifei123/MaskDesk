import React, { useEffect, useState } from "react";
import { Check, Loader2, ShieldCheck, X } from "lucide-react";
import {
  api,
  readSystemClipboard,
  writeSystemClipboard,
} from "../api/client";
import { CATEGORY_META, type ScanFinding } from "../types/maskdesk";

interface QuickMaskModalProps {
  open: boolean;
  projectId: string;
  onClose: () => void;
  onCompleted: (summary: string) => void;
}

export const QuickMaskModal: React.FC<QuickMaskModalProps> = ({
  open,
  projectId,
  onClose,
  onCompleted,
}) => {
  const [clipText, setClipText] = useState("");
  const [findings, setFindings] = useState<ScanFinding[]>([]);
  const [loading, setLoading] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !projectId) return;
    let cancelled = false;
    setError(null);
    setLoading(true);
    setFindings([]);

    (async () => {
      try {
        const text = await readSystemClipboard();
        if (cancelled) return;
        setClipText(text);
        if (!text.trim()) {
          setError("当前剪贴板为空，请先复制需要脱敏的文字。");
          setLoading(false);
          return;
        }
        const res = await api.scanText(projectId, {
          text,
          source_name: "clipboard_quick.txt",
          enable_l2: true,
          enable_l3: false,
        });
        if (!cancelled) {
          setFindings(res.findings);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [open, projectId]);

  const handleConfirm = async () => {
    if (!clipText.trim() || applying) return;
    setApplying(true);
    try {
      const res = await api.maskText(projectId, {
        text: clipText,
        findings,
        mode: "REVERSIBLE",
        distinct_alias_tokens: false,
      });
      const outText = res.masked_text ?? clipText;
      await writeSystemClipboard(outText);
      const count = findings.filter((f) => f.selected).length;
      onCompleted(`剪贴板已脱敏（替换 ${count} 项），可直接 Ctrl+V 粘贴给 AI！`);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "Enter" && !loading && !applying && !error) {
        e.preventDefault();
        void handleConfirm();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  if (!open) return null;

  const selectedCount = findings.filter((f) => f.selected).length;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/45 p-4 backdrop-blur-xs">
      <div className="w-full max-w-xl overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-stone-200 bg-teal-900 px-4 py-3 text-white">
          <div className="flex items-center gap-2 text-xs font-semibold">
            <ShieldCheck className="h-4 w-4 text-teal-300" />
            剪贴板快捷脱敏（Ctrl+Shift+M）
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-teal-200 hover:bg-teal-800 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-3 p-4">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-xs text-stone-600">
              <Loader2 className="h-4 w-4 animate-spin text-teal-700" />
              正在快速扫描剪贴板敏感信息…
            </div>
          ) : error ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
              {error}
            </div>
          ) : (
            <>
              <div className="max-h-24 overflow-y-auto rounded-lg border border-stone-200 bg-stone-50 p-2.5 text-xs leading-5 text-stone-600">
                {clipText.slice(0, 400)}
                {clipText.length > 400 ? "…" : ""}
              </div>

              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-stone-800">
                  命中 {findings.length} 项（已选 {selectedCount} 项）
                </span>
                <span className="text-[11px] text-stone-400">
                  点击标签可取消勾选 · 按 Enter 立即脱敏回写剪贴板
                </span>
              </div>

              {findings.length === 0 ? (
                <div className="rounded-lg bg-emerald-50 p-3 text-xs text-emerald-800">
                  未检测到敏感实体，剪贴板内容可直接安全发送。
                </div>
              ) : (
                <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto">
                  {findings.map((f) => {
                    const meta = CATEGORY_META[f.category] ?? CATEGORY_META.CUSTOM;
                    return (
                      <button
                        key={f.id}
                        type="button"
                        onClick={() =>
                          setFindings((prev) =>
                            prev.map((x) =>
                              x.id === f.id ? { ...x, selected: !x.selected } : x
                            )
                          )
                        }
                        className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium ring-1 transition-all ${
                          f.selected
                            ? `${meta.bg} ${meta.text} ${meta.ring}`
                            : "bg-stone-50 text-stone-400 ring-stone-200 line-through"
                        }`}
                      >
                        <span>{f.canonical_text}</span>
                        <span className="text-[10px] opacity-75">{meta.label}</span>
                      </button>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-stone-200 bg-stone-50 px-4 py-2.5 text-xs">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-stone-200 bg-white px-3 py-1.5 font-medium text-stone-600 hover:bg-stone-100"
          >
            取消 (Esc)
          </button>
          <button
            type="button"
            disabled={loading || applying || Boolean(error) || findings.length === 0}
            onClick={handleConfirm}
            className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-4 py-1.5 font-semibold text-white hover:bg-teal-800 disabled:bg-stone-300"
          >
            {applying ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Check className="h-3.5 w-3.5" />
            )}
            确认脱敏并写入剪贴板 (Enter)
          </button>
        </div>
      </div>
    </div>
  );
};
