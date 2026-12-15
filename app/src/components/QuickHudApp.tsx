import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Ban,
  Check,
  Eye,
  Flame,
  FolderKanban,
  Loader2,
  MapPin,
  Plus,
  Shield,
  ShieldCheck,
  Table2,
  X,
} from "lucide-react";
import {
  api,
  getFirewallRuntimeState,
  hideHudAndRestoreFocus,
  openMainWindow,
  readSystemClipboard,
  showNativeToast,
  updateFirewallRuntimeState,
  writeSystemClipboard,
} from "../api/client";
import {
  CATEGORY_META,
  EPHEMERAL_PROJECT_ID,
  EPHEMERAL_PROJECT_NAME,
  type FirewallMode,
  type FirewallRuntimeState,
  type ProjectSummary,
  type ScanFinding,
} from "../types/maskdesk";

interface ProjectSlot {
  id: string;
  name: string;
  ephemeral?: boolean;
}

export const QuickHudApp: React.FC = () => {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string>(EPHEMERAL_PROJECT_ID);
  const [firewallMode, setFirewallMode] = useState<FirewallMode>("smart");
  const [silentMode, setSilentMode] = useState<boolean>(false);
  const [preserveMacroLocation, setPreserveMacroLocation] = useState<boolean>(true);

  const [clipText, setClipText] = useState<string>("");
  const [findings, setFindings] = useState<ScanFinding[]>([]);
  const [isTsv, setIsTsv] = useState<boolean>(false);
  const [tsvMeta, setTsvMeta] = useState<{ rows: number; cols: number }>({ rows: 0, cols: 0 });
  const [scaleTsvAmounts, setScaleTsvAmounts] = useState<boolean>(false);
  const [existingTokenMap, setExistingTokenMap] = useState<Record<string, string>>({});

  const [loading, setLoading] = useState<boolean>(true);
  const [applying, setApplying] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [showPreview, setShowPreview] = useState<boolean>(false);
  const [addingTerm, setAddingTerm] = useState<boolean>(false);
  const [manualTermInput, setManualTermInput] = useState<string>("");

  const scanSeqRef = useRef<number>(0);

  // Transparent background for frameless floating HUD window
  useEffect(() => {
    document.documentElement.style.background = "transparent";
    document.body.style.background = "transparent";
  }, []);

  const slots: ProjectSlot[] = useMemo(
    () => [
      { id: EPHEMERAL_PROJECT_ID, name: EPHEMERAL_PROJECT_NAME, ephemeral: true },
      ...projects.map((p) => ({ id: p.id, name: p.name })),
    ],
    [projects]
  );

  const currentSlot = useMemo(
    () => slots.find((s) => s.id === projectId) ?? slots[0],
    [slots, projectId]
  );

  const syncRuntimeState = useCallback(
    (
      nextPid: string,
      nextName: string,
      nextMode: FirewallMode,
      nextSilent: boolean,
      nextMacro: boolean
    ) => {
      const payload: FirewallRuntimeState = {
        active_project_id: nextPid,
        active_project_name: nextName,
        firewall_mode: nextMode,
        silent_mode: nextSilent,
        preserve_macro_location: nextMacro,
      };
      void updateFirewallRuntimeState(payload);
    },
    []
  );

  const runScan = useCallback(
    async (
      targetPid: string,
      targetMode: FirewallMode,
      targetMacro: boolean,
      overrideText?: string
    ) => {
      const seq = ++scanSeqRef.current;
      setLoading(true);
      setError(null);
      setNotice(null);
      try {
        const text = overrideText !== undefined ? overrideText : await readSystemClipboard();
        if (seq !== scanSeqRef.current) return;
        setClipText(text);
        if (!text.trim()) {
          setFindings([]);
          setIsTsv(false);
          setError("当前剪贴板为空，请先 Ctrl+C 复制需要脱敏的内容。");
          setLoading(false);
          return;
        }
        const res = await api.firewallScan({
          project_id: targetPid,
          text,
          firewall_mode: targetMode,
          preserve_macro_location: targetMacro,
        });
        if (seq !== scanSeqRef.current) return;
        setFindings(res.findings);
        setIsTsv(res.is_tsv);
        setTsvMeta({ rows: res.tsv_rows, cols: res.tsv_cols });
        setExistingTokenMap(res.existing_token_map ?? {});
        if (!res.is_tsv) setScaleTsvAmounts(false);
      } catch (err) {
        if (seq !== scanSeqRef.current) return;
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (seq === scanSeqRef.current) setLoading(false);
      }
    },
    []
  );

  const loadContextAndScan = useCallback(async () => {
    try {
      const [projList, fwState] = await Promise.all([
        api.listProjects().catch(() => [] as ProjectSummary[]),
        getFirewallRuntimeState(),
      ]);
      setProjects(projList);
      const validIds = new Set([EPHEMERAL_PROJECT_ID, ...projList.map((p) => p.id)]);
      const resolvedPid =
        fwState?.active_project_id && validIds.has(fwState.active_project_id)
          ? fwState.active_project_id
          : EPHEMERAL_PROJECT_ID;
      const resolvedMode: FirewallMode =
        fwState?.firewall_mode === "strict" ? "strict" : "smart";
      const resolvedSilent = Boolean(fwState?.silent_mode);
      const resolvedMacro =
        fwState?.preserve_macro_location !== undefined
          ? fwState.preserve_macro_location
          : true;

      setProjectId(resolvedPid);
      setFirewallMode(resolvedMode);
      setSilentMode(resolvedSilent);
      setPreserveMacroLocation(resolvedMacro);
      await runScan(resolvedPid, resolvedMode, resolvedMacro);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setLoading(false);
    }
  }, [runScan]);

  useEffect(() => {
    void loadContextAndScan();
    let unlistenOpen: (() => void) | null = null;
    let unlistenSync: (() => void) | null = null;
    (async () => {
      const { listen } = await import("@tauri-apps/api/event");
      unlistenOpen = await listen("maskdesk://hud-open", () => {
        void loadContextAndScan();
      });
      unlistenSync = await listen<FirewallRuntimeState>(
        "maskdesk://firewall-state-changed",
        (ev) => {
          const st = ev.payload;
          if (!st) return;
          setSilentMode(st.silent_mode);
        }
      );
    })();
    return () => {
      unlistenOpen?.();
      unlistenSync?.();
    };
  }, [loadContextAndScan]);

  const handleSwitchProject = useCallback(
    (nextPid: string) => {
      const nextSlot = slots.find((s) => s.id === nextPid) ?? slots[0];
      setProjectId(nextSlot.id);
      syncRuntimeState(
        nextSlot.id,
        nextSlot.name,
        firewallMode,
        silentMode,
        preserveMacroLocation
      );
      void runScan(nextSlot.id, firewallMode, preserveMacroLocation, clipText);
    },
    [slots, firewallMode, silentMode, preserveMacroLocation, clipText, syncRuntimeState, runScan]
  );

  const handleSwitchMode = useCallback(
    (nextMode: FirewallMode) => {
      setFirewallMode(nextMode);
      syncRuntimeState(
        currentSlot.id,
        currentSlot.name,
        nextMode,
        silentMode,
        preserveMacroLocation
      );
      void runScan(currentSlot.id, nextMode, preserveMacroLocation, clipText);
    },
    [currentSlot, silentMode, preserveMacroLocation, clipText, syncRuntimeState, runScan]
  );

  const handleToggleMacroLocation = useCallback(() => {
    const nextMacro = !preserveMacroLocation;
    setPreserveMacroLocation(nextMacro);
    syncRuntimeState(
      currentSlot.id,
      currentSlot.name,
      firewallMode,
      silentMode,
      nextMacro
    );
    void runScan(currentSlot.id, firewallMode, nextMacro, clipText);
  }, [currentSlot, firewallMode, silentMode, preserveMacroLocation, clipText, syncRuntimeState, runScan]);

  const handlePermanentWhitelist = useCallback(
    async (term: string, e: React.MouseEvent) => {
      e.stopPropagation();
      try {
        await api.addGlobalWhitelist(term);
        setFindings((prev) => prev.filter((f) => f.canonical_text !== term));
        setNotice(`已永久放行「${term}」（全局白名单生效）`);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    []
  );

  const handleConfirm = useCallback(async () => {
    if (!clipText.trim() || applying || loading) return;
    setApplying(true);
    try {
      const res = await api.firewallMask({
        project_id: currentSlot.id,
        text: clipText,
        findings,
        mode: "REVERSIBLE",
        scale_tsv_amounts: isTsv && scaleTsvAmounts,
      });
      await writeSystemClipboard(res.masked_text);
      await hideHudAndRestoreFocus();
      const tokenPreview =
        res.summary_tokens.length > 0
          ? `（${res.summary_tokens.slice(0, 3).join("、")}${res.summary_tokens.length > 3 ? " 等" : ""}）`
          : "";
      const scaleHint = res.scaled_cells > 0 ? ` · 缩放 ${res.scaled_cells} 数值格` : "";
      const toastMsg =
        res.replaced_count > 0 || res.scaled_cells > 0
          ? `已脱敏 ${res.replaced_count} 处${tokenPreview}${scaleHint}，可直接 Ctrl+V`
          : "未替换敏感词，剪贴板保持原文";
      await showNativeToast(res.project_name, toastMsg, "success");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  }, [clipText, applying, loading, currentSlot, findings, isTsv, scaleTsvAmounts]);

  const handleCancel = useCallback(() => {
    void hideHudAndRestoreFocus();
  }, []);

  const handleAddManualTerm = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      const term = manualTermInput.trim();
      if (!term) return;
      if (findings.some((f) => f.canonical_text === term)) {
        setFindings((prev) =>
          prev.map((f) => (f.canonical_text === term ? { ...f, selected: true } : f))
        );
      } else {
        const occurrences = clipText ? Math.max(1, clipText.split(term).length - 1) : 1;
        setFindings((prev) => [
          {
            id: `manual-${Date.now()}`,
            text: term,
            canonical_text: term,
            category: "CUSTOM",
            source: "MANUAL",
            confidence: 1.0,
            selected: true,
            occurrences,
            sample_contexts: [],
            aliases: [],
            source_files: [],
          },
          ...prev,
        ]);
      }
      setManualTermInput("");
      setAddingTerm(false);
      setNotice(`已手动补录「${term}」`);
    },
    [manualTermInput, findings, clipText]
  );

  // Local instant preview of what will be written to clipboard (true single-pass longest-first replacement)
  const liveMaskedPreview = useMemo(() => {
    if (!showPreview || !clipText) return "";
    const selected = findings.filter((f) => f.selected);
    if (selected.length === 0) return clipText;
    const counters: Record<string, number> = {};
    const lookup = new Map<string, string>();
    for (const f of selected) {
      const meta = CATEGORY_META[f.category] ?? CATEGORY_META.CUSTOM;
      let tok = existingTokenMap[f.canonical_text];
      if (!tok) {
        const next = (counters[f.category] ?? 0) + 1;
        counters[f.category] = next;
        tok = `[${meta.tokenPrefix}_新${String(next).padStart(2, "0")}]`;
      }
      if (f.canonical_text && !lookup.has(f.canonical_text)) {
        lookup.set(f.canonical_text, tok);
      }
      for (const a of f.aliases) {
        if (a && a !== f.canonical_text && !lookup.has(a)) {
          lookup.set(a, tok);
        }
      }
    }
    const keys = Array.from(lookup.keys()).sort((a, b) => b.length - a.length);
    if (keys.length === 0) return clipText;
    const escaped = keys.map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const re = new RegExp(escaped.join("|"), "g");
    return clipText.replace(re, (m) => lookup.get(m) ?? m);
  }, [showPreview, clipText, findings, existingTokenMap]);

  // Keyboard-first workflow: Esc cancel, Tab cycle project, Ctrl+P preview, Enter apply & return focus
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inInput =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT");

      if (e.key === "Escape") {
        e.preventDefault();
        if (addingTerm) {
          setAddingTerm(false);
          setManualTermInput("");
        } else {
          handleCancel();
        }
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "p") {
        e.preventDefault();
        setShowPreview((v) => !v);
      } else if (inInput) {
        return;
      } else if (e.key === "Tab" && slots.length > 1) {
        e.preventDefault();
        const idx = slots.findIndex((s) => s.id === projectId);
        const next = slots[(idx + 1) % slots.length];
        handleSwitchProject(next.id);
      } else if (e.key === "Enter" && !loading && !applying && !error) {
        e.preventDefault();
        void handleConfirm();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [slots, projectId, loading, applying, error, addingTerm, handleCancel, handleSwitchProject, handleConfirm]);

  const selectedCount = findings.filter((f) => f.selected).length;
  const isEphemeral = currentSlot.id === EPHEMERAL_PROJECT_ID;

  return (
    <div className="flex h-screen w-screen items-center justify-center bg-transparent p-2 select-none">
      <div className="flex h-full w-full flex-col overflow-hidden rounded-2xl border border-stone-300/90 bg-white shadow-2xl">
        {/* Top Project Context Banner (draggable) */}
        <div
          data-tauri-drag-region
          className={`flex items-center justify-between px-4 py-2.5 text-white ${
            isEphemeral
              ? "bg-gradient-to-r from-indigo-900 to-violet-800"
              : "bg-gradient-to-r from-teal-900 to-emerald-800"
          }`}
        >
          <div className="flex min-w-0 items-center gap-2">
            {isEphemeral ? (
              <Flame className="h-4 w-4 shrink-0 text-amber-300" />
            ) : (
              <FolderKanban className="h-4 w-4 shrink-0 text-teal-200" />
            )}
            <select
              value={projectId}
              onChange={(e) => handleSwitchProject(e.target.value)}
              className="max-w-[230px] cursor-pointer truncate rounded-md bg-white/15 px-2 py-0.5 text-xs font-semibold text-white outline-none ring-1 ring-white/25 hover:bg-white/25"
            >
              {slots.map((s) => (
                <option key={s.id} value={s.id} className="text-stone-900">
                  {s.ephemeral ? `⚡ ${s.name}` : `📁 ${s.name}`}
                </option>
              ))}
            </select>
            <span className="hidden rounded bg-black/20 px-1.5 py-0.5 text-[10px] text-white/85 sm:inline">
              Tab 切项目
            </span>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                void hideHudAndRestoreFocus();
                void openMainWindow();
              }}
              className="rounded px-2 py-0.5 text-[11px] text-white/80 hover:bg-white/15 hover:text-white"
            >
              主窗口
            </button>
            <button
              type="button"
              onClick={handleCancel}
              title="取消 (Esc)"
              className="rounded p-1 text-white/80 hover:bg-white/15 hover:text-white"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {/* Mode & Guardrail Strip */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 bg-stone-50 px-4 py-2 text-[11px]">
          <div className="flex items-center gap-1.5">
            <div className="inline-flex rounded-lg border border-stone-200 bg-white p-0.5">
              <button
                type="button"
                onClick={() => handleSwitchMode("smart")}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  firewallMode === "smart"
                    ? "bg-teal-800 text-white"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                智能平衡
              </button>
              <button
                type="button"
                onClick={() => handleSwitchMode("strict")}
                className={`rounded-md px-2 py-0.5 font-medium transition-colors ${
                  firewallMode === "strict"
                    ? "bg-teal-800 text-white"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                精准词库
              </button>
            </div>

            <button
              type="button"
              onClick={handleToggleMacroLocation}
              title="保留省市级宏观背景，仅脱敏详细街道门牌号"
              className={`inline-flex items-center gap-1 rounded-lg border px-2 py-0.5 font-medium transition-colors ${
                preserveMacroLocation
                  ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                  : "border-stone-200 bg-white text-stone-500"
              }`}
            >
              <MapPin className="h-3 w-3" />
              {preserveMacroLocation ? "保留省市" : "全地名脱敏"}
            </button>
          </div>

          {isTsv && (
            <label
              className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2 py-0.5 font-medium text-amber-900"
              title="保留 Excel 制表符列结构；勾选后同步等比缩放数值列（单向分析趋势，还原时仅恢复代号）"
            >
              <Table2 className="h-3 w-3 text-amber-700" />
              <span>
                表格 {tsvMeta.rows}×{tsvMeta.cols}
              </span>
              <input
                type="checkbox"
                checked={scaleTsvAmounts}
                onChange={(e) => setScaleTsvAmounts(e.target.checked)}
                className="h-3 w-3 accent-amber-700"
              />
              <span>缩放金额</span>
            </label>
          )}
        </div>

        {/* Body */}
        <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto px-4 py-3">
          {loading ? (
            <div className="flex flex-1 items-center justify-center gap-2 text-xs text-stone-600">
              <Loader2 className="h-4 w-4 animate-spin text-teal-700" />
              正在扫描剪贴板敏感实体…
            </div>
          ) : error ? (
            <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
              {error}
            </div>
          ) : (
            <>
              {/* Clipboard Snippet / Live Masked Preview */}
              <div className="shrink-0 overflow-hidden rounded-lg border border-stone-200 bg-stone-50">
                <div className="flex items-center justify-between border-b border-stone-200/70 bg-stone-100/70 px-2.5 py-1 text-[10px]">
                  <span className="font-medium text-stone-500">
                    {showPreview ? "脱敏输出实时预览（Ctrl+P 切回原文）" : "剪贴板原文摘录（Ctrl+P 预览脱敏效果）"}
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowPreview((v) => !v)}
                    className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium transition-colors ${
                      showPreview
                        ? "bg-teal-800 text-white"
                        : "text-teal-800 hover:bg-teal-100"
                    }`}
                  >
                    <Eye className="h-3 w-3" />
                    {showPreview ? "看原文" : "预览脱敏"}
                  </button>
                </div>
                <div className="max-h-20 overflow-y-auto px-2.5 py-1.5 font-mono text-[11px] leading-4 text-stone-700 select-text">
                  {(showPreview ? liveMaskedPreview : clipText).slice(0, 360)}
                  {(showPreview ? liveMaskedPreview : clipText).length > 360 ? "…" : ""}
                </div>
              </div>

              {/* Findings Header + Quick Actions */}
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-semibold text-stone-800">
                  命中 {findings.length} 项（将脱敏 {selectedCount} 项）
                </span>
                <div className="flex items-center gap-2 text-[11px]">
                  {findings.length >= 2 && (
                    <button
                      type="button"
                      onClick={() => {
                        const allSelected = selectedCount === findings.length;
                        setFindings((prev) =>
                          prev.map((x) => ({ ...x, selected: !allSelected }))
                        );
                      }}
                      className="text-stone-500 hover:text-teal-800"
                    >
                      {selectedCount === findings.length ? "全不选" : "全选"}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setAddingTerm((v) => !v)}
                    className="inline-flex items-center gap-0.5 rounded-md border border-teal-200 bg-teal-50 px-1.5 py-0.5 font-medium text-teal-800 hover:bg-teal-100"
                  >
                    <Plus className="h-3 w-3" />
                    补词
                  </button>
                </div>
              </div>

              {addingTerm && (
                <form onSubmit={handleAddManualTerm} className="flex gap-1.5">
                  <input
                    type="text"
                    autoFocus
                    value={manualTermInput}
                    onChange={(e) => setManualTermInput(e.target.value)}
                    placeholder="输入漏检的敏感词，按 Enter 立即加入本次脱敏…"
                    className="flex-1 rounded-lg border border-teal-300 bg-white px-2.5 py-1 text-xs outline-none focus:border-teal-600"
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-teal-800 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-teal-900"
                  >
                    加入
                  </button>
                </form>
              )}

              {notice && (
                <div className="rounded-lg bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-800">
                  {notice}
                </div>
              )}

              {/* Finding Pills */}
              {findings.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-emerald-200/80 bg-emerald-50/70 p-4 text-center">
                  <ShieldCheck className="mb-1 h-5 w-5 text-emerald-700" />
                  <div className="text-xs font-semibold text-emerald-900">
                    未检测到敏感实体，可安全发送
                  </div>
                  <div className="mt-0.5 text-[11px] text-emerald-700/80">
                    {firewallMode === "strict"
                      ? "当前为「精准词库」模式，可切回「智能平衡」扫描未入库新实体"
                      : isTsv && scaleTsvAmounts
                        ? "按 Enter 仍将执行 Excel 数值列等比缩放"
                        : "按 Esc 直接返回原窗口粘贴"}
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap content-start gap-1.5 overflow-y-auto pb-1">
                  {findings.map((f) => {
                    const meta = CATEGORY_META[f.category] ?? CATEGORY_META.CUSTOM;
                    const existingToken = existingTokenMap[f.canonical_text];
                    return (
                      <div
                        key={f.id}
                        onClick={() =>
                          setFindings((prev) =>
                            prev.map((x) =>
                              x.id === f.id ? { ...x, selected: !x.selected } : x
                            )
                          )
                        }
                        className={`group inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium ring-1 transition-all ${
                          f.selected
                            ? `${meta.bg} ${meta.text} ${meta.ring}`
                            : "bg-stone-50 text-stone-400 ring-stone-200 line-through"
                        }`}
                      >
                        <span>{f.canonical_text}</span>
                        <span className="text-[10px] opacity-75">
                          {existingToken ?? meta.label}
                        </span>
                        <button
                          type="button"
                          title={`将「${f.canonical_text}」加入全局白名单，以后永久放行`}
                          onClick={(e) => void handlePermanentWhitelist(f.canonical_text, e)}
                          className="ml-0.5 rounded p-0.5 opacity-45 hover:bg-black/10 hover:opacity-100"
                        >
                          <Ban className="h-3 w-3" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </div>

        {/* Footer Actions */}
        <div className="flex items-center justify-between border-t border-stone-200 bg-stone-50 px-4 py-2.5">
          <div className="flex items-center gap-1.5 text-[11px] text-stone-500">
            <Shield className="h-3.5 w-3.5 text-teal-700" />
            <span>
              {isEphemeral
                ? "用完即焚 · 不污染正式客户库"
                : `映射将同步写入「${currentSlot.name}」`}
            </span>
            {isEphemeral && (
              <button
                type="button"
                onClick={async () => {
                  const res = await api.ephemeralClear();
                  setNotice(`已焚毁临时会话映射（清理 ${res.cleared} 项）`);
                }}
                className="ml-1 rounded border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-800 hover:bg-indigo-100"
              >
                焚毁
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCancel}
              className="rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-600 hover:bg-stone-100"
            >
              取消 (Esc)
            </button>
            <button
              type="button"
              disabled={loading || applying || Boolean(error)}
              onClick={() => void handleConfirm()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs hover:bg-teal-900 disabled:opacity-50"
            >
              {applying ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Check className="h-3.5 w-3.5" />
              )}
              脱敏并回写 (Enter)
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
