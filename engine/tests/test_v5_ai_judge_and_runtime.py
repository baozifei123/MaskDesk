from __future__ import annotations

import json
import math
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from maskdesk.api.server import create_app
from maskdesk.detectors.l3_judge import (
    CalibratedJudge,
    extract_calibrated_abc_probs,
)
from maskdesk.detectors.l3_llm_audit import LLMAuditConfig, OllamaDetectionResult
from maskdesk.detectors.llama_runtime import LMStudioDetectionResult, ManagedLlamaManager
from maskdesk.models import DetectionSource, EntityCategory, JudgeVerdict, ScanFinding


def test_extract_calibrated_abc_probs_softmax_and_stability() -> None:
    entries = [
        {"token": "{", "logprob": -0.001, "top_logprobs": [{"token": "{", "logprob": -0.001}]},
        {
            "token": "A",
            "logprob": -0.05,
            "top_logprobs": [
                {"token": "A", "logprob": -0.05},
                {"token": "B", "logprob": -3.2},
                {"token": "C", "logprob": -4.5},
            ],
        },
    ]
    probs = extract_calibrated_abc_probs(entries)
    assert probs is not None
    assert probs["A"] > 0.94
    assert probs["B"] < 0.05
    assert math.isclose(probs["A"] + probs["B"] + probs["C"], 1.0, abs_tol=1e-3)
    assert extract_calibrated_abc_probs([]) is None


def test_calibrated_judge_skips_strong_rules_routes_three_zones_and_trims() -> None:
    findings = [
        ScanFinding(
            id="f1",
            text="13812345678",
            canonical_text="13812345678",
            category=EntityCategory.PHONE,
            source=DetectionSource.L1_REGEX,
            confidence=0.99,
            occurrences=2,
            sample_contexts=["电话：13812345678"],
        ),
        ScanFinding(
            id="f2",
            text="金额",
            canonical_text="金额",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L2_NER,
            confidence=0.68,
            occurrences=5,
            sample_contexts=["表头：序号 | 客户 | 金额"],
        ),
        ScanFinding(
            id="f3",
            text="星河科技",
            canonical_text="星河科技",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L1_BUSINESS,
            confidence=0.88,
            occurrences=3,
            sample_contexts=["甲方星河科技负责项目交付"],
        ),
        ScanFinding(
            id="f4",
            text="委托星河科技",
            canonical_text="委托星河科技",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L2_NER,
            confidence=0.72,
            occurrences=1,
            sample_contexts=["本公司委托星河科技进行研发"],
        ),
        ScanFinding(
            id="f5",
            text="天穹计划",
            canonical_text="天穹计划",
            category=EntityCategory.CUSTOM,
            source=DetectionSource.L2_NER,
            confidence=0.62,
            occurrences=1,
            sample_contexts=["关于天穹计划的阶段性汇报"],
        ),
    ]

    called_terms: list[str] = []

    def fake_post(self_client, url: str, json: dict = None, **kwargs):  # type: ignore[override]
        user_msg = json["messages"][-1]["content"]
        # Trim call
        if "原候选词：" in user_msg:
            return httpx.Response(
                200,
                json={"message": {"content": '{"trimmed": "星河科技"}'}},
                request=httpx.Request("POST", url),
            )

        # Judge call
        if "候选词：金额" in user_msg:
            called_terms.append("金额")
            payload = {
                "message": {"content": '{"v": "B"}'},
                "logprobs": [
                    {
                        "token": "B",
                        "logprob": -0.01,
                        "top_logprobs": [
                            {"token": "B", "logprob": -0.01},
                            {"token": "A", "logprob": -5.0},
                            {"token": "C", "logprob": -6.0},
                        ],
                    }
                ],
            }
        elif "候选词：星河科技" in user_msg:
            called_terms.append("星河科技")
            payload = {
                "message": {"content": '{"v": "A"}'},
                "logprobs": [
                    {
                        "token": "A",
                        "logprob": -0.02,
                        "top_logprobs": [
                            {"token": "A", "logprob": -0.02},
                            {"token": "B", "logprob": -4.5},
                            {"token": "C", "logprob": -4.8},
                        ],
                    }
                ],
            }
        elif "候选词：委托星河科技" in user_msg:
            called_terms.append("委托星河科技")
            payload = {
                "message": {"content": '{"v": "C"}'},
                "logprobs": [
                    {
                        "token": "C",
                        "logprob": -0.35,
                        "top_logprobs": [
                            {"token": "C", "logprob": -0.35},
                            {"token": "A", "logprob": -1.25},
                            {"token": "B", "logprob": -5.5},
                        ],
                    }
                ],
            }
        else:
            # Gray zone: P(A) ~ 0.62, P(B) ~ 0.35 -> must stay checked as UNCERTAIN!
            called_terms.append("天穹计划")
            payload = {
                "message": {"content": '{"v": "A"}'},
                "logprobs": [
                    {
                        "token": "A",
                        "logprob": -0.47,
                        "top_logprobs": [
                            {"token": "A", "logprob": -0.47},
                            {"token": "B", "logprob": -1.04},
                            {"token": "C", "logprob": -3.5},
                        ],
                    }
                ],
            }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    judge = CalibratedJudge(LLMAuditConfig(provider="ollama", model="qwen3:4b"))
    with patch.object(httpx.Client, "post", fake_post):
        report = judge.evaluate_findings(findings, max_workers=1)

    # Strong L1_REGEX phone was NEVER sent to LLM
    assert "13812345678" not in called_terms
    assert report.skipped_strong_count == 1
    assert report.rejected_count == 1
    assert report.uncertain_count == 1
    assert report.fixed_count == 1

    # UNCERTAIN is pinned to index 0 and remains checked!
    assert report.findings[0].canonical_text == "天穹计划"
    assert report.findings[0].judge_verdict == JudgeVerdict.UNCERTAIN
    assert report.findings[0].selected is True

    # Trimmed "委托星河科技" merged cleanly into "星河科技" (3 + 1 = 4 occurrences)
    by_text = {f.canonical_text: f for f in report.findings}
    assert "委托星河科技" not in by_text
    assert by_text["星河科技"].occurrences == 4
    assert by_text["星河科技"].selected is True

    # REJECT stays in findings (not deleted) with selected=False at the bottom
    assert report.findings[-1].canonical_text == "金额"
    assert report.findings[-1].judge_verdict == JudgeVerdict.REJECT
    assert report.findings[-1].selected is False


def test_calibrated_judge_preserves_selection_on_network_error() -> None:
    finding = ScanFinding(
        id="e1",
        text="星河科技",
        canonical_text="星河科技",
        category=EntityCategory.COMPANY,
        source=DetectionSource.L2_NER,
        confidence=0.75,
        selected=True,
        sample_contexts=["甲方星河科技"],
    )

    def boom(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    judge = CalibratedJudge(LLMAuditConfig(provider="ollama", model="qwen3:4b"))
    with patch.object(httpx.Client, "post", boom):
        rep = judge.evaluate_findings([finding], max_workers=1)

    assert rep.uncertain_count == 1
    assert rep.findings[0].selected is True
    assert rep.findings[0].judge_verdict == JudgeVerdict.UNCERTAIN


def test_managed_llama_catalog_import_delete_and_api_409(tmp_path: Path) -> None:
    with patch("maskdesk.detectors.llama_runtime.discover_ollama_disk_ggufs", return_value=[]):
        mgr = ManagedLlamaManager(app_data_dir=tmp_path)
        cat = mgr.list_catalog()
        assert len(cat) == 2
        assert any(m.id == "qwen3-1.7b-q4km" and not m.installed for m in cat)

        # Import invalid extension rejected
        bad = tmp_path / "not_a_model.bin"
        bad.write_bytes(b"abc")
        try:
            mgr.import_local_gguf(bad)
            assert False, "Expected ValueError"
        except ValueError:
            pass

        # Import valid offline .gguf
        good = tmp_path / "my-local-qwen.gguf"
        good.write_bytes(b"GGUF" + b"\x00" * 1024)
        imported = mgr.import_local_gguf(good)
        assert imported.installed is True
        assert imported.id == "custom:my-local-qwen"
        assert mgr.delete_model(imported.id) is True

        # Test API /api/llm/runtimes and 409 NO_LOCAL_LLM when no local runtime is present
        app = create_app(db_path=tmp_path / "vault.db", model_dir=None, session_token="tok")
        client = TestClient(app)
        headers = {"X-MaskDesk-Token": "tok"}

        proj = client.post("/api/projects", json={"name": "v5测试"}, headers=headers).json()

        no_ollama = OllamaDetectionResult(
            available=False, installed=False, base_url="http://127.0.0.1:11434", models=[]
        )
        no_lms = LMStudioDetectionResult(available=False, base_url="http://127.0.0.1:1234", models=[])

        with (
            patch("maskdesk.detectors.llama_runtime.detect_local_ollama", return_value=no_ollama),
            patch("maskdesk.detectors.llama_runtime.detect_lm_studio", return_value=no_lms),
        ):
            ov = client.get("/api/llm/runtimes", headers=headers)
            assert ov.status_code == 200
            assert ov.json()["ready_for_judge"] is False

            res = client.post(
                f"/api/projects/{proj['id']}/judge",
                json={"findings": []},
                headers=headers,
            )
            assert res.status_code == 409
            assert "NO_LOCAL_LLM" in res.json()["detail"]


def test_l3_judge_skips_l1_l2_dual_confirmed_entities() -> None:
    dual = ScanFinding(
        id="d1",
        text="杭州星河科技有限公司",
        canonical_text="杭州星河科技有限公司",
        category=EntityCategory.COMPANY,
        source=DetectionSource.L1_BUSINESS,
        confidence=0.98,
        occurrences=4,
        note="L1+L2 双重确认",
        sample_contexts=["甲方杭州星河科技有限公司签署合同"],
    )
    called = False

    def should_not_call(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("LLM should not be called for L1+L2 dual-confirmed entity")

    judge = CalibratedJudge(LLMAuditConfig(provider="ollama", model="qwen3:4b"))
    with patch.object(httpx.Client, "post", should_not_call):
        rep = judge.evaluate_findings([dual], max_workers=1)

    assert not called
    assert rep.skipped_strong_count == 1
    assert rep.evaluated_count == 0
    assert rep.findings[0].judge_verdict == JudgeVerdict.SKIPPED
    assert rep.findings[0].selected is True


def test_instant_cancel_mid_batch_and_pdf_ocr_cache_and_concurrent_export(tmp_path: Path) -> None:
    import fitz
    from maskdesk.documents.pdf_doc import clear_pdf_ocr_cache, scan_pdf
    from maskdesk.pipeline import MaskDeskPipeline
    from maskdesk.storage.workspace import WorkspaceStore

    # 1) Create 6 text files + 1 PDF
    files = []
    for i in range(6):
        f = tmp_path / f"doc_{i}.txt"
        f.write_text(f"甲方杭州星河科技有限公司联系人陈明远，电话13812345678，编号HT-2025-00{i}。\n", encoding="utf-8")
        files.append(f)

    pdf_path = tmp_path / "sample.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Party A: StarRiver Corp, contact 13812345678")
    doc.save(str(pdf_path))
    doc.close()

    # 2) Verify PDF scan cache hits on second call (zero re-open)
    clear_pdf_ocr_cache()
    t1, _ = scan_pdf(pdf_path, enable_ocr=False)
    assert "StarRiver" in t1
    with patch("maskdesk.documents.pdf_doc.pymupdf.open", side_effect=AssertionError("Should use cache!")):
        t2, _ = scan_pdf(pdf_path, enable_ocr=False)
    assert t2 == t1

    # 3) Verify cancel_check aborts batch scan immediately with InterruptedError
    store = WorkspaceStore(tmp_path / "v51.db")
    proj = store.create_project("并发测试")
    pipe = MaskDeskPipeline(store=store)

    calls = 0

    def cancel_after_first() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    try:
        pipe.scan_files_batch(proj.id, files, enable_l2=False, cancel_check=cancel_after_first)
        assert False, "Expected InterruptedError on cancel"
    except InterruptedError:
        pass

    # 4) Verify concurrent batch scan + concurrent batch export of 6 files passes 100% self-check
    scan_res = pipe.scan_files_batch(proj.id, files, enable_l2=False)
    assert len(scan_res.scanned_files) == 6
    out_dir = tmp_path / "masked_out"
    batch_res = pipe.apply_files_batch(proj.id, files, out_dir, scan_res.findings)
    assert batch_res.succeeded_files == 6
    assert batch_res.all_self_checks_passed is True
    assert [Path(o.input_path).name for o in batch_res.outcomes] == [f"doc_{i}.txt" for i in range(6)]


def test_four_tier_calibrated_p_sensitive_protects_split_ac_and_unchecks_25_to_50() -> None:
    findings = [
        ScanFinding(
            id="t1",
            text="某甲公司",
            canonical_text="某甲公司",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L2_NER,
            confidence=0.8,
            sample_contexts=["委托某甲公司开发"],
        ),
        ScanFinding(
            id="t2",
            text="小王",
            canonical_text="小王",
            category=EntityCategory.PERSON,
            source=DetectionSource.L2_NER,
            confidence=0.7,
            sample_contexts=["下午发给小王"],
        ),
        ScanFinding(
            id="t3",
            text="毛利率",
            canonical_text="毛利率",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L2_NER,
            confidence=0.6,
            sample_contexts=["2025年毛利率提升"],
        ),
    ]

    def fake_post(self_client, url: str, json: dict = None, **kwargs):  # type: ignore[override]
        msg = json["messages"][-1]["content"]
        # Case 1: Split mass P(A)~0.40, P(C)~0.52, P(B)~0.08 -> P(sens)=0.92 >= 0.80 -> MUST STAY CHECKED!
        if "候选词：某甲公司" in msg:
            payload = {
                "message": {"content": '{"v": "C"}'},
                "logprobs": [
                    {
                        "token": "C",
                        "logprob": -0.65,
                        "top_logprobs": [
                            {"token": "C", "logprob": -0.65},
                            {"token": "A", "logprob": -0.92},
                            {"token": "B", "logprob": -2.53},
                        ],
                    }
                ],
            }
        # Case 2: Leaning FP: P(A)~0.35, P(B)~0.62, P(C)~0.03 -> 25%<=P(sens)<50% -> UNCERTAIN + selected=False!
        elif "候选词：小王" in msg:
            payload = {
                "message": {"content": '{"v": "B"}'},
                "logprobs": [
                    {
                        "token": "B",
                        "logprob": -0.48,
                        "top_logprobs": [
                            {"token": "B", "logprob": -0.48},
                            {"token": "A", "logprob": -1.05},
                            {"token": "C", "logprob": -3.50},
                        ],
                    }
                ],
            }
        # Case 3: High-confidence FP: P(B)~0.90 -> P(sens)=0.10 < 0.25 -> REJECT + selected=False!
        else:
            payload = {
                "message": {"content": '{"v": "B"}'},
                "logprobs": [
                    {
                        "token": "B",
                        "logprob": -0.10,
                        "top_logprobs": [
                            {"token": "B", "logprob": -0.10},
                            {"token": "A", "logprob": -2.40},
                            {"token": "C", "logprob": -4.00},
                        ],
                    }
                ],
            }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    judge = CalibratedJudge(LLMAuditConfig(provider="ollama", model="qwen3:4b"))
    with patch.object(httpx.Client, "post", fake_post):
        rep = judge.evaluate_findings(findings, max_workers=1)

    by_t = {f.canonical_text: f for f in rep.findings}
    # Split A+C = 92% -> NEVER dropped!
    assert by_t["某甲公司"].selected is True
    assert by_t["某甲公司"].judge_prob is not None and by_t["某甲公司"].judge_prob >= 0.85
    # 25%~50% -> UNCERTAIN (visible, not folded into REJECT), default unchecked!
    assert by_t["小王"].judge_verdict == JudgeVerdict.UNCERTAIN
    assert by_t["小王"].selected is False
    assert 0.25 <= (by_t["小王"].judge_prob or 0) < 0.50
    # <25% -> REJECT (folded drawer), unchecked!
    assert by_t["毛利率"].judge_verdict == JudgeVerdict.REJECT
    assert by_t["毛利率"].selected is False
    assert (by_t["毛利率"].judge_prob or 1) < 0.25


def test_ocr_blank_fast_skip_box_cache_and_dml_cpu_fallback(tmp_path: Path) -> None:
    import numpy as np
    from PIL import Image, ImageDraw
    import maskdesk.documents.ocr_doc as ocr_doc

    # 1) Solid white blank image fast-skips in <5ms without invoking OCR engine!
    blank = np.full((600, 800, 3), 255, dtype=np.uint8)
    with patch.object(ocr_doc, "get_ocr_engine", side_effect=AssertionError("Should skip blank page!")):
        assert ocr_doc.ocr_image_boxes(blank) == []

    # 2) Image OCR box cache prevents duplicate OCR calls between Step 1 scan & Step 3 apply_image_mask
    ocr_doc.clear_image_ocr_cache()
    img_path = tmp_path / "contract.png"
    im = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(im).rectangle((40, 40, 300, 120), fill="black")
    im.save(img_path)

    call_cnt = 0

    def fake_engine(arr, use_cls=False):
        nonlocal call_cnt
        call_cnt += 1
        return [([[[40.0, 40.0], [300.0, 40.0], [300.0, 120.0], [40.0, 120.0]], "杭州星河科技有限公司", 0.99])], [0.1, 0.0, 0.2]

    with patch.object(ocr_doc, "get_ocr_engine", return_value=fake_engine):
        boxes1 = ocr_doc.ocr_image_boxes(str(img_path))
        boxes2 = ocr_doc.ocr_image_boxes(str(img_path))
        assert len(boxes1) == 1
        assert boxes2 == boxes1
        assert call_cnt == 1  # Second call hit LRU cache!

    # 3) DirectML runtime failure transparently falls back to CPU engine without raising
    ocr_doc.clear_image_ocr_cache()

    def broken_dml(arr, use_cls=False):
        raise RuntimeError("DX12 device removed")

    with (
        patch.object(ocr_doc, "_OCR_BACKEND", "directml"),
        patch.object(ocr_doc, "get_ocr_engine", return_value=broken_dml),
        patch.object(ocr_doc, "_fallback_to_cpu_ocr", return_value=fake_engine) as fb_mock,
    ):
        boxes_fb = ocr_doc.ocr_image_boxes(str(img_path))
        assert fb_mock.called
        assert len(boxes_fb) == 1
    ocr_doc.clear_image_ocr_cache()


def test_native_pdf_to_pdf_redaction_text_scanned_metadata_and_self_check(tmp_path: Path) -> None:
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont
    from maskdesk.models import ImageMaskStyle, MaskMode
    from maskdesk.pipeline import MaskDeskPipeline
    from maskdesk.storage.workspace import WorkspaceStore

    # 1) Create a mixed 2-page PDF: Page 1 native CJK text + metadata + TOC + mailto link; Page 2 scanned image
    src_pdf = tmp_path / "mixed_contract.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text(
        (72, 100),
        "甲方：杭州星河科技有限公司，对接人：张伟，电话：13812345678",
        fontname="china-ss",
        fontsize=12,
    )
    p1.insert_link(
        {"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 120, 260, 140), "uri": "mailto:zhangwei@xinghe.com"}
    )
    doc.set_metadata({"author": "张伟", "title": "杭州星河科技有限公司合同"})
    doc.set_toc([[1, "杭州星河科技有限公司目录", 1]])

    # Page 2: scanned raster image containing sensitive Chinese company name
    scan_img = tmp_path / "p2.png"
    im = Image.new("RGB", (900, 360), "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 30)
    draw.text((50, 120), "乙方：杭州星河科技有限公司 13812345678", fill="black", font=font)
    im.save(scan_img)
    p2 = doc.new_page(width=595, height=400)
    p2.insert_image(p2.rect, filename=str(scan_img))
    doc.save(str(src_pdf))
    doc.close()

    store = WorkspaceStore(tmp_path / "pdf_native.db")
    proj = store.create_project("PDF原格式测试")
    pipe = MaskDeskPipeline(store=store)

    scan = pipe.scan_file(proj.id, src_pdf, enable_l2=False, enable_ocr=True)
    # Add 张伟 manually to test narrow 2-char box auto-fit + deletion
    scan.findings.append(
        ScanFinding(
            id="zw1",
            text="张伟",
            canonical_text="张伟",
            category=EntityCategory.PERSON,
            source=DetectionSource.MANUAL,
            confidence=1.0,
            selected=True,
        )
    )

    # 2) Reversible native .pdf -> .pdf + companion .md
    out_pdf = tmp_path / "mixed_contract_脱敏.pdf"
    res = pipe.apply_file(
        proj.id,
        src_pdf,
        out_pdf,
        scan.findings,
        mode=MaskMode.REVERSIBLE,
        pdf_output_format="pdf",
        export_companion_md=True,
        image_mask_style=ImageMaskStyle.BLACK,
        enable_ocr=True,
    )

    assert out_pdf.exists()
    assert res.companion_md_path and Path(res.companion_md_path).exists()
    assert res.self_check.passed is True, f"Residuals: {res.self_check.residual_hits} Meta: {res.self_check.metadata_issues}"
    assert res.self_check.metadata_clean is True

    # Verify original strings are physically gone from PDF text layer, TOC, links & metadata
    check_doc = pymupdf.open(str(out_pdf))
    try:
        assert len(check_doc) == 2
        p1_txt = check_doc[0].get_text("text")
        assert "杭州星河科技有限公司" not in p1_txt
        assert "张伟" not in p1_txt
        assert "13812345678" not in p1_txt
        assert "[公司_01]" in p1_txt
        assert not (check_doc.metadata or {}).get("author")
        assert all("杭州星河科技有限公司" not in str(t[1]) for t in check_doc.get_toc())
    finally:
        check_doc.close()

    # 3) Irreversible pure-black .pdf -> .pdf
    out_black = tmp_path / "mixed_contract_黑框.pdf"
    res_blk = pipe.apply_file(
        proj.id,
        src_pdf,
        out_black,
        scan.findings,
        mode=MaskMode.IRREVERSIBLE,
        pdf_output_format="pdf",
        image_mask_style=ImageMaskStyle.BLACK,
        enable_ocr=True,
    )
    assert out_black.exists()
    assert res_blk.self_check.passed is True


def test_concurrent_directml_ocr_is_thread_safe_without_segfault() -> None:
    """Regression test: 4-thread concurrent OCR on DirectML must serialize cleanly and never 0xC0000005."""
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from maskdesk.documents.ocr_doc import ocr_image_boxes

    im = Image.new("RGB", (900, 320), "white")
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 28)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 100), "甲方：杭州星河科技有限公司 13812345678", fill="black", font=font)
    arr = np.array(im)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: ocr_image_boxes(arr), range(4)))
    assert len(results) == 4
    assert all(len(r) >= 1 for r in results)


def test_bidirectional_boundary_fix_and_ollama_disk_gguf_discovery(tmp_path: Path, monkeypatch) -> None:
    from maskdesk.detectors.l3_judge import _parse_fixed_boundary
    from maskdesk.detectors.llama_runtime import ManagedLlamaManager, discover_ollama_disk_ggufs

    # 1) Bidirectional boundary fix: trim, expand verbatim from context, and reject hallucination
    t_val, t_kind = _parse_fixed_boundary('{"trimmed": "星河科技"}', "委托星河科技", "甲方委托星河科技开发")
    assert (t_val, t_kind) == ("星河科技", "trim")

    e_val, e_kind = _parse_fixed_boundary(
        '{"trimmed": "杭州星河科技有限公司"}',
        "星河科技",
        "甲方杭州星河科技有限公司于2025年签约",
    )
    assert (e_val, e_kind) == ("杭州星河科技有限公司", "expand")

    # Reject hallucinated expansion not present in context
    h_val, h_kind = _parse_fixed_boundary(
        '{"trimmed": "北京星河科技有限公司"}',
        "星河科技",
        "甲方杭州星河科技有限公司于2025年签约",
    )
    assert (h_val, h_kind) == (None, None)

    # 2) Discover standard GGUF blobs inside OLLAMA_MODELS & protect from accidental deletion
    ollama_root = tmp_path / "ollama_models"
    mf = ollama_root / "manifests" / "registry.ollama.ai" / "library" / "qwen3" / "4b"
    mf.parent.mkdir(parents=True)
    digest = "sha256:abcdef123456"
    mf.write_text(
        json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": digest}]}),
        encoding="utf-8",
    )
    blob = ollama_root / "blobs" / "sha256-abcdef123456"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"GGUF" + b"\x00" * 2048)

    monkeypatch.setenv("OLLAMA_MODELS", str(ollama_root))
    found = discover_ollama_disk_ggufs()
    assert any(m.id == "ollama_blob:qwen3:4b" and m.installed and not m.deletable for m in found)

    mgr = ManagedLlamaManager(app_data_dir=tmp_path / "app_data")
    try:
        mgr.delete_model("ollama_blob:qwen3:4b")
        assert False, "Expected ValueError protecting shared Ollama blob"
    except ValueError:
        pass
    assert blob.exists()


def test_company_suffix_fragment_subsumption_and_vulkan_routing_and_prob_bug() -> None:
    from maskdesk.detectors.llama_runtime import VulkanDeviceInfo, pick_best_vulkan_device
    from maskdesk.pipeline import merge_findings

    # 1) Regression: "广州星辰精密汽车电子股份有限公司" + "汽车电子股份有限公司" in ANY order -> ONLY full company!
    full_f = ScanFinding(
        id="c1",
        text="广州星辰精密汽车电子股份有限公司",
        canonical_text="广州星辰精密汽车电子股份有限公司",
        category=EntityCategory.COMPANY,
        source=DetectionSource.L1_BUSINESS,
        confidence=0.92,
        occurrences=2,
        source_files=["a.docx"],
    )
    frag_l2 = ScanFinding(
        id="c2",
        text="汽车电子股份有限公司",
        canonical_text="汽车电子股份有限公司",
        category=EntityCategory.COMPANY,
        source=DetectionSource.L2_NER,
        confidence=0.84,
        occurrences=1,
        source_files=["b.pdf"],
    )
    # Full first, fragment second (L2 must NOT overwrite full company!)
    m1 = merge_findings([full_f], [frag_l2])
    assert [f.canonical_text for f in m1] == ["广州星辰精密汽车电子股份有限公司"]
    # Fragment first, full second (full must subsume fragment!)
    m2 = merge_findings([frag_l2], [full_f])
    assert [f.canonical_text for f in m2] == ["广州星辰精密汽车电子股份有限公司"]

    # 2) Vulkan smart single-GPU routing: prefer discrete GPU when VRAM fits, else iGPU, else CPU (None)
    igpu = VulkanDeviceInfo(id="Vulkan0", name="AMD Radeon 780M Graphics", total_mib=32624, free_mib=30992, is_discrete=False)
    dgpu = VulkanDeviceInfo(id="Vulkan1", name="NVIDIA GeForce RTX 4060 Laptop GPU", total_mib=7957, free_mib=7189, is_discrete=True)
    assert pick_best_vulkan_device([igpu, dgpu], model_size_mb=2381).id == "Vulkan1"  # 4B -> RTX 4060
    assert pick_best_vulkan_device([igpu, dgpu], model_size_mb=6288).id == "Vulkan0"  # 9B (>7.1GB needed) -> 780M iGPU
    assert pick_best_vulkan_device([dgpu], model_size_mb=7000) is None                # Too big -> CPU fallback

    # 3) Regression: extract_calibrated_abc_probs must ignore noise token 'C' on earlier quote step
    noisy_entries = [
        {"token": ' "', "logprob": 0.0, "top_logprobs": [{"token": ' "', "logprob": 0.0}, {"token": "C", "logprob": -20.5}]},
        {"token": "B", "logprob": -0.001, "top_logprobs": [{"token": "B", "logprob": -0.001}, {"token": "A", "logprob": -14.2}, {"token": "C", "logprob": -16.8}]},
    ]
    probs = extract_calibrated_abc_probs(noisy_entries)
    assert probs is not None and probs["B"] > 0.99 and probs["C"] < 0.01


def test_single_entity_delete_preview_api_and_manual_stamp_boxes(tmp_path: Path) -> None:
    import numpy as np
    import pymupdf
    from PIL import Image, ImageDraw
    from maskdesk.models import ImageMaskStyle, ManualRedactionBox, MaskMode
    from maskdesk.pipeline import MaskDeskPipeline
    from maskdesk.storage.workspace import WorkspaceStore

    # 1) Create a white PNG with a bright RED "company stamp" circle at center (0.4..0.6, 0.4..0.6)
    stamp_png = tmp_path / "stamp.png"
    im = Image.new("RGB", (400, 400), "white")
    ImageDraw.Draw(im).ellipse((160, 160, 240, 240), fill=(220, 20, 20))
    im.save(stamp_png)

    # Create a 3-page PDF: page 1 embeds the red stamp image, pages 2-3 have text
    stamp_pdf = tmp_path / "stamp_doc.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((30, 40), "Contract Page 1 With Red Stamp", fontsize=12)
    page.insert_image(pymupdf.Rect(0, 0, 400, 400), filename=str(stamp_png))
    p_2 = doc.new_page(width=400, height=400)
    p_2.insert_text((30, 40), "Contract Page 2 Appendix", fontsize=12)
    p_3 = doc.new_page(width=400, height=400)
    p_3.insert_text((30, 40), "Contract Page 3 Signatures", fontsize=12)
    doc.save(str(stamp_pdf))
    doc.close()

    # 2) Test API single-entity delete + preview endpoints
    app = create_app(db_path=tmp_path / "v6.db", model_dir=None, session_token="tok")
    client = TestClient(app)
    hdrs = {"X-MaskDesk-Token": "tok"}
    proj = client.post("/api/projects", json={"name": "v6测试"}, headers=hdrs).json()

    # Mask text to create 2 entities, then delete only 1!
    findings = [
        ScanFinding(id="a", text="杭州星河科技有限公司", canonical_text="杭州星河科技有限公司", category=EntityCategory.COMPANY, source=DetectionSource.MANUAL, confidence=1.0),
        ScanFinding(id="b", text="汽车电子股份有限公司", canonical_text="汽车电子股份有限公司", category=EntityCategory.COMPANY, source=DetectionSource.MANUAL, confidence=1.0),
    ]
    client.post(f"/api/projects/{proj['id']}/mask/text", json={"text": "杭州星河科技有限公司 汽车电子股份有限公司", "findings": [f.model_dump() for f in findings]}, headers=hdrs)
    ents = client.get(f"/api/projects/{proj['id']}/entities", headers=hdrs).json()
    assert len(ents) == 2
    bad_ent = next(e for e in ents if e["canonical_text"] == "汽车电子股份有限公司")
    del_r = client.delete(f"/api/projects/{proj['id']}/entities/{bad_ent['id']}", headers=hdrs)
    assert del_r.status_code == 200
    ents_after = client.get(f"/api/projects/{proj['id']}/entities", headers=hdrs).json()
    assert [e["canonical_text"] for e in ents_after] == ["杭州星河科技有限公司"]

    # Preview meta + JPEG image + CORS expose X-Total-Pages header for multi-page PDF
    meta = client.get("/api/preview/page-meta", params={"file_path": str(stamp_pdf)}, headers=hdrs).json()
    assert meta["pages"] == 3 and meta["is_visual"] is True
    cors_hdrs = {**hdrs, "Origin": "http://tauri.localhost"}
    img_resp = client.get("/api/preview/page-image", params={"file_path": str(stamp_pdf), "page": 2}, headers=cors_hdrs)
    assert img_resp.status_code == 200 and img_resp.headers["content-type"].startswith("image/jpeg")
    assert img_resp.headers.get("x-total-pages") == "3"
    assert "x-total-pages" in img_resp.headers.get("access-control-expose-headers", "").lower()
    assert len(img_resp.content) > 500

    # 3) Test ManualRedactionBox physically wipes the red stamp pixels on BOTH PNG and PDF!
    store = WorkspaceStore(tmp_path / "v6_box.db")
    p2 = store.create_project("印章测试")
    pipe = MaskDeskPipeline(store=store)
    box = ManualRedactionBox(file_path=str(stamp_png), page=1, x1=0.35, y1=0.35, x2=0.65, y2=0.65, label="公章")

    out_png = tmp_path / "stamp_masked.png"
    pipe.apply_file(
        p2.id,
        stamp_png,
        out_png,
        [],
        mode=MaskMode.IRREVERSIBLE,
        image_mask_style=ImageMaskStyle.BLACK,
        manual_boxes=[box],
    )
    arr_out = np.asarray(Image.open(out_png).convert("RGB"))
    # Center pixel (200, 200) was bright red (220, 20, 20); must now be dark black!
    assert arr_out[200, 200, 0] < 40

    out_pdf = tmp_path / "stamp_doc_masked.pdf"
    pdf_box = ManualRedactionBox(file_path=str(stamp_pdf), page=1, x1=0.35, y1=0.35, x2=0.65, y2=0.65, label="公章")
    pipe.apply_file(
        p2.id,
        stamp_pdf,
        out_pdf,
        [],
        mode=MaskMode.IRREVERSIBLE,
        pdf_output_format="pdf",
        image_mask_style=ImageMaskStyle.BLACK,
        manual_boxes=[pdf_box],
    )
    doc_check = pymupdf.open(str(out_pdf))
    pix = doc_check[0].get_pixmap(dpi=72, alpha=False)
    pdf_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
    doc_check.close()
    cy, cx = pdf_arr.shape[0] // 2, pdf_arr.shape[1] // 2
    assert pdf_arr[cy, cx, 0] < 40  # Red stamp center is physically destroyed inside PDF!








