from pathlib import Path

from fastapi.testclient import TestClient

from maskdesk.api.server import create_app
from maskdesk.detectors.l2_onnx_ner import decode_bio_spans
from maskdesk.detectors.l3_llm_audit import LLMAuditConfig, LLMAuditor, _parse_json_object
from maskdesk.models import EntityCategory


def test_l2_bio_decoder_extracts_verbatim_chinese_entities():
    text = "昨天林知行在杭州市西湖区拜访了云帆智造团队。"
    # Character-level tokens with offsets
    tokens = list(text)
    offsets = [(i, i + 1) for i in range(len(text))]
    labels = ["O"] * len(text)
    # 林知行 (2..5)
    labels[2], labels[3], labels[4] = "B-PER", "I-PER", "I-PER"
    # 杭州市西湖区 (6..12)
    labels[6] = "B-LOC"
    for i in range(7, 12):
        labels[i] = "I-LOC"
    # 云帆智造 (15..19)
    labels[15] = "B-ORG"
    for i in range(16, 19):
        labels[i] = "I-ORG"

    spans = decode_bio_spans(tokens, labels, offsets, text)
    assert ("林知行", EntityCategory.PERSON, 2, 5) in spans
    assert ("杭州市西湖区", EntityCategory.LOCATION, 6, 12) in spans
    assert ("云帆智造", EntityCategory.COMPANY, 15, 19) in spans


def test_l3_auditor_filters_hallucinations_and_parses_think_tags():
    raw = '<think>分析中...</think>```json\n{"findings": [{"text": "杭州核心大客户", "category": "CUSTOM", "reason": "隐含指代"}, {"text": "编造的不存在词", "category": "COMPANY", "reason": "幻觉"}]}\n```'
    parsed = _parse_json_object(raw)
    assert len(parsed["findings"]) == 2

    auditor = LLMAuditor(LLMAuditConfig())
    # Stub _call_chunk to test verbatim anti-hallucination filter offline
    auditor._call_chunk = lambda chunk: parsed  # type: ignore[method-assign]
    findings = auditor.scan("去年我们给杭州核心大客户提供了 8% 的年终返点。")
    texts = [f.text for f in findings]
    assert "杭州核心大客户" in texts
    assert "编造的不存在词" not in texts
    assert findings[0].note == "隐含指代"


def test_fastapi_local_server_end_to_end_with_token(tmp_path: Path):
    app = create_app(db_path=tmp_path / "api_vault.db", session_token="secret-tok")
    client = TestClient(app)

    # Health is public
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    # Protected route rejects missing token
    assert client.get("/api/projects").status_code == 401

    headers = {"X-MaskDesk-Token": "secret-tok"}
    p = client.post("/api/projects", json={"name": "接口测试项目"}, headers=headers)
    assert p.status_code == 200
    pid = p.json()["id"]

    sample_text = "甲方与杭州星河科技有限公司（联系人：陈明远，13812345678）签约，星河科技负责实施。"
    scan = client.post(
        f"/api/projects/{pid}/scan/text",
        json={"text": sample_text, "enable_l2": False, "enable_l3": False},
        headers=headers,
    )
    assert scan.status_code == 200
    findings = scan.json()["findings"]
    assert any(f["canonical_text"] == "杭州星河科技有限公司" for f in findings)

    masked = client.post(
        f"/api/projects/{pid}/mask/text",
        json={"text": sample_text, "findings": findings, "mode": "REVERSIBLE"},
        headers=headers,
    )
    assert masked.status_code == 200
    masked_text = masked.json()["masked_text"]
    assert "杭州星河科技有限公司" not in masked_text
    assert "星河科技" not in masked_text
    assert masked.json()["self_check"]["passed"] is True

    restored = client.post(
        f"/api/projects/{pid}/restore/text",
        json={"text": f"AI 总结：{masked_text}"},
        headers=headers,
    )
    assert restored.status_code == 200
    assert "杭州星河科技有限公司" in restored.json()["restored_text"]
    assert "陈明远" in restored.json()["restored_text"]
