from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from maskdesk.api.server import create_app
from maskdesk.detectors.firewall_policy import FirewallEngine
from maskdesk.detectors.l1_rules import L1RuleDetector
from maskdesk.models import EntityCategory, EntityMapping
from maskdesk.proxy.audit import GatewayConfig, ProxyAuditLog
from maskdesk.proxy.gateway import LocalPrivacyGatewayManager, create_gateway_app
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EphemeralSessionStore
from maskdesk.storage.workspace import WorkspaceStore
from maskdesk.transforms.masking import restore_text


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _valid_luhn_card(prefix15: str) -> str:
    digits = [int(c) for c in prefix15]
    total = 0
    for idx, d in enumerate(digits[::-1]):
        if idx % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return prefix15 + str((10 - (total % 10)) % 10)


def _start_responses_upstream() -> Tuple[ThreadingHTTPServer, str, List[Dict[str, Any]]]:
    recorded: List[Dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            recorded.append({"method": "GET", "path": self.path})
            payload = json.dumps({"object": "list", "data": [{"id": "mock-model"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded.append({"method": "POST", "path": self.path, "body": body})

            if self.path.endswith("/v1/responses") and body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                events = [
                    {"type": "response.output_text.delta", "delta": "报告主体：["},
                    {"type": "response.output_text.delta", "delta": "公司_01]"},
                    {"type": "response.output_text.done", "text": "报告主体：[公司_01]"},
                    {
                        "type": "response.function_call_arguments.delta",
                        "item_id": "fc_1",
                        "delta": '{"client":"[公司',
                    },
                    {
                        "type": "response.function_call_arguments.delta",
                        "item_id": "fc_1",
                        "delta": '_01]"}',
                    },
                    {
                        "type": "response.function_call_arguments.done",
                        "item_id": "fc_1",
                        "arguments": '{"client":"[公司_01]"}',
                    },
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_1",
                            "output_text": "报告主体：[公司_01]",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [{"type": "output_text", "text": "报告主体：[公司_01]"}],
                                },
                                {
                                    "type": "function_call",
                                    "arguments": '{"client":"[公司_01]"}',
                                },
                            ],
                        },
                    },
                ]
                for ev in events:
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            resp = json.dumps({"id": "ok", "choices": [{"message": {"role": "assistant", "content": "收到 [公司_01]"}}]}, ensure_ascii=False).encode("utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    port = _free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}", recorded


def test_l1_formatted_phone_and_luhn_bank_card_detection() -> None:
    card = _valid_luhn_card("622202020001234")
    card_fmt = f"{card[:4]} {card[4:8]} {card[8:12]} {card[12:]}"
    bad_card_fmt = f"{card[:4]} {card[4:8]} {card[8:12]} {card[12:15]}{(int(card[-1]) + 1) % 10}"

    det = L1RuleDetector()
    text = (
        f"联系电话 138-1234-5678 与 139 8765 4321，"
        f"合法收款卡 {card_fmt}，非法测试号 {bad_card_fmt}。"
    )
    findings = det.scan(text)
    found = {f.canonical_text for f in findings}
    assert "138-1234-5678" in found
    assert "139 8765 4321" in found
    assert card_fmt in found
    assert bad_card_fmt not in found


def test_restore_text_handles_lenient_llm_bracket_drifts() -> None:
    mappings = [
        EntityMapping(
            id="m1",
            canonical_text="星河智算科技有限公司",
            category=EntityCategory.COMPANY,
            token="[公司_01]",
        ),
        EntityMapping(
            id="m2",
            canonical_text="陈明远",
            category=EntityCategory.PERSON,
            token="[人物_01]",
        ),
    ]
    llm_reply = "核查结果：精确[公司_01]，全角【公司_01】，空格[公司 01]，短横[人物-01]，未匹配[公司_99]。"
    res = restore_text(llm_reply, mappings)
    assert res.restored_text.count("星河智算科技有限公司") == 3
    assert "陈明远" in res.restored_text
    assert res.replaced_count == 4
    assert res.unmatched_tokens == ["[公司_99]"]


def test_proxy_get_allowlist_path_traversal_and_responses_sse_full_restoration(tmp_path: Path) -> None:
    srv, url, recorded = _start_responses_upstream()
    try:
        store = WorkspaceStore(db_path=tmp_path / "v9_gw.db")
        eph = EphemeralSessionStore()
        fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
        audit = ProxyAuditLog()
        cfg = GatewayConfig(
            enabled=True,
            active_upstream_id="custom",
            custom_upstream_urls={"custom": url},
            default_project_id=EPHEMERAL_PROJECT_ID,
        )
        gw_app = create_gateway_app(
            store=store,
            firewall=fw,
            audit_log=audit,
            get_config=lambda: cfg,
        )
        client = TestClient(gw_app)

        # 1) GET /v1/models allowed; arbitrary GET & path traversal blocked with 403
        assert client.get("/v1/models").status_code == 200
        assert client.get("/v1/files/secret-id/content").status_code == 403
        assert client.get("/v1/models/..%2F..%2Fbilling").status_code == 403

        # 2) OpenAI Responses SSE: outbound function_call.arguments masked + all done/completed/fn_args restored!
        r = client.post(
            "/v1/responses",
            json={
                "model": "gpt-4.1",
                "stream": True,
                "input": [
                    {"type": "message", "role": "user", "content": "请分析星河智算科技有限公司"},
                    {"type": "function_call", "arguments": '{"target": "星河智算科技有限公司"}'},
                ],
            },
        )
        assert r.status_code == 200
        sent = json.dumps(recorded[-1]["body"], ensure_ascii=False)
        assert "星河智算科技有限公司" not in sent
        assert "[公司_01]" in sent

        events = [
            json.loads(ln[5:].strip())
            for ln in r.text.splitlines()
            if ln.startswith("data:") and ln[5:].strip()
        ]
        by_type = {ev["type"]: ev for ev in events if isinstance(ev, dict) and "type" in ev}
        assert by_type["response.output_text.done"]["text"] == "报告主体：星河智算科技有限公司"
        assert json.loads(by_type["response.function_call_arguments.done"]["arguments"])["client"] == "星河智算科技有限公司"
        completed = by_type["response.completed"]["response"]
        assert completed["output_text"] == "报告主体：星河智算科技有限公司"
        assert completed["output"][0]["content"][0]["text"] == "报告主体：星河智算科技有限公司"
        assert json.loads(completed["output"][1]["arguments"])["client"] == "星河智算科技有限公司"

        # 3) Multi-turn stability: already-masked token [公司_01] is NEVER double-wrapped!
        r2 = client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4.1",
                "messages": [{"role": "user", "content": "继续补充 [公司_01] 的毛利率分析"}],
            },
        )
        assert r2.status_code == 200
        sent2 = json.dumps(recorded[-1]["body"], ensure_ascii=False)
        assert "[公司_01]" in sent2
        assert "[[公司_01]]" not in sent2
        assert "星河智算科技有限公司" in r2.json()["choices"][0]["message"]["content"]

        store.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_mcp_oversize_file_cap_and_atomic_port_switch_and_test_upstream(tmp_path: Path) -> None:
    srv, url, _ = _start_responses_upstream()
    try:
        vault_dir = tmp_path / "vault"
        vault_dir.mkdir()
        work_dir = tmp_path / "mcp_work"
        work_dir.mkdir()
        huge_file = work_dir / "huge.txt"
        # Create sparse/zeroed 26 MB file to verify 25 MB DoS guard
        with huge_file.open("wb") as fh:
            fh.seek(26 * 1024 * 1024)
            fh.write(b"x")

        store = WorkspaceStore(db_path=vault_dir / "v9_mgr.db")
        eph = EphemeralSessionStore()
        fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
        mgr = LocalPrivacyGatewayManager(store=store, firewall=fw)

        # Test upstream reachability probe (explicit user click)
        probe_ok = mgr.test_upstream(upstream_id="custom", custom_url=url)
        assert probe_ok["ok"] is True
        assert probe_ok["status_code"] == 200

        # Test atomic port switch failure preserves live server!
        live_port = _free_port()
        busy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        busy_sock.bind(("127.0.0.1", 0))
        busy_sock.listen(1)
        busy_port = int(busy_sock.getsockname()[1])

        try:
            cfg = mgr.get_config()
            cfg.port = live_port
            cfg.enabled = True
            cfg.mcp_allowed_dirs = [str(work_dir)]
            st = mgr.update_config(cfg)
            assert st["running"] is True

            # Attempt to switch to occupied port -> MUST fail without killing the live gateway!
            bad_cfg = mgr.get_config()
            bad_cfg.port = busy_port
            with pytest.raises(RuntimeError):
                mgr.update_config(bad_cfg)
            assert mgr.is_running() is True
            assert mgr.get_config().port == live_port

            # Verify MCP 25 MB oversize file cap via app
            gw_app = create_gateway_app(
                store=store,
                firewall=fw,
                audit_log=mgr.audit_log,
                get_config=mgr.get_config,
            )
            gw_client = TestClient(gw_app)
            rpc = gw_client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "mask_read_file", "arguments": {"path": str(huge_file)}},
                },
            ).json()["result"]
            assert rpc["isError"] is True
            assert "25 MB" in rpc["content"][0]["text"]
        finally:
            busy_sock.close()
            mgr.stop()
            store.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_management_api_test_upstream_endpoint(tmp_path: Path) -> None:
    srv, url, _ = _start_responses_upstream()
    try:
        app = create_app(db_path=tmp_path / "api_probe.db", model_dir=None, session_token="tok-v9")
        client = TestClient(app)
        resp = client.post(
            "/api/gateway/test-upstream",
            json={"upstream_id": "custom", "custom_url": url},
            headers={"X-MaskDesk-Token": "tok-v9"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["status_code"] == 200
    finally:
        srv.shutdown()
        srv.server_close()
