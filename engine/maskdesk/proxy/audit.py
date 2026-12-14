from __future__ import annotations

import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from maskdesk.detectors.firewall_policy import FirewallMode
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID


class UpstreamPreset(BaseModel):
    id: str
    name: str
    base_url: str
    protocol: str = "openai"  # "openai" | "anthropic" | "both"
    description: str = ""


DEFAULT_UPSTREAM_PRESETS: List[UpstreamPreset] = [
    UpstreamPreset(
        id="deepseek",
        name="DeepSeek 官方",
        base_url="https://api.deepseek.com",
        protocol="openai",
        description="支持 deepseek-chat / deepseek-reasoner",
    ),
    UpstreamPreset(
        id="openai",
        name="OpenAI 官方",
        base_url="https://api.openai.com",
        protocol="openai",
        description="支持 Chat Completions 与 Responses API",
    ),
    UpstreamPreset(
        id="anthropic",
        name="Anthropic Claude",
        base_url="https://api.anthropic.com",
        protocol="anthropic",
        description="原生 /v1/messages（适合 Claude Code / Cursor）",
    ),
    UpstreamPreset(
        id="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api",
        protocol="openai",
        description="聚合 OpenAI / Claude / Gemini 多模型",
    ),
    UpstreamPreset(
        id="siliconflow",
        name="硅基流动 SiliconFlow",
        base_url="https://api.siliconflow.cn",
        protocol="openai",
        description="国内低延迟开源大模型 API",
    ),
    UpstreamPreset(
        id="kimi",
        name="Moonshot Kimi",
        base_url="https://api.moonshot.cn",
        protocol="openai",
        description="长文本合同与尽调分析",
    ),
    UpstreamPreset(
        id="custom",
        name="自定义中转站 / 企业内网网关",
        base_url="https://api.openai.com",
        protocol="both",
        description="兼容任意 OpenAI / Anthropic 协议中转站",
    ),
]


class GatewayConfig(BaseModel):
    enabled: bool = False
    port: int = Field(default=18765, ge=1024, le=65535)
    active_upstream_id: str = "deepseek"
    custom_upstream_urls: Dict[str, str] = Field(default_factory=dict)
    default_project_id: str = EPHEMERAL_PROJECT_ID
    firewall_mode: FirewallMode = FirewallMode.SMART
    preserve_macro_location: bool = True
    # Red-team Q1=A: block unmasked image/file attachments by default!
    allow_multimodal_passthrough: bool = False
    # Red-team Q3=A: explicit directory sandbox whitelist for MCP file read/write
    mcp_enabled: bool = True
    mcp_allowed_dirs: List[str] = Field(default_factory=list)
    # Red-team v0.8.1 hardening: block plaintext restoration back to cloud LLM & hide real project names by default
    mcp_allow_restore_text: bool = False
    mcp_expose_project_names: bool = False

    def resolve_upstream_url(self, upstream_id: Optional[str] = None) -> Tuple[str, str]:
        target_id = (upstream_id or self.active_upstream_id or "deepseek").strip().lower()
        if target_id in self.custom_upstream_urls and self.custom_upstream_urls[target_id].strip():
            return target_id, self.custom_upstream_urls[target_id].strip().rstrip("/")
        for preset in DEFAULT_UPSTREAM_PRESETS:
            if preset.id == target_id:
                return preset.id, preset.base_url.rstrip("/")
        # Fallback to custom if configured, else deepseek
        custom = self.custom_upstream_urls.get("custom", "").strip()
        if custom:
            return "custom", custom.rstrip("/")
        return "deepseek", "https://api.deepseek.com"


class MaskedEntityNotice(BaseModel):
    text: str
    token: str
    category: str


class ProxyAuditEntry(BaseModel):
    id: str
    timestamp: str
    protocol: str  # "openai" | "anthropic" | "mcp"
    upstream_id: str
    model: str = ""
    project_id: str
    project_name: str
    status: str  # "proxied" | "blocked_multimodal" | "blocked_sandbox" | "error"
    stream: bool = False
    masked_count: int = 0
    restored_count: int = 0
    masked_entities: List[MaskedEntityNotice] = Field(default_factory=list)
    latency_ms: int = 0
    detail: str = ""


class ProxyAuditLog:
    """In-memory ring buffer for real-time privacy interception logs (never persists API keys or raw prompts)."""

    def __init__(self, maxlen: int = 200) -> None:
        self._lock = threading.RLock()
        self._entries: Deque[ProxyAuditEntry] = deque(maxlen=maxlen)

    def record(
        self,
        *,
        protocol: str,
        upstream_id: str,
        project_id: str,
        project_name: str,
        status: str,
        model: str = "",
        stream: bool = False,
        masked_count: int = 0,
        restored_count: int = 0,
        masked_entities: Optional[List[MaskedEntityNotice]] = None,
        latency_ms: int = 0,
        detail: str = "",
    ) -> ProxyAuditEntry:
        entry = ProxyAuditEntry(
            id=uuid.uuid4().hex[:10],
            timestamp=datetime.now(timezone.utc).isoformat(),
            protocol=protocol,
            upstream_id=upstream_id,
            model=model,
            project_id=project_id,
            project_name=project_name,
            status=status,
            stream=stream,
            masked_count=masked_count,
            restored_count=restored_count,
            masked_entities=(masked_entities or [])[:20],
            latency_ms=latency_ms,
            detail=detail,
        )
        with self._lock:
            self._entries.appendleft(entry)
        return entry

    def update_restored(self, entry_id: str, restored_count: int, latency_ms: int) -> None:
        with self._lock:
            for e in self._entries:
                if e.id == entry_id:
                    e.restored_count = restored_count
                    e.latency_ms = latency_ms
                    return

    def list_entries(self, limit: int = 80) -> List[ProxyAuditEntry]:
        with self._lock:
            return list(self._entries)[: max(1, min(limit, 200))]

    def clear(self) -> int:
        with self._lock:
            n = len(self._entries)
            self._entries.clear()
            return n
