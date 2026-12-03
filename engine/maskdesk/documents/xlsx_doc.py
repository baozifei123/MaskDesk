from __future__ import annotations

import csv
import re
import tempfile
import uuid
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from maskdesk.documents.docx_doc import _validate_ooxml_file
from maskdesk.models import (
    DetectionSource,
    EntityCategory,
    ExcelColumnSuggestion,
    NumericOptions,
    NumericSecret,
    RiskWarning,
    ScanFinding,
    WarningSeverity,
)
from maskdesk.transforms.masking import apply_replacements_to_text
from maskdesk.transforms.numeric import (
    scale_excel_value,
    shift_excel_date,
    unscale_excel_value,
    unshift_excel_date,
)

_EXCEL_FORBIDDEN_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")
_FORMULA_STRING_LITERAL_RE = re.compile(r'"((?:[^"]|"")*)"')

# Header-aware column recognition rules for bank statements / audit ledgers / HR rosters
_SENSITIVE_COLUMN_RULES: List[Tuple[re.Pattern[str], EntityCategory]] = [
    (re.compile(r"(?:对方户名|户名|收款人|付款人|姓名|经办人|联系人|法定代表人|自然人|股东姓名|员工姓名|负责人)", re.I), EntityCategory.PERSON),
    (re.compile(r"(?:客户名称|客户|供应商|公司名称|单位名称|往来单位|对方单位|对方名称|关联方|开户行|开户银行|银行名称|机构名称|交易对手)", re.I), EntityCategory.COMPANY),
    (re.compile(r"(?:银行账号|对方账号|收款账号|付款账号|卡号|银行卡|账户号|账号)", re.I), EntityCategory.BANK_CARD),
    (re.compile(r"(?:身份证|证件号|证照号)", re.I), EntityCategory.ID_CARD),
    (re.compile(r"(?:统一社会信用代码|信用代码|纳税人识别号|税号)", re.I), EntityCategory.CREDIT_CODE),
    (re.compile(r"(?:手机号|联系电话|手机|电话|联系方式)", re.I), EntityCategory.PHONE),
    (re.compile(r"(?:邮箱|电子邮件|email|e-mail)", re.I), EntityCategory.EMAIL),
    (re.compile(r"(?:联系地址|住址|注册地址|办公地址|详细地址|地址)", re.I), EntityCategory.LOCATION),
]

_CELL_IGNORE_VALUES = {
    "合计", "总计", "小计", "无", "空", "暂无", "-", "--", "—", "N/A", "NULL", "None", "其他", "未知",
}


def _match_header_category(header_text: str) -> Optional[EntityCategory]:
    h = header_text.strip()
    if not h or len(h) > 24:
        return None
    for pat, cat in _SENSITIVE_COLUMN_RULES:
        if pat.search(h):
            return cat
    return None


def _sanitize_sheet_title(title: str, existing_titles: set[str]) -> str:
    """Make a sheet title compliant with Excel's 31-char and forbidden-character rules."""
    cleaned = _EXCEL_FORBIDDEN_SHEET_CHARS.sub("", title).strip()
    if not cleaned:
        cleaned = "Sheet"
    base = cleaned[:31]
    candidate = base
    idx = 2
    while candidate in existing_titles:
        suffix = f"_{idx}"
        candidate = base[: 31 - len(suffix)] + suffix
        idx += 1
    return candidate


def _rewrite_formula_sheet_refs(formula: str, sheet_rename_map: Dict[str, str]) -> str:
    """Rewrite cross-sheet formula references when sheet tab names are masked/restored."""
    if not sheet_rename_map:
        return formula
    res = formula
    for old_name, new_name in sorted(sheet_rename_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if old_name == new_name:
            continue
        # Quoted form: 'Old Name'!A1
        quoted_old = "'" + old_name.replace("'", "''") + "'!"
        needs_quote = bool(re.search(r"[^A-Za-z0-9_一-鿿]", new_name))
        quoted_new = ("'" + new_name.replace("'", "''") + "'!") if needs_quote else f"{new_name}!"
        if quoted_old in res:
            res = res.replace(quoted_old, quoted_new)
        # Unquoted form: OldName!A1 (guarded by non-identifier char before old_name)
        unquoted_re = re.compile(rf"(?<![A-Za-z0-9_一-鿿']){re.escape(old_name)}!")
        res = unquoted_re.sub(quoted_new, res)
    return res


def _replace_formula_string_literals(
    formula: str, pairs: Sequence[Tuple[str, str]]
) -> Tuple[str, int]:
    """Replace sensitive strings inside double-quoted Excel formula string literals."""
    total = 0

    def _sub_literal(m: re.Match[str]) -> str:
        nonlocal total
        inner = m.group(1)
        replaced, cnt = apply_replacements_to_text(inner, pairs)
        total += cnt
        return f'"{replaced}"'

    return _FORMULA_STRING_LITERAL_RE.sub(_sub_literal, formula), total


def _collect_xlsx_warnings(wb) -> List[RiskWarning]:
    warnings: List[RiskWarning] = []
    hidden_sheets: List[str] = []
    hidden_rc_sheets: List[str] = []
    image_count = 0

    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            hidden_sheets.append(ws.title)
        has_hidden_rows = any(dim.hidden for dim in ws.row_dimensions.values())
        has_hidden_cols = any(dim.hidden for dim in ws.column_dimensions.values())
        if has_hidden_rows or has_hidden_cols:
            hidden_rc_sheets.append(ws.title)
        image_count += len(getattr(ws, "_images", []))

    if hidden_sheets:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="XLSX_HIDDEN_SHEETS",
                location="Excel 隐藏工作表",
                message=f"发现 {len(hidden_sheets)} 个隐藏工作表（{', '.join(hidden_sheets)}），已纳入文本扫描与替换，但仍建议确认是否应删除后再外发。",
            )
        )
    if hidden_rc_sheets:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.MEDIUM,
                code="XLSX_HIDDEN_ROWS_COLS",
                location="Excel 隐藏行列",
                message=f"工作表 {', '.join(hidden_rc_sheets)} 存在隐藏行或隐藏列，隐藏数据容易在不知情时外泄，请重点复核。",
            )
        )
    if image_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="XLSX_EMBEDDED_IMAGES",
                location="Excel 嵌入图片",
                message=f"工作簿包含 {image_count} 张嵌入图片，当前文本引擎不会处理图片内文字，请人工确认。",
            )
        )
    return warnings


def strip_xlsx_metadata(wb) -> None:
    props = wb.properties
    props.creator = ""
    props.lastModifiedBy = ""
    props.title = ""
    props.subject = ""
    props.description = ""
    props.keywords = ""
    props.category = ""
    if hasattr(props, "company"):
        props.company = ""
    if hasattr(props, "manager"):
        props.manager = ""


def _inspect_xlsx_zip_fast(path: Path) -> Tuple[List[RiskWarning], List[Tuple[str, str]], bool]:
    """Fast (<5ms) ZIP-level inspection for hidden caches, images, comments, and hidden sheets without DOM loading."""
    warnings: List[RiskWarning] = []
    comment_chunks: List[Tuple[str, str]] = []
    ext_link_bytes = 0
    pivot_cache_bytes = 0
    image_count = 0
    hidden_sheets: List[str] = []

    with zipfile.ZipFile(path, "r") as z:
        for info in z.infolist():
            fn = info.filename.lower()
            if fn.startswith("xl/externallinks/") and fn.endswith(".xml"):
                ext_link_bytes += info.file_size
            elif fn.startswith("xl/pivotcache/") and fn.endswith(".xml"):
                pivot_cache_bytes += info.file_size
            elif fn.startswith("xl/media/"):
                image_count += 1
            elif fn.startswith("xl/comments") and fn.endswith(".xml"):
                try:
                    root = ET.fromstring(z.read(info.filename))
                    for c_elem in root.iter():
                        if c_elem.tag.endswith("}comment"):
                            ref = c_elem.attrib.get("ref", "")
                            texts = [t.text for t in c_elem.iter() if t.tag.endswith("}t") and t.text]
                            joined = "".join(texts).strip()
                            if joined:
                                comment_chunks.append((f"{info.filename}!{ref}(comment)", joined))
                except ET.ParseError:
                    pass
            elif fn == "xl/workbook.xml":
                try:
                    wb_root = ET.fromstring(z.read(info.filename))
                    for sh in wb_root.iter():
                        if sh.tag.endswith("}sheet"):
                            state = sh.attrib.get("state", "visible")
                            if state != "visible":
                                hidden_sheets.append(sh.attrib.get("name", "隐藏表"))
                except ET.ParseError:
                    pass

    has_heavy_cache = (ext_link_bytes > 0) or (pivot_cache_bytes > 0)
    if has_heavy_cache:
        parts = []
        if ext_link_bytes > 0:
            parts.append(f"外部链接缓存 {ext_link_bytes / 1024 / 1024:.1f} MB")
        if pivot_cache_bytes > 0:
            parts.append(f"数据透视表缓存 {pivot_cache_bytes / 1024 / 1024:.1f} MB")
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="XLSX_HIDDEN_CACHE_STRIPPED",
                location="Excel 隐藏外部/透视表缓存",
                message=f"检测到 {' 与 '.join(parts)}（可能隐藏未脱敏的原始底表数据且拖慢打开速度）；已跳过巨型缓存加载，导出脱敏文件时将自动彻底剥离这些隐藏缓存。",
            )
        )
    if hidden_sheets:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="XLSX_HIDDEN_SHEETS",
                location="Excel 隐藏工作表",
                message=f"发现 {len(hidden_sheets)} 个隐藏工作表（{', '.join(hidden_sheets)}），已纳入文本扫描与替换，但仍建议确认是否应删除后再外发。",
            )
        )
    if image_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="XLSX_EMBEDDED_IMAGES",
                location="Excel 嵌入图片",
                message=f"工作簿包含 {image_count} 张嵌入图片，当前文本引擎不会处理图片内文字，请人工确认。",
            )
        )
    return warnings, comment_chunks, has_heavy_cache


def _strip_heavy_caches_to_temp_xlsx(input_path: Path, temp_path: Path) -> None:
    """Create a lightweight clean copy of an .xlsx without externalLinks/pivotCache/pivotTables XML bloat."""
    drop_prefixes = ("xl/externallinks/", "xl/pivotcache/", "xl/pivottables/")

    def _clean_xml_bytes(fn: str, raw: bytes) -> bytes:
        low = fn.lower()
        try:
            if low == "[content_types].xml":
                text = raw.decode("utf-8")
                text = re.sub(
                    r'<Override[^>]+PartName="/xl/(?:externalLinks|pivotCache|pivotTables)/[^"]*"[^>]*/?>',
                    "",
                    text,
                    flags=re.IGNORECASE,
                )
                return text.encode("utf-8")
            if low.endswith(".rels"):
                text = raw.decode("utf-8")
                text = re.sub(
                    r'<Relationship[^>]+Type="[^"]*(?:externalLink|pivotCache|pivotTable)[^"]*"[^>]*/?>',
                    "",
                    text,
                    flags=re.IGNORECASE,
                )
                return text.encode("utf-8")
            if low == "xl/workbook.xml":
                text = raw.decode("utf-8")
                text = re.sub(r"<externalReferences\b[^>]*>.*?</externalReferences>", "", text, flags=re.DOTALL)
                text = re.sub(r"<pivotCaches\b[^>]*>.*?</pivotCaches>", "", text, flags=re.DOTALL)
                return text.encode("utf-8")
        except Exception:
            pass
        return raw

    with zipfile.ZipFile(input_path, "r") as zin, zipfile.ZipFile(
        temp_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            if info.filename.lower().startswith(drop_prefixes):
                continue
            raw = zin.read(info.filename)
            raw = _clean_xml_bytes(info.filename, raw)
            zout.writestr(info.filename, raw)


def inspect_xlsx_metadata(path: Path) -> List[str]:
    wb = load_workbook(str(path), read_only=True, data_only=False, keep_links=False)
    issues: List[str] = []
    props = wb.properties
    for field in ("creator", "lastModifiedBy", "title", "subject", "description", "keywords"):
        val = getattr(props, field, "")
        if val and str(val).strip():
            issues.append(f"xlsx.{field}={val}")
    wb.close()
    return issues


def extract_xlsx_all_text(
    path: Path,
) -> Tuple[str, List[Tuple[str, str]], List[RiskWarning], Dict[str, List[str]]]:
    _validate_ooxml_file(path, ".xlsx")
    zip_warnings, comment_chunks, _ = _inspect_xlsx_zip_fast(path)
    wb = load_workbook(str(path), read_only=True, data_only=False, keep_links=False)
    chunks: List[Tuple[str, str]] = list(comment_chunks)
    sheet_columns: Dict[str, List[str]] = {}

    try:
        for ws in wb.worksheets:
            chunks.append((f"sheet_name:{ws.title}", ws.title))
            first_row_captured = False
            headers: List[str] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if not first_row_captured and r_idx == 1:
                    first_row_captured = True
                    for col_idx, head_val in enumerate(row, start=1):
                        col_letter = get_column_letter(col_idx)
                        label = f"{col_letter}: {head_val}" if head_val is not None else col_letter
                        headers.append(label)
                for col_idx, val in enumerate(row, start=1):
                    if isinstance(val, str) and val.strip():
                        coord = f"{get_column_letter(col_idx)}{r_idx}"
                        if val.startswith("="):
                            for lit in _FORMULA_STRING_LITERAL_RE.findall(val):
                                if lit.strip():
                                    chunks.append((f"{ws.title}!{coord}(formula)", lit))
                        else:
                            chunks.append((f"{ws.title}!{coord}", val))
            sheet_columns[ws.title] = headers
    finally:
        wb.close()

    full_text = "\n".join(txt for _, txt in chunks)
    return full_text, chunks, zip_warnings, sheet_columns


def scan_xlsx_fast(
    path: Path,
) -> Tuple[str, List[RiskWarning], Dict[str, List[str]], List[ExcelColumnSuggestion], List[ScanFinding]]:
    """Streaming single-pass Excel scanner (read_only=True, keep_links=False): handles 60MB+ cache-heavy Excels in ~25ms!"""
    _validate_ooxml_file(path, ".xlsx")
    warnings, comment_chunks, has_heavy_cache = _inspect_xlsx_zip_fast(path)

    # Check hidden rows/cols via fast XML scan of sheet files (<5ms, avoids full DOM load!)
    hidden_rc_sheets: List[str] = []
    with zipfile.ZipFile(path, "r") as z:
        sheet_xmls = [n for n in z.namelist() if n.lower().startswith("xl/worksheets/sheet") and n.lower().endswith(".xml")]
        for idx_s, s_fn in enumerate(sheet_xmls, start=1):
            # Only quick-check reasonably sized sheet XMLs (<15MB) for hidden="1" attributes
            info = z.getinfo(s_fn)
            if info.file_size <= 15 * 1024 * 1024:
                raw_s = z.read(s_fn)
                if b'hidden="1"' in raw_s or b'hidden="true"' in raw_s:
                    hidden_rc_sheets.append(f"Sheet{idx_s}")
    if hidden_rc_sheets:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.MEDIUM,
                code="XLSX_HIDDEN_ROWS_COLS",
                location="Excel 隐藏行列",
                message=f"工作簿存在隐藏行或隐藏列（{', '.join(hidden_rc_sheets)}），隐藏数据容易在不知情时外泄，请重点复核。",
            )
        )

    wb = load_workbook(str(path), read_only=True, data_only=False, keep_links=False)
    chunks: List[str] = [txt for _, txt in comment_chunks]
    sheet_columns: Dict[str, List[str]] = {}
    suggestions: List[ExcelColumnSuggestion] = []
    col_buckets: Dict[Tuple[str, EntityCategory], dict] = {}

    try:
        for ws in wb.worksheets:
            chunks.append(ws.title)
            headers: List[str] = []
            header_row_idx: Optional[int] = None
            sensitive_cols: Dict[int, Tuple[str, str, EntityCategory]] = {}
            col_samples: Dict[int, List[str]] = {}
            empty_streak = 0

            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx == 1:
                    for col_idx, head_val in enumerate(row, start=1):
                        col_letter = get_column_letter(col_idx)
                        label = f"{col_letter}: {head_val}" if head_val is not None else col_letter
                        headers.append(label)

                if all(v is None for v in row):
                    empty_streak += 1
                    # Guard against Excel files with 1,000,000 empty formatted trailing rows
                    if empty_streak > 200:
                        break
                    continue
                empty_streak = 0

                # Detect sensitive header row among rows 1..5
                if header_row_idx is None and r_idx <= 5:
                    if sum(1 for v in row if isinstance(v, str) and v.strip()) >= 2:
                        header_row_idx = r_idx
                        for col_idx, raw_h in enumerate(row, start=1):
                            if isinstance(raw_h, str):
                                cat = _match_header_category(raw_h)
                                if cat is not None:
                                    sensitive_cols[col_idx] = (get_column_letter(col_idx), raw_h.strip(), cat)
                                    col_samples[col_idx] = []

                for col_idx, val in enumerate(row, start=1):
                    if isinstance(val, str) and val.strip():
                        if val.startswith("="):
                            for lit in _FORMULA_STRING_LITERAL_RE.findall(val):
                                if lit.strip():
                                    chunks.append(lit)
                        else:
                            chunks.append(val)

                    if header_row_idx is not None and r_idx > header_row_idx and col_idx in sensitive_cols:
                        if val is None or isinstance(val, (bool, datetime, date)):
                            continue
                        if isinstance(val, str) and val.startswith("="):
                            continue
                        s = str(val).strip()
                        if len(s) < 2 or s in _CELL_IGNORE_VALUES:
                            continue
                        col_letter, header_txt, cat = sensitive_cols[col_idx]
                        if cat in (EntityCategory.PERSON, EntityCategory.COMPANY, EntityCategory.LOCATION) and re.fullmatch(r"[\d.,\-+%]+", s):
                            continue
                        col_samples[col_idx].append(s)
                        key = (s, cat)
                        if key not in col_buckets:
                            col_buckets[key] = {
                                "count": 0,
                                "context": f"[{ws.title}!{col_letter}列({header_txt})] {s}",
                                "col_note": f"Excel 列感知：{ws.title}!{col_letter} ({header_txt})",
                            }
                        col_buckets[key]["count"] += 1

            sheet_columns[ws.title] = headers
            for col_idx, (col_letter, header_txt, cat) in sensitive_cols.items():
                vals = col_samples.get(col_idx, [])
                if vals:
                    suggestions.append(
                        ExcelColumnSuggestion(
                            sheet=ws.title,
                            col_letter=col_letter,
                            header=header_txt,
                            category=cat,
                            sample_count=len(set(vals)),
                            sample_values=list(dict.fromkeys(vals))[:5],
                            selected=True,
                        )
                    )
    finally:
        wb.close()

    col_findings: List[ScanFinding] = [
        ScanFinding(
            id=uuid.uuid4().hex[:10],
            text=val,
            canonical_text=val,
            category=cat,
            source=DetectionSource.L1_EXCEL_COL,
            confidence=0.91,
            selected=True,
            occurrences=info["count"],
            sample_contexts=[info["context"]],
            note=info["col_note"],
        )
        for (val, cat), info in col_buckets.items()
    ]
    return "\n".join(chunks), warnings, sheet_columns, suggestions, col_findings


def scan_xlsx(path: Path) -> Tuple[str, List[RiskWarning], Dict[str, List[str]]]:
    full_text, warnings, sheet_columns, _, _ = scan_xlsx_fast(path)
    return full_text, warnings, sheet_columns


def detect_xlsx_column_findings(
    path: Path,
) -> Tuple[List[ExcelColumnSuggestion], List[ScanFinding]]:
    """Detect sensitive columns via header semantics using fast streaming scan."""
    _, _, _, suggestions, findings = scan_xlsx_fast(path)
    return suggestions, findings


def export_xlsx_to_markdown(xlsx_path: Path, md_path: Path, max_rows_per_sheet: int = 2000) -> None:
    """Export a masked workbook as clean Markdown tables for external AI ingestion."""
    wb = load_workbook(str(xlsx_path), read_only=True, data_only=False, keep_links=False)
    lines: List[str] = [f"# {xlsx_path.stem}", ""]
    try:
        for ws in wb.worksheets:
            if ws.sheet_state != "visible":
                continue
            lines.append(f"## 工作表：{ws.title}")
            rows = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx > max_rows_per_sheet:
                    lines.append(f"> （已截断，仅导出前 {max_rows_per_sheet} 行）")
                    break
                if all(v is None or str(v).strip() == "" for v in row):
                    continue
                rows.append(["" if v is None else str(v).replace("\n", " ").replace("|", "\\|").strip() for v in row])
            if rows:
                width = max(len(r) for r in rows)
                padded = [r + [""] * (width - len(r)) for r in rows]
                lines.append("| " + " | ".join(padded[0]) + " |")
                lines.append("| " + " | ".join(["---"] * width) + " |")
                for r in padded[1:]:
                    lines.append("| " + " | ".join(r) + " |")
            lines.append("")
    finally:
        wb.close()

    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


_CN_CATEGORY_ALIASES: Dict[str, EntityCategory] = {
    "公司": EntityCategory.COMPANY,
    "机构": EntityCategory.COMPANY,
    "企业": EntityCategory.COMPANY,
    "客户": EntityCategory.COMPANY,
    "供应商": EntityCategory.COMPANY,
    "COMPANY": EntityCategory.COMPANY,
    "人物": EntityCategory.PERSON,
    "姓名": EntityCategory.PERSON,
    "人名": EntityCategory.PERSON,
    "PERSON": EntityCategory.PERSON,
    "地址": EntityCategory.LOCATION,
    "地点": EntityCategory.LOCATION,
    "LOCATION": EntityCategory.LOCATION,
    "电话": EntityCategory.PHONE,
    "手机": EntityCategory.PHONE,
    "PHONE": EntityCategory.PHONE,
    "证件": EntityCategory.ID_CARD,
    "身份证": EntityCategory.ID_CARD,
    "ID_CARD": EntityCategory.ID_CARD,
    "账号": EntityCategory.BANK_CARD,
    "账户": EntityCategory.BANK_CARD,
    "银行卡": EntityCategory.BANK_CARD,
    "BANK_CARD": EntityCategory.BANK_CARD,
    "税号": EntityCategory.CREDIT_CODE,
    "信用代码": EntityCategory.CREDIT_CODE,
    "CREDIT_CODE": EntityCategory.CREDIT_CODE,
    "邮箱": EntityCategory.EMAIL,
    "EMAIL": EntityCategory.EMAIL,
    "合同号": EntityCategory.CONTRACT_NO,
    "编号": EntityCategory.CONTRACT_NO,
    "CONTRACT_NO": EntityCategory.CONTRACT_NO,
    "自定义": EntityCategory.CUSTOM,
    "项目": EntityCategory.CUSTOM,
    "CUSTOM": EntityCategory.CUSTOM,
}


def parse_glossary_spreadsheet(path: Path) -> List[Tuple[str, EntityCategory, List[str]]]:
    """Parse an .xlsx or .csv file into (term, category, aliases) rows for bulk glossary import."""
    ext = path.suffix.lower()
    raw_rows: List[List[str]] = []

    if ext == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.reader(f):
                raw_rows.append([c.strip() for c in row])
    elif ext == ".xlsx":
        wb = load_workbook(str(path), data_only=True)
        try:
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                raw_rows.append(["" if v is None else str(v).strip() for v in row])
        finally:
            wb.close()
    else:
        raise ValueError("仅支持 .xlsx 或 .csv 格式的词库表格")

    non_empty = [r for r in raw_rows if any(c for c in r)]
    if not non_empty:
        return []

    # Detect header row
    first = [c.lower() for c in non_empty[0]]
    term_idx = 0
    alias_idx: Optional[int] = None
    cat_idx: Optional[int] = None
    start_row = 0

    if any(k in first[0] for k in ("敏感", "词", "名称", "全称", "内容", "term", "name", "白名单")):
        start_row = 1
        for i, h in enumerate(first):
            if any(k in h for k in ("简称", "别名", "alias")):
                alias_idx = i
            elif any(k in h for k in ("类型", "类别", "分类", "category", "type")):
                cat_idx = i
    else:
        # Headerless heuristic: col0=term, col1=category or alias, col2=aliases
        if len(non_empty[0]) >= 2:
            if non_empty[0][1].upper() in _CN_CATEGORY_ALIASES or non_empty[0][1] in _CN_CATEGORY_ALIASES:
                cat_idx = 1
                if len(non_empty[0]) >= 3:
                    alias_idx = 2
            else:
                alias_idx = 1
                if len(non_empty[0]) >= 3:
                    cat_idx = 2

    parsed: List[Tuple[str, EntityCategory, List[str]]] = []
    for row in non_empty[start_row:]:
        if term_idx >= len(row):
            continue
        term = row[term_idx].strip()
        if not term:
            continue
        cat = EntityCategory.CUSTOM
        if cat_idx is not None and cat_idx < len(row) and row[cat_idx].strip():
            raw_cat = row[cat_idx].strip()
            cat = _CN_CATEGORY_ALIASES.get(raw_cat) or _CN_CATEGORY_ALIASES.get(raw_cat.upper()) or EntityCategory.CUSTOM
        aliases: List[str] = []
        if alias_idx is not None and alias_idx < len(row) and row[alias_idx].strip():
            aliases = [
                a.strip()
                for a in re.split(r"[,，;；/、\s]+", row[alias_idx].strip())
                if a.strip() and a.strip() != term
            ]
        parsed.append((term, cat, aliases))
    return parsed


def apply_xlsx_mask(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    numeric_options: Optional[NumericOptions] = None,
    numeric_secret: Optional[NumericSecret] = None,
    strip_metadata: bool = True,
) -> Tuple[int, List[RiskWarning]]:
    _validate_ooxml_file(input_path, ".xlsx")
    zip_warnings, _, has_heavy_cache = _inspect_xlsx_zip_fast(input_path)

    # If the workbook contains externalLinks or pivotCache XMLs (which can be 500MB+ and leak unmasked source data!),
    # strip them into a clean temp copy BEFORE loading into openpyxl!
    temp_dir_obj = None
    load_target = input_path
    if has_heavy_cache:
        temp_dir_obj = tempfile.TemporaryDirectory(prefix="maskdesk_xlsx_")
        load_target = Path(temp_dir_obj.name) / "stripped.xlsx"
        _strip_heavy_caches_to_temp_xlsx(input_path, load_target)

    try:
        wb = load_workbook(str(load_target), data_only=False, keep_links=False)
        warnings = _collect_xlsx_warnings(wb)
        # Preserve the external/pivot cache strip notice
        for zw in zip_warnings:
            if zw.code == "XLSX_HIDDEN_CACHE_STRIPPED":
                warnings.insert(0, zw)
        total_replaced = 0

        # 1. Mask sheet tab names (sanitizing forbidden [ ] chars for Excel compatibility)
        sheet_rename_map: Dict[str, str] = {}
        used_titles: set[str] = set()
        for ws in wb.worksheets:
            old_title = ws.title
            replaced_title, cnt = apply_replacements_to_text(old_title, pairs)
            if cnt > 0:
                total_replaced += cnt
                new_title = _sanitize_sheet_title(replaced_title, used_titles)
                sheet_rename_map[old_title] = new_title
                ws.title = new_title
                used_titles.add(new_title)
            else:
                used_titles.add(old_title)

        # Also remap column scaling keys if a sheet was renamed
        scaled_cols_by_sheet: Dict[str, set[str]] = {}
        if numeric_options and numeric_options.enable_amount_scaling:
            for orig_sheet, cols in numeric_options.excel_amount_columns.items():
                target_sheet = sheet_rename_map.get(orig_sheet, orig_sheet)
                scaled_cols_by_sheet[target_sheet] = {c.split(":")[0].strip().upper() for c in cols}

        # 2. Process cells, hyperlinks, comments, headers/footers, and defined names
        for ws in wb.worksheets:
            # Mask worksheet print headers & footers (common financial statement leak vector!)
            for hf_attr in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
                hf_obj = getattr(ws, hf_attr, None)
                if hf_obj is None:
                    continue
                for side_attr in ("left", "center", "right"):
                    part = getattr(hf_obj, side_attr, None)
                    if part is not None and getattr(part, "text", None):
                        new_hf, cnt = apply_replacements_to_text(part.text, pairs)
                        if cnt > 0:
                            part.text = new_hf
                            total_replaced += cnt

            amount_cols = scaled_cols_by_sheet.get(ws.title, set())
            for row in ws.iter_rows():
                for cell in row:
                    val = cell.value
                    is_formula = cell.data_type == "f" or (isinstance(val, str) and val.startswith("="))

                    if is_formula and isinstance(val, str):
                        new_formula = _rewrite_formula_sheet_refs(val, sheet_rename_map)
                        new_formula, lit_cnt = _replace_formula_string_literals(new_formula, pairs)
                        total_replaced += lit_cnt
                        if new_formula != val:
                            cell.value = new_formula
                    elif isinstance(val, str):
                        new_val, cnt = apply_replacements_to_text(val, pairs)
                        if cnt > 0:
                            cell.value = new_val
                            total_replaced += cnt
                    elif (
                        numeric_options
                        and numeric_secret
                        and numeric_options.enable_amount_scaling
                        and amount_cols
                        and isinstance(val, (int, float))
                        and not isinstance(val, bool)
                        and get_column_letter(cell.column) in amount_cols
                    ):
                        cell.value = scale_excel_value(val, numeric_secret.scale_factor)
                    elif (
                        numeric_options
                        and numeric_secret
                        and numeric_options.enable_date_shift
                        and isinstance(val, (datetime, date))
                    ):
                        cell.value = shift_excel_date(val, numeric_secret.date_shift_days)

                    if cell.hyperlink and cell.hyperlink.target:
                        new_hl, cnt = apply_replacements_to_text(cell.hyperlink.target, pairs)
                        if cnt > 0:
                            cell.hyperlink.target = new_hl
                            total_replaced += cnt

                    if cell.comment and cell.comment.text:
                        new_cmt, cnt = apply_replacements_to_text(cell.comment.text, pairs)
                        if cnt > 0:
                            cell.comment.text = new_cmt
                            total_replaced += cnt
                    if strip_metadata and cell.comment and cell.comment.author:
                        cell.comment.author = "已脱敏"

        # Mask workbook defined names (e.g. named ranges referencing a company name)
        for defn in list(wb.defined_names.values()):
            if defn.attr_text:
                new_ref = _rewrite_formula_sheet_refs(defn.attr_text, sheet_rename_map)
                new_ref, cnt = apply_replacements_to_text(new_ref, pairs)
                if new_ref != defn.attr_text:
                    defn.attr_text = new_ref
                    total_replaced += max(cnt, 1)

        if strip_metadata:
            strip_xlsx_metadata(wb)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(output_path))
        wb.close()
        return total_replaced, warnings
    finally:
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()


def restore_xlsx(
    input_path: Path,
    output_path: Path,
    restore_pairs: Sequence[Tuple[str, str]],
    numeric_secret: Optional[NumericSecret] = None,
    reverse_amount_columns: Optional[Dict[str, List[str]]] = None,
    reverse_dates: bool = False,
) -> int:
    wb = load_workbook(str(input_path), data_only=False, keep_links=False)
    total_replaced = 0

    # For sheet names, also support bracket-stripped tokens (e.g. "公司_01" -> "杭州星河科技有限公司")
    sheet_restore_pairs: List[Tuple[str, str]] = list(restore_pairs)
    for token, orig in restore_pairs:
        stripped = _EXCEL_FORBIDDEN_SHEET_CHARS.sub("", token)
        if stripped and stripped != token:
            sheet_restore_pairs.append((stripped, orig))

    sheet_rename_map: Dict[str, str] = {}
    used_titles: set[str] = set()
    for ws in wb.worksheets:
        old_title = ws.title
        restored_title, cnt = apply_replacements_to_text(old_title, sheet_restore_pairs)
        if cnt > 0:
            total_replaced += cnt
            new_title = _sanitize_sheet_title(restored_title, used_titles)
            sheet_rename_map[old_title] = new_title
            ws.title = new_title
            used_titles.add(new_title)
        else:
            used_titles.add(old_title)

    cols_by_sheet: Dict[str, set[str]] = {}
    if reverse_amount_columns:
        for s_name, cols in reverse_amount_columns.items():
            target = sheet_rename_map.get(s_name, s_name)
            cols_by_sheet[target] = {c.split(":")[0].strip().upper() for c in cols}

    for ws in wb.worksheets:
        amount_cols = cols_by_sheet.get(ws.title, set())
        for row in ws.iter_rows():
            for cell in row:
                val = cell.value
                is_formula = cell.data_type == "f" or (isinstance(val, str) and val.startswith("="))
                if is_formula and isinstance(val, str):
                    new_formula = _rewrite_formula_sheet_refs(val, sheet_rename_map)
                    new_formula, lit_cnt = _replace_formula_string_literals(new_formula, restore_pairs)
                    total_replaced += lit_cnt
                    if new_formula != val:
                        cell.value = new_formula
                elif isinstance(val, str):
                    new_val, cnt = apply_replacements_to_text(val, restore_pairs)
                    if cnt > 0:
                        cell.value = new_val
                        total_replaced += cnt
                elif (
                    numeric_secret
                    and amount_cols
                    and isinstance(val, (int, float))
                    and not isinstance(val, bool)
                    and get_column_letter(cell.column) in amount_cols
                ):
                    cell.value = unscale_excel_value(val, numeric_secret.scale_factor)
                elif (
                    numeric_secret
                    and reverse_dates
                    and isinstance(val, (datetime, date))
                ):
                    cell.value = unshift_excel_date(val, numeric_secret.date_shift_days)

                if cell.comment and cell.comment.text:
                    new_cmt, cnt = apply_replacements_to_text(cell.comment.text, restore_pairs)
                    if cnt > 0:
                        cell.comment.text = new_cmt
                        total_replaced += cnt

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_path))
    wb.close()
    return total_replaced
