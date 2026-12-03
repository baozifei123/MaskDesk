from pathlib import Path
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook

from maskdesk.api.server import create_app
from maskdesk.detectors.l2_onnx_ner import OnnxNerDetector
from maskdesk.models import MaskMode
from maskdesk.pipeline import MaskDeskPipeline
from maskdesk.storage.workspace import WorkspaceStore


def _inject_word_parts(src_docx: Path, dst_docx: Path) -> None:
    """Create a realistic Word/WPS .docx containing footnotes.xml, comments.xml, and an external hyperlink rel."""
    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:footnote w:id="1"><w:p><w:r><w:t>脚注说明：杭州星河科技有限公司（电话13812345678）</w:t></w:r></w:p></w:footnote>'
        '</w:footnotes>'
    ).encode("utf-8")

    comments_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:comment w:id="0" w:author="审核员"><w:p><w:r><w:t>请复核星河科技的合同条款</w:t></w:r></w:p></w:comment>'
        '</w:comments>'
    ).encode("utf-8")

    with ZipFile(src_docx, "r") as zin, ZipFile(dst_docx, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                insert = (
                    '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                    '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                )
                data = text.replace("</Types>", insert + "</Types>").encode("utf-8")
            elif item.filename == "word/_rels/document.xml.rels":
                text = data.decode("utf-8")
                rels = (
                    '<Relationship Id="rId901" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
                    '<Relationship Id="rId902" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
                    '<Relationship Id="rId903" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com" TargetMode="External"/>'
                )
                data = text.replace("</Relationships>", rels + "</Relationships>").encode("utf-8")
            zout.writestr(item, data)
        zout.writestr("word/footnotes.xml", footnotes_xml)
        zout.writestr("word/comments.xml", comments_xml)


def test_real_docx_with_footnotes_comments_and_external_hyperlink(tmp_path: Path):
    base_docx = tmp_path / "base.docx"
    real_docx = tmp_path / "real_with_notes.docx"
    masked_docx = tmp_path / "masked.docx"
    restored_docx = tmp_path / "restored.docx"

    doc = Document()
    doc.add_paragraph("正文：甲方与杭州星河科技有限公司签约。")
    doc.save(str(base_docx))
    _inject_word_parts(base_docx, real_docx)

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("真实Word测试")
    pipe = MaskDeskPipeline(store)

    # Scan must NOT crash on generic Part (footnotes/comments) or external hyperlink rel!
    scan = pipe.scan_file(proj.id, real_docx)
    found = {f.canonical_text for f in scan.findings}
    assert "杭州星河科技有限公司" in found
    assert "13812345678" in found
    assert "星河科技" in next(f.aliases for f in scan.findings if f.canonical_text == "杭州星河科技有限公司")

    # Apply mask -> footnotes & comments XML blobs must also be masked with 0 residual!
    res = pipe.apply_file(proj.id, real_docx, masked_docx, scan.findings, mode=MaskMode.REVERSIBLE)
    assert res.self_check.passed is True

    with ZipFile(masked_docx, "r") as z:
        fn_xml = z.read("word/footnotes.xml").decode("utf-8")
        cm_xml = z.read("word/comments.xml").decode("utf-8")
        assert "杭州星河科技有限公司" not in fn_xml
        assert "13812345678" not in fn_xml
        assert "[公司_01]" in fn_xml
        assert "星河科技" not in cm_xml
        assert "[公司_01]" in cm_xml

    # Restore -> footnotes & comments restored back!
    pipe.restore_file(proj.id, masked_docx, restored_docx)
    with ZipFile(restored_docx, "r") as z:
        fn_xml = z.read("word/footnotes.xml").decode("utf-8")
        assert "杭州星河科技有限公司" in fn_xml
        assert "13812345678" in fn_xml
    store.close()


def test_empty_excel_sheet_does_not_crash(tmp_path: Path):
    xlsx = tmp_path / "with_empty.xlsx"
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "空表"
    # Intentionally leave ws1 completely empty!
    ws2 = wb.create_sheet("明细")
    ws2.append(["客户名称", "联系电话"])
    ws2.append(["杭州星河科技有限公司", "13812345678"])
    wb.save(str(xlsx))
    wb.close()

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("空Excel测试")
    pipe = MaskDeskPipeline(store)
    scan = pipe.scan_file(proj.id, xlsx)
    assert "杭州星河科技有限公司" in {f.canonical_text for f in scan.findings}
    store.close()


def test_l2_ner_long_mixed_ascii_text_never_overflows_512_tokens():
    model_dir = Path(__file__).resolve().parents[1] / "models" / "ner_onnx"
    det = OnnxNerDetector(model_dir)
    if not det.available:
        return
    # Dense ASCII + punctuation + Chinese that would exceed 512 tokens without truncation
    long_text = ("ABC-123/XYZ_999; https://foo.bar/a/b/c?x=1&y=2 " * 25) + "由上官文渊在杭州市西湖区文三路90号负责。"
    hits = det.scan(long_text)
    assert any(h.text == "上官文渊" for h in hits)


def test_cors_header_preserved_on_tauri_origin_and_500_errors(tmp_path: Path):
    app = create_app(db_path=tmp_path / "cors.db", session_token="tok")

    @app.get("/api/_force_error")
    def _boom():
        raise RuntimeError("模拟内部异常")

    client = TestClient(app, raise_server_exceptions=False)
    for origin in ("http://tauri.localhost", "https://tauri.localhost"):
        r = client.get("/api/_force_error", headers={"Origin": origin})
        assert r.status_code == 500
        assert r.headers.get("access-control-allow-origin") == origin
        assert "模拟内部异常" in r.json()["detail"]


def test_xlsx_with_heavy_external_links_and_pivot_cache_is_fast_and_stripped(tmp_path: Path):
    base = tmp_path / "base.xlsx"
    bloated = tmp_path / "bloated_revenue.xlsx"
    masked_out = tmp_path / "masked_revenue.xlsx"

    wb = Workbook()
    ws = wb.active
    ws.title = "收入汇总"
    ws.append(["客户名称", "收入金额"])
    ws.append(["杭州星河科技有限公司", 500000])
    wb.save(str(base))
    wb.close()

    # Inject synthetic externalLinks + pivotCache XML blobs into the zip
    with ZipFile(base, "r") as zin, ZipFile(bloated, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/externalLinks/externalLink1.xml", b"<externalLink>SECRET_EXTERNAL_DATA</externalLink>")
        zout.writestr("xl/pivotCache/pivotCacheRecords1.xml", b"<pivotCacheRecords>SECRET_PIVOT_DATA</pivotCacheRecords>")

    store = WorkspaceStore(tmp_path / "vault.db")
    proj = store.create_project("巨型缓存Excel")
    pipe = MaskDeskPipeline(store)

    scan = pipe.scan_file(proj.id, bloated)
    assert any(w.code == "XLSX_HIDDEN_CACHE_STRIPPED" for w in scan.warnings)
    assert "杭州星河科技有限公司" in {f.canonical_text for f in scan.findings}

    res = pipe.apply_file(proj.id, bloated, masked_out, scan.findings, mode=MaskMode.REVERSIBLE)
    assert res.self_check.passed is True
    # Verify hidden externalLinks & pivotCache are completely stripped from exported xlsx!
    with ZipFile(masked_out, "r") as z:
        names = [n.lower() for n in z.namelist()]
        assert not any(n.startswith("xl/externallinks/") for n in names)
        assert not any(n.startswith("xl/pivotcache/") for n in names)
    store.close()
