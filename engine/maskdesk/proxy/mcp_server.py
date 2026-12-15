from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from maskdesk import __version__
from maskdesk.detectors.firewall_policy import FirewallEngine, FirewallMode
from maskdesk.documents.docx_doc import scan_docx
from maskdesk.documents.ocr_doc import IMAGE_EXTENSIONS, scan_image
from maskdesk.documents.pdf_doc import scan_pdf
from maskdesk.documents.pptx_doc import scan_pptx
from maskdesk.documents.text_doc import read_text_file, write_text_file
from maskdesk.documents.xlsx_doc import scan_xlsx_fast
from maskdesk.models import MaskMode
from maskdesk.proxy.audit import GatewayConfig, MaskedEntityNotice, ProxyAuditLog
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EPHEMERAL_PROJECT_NAME
from maskdesk.storage.workspace import WorkspaceStore

# Hardcoded sensitive directories/files that MCP can NEVER read even if inside an allowed folder
_BLOCKED_PATH_PARTS: Set[str] = {
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
    "com.maskdesk.desktop",
    "credentials",
    "startup",
}

_BLOCKED_FILENAMES: Set[str] = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "maskdesk_vault.db",
    "maskdesk_vault.db-wal",
    "maskdesk_vault.db-shm",
    "ntuser.dat",
}

_BLOCKED_READ_EXTENSIONS: Set[str] = {
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".jks",
    ".kdbx",
}

# Hardcoded executable/script extensions that restore_write_file can NEVER write
_BLOCKED_WRITE_EXTENSIONS: Set[str] = {
    ".exe",
    ".bat",
    ".cmd",
    ".ps1",
    ".psm1",
    ".psd1",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".wsh",
    ".msi",
    ".msp",
    ".scr",
    ".com",
    ".dll",
    ".sys",
    ".sh",
    ".reg",
    ".lnk",
    ".hta",
    ".jar",
    ".py",
}


class SandboxViolationError(PermissionError):
    """Raised when an MCP file tool call violates directory whitelist or security blocklists."""


def _is_sensitive_path(resolved: Path, vault_dir: Optional[Path] = None) -> Optional[str]:
    if vault_dir is not None:
        try:
            if resolved == vault_dir or resolved.is_relative_to(vault_dir):
                return "禁止通过 MCP 访问 MaskDesk 自身密钥与映射库目录"
        except ValueError:
            pass

    lower_parts = [p.lower() for p in resolved.parts]
    for part in lower_parts:
        if part in _BLOCKED_PATH_PARTS:
            return f"安全黑名单拦截：禁止访问敏感目录 `{part}`"

    # Block browser profile/cookie stores
    joined = "/".join(lower_parts)
    if any(
        marker in joined
        for marker in (
            "google/chrome/user data",
            "microsoft/edge/user data",
            "mozilla/firefox/profiles",
            "microsoft/credentials",
            "microsoft/protect",
        )
    ):
        return "安全黑名单拦截：禁止访问浏览器凭据或系统密钥目录"

    name_lower = resolved.name.lower()
    if name_lower in _BLOCKED_FILENAMES or name_lower.startswith(".env."):
        return f"安全黑名单拦截：禁止访问敏感凭据文件 `{resolved.name}`"

    if resolved.suffix.lower() in _BLOCKED_READ_EXTENSIONS:
        return f"安全黑名单拦截：禁止读取私钥/证书文件 `{resolved.suffix}`"

    return None


def validate_sandbox_path(
    raw_path: str,
    allowed_dirs: Sequence[str],
    *,
    for_write: bool = False,
    vault_dir: Optional[Path] = None,
) -> Path:
    if not raw_path or not raw_path.strip():
        raise SandboxViolationError("文件路径不能为空")

    if not allowed_dirs:
        raise SandboxViolationError(
            "MCP 文件沙箱尚未配置授权工作目录：请先在 MaskDesk「隐私代理 & MCP」页添加允许访问的文件夹。"
        )

    # Red-team v0.8.1: reject control characters and Windows NTFS Alternate Data Streams (e.g. file.txt:evil.exe)
    if any(ord(ch) < 32 for ch in raw_path):
        raise SandboxViolationError("安全黑名单拦截：文件路径包含非法控制字符")
    tail_after_drive = raw_path[2:] if len(raw_path) >= 2 and raw_path[0].isalpha() and raw_path[1] == ":" else raw_path
    if ":" in tail_after_drive:
        raise SandboxViolationError("安全黑名单拦截：禁止访问 Windows NTFS 备用数据流（含非法冒号路径）")

    resolved = Path(raw_path).expanduser().resolve(strict=False)

    sensitive_reason = _is_sensitive_path(resolved, vault_dir=vault_dir)
    if sensitive_reason:
        raise SandboxViolationError(sensitive_reason)

    if for_write:
        ext = resolved.suffix.lower()
        if ext in _BLOCKED_WRITE_EXTENSIONS:
            raise SandboxViolationError(
                f"安全黑名单拦截：restore_write_file 禁止写入可执行或脚本后缀 `{ext}`"
            )

    in_allowed = False
    for d in allowed_dirs:
        if not d or not d.strip():
            continue
        allowed_resolved = Path(d).expanduser().resolve(strict=False)
        try:
            if resolved == allowed_resolved or resolved.is_relative_to(allowed_resolved):
                in_allowed = True
                break
        except ValueError:
            continue

    if not in_allowed:
        raise SandboxViolationError(
            f"路径 `{resolved}` 不在 MCP 授权工作目录白名单内，已拒绝访问。"
        )
    return resolved


def _extract_document_text(file_path: Path) -> str:
    ext = file_path.suffix.lower()
    if ext == ".docx":
        text, _ = scan_docx(file_path)
        return text
    if ext == ".xlsx":
        text, _, _, _, _ = scan_xlsx_fast(file_path)
        return text
    if ext == ".pptx":
        text, _ = scan_pptx(file_path)
        return text
    if ext == ".pdf":
        text, _ = scan_pdf(file_path, enable_ocr=True)
        return text
    if ext in IMAGE_EXTENSIONS:
        text, _ = scan_image(file_path)
        return text
    return read_text_file(file_path)


MCP_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "mask_read_file",
        "description": (
            "在本地直接读取并解析 Word(.docx)/Excel(.xlsx)/PPT(.pptx)/PDF/图片/纯文本文件，"
            "完成脱敏后再把安全文本返回给大模型。原文绝不进入云端上下文，仅允许访问 MaskDesk 授权工作目录内的文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "本地文件绝对路径（必须在已授权目录白名单内）"},
                "project": {
                    "type": "string",
                    "description": "可选：项目名称、项目 ID 或 '__ephemeral__'（默认使用当前代理绑定项目）",
                },
                "firewall_mode": {
                    "type": "string",
                    "enum": ["smart", "strict"],
                    "description": "可选：smart（智能平衡）或 strict（精准词库）",
                },
                "preserve_macro_location": {
                    "type": "boolean",
                    "description": "可选：是否保留省市级宏观地名背景（默认继承设置）",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "可选：返回最大字符数（默认 60000）",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "restore_write_file",
        "description": (
            "将大模型撰写的包含 [公司_01] 等脱敏代号的报告/底稿内容，在本地还原为真实名称后直接写入磁盘。"
            "云端模型全程不接触真名，而本地产出文件为完整真名成品。默认写入 `_restored` 新文件且禁止写可执行后缀。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目标输出文件绝对路径（必须在授权工作目录内）"},
                "masked_content": {"type": "string", "description": "含脱敏代号的文本/Markdown 内容"},
                "project": {"type": "string", "description": "可选：项目名称、项目 ID 或 '__ephemeral__'"},
                "allow_overwrite": {
                    "type": "boolean",
                    "description": "可选：是否允许直接覆盖目标路径（默认 false，自动另存为 *_restored.*）",
                },
            },
            "required": ["path", "masked_content"],
        },
    },
    {
        "name": "mask_text",
        "description": "使用指定项目的本地隐私防火墙脱敏一段纯文本，返回可逆脱敏代号文本。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "待脱敏原文"},
                "project": {"type": "string", "description": "可选：项目名称、项目 ID 或 '__ephemeral__'"},
                "firewall_mode": {"type": "string", "enum": ["smart", "strict"]},
                "preserve_macro_location": {"type": "boolean"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "restore_text",
        "description": (
            "在本地还原含脱敏代号的文本。注意：若您正在与云端模型对话，请优先使用 restore_write_file 直接将还原成品写回本地文件，"
            "避免调用本工具将还原后的真名回传给云端上下文。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "含脱敏代号的文本"},
                "project": {"type": "string", "description": "可选：项目名称、项目 ID 或 '__ephemeral__'"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "list_projects",
        "description": "列出本地可用的 MaskDesk 项目工作区元信息（仅返回项目 ID、名称与实体数量，严禁暴露任何明文敏感词映射）。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


class MaskDeskMcpHandler:
    """Stateless JSON-RPC 2.0 MCP tool router backed by MaskDesk FirewallEngine & Sandbox."""

    def __init__(
        self,
        store: WorkspaceStore,
        firewall: FirewallEngine,
        audit_log: ProxyAuditLog,
        get_config: Callable[[], GatewayConfig],
        resolve_project_id: Callable[[Optional[str]], Tuple[str, str]],
    ) -> None:
        self.store = store
        self.firewall = firewall
        self.audit_log = audit_log
        self._get_config = get_config
        self._resolve_project_id = resolve_project_id
        self._vault_dir = store.db_path.resolve().parent

    def handle_jsonrpc(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        params = payload.get("params") or {}

        if method == "notifications/initialized" or (req_id is None and method.startswith("notifications/")):
            return None

        if method == "initialize":
            client_proto = params.get("protocolVersion") or "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "maskdesk-privacy-mcp", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            cfg = self._get_config()
            tools = [
                t
                for t in MCP_TOOLS_SCHEMA
                if cfg.mcp_allow_restore_text or t["name"] != "restore_text"
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return self._error(req_id, -32602, "Tool arguments must be a JSON object")
            result_obj, is_error = self._execute_tool(tool_name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result_obj, ensure_ascii=False)}],
                    "isError": is_error,
                },
            }

        return self._error(req_id, -32601, f"Unsupported MCP method: {method}")

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    def _execute_tool(self, tool_name: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        t0 = time.perf_counter()
        cfg = self._get_config()

        if not cfg.mcp_enabled:
            return {"error": "MaskDesk MCP Server 当前未启用，请在「隐私代理 & MCP」页开启。"}, True

        try:
            if tool_name == "list_projects":
                projects = self.store.list_projects()
                eph = self.firewall.ephemeral.stats()
                items = [
                    {
                        "id": EPHEMERAL_PROJECT_ID,
                        "name": EPHEMERAL_PROJECT_NAME,
                        "entity_count": eph["entity_count"],
                        "ephemeral": True,
                    }
                ]
                for idx, p in enumerate(projects, start=1):
                    items.append(
                        {
                            "id": p.id,
                            "name": p.name if cfg.mcp_expose_project_names else f"项目_{idx:02d}",
                            "entity_count": p.entity_count,
                            "ephemeral": False,
                        }
                    )
                self.audit_log.record(
                    protocol="mcp",
                    upstream_id="mcp",
                    model="list_projects",
                    project_id=cfg.default_project_id,
                    project_name=self._resolve_project_id(cfg.default_project_id)[1],
                    status="proxied",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=(
                        f"返回 {len(items)} 个项目元信息（已匿名化项目名称，零明文暴露）"
                        if not cfg.mcp_expose_project_names
                        else f"返回 {len(items)} 个项目元信息"
                    ),
                )
                return {"projects": items, "default_project_id": cfg.default_project_id}, False

            pid, pname = self._resolve_project_id(args.get("project"))
            fw_mode_raw = args.get("firewall_mode") or cfg.firewall_mode.value
            fw_mode = FirewallMode.STRICT if fw_mode_raw == "strict" else FirewallMode.SMART
            preserve_macro = (
                bool(args["preserve_macro_location"])
                if "preserve_macro_location" in args
                else cfg.preserve_macro_location
            )

            if tool_name == "mask_read_file":
                raw_path = str(args.get("path") or "")
                safe_path = validate_sandbox_path(
                    raw_path,
                    cfg.mcp_allowed_dirs,
                    for_write=False,
                    vault_dir=self._vault_dir,
                )
                if not safe_path.exists() or not safe_path.is_file():
                    raise FileNotFoundError(f"文件不存在：{safe_path}")
                file_size = safe_path.stat().st_size
                if file_size > 25 * 1024 * 1024:
                    raise SandboxViolationError(
                        f"文件体积过大（{file_size / 1024 / 1024:.1f} MB > 25 MB 上限），已拒绝通过 MCP 直接读取以防内存溢出。"
                    )
                raw_text = _extract_document_text(safe_path)
                res = self.firewall.silent_mask(
                    project_id=pid,
                    text=raw_text,
                    firewall_mode=fw_mode,
                    preserve_macro_location=preserve_macro,
                    mode=MaskMode.REVERSIBLE,
                )
                max_chars = int(args.get("max_chars") or 60000)
                out_text = res.masked_text
                truncated = False
                if len(out_text) > max_chars:
                    out_text = out_text[:max_chars] + f"\n\n[...已截断，原脱敏全文共 {len(res.masked_text)} 字符]"
                    truncated = True

                notices = [
                    MaskedEntityNotice(text=m.canonical_text, token=m.token, category=m.category.value)
                    for m in res.applied_mappings
                ]
                self.audit_log.record(
                    protocol="mcp",
                    upstream_id="mcp",
                    model="mask_read_file",
                    project_id=pid,
                    project_name=pname,
                    status="proxied",
                    masked_count=res.replaced_count,
                    masked_entities=notices,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"安全读取 {safe_path.name}（脱敏 {res.replaced_count} 处）",
                )
                return {
                    "file": safe_path.name,
                    "project_id": pid,
                    "project_name": pname,
                    "replaced_count": res.replaced_count,
                    "truncated": truncated,
                    "masked_content": out_text,
                }, False

            if tool_name == "restore_write_file":
                raw_path = str(args.get("path") or "")
                masked_content = str(args.get("masked_content") or "")
                allow_overwrite = bool(args.get("allow_overwrite", False))
                safe_target = validate_sandbox_path(
                    raw_path,
                    cfg.mcp_allowed_dirs,
                    for_write=True,
                    vault_dir=self._vault_dir,
                )
                out_path = safe_target
                if not allow_overwrite and out_path.exists():
                    out_path = safe_target.with_name(f"{safe_target.stem}_restored{safe_target.suffix}")
                elif not allow_overwrite and not safe_target.stem.endswith("_restored"):
                    out_path = safe_target.with_name(f"{safe_target.stem}_restored{safe_target.suffix}")

                # Re-validate final output path after suffix adjustment
                out_path = validate_sandbox_path(
                    str(out_path),
                    cfg.mcp_allowed_dirs,
                    for_write=True,
                    vault_dir=self._vault_dir,
                )
                res = self.firewall.restore(project_id=pid, text=masked_content)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                write_text_file(out_path, res.restored_text)
                self.audit_log.record(
                    protocol="mcp",
                    upstream_id="mcp",
                    model="restore_write_file",
                    project_id=pid,
                    project_name=pname,
                    status="proxied",
                    restored_count=res.replaced_count,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"本地还原写盘 {out_path.name}（还原 {res.replaced_count} 处）",
                )
                return {
                    "output_path": str(out_path),
                    "project_id": pid,
                    "project_name": pname,
                    "restored_count": res.replaced_count,
                    "unmatched_tokens": res.unmatched_tokens,
                }, False

            if tool_name == "mask_text":
                text = str(args.get("text") or "")
                res = self.firewall.silent_mask(
                    project_id=pid,
                    text=text,
                    firewall_mode=fw_mode,
                    preserve_macro_location=preserve_macro,
                    mode=MaskMode.REVERSIBLE,
                )
                notices = [
                    MaskedEntityNotice(text=m.canonical_text, token=m.token, category=m.category.value)
                    for m in res.applied_mappings
                ]
                self.audit_log.record(
                    protocol="mcp",
                    upstream_id="mcp",
                    model="mask_text",
                    project_id=pid,
                    project_name=pname,
                    status="proxied",
                    masked_count=res.replaced_count,
                    masked_entities=notices,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"脱敏文本片段（{res.replaced_count} 处）",
                )
                return {
                    "project_id": pid,
                    "project_name": pname,
                    "replaced_count": res.replaced_count,
                    "masked_text": res.masked_text,
                }, False

            if tool_name == "restore_text":
                if not cfg.mcp_allow_restore_text:
                    raise SandboxViolationError(
                        "安全策略已拦截 restore_text：为防止间接提示词注入反套加密库真名，默认禁止向模型上下文返回还原明文。"
                        "请改用 restore_write_file 直接在本地还原写盘；若使用纯本地离线模型，可在「隐私代理 & MCP」设置中手动开启。"
                    )
                text = str(args.get("text") or "")
                res = self.firewall.restore(project_id=pid, text=text)
                self.audit_log.record(
                    protocol="mcp",
                    upstream_id="mcp",
                    model="restore_text",
                    project_id=pid,
                    project_name=pname,
                    status="proxied",
                    restored_count=res.replaced_count,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"还原文本片段（{res.replaced_count} 处）",
                )
                return {
                    "project_id": pid,
                    "project_name": pname,
                    "replaced_count": res.replaced_count,
                    "unmatched_tokens": res.unmatched_tokens,
                    "restored_text": res.restored_text,
                }, False

            return {"error": f"未知 MCP 工具：{tool_name}"}, True

        except SandboxViolationError as exc:
            self.audit_log.record(
                protocol="mcp",
                upstream_id="mcp",
                model=tool_name,
                project_id=cfg.default_project_id,
                project_name=self._resolve_project_id(cfg.default_project_id)[1],
                status="blocked_sandbox",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=str(exc),
            )
            return {"error": str(exc)}, True
        except Exception as exc:
            self.audit_log.record(
                protocol="mcp",
                upstream_id="mcp",
                model=tool_name,
                project_id=cfg.default_project_id,
                project_name=self._resolve_project_id(cfg.default_project_id)[1],
                status="error",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=str(exc),
            )
            return {"error": str(exc)}, True
