from __future__ import annotations

import argparse
import re
import secrets
import socket
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from maskdesk import __version__
from maskdesk.detectors.firewall_policy import (
    FirewallEngine,
    FirewallMaskResult,
    FirewallMode,
    FirewallRestoreResult,
    FirewallScanResult,
)
from maskdesk.detectors.l2_onnx_ner import OnnxNerDetector
from maskdesk.detectors.l3_judge import CalibratedJudge
from maskdesk.detectors.l3_llm_audit import (
    LLMAuditConfig,
    LLMAuditor,
    OllamaDetectionResult,
    detect_local_ollama,
    start_local_ollama,
)
from maskdesk.detectors.llama_runtime import (
    LocalModelCatalogItem,
    LocalRuntimesOverview,
    ManagedLlamaManager,
)
from maskdesk.documents.ocr_doc import is_ocr_available, release_ocr_memory
from maskdesk.documents.pdf_doc import clear_pdf_ocr_cache
from maskdesk.documents.xlsx_doc import parse_glossary_spreadsheet
from maskdesk.models import (
    BatchMaskResult,
    BatchRestoreResult,
    CustomTerm,
    EntityCategory,
    EntityMapping,
    ImageMaskStyle,
    JudgeReport,
    ManualRedactionBox,
    MaskApplyResult,
    MaskMode,
    NumericOptions,
    ProjectSummary,
    RestoreResult,
    ScanFinding,
    ScanResult,
    ScenarioPreset,
)
from maskdesk.pipeline import MaskDeskPipeline
from maskdesk.proxy import GatewayConfig, LocalPrivacyGatewayManager
from maskdesk.security.crypto import InvalidPasswordError
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EphemeralSessionStore
from maskdesk.storage.workspace import WorkspaceStore


class CreateProjectRequest(BaseModel):
    name: str


class AddCustomTermRequest(BaseModel):
    text: str
    category: EntityCategory = EntityCategory.CUSTOM
    aliases: List[str] = Field(default_factory=list)


class WhitelistTermRequest(BaseModel):
    text: str


class BatchWhitelistRequest(BaseModel):
    texts: List[str]


class MergeEntitiesRequest(BaseModel):
    primary_id: str
    secondary_id: str


class ExportGlossaryRequest(BaseModel):
    password: str


class ImportGlossaryRequest(BaseModel):
    bundle_json: str
    password: str


class ImportSpreadsheetRequest(BaseModel):
    file_path: str
    target: str = "custom_terms"  # "custom_terms" or "whitelist"


class ScanTextRequest(BaseModel):
    text: str
    source_name: str = "clipboard.txt"
    enable_l2: bool = True
    enable_l3: bool = False
    preset: Optional[ScenarioPreset] = None
    llm_config: Optional[LLMAuditConfig] = None


class ScanFileRequest(BaseModel):
    file_path: str
    enable_l2: bool = True
    enable_l3: bool = False
    enable_ocr: bool = True
    preset: Optional[ScenarioPreset] = None
    llm_config: Optional[LLMAuditConfig] = None


class ScanBatchRequest(BaseModel):
    file_paths: List[str]
    enable_l2: bool = True
    enable_l3: bool = False
    enable_ocr: bool = True
    preset: Optional[ScenarioPreset] = None
    llm_config: Optional[LLMAuditConfig] = None


class ApplyTextRequest(BaseModel):
    text: str
    findings: List[ScanFinding]
    mode: MaskMode = MaskMode.REVERSIBLE
    distinct_alias_tokens: bool = False
    numeric_options: Optional[NumericOptions] = None


class ApplyFileRequest(BaseModel):
    input_path: str
    output_path: str
    findings: List[ScanFinding]
    mode: MaskMode = MaskMode.REVERSIBLE
    distinct_alias_tokens: bool = False
    numeric_options: Optional[NumericOptions] = None
    pdf_output_format: str = "pdf"
    export_companion_md: bool = False
    generate_audit_report: bool = False
    used_l3_llm: bool = False
    llm_model: Optional[str] = None
    image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX
    enable_ocr: bool = True
    manual_boxes: List[ManualRedactionBox] = Field(default_factory=list)


class ApplyBatchRequest(BaseModel):
    input_paths: List[str]
    output_dir: str
    findings: List[ScanFinding]
    mode: MaskMode = MaskMode.REVERSIBLE
    distinct_alias_tokens: bool = False
    numeric_options: Optional[NumericOptions] = None
    pdf_output_format: str = "pdf"
    export_companion_md: bool = False
    generate_audit_report: bool = True
    used_l3_llm: bool = False
    llm_model: Optional[str] = None
    image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX
    enable_ocr: bool = True
    manual_boxes: List[ManualRedactionBox] = Field(default_factory=list)


class RestoreTextRequest(BaseModel):
    text: str
    reverse_amounts: bool = False
    reverse_dates: bool = False


class RestoreFileRequest(BaseModel):
    input_path: str
    output_path: str
    reverse_amounts: bool = False
    reverse_dates: bool = False
    excel_amount_columns: Optional[Dict[str, List[str]]] = None


class RestoreBatchRequest(BaseModel):
    input_paths: List[str]
    output_dir: str
    reverse_amounts: bool = False
    reverse_dates: bool = False


class JudgeFindingsRequest(BaseModel):
    findings: List[ScanFinding]
    llm_config: Optional[LLMAuditConfig] = None
    managed_model_id: Optional[str] = None
    keep_threshold: float = 0.80
    uncheck_threshold: float = 0.50
    reject_threshold: float = 0.75
    fix_threshold: float = 0.55


class DownloadModelRequest(BaseModel):
    model_id: str


class ImportGgufRequest(BaseModel):
    file_path: str


class FirewallScanRequest(BaseModel):
    project_id: str = EPHEMERAL_PROJECT_ID
    text: str
    firewall_mode: FirewallMode = FirewallMode.SMART
    preserve_macro_location: bool = True


class FirewallMaskRequest(BaseModel):
    project_id: str = EPHEMERAL_PROJECT_ID
    text: str
    findings: List[ScanFinding]
    mode: MaskMode = MaskMode.REVERSIBLE
    scale_tsv_amounts: bool = False


class FirewallSilentMaskRequest(BaseModel):
    project_id: str = EPHEMERAL_PROJECT_ID
    text: str
    firewall_mode: FirewallMode = FirewallMode.SMART
    preserve_macro_location: bool = True
    mode: MaskMode = MaskMode.REVERSIBLE
    scale_tsv_amounts: bool = False


class FirewallRestoreRequest(BaseModel):
    project_id: str = EPHEMERAL_PROJECT_ID
    text: str


class GlobalWhitelistRequest(BaseModel):
    text: str


class GatewayTestUpstreamRequest(BaseModel):
    upstream_id: Optional[str] = None
    custom_url: Optional[str] = None


def create_app(
    db_path: Path,
    model_dir: Optional[Path] = None,
    master_password: Optional[str] = None,
    session_token: Optional[str] = None,
) -> FastAPI:
    store = WorkspaceStore(db_path=db_path, master_password=master_password)
    ephemeral = EphemeralSessionStore()
    l2 = OnnxNerDetector(model_dir=model_dir)
    firewall = FirewallEngine(store=store, ephemeral=ephemeral, l2_detector=l2)
    gateway_mgr = LocalPrivacyGatewayManager(store=store, firewall=firewall)
    if gateway_mgr.get_config().enabled:
        try:
            gateway_mgr.start()
        except Exception:
            pass
    llama_mgr = ManagedLlamaManager(app_data_dir=db_path.resolve().parent)
    last_heavy_activity = [time.monotonic()]

    cors_origin_re = r"^https?://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?$|^tauri://localhost$"
    app = FastAPI(title="MaskDesk Local Engine", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=cors_origin_re,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Pages"],
    )

    import re as _re

    _compiled_cors_re = _re.compile(cors_origin_re)

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        resp_headers: Dict[str, str] = {}
        origin = request.headers.get("origin")
        if origin and _compiled_cors_re.match(origin):
            resp_headers["Access-Control-Allow-Origin"] = origin
            resp_headers["Access-Control-Allow-Credentials"] = "true"
        return JSONResponse(
            status_code=500,
            headers=resp_headers,
            content={"detail": f"引擎处理异常（{type(exc).__name__}）：{exc}"},
        )

    def _verify_token(x_maskdesk_token: Optional[str] = Header(default=None)) -> None:
        if session_token and x_maskdesk_token != session_token:
            raise HTTPException(status_code=401, detail="Invalid session token")

    def _make_pipeline(llm_config: Optional[LLMAuditConfig] = None) -> MaskDeskPipeline:
        last_heavy_activity[0] = time.monotonic()
        auditor = LLMAuditor(llm_config) if llm_config else None
        return MaskDeskPipeline(store=store, l2_detector=l2, l3_auditor=auditor)

    jobs: Dict[str, Dict[str, Any]] = {}
    jobs_lock = threading.Lock()

    def pid_rss_mb() -> float:
        try:
            import ctypes
            import ctypes.wintypes

            class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.wintypes.DWORD),
                    ("PageFaultCount", ctypes.wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
            psapi = ctypes.windll.psapi
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
                ctypes.wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.wintypes.BOOL

            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
            ok = psapi.GetProcessMemoryInfo(
                k32.GetCurrentProcess(),
                ctypes.byref(counters),
                counters.cb,
            )
            return round(counters.WorkingSetSize / 1024 / 1024, 1) if ok else -1.0
        except Exception:
            return -1.0

    def trim_working_set() -> None:
        """Ask Windows to release idle physical pages back to the OS after heavy batch tasks."""
        import gc

        gc.collect()
        try:
            import ctypes
            import ctypes.wintypes

            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
            psapi = ctypes.windll.psapi
            psapi.EmptyWorkingSet.argtypes = [ctypes.wintypes.HANDLE]
            psapi.EmptyWorkingSet.restype = ctypes.wintypes.BOOL
            psapi.EmptyWorkingSet(k32.GetCurrentProcess())
        except Exception:
            pass

    @app.post("/api/maintenance/trim", dependencies=[Depends(_verify_token)])
    def maintenance_trim() -> dict:
        if l2 is not None:
            l2.release_memory()
        release_ocr_memory()
        clear_pdf_ocr_cache()
        llama_mgr.stop_server()
        trim_working_set()
        return {"trimmed": True, "rss_mb": pid_rss_mb()}

    @app.get("/api/maintenance/stats", dependencies=[Depends(_verify_token)])
    def maintenance_stats() -> dict:
        with jobs_lock:
            active_jobs = sum(1 for j in jobs.values() if j.get("status") == "running")
            total_jobs = len(jobs)
        return {
            "rss_mb": pid_rss_mb(),
            "active_jobs": active_jobs,
            "cached_jobs": total_jobs,
        }

    @app.get("/api/health")
    def health() -> dict:
        ocr_ok, ocr_msg = is_ocr_available()
        return {
            "status": "ok",
            "version": __version__,
            "l2_ner_available": l2.available,
            "l2_ner_status": l2.status_message,
            "ocr_available": ocr_ok,
            "ocr_status": ocr_msg,
        }

    @app.post("/api/jobs/{job_id}/cancel", dependencies=[Depends(_verify_token)])
    def cancel_job(job_id: str) -> dict:
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                return {"cancelled": False}
            job["cancelled"] = True
            evt = job.get("_cancel_event")
            if isinstance(evt, threading.Event):
                evt.set()
            return {"cancelled": True}

    @app.get("/api/jobs/{job_id}", dependencies=[Depends(_verify_token)])
    def get_job_status(job_id: str) -> dict:
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="任务不存在")
            snapshot = {k: v for k, v in job.items() if not k.startswith("_")}
            # Auto-evict completed/cancelled job payload from memory once polled
            if snapshot.get("status") in ("done", "error", "cancelled"):
                jobs.pop(job_id, None)
                if snapshot.get("status") in ("done", "cancelled"):
                    threading.Thread(target=trim_working_set, daemon=True).start()
            return snapshot

    @app.get("/api/llm/detect-ollama", response_model=OllamaDetectionResult, dependencies=[Depends(_verify_token)])
    def detect_ollama(base_url: str = "http://127.0.0.1:11434") -> OllamaDetectionResult:
        return detect_local_ollama(base_url=base_url)

    @app.post("/api/llm/start-ollama", response_model=OllamaDetectionResult, dependencies=[Depends(_verify_token)])
    def start_ollama_ep(base_url: str = "http://127.0.0.1:11434") -> OllamaDetectionResult:
        try:
            return start_local_ollama(base_url=base_url)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/llm/runtimes", response_model=LocalRuntimesOverview, dependencies=[Depends(_verify_token)])
    def get_local_runtimes(ollama_url: str = "http://127.0.0.1:11434") -> LocalRuntimesOverview:
        return llama_mgr.get_overview(ollama_url=ollama_url)

    @app.post("/api/llm/models/download", dependencies=[Depends(_verify_token)])
    def download_local_model(req: DownloadModelRequest) -> dict:
        try:
            return llama_mgr.start_download_model(req.model_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/llm/models/download/{dl_id}", dependencies=[Depends(_verify_token)])
    def get_download_progress(dl_id: str) -> dict:
        try:
            return llama_mgr.get_download_status(dl_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/llm/models/download/{dl_id}/cancel", dependencies=[Depends(_verify_token)])
    def cancel_download_ep(dl_id: str) -> dict:
        return {"cancelled": llama_mgr.cancel_download(dl_id)}

    @app.post("/api/llm/models/import", response_model=LocalModelCatalogItem, dependencies=[Depends(_verify_token)])
    def import_local_gguf_ep(req: ImportGgufRequest) -> LocalModelCatalogItem:
        try:
            return llama_mgr.import_local_gguf(Path(req.file_path))
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/llm/models/{model_id:path}", dependencies=[Depends(_verify_token)])
    def delete_local_model_ep(model_id: str) -> dict:
        try:
            removed = llama_mgr.delete_model(model_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail="未找到对应的已下载模型文件")
        return {"deleted": True, "model_id": model_id}

    @app.post("/api/llm/managed/stop", dependencies=[Depends(_verify_token)])
    def stop_managed_llama_ep() -> dict:
        llama_mgr.stop_server()
        return {"stopped": True}

    def _resolve_judge_llm_config(req: JudgeFindingsRequest) -> LLMAuditConfig:
        # 1) Explicit user-selected built-in llama.cpp GGUF model (including Ollama disk blobs, ZERO Ollama launch!)
        if req.managed_model_id:
            return llama_mgr.ensure_server_running(req.managed_model_id)

        # 2) Explicit LLM config (Ollama or Intranet/LM Studio OpenAI-compatible)
        if req.llm_config is not None:
            cfg = req.llm_config
            if cfg.provider == "ollama":
                probe = detect_local_ollama(cfg.base_url)
                if probe.available:
                    return cfg
                # If Ollama daemon is NOT running, prefer built-in llama.cpp reading the same disk GGUF blob
                # instead of force-launching Ollama in background (Q1=A)!
                overview = llama_mgr.get_overview()
                if overview.managed_llama.binary_available:
                    matching_blob = next(
                        (
                            m
                            for m in overview.managed_llama.catalog
                            if m.installed and (m.filename == cfg.model or m.id == f"ollama_blob:{cfg.model}")
                        ),
                        None,
                    )
                    if matching_blob:
                        return llama_mgr.ensure_server_running(matching_blob.id)
                    installed_ggufs = [m for m in overview.managed_llama.catalog if m.installed]
                    if installed_ggufs:
                        installed_ggufs.sort(key=lambda m: (not m.recommended, m.size_mb))
                        return llama_mgr.ensure_server_running(installed_ggufs[0].id)
                if probe.installed:
                    probe = start_local_ollama(cfg.base_url, wait_seconds=12.0)
                    if probe.available:
                        return cfg
            else:
                return cfg

        # 3) Auto-detect strictly local runtimes (Q1=A):
        #    Running Ollama (GPU) -> Running LM Studio -> Built-in llama.cpp (disk GGUFs incl. Ollama blobs!)
        overview = llama_mgr.get_overview()
        if overview.ollama.available and overview.ollama.models:
            best = next((m for m in overview.ollama.models if m.recommended), overview.ollama.models[0])
            return LLMAuditConfig(
                provider="ollama",
                base_url=overview.ollama.base_url,
                model=best.name,
            )
        if overview.lm_studio.available and overview.lm_studio.models:
            return LLMAuditConfig(
                provider="openai_compatible",
                base_url=overview.lm_studio.base_url,
                model=overview.lm_studio.models[0],
            )
        installed_gguf = [m for m in overview.managed_llama.catalog if m.installed]
        if installed_gguf and overview.managed_llama.binary_available:
            installed_gguf.sort(key=lambda m: (not m.recommended, m.size_mb))
            return llama_mgr.ensure_server_running(installed_gguf[0].id)
        if overview.ollama.installed:
            started = start_local_ollama(overview.ollama.base_url, wait_seconds=12.0)
            if started.available and started.models:
                best = next((m for m in started.models if m.recommended), started.models[0])
                return LLMAuditConfig(
                    provider="ollama",
                    base_url=started.base_url,
                    model=best.name,
                )

        raise HTTPException(
            status_code=409,
            detail="NO_LOCAL_LLM: 本机未检测到可用 Ollama、LM Studio 或内置轻量裁决模型，请先下载 Qwen3-1.7B 小模型或导入离线 .gguf 文件。",
        )

    @app.post("/api/projects/{project_id}/judge", response_model=JudgeReport, dependencies=[Depends(_verify_token)])
    def judge_findings_ep(project_id: str, req: JudgeFindingsRequest) -> JudgeReport:
        cfg = _resolve_judge_llm_config(req)
        judge = CalibratedJudge(
            config=cfg,
            keep_threshold=req.keep_threshold,
            uncheck_threshold=req.uncheck_threshold,
            reject_threshold=req.reject_threshold,
            fix_threshold=req.fix_threshold,
        )
        return judge.evaluate_findings(req.findings)

    @app.post("/api/projects/{project_id}/judge-async", dependencies=[Depends(_verify_token)])
    def judge_findings_async_ep(project_id: str, req: JudgeFindingsRequest) -> dict:
        # Resolve runtime synchronously first so missing-LLM 409 surfaces immediately!
        cfg = _resolve_judge_llm_config(req)
        job_id = uuid.uuid4().hex[:12]
        cancel_evt = threading.Event()
        with jobs_lock:
            jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "current": 0,
                "total": len(req.findings),
                "current_file": f"正在使用本地模型 {cfg.model} 复判候选词…",
                "percent": 3,
                "result": None,
                "error": None,
                "cancelled": False,
                "_cancel_event": cancel_evt,
            }

        def _worker() -> None:
            judge = CalibratedJudge(
                config=cfg,
                keep_threshold=req.keep_threshold,
                reject_threshold=req.reject_threshold,
                fix_threshold=req.fix_threshold,
            )

            def _cb(done: int, total: int, term: str) -> None:
                pct = min(98, max(5, int((done / max(1, total)) * 96)))
                with jobs_lock:
                    if job_id in jobs:
                        jobs[job_id].update(
                            {
                                "current": done,
                                "total": total,
                                "current_file": f"AI 复判：{term}",
                                "percent": pct,
                            }
                        )

            def _is_cancelled() -> bool:
                return cancel_evt.is_set()

            try:
                report = judge.evaluate_findings(
                    req.findings,
                    progress_cb=_cb,
                    cancel_check=_is_cancelled,
                )
                with jobs_lock:
                    if cancel_evt.is_set():
                        jobs[job_id].update({"status": "cancelled", "result": None})
                    else:
                        jobs[job_id].update(
                            {"status": "done", "percent": 100, "result": report.model_dump()}
                        )
            except InterruptedError:
                with jobs_lock:
                    jobs[job_id].update({"status": "cancelled", "result": None})
            except Exception as exc:
                if cancel_evt.is_set():
                    with jobs_lock:
                        jobs[job_id].update({"status": "cancelled", "result": None})
                    return
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()
                with jobs_lock:
                    jobs[job_id].update(
                        {"status": "error", "error": f"{type(exc).__name__}：{exc}"}
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id, "model": cfg.model, "provider": cfg.provider}

    @app.get("/api/projects", response_model=List[ProjectSummary], dependencies=[Depends(_verify_token)])
    def list_projects() -> List[ProjectSummary]:
        return store.list_projects()

    @app.post("/api/projects", response_model=ProjectSummary, dependencies=[Depends(_verify_token)])
    def create_project(req: CreateProjectRequest) -> ProjectSummary:
        return store.create_project(req.name)

    @app.delete("/api/projects/{project_id}", dependencies=[Depends(_verify_token)])
    def wipe_project(project_id: str) -> dict:
        store.wipe_project(project_id)
        return {"wiped": True, "project_id": project_id}

    @app.get("/api/projects/{project_id}/entities", response_model=List[EntityMapping], dependencies=[Depends(_verify_token)])
    def list_entities(project_id: str) -> List[EntityMapping]:
        return store.list_entities(project_id)

    @app.delete("/api/projects/{project_id}/entities/{entity_id}", dependencies=[Depends(_verify_token)])
    def delete_entity_ep(project_id: str, entity_id: str) -> dict:
        removed = store.delete_entity(project_id, entity_id)
        if not removed:
            raise HTTPException(status_code=404, detail="实体记录不存在")
        return {"deleted": True, "entity_id": entity_id}

    @app.get("/api/preview/page-meta", dependencies=[Depends(_verify_token)])
    def preview_page_meta(file_path: str) -> dict:
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        ext = p.suffix.lower()
        if ext == ".pdf":
            import pymupdf

            doc = pymupdf.open(str(p))
            try:
                pages = len(doc)
            finally:
                doc.close()
            return {"pages": pages, "is_visual": True, "kind": "pdf"}
        if ext in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
            return {"pages": 1, "is_visual": True, "kind": "image"}
        return {"pages": 0, "is_visual": False, "kind": ext.lstrip(".")}

    @app.get("/api/preview/page-image", dependencies=[Depends(_verify_token)])
    def preview_page_image(file_path: str, page: int = 1) -> Response:
        import io as _io
        from PIL import Image as _Image

        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        ext = p.suffix.lower()
        buf = _io.BytesIO()
        total_pages = 1
        if ext == ".pdf":
            import pymupdf

            doc = pymupdf.open(str(p))
            try:
                total_pages = len(doc)
                idx = max(0, min(total_pages - 1, page - 1))
                pix = doc[idx].get_pixmap(dpi=120, alpha=False)
                img = _Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                pix = None
            finally:
                doc.close()
            img.save(buf, format="JPEG", quality=85)
            img.close()
        elif ext in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
            img = _Image.open(p).convert("RGB")
            max_side = 1400
            if max(img.size) > max_side:
                scale = max_side / float(max(img.size))
                img = img.resize(
                    (max(1, int(img.width * scale)), max(1, int(img.height * scale))),
                    _Image.Resampling.BILINEAR,
                )
            img.save(buf, format="JPEG", quality=88)
            img.close()
        else:
            raise HTTPException(status_code=400, detail="仅图片和 PDF 支持原图可视化预览")

        return Response(
            content=buf.getvalue(),
            media_type="image/jpeg",
            headers={
                "X-Total-Pages": str(total_pages),
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/projects/{project_id}/entities/merge", response_model=EntityMapping, dependencies=[Depends(_verify_token)])
    def merge_entities(project_id: str, req: MergeEntitiesRequest) -> EntityMapping:
        try:
            return store.merge_entities(project_id, req.primary_id, req.secondary_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/glossary", dependencies=[Depends(_verify_token)])
    def get_glossary(project_id: str) -> dict:
        try:
            return {
                "custom_terms": [t.model_dump() for t in store.list_custom_terms(project_id)],
                "whitelist": store.list_whitelist(project_id),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/custom-terms", response_model=CustomTerm, dependencies=[Depends(_verify_token)])
    def add_custom_term(project_id: str, req: AddCustomTermRequest) -> CustomTerm:
        return store.add_custom_term(project_id, req.text, req.category, req.aliases)

    @app.delete("/api/projects/{project_id}/custom-terms", dependencies=[Depends(_verify_token)])
    def delete_custom_term(project_id: str, text: str) -> dict:
        store.remove_custom_term(project_id, text)
        return {"removed": text}

    @app.post("/api/projects/{project_id}/whitelist", dependencies=[Depends(_verify_token)])
    def add_whitelist(project_id: str, req: WhitelistTermRequest) -> dict:
        store.add_whitelist(project_id, req.text)
        return {"added": req.text}

    @app.post("/api/projects/{project_id}/whitelist/batch", dependencies=[Depends(_verify_token)])
    def add_whitelist_batch(project_id: str, req: BatchWhitelistRequest) -> dict:
        count = 0
        for t in req.texts:
            if t.strip():
                store.add_whitelist(project_id, t.strip())
                count += 1
        return {"added_count": count}

    @app.delete("/api/projects/{project_id}/whitelist", dependencies=[Depends(_verify_token)])
    def delete_whitelist(project_id: str, text: str) -> dict:
        store.remove_whitelist(project_id, text)
        return {"removed": text}

    @app.post("/api/projects/{project_id}/glossary/export", dependencies=[Depends(_verify_token)])
    def export_glossary(project_id: str, req: ExportGlossaryRequest) -> dict:
        return {"bundle_json": store.export_encrypted_glossary(project_id, req.password)}

    @app.post("/api/projects/{project_id}/glossary/import", dependencies=[Depends(_verify_token)])
    def import_glossary(project_id: str, req: ImportGlossaryRequest) -> dict:
        try:
            return store.import_encrypted_glossary(project_id, req.bundle_json, req.password)
        except (InvalidPasswordError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/glossary/import-spreadsheet", dependencies=[Depends(_verify_token)])
    def import_glossary_spreadsheet(project_id: str, req: ImportSpreadsheetRequest) -> dict:
        path = Path(req.file_path)
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"文件不存在：{path}")
        try:
            rows = parse_glossary_spreadsheet(path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        imported = 0
        if req.target == "whitelist":
            for term, _, _ in rows:
                store.add_whitelist(project_id, term)
                imported += 1
            return {"target": "whitelist", "imported_count": imported}

        for term, cat, aliases in rows:
            store.add_custom_term(project_id, term, cat, aliases)
            imported += 1
        return {"target": "custom_terms", "imported_count": imported}

    @app.post("/api/projects/{project_id}/scan/text", response_model=ScanResult, dependencies=[Depends(_verify_token)])
    def scan_text(project_id: str, req: ScanTextRequest) -> ScanResult:
        pipe = _make_pipeline(req.llm_config if req.enable_l3 else None)
        return pipe.scan_text(
            project_id,
            req.text,
            source_name=req.source_name,
            enable_l2=req.enable_l2,
            enable_l3=req.enable_l3,
            preset=req.preset,
        )

    @app.post("/api/projects/{project_id}/scan/file", response_model=ScanResult, dependencies=[Depends(_verify_token)])
    def scan_file(project_id: str, req: ScanFileRequest) -> ScanResult:
        path = Path(req.file_path)
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"File not found: {path}")
        pipe = _make_pipeline(req.llm_config if req.enable_l3 else None)
        return pipe.scan_file(
            project_id,
            path,
            enable_l2=req.enable_l2,
            enable_l3=req.enable_l3,
            preset=req.preset,
            enable_ocr=req.enable_ocr,
        )

    @app.post("/api/projects/{project_id}/scan/batch", response_model=ScanResult, dependencies=[Depends(_verify_token)])
    def scan_batch(project_id: str, req: ScanBatchRequest) -> ScanResult:
        pipe = _make_pipeline(req.llm_config if req.enable_l3 else None)
        try:
            return pipe.scan_files_batch(
                project_id,
                [Path(p) for p in req.file_paths],
                enable_l2=req.enable_l2,
                enable_l3=req.enable_l3,
                preset=req.preset,
                enable_ocr=req.enable_ocr,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/scan/batch-async", dependencies=[Depends(_verify_token)])
    def scan_batch_async(project_id: str, req: ScanBatchRequest) -> dict:
        job_id = uuid.uuid4().hex[:12]
        cancel_evt = threading.Event()
        with jobs_lock:
            jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "current": 0,
                "total": len(req.file_paths),
                "current_file": "正在展开文件列表…",
                "percent": 2,
                "result": None,
                "error": None,
                "cancelled": False,
                "_cancel_event": cancel_evt,
            }

        def _worker() -> None:
            pipe = _make_pipeline(req.llm_config if req.enable_l3 else None)

            def _cb(done: int, total: int, fname: str) -> None:
                pct = min(96, max(5, int((done / max(1, total)) * 95)))
                with jobs_lock:
                    if job_id in jobs:
                        jobs[job_id].update(
                            {"current": done, "total": total, "current_file": fname, "percent": pct}
                        )

            def _is_cancelled() -> bool:
                return cancel_evt.is_set()

            try:
                res = pipe.scan_files_batch(
                    project_id,
                    [Path(p) for p in req.file_paths],
                    enable_l2=req.enable_l2,
                    enable_l3=req.enable_l3,
                    preset=req.preset,
                    enable_ocr=req.enable_ocr,
                    progress_cb=_cb,
                    cancel_check=_is_cancelled,
                )
                with jobs_lock:
                    if cancel_evt.is_set():
                        jobs[job_id].update({"status": "cancelled", "result": None})
                    else:
                        jobs[job_id].update(
                            {"status": "done", "percent": 100, "result": res.model_dump()}
                        )
            except InterruptedError:
                with jobs_lock:
                    jobs[job_id].update({"status": "cancelled", "result": None})
            except Exception as exc:
                if cancel_evt.is_set():
                    with jobs_lock:
                        jobs[job_id].update({"status": "cancelled", "result": None})
                    return
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()
                with jobs_lock:
                    jobs[job_id].update(
                        {"status": "error", "error": f"{type(exc).__name__}：{exc}"}
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    @app.post("/api/projects/{project_id}/mask/text", response_model=MaskApplyResult, dependencies=[Depends(_verify_token)])
    def mask_text(project_id: str, req: ApplyTextRequest) -> MaskApplyResult:
        pipe = _make_pipeline()
        return pipe.apply_text(
            project_id,
            req.text,
            req.findings,
            mode=req.mode,
            distinct_alias_tokens=req.distinct_alias_tokens,
            numeric_options=req.numeric_options,
        )

    @app.post("/api/projects/{project_id}/mask/file", response_model=MaskApplyResult, dependencies=[Depends(_verify_token)])
    def mask_file(project_id: str, req: ApplyFileRequest) -> MaskApplyResult:
        pipe = _make_pipeline()
        try:
            return pipe.apply_file(
                project_id,
                Path(req.input_path),
                Path(req.output_path),
                req.findings,
                mode=req.mode,
                distinct_alias_tokens=req.distinct_alias_tokens,
                numeric_options=req.numeric_options,
                pdf_output_format=req.pdf_output_format,
                export_companion_md=req.export_companion_md,
                generate_audit_report=req.generate_audit_report,
                used_l3_llm=req.used_l3_llm,
                llm_model=req.llm_model,
                image_mask_style=req.image_mask_style,
                enable_ocr=req.enable_ocr,
                manual_boxes=req.manual_boxes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/mask/batch", response_model=BatchMaskResult, dependencies=[Depends(_verify_token)])
    def mask_batch(project_id: str, req: ApplyBatchRequest) -> BatchMaskResult:
        pipe = _make_pipeline()
        try:
            return pipe.apply_files_batch(
                project_id,
                [Path(p) for p in req.input_paths],
                Path(req.output_dir),
                req.findings,
                mode=req.mode,
                distinct_alias_tokens=req.distinct_alias_tokens,
                numeric_options=req.numeric_options,
                pdf_output_format=req.pdf_output_format,
                export_companion_md=req.export_companion_md,
                generate_audit_report=req.generate_audit_report,
                used_l3_llm=req.used_l3_llm,
                llm_model=req.llm_model,
                image_mask_style=req.image_mask_style,
                enable_ocr=req.enable_ocr,
                manual_boxes=req.manual_boxes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/restore/text", response_model=RestoreResult, dependencies=[Depends(_verify_token)])
    def restore_text_ep(project_id: str, req: RestoreTextRequest) -> RestoreResult:
        pipe = _make_pipeline()
        return pipe.restore_text(
            project_id,
            req.text,
            reverse_amounts=req.reverse_amounts,
            reverse_dates=req.reverse_dates,
        )

    @app.post("/api/projects/{project_id}/restore/file", response_model=RestoreResult, dependencies=[Depends(_verify_token)])
    def restore_file_ep(project_id: str, req: RestoreFileRequest) -> RestoreResult:
        pipe = _make_pipeline()
        try:
            return pipe.restore_file(
                project_id,
                Path(req.input_path),
                Path(req.output_path),
                reverse_amounts=req.reverse_amounts,
                reverse_dates=req.reverse_dates,
                excel_amount_columns=req.excel_amount_columns,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{project_id}/restore/batch", response_model=BatchRestoreResult, dependencies=[Depends(_verify_token)])
    def restore_batch_ep(project_id: str, req: RestoreBatchRequest) -> BatchRestoreResult:
        pipe = _make_pipeline()
        try:
            return pipe.restore_files_batch(
                project_id,
                [Path(p) for p in req.input_paths],
                Path(req.output_dir),
                reverse_amounts=req.reverse_amounts,
                reverse_dates=req.reverse_dates,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---- v0.7.0 High-Frequency Privacy Firewall & Global Whitelist APIs ----

    @app.post("/api/firewall/scan", response_model=FirewallScanResult, dependencies=[Depends(_verify_token)])
    def firewall_scan_ep(req: FirewallScanRequest) -> FirewallScanResult:
        try:
            return firewall.scan(
                project_id=req.project_id,
                text=req.text,
                firewall_mode=req.firewall_mode,
                preserve_macro_location=req.preserve_macro_location,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/firewall/mask", response_model=FirewallMaskResult, dependencies=[Depends(_verify_token)])
    def firewall_mask_ep(req: FirewallMaskRequest) -> FirewallMaskResult:
        try:
            return firewall.mask(
                project_id=req.project_id,
                text=req.text,
                findings=req.findings,
                mode=req.mode,
                scale_tsv_amounts=req.scale_tsv_amounts,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/firewall/silent-mask", response_model=FirewallMaskResult, dependencies=[Depends(_verify_token)])
    def firewall_silent_mask_ep(req: FirewallSilentMaskRequest) -> FirewallMaskResult:
        try:
            return firewall.silent_mask(
                project_id=req.project_id,
                text=req.text,
                firewall_mode=req.firewall_mode,
                preserve_macro_location=req.preserve_macro_location,
                mode=req.mode,
                scale_tsv_amounts=req.scale_tsv_amounts,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/firewall/restore", response_model=FirewallRestoreResult, dependencies=[Depends(_verify_token)])
    def firewall_restore_ep(req: FirewallRestoreRequest) -> FirewallRestoreResult:
        try:
            return firewall.restore(project_id=req.project_id, text=req.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/firewall/ephemeral/stats", dependencies=[Depends(_verify_token)])
    def firewall_ephemeral_stats_ep() -> dict:
        return ephemeral.stats()

    @app.post("/api/firewall/ephemeral/clear", dependencies=[Depends(_verify_token)])
    def firewall_ephemeral_clear_ep() -> dict:
        return {"cleared": ephemeral.clear()}

    @app.get("/api/global-whitelist", dependencies=[Depends(_verify_token)])
    def get_global_whitelist_ep() -> dict:
        return {"items": store.list_global_whitelist()}

    @app.post("/api/global-whitelist", dependencies=[Depends(_verify_token)])
    def add_global_whitelist_ep(req: GlobalWhitelistRequest) -> dict:
        return {"items": store.add_global_whitelist(req.text)}

    @app.delete("/api/global-whitelist", dependencies=[Depends(_verify_token)])
    def remove_global_whitelist_ep(text: str) -> dict:
        return {"items": store.remove_global_whitelist(text)}

    # ---- v0.8.0 Isolated Local AI Privacy Proxy & MCP Server Management APIs ----

    @app.get("/api/gateway/status", dependencies=[Depends(_verify_token)])
    def gateway_status_ep() -> dict:
        return gateway_mgr.get_status()

    @app.post("/api/gateway/config", dependencies=[Depends(_verify_token)])
    def gateway_update_config_ep(cfg: GatewayConfig) -> dict:
        try:
            return gateway_mgr.update_config(cfg)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/gateway/start", dependencies=[Depends(_verify_token)])
    def gateway_start_ep() -> dict:
        try:
            return gateway_mgr.start()
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/gateway/stop", dependencies=[Depends(_verify_token)])
    def gateway_stop_ep() -> dict:
        return gateway_mgr.stop()

    @app.get("/api/gateway/audit", dependencies=[Depends(_verify_token)])
    def gateway_audit_ep(limit: int = 80) -> dict:
        return {"entries": [e.model_dump() for e in gateway_mgr.audit_log.list_entries(limit=limit)]}

    @app.post("/api/gateway/audit/clear", dependencies=[Depends(_verify_token)])
    def gateway_audit_clear_ep() -> dict:
        return {"cleared": gateway_mgr.audit_log.clear()}

    @app.post("/api/gateway/test-upstream", dependencies=[Depends(_verify_token)])
    def gateway_test_upstream_ep(req: GatewayTestUpstreamRequest) -> dict:
        return gateway_mgr.test_upstream(upstream_id=req.upstream_id, custom_url=req.custom_url)

    # Background idle-memory watchdog for tray-resident mode:
    # releases heavy OCR & PDF image caches after 180s of idle time while keeping clipboard firewall instant.
    def _idle_memory_watchdog() -> None:
        while True:
            time.sleep(60.0)
            try:
                with jobs_lock:
                    has_running = any(j.get("status") == "running" for j in jobs.values())
                if not has_running and (time.monotonic() - last_heavy_activity[0]) >= 180.0:
                    release_ocr_memory()
                    clear_pdf_ocr_cache()
                    trim_working_set()
                    last_heavy_activity[0] = time.monotonic()
            except Exception:
                pass

    threading.Thread(target=_idle_memory_watchdog, name="maskdesk-idle-trim", daemon=True).start()

    return app


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _resolve_default_model_dir() -> Optional[Path]:
    candidates = [
        Path(sys.executable).resolve().parent / "models" / "ner_onnx",
        Path(sys.executable).resolve().parent.parent / "models" / "ner_onnx",
        Path(__file__).resolve().parents[2] / "models" / "ner_onnx",
    ]
    for cand in candidates:
        if (cand / "model.onnx").exists():
            return cand
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="MaskDesk local Python engine sidecar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="0 to auto-select a free port")
    parser.add_argument("--db", default="maskdesk_vault.db")
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--token", default=None, help="Session token (auto-generated if 'auto')")
    parser.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="Run as MCP stdio bridge forwarding to local MaskDesk Privacy Gateway",
    )
    parser.add_argument(
        "--gateway-url",
        default="http://127.0.0.1:18765/mcp",
        help="Target MaskDesk MCP HTTP URL when --mcp-stdio is set",
    )
    args = parser.parse_args()

    if args.mcp_stdio:
        from maskdesk.mcp_stdio import run_mcp_stdio_bridge

        run_mcp_stdio_bridge(args.gateway_url)
        return

    port = _pick_free_port() if args.port == 0 else args.port
    token = secrets.token_hex(16) if args.token == "auto" else args.token
    model_dir = Path(args.model_dir) if args.model_dir else _resolve_default_model_dir()

    app = create_app(db_path=Path(args.db), model_dir=model_dir, session_token=token)
    print(f"MASKDESK_READY host={args.host} port={port} token={token or ''}", flush=True)
    uvicorn.run(app, host=args.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
