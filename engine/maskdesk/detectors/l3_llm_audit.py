from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from maskdesk.models import DetectionSource, EntityCategory, ScanFinding


class OllamaModelInfo(BaseModel):
    name: str
    size_mb: int
    recommended: bool = False


class OllamaDetectionResult(BaseModel):
    available: bool
    installed: bool = False
    binary_path: Optional[str] = None
    base_url: str
    models: List[OllamaModelInfo] = Field(default_factory=list)


class LLMAuditConfig(BaseModel):
    provider: str = "ollama"  # "ollama" or "openai_compatible"
    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3:4b"
    api_key: Optional[str] = None
    timeout_seconds: float = 60.0


_AUDIT_SYSTEM_PROMPT = (
    "你是严谨的企业文档脱敏二道审计员。你的职责是只检查文本中是否还有遗漏的敏感实体"
    "（例如：未带公司后缀的企业简称、具体人名/昵称、项目代号、具体园区/街道地址、可反推企业身份的关键指代）。\n"
    "严格规则：\n"
    "1. 绝对不要改写、润色或重述原文！\n"
    "2. 返回的每一条 text 必须是原文中逐字精确出现的子串（verbatim substring）。\n"
    "3. 不要提取纯数字、百分比、日期或通用业务词（如“大客户”“返点”），忽略公共监管机构（如中国证监会、财政部、上交所）。\n"
    "4. 仅输出 JSON 对象，格式为：{\"findings\": [{\"text\": \"原文精确子串\", \"category\": \"COMPANY|PERSON|LOCATION|CUSTOM\", \"reason\": \"简短说明为什么敏感\"}]}。"
)

_AUDIT_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["COMPANY", "PERSON", "LOCATION", "CUSTOM"],
                    },
                    "reason": {"type": "string"},
                },
                "required": ["text", "category", "reason"],
            },
        }
    },
    "required": ["findings"],
}


def find_ollama_executable() -> Optional[str]:
    """Locate locally installed Ollama app or CLI binary even when the service is stopped."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app) / "Programs" / "Ollama" / "ollama app.exe" if local_app else None,
        Path(local_app) / "Programs" / "Ollama" / "ollama.exe" if local_app else None,
    ]
    for cand in candidates:
        if cand is not None and cand.exists():
            return str(cand)
    found = shutil.which("ollama")
    return found


def detect_local_ollama(base_url: str = "http://127.0.0.1:11434") -> OllamaDetectionResult:
    """Probe local Ollama daemon and distinguish 'installed but stopped' vs 'not installed'."""
    url = base_url.rstrip("/")
    bin_path = find_ollama_executable()
    installed = bin_path is not None

    try:
        resp = httpx.get(f"{url}/api/tags", timeout=2.5)
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return OllamaDetectionResult(
            available=False,
            installed=installed,
            binary_path=bin_path,
            base_url=url,
            models=[],
        )

    models: List[OllamaModelInfo] = []
    for item in data.get("models", []):
        name = str(item.get("name", ""))
        size_mb = int(item.get("size", 0) // (1024 * 1024))
        lower = name.lower()
        is_utility = any(k in lower for k in ("embed", "ocr", "rerank"))
        recommended = (not is_utility) and any(
            k in lower for k in ("qwen", "llama", "deepseek", "glm", "gemma")
        )
        models.append(OllamaModelInfo(name=name, size_mb=size_mb, recommended=recommended))

    models.sort(key=lambda m: (not m.recommended, m.size_mb))
    return OllamaDetectionResult(
        available=True,
        installed=True,
        binary_path=bin_path,
        base_url=url,
        models=models,
    )


def start_local_ollama(
    base_url: str = "http://127.0.0.1:11434", wait_seconds: float = 10.0
) -> OllamaDetectionResult:
    """Launch locally installed Ollama in background and wait until its HTTP API responds."""
    current = detect_local_ollama(base_url)
    if current.available:
        return current

    bin_path = current.binary_path or find_ollama_executable()
    if not bin_path:
        raise FileNotFoundError("本机未检测到已安装的 Ollama，请先安装 Ollama 或在设置中填写内网 API 地址。")

    exe_name = Path(bin_path).name.lower()
    cmd = [bin_path] if "app" in exe_name else [bin_path, "serve"]
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW

    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        time.sleep(0.5)
        probed = detect_local_ollama(base_url)
        if probed.available:
            return probed

    return detect_local_ollama(base_url)


def _parse_json_object(raw_text: str) -> Dict[str, Any]:
    cleaned = raw_text.strip()
    # Strip <think>...</think> blocks if an OpenAI-compatible server emits them
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return {"findings": []}
        return {"findings": []}


class LLMAuditor:
    """Optional L3 Second-Pass Auditor: reports missed sensitive terms/context risks, never rewrites text."""

    def __init__(self, config: LLMAuditConfig) -> None:
        self.config = config
        self._active_client: Optional[httpx.Client] = None

    def _call_chunk(self, chunk: str) -> Dict[str, Any]:
        url = self.config.base_url.rstrip("/")
        user_prompt = f"请审计以下文档片段中可能遗漏的敏感实体或隐含泄密表述：\n\n{chunk}"
        post_fn = self._active_client.post if self._active_client is not None else httpx.post

        if self.config.provider == "ollama":
            payload = {
                "model": self.config.model,
                "stream": False,
                "think": False,
                "format": _AUDIT_JSON_SCHEMA,
                "options": {"temperature": 0.0},
                "messages": [
                    {"role": "system", "content": _AUDIT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            resp = post_fn(
                f"{url}/api/chat",
                json=payload,
                timeout=self.config.timeout_seconds,
            )
            resp.raise_for_status()
            content = resp.json().get("message", {}).get("content", "")
            return _parse_json_object(content)

        # OpenAI-compatible intranet / LM Studio endpoint
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        payload = {
            "model": self.config.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _AUDIT_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        endpoint = url if url.endswith("/chat/completions") else f"{url}/v1/chat/completions"
        resp = post_fn(
            endpoint,
            headers=headers,
            json=payload,
            timeout=self.config.timeout_seconds,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return _parse_json_object(content)

    def scan(
        self,
        text: str,
        *,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> List[ScanFinding]:
        if not text.strip():
            return []
        if cancel_check and cancel_check():
            raise InterruptedError("用户已取消扫描")

        chunk_size = 1800
        chunks = [
            text[base : base + chunk_size]
            for base in range(0, len(text), chunk_size)
            if text[base : base + chunk_size].strip()
        ]
        if not chunks:
            return []

        buckets: Dict[str, dict] = {}
        done_evt = threading.Event()
        client = httpx.Client(timeout=self.config.timeout_seconds)

        # Cancel watcher closes the HTTP socket immediately so blocking Ollama calls abort in <200ms!
        def _watch_cancel() -> None:
            while not done_evt.is_set():
                if cancel_check and cancel_check():
                    try:
                        client.close()
                    except Exception:
                        pass
                    return
                done_evt.wait(0.15)

        if cancel_check is not None:
            threading.Thread(target=_watch_cancel, daemon=True).start()

        self._active_client = client
        try:
            total_chunks = len(chunks)
            for idx, chunk in enumerate(chunks, start=1):
                if cancel_check and cancel_check():
                    raise InterruptedError("用户已取消扫描")
                try:
                    parsed = self._call_chunk(chunk)
                except Exception:
                    if cancel_check and cancel_check():
                        raise InterruptedError("用户已取消扫描")
                    raise
                if progress_cb:
                    progress_cb(idx, total_chunks)
                for item in parsed.get("findings", []):
                    term = str(item.get("text", "")).strip()
                    # Strict anti-hallucination guard: only accept verbatim non-numeric substrings!
                    if len(term) < 2 or term not in chunk or re.fullmatch(r"[\d.,\s]+%?", term):
                        continue
                    cat_raw = str(item.get("category", "CUSTOM")).upper()
                    try:
                        cat = EntityCategory(cat_raw)
                    except ValueError:
                        cat = EntityCategory.CUSTOM
                    reason = str(item.get("reason", "AI 审计建议复核")).strip()

                    if term not in buckets:
                        pos = chunk.find(term)
                        left = max(0, pos - 18)
                        right = min(len(chunk), pos + len(term) + 18)
                        buckets[term] = {
                            "category": cat,
                            "reason": reason,
                            "occurrences": text.count(term),
                            "context": chunk[left:right].replace("\n", " ").strip(),
                        }
        finally:
            done_evt.set()
            self._active_client = None
            try:
                client.close()
            except Exception:
                pass

        findings: List[ScanFinding] = []
        for term, info in buckets.items():
            findings.append(
                ScanFinding(
                    id=uuid.uuid4().hex[:10],
                    text=term,
                    canonical_text=term,
                    category=info["category"],
                    source=DetectionSource.L3_LLM,
                    confidence=0.78,
                    selected=True,
                    occurrences=max(1, info["occurrences"]),
                    sample_contexts=[info["context"]],
                    note=info["reason"],
                )
            )
        return findings
