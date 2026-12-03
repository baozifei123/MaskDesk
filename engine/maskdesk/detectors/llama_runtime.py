from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from maskdesk.detectors.l3_llm_audit import (
    LLMAuditConfig,
    OllamaDetectionResult,
    detect_local_ollama,
)

# Official llama.cpp Windows x64 Vulkan GPU (+ full CPU fallback) binary release
_LLAMA_CPP_WIN_CPU_URLS = [
    "https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-vulkan-x64.zip",
    "https://gh-proxy.com/https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-vulkan-x64.zip",
]


class VulkanDeviceInfo(BaseModel):
    id: str
    name: str
    total_mib: int
    free_mib: int
    is_discrete: bool = False


_INTEGRATED_GPU_KEYWORDS = (
    "780m", "680m", "660m", "610m", "890m", "880m", "vega", "radeon(tm) graphics",
    "radeon graphics", "uhd graphics", "iris", "hd graphics", "microsoft basic", "llvmpipe",
)
_DISCRETE_GPU_KEYWORDS = (
    "nvidia", "geforce", "rtx", "gtx", "quadro", "tesla", "radeon rx", "radeon pro", "arc a", "arc b",
)
_VULKAN_LINE_RE = re.compile(
    r"^\s*(Vulkan\d+)\s*:\s*(.+?)\s*\((\d+)\s*MiB,\s*(\d+)\s*MiB\s*free\)",
    re.IGNORECASE,
)


def detect_vulkan_devices(bin_path: Optional[Path]) -> List[VulkanDeviceInfo]:
    """Probe available Vulkan GPUs via `llama-server --list-devices` (cached by manager)."""
    if bin_path is None or not bin_path.exists():
        return []
    try:
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = subprocess.run(
            [str(bin_path), "--list-devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6.0,
            cwd=str(bin_path.parent),
            creationflags=creationflags,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    except Exception:
        return []

    devices: List[VulkanDeviceInfo] = []
    for line in out.splitlines():
        m = _VULKAN_LINE_RE.match(line)
        if not m:
            continue
        dev_id = m.group(1)
        name = m.group(2).strip()
        total_mib = int(m.group(3))
        free_mib = int(m.group(4))
        lower = name.lower()
        if "microsoft basic" in lower or "llvmpipe" in lower:
            continue
        is_integrated = any(k in lower for k in _INTEGRATED_GPU_KEYWORDS)
        is_discrete = (not is_integrated) and any(k in lower for k in _DISCRETE_GPU_KEYWORDS)
        devices.append(
            VulkanDeviceInfo(
                id=dev_id,
                name=name,
                total_mib=total_mib,
                free_mib=free_mib,
                is_discrete=is_discrete,
            )
        )
    return devices


def pick_best_vulkan_device(
    devices: List[VulkanDeviceInfo], model_size_mb: int
) -> Optional[VulkanDeviceInfo]:
    """Pick ONE single fastest GPU with enough free VRAM (prevents slow dual-GPU iGPU+dGPU splitting!)."""
    needed_mib = int(model_size_mb * 1.25) + 400
    eligible = [d for d in devices if d.free_mib >= needed_mib]
    if not eligible:
        return None
    # Prefer discrete GPU first (e.g. RTX 4060 ~437ms/item), else integrated GPU (e.g. Radeon 780M ~1221ms/item)
    eligible.sort(key=lambda d: (not d.is_discrete, -d.free_mib))
    return eligible[0]


class LocalModelCatalogItem(BaseModel):
    id: str
    name: str
    filename: str
    size_mb: int
    ram_hint: str
    description: str
    recommended: bool = False
    installed: bool = False
    deletable: bool = True
    source: str = "catalog"  # "catalog" | "imported" | "ollama_blob"
    local_path: Optional[str] = None
    urls: List[str] = Field(default_factory=list)


class LMStudioDetectionResult(BaseModel):
    available: bool = False
    base_url: str = "http://127.0.0.1:1234"
    models: List[str] = Field(default_factory=list)


class ManagedLlamaStatus(BaseModel):
    binary_available: bool = False
    binary_path: Optional[str] = None
    running: bool = False
    active_model_id: Optional[str] = None
    active_device: Optional[str] = None
    vulkan_devices: List[VulkanDeviceInfo] = Field(default_factory=list)
    base_url: Optional[str] = None
    models_dir: str
    catalog: List[LocalModelCatalogItem] = Field(default_factory=list)


class LocalRuntimesOverview(BaseModel):
    """Unified discovery of all STRICTLY LOCAL LLM runtimes (no public cloud)."""

    ollama: OllamaDetectionResult
    lm_studio: LMStudioDetectionResult
    managed_llama: ManagedLlamaStatus
    ready_for_judge: bool = False
    recommended_provider: Optional[str] = None  # "ollama" | "lm_studio" | "managed_llama" | None
    recommended_model: Optional[str] = None


CURATED_GGUF_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "qwen3-1.7b-q4km",
        "name": "Qwen3-1.7B 轻量裁决版 (Q4_K_M)",
        "filename": "Qwen3-1.7B-Q4_K_M.gguf",
        "size_mb": 1056,
        "ram_hint": "8GB+ 内存办公本首选（无独显 CPU 流畅）",
        "description": "约 1.05 GB，专为普通轻薄本优化。按需启动、用完自动退出释放全部内存。",
        "recommended": True,
        "urls": [
            "https://modelscope.cn/models/unsloth/Qwen3-1.7B-GGUF/resolve/master/Qwen3-1.7B-Q4_K_M.gguf",
            "https://hf-mirror.com/unsloth/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q4_K_M.gguf",
        ],
    },
    {
        "id": "qwen3-4b-q4km",
        "name": "Qwen3-4B 高精度裁决版 (Q4_K_M)",
        "filename": "Qwen3-4B-Q4_K_M.gguf",
        "size_mb": 2382,
        "ram_hint": "16GB+ 内存推荐（中文商业语境判断更准）",
        "description": "约 2.38 GB，中文实体误报与脏边界判断精度更高，适合高配办公本。",
        "recommended": False,
        "urls": [
            "https://modelscope.cn/models/Qwen/Qwen3-4B-GGUF/resolve/master/Qwen3-4B-Q4_K_M.gguf",
            "https://hf-mirror.com/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf",
        ],
    },
]


def detect_lm_studio(base_url: str = "http://127.0.0.1:1234") -> LMStudioDetectionResult:
    url = base_url.rstrip("/")
    try:
        resp = httpx.get(f"{url}/v1/models", timeout=1.5)
        resp.raise_for_status()
        data = resp.json()
        models = [
            str(m.get("id", ""))
            for m in data.get("data", [])
            if m.get("id") and "embed" not in str(m.get("id", "")).lower()
        ]
        return LMStudioDetectionResult(available=len(models) > 0, base_url=url, models=models)
    except Exception:
        return LMStudioDetectionResult(available=False, base_url=url, models=[])


def find_llama_server_binary(app_data_dir: Path) -> Optional[Path]:
    """Locate bundled or locally downloaded llama-server.exe."""
    exe_name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    candidates = [
        Path(sys.executable).resolve().parent / "llama" / exe_name,
        Path(sys.executable).resolve().parent.parent / "llama" / exe_name,
        Path(__file__).resolve().parents[2] / "bin" / "llama" / exe_name,
        app_data_dir / "llama" / exe_name,
    ]
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    found = shutil.which(exe_name)
    return Path(found) if found else None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _safe_filename(name: str) -> str:
    cleaned = Path(name).name.strip()
    if not cleaned.lower().endswith(".gguf"):
        raise ValueError("仅支持导入 .gguf 格式的本地量化模型文件。")
    return cleaned


def discover_ollama_disk_ggufs() -> List[LocalModelCatalogItem]:
    """Discover standard GGUF model blobs already stored on disk by Ollama (zero duplicate download, no Ollama daemon needed)."""
    roots: List[Path] = []
    env_dir = os.environ.get("OLLAMA_MODELS", "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    default_dir = Path.home() / ".ollama" / "models"
    if default_dir not in roots:
        roots.append(default_dir)

    discovered: List[LocalModelCatalogItem] = []
    seen_ids: set[str] = set()

    for root in roots:
        manifests_dir = root / "manifests"
        blobs_dir = root / "blobs"
        if not (manifests_dir.exists() and blobs_dir.exists()):
            continue
        for mf in sorted(manifests_dir.rglob("*")):
            if not mf.is_file():
                continue
            try:
                rel_parts = mf.relative_to(manifests_dir).parts
                if len(rel_parts) < 3:
                    continue
                # registry.ollama.ai / library / qwen3 / 4b -> qwen3:4b
                if len(rel_parts) >= 4 and rel_parts[1] == "library":
                    model_tag = f"{rel_parts[2]}:{rel_parts[3]}"
                else:
                    model_tag = f"{rel_parts[-2]}:{rel_parts[-1]}"

                lower_tag = model_tag.lower()
                # Skip non-chat utility models (embeddings, OCR, rerank)
                if any(k in lower_tag for k in ("embed", "ocr", "rerank", "bge", "mxbai")):
                    continue

                data = json.loads(mf.read_text(encoding="utf-8"))
                model_layer = next(
                    (
                        layer
                        for layer in data.get("layers", [])
                        if layer.get("mediaType") == "application/vnd.ollama.image.model"
                    ),
                    None,
                )
                if not model_layer or not model_layer.get("digest"):
                    continue
                digest_name = str(model_layer["digest"]).replace(":", "-")
                blob_path = blobs_dir / digest_name
                if not blob_path.exists() or not blob_path.is_file():
                    continue
                with open(blob_path, "rb") as fh:
                    if fh.read(4) != b"GGUF":
                        continue

                item_id = f"ollama_blob:{model_tag}"
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                size_mb = max(1, int(blob_path.stat().st_size // (1024 * 1024)))
                is_light = size_mb <= 3200
                discovered.append(
                    LocalModelCatalogItem(
                        id=item_id,
                        name=f"本机已有 · {model_tag}（内置 llama.cpp 直读）",
                        filename=model_tag,
                        size_mb=size_mb,
                        ram_hint="免启动 Ollama · 复用本地文件零重复下载",
                        description=f"直接读取磁盘中已有的 {model_tag} GGUF 权重，无需启动 Ollama 后台，用完闲置 2 分钟自动释放内存。",
                        recommended=is_light,
                        installed=True,
                        deletable=False,
                        source="ollama_blob",
                        local_path=str(blob_path),
                        urls=[],
                    )
                )
            except Exception:
                continue

    discovered.sort(key=lambda m: (not m.recommended, m.size_mb))
    return discovered


class ManagedLlamaManager:
    """Manages local GGUF model catalog, resumable downloads, and on-demand llama-server lifecycle.

    Zero background RAM: llama-server is spawned ONLY when an AI Judge task needs it and
    automatically killed after idle_timeout_s seconds (or immediately on stop / app exit).
    """

    def __init__(self, app_data_dir: Path, idle_timeout_s: float = 120.0) -> None:
        self.app_data_dir = Path(app_data_dir)
        self.models_dir = self.app_data_dir / "gguf_models"
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.idle_timeout_s = idle_timeout_s

        self._proc_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._port: Optional[int] = None
        self._active_model_id: Optional[str] = None
        self._active_device: Optional[str] = None
        self._cached_vulkan_devices: Optional[List[VulkanDeviceInfo]] = None
        self._last_used_mono: float = 0.0
        self._watchdog_timer: Optional[threading.Timer] = None

        self._dl_lock = threading.Lock()
        self._downloads: Dict[str, Dict[str, Any]] = {}

        atexit.register(self.stop_server)

    def list_catalog(self) -> List[LocalModelCatalogItem]:
        items: List[LocalModelCatalogItem] = []
        known_filenames = set()
        for entry in CURATED_GGUF_CATALOG:
            fpath = self.models_dir / entry["filename"]
            known_filenames.add(entry["filename"].lower())
            installed = fpath.exists() and fpath.stat().st_size > 10 * 1024 * 1024
            actual_mb = int(fpath.stat().st_size // (1024 * 1024)) if installed else entry["size_mb"]
            items.append(
                LocalModelCatalogItem(
                    id=entry["id"],
                    name=entry["name"],
                    filename=entry["filename"],
                    size_mb=actual_mb,
                    ram_hint=entry["ram_hint"],
                    description=entry["description"],
                    recommended=entry["recommended"],
                    installed=installed,
                    local_path=str(fpath) if installed else None,
                    urls=list(entry["urls"]),
                )
            )

        # Include any user-imported offline .gguf files
        for extra in sorted(self.models_dir.glob("*.gguf")):
            if extra.name.lower() in known_filenames:
                continue
            size_mb = max(1, int(extra.stat().st_size // (1024 * 1024)))
            model_id = f"custom:{extra.stem}"
            items.append(
                LocalModelCatalogItem(
                    id=model_id,
                    name=f"离线导入模型 · {extra.stem}",
                    filename=extra.name,
                    size_mb=size_mb,
                    ram_hint="离线导入（100% 内网免下载）",
                    description=f"来自本地导入的 GGUF 量化模型（{extra.name}）。",
                    recommended=False,
                    installed=True,
                    deletable=True,
                    source="imported",
                    local_path=str(extra),
                    urls=[],
                )
            )

        # Also discover existing Ollama GGUF blobs on disk so users don't have to start Ollama or re-download!
        items.extend(discover_ollama_disk_ggufs())
        return items

    def _get_vulkan_devices(self, bin_path: Optional[Path]) -> List[VulkanDeviceInfo]:
        if self._cached_vulkan_devices is None:
            self._cached_vulkan_devices = detect_vulkan_devices(bin_path)
        return self._cached_vulkan_devices

    def get_status(self) -> ManagedLlamaStatus:
        bin_path = find_llama_server_binary(self.app_data_dir)
        vk_devices = self._get_vulkan_devices(bin_path)
        with self._proc_lock:
            running = self._proc is not None and self._proc.poll() is None
            active_id = self._active_model_id if running else None
            active_dev = self._active_device if running else None
            base_url = f"http://127.0.0.1:{self._port}" if running and self._port else None
        return ManagedLlamaStatus(
            binary_available=bin_path is not None,
            binary_path=str(bin_path) if bin_path else None,
            running=running,
            active_model_id=active_id,
            active_device=active_dev,
            vulkan_devices=vk_devices,
            base_url=base_url,
            models_dir=str(self.models_dir),
            catalog=self.list_catalog(),
        )

    def get_overview(self, ollama_url: str = "http://127.0.0.1:11434") -> LocalRuntimesOverview:
        ollama = detect_local_ollama(base_url=ollama_url)
        lm_studio = detect_lm_studio()
        managed = self.get_status()

        ready = False
        rec_provider: Optional[str] = None
        rec_model: Optional[str] = None

        if ollama.available and ollama.models:
            ready = True
            rec_provider = "ollama"
            best = next((m for m in ollama.models if m.recommended), ollama.models[0])
            rec_model = best.name
        elif lm_studio.available and lm_studio.models:
            ready = True
            rec_provider = "lm_studio"
            rec_model = lm_studio.models[0]
        else:
            installed_gguf = [m for m in managed.catalog if m.installed]
            if installed_gguf and managed.binary_available:
                ready = True
                rec_provider = "managed_llama"
                # Prefer smaller/faster models (1.7B-4B) first for snappy CPU judging
                installed_gguf.sort(key=lambda m: (not m.recommended, m.size_mb))
                rec_model = installed_gguf[0].id

        return LocalRuntimesOverview(
            ollama=ollama,
            lm_studio=lm_studio,
            managed_llama=managed,
            ready_for_judge=ready,
            recommended_provider=rec_provider,
            recommended_model=rec_model,
        )

    def import_local_gguf(self, source_path: Path) -> LocalModelCatalogItem:
        if not source_path.exists() or not source_path.is_file():
            raise FileNotFoundError(f"未找到指定的 GGUF 文件：{source_path}")
        fname = _safe_filename(source_path.name)
        dst = self.models_dir / fname
        if source_path.resolve() != dst.resolve():
            shutil.copy2(source_path, dst)
        for item in self.list_catalog():
            if item.filename.lower() == fname.lower():
                return item
        raise RuntimeError("导入完成但未能在模型目录中读取到该文件。")

    def delete_model(self, model_id: str) -> bool:
        target = next((m for m in self.list_catalog() if m.id == model_id), None)
        if not target or not target.local_path:
            return False
        if not target.deletable or target.source == "ollama_blob":
            raise ValueError("该文件属于本机 Ollama 共享模型库，为防止误删已禁止在 MaskDesk 中删除。")
        with self._proc_lock:
            if self._active_model_id == model_id:
                self._stop_server_unlocked()
        p = Path(target.local_path)
        if p.exists():
            p.unlink(missing_ok=True)
        part = p.with_suffix(p.suffix + ".part")
        if part.exists():
            part.unlink(missing_ok=True)
        return True

    def _download_stream_with_mirrors(
        self,
        urls: List[str],
        part_path: Path,
        final_path: Path,
        dl_id: str,
        label: str,
    ) -> None:
        last_err: Optional[Exception] = None
        for url in urls:
            # Try direct first for China mirrors (avoids local proxy TLS EOF), then system proxy
            trust_modes = [False, True] if "modelscope.cn" in url or "hf-mirror.com" in url else [True, False]
            for trust_env in trust_modes:
                try:
                    existing = part_path.stat().st_size if part_path.exists() else 0
                    headers = {"User-Agent": "MaskDesk/0.5"}
                    if existing > 0:
                        headers["Range"] = f"bytes={existing}-"

                    with httpx.Client(
                        follow_redirects=True,
                        timeout=httpx.Timeout(connect=15.0, read=45.0, write=30.0, pool=15.0),
                        trust_env=trust_env,
                    ) as client:
                        with client.stream("GET", url, headers=headers) as resp:
                            if resp.status_code == 416:
                                # Already complete
                                part_path.replace(final_path)
                                return
                            resp.raise_for_status()
                            is_resume = resp.status_code == 206 and existing > 0
                            mode = "ab" if is_resume else "wb"
                            downloaded = existing if is_resume else 0
                            cl = resp.headers.get("content-length")
                            total_bytes = (
                                (downloaded + int(cl)) if cl and cl.isdigit() else 0
                            )
                            t_start = time.monotonic()
                            bytes_since = 0

                            with open(part_path, mode) as fh:
                                for chunk in resp.iter_bytes(chunk_size=1024 * 512):
                                    with self._dl_lock:
                                        if self._downloads.get(dl_id, {}).get("cancelled"):
                                            raise InterruptedError("用户已取消下载")
                                    if not chunk:
                                        continue
                                    fh.write(chunk)
                                    downloaded += len(chunk)
                                    bytes_since += len(chunk)
                                    elapsed = max(0.2, time.monotonic() - t_start)
                                    speed = round((bytes_since / 1024 / 1024) / elapsed, 2)
                                    pct = (
                                        min(99, int(downloaded * 100 / total_bytes))
                                        if total_bytes > 0
                                        else 0
                                    )
                                    with self._dl_lock:
                                        if dl_id in self._downloads:
                                            self._downloads[dl_id].update(
                                                {
                                                    "stage": label,
                                                    "downloaded_mb": round(downloaded / 1024 / 1024, 1),
                                                    "total_mb": round(total_bytes / 1024 / 1024, 1)
                                                    if total_bytes > 0
                                                    else self._downloads[dl_id].get("total_mb", 0),
                                                    "percent": pct,
                                                    "speed_mb_s": speed,
                                                }
                                            )
                    part_path.replace(final_path)
                    return
                except InterruptedError:
                    raise
                except Exception as exc:
                    last_err = exc
                    continue

        raise RuntimeError(f"下载 {label} 失败，所有镜像源均不可达：{last_err}")

    def _ensure_llama_binary_downloaded(self, dl_id: str) -> Path:
        existing = find_llama_server_binary(self.app_data_dir)
        if existing is not None:
            return existing

        llama_dir = self.app_data_dir / "llama"
        llama_dir.mkdir(parents=True, exist_ok=True)
        zip_part = llama_dir / "llama-win-cpu.zip.part"
        zip_final = llama_dir / "llama-win-cpu.zip"

        self._download_stream_with_mirrors(
            _LLAMA_CPP_WIN_CPU_URLS,
            zip_part,
            zip_final,
            dl_id,
            "正在准备内置轻量推理引擎（llama.cpp CPU）…",
        )

        # Extract ONLY llama-server.exe and required runtime DLLs (~12-15MB)
        with zipfile.ZipFile(zip_final, "r") as zf:
            for member in zf.infolist():
                base = Path(member.filename).name
                if not base:
                    continue
                if base.lower() == "llama-server.exe" or base.lower().endswith(".dll"):
                    with zf.open(member) as src, open(llama_dir / base, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        zip_final.unlink(missing_ok=True)

        exe = llama_dir / "llama-server.exe"
        if not exe.exists():
            raise RuntimeError("解压 llama.cpp 后未找到 llama-server.exe。")
        return exe

    def start_download_model(self, model_id: str) -> Dict[str, Any]:
        target = next((m for m in self.list_catalog() if m.id == model_id), None)
        if not target or not target.urls:
            raise KeyError(f"未知的可下载模型：{model_id}")

        dl_id = uuid.uuid4().hex[:10]
        with self._dl_lock:
            self._downloads[dl_id] = {
                "download_id": dl_id,
                "model_id": model_id,
                "model_name": target.name,
                "status": "running",
                "stage": "正在连接下载镜像源…",
                "downloaded_mb": 0.0,
                "total_mb": float(target.size_mb),
                "percent": 0,
                "speed_mb_s": 0.0,
                "cancelled": False,
                "error": None,
            }

        def _worker() -> None:
            try:
                if find_llama_server_binary(self.app_data_dir) is None:
                    self._ensure_llama_binary_downloaded(dl_id)

                final_path = self.models_dir / target.filename
                part_path = final_path.with_suffix(final_path.suffix + ".part")
                if not (final_path.exists() and final_path.stat().st_size > 10 * 1024 * 1024):
                    self._download_stream_with_mirrors(
                        target.urls,
                        part_path,
                        final_path,
                        dl_id,
                        f"正在下载 {target.name}…",
                    )

                with self._dl_lock:
                    self._downloads[dl_id].update(
                        {
                            "status": "done",
                            "stage": "下载完成，可立即用于 AI 智能复判",
                            "percent": 100,
                        }
                    )
            except InterruptedError:
                with self._dl_lock:
                    self._downloads[dl_id].update(
                        {"status": "cancelled", "stage": "已取消下载（保留断点，下次可续传）"}
                    )
            except Exception as exc:
                with self._dl_lock:
                    self._downloads[dl_id].update(
                        {"status": "error", "error": str(exc), "stage": "下载失败"}
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return self.get_download_status(dl_id)

    def get_download_status(self, dl_id: str) -> Dict[str, Any]:
        with self._dl_lock:
            st = self._downloads.get(dl_id)
            if not st:
                raise KeyError(f"下载任务不存在：{dl_id}")
            return dict(st)

    def cancel_download(self, dl_id: str) -> bool:
        with self._dl_lock:
            st = self._downloads.get(dl_id)
            if not st:
                return False
            st["cancelled"] = True
            return True

    def _schedule_idle_watchdog_unlocked(self) -> None:
        if self._watchdog_timer is not None:
            self._watchdog_timer.cancel()

        def _check_idle() -> None:
            with self._proc_lock:
                if self._proc is None or self._proc.poll() is not None:
                    return
                if time.monotonic() - self._last_used_mono >= self.idle_timeout_s - 1.0:
                    self._stop_server_unlocked()
                else:
                    self._schedule_idle_watchdog_unlocked()

        self._watchdog_timer = threading.Timer(self.idle_timeout_s, _check_idle)
        self._watchdog_timer.daemon = True
        self._watchdog_timer.start()

    def _stop_server_unlocked(self) -> None:
        if self._watchdog_timer is not None:
            self._watchdog_timer.cancel()
            self._watchdog_timer = None
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
            except Exception:
                pass
            self._proc = None
        self._port = None
        self._active_model_id = None
        self._active_device = None

    def stop_server(self) -> None:
        with self._proc_lock:
            self._stop_server_unlocked()

    def _spawn_and_wait(
        self,
        bin_path: Path,
        model_path: str,
        model_id: str,
        vulkan_dev: Optional[VulkanDeviceInfo],
    ) -> Optional[str]:
        """Spawn llama-server on either ONE chosen Vulkan GPU or pure CPU (-ngl 0) and wait for /health."""
        port = _pick_free_port()
        threads = max(2, min(8, (os.cpu_count() or 4) // 2))
        cmd = [
            str(bin_path),
            "-m",
            model_path,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "-c",
            "2048",
            "--no-webui",
        ]
        if vulkan_dev is not None:
            cmd.extend(["-ngl", "99", "-dev", vulkan_dev.id])
            dev_label = f"Vulkan GPU · {vulkan_dev.name}"
        else:
            cmd.extend(["-ngl", "0", "-t", str(threads)])
            dev_label = "CPU 兼容模式"

        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        with self._proc_lock:
            self._stop_server_unlocked()
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                cwd=str(bin_path.parent),
            )
            self._port = port
            self._active_model_id = model_id
            self._active_device = dev_label
            self._last_used_mono = time.monotonic()

        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            if self._proc is None or self._proc.poll() is not None:
                break
            try:
                r = httpx.get(f"{base_url}/health", timeout=1.5)
                if r.status_code == 200:
                    with self._proc_lock:
                        self._last_used_mono = time.monotonic()
                        self._schedule_idle_watchdog_unlocked()
                    return base_url
            except Exception:
                pass
            time.sleep(0.3)

        self.stop_server()
        return None

    def ensure_server_running(self, model_id: Optional[str] = None) -> LLMAuditConfig:
        """Start managed llama-server on-demand using best single Vulkan GPU with automatic CPU fallback."""
        catalog = self.list_catalog()
        installed = [m for m in catalog if m.installed and m.local_path]
        if not installed:
            raise RuntimeError("尚未下载或导入本地轻量裁决模型（.gguf），请先在弹窗或设置中下载。")

        target = (
            next((m for m in installed if m.id == model_id or m.filename == model_id), None)
            if model_id
            else installed[0]
        )
        if target is None:
            target = installed[0]

        bin_path = find_llama_server_binary(self.app_data_dir)
        if bin_path is None:
            raise RuntimeError("未找到内置 llama-server 推理程序，请先下载小模型（会自动补齐引擎）或启动本机 Ollama。")

        with self._proc_lock:
            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._active_model_id == target.id
                and self._port is not None
            ):
                self._last_used_mono = time.monotonic()
                self._schedule_idle_watchdog_unlocked()
                return LLMAuditConfig(
                    provider="llama_cpp",
                    base_url=f"http://127.0.0.1:{self._port}",
                    model=target.filename,
                    timeout_seconds=90.0,
                )

        # Smart single-device routing: pick ONE best Vulkan GPU that fits the model, fallback seamlessly to CPU!
        vk_devices = self._get_vulkan_devices(bin_path)
        chosen_gpu = pick_best_vulkan_device(vk_devices, target.size_mb)

        base_url: Optional[str] = None
        if chosen_gpu is not None:
            base_url = self._spawn_and_wait(bin_path, str(target.local_path), target.id, chosen_gpu)

        if base_url is None:
            base_url = self._spawn_and_wait(bin_path, str(target.local_path), target.id, None)

        if base_url is None:
            raise RuntimeError("内置 llama.cpp 推理引擎启动超时，请确认本机可用内存是否充足或改用 Ollama。")

        return LLMAuditConfig(
            provider="llama_cpp",
            base_url=base_url,
            model=target.filename,
            timeout_seconds=90.0,
        )
