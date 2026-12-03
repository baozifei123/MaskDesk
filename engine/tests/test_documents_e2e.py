from datetime import date
from pathlib import Path

import pymupdf
from docx import Document
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment

from maskdesk.models import MaskMode, NumericOptions
from maskdesk.pipeline import MaskDeskPipeline
from maskdesk.storage.workspace import WorkspaceStore


def test_docx_full_cycle_preserves_formatting_and_cleans_metadata(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("Word测试")
    pipe = MaskDeskPipeline(store)

    src = tmp_path / "contract.docx"
    masked_out = tmp_path / "contract_masked.docx"
    restored_out = tmp_path / "contract_restored.docx"

    doc = Document()
    doc.core_properties.author = "真实作者张三"
    doc.core_properties.last_modified_by = "李四"

    # Header with company name
    doc.sections[0].header.paragraphs[0].text = "杭州星河科技有限公司 机密文件"

    # Paragraph where company name is split across multiple runs (common in Word!)
    p = doc.add_paragraph()
    p.add_run("甲方与")
    r1 = p.add_run("杭州星河")
    r1.bold = True
    p.add_run("科技有限公司")
    p.add_run("签署协议，法定代表人：陈明远，电话13812345678。后续星河科技负责实施。")

    # Table with company short name
    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "合作方"
    tbl.cell(0, 1).text = "星河科技"

    doc.save(str(src))

    # 1. Scan
    scan = pipe.scan_file(proj.id, src)
    found_texts = {f.canonical_text for f in scan.findings}
    assert "杭州星河科技有限公司" in found_texts
    assert "陈明远" in found_texts
    assert "13812345678" in found_texts

    # 2. Apply reversible mask
    res = pipe.apply_file(proj.id, src, masked_out, scan.findings, mode=MaskMode.REVERSIBLE)
    assert res.self_check.passed is True
    assert res.self_check.metadata_clean is True
    assert len(res.self_check.residual_hits) == 0

    # Verify masked docx content & formatting
    masked_doc = Document(str(masked_out))
    assert masked_doc.core_properties.author == ""
    assert "[公司_01]" in masked_doc.sections[0].header.paragraphs[0].text
    body_para = masked_doc.paragraphs[0]
    assert "杭州星河科技有限公司" not in body_para.text
    assert "星河科技" not in body_para.text
    assert "[公司_01]" in body_para.text
    # Bold run formatting preserved
    assert any(r.bold and "[公司_01]" in r.text for r in body_para.runs)
    assert masked_doc.tables[0].cell(0, 1).text == "[公司_01]"

    # 3. Restore docx
    restored = pipe.restore_file(proj.id, masked_out, restored_out)
    assert restored.replaced_count > 0
    r_doc = Document(str(restored_out))
    assert "杭州星河科技有限公司" in r_doc.sections[0].header.paragraphs[0].text
    assert "杭州星河科技有限公司" in r_doc.paragraphs[0].text
    assert "陈明远" in r_doc.paragraphs[0].text
    assert "13812345678" in r_doc.paragraphs[0].text

    # 4. Also verify AI text-paste restore using the same project vault
    ai_reply = "经分析，[公司_01]（联系人[人物_01]）的履约风险较低。"
    text_restore = pipe.restore_text(proj.id, ai_reply)
    assert text_restore.restored_text == "经分析，杭州星河科技有限公司（联系人陈明远）的履约风险较低。"
    assert text_restore.unmatched_tokens == []

    store.close()


def test_xlsx_sheet_rename_formulas_column_scaling_and_warnings(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("Excel测试")
    pipe = MaskDeskPipeline(store)

    src = tmp_path / "ledger.xlsx"
    masked_out = tmp_path / "ledger_masked.xlsx"
    restored_out = tmp_path / "ledger_restored.xlsx"

    wb = Workbook()
    wb.properties.creator = "财务部王五"

    ws1 = wb.active
    ws1.title = "杭州星河科技有限公司"
    ws1.append(["客户", "收入金额", "签约日期"])
    ws1.append(["星河科技", 10000.0, date(2025, 3, 15)])
    ws1.append(["星河科技", 20000.0, date(2025, 4, 20)])
    ws1["A4"] = "合计"
    ws1["B4"] = "=SUM(B2:B3)"
    ws1["A2"].comment = Comment("重点跟踪星河科技回款", "王五")
    ws1.row_dimensions[3].hidden = True

    ws2 = wb.create_sheet("汇总表")
    ws2["A1"] = '="客户：" & "杭州星河科技有限公司"'
    ws2["B1"] = "='杭州星河科技有限公司'!B4"

    ws_hidden = wb.create_sheet("底稿备注")
    ws_hidden.sheet_state = "hidden"
    ws_hidden["A1"] = "联系人陈明远 13812345678"

    wb.save(str(src))
    wb.close()

    # 1. Scan
    scan = pipe.scan_file(proj.id, src)
    warning_codes = {w.code for w in scan.warnings}
    assert "XLSX_HIDDEN_SHEETS" in warning_codes
    assert "XLSX_HIDDEN_ROWS_COLS" in warning_codes
    assert "杭州星河科技有限公司" in scan.excel_sheets

    # 2. Apply mask with column-scoped scaling on column B + date shift
    num_opts = NumericOptions(
        enable_amount_scaling=True,
        enable_date_shift=True,
        excel_amount_columns={"杭州星河科技有限公司": ["B"]},
    )
    res = pipe.apply_file(
        proj.id,
        src,
        masked_out,
        scan.findings,
        mode=MaskMode.REVERSIBLE,
        numeric_options=num_opts,
    )
    assert res.self_check.passed is True
    assert res.self_check.metadata_clean is True

    m_wb = load_workbook(str(masked_out), data_only=False)
    assert not m_wb.properties.creator
    # Sheet name must be masked and contain no forbidden Excel brackets
    assert "杭州星河科技有限公司" not in m_wb.sheetnames
    masked_sheet_name = m_wb.sheetnames[0]
    assert "[" not in masked_sheet_name and "]" not in masked_sheet_name

    m_ws1 = m_wb[masked_sheet_name]
    assert m_ws1["A2"].value == "[公司_01]"
    assert m_ws1["B4"].value == "=SUM(B2:B3)"  # Formula preserved untouched!
    assert m_ws1["B2"].value != 10000.0  # Raw value scaled
    assert m_ws1["B3"].value == round(m_ws1["B2"].value * 2, 2)  # Ratio preserved!
    assert "[公司_01]" in m_ws1["A2"].comment.text

    m_ws2 = m_wb["汇总表"]
    assert "[公司_01]" in m_ws2["A1"].value
    assert masked_sheet_name in m_ws2["B1"].value  # Cross-sheet formula updated!
    m_wb.close()

    # 3. Restore xlsx (including sheet name, cross-sheet formula, scaled amounts, dates)
    pipe.restore_file(
        proj.id,
        masked_out,
        restored_out,
        reverse_amounts=True,
        reverse_dates=True,
        excel_amount_columns={masked_sheet_name: ["B"]},
    )
    r_wb = load_workbook(str(restored_out), data_only=False)
    assert "杭州星河科技有限公司" in r_wb.sheetnames
    r_ws1 = r_wb["杭州星河科技有限公司"]
    assert r_ws1["B2"].value == 10000.0
    assert r_ws1["B3"].value == 20000.0
    assert r_ws1["B4"].value == "=SUM(B2:B3)"
    assert r_ws1["C2"].value.date() == date(2025, 3, 15)
    assert "杭州星河科技有限公司" in r_wb["汇总表"]["B1"].value
    r_wb.close()
    store.close()


def test_pdf_text_extraction_masks_cleanly_to_md_and_docx(tmp_path: Path):
    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("PDF测试")
    pipe = MaskDeskPipeline(store)

    pdf_path = tmp_path / "notice.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    # Insert ASCII + email + phone + contract no (builtin Helvetica handles ASCII reliably)
    page.insert_text(
        (72, 72),
        "Contact: alice@xinghe.com | Phone: 13812345678 | Ref: HT-2025-999",
    )
    doc.save(str(pdf_path))
    doc.close()

    scan = pipe.scan_file(proj.id, pdf_path)
    found = {f.canonical_text for f in scan.findings}
    assert "alice@xinghe.com" in found
    assert "13812345678" in found

    md_out = tmp_path / "notice_masked.md"
    res_md = pipe.apply_file(proj.id, pdf_path, md_out, scan.findings, pdf_output_format="md")
    assert res_md.self_check.passed is True
    md_text = md_out.read_text(encoding="utf-8")
    assert "alice@xinghe.com" not in md_text
    assert "[邮箱_01]" in md_text

    docx_out = tmp_path / "notice_masked.docx"
    res_docx = pipe.apply_file(proj.id, pdf_path, docx_out, scan.findings, pdf_output_format="docx")
    assert res_docx.self_check.passed is True
    store.close()
