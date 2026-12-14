import sqlite3
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.workbook.defined_name import DefinedName

from maskdesk.detectors.l2_onnx_ner import OnnxNerDetector
from maskdesk.documents import ocr_doc
from maskdesk.models import EntityCategory, MaskMode, NumericOptions
from maskdesk.pipeline import MaskDeskPipeline
from maskdesk.security.crypto import InvalidPasswordError
from maskdesk.self_check import run_file_self_check
from maskdesk.storage.workspace import WorkspaceStore


def test_raw_zip_self_check_catches_hidden_custom_xml_leak(tmp_path: Path):
    base = tmp_path / "base.docx"
    leaked = tmp_path / "leaked.docx"
    doc = Document()
    doc.add_paragraph("正文已脱敏：[公司_01]")
    doc.save(str(base))

    # Plant an unmasked company name inside docProps/custom.xml (invisible to high-level python-docx!)
    custom_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Client">'
        '<vt:lpwstr xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">杭州星河科技有限公司</vt:lpwstr>'
        '</property></Properties>'
    ).encode("utf-8")
    with ZipFile(base, "r") as zin, ZipFile(leaked, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("docProps/custom.xml", custom_xml)

    report = run_file_self_check(leaked, ["杭州星河科技有限公司"])
    assert report.passed is False
    assert any(h.location == "docProps/custom.xml" and h.term == "杭州星河科技有限公司" for h in report.residual_hits)


def test_docx_masks_track_changes_deltext_authors_and_mailto_hyperlinks(tmp_path: Path):
    base = tmp_path / "base.docx"
    real = tmp_path / "rev_and_link.docx"
    masked = tmp_path / "masked.docx"

    doc = Document()
    doc.add_paragraph("甲方杭州星河科技有限公司，联系人陈明远，邮箱chenmy@xinghe.com。")
    doc.save(str(base))

    # Inject Track Changes <w:del w:author="陈明远"><w:r><w:delText>杭州星河科技有限公司</w:delText></w:r></w:del> + mailto hyperlink
    with ZipFile(base, "r") as zin, ZipFile(real, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                xml_s = data.decode("utf-8")
                del_xml = (
                    '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    '<w:del w:id="9" w:author="陈明远"><w:r><w:delText>杭州星河科技有限公司</w:delText></w:r></w:del>'
                    '</w:p>'
                )
                data = xml_s.replace("</w:body>", del_xml + "</w:body>").encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                rels_s = data.decode("utf-8")
                link = '<Relationship Id="rId999" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="mailto:chenmy@xinghe.com" TargetMode="External"/>'
                data = rels_s.replace("</Relationships>", link + "</Relationships>").encode("utf-8")
            zout.writestr(item, data)

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("Word深层防线")
    pipe = MaskDeskPipeline(store)
    scan = pipe.scan_file(proj.id, real)
    res = pipe.apply_file(proj.id, real, masked, scan.findings, mode=MaskMode.REVERSIBLE)
    # Non-circular raw ZIP self-check must pass 100% (delText, author, mailto all cleaned!)
    assert res.self_check.passed is True, res.self_check.residual_hits
    store.close()


def test_xlsx_hidden_channels_and_auto_remembered_scaled_column_restore(tmp_path: Path):
    src = tmp_path / "fin.xlsx"
    masked = tmp_path / "fin_masked.xlsx"
    restored = tmp_path / "fin_restored.xlsx"

    wb = Workbook()
    ws = wb.active
    ws.title = "杭州星河科技有限公司"
    ws.oddHeader.center.text = "杭州星河科技有限公司 财务报表"
    ws.append(["客户", "收入金额", "联系邮箱"])
    ws.append(["星河科技", 10000.0, "chenmy@xinghe.com"])
    ws["C2"].hyperlink = "mailto:chenmy@xinghe.com"
    ws["A2"].comment = Comment("星河科技备注", "陈明远")
    wb.defined_names.add(DefinedName("客户主表", attr_text="'杭州星河科技有限公司'!$B$2"))
    wb.save(str(src))
    wb.close()

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("Excel深层防线")
    pipe = MaskDeskPipeline(store)
    scan = pipe.scan_file(proj.id, src)

    num_opts = NumericOptions(
        enable_amount_scaling=True,
        enable_date_shift=False,
        excel_amount_columns={"杭州星河科技有限公司": ["B"]},
    )
    res = pipe.apply_file(proj.id, src, masked, scan.findings, mode=MaskMode.REVERSIBLE, numeric_options=num_opts)
    # Raw ZIP self-check verifies oddHeader, hyperlink, comment author, and defined_name are ALL clean!
    assert res.self_check.passed is True, res.self_check.residual_hits

    # Restore WITHOUT passing excel_amount_columns -> must auto-load from encrypted workspace store!
    pipe.restore_file(proj.id, masked, restored, reverse_amounts=True, excel_amount_columns=None)
    r_wb = load_workbook(str(restored), data_only=False)
    r_ws = r_wb["杭州星河科技有限公司"]
    assert r_ws["B2"].value == 10000.0
    r_wb.close()
    store.close()


def test_encrypted_project_name_and_safe_dpapi_non_wipe(tmp_path: Path):
    db_path = tmp_path / "vault.db"
    store = WorkspaceStore(db_path)
    proj = store.create_project("绝密IPO客户项目")
    store.close()

    # Plaintext project name must NOT exist anywhere in raw SQLite bytes
    assert "绝密IPO客户项目".encode("utf-8") not in db_path.read_bytes()

    reopened = WorkspaceStore(db_path)
    assert reopened.list_projects()[0].name == "绝密IPO客户项目"
    reopened.close()

    # Corrupt machine_key_blob (simulating opening under another Windows user) -> MUST raise, NOT silently wipe!
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET value = 'invalid_base64_blob' WHERE key = 'machine_key_blob'")
    conn.commit()
    conn.close()

    with pytest.raises(InvalidPasswordError):
        WorkspaceStore(db_path)
    # Original DB must remain untouched (no silent quarantine wipe!)
    assert list(tmp_path.glob("vault.corrupt.*.db")) == []


def test_visual_width_ocr_weighting_and_true_lazy_loading(tmp_path: Path):
    # CJK chars are 2x visual width of ASCII digits
    assert ocr_doc._visual_width("客户：13812345678") == 3 * 2.0 + 11 * 1.0

    # Lazy L2 init must NOT load ONNX session eagerly (self-contained in tmp_path for clean CI runners)
    model_dir = tmp_path / "ner_onnx"
    model_dir.mkdir()
    (model_dir / "model.onnx").write_bytes(b"placeholder-onnx")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    (model_dir / "config.json").write_text('{"id2label": {"0": "O"}}', encoding="utf-8")
    det = OnnxNerDetector(model_dir, lazy=True)
    assert det.available is True
    assert det._session is None

    # Release OCR and confirm is_ocr_available() does NOT eagerly load RapidOCR models
    ocr_doc.release_ocr_memory()
    ok, _ = ocr_doc.is_ocr_available()
    assert ok is True
    assert ocr_doc._OCR_ENGINE is None
