from __future__ import annotations

import asyncio
import json
import re
import socket
import threading
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from maskdesk.detectors.firewall_policy import FirewallEngine
from maskdesk.models import EntityMapping, MaskMode
from maskdesk.proxy.audit import (
    DEFAULT_UPSTREAM_PRESETS,
    GatewayConfig,
    MaskedEntityNotice,
    ProxyAuditLog,
)
from maskdesk.proxy.mcp_server import MaskDeskMcpHandler
from maskdesk.proxy.stream_restore import StreamingTokenRestorer, restore_text_lenient
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EPHEMERAL_PROJECT_NAME
from maskdesk.storage.workspace import WorkspaceStore
from maskdesk.transforms.masking import apply_replacements_to_text, build_replacement_pairs

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}
_ALLOWED_GET_TAIL_RE = re.compile(r"^models(?:/[A-Za-z0-9._:\-@]+)?$")
_ALLOWED_ORIGIN_RE = re.compile(
    r"^(?:https?://(?:127\.0\.0\.1|localhost)(?::\d+)?|tauri://localhost)$", re.IGNORECASE
)

_MULTIMODAL_BLOCK_TYPES = {
    "image_url",
    "image",
    "input_image",
    "document",
    "input_file",
    "file",
    "audio",
    "input_audio",
}

_FORWARD_HEADER_ALLOWLIST = (
    "authorization",
    "x-api-key",
    "anthropic-version",
    "anthropic-beta",
    "openai-organization",
    "openai-project",
    "http-referer",
    "x-title",
)

_MULTIMODAL_BLOCK_MSG = (
    "MaskDesk 隐私防火墙已拦截：检测到未脱敏的图片或文件附件。"
    "请先通过 MaskDesk 文档/图片脱敏后再发送，或在「隐私代理 & MCP」设置中显式开启「允许图片直通」。"
)


def _extract_hostname(host_header: str) -> str:
    h = host_header.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    return h.split(":", 1)[0]


def contains_multimodal_payload(body: Any) -> bool:
    """Recursively inspect OpenAI / Anthropic request payload for image/document/audio blocks."""
    if isinstance(body, dict):
        btype = str(body.get("type") or "").lower()
        if btype in _MULTIMODAL_BLOCK_TYPES:
            return True
        if "image_url" in body and body["image_url"]:
            return True
        src = body.get("source")
        if isinstance(src, dict):
            mtype = str(src.get("media_type") or "").lower()
            if mtype.startswith(("image/", "audio/", "video/")) or mtype == "application/pdf":
                return True
        for val in body.values():
            if contains_multimodal_payload(val):
                return True
    elif isinstance(body, list):
        for item in body:
            if contains_multimodal_payload(item):
                return True
    return False


def _collect_strings_from_json(value: Any, out: List[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.append(value)
    elif isinstance(value, list):
        for item in value:
            _collect_strings_from_json(item, out)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_strings_from_json(v, out)


def _apply_pairs_to_json(value: Any, pairs: Sequence[Tuple[str, str]]) -> Tuple[Any, int]:
    if isinstance(value, str):
        return apply_replacements_to_text(value, pairs)
    if isinstance(value, list):
        total = 0
        out = []
        for item in value:
            new_item, cnt = _apply_pairs_to_json(item, pairs)
            total += cnt
            out.append(new_item)
        return out, total
    if isinstance(value, dict):
        total = 0
        out_d = {}
        for k, v in value.items():
            new_v, cnt = _apply_pairs_to_json(v, pairs)
            total += cnt
            out_d[k] = new_v
        return out_d, total
    return value, 0


def _restore_json_strings(value: Any, mappings: Sequence[EntityMapping]) -> Tuple[Any, int]:
    if isinstance(value, str):
        return restore_text_lenient(value, mappings)
    if isinstance(value, list):
        total = 0
        out = []
        for item in value:
            new_item, cnt = _restore_json_strings(item, mappings)
            total += cnt
            out.append(new_item)
        return out, total
    if isinstance(value, dict):
        total = 0
        out_d = {}
        for k, v in value.items():
            new_v, cnt = _restore_json_strings(v, mappings)
            total += cnt
            out_d[k] = new_v
        return out_d, total
    return value, 0


def _collect_request_texts(body: Dict[str, Any], protocol: str) -> List[str]:
    texts: List[str] = []

    def _visit_content(content: Any) -> None:
        if isinstance(content, str):
            if content.strip():
                texts.append(content)
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "")
                if btype in ("text", "input_text", "output_text") and isinstance(block.get("text"), str):
                    texts.append(block["text"])
                elif btype == "tool_result":
                    _visit_content(block.get("content"))
                elif btype == "tool_use" and isinstance(block.get("input"), (dict, list)):
                    _collect_strings_from_json(block["input"], texts)

    # Anthropic top-level system / OpenAI Responses instructions
    if isinstance(body.get("system"), (str, list)):
        _visit_content(body["system"])
    if isinstance(body.get("instructions"), str):
        texts.append(body["instructions"])

    # OpenAI Chat & Anthropic messages
    if isinstance(body.get("messages"), list):
        for msg in body["messages"]:
            if not isinstance(msg, dict):
                continue
            _visit_content(msg.get("content"))
            # OpenAI tool_calls[].function.arguments (JSON string)
            if isinstance(msg.get("tool_calls"), list):
                for tc in msg["tool_calls"]:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        try:
                            parsed = json.loads(fn["arguments"])
                            _collect_strings_from_json(parsed, texts)
                        except Exception:
                            texts.append(fn["arguments"])

    # OpenAI Responses `input` & Embeddings `input`
    if protocol in ("openai_responses", "openai_embeddings") and "input" in body:
        inp = body["input"]
        if isinstance(inp, str):
            texts.append(inp)
        elif isinstance(inp, list):
            for item in inp:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict):
                    _visit_content(item.get("content"))
                    if isinstance(item.get("output"), str):
                        texts.append(item["output"])
                    if item.get("type") == "function_call" and isinstance(item.get("arguments"), str):
                        try:
                            _collect_strings_from_json(json.loads(item["arguments"]), texts)
                        except Exception:
                            texts.append(item["arguments"])

    return texts


def _mask_request_payload(
    body: Dict[str, Any],
    protocol: str,
    pairs: Sequence[Tuple[str, str]],
) -> Tuple[Dict[str, Any], int]:
    """Apply masking pairs to all user/system/tool text leaves without breaking JSON structure."""
    if not pairs:
        return body, 0

    cloned = json.loads(json.dumps(body, ensure_ascii=False))
    total = 0

    def _mask_content(content: Any) -> Any:
        nonlocal total
        if isinstance(content, str):
            new_s, cnt = apply_replacements_to_text(content, pairs)
            total += cnt
            return new_s
        if isinstance(content, list):
            new_list = []
            for block in content:
                if not isinstance(block, dict):
                    new_list.append(block)
                    continue
                btype = str(block.get("type") or "")
                if btype in ("text", "input_text", "output_text") and isinstance(block.get("text"), str):
                    new_s, cnt = apply_replacements_to_text(block["text"], pairs)
                    total += cnt
                    block["text"] = new_s
                elif btype == "tool_result" and "content" in block:
                    block["content"] = _mask_content(block["content"])
                elif btype == "tool_use" and isinstance(block.get("input"), (dict, list)):
                    new_in, cnt = _apply_pairs_to_json(block["input"], pairs)
                    total += cnt
                    block["input"] = new_in
                new_list.append(block)
            return new_list
        return content

    if "system" in cloned and isinstance(cloned["system"], (str, list)):
        cloned["system"] = _mask_content(cloned["system"])
    if isinstance(cloned.get("instructions"), str):
        cloned["instructions"], cnt = apply_replacements_to_text(cloned["instructions"], pairs)
        total += cnt

    if isinstance(cloned.get("messages"), list):
        for msg in cloned["messages"]:
            if not isinstance(msg, dict):
                continue
            if "content" in msg:
                msg["content"] = _mask_content(msg["content"])
            if isinstance(msg.get("tool_calls"), list):
                for tc in msg["tool_calls"]:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        try:
                            parsed = json.loads(fn["arguments"])
                            masked_obj, cnt = _apply_pairs_to_json(parsed, pairs)
                            total += cnt
                            fn["arguments"] = json.dumps(masked_obj, ensure_ascii=False)
                        except Exception:
                            new_s, cnt = apply_replacements_to_text(fn["arguments"], pairs)
                            total += cnt
                            fn["arguments"] = new_s

    if protocol in ("openai_responses", "openai_embeddings") and "input" in cloned:
        inp = cloned["input"]
        if isinstance(inp, str):
            cloned["input"], cnt = apply_replacements_to_text(inp, pairs)
            total += cnt
        elif isinstance(inp, list):
            new_inp = []
            for item in inp:
                if isinstance(item, str):
                    new_s, cnt = apply_replacements_to_text(item, pairs)
                    total += cnt
                    new_inp.append(new_s)
                elif isinstance(item, dict):
                    if "content" in item:
                        item["content"] = _mask_content(item["content"])
                    if isinstance(item.get("output"), str):
                        item["output"], cnt = apply_replacements_to_text(item["output"], pairs)
                        total += cnt
                    if item.get("type") == "function_call" and isinstance(item.get("arguments"), str):
                        try:
                            parsed = json.loads(item["arguments"])
                            masked_obj, cnt = _apply_pairs_to_json(parsed, pairs)
                            total += cnt
                            item["arguments"] = json.dumps(masked_obj, ensure_ascii=False)
                        except Exception:
                            item["arguments"], cnt = apply_replacements_to_text(item["arguments"], pairs)
                            total += cnt
                    new_inp.append(item)
                else:
                    new_inp.append(item)
            cloned["input"] = new_inp

    return cloned, total


def _restore_json_response(
    data: Any, protocol: str, mappings: Sequence[EntityMapping]
) -> Tuple[Any, int]:
    if not isinstance(data, dict) or not mappings:
        return data, 0

    total = 0
    if protocol == "openai":
        for ch in data.get("choices") or []:
            if not isinstance(ch, dict):
                continue
            msg = ch.get("message")
            if isinstance(msg, dict):
                for field in ("content", "reasoning_content"):
                    if isinstance(msg.get(field), str):
                        msg[field], cnt = restore_text_lenient(msg[field], mappings)
                        total += cnt
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        try:
                            parsed = json.loads(fn["arguments"])
                            restored_obj, cnt = _restore_json_strings(parsed, mappings)
                            total += cnt
                            fn["arguments"] = json.dumps(restored_obj, ensure_ascii=False)
                        except Exception:
                            fn["arguments"], cnt = restore_text_lenient(fn["arguments"], mappings)
                            total += cnt
    elif protocol == "openai_responses":
        if isinstance(data.get("output_text"), str):
            data["output_text"], cnt = restore_text_lenient(data["output_text"], mappings)
            total += cnt
        for item in data.get("output") or []:
            if not isinstance(item, dict):
                continue
            for block in item.get("content") or []:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    block["text"], cnt = restore_text_lenient(block["text"], mappings)
                    total += cnt
            if item.get("type") == "function_call" and isinstance(item.get("arguments"), str):
                try:
                    parsed = json.loads(item["arguments"])
                    restored_obj, cnt = _restore_json_strings(parsed, mappings)
                    total += cnt
                    item["arguments"] = json.dumps(restored_obj, ensure_ascii=False)
                except Exception:
                    item["arguments"], cnt = restore_text_lenient(item["arguments"], mappings)
                    total += cnt
    elif protocol == "anthropic":
        for block in data.get("content") or []:
            if not isinstance(block, dict):
                continue
            for field in ("text", "thinking"):
                if isinstance(block.get(field), str):
                    block[field], cnt = restore_text_lenient(block[field], mappings)
                    total += cnt
            if block.get("type") == "tool_use" and isinstance(block.get("input"), (dict, list)):
                block["input"], cnt = _restore_json_strings(block["input"], mappings)
                total += cnt
    return data, total


def _build_upstream_url(base_url: str, v1_tail: str, query: str) -> str:
    base = base_url.rstrip("/")
    tail = v1_tail.lstrip("/")
    if base.endswith("/v1"):
        url = f"{base}/{tail}"
    else:
        url = f"{base}/v1/{tail}"
    if query:
        url = f"{url}?{query}"
    return url


def create_gateway_app(
    *,
    store: WorkspaceStore,
    firewall: FirewallEngine,
    audit_log: ProxyAuditLog,
    get_config: Callable[[], GatewayConfig],
) -> FastAPI:
    """Create the isolated local privacy gateway FastAPI app (OpenAI + Anthropic + MCP).

    SECURITY: This app NEVER mounts any management or plaintext entity endpoints.
    """
    gw = FastAPI(title="MaskDesk Local AI Privacy Gateway", docs_url=None, redoc_url=None, openapi_url=None)

    def _resolve_project_id(ref: Optional[str], *, strict: bool = False) -> Tuple[str, str]:
        cfg = get_config()
        explicit = bool(ref and unquote(ref).strip() and unquote(ref).strip().lower() not in ("default", "active"))
        target = unquote(ref).strip() if explicit else cfg.default_project_id
        if target in (EPHEMERAL_PROJECT_ID, "ephemeral", "temp", EPHEMERAL_PROJECT_NAME, "临时会话"):
            return EPHEMERAL_PROJECT_ID, EPHEMERAL_PROJECT_NAME

        projects = store.list_projects()
        for p in projects:
            if p.id == target or p.name == target:
                return p.id, p.name
        if strict and explicit:
            raise KeyError(
                f"MaskDesk 隐私防火墙已拦截：未找到指定项目「{target}」。"
                "为防止误退回空词库导致敏感信息泄露，已拒绝本次请求，请检查 URL 中的项目名称或 ID。"
            )
        # Fallback cleanly to ephemeral only when the saved default project was later deleted
        return EPHEMERAL_PROJECT_ID, EPHEMERAL_PROJECT_NAME

    mcp_handler = MaskDeskMcpHandler(
        store=store,
        firewall=firewall,
        audit_log=audit_log,
        get_config=get_config,
        resolve_project_id=_resolve_project_id,
    )

    @gw.middleware("http")
    async def _loopback_security_guard(request: Request, call_next):
        host_hdr = request.headers.get("host", "")
        hostname = _extract_hostname(host_hdr)
        if hostname and hostname not in _ALLOWED_HOSTS:
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"MaskDesk 隐私网关拒绝非法 Host 头：{hostname}"}},
            )
        origin = request.headers.get("origin")
        if origin and not _ALLOWED_ORIGIN_RE.match(origin.strip()):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"MaskDesk 隐私网关拒绝跨站浏览器来源：{origin}"}},
            )
        return await call_next(request)

    @gw.get("/health")
    async def gateway_health() -> dict:
        cfg = get_config()
        return {
            "status": "ok",
            "gateway": "maskdesk-privacy-proxy",
            "mcp_enabled": cfg.mcp_enabled,
        }

    @gw.post("/mcp")
    async def mcp_streamable_http(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}},
            )
        if isinstance(payload, list):
            responses = []
            for item in payload:
                if isinstance(item, dict):
                    resp = mcp_handler.handle_jsonrpc(item)
                    if resp is not None:
                        responses.append(resp)
            if not responses:
                return Response(status_code=202)
            return JSONResponse(content=responses)
        if not isinstance(payload, dict):
            return JSONResponse(
                status_code=400,
                content={"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
            )
        resp = mcp_handler.handle_jsonrpc(payload)
        if resp is None:
            return Response(status_code=202)
        return JSONResponse(content=resp)

    def _detect_protocol(tail: str) -> Optional[str]:
        norm = tail.strip("/").lower()
        if norm == "chat/completions":
            return "openai"
        if norm == "responses":
            return "openai_responses"
        if norm == "messages":
            return "anthropic"
        if norm == "embeddings":
            return "openai_embeddings"
        return None

    async def _proxy_request(
        request: Request,
        v1_tail: str,
        upstream_override: Optional[str] = None,
        project_override: Optional[str] = None,
    ) -> Response:
        t0 = time.perf_counter()
        cfg = get_config()

        upstream_ref = upstream_override or request.headers.get("x-maskdesk-upstream")
        project_ref = project_override or request.headers.get("x-maskdesk-project")
        upstream_id, upstream_base = cfg.resolve_upstream_url(upstream_ref)
        try:
            pid, pname = _resolve_project_id(project_ref, strict=bool(project_ref))
        except KeyError as exc:
            err_msg = exc.args[0] if exc.args else str(exc)
            audit_log.record(
                protocol="anthropic" if _detect_protocol(v1_tail) == "anthropic" else "openai",
                upstream_id=upstream_id,
                project_id=str(project_ref or ""),
                project_name=str(project_ref or "未知项目"),
                status="error",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=err_msg,
            )
            return JSONResponse(
                status_code=400,
                content={"error": {"message": err_msg, "type": "maskdesk_project_not_found"}},
            )

        # Forward only allowlisted auth/protocol headers; NEVER log or persist API keys
        fwd_headers: Dict[str, str] = {"content-type": "application/json"}
        for h in _FORWARD_HEADER_ALLOWLIST:
            val = request.headers.get(h)
            if val:
                fwd_headers[h] = val

        # Reject path traversal or control chars in v1_tail before building upstream URL
        clean_tail = v1_tail.strip("/")
        if ".." in clean_tail or "\\" in clean_tail or any(ord(c) < 32 for c in clean_tail):
            return JSONResponse(
                status_code=403,
                content={"error": {"message": "MaskDesk 隐私网关拒绝含路径穿越或非法字符的请求路径"}},
            )

        target_url = _build_upstream_url(upstream_base, clean_tail, request.url.query)

        # Restrict GET passthrough strictly to safe read-only model listing (/v1/models or /v1/models/<id>)
        if request.method == "GET":
            if not _ALLOWED_GET_TAIL_RE.fullmatch(clean_tail):
                deny_msg = f"MaskDesk 隐私防火墙拒绝未授权的 GET 端点 `/v1/{clean_tail}`（仅放行 `/v1/models` 只读查询）。"
                audit_log.record(
                    protocol="openai",
                    upstream_id=upstream_id,
                    project_id=pid,
                    project_name=pname,
                    status="blocked_sandbox",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=deny_msg,
                )
                return JSONResponse(
                    status_code=403,
                    content={"error": {"message": deny_msg, "type": "maskdesk_endpoint_blocked"}},
                )
            fwd_headers.pop("content-type", None)
            async with httpx.AsyncClient(timeout=30.0) as client:
                up = await client.get(target_url, headers=fwd_headers)
                return Response(
                    content=up.content,
                    status_code=up.status_code,
                    media_type=up.headers.get("content-type", "application/json"),
                )

        raw_bytes = await request.body()
        try:
            body = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return JSONResponse(status_code=400, content={"error": {"message": "请求体不是有效 JSON"}})

        protocol = _detect_protocol(v1_tail)
        model_name = str(body.get("model") or "")
        is_stream = bool(body.get("stream", False))

        # Red-team v0.8.1 Default-Deny: NEVER silently forward unknown POST endpoints unmasked!
        if protocol is None:
            deny_msg = (
                f"MaskDesk 隐私防火墙默认拒绝未受保护的 POST 端点 `/v1/{v1_tail}`，"
                "以防明文绕过脱敏直发云端。当前支持：/v1/chat/completions、/v1/responses、/v1/messages、/v1/embeddings。"
            )
            audit_log.record(
                protocol="openai",
                upstream_id=upstream_id,
                model=model_name,
                project_id=pid,
                project_name=pname,
                status="blocked_sandbox",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=deny_msg,
            )
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "message": deny_msg,
                        "type": "maskdesk_endpoint_blocked",
                        "code": "unsupported_endpoint",
                    }
                },
            )

        # Red-team Q1=A: Block unmasked image/file multimodal payloads by default
        if not cfg.allow_multimodal_passthrough and contains_multimodal_payload(body):
            audit_log.record(
                protocol="anthropic" if protocol == "anthropic" else "openai",
                upstream_id=upstream_id,
                model=model_name,
                project_id=pid,
                project_name=pname,
                status="blocked_multimodal",
                stream=is_stream,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=_MULTIMODAL_BLOCK_MSG,
            )
            if protocol == "anthropic":
                return JSONResponse(
                    status_code=400,
                    content={
                        "type": "error",
                        "error": {"type": "invalid_request_error", "message": _MULTIMODAL_BLOCK_MSG},
                    },
                )
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": _MULTIMODAL_BLOCK_MSG,
                        "type": "maskdesk_privacy_blocked",
                        "code": "multimodal_blocked",
                    }
                },
            )

        # Outbound privacy masking (single batched scan pass for consistency + speed)
        masked_count = 0
        notices: List[MaskedEntityNotice] = []
        outbound_body = body

        if protocol is not None:
            collected = _collect_request_texts(body, protocol)
            combined_text = "\n\n".join(collected)
            if combined_text.strip():
                scan_res = firewall.scan(
                    project_id=pid,
                    text=combined_text,
                    firewall_mode=cfg.firewall_mode,
                    preserve_macro_location=cfg.preserve_macro_location,
                )
                # Register newly discovered entities into project/ephemeral vault
                applied_mappings = firewall._register_findings(pid, scan_res.findings)
                # Combine ALL project entities so previously vaulted entities also replace cleanly
                all_entities = (
                    firewall.ephemeral.list_entities()
                    if pid == EPHEMERAL_PROJECT_ID
                    else store.list_entities(pid)
                )
                pairs = build_replacement_pairs(all_entities, MaskMode.REVERSIBLE)
                outbound_body, masked_count = _mask_request_payload(body, protocol, pairs)
                # Record entities actually matched in this request for real-time audit UI
                seen_tokens = set()
                for m in applied_mappings:
                    if m.token not in seen_tokens:
                        seen_tokens.add(m.token)
                        notices.append(
                            MaskedEntityNotice(
                                text=m.canonical_text,
                                token=m.token,
                                category=m.category.value,
                            )
                        )
            all_entities_for_restore = (
                firewall.ephemeral.list_entities()
                if pid == EPHEMERAL_PROJECT_ID
                else store.list_entities(pid)
            )
        else:
            all_entities_for_restore = []

        audit_proto = "anthropic" if protocol == "anthropic" else "openai"

        # Streaming SSE path (open upstream connection BEFORE returning StreamingResponse so 4xx/5xx status codes are preserved!)
        if is_stream and protocol in ("openai", "openai_responses", "anthropic"):
            stream_client = httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0))
            try:
                up_req = stream_client.build_request(
                    "POST",
                    target_url,
                    headers=fwd_headers,
                    json=outbound_body,
                )
                up_resp = await stream_client.send(up_req, stream=True)
            except httpx.HTTPError as exc:
                await stream_client.aclose()
                audit_log.record(
                    protocol=audit_proto,
                    upstream_id=upstream_id,
                    model=model_name,
                    project_id=pid,
                    project_name=pname,
                    status="error",
                    stream=True,
                    masked_count=masked_count,
                    masked_entities=notices,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"连接上游失败：{exc}",
                )
                return JSONResponse(
                    status_code=502,
                    content={"error": {"message": f"MaskDesk 代理连接上游 {upstream_base} 失败：{exc}"}},
                )

            if up_resp.status_code >= 400:
                err_bytes = await up_resp.aread()
                err_ct = up_resp.headers.get("content-type", "application/json")
                err_status = up_resp.status_code
                await up_resp.aclose()
                await stream_client.aclose()
                audit_log.record(
                    protocol=audit_proto,
                    upstream_id=upstream_id,
                    model=model_name,
                    project_id=pid,
                    project_name=pname,
                    status="error",
                    stream=True,
                    masked_count=masked_count,
                    masked_entities=notices,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"上游返回 HTTP {err_status}",
                )
                return Response(content=err_bytes, status_code=err_status, media_type=err_ct)

            audit_entry = audit_log.record(
                protocol=audit_proto,
                upstream_id=upstream_id,
                model=model_name,
                project_id=pid,
                project_name=pname,
                status="proxied",
                stream=True,
                masked_count=masked_count,
                masked_entities=notices,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail="流式透明代理中",
            )

            async def _sse_generator() -> AsyncIterator[bytes]:
                restorers: Dict[Tuple[Any, ...], StreamingTokenRestorer] = {}

                def _get_restorer(key: Tuple[Any, ...], *, json_escape: bool = False) -> StreamingTokenRestorer:
                    if key not in restorers:
                        restorers[key] = StreamingTokenRestorer(
                            all_entities_for_restore, json_string_escape=json_escape
                        )
                    return restorers[key]

                def _total_restored() -> int:
                    return sum(r.replaced_count for r in restorers.values())

                def _flush_synthetic_events() -> List[bytes]:
                    flushed_frames: List[bytes] = []
                    for key, r in restorers.items():
                        tail = r.flush()
                        if not tail:
                            continue
                        if protocol == "openai":
                            idx, field = key[0], key[1]
                            if field == "tool_call":
                                tc_idx = key[2]
                                frame = {
                                    "id": "maskdesk-flush",
                                    "object": "chat.completion.chunk",
                                    "choices": [
                                        {
                                            "index": idx,
                                            "delta": {
                                                "tool_calls": [
                                                    {"index": tc_idx, "function": {"arguments": tail}}
                                                ]
                                            },
                                            "finish_reason": None,
                                        }
                                    ],
                                }
                            else:
                                frame = {
                                    "id": "maskdesk-flush",
                                    "object": "chat.completion.chunk",
                                    "choices": [{"index": idx, "delta": {field: tail}, "finish_reason": None}],
                                }
                            flushed_frames.append(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode("utf-8"))
                        elif protocol == "openai_responses":
                            field = key[1]
                            if field == "fn_args":
                                frame = {"type": "response.function_call_arguments.delta", "delta": tail}
                            else:
                                frame = {"type": "response.output_text.delta", "delta": tail}
                            flushed_frames.append(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode("utf-8"))
                        elif protocol == "anthropic":
                            idx, field = key[0], key[1]
                            if field == "input_json":
                                delta_obj = {"type": "input_json_delta", "partial_json": tail}
                            elif field == "thinking":
                                delta_obj = {"type": "thinking_delta", "thinking": tail}
                            else:
                                delta_obj = {"type": "text_delta", "text": tail}
                            frame = {
                                "type": "content_block_delta",
                                "index": idx,
                                "delta": delta_obj,
                            }
                            flushed_frames.append(
                                f"event: content_block_delta\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n".encode("utf-8")
                            )
                    return flushed_frames

                pending_event_line: Optional[str] = None
                try:
                    async for line in up_resp.aiter_lines():
                        if not line:
                            if pending_event_line is not None:
                                yield (pending_event_line + "\n").encode("utf-8")
                                pending_event_line = None
                            yield b"\n"
                            continue
                        if line.startswith("event:"):
                            pending_event_line = line
                            continue
                        if not line.startswith("data:"):
                            if pending_event_line is not None:
                                yield (pending_event_line + "\n").encode("utf-8")
                                pending_event_line = None
                            yield (line + "\n").encode("utf-8")
                            continue

                        raw_data = line[5:].strip()
                        if raw_data == "[DONE]":
                            for f in _flush_synthetic_events():
                                yield f
                            if pending_event_line is not None:
                                yield (pending_event_line + "\n").encode("utf-8")
                                pending_event_line = None
                            yield b"data: [DONE]\n\n"
                            continue

                        try:
                            evt = json.loads(raw_data)
                        except Exception:
                            if pending_event_line is not None:
                                yield (pending_event_line + "\n").encode("utf-8")
                                pending_event_line = None
                            yield (line + "\n").encode("utf-8")
                            continue

                        pre_flush_frames: List[bytes] = []

                        if protocol == "openai" and isinstance(evt, dict):
                            for ch in evt.get("choices") or []:
                                if not isinstance(ch, dict):
                                    continue
                                idx = ch.get("index", 0)
                                delta = ch.get("delta")
                                if isinstance(delta, dict):
                                    for field in ("content", "reasoning_content"):
                                        if isinstance(delta.get(field), str) and delta[field]:
                                            delta[field] = _get_restorer((idx, field)).feed(delta[field])
                                    for tc in delta.get("tool_calls") or []:
                                        if not isinstance(tc, dict):
                                            continue
                                        tc_idx = tc.get("index", 0)
                                        fn = tc.get("function")
                                        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str) and fn["arguments"]:
                                            fn["arguments"] = _get_restorer(
                                                (idx, "tool_call", tc_idx), json_escape=True
                                            ).feed(fn["arguments"])
                                if ch.get("finish_reason") is not None:
                                    pre_flush_frames.extend(_flush_synthetic_events())
                        elif protocol == "openai_responses" and isinstance(evt, dict):
                            rtype = evt.get("type")
                            if rtype == "response.output_text.delta" and isinstance(evt.get("delta"), str):
                                evt["delta"] = _get_restorer((0, "text")).feed(evt["delta"])
                            elif rtype == "response.function_call_arguments.delta" and isinstance(evt.get("delta"), str):
                                item_key = evt.get("item_id") or evt.get("output_index", 0)
                                evt["delta"] = _get_restorer((item_key, "fn_args"), json_escape=True).feed(evt["delta"])
                            elif rtype == "response.output_text.done":
                                pre_flush_frames.extend(_flush_synthetic_events())
                                if isinstance(evt.get("text"), str):
                                    evt["text"], _ = restore_text_lenient(evt["text"], all_entities_for_restore)
                            elif rtype == "response.function_call_arguments.done":
                                pre_flush_frames.extend(_flush_synthetic_events())
                                if isinstance(evt.get("arguments"), str):
                                    try:
                                        parsed = json.loads(evt["arguments"])
                                        restored_obj, _ = _restore_json_strings(parsed, all_entities_for_restore)
                                        evt["arguments"] = json.dumps(restored_obj, ensure_ascii=False)
                                    except Exception:
                                        evt["arguments"], _ = restore_text_lenient(evt["arguments"], all_entities_for_restore)
                            elif rtype == "response.completed":
                                pre_flush_frames.extend(_flush_synthetic_events())
                                if isinstance(evt.get("response"), dict):
                                    evt["response"], _ = _restore_json_response(
                                        evt["response"], "openai_responses", all_entities_for_restore
                                    )
                        elif protocol == "anthropic" and isinstance(evt, dict):
                            etype = evt.get("type")
                            if etype == "content_block_delta":
                                idx = evt.get("index", 0)
                                delta = evt.get("delta")
                                if isinstance(delta, dict):
                                    dtype = delta.get("type")
                                    if dtype == "text_delta" and isinstance(delta.get("text"), str):
                                        delta["text"] = _get_restorer((idx, "text")).feed(delta["text"])
                                    elif dtype == "thinking_delta" and isinstance(delta.get("thinking"), str):
                                        delta["thinking"] = _get_restorer((idx, "thinking")).feed(delta["thinking"])
                                    elif dtype == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                                        delta["partial_json"] = _get_restorer(
                                            (idx, "input_json"), json_escape=True
                                        ).feed(delta["partial_json"])
                            elif etype in ("content_block_stop", "message_stop"):
                                pre_flush_frames.extend(_flush_synthetic_events())

                        # Emit any flushed delta frames BEFORE the buffered event: header of the stop/finish frame!
                        for f in pre_flush_frames:
                            yield f
                        if pending_event_line is not None:
                            yield (pending_event_line + "\n").encode("utf-8")
                            pending_event_line = None
                        yield f"data: {json.dumps(evt, ensure_ascii=False)}\n".encode("utf-8")

                    for f in _flush_synthetic_events():
                        yield f
                finally:
                    await up_resp.aclose()
                    await stream_client.aclose()
                    audit_log.update_restored(
                        audit_entry.id,
                        _total_restored(),
                        int((time.perf_counter() - t0) * 1000),
                    )

            return StreamingResponse(_sse_generator(), media_type="text/event-stream")

        # Non-streaming JSON request path
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0)) as client:
                up_resp = await client.post(target_url, headers=fwd_headers, json=outbound_body)
        except httpx.HTTPError as exc:
            audit_log.record(
                protocol=audit_proto,
                upstream_id=upstream_id,
                model=model_name,
                project_id=pid,
                project_name=pname,
                status="error",
                masked_count=masked_count,
                masked_entities=notices,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                detail=f"连接上游失败：{exc}",
            )
            return JSONResponse(
                status_code=502,
                content={"error": {"message": f"MaskDesk 代理连接上游 {upstream_base} 失败：{exc}"}},
            )

        restored_count = 0
        if up_resp.status_code < 400 and protocol is not None:
            try:
                resp_json = up_resp.json()
                resp_json, restored_count = _restore_json_response(
                    resp_json, protocol, all_entities_for_restore
                )
                audit_log.record(
                    protocol=audit_proto,
                    upstream_id=upstream_id,
                    model=model_name,
                    project_id=pid,
                    project_name=pname,
                    status="proxied",
                    stream=False,
                    masked_count=masked_count,
                    restored_count=restored_count,
                    masked_entities=notices,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    detail=f"出站脱敏 {masked_count} 处 · 入站还原 {restored_count} 处",
                )
                return JSONResponse(status_code=up_resp.status_code, content=resp_json)
            except Exception:
                pass

        audit_log.record(
            protocol=audit_proto,
            upstream_id=upstream_id,
            model=model_name,
            project_id=pid,
            project_name=pname,
            status="error" if up_resp.status_code >= 400 else "proxied",
            masked_count=masked_count,
            restored_count=restored_count,
            masked_entities=notices,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            detail=f"HTTP {up_resp.status_code}",
        )
        return Response(
            content=up_resp.content,
            status_code=up_resp.status_code,
            media_type=up_resp.headers.get("content-type", "application/json"),
        )

    @gw.api_route("/u/{upstream_id}/p/{project_ref}/v1/{v1_tail:path}", methods=["GET", "POST"])
    async def route_upstream_project(
        upstream_id: str, project_ref: str, v1_tail: str, request: Request
    ) -> Response:
        return await _proxy_request(
            request, v1_tail, upstream_override=upstream_id, project_override=project_ref
        )

    @gw.api_route("/p/{project_ref}/v1/{v1_tail:path}", methods=["GET", "POST"])
    async def route_project(project_ref: str, v1_tail: str, request: Request) -> Response:
        return await _proxy_request(request, v1_tail, project_override=project_ref)

    @gw.api_route("/u/{upstream_id}/v1/{v1_tail:path}", methods=["GET", "POST"])
    async def route_upstream(upstream_id: str, v1_tail: str, request: Request) -> Response:
        return await _proxy_request(request, v1_tail, upstream_override=upstream_id)

    @gw.api_route("/v1/{v1_tail:path}", methods=["GET", "POST"])
    async def route_default(v1_tail: str, request: Request) -> Response:
        return await _proxy_request(request, v1_tail)

    return gw


class LocalPrivacyGatewayManager:
    """Manages lifecycle, encrypted config persistence, and isolated loopback Uvicorn server for v0.8.0 Gateway."""

    _META_KEY = "gateway_config_enc"
    _META_AAD = b"maskdesk-gateway-config"

    def __init__(self, store: WorkspaceStore, firewall: FirewallEngine) -> None:
        self.store = store
        self.firewall = firewall
        self.audit_log = ProxyAuditLog(maxlen=200)
        self._lock = threading.RLock()
        self._config: GatewayConfig = self._load_config()
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self._running_port: Optional[int] = None
        self._last_error: Optional[str] = None

    def _load_config(self) -> GatewayConfig:
        enc = self.store._get_meta(self._META_KEY)
        if not enc:
            return GatewayConfig()
        try:
            raw = self.store._crypto.decrypt_str(enc, aad=self._META_AAD)
            return GatewayConfig(**json.loads(raw))
        except Exception:
            return GatewayConfig()

    def _save_config(self, cfg: GatewayConfig) -> None:
        enc = self.store._crypto.encrypt_str(
            cfg.model_dump_json(), aad=self._META_AAD
        )
        self.store._set_meta(self._META_KEY, enc)

    def get_config(self) -> GatewayConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def update_config(self, next_cfg: GatewayConfig) -> Dict[str, Any]:
        with self._lock:
            was_running = self.is_running()
            old_port = self._running_port

            # Probe new port BEFORE stopping an already-running gateway so port conflicts never kill live state!
            if next_cfg.enabled and (not was_running or old_port != next_cfg.port):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    try:
                        probe.bind(("127.0.0.1", next_cfg.port))
                    except OSError as exc:
                        self._last_error = (
                            f"本机端口 127.0.0.1:{next_cfg.port} 已被占用，保持原配置不变（{exc}）"
                        )
                        raise RuntimeError(self._last_error) from exc

            self._config = next_cfg.model_copy(deep=True)
            self._save_config(self._config)

        if next_cfg.enabled:
            if not was_running or old_port != next_cfg.port:
                self.stop()
                self.start()
        elif was_running:
            self.stop()
        return self.get_status()

    def is_running(self) -> bool:
        with self._lock:
            return (
                self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
                and bool(getattr(self._server, "started", False))
            )

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.get_status()
            port = self._config.port
            # Quick port availability check on 127.0.0.1
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError as exc:
                    self._last_error = f"本机端口 127.0.0.1:{port} 已被占用，请在设置中更换端口（{exc}）"
                    raise RuntimeError(self._last_error) from exc

            gw_app = create_gateway_app(
                store=self.store,
                firewall=self.firewall,
                audit_log=self.audit_log,
                get_config=self.get_config,
            )
            uv_cfg = uvicorn.Config(
                gw_app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
                lifespan="off",
            )
            server = uvicorn.Server(uv_cfg)
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            self._server = server
            self._running_port = port
            self._last_error = None
            self._config.enabled = True
            self._save_config(self._config)

            def _serve() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(server.serve())
                except Exception as exc:
                    self._last_error = str(exc)
                finally:
                    loop.close()

            th = threading.Thread(target=_serve, name="maskdesk-privacy-gateway", daemon=True)
            self._thread = th
            th.start()

        # Wait up to 3s for Uvicorn to finish binding
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.is_running():
                break
            time.sleep(0.05)
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            server = self._server
            th = self._thread
            self._server = None
            self._thread = None
            self._running_port = None
            self._config.enabled = False
            self._save_config(self._config)

        if server is not None:
            server.should_exit = True
        if th is not None and th.is_alive():
            th.join(timeout=2.5)
        return self.get_status()

    def test_upstream(
        self, upstream_id: Optional[str] = None, custom_url: Optional[str] = None
    ) -> Dict[str, Any]:
        """Explicit user-triggered upstream connectivity probe (never invoked automatically)."""
        cfg = self.get_config()
        resolved_id, resolved_base = cfg.resolve_upstream_url(upstream_id)
        if custom_url and custom_url.strip():
            resolved_base = custom_url.strip().rstrip("/")
        probe_url = _build_upstream_url(resolved_base, "models", "")
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=8.0, follow_redirects=False) as client:
                resp = client.get(probe_url)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            # 200 or 401/403 (needs API key) both prove the upstream endpoint is reachable!
            reachable = resp.status_code in (200, 401, 403, 404, 405)
            detail = (
                "上游连通正常（客户端填好 API Key 即可使用）"
                if reachable
                else f"上游返回异常状态码 HTTP {resp.status_code}"
            )
            return {
                "ok": reachable,
                "upstream_id": resolved_id,
                "url": probe_url,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "detail": detail,
            }
        except Exception as exc:
            return {
                "ok": False,
                "upstream_id": resolved_id,
                "url": probe_url,
                "status_code": 0,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "detail": f"无法连接上游：{exc}",
            }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            cfg = self._config.model_copy(deep=True)
            running = self.is_running()
            port = self._running_port or cfg.port
            base = f"http://127.0.0.1:{port}"
            return {
                "running": running,
                "host": "127.0.0.1",
                "port": port,
                "openai_base_url": f"{base}/v1",
                "anthropic_base_url": base,
                "mcp_http_url": f"{base}/mcp",
                "last_error": self._last_error,
                "config": cfg.model_dump(),
                "presets": [p.model_dump() for p in DEFAULT_UPSTREAM_PRESETS],
            }
