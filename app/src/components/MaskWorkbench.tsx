import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCircle2,
  ChevronDown,
  ClipboardCopy,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  FolderInput,
  FolderOpen,
  GitMerge,
  Layers,
  Loader2,
  Pencil,
  Plus,
  RotateCcw,
  ScanSearch,
  Search,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Undo2,
  Upload,
  X,
} from "lucide-react";
import {
  api,
  isTauriRuntime,
  openInExplorer,
  pickFolder,
  pickOpenFiles,
  pickSaveFile,
  writeSystemClipboard,
} from "../api/client";
import {
  CATEGORY_META,
  PRESET_META,
  SOURCE_LABELS,
  type BatchMaskResult,
  type DetectionSource,
  type EngineHealth,
  type EntityCategory,
  type ExcelColumnSuggestion,
  type ImageMaskStyle,
  type JudgeReport,
  type LLMAuditConfig,
  type LocalRuntimesOverview,
  type ManualRedactionBox,
  type MaskApplyResult,
  type MaskMode,
  type OllamaDetectionResult,
  type ScanFinding,
  type ScanResult,
  type ScenarioPreset,
} from "../types/maskdesk";
import { HighlightPreview } from "./HighlightPreview";
import { LocalModelManagerModal } from "./LocalModelManagerModal";

export interface WorkbenchProgress {
  active: boolean;
  phase: "scan" | "judge" | "mask";
  label: string;
  percent: number;
  elapsedSec: number;
}

interface MaskWorkbenchProps {
  projectId: string;
  health: EngineHealth | null;
  ollama: OllamaDetectionResult | null;
  llmConfig: LLMAuditConfig | null;
  enableL3FullScan?: boolean;
  selectedJudgeTarget?: string;
  onSelectJudgeTarget?: (target: string) => void;
  incomingPaths?: string[];
  onConsumedIncomingPaths?: () => void;
  onDataChanged: () => void;
  onProgressChange?: (progress: WorkbenchProgress | null) => void;
  onOpenSettings?: () => void;
  onOpenRestore?: () => void;
  onRefreshOllama?: () => Promise<void>;
  onStartOllama?: () => Promise<void>;
}

type WorkbenchStep = 1 | 2 | 3;
type DrawerPanel = "warnings" | "excel" | "options" | null;
type JudgeStrictness = "strict" | "balanced" | "lean";

const JUDGE_STRICTNESS_PROFILES: Record<
  JudgeStrictness,
  { label: string; uncheckBelow: number; foldBelow: number; hint: string }
> = {
  strict: {
    label: "严格",
    uncheckBelow: 0.2,
    foldBelow: 0.15,
    hint: "仅敏感概率 <20% 默认不脱敏（绝密/审计底稿推荐）",
  },
  balanced: {
    label: "均衡",
    uncheckBelow: 0.5,
    foldBelow: 0.25,
    hint: "敏感概率 <50% 默认不脱敏，25%~50% 保持可见防漏（默认推荐）",
  },
  lean: {
    label: "精简",
    uncheckBelow: 0.65,
    foldBelow: 0.35,
    hint: "敏感概率 <65% 默认不脱敏（强力去除误报）",
  },
};

const SAMPLE_TEXT = `根据中国证监会和上海证券交易所的监管要求，甲方与杭州星河科技有限公司（以下简称“星河”，统一社会信用代码：91330100MA27W12340）于2025年3月15日签署合作协议（合同编号：HT-2025-088）。
星河法定代表人：陈明远，联系电话13812345678，邮箱chenmy@xinghe.com。
本次2025年度采购金额为1,000.00万元，增值税税率13%，预付款¥200,000.00，交付截止日期为2025-06-30。
项目由上官文渊和林知行在杭州市西湖区文三路90号直接对接，内部项目代号为北极星。`;

function buildDefaultOutputPath(inputPath: string, pdfFormat: string): string {
  const dotIdx = inputPath.lastIndexOf(".");
  if (dotIdx === -1) return `${inputPath}_脱敏.txt`;
  const stem = inputPath.slice(0, dotIdx);
  const ext = inputPath.slice(dotIdx).toLowerCase();
  if (ext === ".pdf") return `${stem}_脱敏.${pdfFormat}`;
  return `${stem}_脱敏${ext}`;
}

function defaultBatchOutputDir(paths: string[]): string {
  if (paths.length === 0) return "";
  const first = paths[0].replace(/[/\\]+$/, "");
  const sepIdx = Math.max(first.lastIndexOf("\\"), first.lastIndexOf("/"));
  const parent = sepIdx > 0 ? first.slice(0, sepIdx) : first;
  return `${parent}\\MaskDesk_脱敏输出`;
}

function fileNameOnly(p: string): string {
  const clean = p.replace(/[/\\]+$/, "");
  const idx = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

function parentFolderOnly(p: string): string {
  const clean = p.replace(/[/\\]+$/, "");
  const idx = Math.max(clean.lastIndexOf("\\"), clean.lastIndexOf("/"));
  return idx > 0 ? clean.slice(0, idx) : "";
}

function fileExtBadge(p: string): string {
  const m = p.match(/\.([A-Za-z0-9]+)$/);
  return m ? m[1].toUpperCase() : "文件夹";
}

function formatDuration(sec: number): string {
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}分${String(s).padStart(2, "0")}秒`;
}

export const MaskWorkbench: React.FC<MaskWorkbenchProps> = ({
  projectId,
  health,
  ollama,
  llmConfig,
  enableL3FullScan = false,
  selectedJudgeTarget = "auto",
  onSelectJudgeTarget,
  incomingPaths,
  onConsumedIncomingPaths,
  onDataChanged,
  onProgressChange,
  onOpenSettings,
  onOpenRestore,
  onRefreshOllama,
  onStartOllama,
}) => {
  const [startingOllama, setStartingOllama] = useState(false);
  const [step, setStep] = useState<WorkbenchStep>(1);
  const [inputMode, setInputMode] = useState<"text" | "file">("text");
  const [preset, setPreset] = useState<ScenarioPreset>("business_contract");
  const [rawText, setRawText] = useState(SAMPLE_TEXT);

  // Step 1: File / Batch queue state
  const [queuedPaths, setQueuedPaths] = useState<string[]>([]);
  const [fileTableSearch, setFileTableSearch] = useState("");
  const [fileExtFilter, setFileExtFilter] = useState<string>("ALL");
  const [manualPathInput, setManualPathInput] = useState("");
  const [outputPath, setOutputPath] = useState("");
  const [outputDir, setOutputDir] = useState("");
  const [pdfFormat, setPdfFormat] = useState<"pdf" | "md" | "docx" | "txt">("pdf");
  const [imageMaskStyle, setImageMaskStyle] = useState<ImageMaskStyle>("token_box");
  const [imageStyleManualOverride, setImageStyleManualOverride] = useState(false);
  const [enableOcr, setEnableOcr] = useState(true);

  const [enableL2, setEnableL2] = useState(true);
  const enableL3 = enableL3FullScan;
  const [autoJudgeAfterScan, setAutoJudgeAfterScan] = useState(false);

  // Task progress & instant cancellation state
  const [scanning, setScanning] = useState(false);
  const [judging, setJudging] = useState(false);
  const [applying, setApplying] = useState(false);
  const [progress, setProgress] = useState<WorkbenchProgress | null>(null);
  const taskStartTsRef = useRef<number>(0);
  const liveBatchStatusRef = useRef<{ label: string; percent: number } | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const cancelRequestedRef = useRef<boolean>(false);
  const textAbortRef = useRef<AbortController | null>(null);

  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Step 2: Scan result, AI Judge & Review state
  const [scanResult, setScanResult] = useState<ScanResult | null>(null);
  const [findings, setFindings] = useState<ScanFinding[]>([]);
  const [judgeReport, setJudgeReport] = useState<JudgeReport | null>(null);
  const [judgeStrictness, setJudgeStrictness] = useState<JudgeStrictness>("balanced");
  const [rejectedDrawerOpen, setRejectedDrawerOpen] = useState(false);
  const [modelModalOpen, setModelModalOpen] = useState(false);

  // Local AI Judge runtimes, manual stamp boxes, undo stack & inline editing
  const [runtimes, setRuntimes] = useState<LocalRuntimesOverview | null>(null);
  const [manualBoxes, setManualBoxes] = useState<ManualRedactionBox[]>([]);
  const [undoStack, setUndoStack] = useState<ScanFinding[][]>([]);
  const [editingFindingId, setEditingFindingId] = useState<string | null>(null);
  const [editingDraft, setEditingDraft] = useState("");
  const [addingManualOpen, setAddingManualOpen] = useState(false);
  const [manualNewTerm, setManualNewTerm] = useState("");
  const [manualNewCat, setManualNewCat] = useState<EntityCategory>("COMPANY");
  const [onlyCurrentFileFilter, setOnlyCurrentFileFilter] = useState(false);
  const [addingAliasForId, setAddingAliasForId] = useState<string | null>(null);
  const [aliasDraft, setAliasDraft] = useState("");
  const [colSuggestions, setColSuggestions] = useState<ExcelColumnSuggestion[]>([]);
  const [activeFindingId, setActiveFindingId] = useState<string | null>(null);
  const [activePreviewFile, setActivePreviewFile] = useState<string>("__ALL__");
  const [openDrawer, setOpenDrawer] = useState<DrawerPanel>(null);

  // Checklist filters & Shift-click range selection
  const [categoryFilter, setCategoryFilter] = useState<EntityCategory | "ALL">("ALL");
  const [sourceFilter, setSourceFilter] = useState<DetectionSource | "ALL">("ALL");
  const [listSearch, setListSearch] = useState("");
  const lastClickedIdxRef = useRef<number | null>(null);

  // Masking execution controls
  const [maskMode, setMaskMode] = useState<MaskMode>("REVERSIBLE");
  const [distinctAliasTokens, setDistinctAliasTokens] = useState(false);
  const [exportCompanionMd, setExportCompanionMd] = useState(false);
  const [generateAuditReport, setGenerateAuditReport] = useState(true);
  const [enableAmountScaling, setEnableAmountScaling] = useState(false);
  const [enableDateShift, setEnableDateShift] = useState(false);
  const [excelAmountCols, setExcelAmountCols] = useState<Record<string, string[]>>({});

  // Step 3: Results
  const [applyResult, setApplyResult] = useState<MaskApplyResult | null>(null);
  const [batchResult, setBatchResult] = useState<BatchMaskResult | null>(null);
  const [copied, setCopied] = useState(false);

  const hasL3Available =
    Boolean(llmConfig && llmConfig.model) ||
    Boolean(ollama?.available && ollama.models.length > 0);

  const installedManagedModels = useMemo(
    () => (runtimes?.managed_llama.catalog ?? []).filter((m) => m.installed),
    [runtimes]
  );

  const refreshLocalRuntimes = async () => {
    try {
      const ov = await api.getLocalRuntimes();
      setRuntimes(ov);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    void refreshLocalRuntimes();
  }, [ollama, modelModalOpen]);

  const handleSelectJudgeTarget = (val: string) => {
    if (val === "__manage__") {
      setModelModalOpen(true);
      return;
    }
    onSelectJudgeTarget?.(val);
  };

  const activeJudgeBadgeLabel = useMemo(() => {
    if (selectedJudgeTarget.startsWith("managed::")) {
      const mid = selectedJudgeTarget.slice("managed::".length);
      const item = installedManagedModels.find((m) => m.id === mid);
      return `AI 复判：llama.cpp · ${item?.filename ?? mid}`;
    }
    if (selectedJudgeTarget.startsWith("ollama::")) {
      return `AI 复判：Ollama · ${selectedJudgeTarget.slice("ollama::".length)}`;
    }
    if (selectedJudgeTarget.startsWith("lm_studio::")) {
      return `AI 复判：LM Studio · ${selectedJudgeTarget.slice("lm_studio::".length)}`;
    }
    if (runtimes?.ollama.available) {
      const m =
        runtimes.ollama.models.find((x) => x.recommended)?.name ??
        runtimes.ollama.models[0]?.name ??
        "本地";
      return `AI 复判就绪 (Ollama · ${m})`;
    }
    if (installedManagedModels.length > 0) {
      return `AI 复判就绪 (llama.cpp · ${installedManagedModels[0].filename})`;
    }
    return `AI 复判就绪 (${llmConfig?.model ?? "本地"})`;
  }, [selectedJudgeTarget, installedManagedModels, runtimes, llmConfig?.model]);

  // Deterministic preview token map for right-hand checklist rows (matches HighlightPreview 1:1!)
  const previewTokenById = useMemo(() => {
    const map = new Map<string, string>();
    const counters = new Map<EntityCategory, number>();
    for (const f of findings) {
      if (!f.selected) continue;
      const idx = (counters.get(f.category) ?? 0) + 1;
      counters.set(f.category, idx);
      const prefix = CATEGORY_META[f.category]?.tokenPrefix ?? "敏感项";
      if (maskMode === "REVERSIBLE") {
        map.set(f.id, `[${prefix}_${String(idx).padStart(2, "0")}]`);
      } else {
        const t = f.canonical_text;
        const n = t.length;
        const irrev =
          f.category === "PHONE" && n >= 7
            ? `${t.slice(0, 3)}****${t.slice(-4)}`
            : f.category === "PERSON"
              ? `${t[0]}${"*".repeat(Math.max(1, n - 1))}`
              : n <= 4
                ? `${t[0]}**${t[n - 1] ?? ""}`
                : `${t.slice(0, 2)}***${t.slice(-2)}`;
        map.set(f.id, irrev);
      }
    }
    return map;
  }, [findings, maskMode]);

  // Undo-aware findings updater (keeps up to 30 snapshots for instant Ctrl+Z in Step 2)
  const updateFindingsUndoable = (updater: (prev: ScanFinding[]) => ScanFinding[]) => {
    setFindings((prev) => {
      const next = updater(prev);
      setUndoStack((st) => [...st.slice(-29), prev]);
      return next;
    });
  };

  const handleUndo = () => {
    setUndoStack((st) => {
      if (st.length === 0) return st;
      const last = st[st.length - 1];
      setFindings(last);
      setNotice("已撤销上一步复核修改");
      return st.slice(0, -1);
    });
  };

  // Ctrl+Z shortcut in Step 2 (when not typing inside an input/textarea)
  useEffect(() => {
    if (step !== 2) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !e.shiftKey) {
        const tag = (document.activeElement?.tagName ?? "").toLowerCase();
        if (tag === "input" || tag === "textarea") return;
        if (undoStack.length > 0) {
          e.preventDefault();
          handleUndo();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [step, undoStack.length]);

  const handleChangeMaskMode = (nextMode: MaskMode) => {
    setMaskMode(nextMode);
    if (!imageStyleManualOverride) {
      setImageMaskStyle(nextMode === "REVERSIBLE" ? "token_box" : "black");
    }
  };

  const handleRenameFinding = (id: string, nextText: string) => {
    const trimmed = nextText.trim();
    if (!trimmed) return;
    updateFindingsUndoable((prev) =>
      prev.map((f) => {
        if (f.id !== id || f.canonical_text === trimmed) return f;
        const newOcc = scanResult
          ? Math.max(1, scanResult.preview_text.split(trimmed).length - 1)
          : f.occurrences;
        return {
          ...f,
          text: trimmed,
          canonical_text: trimmed,
          occurrences: newOcc,
          note: f.note ? `${f.note} · 已手动改词` : "已手动改词",
        };
      })
    );
  };

  const handleChangeFindingCategory = (id: string, nextCat: EntityCategory) => {
    updateFindingsUndoable((prev) =>
      prev.map((f) => (f.id === id ? { ...f, category: nextCat } : f))
    );
  };

  const handleAttachAliasToFinding = (findingId: string, alias: string) => {
    const clean = alias.trim();
    if (!clean) return;
    updateFindingsUndoable((prev) =>
      prev.map((f) => {
        if (f.id !== findingId) return f;
        if (f.canonical_text === clean || f.aliases.includes(clean)) return f;
        return { ...f, aliases: [...f.aliases, clean] };
      })
    );
    setNotice(`已将“${clean}”归入该实体的简称（脱敏时将共享同一代号）`);
  };

  const handleRemoveAliasFromFinding = (findingId: string, alias: string) => {
    updateFindingsUndoable((prev) =>
      prev.map((f) =>
        f.id === findingId
          ? { ...f, aliases: f.aliases.filter((a) => a !== alias) }
          : f
      )
    );
  };

  const handleStartInlineEdit = (item: ScanFinding) => {
    setEditingFindingId(item.id);
    setEditingDraft(item.canonical_text);
  };

  const handleCommitInlineEdit = (id: string) => {
    const trimmed = editingDraft.trim();
    setEditingFindingId(null);
    if (!trimmed) return;
    handleRenameFinding(id, trimmed);
  };

  const isSupportedFilePath = (p: string) =>
    /\.(docx|xlsx|pptx|pdf|png|jpg|jpeg|bmp|webp|md|txt)$/i.test(p.trim());

  const hasPdfInQueue = useMemo(
    () =>
      queuedPaths.some((p) => /\.pdf$/i.test(p.trim())) ||
      (scanResult?.scanned_files ?? []).some((p) => /\.pdf$/i.test(p.trim())),
    [queuedPaths, scanResult]
  );

  const hasImageInQueue = useMemo(
    () =>
      queuedPaths.some((p) => /\.(png|jpg|jpeg|bmp|webp)$/i.test(p.trim())) ||
      (scanResult?.scanned_files ?? []).some((p) =>
        /\.(png|jpg|jpeg|bmp|webp)$/i.test(p.trim())
      ),
    [queuedPaths, scanResult]
  );

  const isBatchMode =
    inputMode === "file" &&
    ((scanResult?.scanned_files.length ?? 0) > 1 ||
      queuedPaths.length > 1 ||
      (queuedPaths.length === 1 && !isSupportedFilePath(queuedPaths[0])));

  const addQueuedPaths = (newPaths: string[]) => {
    setQueuedPaths((prev) => {
      const merged = Array.from(new Set([...prev, ...newPaths.filter(Boolean)]));
      if (merged.length === 1 && isSupportedFilePath(merged[0])) {
        setOutputPath(buildDefaultOutputPath(merged[0], pdfFormat));
      } else if (merged.length > 0) {
        setOutputDir((curr) => curr || defaultBatchOutputDir(merged));
      }
      return merged;
    });
    setStep(1);
    setApplyResult(null);
    setBatchResult(null);
  };

  // Accept dragged-and-dropped or Windows right-click menu files immediately
  useEffect(() => {
    if (incomingPaths && incomingPaths.length > 0) {
      setInputMode("file");
      addQueuedPaths(incomingPaths);
      onConsumedIncomingPaths?.();
    }
  }, [incomingPaths]);

  // Accurate elapsed timer: taskStartTsRef is ONLY set when scanning/judging/applying transitions to true!
  useEffect(() => {
    if (!scanning && !judging && !applying) {
      taskStartTsRef.current = 0;
      setProgress(null);
      onProgressChange?.(null);
      return;
    }

    if (taskStartTsRef.current === 0) {
      taskStartTsRef.current = Date.now();
    }

    const phase: "scan" | "judge" | "mask" = scanning
      ? "scan"
      : judging
        ? "judge"
        : "mask";
    const useL2 = enableL2 && Boolean(health?.l2_ner_available);
    const useL3 = enableL3 && hasL3Available;

    const computeTick = (): WorkbenchProgress => {
      const elapsedMs = Math.max(0, Date.now() - taskStartTsRef.current);
      const elapsedSec = Math.floor(elapsedMs / 1000);

      if (phase === "judge") {
        const live = liveBatchStatusRef.current;
        return {
          active: true,
          phase,
          label: live?.label ?? "正在调用本地小模型执行单 Token 校准概率复判…",
          percent: live?.percent ?? Math.min(92, 10 + Math.floor(elapsedMs / 250)),
          elapsedSec,
        };
      }

      if (phase === "scan") {
        const live = liveBatchStatusRef.current;
        if (live) {
          return {
            active: true,
            phase,
            label: live.label,
            percent: live.percent,
            elapsedSec,
          };
        }
        let label = "正在解析文档与运行 L1 规则/列感知校验…";
        let percent = Math.min(28, 10 + Math.floor(elapsedMs / 90));
        if (elapsedMs > 400 && useL2 && !useL3) {
          label = "正在运行 L2 简体 CLUENER 离线 NER 实体识别…";
          percent = Math.min(90, 32 + Math.floor((elapsedMs - 400) / 120));
        } else if (elapsedMs > 400 && useL3) {
          if (useL2 && elapsedMs < 1500) {
            label = "正在运行 L2 简体 CLUENER 离线 NER 实体识别…";
            percent = Math.min(48, 30 + Math.floor((elapsedMs - 400) / 60));
          } else {
            const modelName =
              llmConfig?.model ??
              ollama?.models.find((m) => m.recommended)?.name ??
              "本地大模型";
            label = `正在调用 L3 二道审计员（${modelName}）排查漏网实体与隐含风险…`;
            const extra = (elapsedMs - 1000) / 1000;
            percent = Math.min(94, Math.round(48 + 46 * (1 - Math.exp(-extra / 12))));
          }
        } else if (elapsedMs > 300) {
          label = "正在跨文件扩散实体与归并全称/简称…";
          percent = Math.min(88, 30 + Math.floor(elapsedMs / 100));
        }
        return { active: true, phase, label, percent, elapsedSec };
      }

      const label =
        elapsedMs < 700
          ? "正在原地替换敏感词、清理隐藏缓存与元数据…"
          : "正在执行导出后 ZIP 全量穿透自检并生成体检单…";
      const percent = Math.min(
        94,
        Math.round(25 + 69 * (1 - Math.exp(-elapsedMs / 1200)))
      );
      return { active: true, phase, label, percent, elapsedSec };
    };

    const initial = computeTick();
    setProgress(initial);
    onProgressChange?.(initial);

    const timer = window.setInterval(() => {
      const next = computeTick();
      setProgress(next);
      onProgressChange?.(next);
    }, 250);

    return () => window.clearInterval(timer);
  }, [
    scanning,
    judging,
    applying,
    enableL2,
    enableL3,
    hasL3Available,
    health?.l2_ner_available,
    llmConfig?.model,
    ollama,
    onProgressChange,
  ]);

  // File table stats & filters for Step 1
  const extSummary = useMemo(() => {
    const map = new Map<string, number>();
    for (const p of queuedPaths) {
      const ext = fileExtBadge(p);
      map.set(ext, (map.get(ext) ?? 0) + 1);
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1]);
  }, [queuedPaths]);

  const filteredQueuedPaths = useMemo(() => {
    const q = fileTableSearch.trim().toLowerCase();
    return queuedPaths.filter((p) => {
      if (fileExtFilter !== "ALL" && fileExtBadge(p) !== fileExtFilter) return false;
      if (q && !p.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [queuedPaths, fileExtFilter, fileTableSearch]);

  // Step 2: Findings stats & filtering
  const selectedCount = useMemo(
    () => findings.filter((f) => f.selected).length,
    [findings]
  );

  const categoriesPresent = useMemo(() => {
    const counts = new Map<EntityCategory, number>();
    for (const f of findings) {
      counts.set(f.category, (counts.get(f.category) ?? 0) + 1);
    }
    return Array.from(counts.entries());
  }, [findings]);

  const sourcesPresent = useMemo(() => {
    const counts = new Map<DetectionSource, number>();
    for (const f of findings) {
      counts.set(f.source, (counts.get(f.source) ?? 0) + 1);
    }
    return Array.from(counts.entries());
  }, [findings]);

  const visibleFindings = useMemo(() => {
    const q = listSearch.trim().toLowerCase();
    return findings.filter((f) => {
      if (categoryFilter !== "ALL" && f.category !== categoryFilter) return false;
      if (sourceFilter !== "ALL" && f.source !== sourceFilter) return false;
      if (
        onlyCurrentFileFilter &&
        activePreviewFile !== "__ALL__" &&
        f.source_files.length > 0 &&
        !f.source_files.includes(activePreviewFile)
      ) {
        return false;
      }
      if (q) {
        const hay = `${f.canonical_text} ${f.aliases.join(" ")} ${f.source_files.join(" ")} ${f.note ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [findings, categoryFilter, sourceFilter, onlyCurrentFileFilter, activePreviewFile, listSearch]);

  const visibleSelectedIds = useMemo(
    () => visibleFindings.filter((f) => f.selected).map((f) => f.id),
    [visibleFindings]
  );

  // 4-Tier Calibrated Checklist Partitioning:
  // 1A: Uncertain leaning sensitive (checked, pinned top)
  // 1B: Uncertain leaning false positive (unchecked 25%~50%, visible for 1-sec safety glance!)
  // 2:  Main confirmed / fixed / strong-rule / unjudged
  // 3:  High-confidence rejected false positives (collapsed bottom recovery drawer)
  const uncertainCheckedVisible = useMemo(
    () => visibleFindings.filter((f) => f.judge_verdict === "UNCERTAIN" && f.selected),
    [visibleFindings]
  );
  const uncertainUncheckedVisible = useMemo(
    () => visibleFindings.filter((f) => f.judge_verdict === "UNCERTAIN" && !f.selected),
    [visibleFindings]
  );
  const rejectedVisible = useMemo(
    () => visibleFindings.filter((f) => f.judge_verdict === "REJECT"),
    [visibleFindings]
  );
  const mainVisible = useMemo(
    () =>
      visibleFindings.filter(
        (f) => f.judge_verdict !== "UNCERTAIN" && f.judge_verdict !== "REJECT"
      ),
    [visibleFindings]
  );
  // Stable index lookup for Shift-click range selection across zones
  const visibleIndexMap = useMemo(() => {
    const m = new Map<string, number>();
    visibleFindings.forEach((f, idx) => m.set(f.id, idx));
    return m;
  }, [visibleFindings]);

  const handleChangeJudgeStrictness = (next: JudgeStrictness) => {
    setJudgeStrictness(next);
    if (!judgeReport) return;

    const prof = JUDGE_STRICTNESS_PROFILES[next];
    let nowSelected = 0;
    let nowFolded = 0;
    const recalibrated = findings.map((item) => {
      if (
        !item.judge_verdict ||
        item.judge_verdict === "SKIPPED" ||
        item.judge_verdict === "FIXED" ||
        item.judge_prob === undefined ||
        item.judge_prob === null
      ) {
        if (item.selected) nowSelected += 1;
        return item;
      }

      const pSens = item.judge_prob;
      const sensPct = Math.round(pSens * 100);
      const fpPct = Math.round((1 - pSens) * 100);

      if (pSens < prof.foldBelow) {
        nowFolded += 1;
        return {
          ...item,
          judge_verdict: "REJECT" as const,
          selected: false,
          judge_reason: `AI 判为误报（误报概率 ${fpPct}%），已自动折叠取消勾选`,
        };
      }
      if (pSens >= 0.8) {
        nowSelected += 1;
        return {
          ...item,
          judge_verdict: "KEEP" as const,
          selected: true,
          judge_reason: `AI 确认真实敏感实体（敏感概率 ${sensPct}%）`,
        };
      }
      if (pSens < prof.uncheckBelow) {
        return {
          ...item,
          judge_verdict: "UNCERTAIN" as const,
          selected: false,
          judge_reason: `偏向误报（敏感概率 ${sensPct}%），已默认取消勾选；如系简称/内部代号可一键勾回`,
        };
      }
      nowSelected += 1;
      return {
        ...item,
        judge_verdict: "UNCERTAIN" as const,
        selected: true,
        judge_reason: `偏向敏感（敏感概率 ${sensPct}%），已置顶建议人工复核`,
      };
    });

    setFindings(recalibrated);
    setNotice(
      `已即时切换为「${prof.label}」档位（<${Math.round(prof.uncheckBelow * 100)}% 不脱敏 · 0ms 无需重跑 AI）：当前勾选 ${nowSelected} 项，折叠误报 ${nowFolded} 项。`
    );
  };

  // Per-file preview choices for Step 2
  const previewFileNames = useMemo(
    () => Object.keys(scanResult?.file_previews ?? {}),
    [scanResult]
  );

  const activePreviewText = useMemo(() => {
    if (!scanResult) return "";
    if (
      activePreviewFile !== "__ALL__" &&
      scanResult.file_previews &&
      scanResult.file_previews[activePreviewFile] !== undefined
    ) {
      return scanResult.file_previews[activePreviewFile];
    }
    return scanResult.preview_text;
  }, [scanResult, activePreviewFile]);

  // Resolve full local file path for visual redaction canvas when previewing an image or PDF!
  const activeVisualFilePath = useMemo(() => {
    if (inputMode !== "file" || !scanResult) return null;
    const isVisual = (p: string) => /\.(pdf|png|jpg|jpeg|bmp|webp)$/i.test(p.trim());
    if (activePreviewFile !== "__ALL__") {
      const matched = scanResult.scanned_files.find(
        (fp) => fileNameOnly(fp) === activePreviewFile
      );
      return matched && isVisual(matched) ? matched : null;
    }
    const firstVisual = scanResult.scanned_files.find(isVisual);
    return firstVisual ?? null;
  }, [inputMode, scanResult, activePreviewFile]);

  const handleAddFiles = async () => {
    const picked = await pickOpenFiles();
    if (picked.length > 0) addQueuedPaths(picked);
  };

  const handleAddFolder = async () => {
    const folder = await pickFolder();
    if (folder) addQueuedPaths([folder]);
  };

  const handleAddManualPath = () => {
    const trimmed = manualPathInput.trim().replace(/^["']|["']$/g, "");
    if (!trimmed) return;
    addQueuedPaths([trimmed]);
    setManualPathInput("");
  };

  const handleCancelActiveTask = () => {
    cancelRequestedRef.current = true;
    const jobId = activeJobId;
    if (textAbortRef.current) {
      textAbortRef.current.abort();
      textAbortRef.current = null;
    }
    if (jobId) {
      void api.cancelJob(jobId).catch(() => {});
    }
    setActiveJobId(null);
    liveBatchStatusRef.current = null;
    if (scanning) {
      setScanning(false);
      setNotice("已取消本次扫描，你可以重新调整文件或设置后再开始。");
    }
    if (judging) {
      setJudging(false);
      setNotice("已停止 AI 智能复判，当前勾选清单保持不变。");
    }
  };

  const handleScan = async () => {
    setError(null);
    setNotice(null);
    setApplyResult(null);
    setBatchResult(null);
    cancelRequestedRef.current = false;
    taskStartTsRef.current = Date.now();
    liveBatchStatusRef.current = null;
    setScanning(true);
    try {
      const activeLlm = enableL3
        ? llmConfig ??
          (ollama?.available && ollama.models[0]
            ? {
                provider: "ollama" as const,
                base_url: ollama.base_url,
                model:
                  ollama.models.find((m) => m.recommended)?.name ??
                  ollama.models[0].name,
              }
            : null)
        : null;

      let res: ScanResult;
      if (inputMode === "text") {
        if (!rawText.trim()) throw new Error("请先输入或粘贴需要脱敏的文本");
        const controller = new AbortController();
        textAbortRef.current = controller;
        res = await api.scanText(
          projectId,
          {
            text: rawText,
            enable_l2: enableL2,
            enable_l3: enableL3 && Boolean(activeLlm),
            preset,
            llm_config: activeLlm,
          },
          controller.signal
        );
        textAbortRef.current = null;
        if (cancelRequestedRef.current) return;
      } else {
        if (queuedPaths.length === 0) {
          throw new Error("请先添加一个或多个文档/图片，或直接拖入整个文件夹");
        }
        const { job_id } = await api.scanBatchAsync(projectId, {
          file_paths: queuedPaths,
          enable_l2: enableL2,
          enable_l3: enableL3 && Boolean(activeLlm),
          enable_ocr: enableOcr,
          preset,
          llm_config: activeLlm,
        });
        if (cancelRequestedRef.current) {
          void api.cancelJob(job_id).catch(() => {});
          return;
        }
        setActiveJobId(job_id);
        let finalResult: ScanResult | null = null;
        while (true) {
          if (cancelRequestedRef.current) return;
          const job = await api.getJobStatus(job_id);
          if (cancelRequestedRef.current || job.status === "cancelled") {
            return;
          }
          if (job.status === "running") {
            liveBatchStatusRef.current = {
              label:
                job.total > 1
                  ? `正在扫描第 ${job.current} / ${job.total} 个文件：${job.current_file}`
                  : `正在扫描：${job.current_file}`,
              percent: job.percent,
            };
            await new Promise((r) => setTimeout(r, 250));
            continue;
          }
          if (job.status === "error") {
            throw new Error(job.error || "批量扫描失败");
          }
          finalResult = job.result ?? null;
          break;
        }
        liveBatchStatusRef.current = null;
        if (cancelRequestedRef.current) return;
        if (!finalResult) throw new Error("未收到扫描结果");
        res = finalResult;
        if (res.scanned_files.length === 1 && !outputPath) {
          setOutputPath(buildDefaultOutputPath(res.scanned_files[0], pdfFormat));
        } else if (res.scanned_files.length > 1 && !outputDir) {
          setOutputDir(defaultBatchOutputDir(res.scanned_files));
        }
      }

      if (cancelRequestedRef.current) return;
      setScanResult(res);
      setFindings(res.findings);
      setUndoStack([]);
      setManualBoxes([]);
      setJudgeReport(null);
      setRejectedDrawerOpen(false);
      setColSuggestions(res.excel_column_suggestions ?? []);
      setCategoryFilter("ALL");
      setSourceFilter("ALL");
      setOnlyCurrentFileFilter(false);
      setListSearch("");
      setExcelAmountCols({});
      setOpenDrawer(null);
      const previewKeys = Object.keys(res.file_previews ?? {});
      setActivePreviewFile(previewKeys.length === 1 ? previewKeys[0] : "__ALL__");
      lastClickedIdxRef.current = null;
      setStep(2);

      // Optional auto-run calibrated AI Judge right after pre-scan
      if (autoJudgeAfterScan && res.findings.length > 0) {
        setScanning(false);
        setActiveJobId(null);
        liveBatchStatusRef.current = null;
        void handleRunAiJudge(res.findings);
        return;
      }
    } catch (err) {
      if (cancelRequestedRef.current || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      textAbortRef.current = null;
      setActiveJobId(null);
      liveBatchStatusRef.current = null;
      setScanning(false);
    }
  };

  const handleRunAiJudge = async (overrideFindings?: ScanFinding[]) => {
    const targetFindings = overrideFindings ?? findings;
    if (targetFindings.length === 0) return;

    setError(null);
    setNotice(null);
    cancelRequestedRef.current = false;
    taskStartTsRef.current = Date.now();
    liveBatchStatusRef.current = {
      label: "正在连接本地 AI 复判引擎（Ollama / LM Studio / 内置 llama.cpp）…",
      percent: 5,
    };
    setJudging(true);
    try {
      const prof = JUDGE_STRICTNESS_PROFILES[judgeStrictness];
      let targetLlmConfig: LLMAuditConfig | null = null;
      let targetManagedId: string | null = null;

      if (selectedJudgeTarget.startsWith("managed::")) {
        targetManagedId = selectedJudgeTarget.slice("managed::".length);
      } else if (selectedJudgeTarget.startsWith("ollama::")) {
        const modelName = selectedJudgeTarget.slice("ollama::".length);
        targetLlmConfig = {
          provider: "ollama",
          base_url: runtimes?.ollama.base_url ?? ollama?.base_url ?? "http://127.0.0.1:11434",
          model: modelName,
        };
      } else if (selectedJudgeTarget.startsWith("lm_studio::")) {
        const modelName = selectedJudgeTarget.slice("lm_studio::".length);
        targetLlmConfig = {
          provider: "openai_compatible",
          base_url: runtimes?.lm_studio.base_url ?? "http://127.0.0.1:1234",
          model: modelName,
        };
      } else if (llmConfig && llmConfig.provider === "openai_compatible") {
        targetLlmConfig = llmConfig;
      }

      const started = await api.judgeFindingsAsync(projectId, {
        findings: targetFindings,
        llm_config: targetLlmConfig,
        managed_model_id: targetManagedId,
        keep_threshold: 0.8,
        uncheck_threshold: prof.uncheckBelow,
        reject_threshold: Number((1 - prof.foldBelow).toFixed(2)),
      });
      if (cancelRequestedRef.current) {
        void api.cancelJob(started.job_id).catch(() => {});
        return;
      }
      setActiveJobId(started.job_id);
      let finalRep: JudgeReport | null = null;
      while (true) {
        if (cancelRequestedRef.current) return;
        const job = await api.getJudgeJobStatus(started.job_id);
        if (cancelRequestedRef.current || job.status === "cancelled") {
          return;
        }
        if (job.status === "running") {
          liveBatchStatusRef.current = {
            label:
              job.total > 0
                ? `正在使用 ${started.model} 复判（${job.current}/${job.total}）：${job.current_file}`
                : `正在使用 ${started.model} 复判候选词…`,
            percent: job.percent,
          };
          await new Promise((r) => setTimeout(r, 250));
          continue;
        }
        if (job.status === "error") {
          throw new Error(job.error || "AI 智能复判失败");
        }
        finalRep = job.result ?? null;
        break;
      }

      if (finalRep && !cancelRequestedRef.current) {
        setFindings(finalRep.findings);
        setJudgeReport(finalRep);
        setRejectedDrawerOpen(false);
        setNotice(
          `AI 复判完成（${finalRep.model} · ${(finalRep.elapsed_ms / 1000).toFixed(1)}s）：` +
            `确认敏感 ${finalRep.kept_count} 项、置顶不确定 ${finalRep.uncertain_count} 项、` +
            `自动筛除误报 ${finalRep.rejected_count} 项（底部可随时勾回）` +
            (finalRep.fixed_count > 0 ? `、修剪脏边界 ${finalRep.fixed_count} 项` : "") +
            `（${finalRep.skipped_strong_count} 项强规则/双重确认免复判）`
        );
      }
    } catch (err) {
      if (cancelRequestedRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      if (msg.includes("NO_LOCAL_LLM")) {
        setModelModalOpen(true);
      } else {
        setError(msg);
      }
    } finally {
      setActiveJobId(null);
      liveBatchStatusRef.current = null;
      setJudging(false);
    }
  };

  const handleRowCheck = (id: string, visibleIndex: number, shiftKey: boolean) => {
    const targetItem = visibleFindings[visibleIndex];
    if (!targetItem) return;
    const nextChecked = !targetItem.selected;

    if (shiftKey && lastClickedIdxRef.current !== null) {
      const start = Math.min(lastClickedIdxRef.current, visibleIndex);
      const end = Math.max(lastClickedIdxRef.current, visibleIndex);
      const rangeIds = new Set(visibleFindings.slice(start, end + 1).map((f) => f.id));
      updateFindingsUndoable((prev) =>
        prev.map((f) => (rangeIds.has(f.id) ? { ...f, selected: nextChecked } : f))
      );
    } else {
      updateFindingsUndoable((prev) =>
        prev.map((f) => (f.id === id ? { ...f, selected: nextChecked } : f))
      );
    }
    lastClickedIdxRef.current = visibleIndex;
  };

  const selectAllVisible = (checked: boolean) => {
    const visibleIds = new Set(visibleFindings.map((f) => f.id));
    updateFindingsUndoable((prev) =>
      prev.map((f) => (visibleIds.has(f.id) ? { ...f, selected: checked } : f))
    );
  };

  const invertVisible = () => {
    const visibleIds = new Set(visibleFindings.map((f) => f.id));
    updateFindingsUndoable((prev) =>
      prev.map((f) => (visibleIds.has(f.id) ? { ...f, selected: !f.selected } : f))
    );
  };

  const toggleExcelColSuggestion = (sugIdx: number) => {
    const target = colSuggestions[sugIdx];
    if (!target) return;
    const nextSel = !target.selected;
    setColSuggestions((prev) =>
      prev.map((s, idx) => (idx === sugIdx ? { ...s, selected: nextSel } : s))
    );
    const colMarker = `${target.sheet.split(" :: ").pop()}!${target.col_letter} (${target.header})`;
    setFindings((prev) =>
      prev.map((f) =>
        f.source === "L1_EXCEL_COL" && (f.note?.includes(colMarker) ?? false)
          ? { ...f, selected: nextSel }
          : f
      )
    );
  };

  const handleMergeSelectedFindings = () => {
    const picked = visibleFindings.filter((f) => f.selected);
    if (picked.length < 2) return;
    const sorted = [...picked].sort(
      (a, b) => b.canonical_text.length - a.canonical_text.length
    );
    const primary = sorted[0];
    const rest = sorted.slice(1);
    const restIds = new Set(rest.map((r) => r.id));

    const mergedAliases = new Set(primary.aliases);
    const mergedFiles = new Set(primary.source_files);
    let totalOcc = primary.occurrences;
    for (const r of rest) {
      if (r.canonical_text !== primary.canonical_text) {
        mergedAliases.add(r.canonical_text);
      }
      r.aliases.forEach((a) => {
        if (a !== primary.canonical_text) mergedAliases.add(a);
      });
      r.source_files.forEach((sf) => mergedFiles.add(sf));
      totalOcc += r.occurrences;
    }

    updateFindingsUndoable((prev) =>
      prev
        .filter((f) => !restIds.has(f.id))
        .map((f) =>
          f.id === primary.id
            ? {
                ...f,
                aliases: Array.from(mergedAliases).sort((a, b) => b.length - a.length),
                source_files: Array.from(mergedFiles),
                occurrences: totalOcc,
              }
            : f
        )
    );
    setNotice(
      `已将 ${picked.length} 项合并至主实体“${primary.canonical_text}”，脱敏时将共享同一代号。`
    );
  };

  const handleBatchWhitelistSelected = async () => {
    const picked = visibleFindings.filter((f) => f.selected);
    if (picked.length === 0) return;
    try {
      const texts = picked.map((p) => p.canonical_text);
      await api.addWhitelistBatch(projectId, texts);
      const idSet = new Set(picked.map((p) => p.id));
      updateFindingsUndoable((prev) => prev.filter((f) => !idSet.has(f.id)));
      setNotice(`已批量将 ${texts.length} 项加入项目白名单（以后不再误报）。`);
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleWhitelistFinding = async (finding: ScanFinding) => {
    try {
      await api.addWhitelist(projectId, finding.canonical_text);
      updateFindingsUndoable((prev) => prev.filter((f) => f.id !== finding.id));
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleAddManualTerm = (term: string, category: EntityCategory) => {
    const clean = term.trim();
    if (!clean) return;
    const exists = findings.some(
      (f) => f.canonical_text === clean || f.aliases.includes(clean)
    );
    if (exists) {
      setNotice(`“${clean}”已在敏感项清单中`);
      return;
    }
    const count = scanResult
      ? scanResult.preview_text.split(clean).length - 1
      : 1;
    const manual: ScanFinding = {
      id: `manual_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
      text: clean,
      canonical_text: clean,
      category,
      source: "MANUAL",
      confidence: 1.0,
      selected: true,
      occurrences: Math.max(1, count),
      sample_contexts: [],
      aliases: [],
      source_files:
        activePreviewFile !== "__ALL__" ? [activePreviewFile] : [],
      note: "人工补录",
    };
    updateFindingsUndoable((prev) => [manual, ...prev]);
    setActiveFindingId(manual.id);
  };

  const toggleExcelCol = (sheet: string, colLabel: string) => {
    const colLetter = colLabel.split(":")[0].trim();
    setExcelAmountCols((prev) => {
      const current = new Set(prev[sheet] ?? []);
      if (current.has(colLetter)) current.delete(colLetter);
      else current.add(colLetter);
      return { ...prev, [sheet]: Array.from(current) };
    });
  };

  const handleApplyMask = async () => {
    setError(null);
    setNotice(null);
    setOpenDrawer(null);
    taskStartTsRef.current = Date.now();
    setApplying(true);
    try {
      const numericOptions =
        enableAmountScaling || enableDateShift
          ? {
              enable_amount_scaling: enableAmountScaling,
              enable_date_shift: enableDateShift,
              excel_amount_columns: excelAmountCols,
            }
          : null;

      const llmModelName =
        enableL3 && hasL3Available
          ? llmConfig?.model ??
            ollama?.models.find((m) => m.recommended)?.name ??
            null
          : null;

      if (inputMode === "text") {
        const res = await api.maskText(projectId, {
          text: rawText,
          findings,
          mode: maskMode,
          distinct_alias_tokens: distinctAliasTokens,
          numeric_options: numericOptions,
        });
        setApplyResult(res);
        setBatchResult(null);
      } else if (isBatchMode) {
        const targetDir =
          outputDir.trim() ||
          defaultBatchOutputDir(scanResult?.scanned_files ?? queuedPaths);
        setOutputDir(targetDir);
        const res = await api.maskBatch(projectId, {
          input_paths: scanResult?.scanned_files ?? queuedPaths,
          output_dir: targetDir,
          findings,
          mode: maskMode,
          distinct_alias_tokens: distinctAliasTokens,
          numeric_options: numericOptions,
          pdf_output_format: pdfFormat,
          export_companion_md: exportCompanionMd,
          generate_audit_report: generateAuditReport,
          used_l3_llm: enableL3 && hasL3Available,
          llm_model: llmModelName,
          image_mask_style: imageMaskStyle,
          enable_ocr: enableOcr,
          manual_boxes: manualBoxes,
        });
        setBatchResult(res);
        setApplyResult(null);
      } else {
        const srcFile = scanResult?.scanned_files[0] ?? queuedPaths[0];
        const targetOut =
          outputPath.trim() || buildDefaultOutputPath(srcFile, pdfFormat);
        setOutputPath(targetOut);
        const res = await api.maskFile(projectId, {
          input_path: srcFile,
          output_path: targetOut,
          findings,
          mode: maskMode,
          distinct_alias_tokens: distinctAliasTokens,
          numeric_options: numericOptions,
          pdf_output_format: pdfFormat,
          export_companion_md: exportCompanionMd,
          generate_audit_report: generateAuditReport,
          used_l3_llm: enableL3 && hasL3Available,
          llm_model: llmModelName,
          image_mask_style: imageMaskStyle,
          enable_ocr: enableOcr,
          manual_boxes: manualBoxes,
        });
        setApplyResult(res);
        setBatchResult(null);
      }
      onDataChanged();
      setStep(3);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  };

  const copyMaskedText = async () => {
    if (!applyResult?.masked_text) return;
    await writeSystemClipboard(applyResult.masked_text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  const hasResult = Boolean(applyResult || batchResult);

  return (
    <div className="flex h-full flex-col gap-2.5 overflow-hidden p-4">
      {/* Compact 3-Step Focus Stepper */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200/90 bg-white px-4 py-2 shadow-[0_1px_2px_rgba(0,0,0,0.02)]">
        <div className="flex items-center gap-1.5 text-xs">
          {[
            {
              id: 1 as WorkbenchStep,
              label:
                inputMode === "file" && queuedPaths.length > 0
                  ? `① 选择素材 (${queuedPaths.length})`
                  : "① 选择素材",
              enabled: true,
            },
            {
              id: 2 as WorkbenchStep,
              label: scanResult
                ? `② 复核敏感项 (${selectedCount}/${findings.length})`
                : "② 复核敏感项",
              enabled: Boolean(scanResult),
            },
            {
              id: 3 as WorkbenchStep,
              label: "③ 完成与体检单",
              enabled: hasResult,
            },
          ].map((s, idx) => (
            <React.Fragment key={s.id}>
              {idx > 0 && <span className="px-1 text-stone-300">›</span>}
              <button
                type="button"
                disabled={!s.enabled}
                onClick={() => s.enabled && setStep(s.id)}
                className={`rounded-lg px-3 py-1 font-semibold transition-colors ${
                  step === s.id
                    ? "bg-teal-800 text-white shadow-xs"
                    : s.enabled
                      ? "text-stone-700 hover:bg-stone-100"
                      : "cursor-not-allowed text-stone-300"
                }`}
              >
                {s.label}
              </button>
            </React.Fragment>
          ))}
        </div>

        {/* Right: Engine Pills (always visible, compact) */}
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="rounded-md bg-emerald-50 px-2 py-0.5 font-medium text-emerald-800 ring-1 ring-emerald-200/70">
            L1 规则
          </span>
          <label
            className={`inline-flex cursor-pointer items-center gap-1 rounded-md px-2 py-0.5 ring-1 ${
              health?.l2_ner_available
                ? "bg-sky-50 text-sky-900 ring-sky-200"
                : "bg-stone-50 text-stone-400 ring-stone-200"
            }`}
            title={health?.l2_ner_status}
          >
            <input
              type="checkbox"
              checked={enableL2 && Boolean(health?.l2_ner_available)}
              disabled={!health?.l2_ner_available}
              onChange={(e) => setEnableL2(e.target.checked)}
              className="accent-teal-700"
            />
            L2 NER
          </label>
          <label
            className="inline-flex cursor-pointer items-center gap-1 rounded-md bg-stone-50 px-2 py-0.5 text-stone-700 ring-1 ring-stone-200"
            title={health?.ocr_status}
          >
            <input
              type="checkbox"
              checked={enableOcr}
              onChange={(e) => setEnableOcr(e.target.checked)}
              className="accent-teal-700"
            />
            离线 OCR
          </label>
          {hasL3Available || runtimes?.ready_for_judge ? (
            <button
              type="button"
              onClick={() => setModelModalOpen(true)}
              title="点击管理或切换本地 AI 复判模型（支持内置 llama.cpp 免开 Ollama 直读本机模型）"
              className="inline-flex items-center gap-1 rounded-md bg-amber-50 px-2 py-0.5 font-medium text-amber-900 ring-1 ring-amber-200 hover:bg-amber-100"
            >
              <Sparkles className="h-3 w-3 text-amber-600" />
              {activeJudgeBadgeLabel}
              {enableL3FullScan && (
                <span className="ml-0.5 rounded bg-amber-600 px-1 text-[9.5px] text-white">
                  +全文扫漏
                </span>
              )}
            </button>
          ) : ollama?.installed ? (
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
              title="检测到本机已安装 Ollama 但尚未启动，点击一键拉起供第 ② 步 AI 复判使用"
              className="inline-flex items-center gap-1 rounded-md bg-amber-50 px-2 py-0.5 font-medium text-amber-900 ring-1 ring-amber-300 hover:bg-amber-100 disabled:opacity-60"
            >
              {startingOllama ? (
                <Loader2 className="h-3 w-3 animate-spin text-amber-700" />
              ) : (
                <Sparkles className="h-3 w-3 text-amber-600" />
              )}
              {startingOllama ? "正在启动 Ollama…" : "AI 复判 (一键启动 Ollama)"}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setModelModalOpen(true)}
              className="inline-flex items-center gap-1 rounded-md bg-stone-50 px-2 py-0.5 text-stone-600 ring-1 ring-stone-200 hover:bg-amber-50 hover:text-amber-900"
            >
              <Sparkles className="h-3 w-3 text-amber-500" />
              配置本地 AI 复判
            </button>
          )}
        </div>
      </div>

      {/* Live Progress Bar Banner (accurate elapsed timer + Cancel button) */}
      {progress?.active && (
        <div className="rounded-xl border border-teal-200 bg-teal-50/90 px-4 py-2.5 shadow-xs">
          <div className="flex items-center justify-between gap-3 text-xs">
            <div className="flex min-w-0 items-center gap-2 font-medium text-teal-950">
              <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-teal-700" />
              <span className="truncate">{progress.label}</span>
            </div>
            <div className="flex shrink-0 items-center gap-2 font-mono text-[11px] text-teal-800">
              <span>{progress.percent}%</span>
              <span className="text-teal-700">· 已用时 {formatDuration(progress.elapsedSec)}</span>
              {(scanning || judging) && (
                <button
                  type="button"
                  onClick={handleCancelActiveTask}
                  className="ml-1 rounded bg-white px-2.5 py-0.5 font-sans text-[11px] font-semibold text-rose-700 ring-1 ring-rose-300 hover:bg-rose-50"
                >
                  {judging ? "停止复判" : "取消扫描"}
                </button>
              )}
            </div>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-teal-200/70">
            <div
              className="h-full rounded-full bg-teal-700 transition-all duration-300 ease-out"
              style={{ width: `${progress.percent}%` }}
            />
          </div>
        </div>
      )}

      {error && (
        <div className="flex items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
          <button type="button" onClick={() => setError(null)} className="text-rose-500">
            ×
          </button>
        </div>
      )}

      {notice && (
        <div className="flex items-center justify-between rounded-lg border border-teal-200 bg-teal-50 px-3.5 py-1.5 text-xs text-teal-900">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-teal-600">
            ×
          </button>
        </div>
      )}

      {/* ==================== STEP 1: SELECT INPUTS ==================== */}
      {step === 1 && (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden">
          {/* Mode + Preset Bar */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200 bg-white px-4 py-2.5">
            <div className="inline-flex rounded-lg bg-stone-100 p-0.5 text-xs font-medium">
              <button
                type="button"
                onClick={() => setInputMode("text")}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ${
                  inputMode === "text"
                    ? "bg-white text-stone-900 shadow-xs"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                <FileText className="h-3.5 w-3.5" />
                文本 / 剪贴板
              </button>
              <button
                type="button"
                onClick={() => setInputMode("file")}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ${
                  inputMode === "file"
                    ? "bg-white text-stone-900 shadow-xs"
                    : "text-stone-600 hover:text-stone-900"
                }`}
              >
                <Upload className="h-3.5 w-3.5" />
                文档 / 图片 / 文件夹批量
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="text-stone-400">场景预设：</span>
              {(Object.keys(PRESET_META) as ScenarioPreset[]).map((k) => (
                <button
                  key={k}
                  type="button"
                  title={PRESET_META[k].desc}
                  onClick={() => setPreset(k)}
                  className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                    preset === k
                      ? "bg-teal-50 text-teal-900 ring-1 ring-teal-300"
                      : "text-stone-500 hover:bg-stone-100"
                  }`}
                >
                  {PRESET_META[k].label}
                </button>
              ))}
            </div>
          </div>

          {inputMode === "text" ? (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-stone-200 bg-white">
              <div className="flex items-center justify-between border-b border-stone-200 bg-stone-50/80 px-4 py-2 text-xs text-stone-500">
                <span>粘贴合同条款、纪要或聊天文字（已预置商业合同样例，可直接点击下方开始预扫）</span>
                <button
                  type="button"
                  onClick={() => setRawText("")}
                  className="text-stone-400 hover:text-stone-700"
                >
                  清空
                </button>
              </div>
              <textarea
                value={rawText}
                onChange={(e) => setRawText(e.target.value)}
                placeholder="在此粘贴待脱敏文本..."
                className="flex-1 resize-none p-4 text-[13.5px] leading-7 text-stone-800 outline-none"
              />
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-stone-200 bg-white">
              {/* Compact Action Bar */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-200 bg-stone-50/80 px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  {isTauriRuntime() && (
                    <>
                      <button
                        type="button"
                        onClick={handleAddFiles}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-800"
                      >
                        <FolderOpen className="h-3.5 w-3.5" />
                        添加文件（多选）
                      </button>
                      <button
                        type="button"
                        onClick={handleAddFolder}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
                      >
                        <FolderInput className="h-3.5 w-3.5" />
                        添加整个文件夹
                      </button>
                    </>
                  )}
                  <div className="flex items-center gap-1">
                    <input
                      type="text"
                      value={manualPathInput}
                      onChange={(e) => setManualPathInput(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && handleAddManualPath()}
                      placeholder="也可直接拖入文件/文件夹，或粘贴路径回车"
                      className="w-64 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-teal-600"
                    />
                    <button
                      type="button"
                      onClick={handleAddManualPath}
                      className="rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs text-stone-700 hover:bg-stone-50"
                    >
                      加入
                    </button>
                  </div>
                </div>

                {queuedPaths.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setQueuedPaths([]);
                      setFileExtFilter("ALL");
                      setFileTableSearch("");
                    }}
                    className="inline-flex items-center gap-1 text-xs text-stone-500 hover:text-rose-600"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    清空列表 ({queuedPaths.length})
                  </button>
                )}
              </div>

              {/* Clean Scrollable File Table (NEVER explodes with 100+ files!) */}
              {queuedPaths.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
                  <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-teal-50 text-teal-700">
                    <FileSpreadsheet className="h-7 w-7" />
                  </div>
                  <div>
                    <p className="text-sm font-semibold text-stone-800">
                      将文件或整个项目文件夹直接拖进此窗口，或点击上方按钮添加
                    </p>
                    <p className="mt-1 max-w-lg text-xs leading-5 text-stone-500">
                      支持 Word (.docx)、Excel (.xlsx)、PPT (.pptx)、文字/扫描型 PDF (.pdf)、截图图片 (.png/.jpg) 及文本 (.md/.txt)。自动跳过空文件与隐藏外部缓存，绝不覆盖源文件。
                    </p>
                  </div>
                </div>
              ) : (
                <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                  {/* Grouped Extension Summary & Filter Row */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-stone-100 bg-white px-4 py-2 text-[11px]">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => setFileExtFilter("ALL")}
                        className={`rounded-md px-2 py-0.5 font-medium ${
                          fileExtFilter === "ALL"
                            ? "bg-stone-800 text-white"
                            : "bg-stone-100 text-stone-600 hover:bg-stone-200"
                        }`}
                      >
                        全部 ({queuedPaths.length})
                      </button>
                      {extSummary.map(([ext, cnt]) => (
                        <button
                          key={ext}
                          type="button"
                          onClick={() => setFileExtFilter(ext)}
                          className={`rounded-md px-2 py-0.5 font-medium ${
                            fileExtFilter === ext
                              ? "bg-teal-700 text-white"
                              : "bg-stone-100 text-stone-600 hover:bg-stone-200"
                          }`}
                        >
                          {ext} · {cnt}
                        </button>
                      ))}
                    </div>
                    <div className="relative">
                      <Search className="pointer-events-none absolute left-2 top-1.5 h-3 w-3 text-stone-400" />
                      <input
                        type="text"
                        value={fileTableSearch}
                        onChange={(e) => setFileTableSearch(e.target.value)}
                        placeholder="搜索已添加文件名…"
                        className="w-48 rounded-md border border-stone-200 py-1 pr-2 pl-6 text-[11px] outline-none focus:border-teal-600"
                      />
                    </div>
                  </div>

                  {/* Scrollable Table Rows */}
                  <div className="flex-1 overflow-y-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="sticky top-0 bg-stone-50 text-[11px] text-stone-500">
                        <tr className="border-b border-stone-200">
                          <th className="w-10 py-2 pl-4 font-medium">#</th>
                          <th className="w-20 py-2 font-medium">类型</th>
                          <th className="py-2 font-medium">文件 / 文件夹名</th>
                          <th className="py-2 font-medium">所在目录</th>
                          <th className="w-14 py-2 pr-4 text-right font-medium">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-stone-100">
                        {filteredQueuedPaths.map((p, i) => (
                          <tr key={p} className="hover:bg-stone-50">
                            <td className="py-2 pl-4 font-mono text-[11px] text-stone-400">
                              {i + 1}
                            </td>
                            <td className="py-2">
                              <span className="rounded bg-stone-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-stone-600">
                                {fileExtBadge(p)}
                              </span>
                            </td>
                            <td className="max-w-[260px] truncate py-2 font-medium text-stone-800" title={p}>
                              {fileNameOnly(p)}
                            </td>
                            <td className="max-w-[280px] truncate py-2 font-mono text-[11px] text-stone-400" title={parentFolderOnly(p)}>
                              {parentFolderOnly(p) || "—"}
                            </td>
                            <td className="py-2 pr-4 text-right">
                              <button
                                type="button"
                                onClick={() =>
                                  setQueuedPaths((prev) => prev.filter((x) => x !== p))
                                }
                                className="rounded p-1 text-stone-400 hover:bg-rose-50 hover:text-rose-600"
                              >
                                <X className="h-3.5 w-3.5" />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  {/* Clean Output Destination Bar */}
                  <div className="flex flex-wrap items-center gap-2 border-t border-stone-200 bg-stone-50/90 px-4 py-2.5 text-xs">
                    <span className="shrink-0 font-medium text-stone-600">
                      {isBatchMode ? "批量输出目录" : "导出到新文件"}
                    </span>
                    {isBatchMode ? (
                      <>
                        <input
                          type="text"
                          value={outputDir}
                          onChange={(e) => setOutputDir(e.target.value)}
                          placeholder="脱敏产物与体检单统一输出至此目录"
                          className="flex-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 outline-none focus:border-teal-600"
                        />
                        {isTauriRuntime() && (
                          <button
                            type="button"
                            onClick={async () => {
                              const f = await pickFolder();
                              if (f) setOutputDir(f);
                            }}
                            className="shrink-0 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
                          >
                            选择目录
                          </button>
                        )}
                      </>
                    ) : (
                      <>
                        <input
                          type="text"
                          value={outputPath}
                          onChange={(e) => setOutputPath(e.target.value)}
                          placeholder="默认生成新文件，绝不覆盖源文件"
                          className="flex-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 outline-none focus:border-teal-600"
                        />
                        {isTauriRuntime() && (
                          <button
                            type="button"
                            onClick={async () => {
                              const p = await pickSaveFile(
                                outputPath || buildDefaultOutputPath(queuedPaths[0], pdfFormat)
                              );
                              if (p) setOutputPath(p);
                            }}
                            className="shrink-0 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 font-medium text-stone-700 hover:bg-stone-50"
                          >
                            另存为
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Step 1 Primary CTA Footer */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200 bg-white px-4 py-2.5">
            <div className="flex flex-wrap items-center gap-3 text-xs text-stone-500">
              <span>
                {inputMode === "text"
                  ? `已输入 ${rawText.length.toLocaleString()} 字`
                  : queuedPaths.length > 0
                    ? `已就绪 ${queuedPaths.length} 个文件/目录，预扫后进入清爽全屏复核`
                    : "请先添加待脱敏素材"}
              </span>
              <label
                className="inline-flex cursor-pointer items-center gap-1.5 rounded-md bg-amber-50/80 px-2 py-1 text-[11px] font-medium text-amber-900 ring-1 ring-amber-200/80"
                title="预扫完成后自动调用本地小模型复判去误报（仅本地运行，绝不上传云端）"
              >
                <input
                  type="checkbox"
                  checked={autoJudgeAfterScan}
                  onChange={(e) => setAutoJudgeAfterScan(e.target.checked)}
                  className="accent-amber-600"
                />
                <Sparkles className="h-3 w-3 text-amber-600" />
                预扫后自动 AI 复判去误报
              </label>
            </div>
            <button
              type="button"
              onClick={handleScan}
              disabled={scanning || judging || (inputMode === "file" && queuedPaths.length === 0)}
              className="inline-flex items-center gap-2 rounded-lg bg-teal-700 px-5 py-2 text-xs font-semibold text-white shadow-xs transition-colors hover:bg-teal-800 disabled:bg-stone-300"
            >
              {scanning ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ScanSearch className="h-4 w-4" />
              )}
              {scanning
                ? "正在预扫…"
                : isBatchMode
                  ? "开始批量统一预扫 →"
                  : "开始预扫识别 →"}
            </button>
          </div>
        </div>
      )}

      {/* ==================== STEP 2: FULL-FOCUS REVIEW ==================== */}
      {step === 2 && scanResult && (
        <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden">
          {/* Single 40px Status Capsule Bar (zero visual clutter!) */}
          <div className="relative flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200 bg-white px-3.5 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setStep(1)}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-stone-600 hover:bg-stone-100"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                重选素材
              </button>
              <span className="h-4 w-px bg-stone-200" />
              <span className="font-semibold text-stone-800">
                {scanResult.source_name}
              </span>

              {scanResult.warnings.length > 0 && (
                <button
                  type="button"
                  onClick={() =>
                    setOpenDrawer((d) => (d === "warnings" ? null : "warnings"))
                  }
                  className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 transition-colors ${
                    openDrawer === "warnings"
                      ? "bg-amber-600 text-white ring-amber-600"
                      : "bg-amber-50 text-amber-900 ring-amber-300 hover:bg-amber-100"
                  }`}
                >
                  <AlertTriangle className="h-3.5 w-3.5" />
                  {scanResult.warnings.length} 项隐性风险
                  <ChevronDown className="h-3 w-3" />
                </button>
              )}

              {colSuggestions.length > 0 && (
                <button
                  type="button"
                  onClick={() =>
                    setOpenDrawer((d) => (d === "excel" ? null : "excel"))
                  }
                  className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 transition-colors ${
                    openDrawer === "excel"
                      ? "bg-sky-700 text-white ring-sky-700"
                      : "bg-sky-50 text-sky-900 ring-sky-200 hover:bg-sky-100"
                  }`}
                >
                  <FileSpreadsheet className="h-3.5 w-3.5" />
                  Excel 列感知 ({colSuggestions.filter((c) => c.selected).length}/{colSuggestions.length})
                  <ChevronDown className="h-3 w-3" />
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {/* v0.5.5 One-Click Model Switcher + Calibrated Local AI Judge + 0-ms Strictness Switcher */}
              <select
                value={selectedJudgeTarget}
                disabled={judging}
                onChange={(e) => handleSelectJudgeTarget(e.target.value)}
                title="切换 AI 智能复判使用的本地引擎与模型（无需启动 Ollama 即可用内置 llama.cpp 直读本地模型）"
                className="max-w-[205px] rounded-lg border border-amber-300 bg-amber-50/70 px-2 py-1.5 text-[11px] font-medium text-amber-950 outline-none focus:border-amber-600"
              >
                <option value="auto">模型：自动选择（智能优先）</option>
                {runtimes?.ollama.available && runtimes.ollama.models.length > 0 && (
                  <optgroup label="本机 Ollama（GPU 极速 · 运行中）">
                    {runtimes.ollama.models
                      .filter((m) => !/embed|ocr|rerank/i.test(m.name))
                      .map((m) => (
                        <option key={`ol_${m.name}`} value={`ollama::${m.name}`}>
                          Ollama · {m.name}
                        </option>
                      ))}
                  </optgroup>
                )}
                {runtimes?.lm_studio.available && runtimes.lm_studio.models.length > 0 && (
                  <optgroup label="本机 LM Studio（运行中）">
                    {runtimes.lm_studio.models.map((m) => (
                      <option key={`lms_${m}`} value={`lm_studio::${m}`}>
                        LM Studio · {m}
                      </option>
                    ))}
                  </optgroup>
                )}
                {installedManagedModels.length > 0 && (
                  <optgroup label="内置 llama.cpp（免开 Ollama · 用完自动释放）">
                    {installedManagedModels.map((m) => (
                      <option key={`mg_${m.id}`} value={`managed::${m.id}`}>
                        llama.cpp · {m.filename}
                      </option>
                    ))}
                  </optgroup>
                )}
                <option value="__manage__">⚙ 下载 / 导入 / 管理本地模型…</option>
              </select>

              <div className="inline-flex items-center overflow-hidden rounded-lg ring-1 ring-amber-300">
                <button
                  type="button"
                  disabled={judging || findings.length === 0}
                  onClick={() => void handleRunAiJudge()}
                  title="调用本地小模型单 Token 校准概率复判：自动筛掉表头/通用词误报，不确定项置顶交给你确认（绝不上传云端）"
                  className="inline-flex items-center gap-1.5 bg-amber-600 px-3 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-amber-700 disabled:bg-stone-300"
                >
                  {judging ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Sparkles className="h-3.5 w-3.5" />
                  )}
                  {judging
                    ? "AI 复判中…"
                    : judgeReport
                      ? "重新 AI 复判"
                      : "AI 智能复判去误报"}
                </button>
                <div className="inline-flex items-center bg-amber-50/90 p-0.5 text-[10.5px]">
                  {(["strict", "balanced", "lean"] as JudgeStrictness[]).map((lvl) => {
                    const p = JUDGE_STRICTNESS_PROFILES[lvl];
                    const active = judgeStrictness === lvl;
                    return (
                      <button
                        key={lvl}
                        type="button"
                        disabled={judging}
                        onClick={() => handleChangeJudgeStrictness(lvl)}
                        title={p.hint}
                        className={`rounded px-2 py-1 font-medium transition-colors ${
                          active
                            ? "bg-white text-amber-950 shadow-xs"
                            : "text-amber-900/70 hover:text-amber-950"
                        }`}
                      >
                        {p.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="inline-flex rounded-lg bg-stone-100 p-0.5 text-[11px] font-medium">
                <button
                  type="button"
                  onClick={() => handleChangeMaskMode("REVERSIBLE")}
                  className={`rounded-md px-2.5 py-1 ${
                    maskMode === "REVERSIBLE"
                      ? "bg-white text-teal-900 shadow-xs"
                      : "text-stone-600"
                  }`}
                >
                  可逆脱敏
                </button>
                <button
                  type="button"
                  onClick={() => handleChangeMaskMode("IRREVERSIBLE")}
                  className={`rounded-md px-2.5 py-1 ${
                    maskMode === "IRREVERSIBLE"
                      ? "bg-white text-stone-900 shadow-xs"
                      : "text-stone-600"
                  }`}
                >
                  不可逆打码
                </button>
              </div>

              <button
                type="button"
                onClick={() =>
                  setOpenDrawer((d) => (d === "options" ? null : "options"))
                }
                className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px] font-medium ring-1 ${
                  openDrawer === "options" || enableAmountScaling || enableDateShift
                    ? "bg-teal-50 text-teal-900 ring-teal-300"
                    : "bg-white text-stone-700 ring-stone-200 hover:bg-stone-50"
                }`}
              >
                <SlidersHorizontal className="h-3.5 w-3.5" />
                导出与数值选项
                <ChevronDown className="h-3 w-3" />
              </button>
            </div>
          </div>

          {/* On-Demand Collapsible Drawer (ONLY shown when user clicks a capsule!) */}
          {openDrawer === "warnings" && (
            <div className="max-h-44 space-y-1.5 overflow-y-auto rounded-xl border border-amber-300 bg-amber-50/95 p-3 text-xs text-amber-950">
              <div className="flex items-center justify-between font-semibold text-amber-900">
                <span>隐性泄密与跳过文件明细（共 {scanResult.warnings.length} 项）</span>
                <button type="button" onClick={() => setOpenDrawer(null)} className="text-amber-700">
                  收起 ×
                </button>
              </div>
              {scanResult.warnings.map((w, i) => (
                <div key={i} className="flex items-start gap-2 text-[11px]">
                  <span
                    className={`mt-0.5 shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      w.severity === "high"
                        ? "bg-rose-100 text-rose-800"
                        : "bg-amber-200/80 text-amber-900"
                    }`}
                  >
                    {w.location}
                  </span>
                  <span>{w.message}</span>
                </div>
              ))}
            </div>
          )}

          {openDrawer === "excel" && (
            <div className="max-h-40 space-y-2 overflow-y-auto rounded-xl border border-sky-200 bg-sky-50/90 p-3 text-xs">
              <div className="flex items-center justify-between font-semibold text-sky-900">
                <span>Excel 表头列感知（点击开关整列敏感词）</span>
                <button type="button" onClick={() => setOpenDrawer(null)} className="text-sky-700">
                  收起 ×
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {colSuggestions.map((s, idx) => (
                  <button
                    key={`${s.sheet}_${s.col_letter}`}
                    type="button"
                    onClick={() => toggleExcelColSuggestion(idx)}
                    title={`样例：${s.sample_values.join("、")}`}
                    className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                      s.selected
                        ? "bg-sky-700 text-white"
                        : "bg-white text-stone-500 ring-1 ring-stone-200 line-through"
                    }`}
                  >
                    {s.sheet}!{s.col_letter} {s.header} ({s.sample_count})
                  </button>
                ))}
              </div>
            </div>
          )}

          {openDrawer === "options" && (
            <div className="max-h-56 space-y-2.5 overflow-y-auto rounded-xl border border-teal-200 bg-white p-3.5 text-xs shadow-xs">
              <div className="flex items-center justify-between font-semibold text-stone-800">
                <span>高级导出、数值保护与格式设置</span>
                <button type="button" onClick={() => setOpenDrawer(null)} className="text-stone-500">
                  收起 ×
                </button>
              </div>
              <div className="flex flex-wrap gap-x-5 gap-y-2 text-stone-700">
                {maskMode === "REVERSIBLE" && (
                  <label className="flex cursor-pointer items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={distinctAliasTokens}
                      onChange={(e) => setDistinctAliasTokens(e.target.checked)}
                      className="accent-teal-700"
                    />
                    区分全称与简称代号 ([公司_01_简称])
                  </label>
                )}
                <label className="flex cursor-pointer items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={enableAmountScaling}
                    onChange={(e) => setEnableAmountScaling(e.target.checked)}
                    className="accent-teal-700"
                  />
                  金额等比例缩放（跳过年份/税率/条款）
                </label>
                <label className="flex cursor-pointer items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={enableDateShift}
                    onChange={(e) => setEnableDateShift(e.target.checked)}
                    className="accent-teal-700"
                  />
                  日期统一平移
                </label>
                {inputMode === "file" && (
                  <>
                    <label className="flex cursor-pointer items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={exportCompanionMd}
                        onChange={(e) => setExportCompanionMd(e.target.checked)}
                        className="accent-teal-700"
                      />
                      同时生成 AI 专用 .md 副本
                    </label>
                    <label className="flex cursor-pointer items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={generateAuditReport}
                        onChange={(e) => setGenerateAuditReport(e.target.checked)}
                        className="accent-teal-700"
                      />
                      生成合规《脱敏体检单.md》
                    </label>
                    {hasPdfInQueue && (
                      <select
                        value={pdfFormat}
                        onChange={(e) => {
                          const nextFmt = e.target.value as "pdf" | "md" | "docx" | "txt";
                          setPdfFormat(nextFmt);
                          const singleSrc = scanResult?.scanned_files[0] ?? queuedPaths[0];
                          if (!isBatchMode && singleSrc && /\.pdf$/i.test(singleSrc)) {
                            setOutputPath(buildDefaultOutputPath(singleSrc, nextFmt));
                          }
                        }}
                        className="rounded border border-stone-200 px-2 py-0.5 text-xs"
                      >
                        <option value="pdf">PDF 原格式输出 (.pdf · 保留排版)</option>
                        <option value="md">PDF 转为纯文本 (.md)</option>
                        <option value="docx">PDF 转为 Word (.docx)</option>
                        <option value="txt">PDF 转为文本 (.txt)</option>
                      </select>
                    )}
                    {(hasImageInQueue || hasPdfInQueue) && (
                      <select
                        value={imageMaskStyle}
                        onChange={(e) => {
                          setImageMaskStyle(e.target.value as ImageMaskStyle);
                          setImageStyleManualOverride(true);
                        }}
                        className="rounded border border-stone-200 px-2 py-0.5 text-xs"
                      >
                        <option value="token_box">扫描件/图片：白底印代号 [公司_01]（可逆默认推荐）</option>
                        <option value="black">扫描件/图片/不可逆PDF：纯黑涂黑块（正式合规默认）</option>
                        <option value="mosaic">扫描件/图片：马赛克（备选）</option>
                      </select>
                    )}
                  </>
                )}
              </div>

              {enableAmountScaling && Object.keys(scanResult.excel_sheets).length > 0 && (
                <div className="space-y-1.5 border-t border-stone-100 pt-2">
                  <div className="text-[11px] font-medium text-stone-600">
                    勾选需要等比例缩放的 Excel 金额列（还原时自动记忆反算）：
                  </div>
                  {Object.entries(scanResult.excel_sheets).map(([sheet, cols]) => (
                    <div key={sheet} className="flex flex-wrap items-center gap-1.5">
                      <span className="rounded bg-stone-100 px-1.5 py-0.5 text-[11px] font-semibold text-stone-700">
                        {sheet}
                      </span>
                      {cols.map((col) => {
                        const letter = col.split(":")[0].trim();
                        const active = (excelAmountCols[sheet] ?? []).includes(letter);
                        return (
                          <button
                            key={col}
                            type="button"
                            onClick={() => toggleExcelCol(sheet, col)}
                            className={`rounded px-2 py-0.5 text-[11px] ${
                              active
                                ? "bg-teal-700 text-white"
                                : "bg-stone-100 text-stone-600 hover:bg-stone-200"
                            }`}
                          >
                            {col}
                          </button>
                        );
                      })}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* FULL-HEIGHT 85%+ SPLIT REVIEW STUDIO */}
          <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-12">
            {/* Left Pane (7 cols): Per-File Switcher + HighlightPreview */}
            <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-stone-200/90 bg-white lg:col-span-7">
              {previewFileNames.length > 1 && (
                <div className="flex items-center justify-between gap-2 border-b border-stone-200 bg-teal-50/50 px-3 py-1.5 text-xs">
                  <span className="shrink-0 font-medium text-teal-900">当前预览文件：</span>
                  <select
                    value={activePreviewFile}
                    onChange={(e) => setActivePreviewFile(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-teal-200 bg-white px-2.5 py-1 text-xs font-medium text-stone-800 outline-none focus:border-teal-600"
                  >
                    <option value="__ALL__">
                      全部合并摘要（共 {previewFileNames.length} 个文件）
                    </option>
                    {previewFileNames.map((fn) => (
                      <option key={fn} value={fn}>
                        {fn}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <div className="min-h-0 flex-1 overflow-hidden">
                <HighlightPreview
                  text={activePreviewText}
                  findings={findings}
                  maskMode={maskMode}
                  activeFindingId={activeFindingId}
                  visualFilePath={activeVisualFilePath}
                  manualBoxes={manualBoxes}
                  onSelectFinding={setActiveFindingId}
                  onAddManualTerm={handleAddManualTerm}
                  onAttachAliasToFinding={handleAttachAliasToFinding}
                  onUncheckFinding={(fid) =>
                    updateFindingsUndoable((prev) =>
                      prev.map((f) => (f.id === fid ? { ...f, selected: false } : f))
                    )
                  }
                  onRenameFinding={handleRenameFinding}
                  onChangeFindingCategory={handleChangeFindingCategory}
                  onWhitelistFindingById={(fid) => {
                    const target = findings.find((f) => f.id === fid);
                    if (target) void handleWhitelistFinding(target);
                  }}
                  onAddManualBox={(b) => setManualBoxes((prev) => [...prev, b])}
                  onRemoveManualBox={(bid) =>
                    setManualBoxes((prev) => prev.filter((b) => b.id !== bid))
                  }
                  onClearPageBoxes={(fp, pg) =>
                    setManualBoxes((prev) =>
                      prev.filter(
                        (b) =>
                          !(
                            (b.file_path === fp ||
                              fileNameOnly(b.file_path) === fileNameOnly(fp)) &&
                            b.page === pg
                          )
                      )
                    )
                  }
                />
              </div>
            </div>

            {/* Right Pane (5 cols): Controllable Checklist + Sticky Execute Footer */}
            <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-stone-200/90 bg-white lg:col-span-5">
              <div className="space-y-2 border-b border-stone-200 bg-stone-50/80 px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Layers className="h-4 w-4 text-teal-700" />
                    <span className="text-xs font-semibold text-stone-800">敏感项清单</span>
                    <span className="rounded-full bg-teal-50 px-2 py-0.5 text-[11px] font-semibold text-teal-800">
                      已选 {selectedCount} / {findings.length}
                    </span>
                  </div>
                  <div className="flex items-center gap-1 text-[11px]">
                    {undoStack.length > 0 && (
                      <button
                        type="button"
                        onClick={handleUndo}
                        title="撤销上一步修改 (Ctrl+Z)"
                        className="inline-flex items-center gap-0.5 rounded bg-white px-1.5 py-0.5 font-medium text-teal-800 ring-1 ring-teal-200 hover:bg-teal-50"
                      >
                        <Undo2 className="h-3 w-3" />
                        撤销
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setAddingManualOpen((v) => !v)}
                      title="直接手动输入需要脱敏的敏感词"
                      className="inline-flex items-center gap-0.5 rounded bg-teal-700 px-1.5 py-0.5 font-medium text-white hover:bg-teal-800"
                    >
                      <Plus className="h-3 w-3" />
                      手动加词
                    </button>
                    <button
                      type="button"
                      onClick={() => selectAllVisible(true)}
                      className="rounded px-1.5 py-0.5 text-stone-600 hover:bg-stone-200/70"
                    >
                      全选
                    </button>
                    <button
                      type="button"
                      onClick={() => selectAllVisible(false)}
                      className="rounded px-1.5 py-0.5 text-stone-600 hover:bg-stone-200/70"
                    >
                      全不选
                    </button>
                    <button
                      type="button"
                      onClick={invertVisible}
                      className="rounded px-1.5 py-0.5 text-stone-600 hover:bg-stone-200/70"
                    >
                      反选
                    </button>
                  </div>
                </div>

                {/* Quick Manual Add Term Input Bar */}
                {addingManualOpen && (
                  <div className="flex items-center gap-1.5 rounded-lg border border-teal-200 bg-teal-50/70 p-1.5 text-[11px]">
                    <input
                      type="text"
                      autoFocus
                      value={manualNewTerm}
                      onChange={(e) => setManualNewTerm(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && manualNewTerm.trim()) {
                          handleAddManualTerm(manualNewTerm.trim(), manualNewCat);
                          setManualNewTerm("");
                          setAddingManualOpen(false);
                        } else if (e.key === "Escape") {
                          setAddingManualOpen(false);
                        }
                      }}
                      placeholder="输入漏网词（公司/人名/项目代号），回车即加…"
                      className="min-w-0 flex-1 rounded border border-teal-300 bg-white px-2 py-1 text-xs outline-none focus:border-teal-600"
                    />
                    <select
                      value={manualNewCat}
                      onChange={(e) => setManualNewCat(e.target.value as EntityCategory)}
                      className="rounded border border-teal-200 bg-white px-1.5 py-1 text-[11px] text-stone-700 outline-none"
                    >
                      <option value="COMPANY">公司</option>
                      <option value="PERSON">人物</option>
                      <option value="LOCATION">地址</option>
                      <option value="CUSTOM">自定义</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => {
                        if (manualNewTerm.trim()) {
                          handleAddManualTerm(manualNewTerm.trim(), manualNewCat);
                          setManualNewTerm("");
                          setAddingManualOpen(false);
                        }
                      }}
                      className="rounded bg-teal-700 px-2.5 py-1 font-semibold text-white hover:bg-teal-800"
                    >
                      加入
                    </button>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-1.5">
                  <div className="relative flex-1">
                    <Search className="pointer-events-none absolute left-2 top-1.5 h-3 w-3 text-stone-400" />
                    <input
                      type="text"
                      value={listSearch}
                      onChange={(e) => setListSearch(e.target.value)}
                      placeholder="过滤词/文件名…（双击主词改词 · Shift 连选）"
                      className="w-full rounded-md border border-stone-200 bg-white py-1 pr-2 pl-6 text-[11px] outline-none focus:border-teal-600"
                    />
                  </div>
                  {previewFileNames.length > 1 && activePreviewFile !== "__ALL__" && (
                    <label
                      className="inline-flex cursor-pointer items-center gap-1 rounded-md bg-white px-2 py-1 text-[11px] text-teal-900 ring-1 ring-teal-200"
                      title="仅显示左侧当前预览文件中出现的敏感词"
                    >
                      <input
                        type="checkbox"
                        checked={onlyCurrentFileFilter}
                        onChange={(e) => setOnlyCurrentFileFilter(e.target.checked)}
                        className="accent-teal-700"
                      />
                      仅看当前文件
                    </label>
                  )}
                  {visibleSelectedIds.length >= 2 && (
                    <button
                      type="button"
                      onClick={handleMergeSelectedFindings}
                      className="inline-flex items-center gap-1 rounded-md bg-teal-50 px-2 py-1 text-[11px] font-medium text-teal-800 ring-1 ring-teal-200 hover:bg-teal-100"
                    >
                      <GitMerge className="h-3 w-3" />
                      合并({visibleSelectedIds.length})
                    </button>
                  )}
                  {visibleSelectedIds.length >= 1 && (
                    <button
                      type="button"
                      onClick={handleBatchWhitelistSelected}
                      className="rounded-md bg-white px-2 py-1 text-[11px] font-medium text-stone-600 ring-1 ring-stone-200 hover:bg-stone-100"
                    >
                      批加白名单
                    </button>
                  )}
                </div>

                {categoriesPresent.length > 1 && (
                  <div className="flex flex-wrap gap-1">
                    <button
                      type="button"
                      onClick={() => setCategoryFilter("ALL")}
                      className={`rounded-md px-2 py-0.5 text-[10.5px] font-medium ${
                        categoryFilter === "ALL"
                          ? "bg-stone-800 text-white"
                          : "bg-white text-stone-600 ring-1 ring-stone-200"
                      }`}
                    >
                      全类 ({findings.length})
                    </button>
                    {categoriesPresent.map(([cat, cnt]) => {
                      const meta = CATEGORY_META[cat] ?? CATEGORY_META.CUSTOM;
                      return (
                        <button
                          key={cat}
                          type="button"
                          onClick={() => setCategoryFilter(cat)}
                          className={`rounded-md px-2 py-0.5 text-[10.5px] font-medium ${
                            categoryFilter === cat
                              ? "bg-stone-800 text-white"
                              : `${meta.bg} ${meta.text} ring-1 ${meta.ring}`
                          }`}
                        >
                          {meta.label} ({cnt})
                        </button>
                      );
                    })}
                  </div>
                )}

                {sourcesPresent.length > 1 && (
                  <div className="flex flex-wrap items-center gap-1 text-[10px]">
                    <span className="text-stone-400">来源:</span>
                    <button
                      type="button"
                      onClick={() => setSourceFilter("ALL")}
                      className={`rounded px-1.5 py-0.5 ${
                        sourceFilter === "ALL"
                          ? "bg-stone-700 text-white"
                          : "bg-stone-100 text-stone-600"
                      }`}
                    >
                      全部
                    </button>
                    {sourcesPresent.map(([src, cnt]) => (
                      <button
                        key={src}
                        type="button"
                        onClick={() => setSourceFilter(src)}
                        className={`rounded px-1.5 py-0.5 ${
                          sourceFilter === src
                            ? "bg-teal-700 text-white"
                            : "bg-stone-100 text-stone-600"
                        }`}
                      >
                        {SOURCE_LABELS[src]} ({cnt})
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Scrollable 3-Zone Calibrated Findings List */}
              <div className="flex-1 overflow-y-auto">
                {visibleFindings.length === 0 ? (
                  <div className="flex h-full items-center justify-center p-6 text-center text-xs text-stone-400">
                    当前筛选下无候选项，可在左侧原文划词或通过搜索核对一键补录
                  </div>
                ) : (
                  (() => {
                    const renderRow = (item: ScanFinding) => {
                      const idx = visibleIndexMap.get(item.id) ?? 0;
                      const meta = CATEGORY_META[item.category] ?? CATEGORY_META.CUSTOM;
                      const isActive = activeFindingId === item.id;
                      const hasProb =
                        item.judge_prob !== undefined && item.judge_prob !== null;
                      const sensPctText = hasProb
                        ? `${Math.round((item.judge_prob as number) * 100)}%`
                        : "";
                      const fpPctText = hasProb
                        ? `${Math.round((1 - (item.judge_prob as number)) * 100)}%`
                        : "";
                      return (
                        <div
                          key={item.id}
                          onClick={() => setActiveFindingId(item.id)}
                          className={`group flex items-start gap-2.5 border-b border-stone-100 px-3.5 py-2 transition-colors ${
                            isActive
                              ? "bg-teal-50/50"
                              : item.judge_verdict === "UNCERTAIN" && item.selected
                                ? "bg-amber-50/35 hover:bg-amber-50/70"
                                : item.judge_verdict === "UNCERTAIN" && !item.selected
                                  ? "bg-stone-50/60 hover:bg-stone-100/70"
                                  : "hover:bg-stone-50"
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={item.selected}
                            onChange={() => {}}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleRowCheck(item.id, idx, e.shiftKey);
                            }}
                            className="mt-1 h-4 w-4 cursor-pointer rounded accent-teal-700"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              {editingFindingId === item.id ? (
                                <input
                                  type="text"
                                  autoFocus
                                  value={editingDraft}
                                  onClick={(e) => e.stopPropagation()}
                                  onChange={(e) => setEditingDraft(e.target.value)}
                                  onBlur={() => handleCommitInlineEdit(item.id)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") handleCommitInlineEdit(item.id);
                                    if (e.key === "Escape") setEditingFindingId(null);
                                  }}
                                  className="min-w-[140px] flex-1 rounded border border-teal-500 bg-white px-2 py-0.5 text-xs font-semibold text-stone-900 outline-none"
                                />
                              ) : (
                                <span
                                  onDoubleClick={(e) => {
                                    e.stopPropagation();
                                    handleStartInlineEdit(item);
                                  }}
                                  className={`cursor-text truncate text-xs font-semibold ${
                                    item.selected
                                      ? "text-stone-900"
                                      : "text-stone-400 line-through"
                                  }`}
                                  title={`${item.canonical_text}（双击可直接改词）`}
                                >
                                  {item.canonical_text}
                                </span>
                              )}
                              {/* Target masked token preview so users immediately see what it turns into */}
                              {item.selected && previewTokenById.get(item.id) && (
                                <span
                                  title="执行脱敏后将替换为该代号（点击左侧“双栏对照”可看全文效果）"
                                  className="rounded bg-teal-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-teal-800 ring-1 ring-teal-200"
                                >
                                  → {previewTokenById.get(item.id)}
                                </span>
                              )}
                              {/* Clickable Inline Category Switcher */}
                              <select
                                value={item.category}
                                onClick={(e) => e.stopPropagation()}
                                onChange={(e) => {
                                  e.stopPropagation();
                                  handleChangeFindingCategory(
                                    item.id,
                                    e.target.value as EntityCategory
                                  );
                                }}
                                title="点击可直接切换该敏感项类别，目标代号实时联动"
                                className={`cursor-pointer rounded px-1 py-0.5 text-[10px] font-medium outline-none ring-1 ${meta.bg} ${meta.text} ${meta.ring}`}
                              >
                                {(Object.keys(CATEGORY_META) as EntityCategory[])
                                  .filter((c) => c !== "AMOUNT" && c !== "DATE")
                                  .map((c) => (
                                    <option key={c} value={c} className="bg-white text-stone-800">
                                      {CATEGORY_META[c].label}
                                    </option>
                                  ))}
                              </select>
                              <span className="rounded bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-500">
                                {SOURCE_LABELS[item.source]}
                              </span>
                              {/* Calibrated AI Judge Sensitivity Probability Badge */}
                              {item.judge_verdict === "UNCERTAIN" && item.selected && (
                                <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900 ring-1 ring-amber-300">
                                  ⚠ 敏感 {sensPctText}
                                </span>
                              )}
                              {item.judge_verdict === "UNCERTAIN" && !item.selected && (
                                <span className="rounded bg-stone-200/80 px-1.5 py-0.5 text-[10px] font-semibold text-stone-700 ring-1 ring-stone-300">
                                  偏向误报 · 敏感 {sensPctText}
                                </span>
                              )}
                              {item.judge_verdict === "KEEP" && (
                                <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-800 ring-1 ring-emerald-200">
                                  ✓ AI 确认 {sensPctText}
                                </span>
                              )}
                              {item.judge_verdict === "FIXED" && (
                                <span className="rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-semibold text-sky-800 ring-1 ring-sky-200">
                                  ✂ AI 已修剪边界 {sensPctText}
                                </span>
                              )}
                              {item.judge_verdict === "REJECT" && (
                                <span className="rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700 ring-1 ring-rose-200">
                                  误报 {fpPctText}
                                </span>
                              )}
                              <span className="text-[10px] text-stone-400">×{item.occurrences}</span>
                            </div>

                            {(item.aliases.length > 0 || isActive) && (
                              <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-stone-500">
                                {item.aliases.length > 0 && <span>简称：</span>}
                                {item.aliases.map((al) => (
                                  <span
                                    key={al}
                                    className="inline-flex items-center gap-0.5 rounded bg-sky-50 px-1.5 py-0.5 font-medium text-sky-800"
                                  >
                                    {al}
                                    <button
                                      type="button"
                                      title="移除此简称"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleRemoveAliasFromFinding(item.id, al);
                                      }}
                                      className="rounded hover:bg-sky-200/70"
                                    >
                                      <X className="h-2.5 w-2.5" />
                                    </button>
                                  </span>
                                ))}
                                {addingAliasForId === item.id ? (
                                  <input
                                    type="text"
                                    autoFocus
                                    value={aliasDraft}
                                    onClick={(e) => e.stopPropagation()}
                                    onChange={(e) => setAliasDraft(e.target.value)}
                                    onBlur={() => {
                                      if (aliasDraft.trim()) {
                                        handleAttachAliasToFinding(item.id, aliasDraft.trim());
                                      }
                                      setAliasDraft("");
                                      setAddingAliasForId(null);
                                    }}
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter") {
                                        if (aliasDraft.trim()) {
                                          handleAttachAliasToFinding(item.id, aliasDraft.trim());
                                        }
                                        setAliasDraft("");
                                        setAddingAliasForId(null);
                                      } else if (e.key === "Escape") {
                                        setAliasDraft("");
                                        setAddingAliasForId(null);
                                      }
                                    }}
                                    placeholder="输入简称回车…"
                                    className="w-28 rounded border border-sky-300 bg-white px-1.5 py-0.5 text-[10.5px] text-stone-800 outline-none"
                                  />
                                ) : (
                                  isActive && (
                                    <button
                                      type="button"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        setAddingAliasForId(item.id);
                                        setAliasDraft("");
                                      }}
                                      className="rounded bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-600 hover:bg-sky-50 hover:text-sky-800"
                                    >
                                      + 加简称
                                    </button>
                                  )
                                )}
                              </div>
                            )}

                            {/* Context peek for active row */}
                            {isActive && item.sample_contexts[0] && (
                              <div className="mt-1 truncate rounded bg-stone-100/80 px-2 py-0.5 text-[10.5px] text-stone-600" title={item.sample_contexts[0]}>
                                上下文：{item.sample_contexts[0]}
                              </div>
                            )}

                            {/* Clickable File Tags -> jump straight to that file preview! */}
                            {previewFileNames.length > 1 && item.source_files.length > 0 && (
                              <div className="mt-1 flex flex-wrap items-center gap-1">
                                {item.source_files.slice(0, 4).map((sf) => (
                                  <button
                                    key={sf}
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setActiveFindingId(item.id);
                                      if (scanResult.file_previews?.[sf] !== undefined) {
                                        setActivePreviewFile(sf);
                                      }
                                    }}
                                    title={`点击在左侧定位预览 ${sf}`}
                                    className={`max-w-[160px] truncate rounded px-1.5 py-0.5 text-[10px] transition-colors ${
                                      activePreviewFile === sf
                                        ? "bg-teal-700 font-medium text-white"
                                        : "bg-teal-50 text-teal-800 hover:bg-teal-100"
                                    }`}
                                  >
                                    📄 {sf}
                                  </button>
                                ))}
                                {item.source_files.length > 4 && (
                                  <span className="text-[10px] text-stone-400">
                                    +{item.source_files.length - 4} 文件
                                  </span>
                                )}
                              </div>
                            )}

                            {item.judge_reason && item.judge_verdict !== "SKIPPED" && (
                              <div className="mt-0.5 text-[10.5px] text-stone-500">
                                {item.judge_reason}
                              </div>
                            )}
                            {item.note && (
                              <div className="mt-0.5 text-[10.5px] text-amber-700">{item.note}</div>
                            )}
                          </div>

                          <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100">
                            <button
                              type="button"
                              title="手动修改该敏感词的抓词范围（回车确认）"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleStartInlineEdit(item);
                              }}
                              className="inline-flex items-center gap-0.5 rounded px-1.5 py-1 text-[11px] text-stone-500 hover:bg-teal-50 hover:text-teal-800"
                            >
                              <Pencil className="h-3 w-3" />
                              改词
                            </button>
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleWhitelistFinding(item);
                              }}
                              className="rounded px-1.5 py-1 text-[11px] text-stone-400 hover:bg-stone-200/70 hover:text-stone-700"
                            >
                              白名单
                            </button>
                          </div>
                        </div>
                      );
                    };

                    return (
                      <div>
                        {/* ZONE 1A: Pinned Leaning-Sensitive Uncertain Items (checked) */}
                        {uncertainCheckedVisible.length > 0 && (
                          <div>
                            <div className="sticky top-0 z-10 flex items-center justify-between border-b border-amber-200 bg-amber-50 px-3.5 py-1.5 text-[11px] font-semibold text-amber-900">
                              <span>
                                ⚠ 偏向敏感 · 建议人工看一眼（{uncertainCheckedVisible.length} 项，默认保留勾选）
                              </span>
                            </div>
                            {uncertainCheckedVisible.map(renderRow)}
                          </div>
                        )}

                        {/* ZONE 1B: Visible Leaning-FP Items (25%~50%, unchecked by default, 1-sec safety glance) */}
                        {uncertainUncheckedVisible.length > 0 && (
                          <div>
                            <div className="flex items-center justify-between border-y border-stone-200 bg-stone-100/90 px-3.5 py-1.5 text-[11px] font-semibold text-stone-700">
                              <span>
                                偏向误报 · 已默认取消勾选（{uncertainUncheckedVisible.length} 项 · 如系简称/代号可一键勾回）
                              </span>
                            </div>
                            {uncertainUncheckedVisible.map(renderRow)}
                          </div>
                        )}

                        {/* ZONE 2: Main Confirmed / Fixed / Regular Items */}
                        {mainVisible.length > 0 && (
                          <div>
                            {(uncertainCheckedVisible.length > 0 ||
                              uncertainUncheckedVisible.length > 0) && (
                              <div className="border-b border-stone-200 bg-stone-50 px-3.5 py-1 text-[10.5px] font-semibold text-stone-500">
                                常规与 AI 确认敏感项（{mainVisible.length} 项）
                              </div>
                            )}
                            {mainVisible.map(renderRow)}
                          </div>
                        )}

                        {/* ZONE 3: Collapsible High-Confidence False-Positive Recovery Drawer */}
                        {rejectedVisible.length > 0 && (
                          <div className="border-t border-stone-200 bg-stone-50/70">
                            <button
                              type="button"
                              onClick={() => setRejectedDrawerOpen((v) => !v)}
                              className="flex w-full items-center justify-between px-3.5 py-2 text-left text-[11px] font-semibold text-stone-600 hover:bg-stone-100"
                            >
                              <span>
                                AI 高置信误报 · 已自动折叠取消（{rejectedVisible.length} 项 · 点此展开可随时勾回）
                              </span>
                              <ChevronDown
                                className={`h-3.5 w-3.5 transition-transform ${
                                  rejectedDrawerOpen ? "rotate-180" : ""
                                }`}
                              />
                            </button>
                            {rejectedDrawerOpen && (
                              <div className="bg-white/80">
                                {rejectedVisible.map(renderRow)}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })()
                )}
              </div>

              {/* Sticky Primary Execute Button */}
              <div className="border-t border-stone-200 bg-stone-50/90 p-3">
                <button
                  type="button"
                  disabled={(selectedCount === 0 && manualBoxes.length === 0) || applying}
                  onClick={handleApplyMask}
                  className="flex w-full items-center justify-center gap-2 rounded-lg bg-stone-900 py-2.5 text-xs font-semibold text-white shadow-xs transition-colors hover:bg-stone-800 disabled:bg-stone-300"
                >
                  {applying ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <ShieldCheck className="h-4 w-4" />
                  )}
                  {applying
                    ? "正在执行脱敏与穿透自检…"
                    : isBatchMode
                      ? `一键批量脱敏 ${scanResult.scanned_files.length} 个文件并自检（${selectedCount} 项${manualBoxes.length > 0 ? ` + ${manualBoxes.length} 处红框` : ""}）`
                      : `一键执行脱敏并自检（${selectedCount} 项${manualBoxes.length > 0 ? ` + ${manualBoxes.length} 处红框` : ""}）`}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ==================== STEP 3: CLEAN COMPLETION & AUDIT REPORT ==================== */}
      {step === 3 && (applyResult || batchResult) && (
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto">
          {/* Summary Banner Card */}
          <div className="rounded-xl border border-emerald-200 bg-white p-5 shadow-xs">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  {(applyResult?.self_check.passed ?? batchResult?.all_self_checks_passed) ? (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-3 py-1 text-xs font-bold text-emerald-800 ring-1 ring-emerald-200">
                      <CheckCircle2 className="h-4 w-4" />
                      ZIP 穿透式安全自检全部通过 · 零残留 · 元数据已清空
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-rose-50 px-3 py-1 text-xs font-bold text-rose-800 ring-1 ring-rose-200">
                      <ShieldAlert className="h-4 w-4" />
                      自检发现残留或告警项，请核查下方明细
                    </span>
                  )}
                </div>
                <p className="font-mono text-xs text-stone-600">
                  {batchResult
                    ? `输出目录：${batchResult.output_dir}（成功 ${batchResult.succeeded_files}/${batchResult.total_files}）`
                    : applyResult?.output_path
                      ? `产物路径：${applyResult.output_path}`
                      : "文本脱敏已完成，可直接复制发给外部 AI"}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs">
                {isTauriRuntime() && (batchResult?.output_dir || applyResult?.output_path) && (
                  <button
                    type="button"
                    onClick={() =>
                      void openInExplorer(
                        batchResult?.output_dir ?? applyResult?.output_path ?? ""
                      )
                    }
                    className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-4 py-2 font-semibold text-white hover:bg-teal-800"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                    一键打开输出文件夹
                  </button>
                )}
                {applyResult?.masked_text && (
                  <button
                    type="button"
                    onClick={copyMaskedText}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-teal-700 px-4 py-2 font-semibold text-white hover:bg-teal-800"
                  >
                    {copied ? <Check className="h-3.5 w-3.5" /> : <ClipboardCopy className="h-3.5 w-3.5" />}
                    {copied ? "已复制脱敏文本" : "复制脱敏结果给外部 AI"}
                  </button>
                )}
                {onOpenRestore && maskMode === "REVERSIBLE" && (
                  <button
                    type="button"
                    onClick={onOpenRestore}
                    className="inline-flex items-center gap-1 rounded-lg border border-teal-300 bg-teal-50 px-3 py-2 font-semibold text-teal-900 hover:bg-teal-100"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    去还原 AI 回复 →
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setStep(2)}
                  className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-3 py-2 font-medium text-stone-700 hover:bg-stone-50"
                >
                  <ArrowLeft className="h-3.5 w-3.5" />
                  返回复核微调
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setStep(1);
                    setQueuedPaths([]);
                    setScanResult(null);
                    setApplyResult(null);
                    setBatchResult(null);
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-3 py-2 font-medium text-stone-700 hover:bg-stone-50"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  开始新一批
                </button>
              </div>
            </div>

            {applyResult?.masked_text && (
              <pre className="mt-4 max-h-[52vh] overflow-y-auto whitespace-pre-wrap rounded-xl border border-stone-200 bg-stone-50 p-4 text-[13px] leading-6 text-stone-800">
                {applyResult.masked_text}
              </pre>
            )}

            {/* Residual Hits detail if any */}
            {applyResult && applyResult.self_check.residual_hits.length > 0 && (
              <div className="mt-3 space-y-1 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900">
                <div className="font-semibold">自检残留定位明细：</div>
                {applyResult.self_check.residual_hits.map((h, i) => (
                  <div key={i} className="font-mono text-[11px]">
                    [{h.location}] 词：“{h.term}” — {h.snippet}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Batch Outcomes Table */}
          {batchResult && (
            <div className="flex-1 overflow-hidden rounded-xl border border-stone-200 bg-white">
              <div className="flex items-center justify-between border-b border-stone-200 bg-stone-50 px-4 py-2.5 text-xs">
                <span className="font-semibold text-stone-800">
                  逐文件脱敏与穿透自检明细（共 {batchResult.total_files} 个）
                </span>
                {batchResult.audit_report_path && (
                  <span className="font-mono text-[11px] text-teal-800">
                    合规体检单：{fileNameOnly(batchResult.audit_report_path)}
                  </span>
                )}
              </div>
              <div className="max-h-[48vh] overflow-y-auto">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-stone-50 text-[11px] text-stone-500">
                    <tr className="border-b border-stone-200">
                      <th className="py-2 pl-4 font-medium">源文件</th>
                      <th className="py-2 font-medium">脱敏产物</th>
                      <th className="py-2 font-medium">穿透自检</th>
                      <th className="py-2 pr-4 font-medium">附加副本 / 备注</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-100">
                    {batchResult.outcomes.map((o) => (
                      <tr key={o.input_path} className="hover:bg-stone-50">
                        <td className="py-2 pl-4 font-medium text-stone-700">
                          {fileNameOnly(o.input_path)}
                        </td>
                        <td className="py-2 font-mono text-[11px] text-stone-600">
                          {fileNameOnly(o.output_path)}
                        </td>
                        <td className="py-2">
                          {o.error ? (
                            <span className="text-rose-700">失败：{o.error}</span>
                          ) : o.self_check.passed ? (
                            <span className="font-semibold text-emerald-700">✓ 零残留</span>
                          ) : (
                            <span className="font-semibold text-rose-700">
                              残留 {o.self_check.residual_hits.length} 处
                            </span>
                          )}
                        </td>
                        <td className="py-2 pr-4 text-[11px] text-stone-500">
                          {o.companion_md_path ? `AI副本: ${fileNameOnly(o.companion_md_path)}` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Local Small Model Onboarding Modal (pops when user clicks AI Judge without Ollama/GGUF) */}
      <LocalModelManagerModal
        open={modelModalOpen}
        selectedJudgeTarget={selectedJudgeTarget}
        onSelectJudgeTarget={onSelectJudgeTarget}
        onClose={() => setModelModalOpen(false)}
        onStartOllama={onStartOllama}
        onReadyAndRunJudge={() => {
          void onRefreshOllama?.();
          void refreshLocalRuntimes();
          void handleRunAiJudge();
        }}
      />
    </div>
  );
};
