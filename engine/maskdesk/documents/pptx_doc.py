from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from maskdesk.documents.docx_doc import _validate_ooxml_file
from maskdesk.models import NumericOptions, NumericSecret, RiskWarning, WarningSeverity
from maskdesk.transforms.numeric import (
    scale_text_amounts,
    shift_text_dates,
    unscale_text_amounts,
    unshift_text_dates,
)


def _iter_shapes(shapes) -> Iterable:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shapes(shape.shapes)
        else:
            yield shape


def _iter_slide_text_paragraphs(slide) -> Iterable[Tuple[str, object]]:
    for shape in _iter_shapes(slide.shapes):
        if shape.has_text_frame:
            for p in shape.text_frame.paragraphs:
                yield ("shape", p)
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    for p in cell.text_frame.paragraphs:
                        yield ("table", p)
    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
        for p in slide.notes_slide.notes_text_frame.paragraphs:
            yield ("notes", p)


def _replace_in_pptx_paragraph(
    paragraph,
    pairs: Sequence[Tuple[str, str]],
    post_transform: Optional[Callable[[str], str]] = None,
) -> int:
    runs = list(paragraph.runs)
    if not runs:
        return 0
    full_text = "".join(r.text or "" for r in runs)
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
                spans: List[Tuple[int, int, object]] = []
                cursor = 0
                for r in runs:
                    txt = r.text or ""
                    spans.append((cursor, cursor + len(txt), r))
                    cursor += len(txt)

                for m in reversed(matches):
                    start, end = m.start(), m.end()
                    replacement = lookup[m.group(0)]
                    replaced_count += 1
                    first_touched = True
                    for s_start, s_end, run_obj in spans:
                        if s_end <= start or s_start >= end:
                            continue
                        cur_txt = run_obj.text or ""
                        local_start = max(0, start - s_start)
                        local_end = min(len(cur_txt), end - s_start)
                        if first_touched:
                            run_obj.text = cur_txt[:local_start] + replacement + cur_txt[local_end:]
                            first_touched = False
                        else:
                            run_obj.text = cur_txt[:local_start] + cur_txt[local_end:]

    if post_transform is not None:
        after_text = "".join(r.text or "" for r in runs)
        transformed = post_transform(after_text)
        if transformed != after_text:
            runs[0].text = transformed
            for r in runs[1:]:
                r.text = ""

    return replaced_count


def _collect_pptx_warnings(prs: Presentation) -> List[RiskWarning]:
    warnings: List[RiskWarning] = []
    picture_count = 0
    for slide in prs.slides:
        for shape in _iter_shapes(slide.shapes):
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                picture_count += 1
    if picture_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="PPTX_EMBEDDED_IMAGES",
                location="PPT 嵌入图片",
                message=f"演示文稿包含 {picture_count} 张嵌入图片，文本引擎无法处理图片内文字/Logo，请人工核查。",
            )
        )
    return warnings


def strip_pptx_metadata(prs: Presentation) -> None:
    props = prs.core_properties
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


def inspect_pptx_metadata(path: Path) -> List[str]:
    prs = Presentation(str(path))
    issues: List[str] = []
    props = prs.core_properties
    for field in ("author", "last_modified_by", "title", "subject", "comments", "keywords"):
        val = getattr(props, field, "")
        if val and str(val).strip():
            issues.append(f"pptx.{field}={val}")
    return issues


def _iter_presentation_paragraphs(prs: Presentation) -> Iterable[Tuple[str, object]]:
    for s_idx, slide in enumerate(prs.slides, start=1):
        for loc, p in _iter_slide_text_paragraphs(slide):
            yield (f"slide{s_idx}:{loc}", p)
    for m_idx, master in enumerate(prs.slide_masters, start=1):
        for shape in _iter_shapes(master.shapes):
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    yield (f"master{m_idx}", p)
        for l_idx, layout in enumerate(master.slide_layouts, start=1):
            for shape in _iter_shapes(layout.shapes):
                if shape.has_text_frame:
                    for p in shape.text_frame.paragraphs:
                        yield (f"master{m_idx}_layout{l_idx}", p)


def extract_pptx_all_text(path: Path) -> Tuple[str, List[Tuple[str, str]], List[RiskWarning]]:
    _validate_ooxml_file(path, ".pptx")
    prs = Presentation(str(path))
    warnings = _collect_pptx_warnings(prs)
    chunks: List[Tuple[str, str]] = []
    for loc, p in _iter_presentation_paragraphs(prs):
        txt = "".join(r.text or "" for r in p.runs).strip()
        if txt:
            chunks.append((loc, txt))
    full_text = "\n".join(txt for _, txt in chunks)
    return full_text, chunks, warnings


def scan_pptx(path: Path) -> Tuple[str, List[RiskWarning]]:
    full_text, _, warnings = extract_pptx_all_text(path)
    return full_text, warnings


def apply_pptx_mask(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    numeric_options: Optional[NumericOptions] = None,
    numeric_secret: Optional[NumericSecret] = None,
    strip_metadata: bool = True,
) -> Tuple[int, List[RiskWarning]]:
    _validate_ooxml_file(input_path, ".pptx")
    prs = Presentation(str(input_path))
    warnings = _collect_pptx_warnings(prs)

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

    total = 0
    for _, p in _iter_presentation_paragraphs(prs):
        total += _replace_in_pptx_paragraph(p, pairs, post_fn)

    if strip_metadata:
        strip_pptx_metadata(prs)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_path))
    return total, warnings


def restore_pptx(
    input_path: Path,
    output_path: Path,
    restore_pairs: Sequence[Tuple[str, str]],
    numeric_secret: Optional[NumericSecret] = None,
    reverse_amounts: bool = False,
    reverse_dates: bool = False,
) -> int:
    _validate_ooxml_file(input_path, ".pptx")
    prs = Presentation(str(input_path))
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

    total = 0
    for _, p in _iter_presentation_paragraphs(prs):
        total += _replace_in_pptx_paragraph(p, restore_pairs, post_fn)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_path))
    return total


def export_pptx_to_markdown(pptx_path: Path, md_path: Path) -> None:
    prs = Presentation(str(pptx_path))
    lines: List[str] = [f"# {pptx_path.stem}", ""]
    for s_idx, slide in enumerate(prs.slides, start=1):
        lines.append(f"## Slide {s_idx}")
        for loc, p in _iter_slide_text_paragraphs(slide):
            txt = "".join(r.text or "" for r in p.runs).strip()
            if not txt:
                continue
            prefix = "> [备注] " if loc == "notes" else "- "
            lines.append(f"{prefix}{txt}")
        lines.append("")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
