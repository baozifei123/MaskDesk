import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Columns2,
  Eye,
  Image as ImageIcon,
  Pencil,
  Plus,
  Search,
  ShieldOff,
  X,
} from "lucide-react";
import {
  CATEGORY_META,
  type EntityCategory,
  type ManualRedactionBox,
  type MaskMode,
  type ScanFinding,
} from "../types/maskdesk";
import { VisualRedactionCanvas } from "./VisualRedactionCanvas";

interface HighlightPreviewProps {
  text: string;
  findings: ScanFinding[];
  maskMode: MaskMode;
  activeFindingId?: string | null;
  visualFilePath?: string | null;
  manualBoxes?: ManualRedactionBox[];
  onSelectFinding?: (id: string) => void;
  onAddManualTerm: (term: string, category: EntityCategory) => void;
  onAttachAliasToFinding?: (findingId: string, alias: string) => void;
  onUncheckFinding?: (findingId: string) => void;
  onRenameFinding?: (findingId: string, nextText: string) => void;
  onChangeFindingCategory?: (findingId: string, nextCat: EntityCategory) => void;
  onWhitelistFindingById?: (findingId: string) => void;
  onAddManualBox?: (box: ManualRedactionBox) => void;
  onRemoveManualBox?: (boxId: string) => void;
  onClearPageBoxes?: (filePath: string, page: number) => void;
}

interface Segment {
  text: string;
  finding?: ScanFinding;
  previewReplacement?: string;
  searchMissed?: boolean;
  searchCovered?: boolean;
}

const EDITABLE_CATEGORIES: EntityCategory[] = [
  "COMPANY",
  "PERSON",
  "LOCATION",
  "PHONE",
  "ID_CARD",
  "BANK_CARD",
  "CREDIT_CODE",
  "EMAIL",
  "CONTRACT_NO",
  "LICENSE_PLATE",
  "PASSPORT",
  "SECRET",
  "CUSTOM",
];

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function previewIrreversible(text: string, cat: EntityCategory): string {
  const n = text.length;
  if (cat === "PHONE" && n >= 7) return `${text.slice(0, 3)}****${text.slice(-4)}`;
  if (cat === "PERSON") return `${text[0]}${"*".repeat(Math.max(1, n - 1))}`;
  if (n <= 4) return `${text[0]}**${text[n - 1] ?? ""}`;
  return `${text.slice(0, 2)}***${text.slice(-2)}`;
}

export const HighlightPreview: React.FC<HighlightPreviewProps> = ({
  text,
  findings,
  maskMode,
  activeFindingId,
  visualFilePath,
  manualBoxes = [],
  onSelectFinding,
  onAddManualTerm,
  onAttachAliasToFinding,
  onUncheckFinding,
  onRenameFinding,
  onChangeFindingCategory,
  onWhitelistFindingById,
  onAddManualBox,
  onRemoveManualBox,
  onClearPageBoxes,
}) => {
  const [selectedText, setSelectedText] = useState("");
  const [manualCategory, setManualCategory] = useState<EntityCategory>("COMPANY");
  const [attachTargetId, setAttachTargetId] = useState<string>("");
  const [viewMode, setViewMode] = useState<"highlight" | "diff" | "visual">("highlight");

  // Search verifier state (Green = covered by selected findings, Red = missed!)
  const [verifyQuery, setVerifyQuery] = useState("");
  const [verifyRegex, setVerifyRegex] = useState(false);

  // Occurrence navigation & auto-scroll state
  const highlightContainerRef = useRef<HTMLDivElement | null>(null);
  const [activeOccIdx, setActiveOccIdx] = useState(0);
  const [activeOccTotal, setActiveOccTotal] = useState(0);

  // In-place highlight popover state (click any highlighted term in text!)
  const [popover, setPopover] = useState<{
    findingId: string;
    token: string;
    top: number;
    left: number;
    editing: boolean;
    draft: string;
  } | null>(null);

  // If visualFilePath disappears (e.g. switched to .docx), leave visual tab cleanly
  useEffect(() => {
    if (!visualFilePath && viewMode === "visual") {
      setViewMode("highlight");
    }
  }, [visualFilePath, viewMode]);

  // Close popover on Escape
  useEffect(() => {
    if (!popover) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPopover(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [popover]);

  const display = useMemo(
    () =>
      text.length > 120_000
        ? text.slice(0, 120_000) +
          "\n\n…（预览已截断，完整文档将在执行脱敏时全部处理）"
        : text,
    [text]
  );

  // Build deterministic preview token map for selected findings
  const { termMap, replacementMap } = useMemo(() => {
    const tMap = new Map<string, ScanFinding>();
    const rMap = new Map<string, string>();
    const counters = new Map<EntityCategory, number>();

    for (const f of findings) {
      if (!f.selected) continue;
      const idx = (counters.get(f.category) ?? 0) + 1;
      counters.set(f.category, idx);
      const prefix = CATEGORY_META[f.category]?.tokenPrefix ?? "敏感项";
      const token =
        maskMode === "REVERSIBLE"
          ? `[${prefix}_${String(idx).padStart(2, "0")}]`
          : previewIrreversible(f.canonical_text, f.category);

      if (f.canonical_text) {
        tMap.set(f.canonical_text, f);
        rMap.set(f.canonical_text, token);
      }
      for (const alias of f.aliases) {
        if (alias && !tMap.has(alias)) {
          tMap.set(alias, f);
          rMap.set(alias, token);
        }
      }
    }
    return { termMap: tMap, replacementMap: rMap };
  }, [findings, maskMode]);

  // Split text into highlighted segments + compute search verifier green/red hits
  const { segments, coveredHits, missedHits, missedDistinctTerms } = useMemo(() => {
    const terms = Array.from(termMap.keys()).sort((a, b) => b.length - a.length);
    const baseSegments: Segment[] = [];

    if (!display || terms.length === 0) {
      baseSegments.push({ text: display });
    } else {
      const regex = new RegExp(terms.map(escapeRegExp).join("|"), "g");
      let lastIdx = 0;
      let match: RegExpExecArray | null;
      while ((match = regex.exec(display)) !== null) {
        if (match.index > lastIdx) {
          baseSegments.push({ text: display.slice(lastIdx, match.index) });
        }
        const matchedStr = match[0];
        baseSegments.push({
          text: matchedStr,
          finding: termMap.get(matchedStr),
          previewReplacement: replacementMap.get(matchedStr) ?? "[已脱敏]",
        });
        lastIdx = match.index + matchedStr.length;
      }
      if (lastIdx < display.length) {
        baseSegments.push({ text: display.slice(lastIdx) });
      }
    }

    const q = verifyQuery.trim();
    if (!q) {
      return {
        segments: baseSegments,
        coveredHits: 0,
        missedHits: 0,
        missedDistinctTerms: [] as string[],
      };
    }

    let qRegex: RegExp | null = null;
    try {
      qRegex = new RegExp(verifyRegex ? q : escapeRegExp(q), "gi");
    } catch {
      return {
        segments: baseSegments,
        coveredHits: 0,
        missedHits: 0,
        missedDistinctTerms: [] as string[],
      };
    }

    let covered = 0;
    let missed = 0;
    const missedSet = new Set<string>();
    const out: Segment[] = [];

    for (const seg of baseSegments) {
      if (seg.finding) {
        const m = seg.text.match(qRegex);
        if (m && m.length > 0) {
          covered += m.length;
          out.push({ ...seg, searchCovered: true });
        } else {
          out.push(seg);
        }
      } else {
        let last = 0;
        let m: RegExpExecArray | null;
        qRegex.lastIndex = 0;
        while ((m = qRegex.exec(seg.text)) !== null) {
          if (m[0].length === 0) break;
          if (m.index > last) {
            out.push({ text: seg.text.slice(last, m.index) });
          }
          missed += 1;
          missedSet.add(m[0]);
          out.push({ text: m[0], searchMissed: true });
          last = m.index + m[0].length;
        }
        if (last < seg.text.length) {
          out.push({ text: seg.text.slice(last) });
        }
      }
    }

    return {
      segments: out,
      coveredHits: covered,
      missedHits: missed,
      missedDistinctTerms: Array.from(missedSet),
    };
  }, [display, termMap, replacementMap, verifyQuery, verifyRegex]);

  // Auto-scroll left preview to matching occurrence whenever activeFindingId changes!
  const scrollToOccurrence = (findingId: string, index: number) => {
    const container = highlightContainerRef.current;
    if (!container) return;
    const marks = Array.from(
      container.querySelectorAll<HTMLElement>(`mark[data-finding-id="${CSS.escape(findingId)}"]`)
    );
    setActiveOccTotal(marks.length);
    if (marks.length === 0) {
      setActiveOccIdx(0);
      return;
    }
    const clamped = ((index % marks.length) + marks.length) % marks.length;
    setActiveOccIdx(clamped);
    marks[clamped].scrollIntoView({ behavior: "smooth", block: "center" });
  };

  useEffect(() => {
    if (!activeFindingId || viewMode !== "highlight") {
      setActiveOccTotal(0);
      setActiveOccIdx(0);
      return;
    }
    const timer = window.setTimeout(() => {
      scrollToOccurrence(activeFindingId, 0);
    }, 30);
    return () => window.clearTimeout(timer);
  }, [activeFindingId, viewMode, display]);

  const handleMouseUp = () => {
    const sel = window.getSelection()?.toString().trim() ?? "";
    if (sel.length >= 2 && sel.length <= 60 && !sel.includes("\n")) {
      setSelectedText(sel);
      setPopover(null);
    } else {
      setSelectedText("");
    }
  };

  const handleMarkClick = (
    e: React.MouseEvent<HTMLElement>,
    finding: ScanFinding,
    token: string
  ) => {
    e.stopPropagation();
    onSelectFinding?.(finding.id);
    const container = highlightContainerRef.current;
    if (!container) return;
    const cRect = container.getBoundingClientRect();
    const mRect = e.currentTarget.getBoundingClientRect();
    const relTop = mRect.bottom - cRect.top + container.scrollTop + 6;
    const relLeft = Math.max(
      8,
      Math.min(cRect.width - 330, mRect.left - cRect.left)
    );
    setPopover({
      findingId: finding.id,
      token,
      top: relTop,
      left: relLeft,
      editing: false,
      draft: finding.canonical_text,
    });
  };

  const handleBatchAddMissed = () => {
    for (const t of missedDistinctTerms) {
      onAddManualTerm(t, "CUSTOM");
    }
  };

  const activeFindingObj = useMemo(
    () => findings.find((f) => f.id === activeFindingId) ?? null,
    [findings, activeFindingId]
  );

  const popoverFinding = useMemo(
    () => (popover ? findings.find((f) => f.id === popover.findingId) ?? null : null),
    [popover, findings]
  );

  const visualFileBoxesCount = useMemo(() => {
    if (!visualFilePath) return 0;
    const base = visualFilePath.split(/[/\\]/).pop();
    return manualBoxes.filter(
      (b) => b.file_path === visualFilePath || b.file_path.split(/[/\\]/).pop() === base
    ).length;
  }, [manualBoxes, visualFilePath]);

  const selectedEntitiesForAlias = useMemo(
    () => findings.filter((f) => f.selected).slice(0, 60),
    [findings]
  );

  return (
    <div className="flex h-full flex-col">
      {/* Top Bar: Search Verifier + View Mode Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 bg-stone-50/90 px-3 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="relative flex items-center">
            <Search className="pointer-events-none absolute left-2 h-3.5 w-3.5 text-stone-400" />
            <input
              type="text"
              value={verifyQuery}
              onChange={(e) => setVerifyQuery(e.target.value)}
              placeholder="搜索核对（绿=已覆盖 / 红=漏网）"
              className="w-52 rounded-md border border-stone-200 bg-white py-1 pr-2 pl-7 text-[11px] text-stone-800 outline-none focus:border-teal-600"
            />
          </div>
          <label
            className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-1 text-[11px] text-stone-500 hover:bg-stone-200/60"
            title="使用正则表达式核对"
          >
            <input
              type="checkbox"
              checked={verifyRegex}
              onChange={(e) => setVerifyRegex(e.target.checked)}
              className="accent-teal-700"
            />
            正则
          </label>

          {verifyQuery.trim() && (
            <div className="flex items-center gap-1.5 text-[11px]">
              <span className="rounded bg-emerald-100 px-1.5 py-0.5 font-semibold text-emerald-800">
                已覆盖 {coveredHits}
              </span>
              <span
                className={`rounded px-1.5 py-0.5 font-semibold ${
                  missedHits > 0
                    ? "bg-rose-100 text-rose-800"
                    : "bg-stone-100 text-stone-500"
                }`}
              >
                漏网 {missedHits}
              </span>
              {missedHits > 0 && (
                <button
                  type="button"
                  onClick={handleBatchAddMissed}
                  className="inline-flex items-center gap-0.5 rounded bg-rose-600 px-2 py-0.5 font-medium text-white hover:bg-rose-700"
                >
                  <Plus className="h-3 w-3" />
                  一键补录漏网
                </button>
              )}
            </div>
          )}
        </div>

        {/* View Mode Switch (including 3rd Visual Canvas tab for images/PDFs!) */}
        <div className="inline-flex rounded-md bg-stone-200/70 p-0.5 text-[11px] font-medium">
          <button
            type="button"
            onClick={() => setViewMode("highlight")}
            className={`inline-flex items-center gap-1 rounded px-2 py-0.5 ${
              viewMode === "highlight" ? "bg-white text-stone-900 shadow-xs" : "text-stone-600"
            }`}
          >
            <Eye className="h-3 w-3" />
            原文高亮
          </button>
          <button
            type="button"
            onClick={() => setViewMode("diff")}
            className={`inline-flex items-center gap-1 rounded px-2 py-0.5 ${
              viewMode === "diff" ? "bg-white text-stone-900 shadow-xs" : "text-stone-600"
            }`}
          >
            <Columns2 className="h-3 w-3" />
            双栏对照
          </button>
          {visualFilePath && (
            <button
              type="button"
              onClick={() => setViewMode("visual")}
              title="查看原图/PDF 页面并鼠标拖拽画红框手动遮挡公章、手写签名或 Logo"
              className={`inline-flex items-center gap-1 rounded px-2 py-0.5 ${
                viewMode === "visual"
                  ? "bg-rose-600 text-white shadow-xs"
                  : "text-rose-700 hover:bg-rose-50"
              }`}
            >
              <ImageIcon className="h-3 w-3" />
              原图/红章框选{visualFileBoxesCount > 0 ? ` (${visualFileBoxesCount})` : ""}
            </button>
          )}
        </div>
      </div>

      {/* Occurrence Stepper Strip when navigating a selected finding */}
      {viewMode === "highlight" && activeFindingObj && activeOccTotal > 0 && (
        <div className="flex items-center justify-between border-b border-teal-100 bg-teal-50/60 px-3 py-1 text-[11px] text-teal-900">
          <span className="truncate">
            定位高亮：<strong>“{activeFindingObj.canonical_text}”</strong>（单击原文高亮词可直接就地取消或改词）
          </span>
          <div className="flex shrink-0 items-center gap-1 font-mono">
            <button
              type="button"
              onClick={() => scrollToOccurrence(activeFindingObj.id, activeOccIdx - 1)}
              className="rounded p-0.5 hover:bg-teal-100"
              title="上一处"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <span>
              {activeOccIdx + 1} / {activeOccTotal}
            </span>
            <button
              type="button"
              onClick={() => scrollToOccurrence(activeFindingObj.id, activeOccIdx + 1)}
              className="rounded p-0.5 hover:bg-teal-100"
              title="下一处"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Floating Manual Selection Add / Attach-Alias Bar */}
      {selectedText && viewMode !== "visual" && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-teal-200 bg-teal-50 px-3.5 py-1.5 text-xs">
          <span className="max-w-[200px] truncate font-medium text-teal-900">
            已划选：“{selectedText}”
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <select
              value={manualCategory}
              onChange={(e) => setManualCategory(e.target.value as EntityCategory)}
              className="rounded border border-teal-200 bg-white px-1.5 py-0.5 text-[11px] text-stone-700 outline-none"
            >
              <option value="COMPANY">公司/机构</option>
              <option value="PERSON">人物</option>
              <option value="LOCATION">地址</option>
              <option value="CUSTOM">自定义敏感词</option>
            </select>
            <button
              type="button"
              onClick={() => {
                onAddManualTerm(selectedText, manualCategory);
                setSelectedText("");
                window.getSelection()?.removeAllRanges();
              }}
              className="inline-flex items-center gap-1 rounded bg-teal-700 px-2.5 py-0.5 text-[11px] font-medium text-white hover:bg-teal-800"
            >
              <Plus className="h-3 w-3" />
              新增敏感项
            </button>

            {onAttachAliasToFinding && selectedEntitiesForAlias.length > 0 && (
              <>
                <span className="text-stone-300">|</span>
                <select
                  value={attachTargetId}
                  onChange={(e) => setAttachTargetId(e.target.value)}
                  className="max-w-[140px] rounded border border-sky-200 bg-white px-1.5 py-0.5 text-[11px] text-stone-700 outline-none"
                >
                  <option value="">归入已有简称…</option>
                  {selectedEntitiesForAlias.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.canonical_text}
                    </option>
                  ))}
                </select>
                {attachTargetId && (
                  <button
                    type="button"
                    onClick={() => {
                      onAttachAliasToFinding(attachTargetId, selectedText);
                      setSelectedText("");
                      setAttachTargetId("");
                      window.getSelection()?.removeAllRanges();
                    }}
                    className="rounded bg-sky-700 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-sky-800"
                  >
                    归入简称
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {/* Body: Highlight / Diff / Visual Stamp Canvas */}
      {viewMode === "visual" && visualFilePath ? (
        <div className="min-h-0 flex-1 overflow-hidden">
          <VisualRedactionCanvas
            filePath={visualFilePath}
            boxes={manualBoxes}
            onAddBox={(b) => onAddManualBox?.(b)}
            onRemoveBox={(id) => onRemoveManualBox?.(id)}
            onClearPageBoxes={(fp, pg) => onClearPageBoxes?.(fp, pg)}
          />
        </div>
      ) : viewMode === "highlight" ? (
        <div
          ref={highlightContainerRef}
          onMouseUp={handleMouseUp}
          onClick={() => setPopover(null)}
          className="relative flex-1 overflow-y-auto whitespace-pre-wrap break-words bg-white p-4 text-[13.5px] leading-7 text-stone-800"
        >
          {segments.map((seg, idx) => {
            if (seg.searchMissed) {
              return (
                <mark
                  key={idx}
                  title="搜索核对发现漏网词！点击上方“一键补录漏网”或手动加入"
                  className="rounded-sm bg-rose-200 px-0.5 font-semibold text-rose-950 underline decoration-rose-600 decoration-wavy"
                >
                  {seg.text}
                </mark>
              );
            }
            if (!seg.finding) {
              return <React.Fragment key={idx}>{seg.text}</React.Fragment>;
            }
            const meta = CATEGORY_META[seg.finding.category] ?? CATEGORY_META.CUSTOM;
            const isActive = activeFindingId === seg.finding.id;
            return (
              <mark
                key={idx}
                data-finding-id={seg.finding.id}
                onClick={(e) => handleMarkClick(e, seg.finding!, seg.previewReplacement ?? "")}
                title={`单击就地操作 · ${meta.label} · ${seg.finding.canonical_text} → ${seg.previewReplacement}`}
                className={`cursor-pointer rounded-sm px-0.5 transition-all ${
                  seg.searchCovered
                    ? "bg-emerald-200 text-emerald-950 ring-2 ring-emerald-500"
                    : meta.highlight
                } ${isActive ? "ring-2 ring-teal-600 ring-offset-1" : "hover:opacity-85"}`}
              >
                {seg.text}
              </mark>
            );
          })}

          {/* In-Place Floating Action Popover on Clicked Highlight */}
          {popover && popoverFinding && (
            <div
              style={{ top: popover.top, left: popover.left }}
              onClick={(e) => e.stopPropagation()}
              className="absolute z-30 w-80 rounded-xl border border-stone-200 bg-white p-2.5 text-xs shadow-xl ring-1 ring-black/5"
            >
              <div className="flex items-center justify-between gap-2 border-b border-stone-100 pb-1.5">
                <div className="min-w-0 truncate">
                  <span className="font-semibold text-stone-900">{popoverFinding.canonical_text}</span>
                  <span className="ml-1.5 rounded bg-teal-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-800">
                    → {popover.token}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setPopover(null)}
                  className="rounded p-0.5 text-stone-400 hover:bg-stone-100 hover:text-stone-700"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              {popover.editing ? (
                <div className="mt-2 flex items-center gap-1.5">
                  <input
                    type="text"
                    autoFocus
                    value={popover.draft}
                    onChange={(e) =>
                      setPopover((p) => (p ? { ...p, draft: e.target.value } : null))
                    }
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && popover.draft.trim()) {
                        onRenameFinding?.(popoverFinding.id, popover.draft.trim());
                        setPopover(null);
                      }
                    }}
                    className="flex-1 rounded border border-teal-500 px-2 py-1 text-xs outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => {
                      if (popover.draft.trim()) {
                        onRenameFinding?.(popoverFinding.id, popover.draft.trim());
                      }
                      setPopover(null);
                    }}
                    className="rounded bg-teal-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-teal-800"
                  >
                    确定
                  </button>
                </div>
              ) : (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
                  {onUncheckFinding && (
                    <button
                      type="button"
                      onClick={() => {
                        onUncheckFinding(popoverFinding.id);
                        setPopover(null);
                      }}
                      className="inline-flex items-center gap-1 rounded-md border border-stone-200 bg-stone-50 px-2 py-1 font-medium text-stone-700 hover:bg-amber-50 hover:text-amber-900"
                    >
                      <ShieldOff className="h-3 w-3" />
                      不脱敏
                    </button>
                  )}
                  {onRenameFinding && (
                    <button
                      type="button"
                      onClick={() =>
                        setPopover((p) => (p ? { ...p, editing: true } : null))
                      }
                      className="inline-flex items-center gap-1 rounded-md border border-stone-200 bg-stone-50 px-2 py-1 font-medium text-stone-700 hover:bg-teal-50 hover:text-teal-900"
                    >
                      <Pencil className="h-3 w-3" />
                      改词
                    </button>
                  )}
                  {onChangeFindingCategory && (
                    <select
                      value={popoverFinding.category}
                      onChange={(e) => {
                        onChangeFindingCategory(
                          popoverFinding.id,
                          e.target.value as EntityCategory
                        );
                      }}
                      className="rounded-md border border-stone-200 bg-stone-50 px-1.5 py-1 text-[11px] text-stone-700 outline-none focus:border-teal-600"
                    >
                      {EDITABLE_CATEGORIES.map((c) => (
                        <option key={c} value={c}>
                          改为：{CATEGORY_META[c]?.label ?? c}
                        </option>
                      ))}
                    </select>
                  )}
                  {onWhitelistFindingById && (
                    <button
                      type="button"
                      onClick={() => {
                        onWhitelistFindingById(popoverFinding.id);
                        setPopover(null);
                      }}
                      className="rounded-md border border-rose-200 bg-rose-50 px-2 py-1 font-medium text-rose-700 hover:bg-rose-100"
                    >
                      加白名单
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-2 divide-x divide-stone-200 overflow-hidden bg-white">
          <div
            onMouseUp={handleMouseUp}
            className="overflow-y-auto whitespace-pre-wrap break-words p-3.5 text-[12.5px] leading-6 text-stone-700"
          >
            <div className="mb-2 text-[11px] font-semibold text-stone-400 uppercase">
              原文（已高亮）
            </div>
            {segments.map((seg, idx) =>
              seg.finding ? (
                <mark
                  key={idx}
                  className={`rounded-sm px-0.5 ${(CATEGORY_META[seg.finding.category] ?? CATEGORY_META.CUSTOM).highlight}`}
                >
                  {seg.text}
                </mark>
              ) : seg.searchMissed ? (
                <mark key={idx} className="rounded-sm bg-rose-200 px-0.5 text-rose-950">
                  {seg.text}
                </mark>
              ) : (
                <React.Fragment key={idx}>{seg.text}</React.Fragment>
              )
            )}
          </div>
          <div className="overflow-y-auto whitespace-pre-wrap break-words bg-stone-50/40 p-3.5 text-[12.5px] leading-6 text-stone-800">
            <div className="mb-2 text-[11px] font-semibold text-teal-700 uppercase">
              脱敏后实时效果预览
            </div>
            {segments.map((seg, idx) =>
              seg.finding ? (
                <span
                  key={idx}
                  className="rounded bg-teal-100 px-1 py-0.5 font-mono text-[11.5px] font-semibold text-teal-900"
                >
                  {seg.previewReplacement}
                </span>
              ) : (
                <React.Fragment key={idx}>{seg.text}</React.Fragment>
              )
            )}
          </div>
        </div>
      )}
    </div>
  );
};
