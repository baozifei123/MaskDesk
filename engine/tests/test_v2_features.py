from pathlib import Path
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from maskdesk.api.server import create_app
from maskdesk.detectors.l1_rules import L1RuleDetector
from maskdesk.detectors.l2_onnx_ner import decode_bio_spans
from maskdesk.documents.xlsx_doc import detect_xlsx_column_findings, parse_glossary_spreadsheet
from maskdesk.models import EntityCategory, MaskMode, ScenarioPreset
from maskdesk.pipeline import MaskDeskPipeline
from maskdesk.storage.workspace import WorkspaceStore


def test_explicit_alias_definition_and_compound_surname_glue():
    det = L1RuleDetector()
    text = (
        "杭州星河科技有限公司（以下简称“星河”）与深圳云帆软件有限公司（以下简称“甲方”）签约。"
        "后续星河将负责核心交付。"
    )
    findings = {f.canonical_text: f for f in det.scan(text)}
    assert "杭州星河科技有限公司" in findings
    assert "星河" in findings["杭州星河科技有限公司"].aliases
    # Generic contract role "甲方" must NOT be added as an entity alias
    assert "甲方" not in findings["深圳云帆软件有限公司"].aliases

    # Compound surname glue in L2 BIO decoder
    s = "由上官文渊签字确认"
    tokens = list(s)
    offsets = [(i, i + 1) for i in range(len(s))]
    labels = ["O", "B-position", "I-position", "B-name", "I-name", "O", "O", "O", "O"]
    spans = decode_bio_spans(tokens, labels, offsets, s)
    assert any(text_span == "上官文渊" and cat == EntityCategory.PERSON for text_span, cat, _, _ in spans)


def test_pptx_full_cycle_and_companion_markdown(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("PPT测试")
    pipe = MaskDeskPipeline(store)

    src = tmp_path / "deck.pptx"
    masked = tmp_path / "deck_masked.pptx"
    restored = tmp_path / "deck_restored.pptx"

    prs = Presentation()
    prs.core_properties.author = "汇报作者王经理"
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "杭州星河科技有限公司 立项汇报"
    slide.placeholders[1].text = "联系人：陈明远，电话13812345678"
    # Table on slide
    tbl = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(5), Inches(1.2)).table
    tbl.cell(0, 0).text = "客户"
    tbl.cell(1, 0).text = "星河科技"
    # Speaker notes
    slide.notes_slide.notes_text_frame.text = "备注：星河科技估值较高，不要外泄给竞争对手。"
    prs.save(str(src))

    scan = pipe.scan_file(proj.id, src)
    found = {f.canonical_text for f in scan.findings}
    assert "杭州星河科技有限公司" in found
    assert "陈明远" in found

    res = pipe.apply_file(
        proj.id,
        src,
        masked,
        scan.findings,
        mode=MaskMode.REVERSIBLE,
        export_companion_md=True,
        generate_audit_report=True,
    )
    assert res.self_check.passed is True
    assert res.self_check.metadata_clean is True
    assert res.companion_md_path and Path(res.companion_md_path).exists()
    assert res.audit_report_path and Path(res.audit_report_path).exists()
    assert "[公司_01]" in Path(res.companion_md_path).read_text(encoding="utf-8")
    assert "杭州星河科技有限公司" not in Path(res.audit_report_path).read_text(encoding="utf-8")

    # Restore PPTX
    pipe.restore_file(proj.id, masked, restored)
    r_prs = Presentation(str(restored))
    assert "杭州星河科技有限公司" in r_prs.slides[0].shapes.title.text
    assert "杭州星河科技有限公司" in r_prs.slides[0].notes_slide.notes_text_frame.text
    store.close()


def test_excel_column_aware_and_glossary_spreadsheet_import(tmp_path: Path):
    # 1. Bank statement Excel with isolated 2-char person names that regex/NER alone struggle with
    ledger = tmp_path / "bank_flow.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "银行流水"
    ws.append(["交易日期", "对方户名", "对方账号", "客户名称", "交易金额"])
    ws.append(["2025-03-01", "张伟", "6222021001112345674", "星河科技", 50000])
    ws.append(["2025-03-02", "李娜", "6222021001112345674", "远景贸易", 80000])
    wb.save(str(ledger))
    wb.close()

    suggestions, col_findings = detect_xlsx_column_findings(ledger)
    headers = {s.header for s in suggestions}
    assert "对方户名" in headers
    assert "客户名称" in headers
    found_texts = {f.canonical_text for f in col_findings}
    assert "张伟" in found_texts
    assert "李娜" in found_texts
    assert "远景贸易" in found_texts

    # 2. Bulk Excel glossary import
    gloss_xlsx = tmp_path / "related_parties.xlsx"
    gwb = Workbook()
    gws = gwb.active
    gws.append(["敏感词", "简称", "类型"])
    gws.append(["杭州星河科技有限公司", "星河,星河科技", "公司"])
    gws.append(["北极星秘密计划", "北极星", "自定义"])
    gwb.save(str(gloss_xlsx))
    gwb.close()

    rows = parse_glossary_spreadsheet(gloss_xlsx)
    assert len(rows) == 2
    assert rows[0] == ("杭州星河科技有限公司", EntityCategory.COMPANY, ["星河", "星河科技"])
    assert rows[1] == ("北极星秘密计划", EntityCategory.CUSTOM, ["北极星"])


def test_batch_folder_scan_diffusion_mask_audit_and_restore(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("批量项目")
    pipe = MaskDeskPipeline(store)

    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    out_dir = tmp_path / "masked_out"
    restore_dir = tmp_path / "restored_out"

    # File 1: DOCX introducing full company name & person
    d1 = Document()
    d1.add_paragraph("甲方：杭州星河科技有限公司，法定代表人：陈明远，手机13812345678。")
    d1.save(str(in_dir / "合同.docx"))

    # File 2: TXT mentioning only short alias & bare person name (relies on batch entity diffusion!)
    (in_dir / "纪要.txt").write_text("会上陈明远确认星河科技将于下周回款。", encoding="utf-8")

    # File 3: PPTX
    p3 = Presentation()
    s = p3.slides.add_slide(p3.slide_layouts[1])
    s.shapes.title.text = "星河科技汇报"
    p3.save(str(in_dir / "汇报.pptx"))

    # Batch scan whole directory
    scan = pipe.scan_files_batch(proj.id, [in_dir], preset=ScenarioPreset.BUSINESS_CONTRACT)
    assert len(scan.scanned_files) == 3
    by_text = {f.canonical_text: f for f in scan.findings}
    assert "杭州星河科技有限公司" in by_text
    # Diffused across all 3 files!
    assert len(by_text["杭州星河科技有限公司"].source_files) == 3
    assert len(by_text["陈明远"].source_files) == 2

    # Batch mask with companion AI markdown + audit report
    batch_res = pipe.apply_files_batch(
        proj.id,
        [in_dir],
        out_dir,
        scan.findings,
        mode=MaskMode.REVERSIBLE,
        export_companion_md=True,
        generate_audit_report=True,
    )
    assert batch_res.succeeded_files == 3
    assert batch_res.all_self_checks_passed is True
    assert batch_res.audit_report_path and Path(batch_res.audit_report_path).exists()

    # Verify cross-file consistent token in all outputs
    masked_txt = (out_dir / "纪要_脱敏.txt").read_text(encoding="utf-8")
    assert "[公司_01]" in masked_txt
    assert "[人物_01]" in masked_txt
    assert "陈明远" not in masked_txt

    # Batch restore all masked files
    masked_files = [Path(o.output_path) for o in batch_res.outcomes]
    rest_res = pipe.restore_files_batch(proj.id, masked_files, restore_dir)
    assert rest_res.succeeded_files == 3
    restored_txt = (restore_dir / "纪要_还原.txt").read_text(encoding="utf-8")
    assert "陈明远" in restored_txt
    assert "杭州星河科技有限公司" in restored_txt
    store.close()


def test_v2_api_batch_and_spreadsheet_import_endpoints(tmp_path: Path):
    app = create_app(db_path=tmp_path / "api.db", session_token="tok")
    client = TestClient(app)
    headers = {"X-MaskDesk-Token": "tok"}
    pid = client.post("/api/projects", json={"name": "APIv2"}, headers=headers).json()["id"]

    # Import CSV glossary via API
    csv_path = tmp_path / "terms.csv"
    csv_path.write_text("敏感词,简称,类型\n天枢系统,天枢,自定义\n", encoding="utf-8")
    imp = client.post(
        f"/api/projects/{pid}/glossary/import-spreadsheet",
        json={"file_path": str(csv_path), "target": "custom_terms"},
        headers=headers,
    )
    assert imp.status_code == 200
    assert imp.json()["imported_count"] == 1

    # Batch whitelist endpoint
    wl = client.post(
        f"/api/projects/{pid}/whitelist/batch",
        json={"texts": ["忽略词A", "忽略词B"]},
        headers=headers,
    )
    assert wl.status_code == 200
    assert wl.json()["added_count"] == 2
