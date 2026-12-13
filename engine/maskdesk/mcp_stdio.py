from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

import httpx


def run_mcp_stdio_bridge(gateway_mcp_url: str = "http://127.0.0.1:18765/mcp") -> None:
    """Lightweight JSON-RPC 2.0 stdio bridge forwarding MCP requests to local MaskDesk Privacy Gateway.

    Allows Claude Desktop, Claude Code, Cursor, or any stdio-only MCP host to share
    the exact same live vault, ephemeral session, sandbox whitelist, and audit feed
    as the running MaskDesk desktop app.
    """
    client = httpx.Client(timeout=120.0)
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except Exception as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Invalid JSON input: {exc}"},
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            req_id: Optional[object] = payload.get("id") if isinstance(payload, dict) else None
            try:
                resp = client.post(
                    gateway_mcp_url,
                    json=payload,
                    headers={"Content-Type": "application/json"},
                )
                if resp.status_code == 202 or not resp.content.strip():
                    continue
                if resp.status_code >= 400:
                    err = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32000,
                            "message": f"MaskDesk MCP 网关返回 HTTP {resp.status_code}: {resp.text[:240]}",
                        },
                    }
                    sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
                    continue
                sys.stdout.write(resp.text.strip() + "\n")
                sys.stdout.flush()
            except httpx.HTTPError as exc:
                if req_id is None:
                    continue
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32001,
                        "message": (
                            f"无法连接本地 MaskDesk 隐私网关（{gateway_mcp_url}）。"
                            f"请先打开 MaskDesk 并在「隐私代理 & MCP」页开启本地网关。详细错误：{exc}"
                        ),
                    },
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="MaskDesk MCP stdio bridge")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:18765/mcp",
        help="Local MaskDesk MCP Streamable HTTP endpoint",
    )
    args = parser.parse_args()
    run_mcp_stdio_bridge(args.url)


if __name__ == "__main__":
    main()
