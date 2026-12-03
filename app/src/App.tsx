import React, { useCallback, useEffect, useState } from "react";
import {
  BookLock,
  FolderPlus,
  Loader2,
  Power,
  RotateCcw,
  Settings,
  Shield,
  ShieldCheck,
  WifiOff,
} from "lucide-react";
import {
  api,
  isTauriRuntime,
  quitDesktopApp,
  readSystemClipboard,
  setQuitOnClose,
  takeInitialOpenFiles,
  writeSystemClipboard,
} from "./api/client";
import { MaskWorkbench, type WorkbenchProgress } from "./components/MaskWorkbench";
import { QuickMaskModal } from "./components/QuickMaskModal";
import { RestoreStudio } from "./components/RestoreStudio";
import { SettingsPanel } from "./components/SettingsPanel";
import { VaultGlossary } from "./components/VaultGlossary";
import type {
  EngineHealth,
  LLMAuditConfig,
  OllamaDetectionResult,
  ProjectSummary,
} from "./types/maskdesk";

type TabKey = "mask" | "restore" | "vault" | "settings";

export const App: React.FC = () => {
  const [tab, setTab] = useState<TabKey>("mask");
  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState<string | null>(null);

  const [health, setHealth] = useState<EngineHealth | null>(null);
  const [ollama, setOllama] = useState<OllamaDetectionResult | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMAuditConfig | null>(() => {
    try {
      const saved = localStorage.getItem("maskdesk_llm_config");
      return saved ? (JSON.parse(saved) as LLMAuditConfig) : null;
    } catch {
      return null;
    }
  });

  const handleSaveLlmConfig = useCallback((cfg: LLMAuditConfig | null) => {
    setLlmConfig(cfg);
    try {
      if (cfg) localStorage.setItem("maskdesk_llm_config", JSON.stringify(cfg));
      else localStorage.removeItem("maskdesk_llm_config");
    } catch {
      // ignore storage errors
    }
  }, []);

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [activeProjectId, setActiveProjectId] = useState<string>("");
  const [creatingProject, setCreatingProject] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [workbenchProgress, setWorkbenchProgress] = useState<WorkbenchProgress | null>(null);
  const [quickMaskOpen, setQuickMaskOpen] = useState(false);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [incomingPaths, setIncomingPaths] = useState<string[]>([]);
  const [dragHovering, setDragHovering] = useState(false);
  const [quitOnClose, setQuitOnCloseState] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem("maskdesk_quit_on_close");
      return saved === null ? true : saved === "true";
    } catch {
      return true;
    }
  });
  // Q2=A: Legacy L3 full-document chunk scan is OFF by default to prevent slow multi-minute scans
  const [enableL3FullScan, setEnableL3FullScan] = useState<boolean>(false);
  // Single source of truth for active AI Judge model/runtime across Workbench, Modal & Settings
  const [selectedJudgeTarget, setSelectedJudgeTargetState] = useState<string>(() => {
    try {
      return localStorage.getItem("maskdesk_judge_target") || "auto";
    } catch {
      return "auto";
    }
  });
  const handleSelectJudgeTarget = useCallback((target: string) => {
    setSelectedJudgeTargetState(target);
    try {
      localStorage.setItem("maskdesk_judge_target", target);
    } catch {
      // ignore
    }
  }, []);

  const handleToggleQuitOnClose = useCallback((val: boolean) => {
    setQuitOnCloseState(val);
    try {
      localStorage.setItem("maskdesk_quit_on_close", String(val));
    } catch {
      // ignore
    }
    void setQuitOnClose(val);
  }, []);

  useEffect(() => {
    void setQuitOnClose(quitOnClose);
  }, [quitOnClose]);

  const showToast = useCallback((msg: string) => {
    setToastMsg(msg);
    window.setTimeout(() => {
      setToastMsg((cur) => (cur === msg ? null : cur));
    }, 3600);
  }, []);

  const refreshProjects = useCallback(async () => {
    const list = await api.listProjects();
    if (list.length === 0) {
      const created = await api.createProject("默认办公项目");
      setProjects([created]);
      setActiveProjectId(created.id);
    } else {
      setProjects(list);
      setActiveProjectId((curr) =>
        curr && list.some((p) => p.id === curr) ? curr : list[0].id
      );
    }
  }, []);

  const refreshOllama = useCallback(async () => {
    try {
      const det = await api.detectOllama();
      setOllama(det);
      if (det.available && det.models.length > 0) {
        setLlmConfig((prev) => {
          if (prev) return prev;
          const rec = det.models.find((m) => m.recommended) ?? det.models[0];
          return { provider: "ollama", base_url: det.base_url, model: rec.name };
        });
      }
    } catch {
      setOllama({ available: false, installed: false, base_url: "http://127.0.0.1:11434", models: [] });
    }
  }, []);

  const handleStartOllama = useCallback(async () => {
    try {
      const det = await api.startOllama();
      setOllama(det);
      if (det.available && det.models.length > 0) {
        const rec = det.models.find((m) => m.recommended) ?? det.models[0];
        handleSaveLlmConfig({ provider: "ollama", base_url: det.base_url, model: rec.name });
        showToast(`Ollama 已启动并连接成功，已就绪模型：${rec.name}`);
      } else {
        showToast("已拉起 Ollama，正在初始化，请稍后几秒点击重新探测");
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "启动 Ollama 失败");
    }
  }, [handleSaveLlmConfig, showToast]);

  const bootstrap = useCallback(async () => {
    setBooting(true);
    setBootError(null);
    // Retry briefly while Python sidecar starts up
    let lastErr: unknown = null;
    for (let attempt = 0; attempt < 15; attempt++) {
      try {
        const h = await api.health();
        setHealth(h);
        await refreshProjects();
        void refreshOllama();
        setBooting(false);
        return;
      } catch (err) {
        lastErr = err;
        await new Promise((r) => setTimeout(r, 400));
      }
    }
    setBootError(
      lastErr instanceof Error
        ? lastErr.message
        : "本地引擎启动失败，请重试"
    );
    setBooting(false);
  }, [refreshProjects, refreshOllama]);

  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  // Listen to Tauri global shortcuts (Ctrl+Shift+M / Ctrl+Shift+R), tray actions, drag-drop, & right-click CLI files
  useEffect(() => {
    if (!isTauriRuntime() || !activeProjectId) return;
    let unlistenMask: (() => void) | null = null;
    let unlistenRestore: (() => void) | null = null;
    let unlistenDrop: (() => void) | null = null;

    (async () => {
      // Check initial --open-file args from Windows Explorer right-click menu
      const cliFiles = await takeInitialOpenFiles();
      if (cliFiles.length > 0) {
        setIncomingPaths(cliFiles);
        setTab("mask");
      }

      const { listen } = await import("@tauri-apps/api/event");
      unlistenMask = await listen("maskdesk://quick-mask", () => {
        setQuickMaskOpen(true);
      });
      unlistenRestore = await listen("maskdesk://quick-restore", async () => {
        try {
          const text = await readSystemClipboard();
          if (!text.trim()) {
            showToast("剪贴板为空，无法执行快捷还原");
            return;
          }
          const res = await api.restoreText(activeProjectId, {
            text,
            reverse_amounts: false,
            reverse_dates: false,
          });
          if (res.restored_text && res.replaced_count > 0) {
            await writeSystemClipboard(res.restored_text);
            showToast(`剪贴板已一键还原 ${res.replaced_count} 处，可直接 Ctrl+V 粘贴！`);
          } else {
            showToast("剪贴板中未匹配到当前项目的脱敏代号");
          }
        } catch (err) {
          showToast(`快捷还原失败：${err instanceof Error ? err.message : String(err)}`);
        }
      });

      const { getCurrentWebview } = await import("@tauri-apps/api/webview");
      unlistenDrop = await getCurrentWebview().onDragDropEvent((event) => {
        if (event.payload.type === "over" || event.payload.type === "enter") {
          setDragHovering(true);
        } else if (event.payload.type === "leave") {
          setDragHovering(false);
        } else if (event.payload.type === "drop") {
          setDragHovering(false);
          const paths = event.payload.paths ?? [];
          if (paths.length > 0) {
            setIncomingPaths(paths);
            setTab("mask");
            showToast(`已拖入 ${paths.length} 个文件/文件夹到脱敏队列`);
          }
        }
      });
    })();

    return () => {
      unlistenMask?.();
      unlistenRestore?.();
      unlistenDrop?.();
    };
  }, [activeProjectId, showToast]);

  const handleCreateProject = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newProjectName.trim()) return;
    const p = await api.createProject(newProjectName.trim());
    setNewProjectName("");
    setCreatingProject(false);
    await refreshProjects();
    setActiveProjectId(p.id);
  };

  const activeProject = projects.find((p) => p.id === activeProjectId);

  if (booting) {
    return (
      <div className="flex h-screen flex-col items-center justify-center gap-3 bg-[#F6F5F1] text-stone-700">
        <Loader2 className="h-7 w-7 animate-spin text-teal-700" />
        <p className="text-sm font-medium">正在唤醒本地离线脱敏引擎…</p>
      </div>
    );
  }

  if (bootError) {
    return (
      <div className="flex h-screen flex-col items-center justify-center gap-4 bg-[#F6F5F1] p-6 text-center">
        <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-rose-100 text-rose-700">
          <WifiOff className="h-6 w-6" />
        </div>
        <div className="max-w-lg space-y-1.5">
          <h2 className="text-base font-semibold text-stone-900">本地核心引擎尚未连接</h2>
          <p className="text-xs leading-5 text-stone-600">{bootError}</p>
        </div>
        <button
          type="button"
          onClick={bootstrap}
          className="rounded-lg bg-teal-700 px-4 py-2 text-xs font-semibold text-white hover:bg-teal-800"
        >
          重试连接
        </button>
      </div>
    );
  }

  return (
    <div className="flex h-screen overflow-hidden bg-[#F6F5F1] text-[#1C1E21]">
      {/* Left Sidebar: Brand + Project Workspace Switcher + Nav */}
      <aside className="flex w-60 shrink-0 flex-col border-r border-stone-200/90 bg-[#EFECE6]">
        {/* Brand */}
        <div className="flex items-center gap-2.5 border-b border-stone-200/80 px-4 py-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-800 text-white shadow-xs">
            <Shield className="h-5 w-5" />
          </div>
          <div>
            <div className="text-sm font-bold tracking-tight text-stone-900">
              MaskDesk
            </div>
            <div className="text-[11px] text-stone-500">净文离线脱敏工坊</div>
          </div>
        </div>

        {/* Navigation */}
        <nav className="space-y-1 p-2.5">
          {[
            { key: "mask" as TabKey, label: "脱敏工作台", icon: ShieldCheck },
            { key: "restore" as TabKey, label: "一键还原", icon: RotateCcw },
            { key: "vault" as TabKey, label: "映射与词库", icon: BookLock },
            { key: "settings" as TabKey, label: "引擎与隐私", icon: Settings },
          ].map((item) => {
            const Icon = item.icon;
            const active = tab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => setTab(item.key)}
                className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium transition-colors ${
                  active
                    ? "bg-white text-teal-900 shadow-xs ring-1 ring-stone-200/80"
                    : "text-stone-600 hover:bg-stone-200/50 hover:text-stone-900"
                }`}
              >
                <Icon className={`h-4 w-4 ${active ? "text-teal-700" : "text-stone-500"}`} />
                {item.label}
              </button>
            );
          })}
        </nav>

        {/* Project Workspaces */}
        <div className="mt-2 flex min-h-0 flex-1 flex-col border-t border-stone-200/80 p-3">
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="text-[11px] font-semibold tracking-wide text-stone-500 uppercase">
              项目工作区
            </span>
            <button
              type="button"
              onClick={() => setCreatingProject((v) => !v)}
              title="新建独立项目工作区"
              className="rounded p-1 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900"
            >
              <FolderPlus className="h-3.5 w-3.5" />
            </button>
          </div>

          {creatingProject && (
            <form onSubmit={handleCreateProject} className="mb-2 flex gap-1">
              <input
                type="text"
                autoFocus
                value={newProjectName}
                onChange={(e) => setNewProjectName(e.target.value)}
                placeholder="项目名称…"
                className="w-full rounded-md border border-stone-300 bg-white px-2 py-1 text-xs outline-none focus:border-teal-600"
              />
              <button
                type="submit"
                className="shrink-0 rounded-md bg-teal-700 px-2 py-1 text-[11px] font-medium text-white"
              >
                建
              </button>
            </form>
          )}

          <div className="flex-1 space-y-1 overflow-y-auto">
            {projects.map((p) => {
              const active = p.id === activeProjectId;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => setActiveProjectId(p.id)}
                  className={`flex w-full flex-col rounded-lg px-2.5 py-2 text-left transition-colors ${
                    active
                      ? "bg-teal-900 text-white shadow-xs"
                      : "text-stone-700 hover:bg-stone-200/60"
                  }`}
                >
                  <span className="truncate text-xs font-semibold">{p.name}</span>
                  <span
                    className={`mt-0.5 text-[10px] ${
                      active ? "text-teal-200" : "text-stone-500"
                    }`}
                  >
                    {p.entity_count} 实体 · {p.custom_term_count} 词库
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Offline Privacy Badge + Explicit Quit & Free RAM button */}
        <div className="space-y-2 border-t border-stone-200/80 px-3.5 py-2.5 text-[11px] text-stone-500">
          <div className="flex items-center gap-1.5 font-medium text-emerald-800">
            <span className="h-2 w-2 rounded-full bg-emerald-500" />
            纯本地离线 · 零数据上传
          </div>
          {isTauriRuntime() && (
            <button
              type="button"
              onClick={() => void quitDesktopApp()}
              title="彻底关闭 MaskDesk 并终止后台引擎进程，立即释放全部内存"
              className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-stone-300/90 bg-white/80 px-2.5 py-1.5 text-[11px] font-medium text-stone-700 transition-colors hover:border-rose-300 hover:bg-rose-50 hover:text-rose-800"
            >
              <Power className="h-3.5 w-3.5" />
              彻底退出并释放内存
            </button>
          )}
        </div>
      </aside>

      {/* Main Content Area */}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* Top Context Strip */}
        <header className="flex h-12 shrink-0 items-center justify-between border-b border-stone-200/90 bg-white/80 px-5 backdrop-blur-xs">
          <div className="flex items-center gap-2 text-xs">
            <span className="text-stone-400">当前工作区</span>
            <span className="font-semibold text-stone-900">
              {activeProject?.name ?? "默认办公项目"}
            </span>
            <span className="rounded bg-stone-100 px-1.5 py-0.5 font-mono text-[10px] text-stone-500">
              ID: {activeProjectId}
            </span>
          </div>

          <div className="flex items-center gap-3">
            {workbenchProgress?.active && tab !== "mask" && (
              <button
                type="button"
                onClick={() => setTab("mask")}
                className="inline-flex items-center gap-2 rounded-full bg-teal-50 px-3 py-1 text-[11px] font-medium text-teal-900 ring-1 ring-teal-200 transition-colors hover:bg-teal-100"
              >
                <Loader2 className="h-3 w-3 animate-spin text-teal-700" />
                <span className="max-w-[220px] truncate">{workbenchProgress.label}</span>
                <span className="font-mono font-semibold text-teal-700">
                  {workbenchProgress.percent}%
                </span>
              </button>
            )}
            <div className="text-[11px] text-stone-500">
              快捷键：Ctrl+Shift+M 脱敏剪贴板 · Ctrl+Shift+R 还原剪贴板
            </div>
          </div>
        </header>

        <div className="relative min-h-0 flex-1 overflow-hidden">
          {activeProjectId && (
            <div className={tab === "mask" ? "h-full" : "hidden"}>
              <MaskWorkbench
                key={activeProjectId}
                projectId={activeProjectId}
                health={health}
                ollama={ollama}
                llmConfig={llmConfig}
                enableL3FullScan={enableL3FullScan}
                selectedJudgeTarget={selectedJudgeTarget}
                onSelectJudgeTarget={handleSelectJudgeTarget}
                incomingPaths={incomingPaths}
                onConsumedIncomingPaths={() => setIncomingPaths([])}
                onDataChanged={() => void refreshProjects()}
                onProgressChange={setWorkbenchProgress}
                onOpenSettings={() => setTab("settings")}
                onOpenRestore={() => setTab("restore")}
                onRefreshOllama={refreshOllama}
                onStartOllama={handleStartOllama}
              />
            </div>
          )}
          {activeProjectId && (
            <div className={tab === "restore" ? "h-full" : "hidden"}>
              <RestoreStudio key={activeProjectId} projectId={activeProjectId} />
            </div>
          )}
          {tab === "vault" && activeProjectId && activeProject && (
            <VaultGlossary
              key={activeProjectId}
              projectId={activeProjectId}
              projectName={activeProject.name}
              onWiped={() => void refreshProjects()}
              onDataChanged={() => void refreshProjects()}
            />
          )}
          {tab === "settings" && (
            <SettingsPanel
              health={health}
              ollama={ollama}
              llmConfig={llmConfig}
              quitOnClose={quitOnClose}
              enableL3FullScan={enableL3FullScan}
              selectedJudgeTarget={selectedJudgeTarget}
              onSelectJudgeTarget={handleSelectJudgeTarget}
              onToggleEnableL3FullScan={setEnableL3FullScan}
              onToggleQuitOnClose={handleToggleQuitOnClose}
              onRefreshOllama={refreshOllama}
              onStartOllama={handleStartOllama}
              onSaveLlmConfig={handleSaveLlmConfig}
            />
          )}
        </div>
      </main>

      {/* Drag-and-Drop Overlay */}
      {dragHovering && (
        <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-teal-950/35 backdrop-blur-xs">
          <div className="rounded-2xl border-2 border-dashed border-teal-300 bg-white px-10 py-8 text-center shadow-2xl">
            <div className="text-base font-bold text-teal-900">松手即可加入脱敏队列</div>
            <div className="mt-1 text-xs text-stone-500">
              支持拖入多个 Word / Excel / PPT / PDF / 截图图片 或整个文件夹
            </div>
          </div>
        </div>
      )}

      {/* Quick Clipboard Mask Modal (Ctrl+Shift+M) */}
      {activeProjectId && (
        <QuickMaskModal
          open={quickMaskOpen}
          projectId={activeProjectId}
          onClose={() => setQuickMaskOpen(false)}
          onCompleted={(msg) => {
            showToast(msg);
            void refreshProjects();
          }}
        />
      )}

      {/* Floating Toast Notification */}
      {toastMsg && (
        <div className="fixed right-5 bottom-5 z-50 rounded-xl border border-teal-200 bg-teal-900 px-4 py-2.5 text-xs font-medium text-white shadow-lg">
          {toastMsg}
        </div>
      )}
    </div>
  );
};

export default App;
