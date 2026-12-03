import os
import time
from pathlib import Path

import pymupdf
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from maskdesk.api.server import create_app
from maskdesk.detectors.l1_rules import L1RuleDetector
from maskdesk.documents.ocr_doc import is_ocr_available
from maskdesk.models import (
    DetectionSource,
    EntityCategory,
    ImageMaskStyle,
    MaskMode,
    ScanFinding,
)
from maskdesk.pipeline import MaskDeskPipeline, merge_findings
from maskdesk.storage.workspace import WorkspaceStore


def test_l1_v3_rules_plate_passport_secret_and_bilingual():
    det = L1RuleDetector()
    text = (
        "Sequoia Capital China 合伙人 John Smith 与 Acme Holdings Ltd. 法务 Emily Chen 签约，"
        "护照E12345678，车牌浙A88888、京AD12345，密钥 sk-live-9876543210abcdef1234。"
        "另附 Annual Report 与 New York Balance Sheet。"
    )
    by_text = {f.canonical_text: f for f in det.scan(text)}
    assert by_text["浙A88888"].category == EntityCategory.LICENSE_PLATE
    assert by_text["京AD12345"].category == EntityCategory.LICENSE_PLATE
    assert by_text["E12345678"].category == EntityCategory.PASSPORT
    assert by_text["sk-live-9876543210abcdef1234"].category == EntityCategory.SECRET
    assert by_text["Sequoia Capital China"].category == EntityCategory.COMPANY
    assert by_text["Acme Holdings Ltd."].category == EntityCategory.COMPANY
    assert by_text["John Smith"].category == EntityCategory.PERSON
    assert by_text["Emily Chen"].category == EntityCategory.PERSON
    # Common non-person English headings/places must NOT be flagged
    assert "Annual Report" not in by_text
    assert "New York" not in by_text
    assert "Balance Sheet" not in by_text


def test_l1_l2_bidirectional_cross_arbitration():
    l1_dirty = [
        ScanFinding(
            id="1",
            text="某项目星河科技有限公司",
            canonical_text="某项目星河科技有限公司",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L1_BUSINESS,
            confidence=0.94,
        ),
        ScanFinding(
            id="2",
            text="陈明远",
            canonical_text="陈明远",
            category=EntityCategory.PERSON,
            source=DetectionSource.L1_BUSINESS,
            confidence=0.88,
        ),
    ]
    l2_clean = [
        ScanFinding(
            id="3",
            text="星河科技有限公司",
            canonical_text="星河科技有限公司",
            category=EntityCategory.COMPANY,
            source=DetectionSource.L2_NER,
            confidence=0.84,
        ),
        ScanFinding(
            id="4",
            text="陈明远",
            canonical_text="陈明远",
            category=EntityCategory.PERSON,
            source=DetectionSource.L2_NER,
            confidence=0.84,
        ),
    ]
    merged = {f.canonical_text: f for f in merge_findings(l1_dirty, l2_clean)}
    # L2 refined dirty leading prefix "某项目" -> clean "星河科技有限公司"
    assert "星河科技有限公司" in merged
    assert "某项目星河科技有限公司" not in merged
    assert "L2 已纠偏" in (merged["星河科技有限公司"].note or "")
    # L1+L2 exact agreement boosted confidence to 0.98
    assert merged["陈明远"].confidence == 0.98
    assert "L1+L2 双重确认" in (merged["陈明远"].note or "")


def test_batch_fault_isolation_skips_zero_byte_docx_gracefully(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("容错批量")
    pipe = MaskDeskPipeline(store)

    folder = tmp_path / "mixed"
    folder.mkdir()
    # 0-byte broken docx (exact real-world crash scenario!)
    (folder / "产品物料清单.docx").write_bytes(b"")
    # Valid docx
    d = Document()
    d.add_paragraph("甲方：杭州星河科技有限公司，电话13812345678。")
    d.save(str(folder / "正常合同.docx"))

    scan = pipe.scan_files_batch(proj.id, [folder])
    assert len(scan.scanned_files) == 1
    assert any(w.code == "FILE_PARSE_SKIPPED" for w in scan.warnings)
    assert "杭州星河科技有限公司" in {f.canonical_text for f in scan.findings}
    store.close()


def test_offline_rapidocr_image_redaction_and_scanned_pdf(tmp_path: Path):
    ok, _ = is_ocr_available()
    assert ok is True

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("OCR测试")
    pipe = MaskDeskPipeline(store)

    # Generate a crisp synthetic Chinese screenshot PNG
    img_path = tmp_path / "screenshot.png"
    img = Image.new("RGB", (900, 240), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font_path = r"C:\Windows\Fonts\msyh.ttc"
    font = ImageFont.truetype(font_path, 34) if os.path.exists(font_path) else ImageFont.load_default()
    draw.text((30, 40), "客户：杭州星河科技有限公司", fill=(20, 20, 20), font=font)
    draw.text((30, 120), "联系电话：13812345678", fill=(20, 20, 20), font=font)
    img.save(str(img_path))

    # 1. Scan & pixel-redact image (mosaic + token_box)
    scan = pipe.scan_file(proj.id, img_path)
    found = {f.canonical_text for f in scan.findings}
    assert "13812345678" in found
    assert any("星河科技" in t for t in found)

    masked_img = tmp_path / "screenshot_masked.png"
    res = pipe.apply_file(
        proj.id,
        img_path,
        masked_img,
        scan.findings,
        mode=MaskMode.REVERSIBLE,
        image_mask_style=ImageMaskStyle.BLACK,
    )
    assert masked_img.exists()
    assert res.self_check.passed is True

    # 2. Wrap the PNG inside an image-only scanned PDF and verify auto-OCR!
    scanned_pdf = tmp_path / "scanned.pdf"
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=600, height=200)
    page.insert_image(pymupdf.Rect(10, 10, 590, 190), filename=str(img_path))
    pdf_doc.save(str(scanned_pdf))
    pdf_doc.close()

    pdf_scan = pipe.scan_file(proj.id, scanned_pdf, enable_ocr=True)
    assert any(w.code == "PDF_OCR_APPLIED" for w in pdf_scan.warnings)
    assert "13812345678" in {f.canonical_text for f in pdf_scan.findings}
    store.close()


def test_async_batch_scan_job_polling_api(tmp_path: Path):
    app = create_app(db_path=tmp_path / "async.db", session_token="tok")
    client = TestClient(app)
    headers = {"X-MaskDesk-Token": "tok"}
    pid = client.post("/api/projects", json={"name": "异步批量"}, headers=headers).json()["id"]

    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f1.write_text("杭州星河科技有限公司签约，电话13812345678。", encoding="utf-8")
    f2.write_text("星河科技由陈明远对接。", encoding="utf-8")

    start = client.post(
        f"/api/projects/{pid}/scan/batch-async",
        json={"file_paths": [str(f1), str(f2)], "enable_l2": False, "enable_l3": False},
        headers=headers,
    )
    assert start.status_code == 200
    job_id = start.json()["job_id"]

    job = None
    for _ in range(40):
        r = client.get(f"/api/jobs/{job_id}", headers=headers)
        assert r.status_code == 200
        job = r.json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.1)

    assert job is not None and job["status"] == "done"
    assert job["percent"] == 100
    assert len(job["result"]["scanned_files"]) == 2
    # Completed job is auto-evicted once fetched to prevent memory leak
    assert client.get(f"/api/jobs/{job_id}", headers=headers).status_code == 404

    # Maintenance trim releases memory and allows lazy reload on next scan
    trim = client.post("/api/maintenance/trim", headers=headers)
    assert trim.status_code == 200
    assert trim.json()["trimmed"] is True
    stats = client.get("/api/maintenance/stats", headers=headers).json()
    assert stats["cached_jobs"] == 0
