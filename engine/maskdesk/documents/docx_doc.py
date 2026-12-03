from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from docx import Document
from docx.oxml.ns import qn
from lxml import etree as lxml_etree

from maskdesk.models import NumericOptions, NumericSecret, RiskWarning, WarningSeverity
from maskdesk.transforms.masking import apply_replacements_to_text
from maskdesk.transforms.numeric import (
    scale_text_amounts,
    shift_text_dates,
    unscale_text_amounts,
    unshift_text_dates,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W_P = qn("w:p")
W_R = qn("w:r")
W_T = qn("w:t")
W_DEL_TEXT = qn("w:delText")
W_AUTHOR = qn("w:author")
W_TXBX = qn("w:txbxContent")
W_INS = qn("w:ins")
W_DEL = qn("w:del")
W_DRAWING = qn("w:drawing")
W_PICT = qn("w:pict")
W_OBJECT = qn("w:object")


def _direct_paragraph_t_elements(p_elem) -> List:
    """Collect <w:t> nodes belonging directly to this paragraph (not nested textboxes or deletions)."""
    t_elems: List = []

    def _walk(node) -> None:
        for child in node:
            tag = child.tag
            if tag in (W_TXBX, W_DEL):
                continue
            if tag == W_T:
                t_elems.append(child)
            elif tag != W_P:
                _walk(child)

    _walk(p_elem)
    return t_elems


def _mask_deleted_text_and_authors(root, pairs: Sequence[Tuple[str, str]], strip_authors: bool) -> int:
    """Mask Track Changes <w:delText> and anonymize w:author attributes on revisions/comments."""
    replaced = 0
    for dt in root.iter(W_DEL_TEXT):
        if dt.text:
            new_txt, cnt = apply_replacements_to_text(dt.text, pairs)
            if cnt > 0:
                dt.text = new_txt
                replaced += cnt
    if strip_authors:
        for elem in root.iter():
            if W_AUTHOR in elem.attrib and elem.attrib[W_AUTHOR]:
                elem.attrib[W_AUTHOR] = "已脱敏"
    return replaced


def _mask_external_hyperlink_rels(doc: Document, pairs: Sequence[Tuple[str, str]]) -> int:
    """Mask sensitive email/company strings inside external hyperlink relationship targets (e.g. mailto:...)."""
    replaced = 0
    for rel in doc.part.rels.values():
        if getattr(rel, "is_external", False) and getattr(rel, "_target", None):
            old_target = str(rel._target)
            new_target, cnt = apply_replacements_to_text(old_target, pairs)
            if cnt > 0:
                rel._target = new_target
                replaced += cnt
    return replaced


def _iter_all_paragraphs_xml(root) -> Iterable:
    """Yield every <w:p> element in a part XML tree (body, tables, nested tables, textboxes)."""
    yield from root.iter(W_P)


def _iter_document_xml_roots(doc: Document) -> List[Tuple[str, object, Optional[object]]]:
    """Collect all XML roots in a DOCX: body, headers/footers, comments, footnotes, endnotes.

    Returns tuples of (label, xml_root, blob_part_to_reserialize_or_None).
    """
    roots: List[Tuple[str, object, Optional[object]]] = [("body", doc.element.body, None)]
    seen_parts = {id(doc.part)}

    for idx, section in enumerate(doc.sections, start=1):
        hf_list = [
            (f"section{idx}_header", section.header),
            (f"section{idx}_first_header", section.first_page_header),
            (f"section{idx}_even_header", section.even_page_header),
            (f"section{idx}_footer", section.footer),
            (f"section{idx}_first_footer", section.first_page_footer),
            (f"section{idx}_even_footer", section.even_page_footer),
        ]
        for label, hf in hf_list:
            try:
                if hf is not None and not hf.is_linked_to_previous:
                    part = hf.part
                    if id(part) not in seen_parts:
                        seen_parts.add(id(part))
                        roots.append((label, hf._element, None))
            except Exception:
                continue

    # Inspect comments, footnotes, and endnotes parts (python-docx loads these as generic blob Parts!)
    for rel in doc.part.rels.values():
        if getattr(rel, "is_external", False):
            continue
        rel_lower = rel.reltype.lower()
        if not rel_lower.endswith(("/comments", "/footnotes", "/endnotes")):
            continue
        part = rel.target_part
        if id(part) in seen_parts:
            continue
        seen_parts.add(id(part))
        part_label = (
            "footnotes"
            if rel_lower.endswith("/footnotes")
            else ("endnotes" if rel_lower.endswith("/endnotes") else "comments")
        )
        if hasattr(part, "_element") and part._element is not None:
            roots.append((part_label, part._element, None))
        elif hasattr(part, "blob") and part.blob:
            try:
                parsed_root = lxml_etree.fromstring(part.blob)
                roots.append((part_label, parsed_root, part))
            except Exception:
                continue

    return roots


def _extract_paragraph_text(p_elem) -> str:
    return "".join(t.text or "" for t in _direct_paragraph_t_elements(p_elem))


def _replace_in_paragraph_preserve_runs(
    p_elem,
    pairs: Sequence[Tuple[str, str]],
    post_transform: Optional[Callable[[str], str]] = None,
) -> int:
    """Replace sensitive strings across run boundaries while preserving run formatting."""
    t_elems = _direct_paragraph_t_elements(p_elem)
    if not t_elems:
        return 0
    full_text = "".join(t.text or "" for t in t_elems)
    if not full_text:
        return 0

    replaced_count = 0
    if pairs:
        ordered = sorted(
            [(src, dst) for src, dst in pairs if src],
            key=lambda kv: len(kv[0]),
            reverse=True,
        )
        if ordered:
            lookup = dict(ordered)
            pattern = re.compile("|".join(re.escape(src) for src, _ in ordered))
            matches = list(pattern.finditer(full_text))
            if matches:
                # Build span table for each <w:t>
                spans: List[Tuple[int, int, object]] = []
                cursor = 0
                for t in t_elems:
                    txt = t.text or ""
                    spans.append((cursor, cursor + len(txt), t))
                    cursor += len(txt)

                # Apply matches right-to-left so offsets stay valid
                for m in reversed(matches):
                    start, end = m.start(), m.end()
                    replacement = lookup[m.group(0)]
                    replaced_count += 1
                    first_touched = True
                    for s_start, s_end, t_node in spans:
                        if s_end <= start or s_start >= end:
                            continue
                        cur_txt = t_node.text or ""
                        local_start = max(0, start - s_start)
                        local_end = min(len(cur_txt), end - s_start)
                        if first_touched:
                            t_node.text = cur_txt[:local_start] + replacement + cur_txt[local_end:]
                            first_touched = False
                        else:
                            t_node.text = cur_txt[:local_start] + cur_txt[local_end:]
                        # Ensure xml:space="preserve" when whitespace leads/trails
                        if t_node.text and (t_node.text[0].isspace() or t_node.text[-1].isspace()):
                            t_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")

    if post_transform is not None:
        # Re-read concatenated text for optional amount scaling / date shifting
        after_text = "".join(t.text or "" for t in t_elems)
        transformed = post_transform(after_text)
        if transformed != after_text:
            # Apply transformed text into the first non-empty run and clear rest
            t_elems[0].text = transformed
            for t in t_elems[1:]:
                t.text = ""

    return replaced_count


def _collect_docx_warnings(doc: Document) -> List[RiskWarning]:
    warnings: List[RiskWarning] = []
    ins_count = 0
    del_count = 0
    img_count = 0
    ole_count = 0

    for label, root, _ in _iter_document_xml_roots(doc):
        ins_count += len(list(root.iter(W_INS)))
        del_count += len(list(root.iter(W_DEL)))
        img_count += len(list(root.iter(W_DRAWING))) + len(list(root.iter(W_PICT)))
        ole_count += len(list(root.iter(W_OBJECT)))

    if ins_count > 0 or del_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="DOCX_TRACK_CHANGES",
                location="Word 修订记录",
                message=f"检测到 {ins_count} 处修订插入与 {del_count} 处修订删除，修订历史可能残留原始敏感信息，建议在 Word 中接受/拒绝修订后再脱敏。",
            )
        )
    if img_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="DOCX_EMBEDDED_IMAGES",
                location="Word 嵌入图片/图形",
                message=f"检测到 {img_count} 处嵌入图片或绘图对象，当前离线文本引擎无法识别图片内文字，请人工确认是否存在敏感截图/印章。",
            )
        )
    if ole_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="DOCX_OLE_OBJECTS",
                location="Word 嵌入对象",
                message=f"检测到 {ole_count} 处 OLE 嵌入对象（如内嵌 Excel/附件），请单独提取并脱敏。",
            )
        )
    return warnings


def strip_docx_metadata(doc: Document) -> None:
    props = doc.core_properties
    props.author = ""
    props.last_modified_by = ""
    props.title = ""
    props.subject = ""
    props.comments = ""
    props.category = ""
    props.keywords = ""
    props.content_status = ""
    props.identifier = ""
    props.version = ""

    # Clear app.xml Company / Manager properties if present
    for rel in doc.part.package.rels.values():
        if getattr(rel, "is_external", False):
            continue
        if "extended-properties" in rel.reltype:
            part = rel.target_part
            try:
                root = ET.fromstring(part.blob)
                changed = False
                for elem in root:
                    local = elem.tag.split("}")[-1]
                    if local in ("Company", "Manager") and elem.text:
                        elem.text = ""
                        changed = True
                if changed:
                    part._blob = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            except ET.ParseError:
                pass


def inspect_docx_metadata(path: Path) -> List[str]:
    doc = Document(str(path))
    issues: List[str] = []
    props = doc.core_properties
    for field in ("author", "last_modified_by", "title", "subject", "comments", "keywords"):
        val = getattr(props, field, "")
        if val and str(val).strip():
            issues.append(f"core.{field}={val}")
    return issues


def _validate_ooxml_file(path: Path, expected_ext: str = ".docx") -> None:
    """Provide clear Chinese diagnostics for 0-byte, encrypted, or legacy-renamed Office files."""
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path.name}")
    size = path.stat().st_size
    if size == 0:
        raise ValueError(f"文件为空（0 字节），无法解析：{path.name}")
    with path.open("rb") as f:
        magic = f.read(8)
    if magic.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise ValueError(
            f"{path.name} 已设密码加密，或是旧版二进制 .doc/.xls 直接改了后缀名，请先解除密码或另存为标准 {expected_ext}"
        )
    if not magic.startswith(b"PK\x03\x04"):
        raise ValueError(f"{path.name} 不是有效的标准 {expected_ext} 文档（文件头损坏或非 OOXML 格式）")


def extract_docx_all_text(path: Path) -> Tuple[str, List[Tuple[str, str]], List[RiskWarning]]:
    """Extract text chunks with locations and structural warnings from a DOCX file."""
    _validate_ooxml_file(path, ".docx")
    doc = Document(str(path))
    chunks: List[Tuple[str, str]] = []
    for label, root, _ in _iter_document_xml_roots(doc):
        for p in _iter_all_paragraphs_xml(root):
            txt = _extract_paragraph_text(p).strip()
            if txt:
                chunks.append((label, txt))
    full_text = "\n".join(txt for _, txt in chunks)
    warnings = _collect_docx_warnings(doc)
    return full_text, chunks, warnings


def scan_docx(path: Path) -> Tuple[str, List[RiskWarning]]:
    full_text, _, warnings = extract_docx_all_text(path)
    return full_text, warnings


def apply_docx_mask(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    numeric_options: Optional[NumericOptions] = None,
    numeric_secret: Optional[NumericSecret] = None,
    strip_metadata: bool = True,
) -> Tuple[int, List[RiskWarning]]:
    doc = Document(str(input_path))
    warnings = _collect_docx_warnings(doc)

    post_fn: Optional[Callable[[str], str]] = None
    if numeric_options and numeric_secret and (
        numeric_options.enable_amount_scaling or numeric_options.enable_date_shift
    ):
        def _post(txt: str) -> str:
            res = txt
            if numeric_options.enable_amount_scaling:
                res = scale_text_amounts(res, numeric_secret.scale_factor)
            if numeric_options.enable_date_shift:
                res = shift_text_dates(res, numeric_secret.date_shift_days)
            return res

        post_fn = _post

    total_replaced = 0
    for _, root, blob_part in _iter_document_xml_roots(doc):
        part_replaced = 0
        for p in _iter_all_paragraphs_xml(root):
            part_replaced += _replace_in_paragraph_preserve_runs(p, pairs, post_fn)
        part_replaced += _mask_deleted_text_and_authors(root, pairs, strip_authors=strip_metadata)
        total_replaced += part_replaced
        if blob_part is not None and (part_replaced > 0 or post_fn is not None or strip_metadata):
            blob_part._blob = lxml_etree.tostring(
                root, encoding="utf-8", xml_declaration=True, standalone=True
            )

    total_replaced += _mask_external_hyperlink_rels(doc, pairs)

    if strip_metadata:
        strip_docx_metadata(doc)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return total_replaced, warnings


def restore_docx(
    input_path: Path,
    output_path: Path,
    restore_pairs: Sequence[Tuple[str, str]],
    numeric_secret: Optional[NumericSecret] = None,
    reverse_amounts: bool = False,
    reverse_dates: bool = False,
) -> int:
    doc = Document(str(input_path))
    post_fn: Optional[Callable[[str], str]] = None
    if numeric_secret and (reverse_amounts or reverse_dates):
        def _post(txt: str) -> str:
            res = txt
            if reverse_amounts:
                res = unscale_text_amounts(res, numeric_secret.scale_factor)
            if reverse_dates:
                res = unshift_text_dates(res, numeric_secret.date_shift_days)
            return res

        post_fn = _post

    total_replaced = 0
    for _, root, blob_part in _iter_document_xml_roots(doc):
        part_replaced = 0
        for p in _iter_all_paragraphs_xml(root):
            part_replaced += _replace_in_paragraph_preserve_runs(p, restore_pairs, post_fn)
        total_replaced += part_replaced
        if blob_part is not None and (part_replaced > 0 or post_fn is not None):
            blob_part._blob = lxml_etree.tostring(
                root, encoding="utf-8", xml_declaration=True, standalone=True
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return total_replaced


def export_docx_to_markdown(docx_path: Path, md_path: Path) -> None:
    """Export a masked DOCX into clean Markdown suitable for external AI ingestion."""
    doc = Document(str(docx_path))
    lines: List[str] = [f"# {docx_path.stem}", ""]
    for p in doc.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        style = (p.style.name or "").lower() if p.style else ""
        if "heading 1" in style:
            lines.append(f"## {txt}")
        elif "heading 2" in style:
            lines.append(f"### {txt}")
        elif "heading" in style:
            lines.append(f"#### {txt}")
        else:
            lines.append(txt)
        lines.append("")

    for t_idx, table in enumerate(doc.tables, start=1):
        rows = [[cell.text.replace("\n", " ").strip() for cell in row.cells] for row in table.rows]
        if not rows:
            continue
        lines.append(f"### 表格 {t_idx}")
        header = rows[0]
        lines.append("| " + " | ".join(header) + " |")
        lines.append("| " + " | ".join(["---"] * len(header)) + " |")
        for r in rows[1:]:
            lines.append("| " + " | ".join(r) + " |")
        lines.append("")

    for label, root, _ in _iter_document_xml_roots(doc):
        if label in ("footnotes", "endnotes"):
            note_texts = [_extract_paragraph_text(p).strip() for p in _iter_all_paragraphs_xml(root)]
            note_texts = [t for t in note_texts if t]
            if note_texts:
                lines.append(f"### {label}")
                for nt in note_texts:
                    lines.append(f"- {nt}")
                lines.append("")

    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
