from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

import docx
import httpx
from fastapi.testclient import TestClient

from maskdesk.api.server import create_app
from maskdesk.detectors.firewall_policy import FirewallEngine
from maskdesk.models import EntityCategory, EntityMapping
from maskdesk.proxy.audit import GatewayConfig, ProxyAuditLog
from maskdesk.proxy.gateway import create_gateway_app
from maskdesk.proxy.stream_restore import StreamingTokenRestorer, restore_text_lenient
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EphemeralSessionStore
from maskdesk.storage.workspace import WorkspaceStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_mock_upstream() -> Tuple[ThreadingHTTPServer, str, List[Dict[str, Any]]]:
    """Start a real local mock OpenAI + Anthropic upstream server recording outbound traffic."""
    recorded: List[Dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw)
            recorded.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "x-api-key": self.headers.get("x-api-key"),
                    "body": body,
                }
            )

            # OpenAI Embeddings
            if self.path.endswith("/v1/embeddings"):
                resp = {"object": "list", "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}]}
                payload = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            # OpenAI Chat Completions
            if self.path.endswith("/v1/chat/completions"):
                if body.get("model") == "force-401":
                    err = json.dumps({"error": {"message": "Invalid API Key"}}).encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                if body.get("stream") and body.get("model") == "stream-tool-call":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    arg_chunks = ['{"company":"[', '公司', '_01]"}']
                    for piece in arg_chunks:
                        evt = {
                            "id": "chatcmpl-tc",
                            "object": "chat.completion.chunk",
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {"index": 0, "function": {"arguments": piece}}
                                        ]
                                    },
                                    "finish_reason": None,
                                }
                            ],
                        }
                        self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                    done_evt = {
                        "id": "chatcmpl-tc",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                    }
                    self.wfile.write(f"data: {json.dumps(done_evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    # Deliberately split [公司_01] across 4 separate SSE chunks + fuzzy 【公司 01】!
                    pieces = [
                        "审计结论：[",
                        "公司",
                        "_01",
                        "] 营收稳健，附注[1]显示【公司 01】电话为 ",
                        "[电话",
                        "_01]",
                        "。",
                    ]
                    for piece in pieces:
                        evt = {
                            "id": "chatcmpl-1",
                            "object": "chat.completion.chunk",
                            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                        }
                        self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                    done_evt = {
                        "id": "chatcmpl-1",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                    self.wfile.write(f"data: {json.dumps(done_evt)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    return

                resp = {
                    "id": "chatcmpl-nonstream",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "已收到 [公司_01] 资料，联系人电话 [电话_01]。",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_client",
                                            "arguments": json.dumps(
                                                {"company": "[公司_01]", "phone": "[电话_01]"},
                                                ensure_ascii=False,
                                            ),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "stop",
                        }
                    ],
                }
                payload = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            # Anthropic Messages
            if self.path.endswith("/v1/messages"):
                if body.get("stream") and body.get("model") == "claude-tool-stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    # Stream input_json_delta with split token AND a trailing '[' right before content_block_stop
                    deltas = [
                        {"type": "input_json_delta", "partial_json": '{"org":"['},
                        {"type": "input_json_delta", "partial_json": '公司_01]"}'},
                    ]
                    for d in deltas:
                        evt = {"type": "content_block_delta", "index": 0, "delta": d}
                        self.wfile.write(
                            f"event: content_block_delta\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8")
                        )
                    # Also test text block with incomplete bracket right before stop (tests SSE event/data alignment)
                    evt_tail = {
                        "type": "content_block_delta",
                        "index": 1,
                        "delta": {"type": "text_delta", "text": "保留["},
                    }
                    self.wfile.write(
                        f"event: content_block_delta\ndata: {json.dumps(evt_tail, ensure_ascii=False)}\n\n".encode("utf-8")
                    )
                    self.wfile.write(
                        f"event: content_block_stop\ndata: {json.dumps({'type': 'content_block_stop', 'index': 1})}\n\n".encode("utf-8")
                    )
                    self.wfile.write(
                        f"event: message_stop\ndata: {json.dumps({'type': 'message_stop'})}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    return
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = ["客户 ", "[", "公司_01", "] 符合条件。"]
                    for c in chunks:
                        evt = {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {"type": "text_delta", "text": c},
                        }
                        self.wfile.write(
                            f"event: content_block_delta\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8")
                        )
                    self.wfile.write(
                        f"event: message_stop\ndata: {json.dumps({'type': 'message_stop'})}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    return

                resp = {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "经核查，[公司_01] 无异常。"}],
                }
                payload = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            self.send_response(404)
            self.end_headers()

    port = _free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, f"http://127.0.0.1:{port}", recorded


def test_streaming_token_restorer_char_by_char_and_lenient_variants() -> None:
    mappings = [
        EntityMapping(
            id="e1",
            canonical_text="星河智算科技有限公司",
            category=EntityCategory.COMPANY,
            token="[公司_01]",
        ),
        EntityMapping(
            id="e2",
            canonical_text="陈明远",
            category=EntityCategory.PERSON,
            token="[人物_01]",
        ),
    ]
    sample = "分析[公司_01]、变体[公司 01]与【公司_01】，负责人[人物_01]，保留数组arr[0, 1]和注脚[1]。"
    restorer = StreamingTokenRestorer(mappings)
    out = []
    # Feed 1 character at a time to stress chunk boundaries maximally
    for ch in sample:
        out.append(restorer.feed(ch))
    out.append(restorer.flush())
    result = "".join(out)

    assert result.count("星河智算科技有限公司") == 3
    assert "陈明远" in result
    assert "arr[0, 1]" in result
    assert "注脚[1]" in result
    assert restorer.replaced_count == 4

    non_stream, cnt = restore_text_lenient("【公司 01】与[人物_01]", mappings)
    assert non_stream == "星河智算科技有限公司与陈明远"
    assert cnt == 2


def test_proxy_e2e_openai_anthropic_sse_and_security_guards(tmp_path: Path) -> None:
    upstream_srv, upstream_url, recorded = _start_mock_upstream()
    try:
        store = WorkspaceStore(db_path=tmp_path / "proxy_vault.db")
        eph = EphemeralSessionStore()
        fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
        audit = ProxyAuditLog()
        cfg = GatewayConfig(
            enabled=True,
            active_upstream_id="custom",
            custom_upstream_urls={"custom": upstream_url, "anthropic": upstream_url},
            default_project_id=EPHEMERAL_PROJECT_ID,
            allow_multimodal_passthrough=False,
        )
        gw_app = create_gateway_app(
            store=store,
            firewall=fw,
            audit_log=audit,
            get_config=lambda: cfg,
        )
        client = TestClient(gw_app)

        # 1) Domain isolation: management endpoints MUST NOT exist on gateway port
        assert client.get("/api/projects").status_code == 404

        # 2) DNS Rebinding Host guard & Cross-site Origin guard
        r_host = client.get("/health", headers={"Host": "evil.attacker.com:18765"})
        assert r_host.status_code == 403
        r_origin = client.get("/health", headers={"Origin": "https://evil.example"})
        assert r_origin.status_code == 403
        assert client.get("/health").status_code == 200

        # 3) Red-team Q1=A: Multimodal image payload MUST be blocked by default
        r_img = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "看看这张合同截图"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                        ],
                    }
                ],
            },
        )
        assert r_img.status_code == 400
        assert "隐私防火墙已拦截" in r_img.json()["error"]["message"]
        assert audit.list_entries()[0].status == "blocked_multimodal"
        assert len(recorded) == 0  # Upstream was NEVER contacted!

        # 4) OpenAI non-stream + tool_calls JSON preservation + API key pass-through (zero persistence)
        secret_api_key = "Bearer sk-super-secret-do-not-log"
        r_oa = client.post(
            "/v1/chat/completions",
            headers={"Authorization": secret_api_key},
            json={
                "model": "deepseek-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": "请分析星河智算科技有限公司的合同，电话 13812345678。",
                    }
                ],
            },
        )
        assert r_oa.status_code == 200
        # Verify upstream saw ONLY masked tokens, NEVER real entities!
        sent_to_cloud = json.dumps(recorded[-1]["body"], ensure_ascii=False)
        assert "星河智算科技有限公司" not in sent_to_cloud
        assert "13812345678" not in sent_to_cloud
        assert "[公司_01]" in sent_to_cloud
        assert "[电话_01]" in sent_to_cloud
        assert recorded[-1]["authorization"] == secret_api_key

        # Verify client received fully restored text + valid restored JSON tool_calls!
        oa_json = r_oa.json()
        msg = oa_json["choices"][0]["message"]
        assert "星河智算科技有限公司" in msg["content"]
        assert "13812345678" in msg["content"]
        tool_args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
        assert tool_args["company"] == "星河智算科技有限公司"
        assert tool_args["phone"] == "13812345678"

        # Verify API key is NEVER stored in audit log
        audit_dump = json.dumps([e.model_dump() for e in audit.list_entries()], ensure_ascii=False)
        assert "sk-super-secret-do-not-log" not in audit_dump

        # 5) OpenAI SSE streaming restoration across split chunks
        r_sse = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": True,
                "messages": [{"role": "user", "content": "继续分析星河智算科技有限公司，电话 13812345678"}],
            },
        )
        assert r_sse.status_code == 200
        combined_stream = []
        for ln in r_sse.text.splitlines():
            if ln.startswith("data:") and ln[5:].strip() != "[DONE]":
                ev = json.loads(ln[5:].strip())
                piece = ev["choices"][0]["delta"].get("content")
                if piece:
                    combined_stream.append(piece)
        full_sse_text = "".join(combined_stream)
        assert full_sse_text.count("星河智算科技有限公司") == 2
        assert "13812345678" in full_sse_text
        assert "附注[1]" in full_sse_text

        # 6) Anthropic /v1/messages SSE streaming via /u/anthropic route
        r_ant = client.post(
            "/u/anthropic/v1/messages",
            headers={"x-api-key": "sk-ant-test", "anthropic-version": "2023-06-01"},
            json={
                "model": "claude-sonnet-4-5",
                "stream": True,
                "messages": [{"role": "user", "content": "核查星河智算科技有限公司"}],
            },
        )
        assert r_ant.status_code == 200
        ant_parts = []
        for ln in r_ant.text.splitlines():
            if ln.startswith("data:"):
                ev = json.loads(ln[5:].strip())
                if ev.get("type") == "content_block_delta":
                    ant_parts.append(ev["delta"].get("text", ""))
        assert "".join(ant_parts) == "客户 星河智算科技有限公司 符合条件。"
        assert recorded[-1]["x-api-key"] == "sk-ant-test"
        store.close()
    finally:
        upstream_srv.shutdown()
        upstream_srv.server_close()


def test_mcp_zero_leak_read_write_and_sandbox_enforcement(tmp_path: Path) -> None:
    vault_dir = tmp_path / "vault"
    work_dir = tmp_path / "workspace"
    outside_dir = tmp_path / "outside"
    work_dir.mkdir()
    outside_dir.mkdir()

    # Create a real .docx inside allowed workspace
    sample_docx = work_dir / "contract.docx"
    d = docx.Document()
    d.add_paragraph("甲方：星河智算科技有限公司，联系电话：13988887777。")
    d.save(str(sample_docx))

    # Create forbidden sensitive files inside workspace to test hard blacklist
    ssh_dir = work_dir / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "id_rsa").write_text("PRIVATE KEY SECRET", encoding="utf-8")
    (work_dir / ".env").write_text("API_KEY=secret123", encoding="utf-8")
    (outside_dir / "secret.txt").write_text("外部文件", encoding="utf-8")

    store = WorkspaceStore(db_path=vault_dir / "maskdesk_vault.db")
    proj = store.create_project("尽调客户A")
    eph = EphemeralSessionStore()
    fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
    audit = ProxyAuditLog()
    cfg = GatewayConfig(
        enabled=True,
        default_project_id=proj.id,
        mcp_enabled=True,
        mcp_allowed_dirs=[str(work_dir)],
    )
    gw_app = create_gateway_app(
        store=store,
        firewall=fw,
        audit_log=audit,
        get_config=lambda: cfg,
    )
    client = TestClient(gw_app)

    def _rpc(method: str, params: dict | None = None, req_id: int = 1) -> dict:
        resp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        )
        assert resp.status_code == 200
        return resp.json()

    # 1) initialize & tools/list
    init_res = _rpc("initialize", {"protocolVersion": "2024-11-05"})
    assert init_res["result"]["serverInfo"]["name"] == "maskdesk-privacy-mcp"

    tools_res = _rpc("tools/list")
    tool_names = {t["name"] for t in tools_res["result"]["tools"]}
    # v0.8.1 default security: restore_text is hidden & blocked by default!
    assert tool_names == {
        "mask_read_file",
        "restore_write_file",
        "mask_text",
        "list_projects",
    }

    # Direct call to restore_text MUST be blocked by default
    blk_restore = _rpc(
        "tools/call",
        {"name": "restore_text", "arguments": {"text": "[公司_01]"}},
    )["result"]
    assert blk_restore["isError"] is True

    # 2) mask_read_file reads .docx locally and returns ONLY masked text
    read_res = _rpc(
        "tools/call",
        {"name": "mask_read_file", "arguments": {"path": str(sample_docx), "project": proj.id}},
    )["result"]
    assert read_res["isError"] is False
    read_data = json.loads(read_res["content"][0]["text"])
    assert "星河智算科技有限公司" not in read_data["masked_content"]
    assert "13988887777" not in read_data["masked_content"]
    assert "[公司_01]" in read_data["masked_content"]

    # 3) list_projects MUST NEVER leak plaintext entity names OR real client project names by default
    lp_res = _rpc("tools/call", {"name": "list_projects", "arguments": {}})["result"]
    assert lp_res["isError"] is False
    assert "星河智算科技有限公司" not in lp_res["content"][0]["text"]
    assert "尽调客户A" not in lp_res["content"][0]["text"]
    assert "项目_01" in lp_res["content"][0]["text"]

    # When explicitly enabled, list_projects exposes real names & restore_text works
    cfg.mcp_expose_project_names = True
    cfg.mcp_allow_restore_text = True
    assert "尽调客户A" in _rpc("tools/call", {"name": "list_projects", "arguments": {}})["result"]["content"][0]["text"]
    ok_restore = _rpc(
        "tools/call",
        {"name": "restore_text", "arguments": {"text": "[公司_01]", "project": proj.id}},
    )["result"]
    assert ok_restore["isError"] is False
    assert "星河智算科技有限公司" in ok_restore["content"][0]["text"]
    cfg.mcp_expose_project_names = False
    cfg.mcp_allow_restore_text = False

    # 4) restore_write_file restores real names directly to disk (cloud never saw them!)
    out_target = work_dir / "memo.md"
    write_res = _rpc(
        "tools/call",
        {
            "name": "restore_write_file",
            "arguments": {
                "path": str(out_target),
                "masked_content": "# 核查备忘\n主体：[公司_01]\n电话：[电话_01]",
                "project": proj.id,
            },
        },
    )["result"]
    assert write_res["isError"] is False
    write_data = json.loads(write_res["content"][0]["text"])
    restored_file = Path(write_data["output_path"])
    assert restored_file.name == "memo_restored.md"
    disk_content = restored_file.read_text(encoding="utf-8")
    assert "星河智算科技有限公司" in disk_content
    assert "13988887777" in disk_content

    # 5) Red-team sandbox block tests: outside dir, .ssh, .env, vault db, NTFS ADS, executable write
    for forbidden_read in (
        str(outside_dir / "secret.txt"),
        str(ssh_dir / "id_rsa"),
        str(work_dir / ".env"),
        str(vault_dir / "maskdesk_vault.db"),
        f"{work_dir}\\note.txt:hidden_stream",
    ):
        blk = _rpc(
            "tools/call",
            {"name": "mask_read_file", "arguments": {"path": forbidden_read}},
        )["result"]
        assert blk["isError"] is True, f"Expected sandbox block for {forbidden_read}"

    for forbidden_write in (
        str(work_dir / "evil.bat"),
        str(work_dir / "evil.ps1"),
        str(work_dir / "evil.exe"),
        str(outside_dir / "escape.txt"),
        f"{work_dir}\\memo.txt:evil.exe",
    ):
        blk = _rpc(
            "tools/call",
            {
                "name": "restore_write_file",
                "arguments": {"path": forbidden_write, "masked_content": "hello"},
            },
        )["result"]
        assert blk["isError"] is True, f"Expected sandbox block for write {forbidden_write}"

    store.close()


def test_v81_redteam_hardening_default_deny_sse_errors_tool_streams_and_strict_project(tmp_path: Path) -> None:
    upstream_srv, upstream_url, recorded = _start_mock_upstream()
    try:
        store = WorkspaceStore(db_path=tmp_path / "rt81.db")
        eph = EphemeralSessionStore()
        fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
        audit = ProxyAuditLog()
        cfg = GatewayConfig(
            enabled=True,
            active_upstream_id="custom",
            custom_upstream_urls={"custom": upstream_url, "anthropic": upstream_url},
            default_project_id=EPHEMERAL_PROJECT_ID,
        )
        gw_app = create_gateway_app(
            store=store,
            firewall=fw,
            audit_log=audit,
            get_config=lambda: cfg,
        )
        client = TestClient(gw_app)

        # 1) Default-Deny on unknown POST endpoints (never silently forward plaintext!)
        r_unk = client.post("/v1/completions", json={"model": "gpt", "prompt": "星河智算科技有限公司"})
        assert r_unk.status_code == 403
        assert len(recorded) == 0

        # 2) Explicit /p/<nonexistent>/v1 MUST return 400 (never silently fallback to empty ephemeral!)
        r_bad_proj = client.post(
            "/p/拼错的项目名/v1/chat/completions",
            json={"model": "deepseek-chat", "messages": [{"role": "user", "content": "星河智算科技有限公司"}]},
        )
        assert r_bad_proj.status_code == 400
        assert len(recorded) == 0

        # 3) /v1/embeddings explicitly masks input strings before sending upstream
        r_emb = client.post(
            "/v1/embeddings",
            json={"model": "text-embedding-3-small", "input": ["星河智算科技有限公司财务报告"]},
        )
        assert r_emb.status_code == 200
        sent_emb = json.dumps(recorded[-1]["body"], ensure_ascii=False)
        assert "星河智算科技有限公司" not in sent_emb
        assert "[公司_01]" in sent_emb

        # 4) Streaming upstream 401 MUST return real HTTP 401 (NOT HTTP 200!)
        r_401 = client.post(
            "/v1/chat/completions",
            json={"model": "force-401", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r_401.status_code == 401
        assert "Invalid API Key" in r_401.text

        # 5) OpenAI streaming delta.tool_calls[].function.arguments restores split token into valid JSON
        r_tc = client.post(
            "/v1/chat/completions",
            json={"model": "stream-tool-call", "stream": True, "messages": [{"role": "user", "content": "星河智算科技有限公司"}]},
        )
        assert r_tc.status_code == 200
        arg_parts = []
        for ln in r_tc.text.splitlines():
            if ln.startswith("data:") and ln[5:].strip() != "[DONE]":
                ev = json.loads(ln[5:].strip())
                for tc in ev["choices"][0].get("delta", {}).get("tool_calls") or []:
                    arg_parts.append(tc["function"]["arguments"])
        parsed_streamed_args = json.loads("".join(arg_parts))
        assert parsed_streamed_args["company"] == "星河智算科技有限公司"

        # 6) Anthropic streaming input_json_delta restores split token AND keeps event:/data: strictly paired!
        r_ant_tc = client.post(
            "/u/anthropic/v1/messages",
            json={"model": "claude-tool-stream", "stream": True, "messages": [{"role": "user", "content": "星河智算科技有限公司"}]},
        )
        assert r_ant_tc.status_code == 200
        # Verify EVERY `event:` line is immediately followed by a `data:` line (no dangling event headers!)
        lines = [ln for ln in r_ant_tc.text.splitlines() if ln.strip()]
        json_parts = []
        text_parts = []
        for idx_ln, ln in enumerate(lines):
            if ln.startswith("event:"):
                assert idx_ln + 1 < len(lines) and lines[idx_ln + 1].startswith("data:"), f"Dangling SSE event line: {ln}"
            elif ln.startswith("data:"):
                ev = json.loads(ln[5:].strip())
                if ev.get("type") == "content_block_delta":
                    d = ev["delta"]
                    if d.get("type") == "input_json_delta":
                        json_parts.append(d["partial_json"])
                    elif d.get("type") == "text_delta":
                        text_parts.append(d["text"])
        assert json.loads("".join(json_parts))["org"] == "星河智算科技有限公司"
        assert "".join(text_parts) == "保留["
        store.close()
    finally:
        upstream_srv.shutdown()
        upstream_srv.server_close()


def test_gateway_manager_live_start_stop_via_management_api(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "mgr.db", model_dir=None, session_token="tok-v8")
    client = TestClient(app)
    headers = {"X-MaskDesk-Token": "tok-v8"}

    st0 = client.get("/api/gateway/status", headers=headers).json()
    assert st0["running"] is False

    port = _free_port()
    cfg = dict(st0["config"])
    cfg["port"] = port
    cfg["enabled"] = True

    st1 = client.post("/api/gateway/config", json=cfg, headers=headers).json()
    assert st1["running"] is True
    assert st1["port"] == port

    try:
        # Hit the live isolated loopback server directly
        r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=5.0)
        assert r.status_code == 200
        assert r.json()["gateway"] == "maskdesk-privacy-proxy"
        # Management route MUST NOT be exposed on the gateway port
        assert httpx.get(f"http://127.0.0.1:{port}/api/projects", timeout=5.0).status_code == 404
    finally:
        st2 = client.post("/api/gateway/stop", headers=headers).json()
        assert st2["running"] is False
        time.sleep(0.1)
