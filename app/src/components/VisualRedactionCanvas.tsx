import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Loader2,
  RotateCcw,
  SquareDashedMousePointer,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api/client";
import type { ManualRedactionBox } from "../types/maskdesk";

interface VisualRedactionCanvasProps {
  filePath: string;
  boxes: ManualRedactionBox[];
  onAddBox: (box: ManualRedactionBox) => void;
  onRemoveBox: (boxId: string) => void;
  onClearPageBoxes: (filePath: string, page: number) => void;
}

const STAMP_LABELS = ["公章", "手写签名", "Logo", "二维码", "敏感区域"];

export const VisualRedactionCanvas: React.FC<VisualRedactionCanvasProps> = ({
  filePath,
  boxes,
  onAddBox,
  onRemoveBox,
  onClearPageBoxes,
}) => {
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState("1");
  const [totalPages, setTotalPages] = useState(1);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeLabel, setActiveLabel] = useState<string>("公章");

  // Drag drawing state in normalized [0..1] coordinates relative to rendered image
  const imgWrapRef = useRef<HTMLDivElement | null>(null);
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(null);
  const [dragCurr, setDragCurr] = useState<{ x: number; y: number } | null>(null);

  // Reset to page 1 and fetch authoritative totalPages from JSON page-meta API
  // (double insurance alongside X-Total-Pages response header)
  useEffect(() => {
    setPage(1);
    setPageInput("1");
    setTotalPages(1);
    let cancelled = false;
    api
      .getPreviewPageMeta(filePath)
      .then((meta) => {
        if (!cancelled && meta.pages > 0) {
          setTotalPages(meta.pages);
        }
      })
      .catch(() => {
        // Fallback to X-Total-Pages header from page-image
      });
    return () => {
      cancelled = true;
    };
  }, [filePath]);

  useEffect(() => {
    setPageInput(String(page));
  }, [page]);

  // Keyboard Left/Right arrow navigation across multi-page PDFs
  useEffect(() => {
    if (totalPages <= 1) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || target?.isContentEditable) {
        return;
      }
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setPage((p) => Math.max(1, p - 1));
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        setPage((p) => Math.min(totalPages, p + 1));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [totalPages]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    api
      .fetchPreviewPageImage(filePath, page)
      .then(({ blobUrl: url, totalPages: tot }) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        setBlobUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return url;
        });
        if (tot > 0) {
          setTotalPages((prev) => Math.max(prev, tot));
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [filePath, page]);

  useEffect(() => {
    return () => {
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
  }, [blobUrl]);

  const fileBoxes = useMemo(() => {
    const base = filePath.split(/[/\\]/).pop();
    return boxes.filter(
      (b) => b.file_path === filePath || b.file_path.split(/[/\\]/).pop() === base
    );
  }, [boxes, filePath]);

  const pageBoxes = useMemo(
    () => fileBoxes.filter((b) => b.page === page),
    [fileBoxes, page]
  );

  // Sorted list of pages that already have manual boxes, for quick jump & review
  const annotatedPages = useMemo(() => {
    const counts = new Map<number, number>();
    for (const b of fileBoxes) {
      counts.set(b.page, (counts.get(b.page) ?? 0) + 1);
    }
    return Array.from(counts.entries()).sort((a, b) => a[0] - b[0]);
  }, [fileBoxes]);

  const commitPageJump = () => {
    const parsed = Number.parseInt(pageInput.trim(), 10);
    if (Number.isNaN(parsed)) {
      setPageInput(String(page));
      return;
    }
    const clamped = Math.max(1, Math.min(totalPages, parsed));
    setPage(clamped);
    setPageInput(String(clamped));
  };

  const toNormalized = (e: React.MouseEvent): { x: number; y: number } | null => {
    const el = imgWrapRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
    };
  };

  const handleMouseDown = (e: React.MouseEvent) => {
    if (e.button !== 0) return;
    const pt = toNormalized(e);
    if (!pt) return;
    e.preventDefault();
    setDragStart(pt);
    setDragCurr(pt);
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (!dragStart) return;
    const pt = toNormalized(e);
    if (pt) setDragCurr(pt);
  };

  const finishDrag = () => {
    if (!dragStart || !dragCurr) {
      setDragStart(null);
      setDragCurr(null);
      return;
    }
    const x1 = Math.min(dragStart.x, dragCurr.x);
    const x2 = Math.max(dragStart.x, dragCurr.x);
    const y1 = Math.min(dragStart.y, dragCurr.y);
    const y2 = Math.max(dragStart.y, dragCurr.y);
    setDragStart(null);
    setDragCurr(null);

    // Ignore accidental tiny clicks (<1% width or height)
    if (x2 - x1 < 0.012 || y2 - y1 < 0.012) return;

    onAddBox({
      id: `mbox_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
      file_path: filePath,
      page,
      x1: Number(x1.toFixed(4)),
      y1: Number(y1.toFixed(4)),
      x2: Number(x2.toFixed(4)),
      y2: Number(y2.toFixed(4)),
      label: activeLabel,
    });
  };

  const draftRect =
    dragStart && dragCurr
      ? {
          left: `${Math.min(dragStart.x, dragCurr.x) * 100}%`,
          top: `${Math.min(dragStart.y, dragCurr.y) * 100}%`,
          width: `${Math.abs(dragCurr.x - dragStart.x) * 100}%`,
          height: `${Math.abs(dragCurr.y - dragStart.y) * 100}%`,
        }
      : null;

  return (
    <div className="flex h-full flex-col bg-stone-100/80">
      {/* Toolbar: Label Picker + Page Switcher + Undo/Clear */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 bg-white px-3 py-1.5 text-[11px]">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1 font-semibold text-rose-700">
            <SquareDashedMousePointer className="h-3.5 w-3.5" />
            拖拽画红框遮挡：
          </span>
          {STAMP_LABELS.map((lbl) => (
            <button
              key={lbl}
              type="button"
              onClick={() => setActiveLabel(lbl)}
              className={`rounded px-2 py-0.5 font-medium transition-colors ${
                activeLabel === lbl
                  ? "bg-rose-600 text-white"
                  : "bg-stone-100 text-stone-600 hover:bg-stone-200"
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          {totalPages > 1 && (
            <div
              className="inline-flex items-center gap-1 rounded-md border border-stone-200 bg-stone-50 px-1.5 py-0.5 font-mono text-[11px]"
              title="支持键盘 ← / → 键翻页，或直接输入页码回车跳转"
            >
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="rounded p-0.5 hover:bg-stone-200 disabled:opacity-40"
                title="上一页 (←)"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
              </button>
              <span className="inline-flex items-center gap-1 text-stone-600">
                第
                <input
                  type="text"
                  inputMode="numeric"
                  value={pageInput}
                  onChange={(e) => setPageInput(e.target.value.replace(/[^\d]/g, ""))}
                  onBlur={commitPageJump}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitPageJump();
                      (e.target as HTMLInputElement).blur();
                    }
                  }}
                  aria-label="跳转页码"
                  className="w-9 rounded border border-stone-300 bg-white px-1 py-0 text-center font-mono text-[11px] font-semibold text-stone-800 outline-none focus:border-teal-600"
                />
                / {totalPages} 页
              </span>
              <button
                type="button"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                className="rounded p-0.5 hover:bg-stone-200 disabled:opacity-40"
                title="下一页 (→)"
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {pageBoxes.length > 0 && (
            <>
              <button
                type="button"
                onClick={() => {
                  const last = pageBoxes[pageBoxes.length - 1];
                  if (last?.id) onRemoveBox(last.id);
                }}
                className="inline-flex items-center gap-1 rounded border border-stone-200 bg-white px-2 py-0.5 text-stone-600 hover:bg-stone-100"
              >
                <RotateCcw className="h-3 w-3" />
                撤销上框
              </button>
              <button
                type="button"
                onClick={() => onClearPageBoxes(filePath, page)}
                className="inline-flex items-center gap-1 rounded border border-rose-200 bg-rose-50 px-2 py-0.5 text-rose-700 hover:bg-rose-100"
              >
                <Trash2 className="h-3 w-3" />
                清空本页 ({pageBoxes.length})
              </button>
            </>
          )}
        </div>
      </div>

      {/* Quick-jump bar for pages that already have redaction boxes */}
      {totalPages > 1 && annotatedPages.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-stone-200 bg-rose-50/50 px-3 py-1 text-[11px]">
          <span className="font-medium text-rose-800">
            已框选页 ({fileBoxes.length} 框)：
          </span>
          {annotatedPages.map(([pNum, cnt]) => (
            <button
              key={pNum}
              type="button"
              onClick={() => setPage(pNum)}
              className={`rounded px-1.5 py-0.5 font-mono transition-colors ${
                pNum === page
                  ? "bg-rose-600 font-semibold text-white"
                  : "bg-white text-rose-700 ring-1 ring-rose-200 hover:bg-rose-100"
              }`}
            >
              第 {pNum} 页 ({cnt})
            </button>
          ))}
        </div>
      )}

      {/* Scrollable Interactive Image Surface */}
      <div
        className="flex flex-1 items-start justify-center overflow-auto p-4 select-none"
        onMouseUp={finishDrag}
        onMouseLeave={() => dragStart && finishDrag()}
      >
        {loading ? (
          <div className="flex flex-col items-center gap-2 py-20 text-xs text-stone-500">
            <Loader2 className="h-5 w-5 animate-spin text-teal-700" />
            正在渲染原图预览…
          </div>
        ) : error ? (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
            {error}
          </div>
        ) : blobUrl ? (
          <div
            ref={imgWrapRef}
            onMouseDown={handleMouseDown}
            onMouseMove={handleMouseMove}
            className="relative inline-block max-w-full cursor-crosshair shadow-md ring-1 ring-stone-300"
          >
            <img
              src={blobUrl}
              alt="原图预览"
              draggable={false}
              className="block max-h-[68vh] w-auto max-w-full select-none"
            />

            {/* Existing user-drawn redaction boxes */}
            {pageBoxes.map((b, i) => (
              <div
                key={b.id ?? i}
                style={{
                  left: `${b.x1 * 100}%`,
                  top: `${b.y1 * 100}%`,
                  width: `${(b.x2 - b.x1) * 100}%`,
                  height: `${(b.y2 - b.y1) * 100}%`,
                }}
                onMouseDown={(e) => e.stopPropagation()}
                className="group absolute border-2 border-rose-600 bg-rose-500/25"
              >
                <span className="absolute -top-5 left-0 inline-flex items-center gap-1 rounded bg-rose-600 px-1.5 py-0.5 text-[10px] font-semibold whitespace-nowrap text-white shadow-xs">
                  {b.label} #{i + 1}
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      if (b.id) onRemoveBox(b.id);
                    }}
                    className="rounded hover:bg-rose-800"
                    title="移除此遮挡框"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </span>
              </div>
            ))}

            {/* Active drag preview rectangle */}
            {draftRect && (
              <div
                style={draftRect}
                className="pointer-events-none absolute border-2 border-dashed border-rose-600 bg-rose-500/20"
              />
            )}
          </div>
        ) : null}
      </div>

      <div className="border-t border-stone-200 bg-white/90 px-3 py-1.5 text-[11px] text-stone-500">
        提示：直接在图片上按住鼠标左键拖拽框选<strong>红色公章、手写签名、公司 Logo 或二维码</strong>，执行脱敏时将对框内像素进行物理销毁（不留原图底片）。
      </div>
    </div>
  );
};
