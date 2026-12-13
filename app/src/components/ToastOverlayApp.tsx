import React, { useEffect, useState } from "react";
import { AlertTriangle, Info, ShieldCheck } from "lucide-react";
import { getLatestToast } from "../api/client";
import type { ToastPayload } from "../types/maskdesk";

export const ToastOverlayApp: React.FC = () => {
  const [payload, setPayload] = useState<ToastPayload | null>(null);

  useEffect(() => {
    document.documentElement.style.background = "transparent";
    document.body.style.background = "transparent";

    void getLatestToast().then((p) => {
      if (p) setPayload(p);
    });

    let unlisten: (() => void) | null = null;
    (async () => {
      const { listen } = await import("@tauri-apps/api/event");
      unlisten = await listen<ToastPayload>("maskdesk://toast-show", (ev) => {
        if (ev.payload) setPayload(ev.payload);
      });
    })();

    return () => {
      unlisten?.();
    };
  }, []);

  if (!payload) return null;

  const isWarn = payload.kind === "warn";
  const isInfo = payload.kind === "info";

  return (
    <div className="flex h-screen w-screen items-center justify-end bg-transparent p-2 select-none">
      <div
        className={`flex max-w-full items-center gap-2.5 rounded-xl border px-3.5 py-2.5 text-white shadow-2xl backdrop-blur-md ${
          isWarn
            ? "border-amber-400/50 bg-amber-950/92"
            : isInfo
              ? "border-stone-500/50 bg-stone-900/92"
              : "border-teal-400/45 bg-teal-950/94"
        }`}
      >
        {isWarn ? (
          <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" />
        ) : isInfo ? (
          <Info className="h-4 w-4 shrink-0 text-sky-300" />
        ) : (
          <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-300" />
        )}
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="max-w-[160px] truncate rounded bg-white/15 px-1.5 py-0.5 text-[10px] font-semibold text-teal-100">
              {payload.project_label}
            </span>
            <span className="text-[10px] text-white/60">MaskDesk 隐私防火墙</span>
          </div>
          <div className="mt-0.5 truncate text-xs font-medium text-white">
            {payload.message}
          </div>
        </div>
      </div>
    </div>
  );
};
