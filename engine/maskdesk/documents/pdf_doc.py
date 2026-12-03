from __future__ import annotations

import io
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np
import pymupdf
from docx import Document
from PIL import Image

from maskdesk.documents.docx_doc import strip_docx_metadata
from maskdesk.documents.ocr_doc import (
    _visual_width,
    apply_manual_boxes_to_pil,
    is_ocr_available,
    ocr_extract_text,
    ocr_image_boxes,
    redact_pil_image,
)
from maskdesk.models import (
    ImageMaskStyle,
    ManualRedactionBox,
    MaskMode,
    NumericOptions,
    NumericSecret,
    RiskWarning,
    WarningSeverity,
)
from maskdesk.transforms.masking import apply_replacements_to_text
from maskdesk.transforms.numeric import scale_text_amounts, shift_text_dates

# Bounded LRU cache so Step 3 (apply_pdf_mask) reuses Step 1 scanned OCR text instantly
# instead of re-OCR'ing 30+ pages a second time!
_PDF_CACHE_LOCK = threading.Lock()
_PDF_SCAN_CACHE: "OrderedDict[Tuple[str, int, int, bool], Tuple[str, List[RiskWarning]]]" = OrderedDict()
_PDF_CACHE_MAX = 16


def clear_pdf_ocr_cache() -> None:
    with _PDF_CACHE_LOCK:
        _PDF_SCAN_CACHE.clear()


def scan_pdf(
    path: Path,
    enable_ocr: bool = True,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[str, List[RiskWarning]]:
    """Extract text from PDFs, automatically invoking offline RapidOCR on scanned image pages."""
    if cancel_check and cancel_check():
        raise InterruptedError("用户已取消扫描")

    try:
        st = path.stat()
        cache_key = (str(path.resolve()), st.st_mtime_ns, st.st_size, enable_ocr)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _PDF_CACHE_LOCK:
            cached = _PDF_SCAN_CACHE.get(cache_key)
            if cached is not None:
                _PDF_SCAN_CACHE.move_to_end(cache_key)
                return cached[0], [w.model_copy(deep=True) for w in cached[1]]

    doc = pymupdf.open(str(path))
    if doc.needs_pass:
        doc.close()
        raise ValueError("该 PDF 已加密保护，请先解除密码后再脱敏")

    pages_text: List[str] = []
    warnings: List[RiskWarning] = []
    ocr_pages: List[int] = []
    skipped_scanned_pages: List[int] = []
    ocr_ready, _ = is_ocr_available() if enable_ocr else (False, "")
    total_pages = len(doc)

    try:
        for idx, page in enumerate(doc, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("用户已取消扫描")
            if progress_cb and total_pages > 1:
                progress_cb(idx, total_pages)
            txt = page.get_text("text").strip()
            images = page.get_images()
            if len(txt) < 20 and len(images) > 0:
                if enable_ocr and ocr_ready:
                    # 128 DPI + zero-copy numpy RGB buffer: skips PNG encode/decode & cuts pixel work ~21%
                    pix = page.get_pixmap(dpi=128, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n).copy()
                    pix = None  # immediately drop the rendered bitmap reference
                    ocr_txt = ocr_extract_text(arr).strip()
                    del arr
                    if ocr_txt:
                        pages_text.append(f"<!-- Page {idx} (OCR) -->\n{ocr_txt}")
                        ocr_pages.append(idx)
                        continue
                skipped_scanned_pages.append(idx)
            if txt:
                pages_text.append(f"<!-- Page {idx} -->\n{txt}")
    finally:
        doc.close()

    if ocr_pages:
        plist = ", ".join(str(p) for p in ocr_pages[:10])
        suffix = "…" if len(ocr_pages) > 10 else ""
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.INFO,
                code="PDF_OCR_APPLIED",
                location=f"PDF 第 {plist}{suffix} 页",
                message=f"检测到 {len(ocr_pages)} 页扫描件，已通过本地离线 RapidOCR 自动提取文字，请重点核对手写体或印章遮挡文字。",
            )
        )

    if skipped_scanned_pages:
        page_list = ", ".join(str(p) for p in skipped_scanned_pages[:10])
        suffix = "…" if len(skipped_scanned_pages) > 10 else ""
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.HIGH,
                code="PDF_SCANNED_PAGES",
                location=f"PDF 第 {page_list}{suffix} 页",
                message=f"检测到 {len(skipped_scanned_pages)} 页疑似扫描件但未能提取文字，请人工核查。",
            )
        )

    joined = "\n\n".join(pages_text)
    if cache_key is not None:
        with _PDF_CACHE_LOCK:
            _PDF_SCAN_CACHE[cache_key] = (joined, [w.model_copy(deep=True) for w in warnings])
            _PDF_SCAN_CACHE.move_to_end(cache_key)
            while len(_PDF_SCAN_CACHE) > _PDF_CACHE_MAX:
                _PDF_SCAN_CACHE.popitem(last=False)

    return joined, warnings


def _compact_pdf_token(token: str) -> str:
    """Shorten a semantic token like '[人物_01]' -> '[人1]' when a tiny PDF box cannot fit >=5pt font."""
    m = re.match(r"^\[([一-鿿A-Za-z]{1,4})_0*(\d+)(?:_.*)?\]$", token.strip())
    if m:
        return f"[{m.group(1)[0]}{m.group(2)}]"
    return "***"


def _fit_pdf_redaction_text(
    rect: pymupdf.Rect, replacement: str, is_irreversible: bool
) -> Tuple[str, float]:
    """Compute auto-scaled font size (>=5pt) for fixed PDF box, falling back to compact token if too narrow."""
    box_h = max(6.0, float(rect.height))
    box_w = max(8.0, float(rect.width))
    vis_w = max(1.0, _visual_width(replacement))
    fit_fs = min(box_h * 0.78, box_w / (vis_w * 0.56))
    if fit_fs >= 5.0:
        return replacement, round(min(11.0, fit_fs), 1)
    compact = "***" if is_irreversible else _compact_pdf_token(replacement)
    c_vis = max(1.0, _visual_width(compact))
    c_fs = min(box_h * 0.75, box_w / (c_vis * 0.56))
    return compact, round(max(4.5, min(9.5, c_fs)), 1)


def _apply_pdf_native_redaction(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    mode: MaskMode = MaskMode.REVERSIBLE,
    image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
    enable_ocr: bool = True,
    manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
) -> Tuple[int, List[RiskWarning]]:
    """True format-preserving .pdf -> .pdf destructive redaction (text layer + scanned pages + manual stamp boxes)."""
    doc = pymupdf.open(str(input_path))
    if doc.needs_pass:
        doc.close()
        raise ValueError("该 PDF 已加密保护，请先解除密码后再脱敏")

    ordered = sorted(
        [(src, dst) for src, dst in pairs if src],
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    ocr_ready, _ = is_ocr_available() if enable_ocr else (False, "")
    is_irreversible = mode == MaskMode.IRREVERSIBLE
    use_black_box = is_irreversible and image_mask_style == ImageMaskStyle.BLACK

    boxes_by_page: dict[int, List[ManualRedactionBox]] = {}
    for mb in manual_boxes or []:
        boxes_by_page.setdefault(mb.page, []).append(mb)

    total_replaced = 0
    scanned_redacted_pages: List[int] = []
    manual_redacted_count = 0
    warnings: List[RiskWarning] = []

    try:
        # 1) Scrub bookmarks / TOC titles
        toc = doc.get_toc()
        if toc and ordered:
            new_toc = []
            toc_changed = False
            for entry in toc:
                title = str(entry[1])
                masked_title, cnt = apply_replacements_to_text(title, ordered)
                if cnt > 0:
                    toc_changed = True
                    total_replaced += cnt
                    entry = list(entry)
                    entry[1] = masked_title
                new_toc.append(entry)
            if toc_changed:
                doc.set_toc(new_toc)

        # 2) Process each page (native text redaction OR scanned-page pixel redaction)
        page_count = len(doc)
        for pno in range(page_count):
            page = doc[pno]
            page_num_1 = pno + 1
            page_manual = boxes_by_page.get(page_num_1, [])
            txt = page.get_text("text").strip()
            images = page.get_images()

            # Scanned raster page -> OCR + pixel redaction + manual stamp boxes + replace page!
            if len(txt) < 20 and len(images) > 0:
                need_ocr = enable_ocr and ocr_ready and bool(ordered)
                if need_ocr or page_manual:
                    pix = page.get_pixmap(dpi=144, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n).copy()
                    pix = None
                    boxes = ocr_image_boxes(arr) if need_ocr else []
                    pil_img = Image.fromarray(arr)
                    del arr
                    red_cnt = redact_pil_image(pil_img, boxes, ordered, style=image_mask_style) if boxes else 0
                    man_cnt = apply_manual_boxes_to_pil(pil_img, page_manual, style=image_mask_style) if page_manual else 0
                    if red_cnt > 0 or man_cnt > 0:
                        total_replaced += red_cnt + man_cnt
                        manual_redacted_count += man_cnt
                        scanned_redacted_pages.append(page_num_1)
                        buf = io.BytesIO()
                        pil_img.save(buf, format="JPEG", quality=90)
                        img_bytes = buf.getvalue()
                        pil_img.close()
                        rect = page.rect
                        doc.delete_page(pno)
                        new_page = doc.new_page(pno=pno, width=rect.width, height=rect.height)
                        new_page.insert_image(rect, stream=img_bytes)
                        continue
                    pil_img.close()
                continue

            # Native text-layer page -> destructive physical character deletion via apply_redactions()
            if ordered:
                # Scrub hyperlinks (e.g. mailto:chenmy@xinghe.com)
                for link in list(page.get_links()):
                    uri = str(link.get("uri") or "")
                    if uri:
                        new_uri, lcnt = apply_replacements_to_text(uri, ordered)
                        if lcnt > 0:
                            page.delete_link(link)
                            total_replaced += lcnt

                # Scrub sticky-note / popup annotations
                for annot in list(page.annots() or []):
                    info = annot.info or {}
                    content = str(info.get("content") or "")
                    title = str(info.get("title") or "")
                    _, c1 = apply_replacements_to_text(content, ordered)
                    _, c2 = apply_replacements_to_text(title, ordered)
                    if c1 > 0 or c2 > 0:
                        page.delete_annot(annot)
                        total_replaced += c1 + c2

                # Search & physically redact every sensitive term in the page text layer
                page_hits = 0
                covered_rects: List[pymupdf.Rect] = []
                for src, dst in ordered:
                    rects = page.search_for(src)
                    for r in rects:
                        if any(
                            cr.intersects(r)
                            and (cr & r).get_area() >= 0.75 * max(1e-3, r.get_area())
                            for cr in covered_rects
                        ):
                            continue
                        covered_rects.append(r)
                        page_hits += 1
                        if use_black_box:
                            page.add_redact_annot(
                                r,
                                text="",
                                fill=(0.07, 0.09, 0.10),
                            )
                        else:
                            label_text, fs = _fit_pdf_redaction_text(r, dst, is_irreversible)
                            text_col = (0.12, 0.12, 0.12) if is_irreversible else (0.06, 0.46, 0.43)
                            page.add_redact_annot(
                                r,
                                text=label_text,
                                fontname="china-ss",
                                fontsize=fs,
                                fill=(1.0, 1.0, 1.0),
                                text_color=text_col,
                            )

                if page_hits > 0:
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
                    total_replaced += page_hits

            # Apply manual redaction boxes (red stamps, handwritten signatures, logos) on text PDF pages!
            if page_manual:
                pw, ph = float(page.rect.width), float(page.rect.height)
                man_added = 0
                for mb in page_manual:
                    nx1, nx2 = sorted((max(0.0, min(1.0, mb.x1)), max(0.0, min(1.0, mb.x2))))
                    ny1, ny2 = sorted((max(0.0, min(1.0, mb.y1)), max(0.0, min(1.0, mb.y2))))
                    mrect = pymupdf.Rect(nx1 * pw, ny1 * ph, nx2 * pw, ny2 * ph)
                    if mrect.width < 3 or mrect.height < 3:
                        continue
                    man_added += 1
                    if image_mask_style == ImageMaskStyle.TOKEN_BOX:
                        lbl = f"[{mb.label or '已遮挡'}]"
                        page.add_redact_annot(
                            mrect,
                            text=lbl,
                            fontname="china-ss",
                            fontsize=min(11.0, max(6.0, mrect.height * 0.45)),
                            fill=(1.0, 1.0, 1.0),
                            text_color=(0.72, 0.11, 0.11),
                        )
                    else:
                        page.add_redact_annot(
                            mrect,
                            text="",
                            fill=(0.07, 0.09, 0.10),
                        )
                if man_added > 0:
                    # PDF_REDACT_IMAGE_PIXELS physically erases pixels inside embedded stamp/signature images!
                    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
                    total_replaced += man_added
                    manual_redacted_count += man_added

        # 3) Nuclear metadata & hidden object purge
        doc.set_metadata({})
        try:
            doc.del_xml_metadata()
        except Exception:
            pass
        try:
            doc.scrub(
                attached_files=True,
                clean_pages=True,
                embedded_files=True,
                hidden_text=True,
                javascript=True,
                metadata=True,
                thumbnails=True,
                xml_metadata=True,
            )
        except Exception:
            pass

        output_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(output_path), garbage=4, deflate=True, clean=True)
    finally:
        doc.close()

    if scanned_redacted_pages:
        plist = ", ".join(str(p) for p in scanned_redacted_pages[:10])
        suffix = "…" if len(scanned_redacted_pages) > 10 else ""
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.INFO,
                code="PDF_SCANNED_REDACTED",
                location=f"PDF 第 {plist}{suffix} 页",
                message=f"已对 {len(scanned_redacted_pages)} 页扫描页执行像素级打码并原版面重封装为 PDF。",
            )
        )
    if manual_redacted_count > 0:
        warnings.append(
            RiskWarning(
                severity=WarningSeverity.INFO,
                code="PDF_MANUAL_BOXES_REDACTED",
                location=output_path.name,
                message=f"已对 {manual_redacted_count} 处手动框选区域（公章/签名/Logo）执行物理像素销毁。",
            )
        )

    return total_replaced, warnings


def export_pdf_to_markdown(pdf_path: Path, md_path: Path, enable_ocr: bool = True) -> None:
    """Export an already-masked PDF into a clean AI-ready companion Markdown file."""
    text, _ = scan_pdf(pdf_path, enable_ocr=enable_ocr)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(text, encoding="utf-8")


def apply_pdf_mask(
    input_path: Path,
    output_path: Path,
    pairs: Sequence[Tuple[str, str]],
    output_format: str = "pdf",
    numeric_options: Optional[NumericOptions] = None,
    numeric_secret: Optional[NumericSecret] = None,
    enable_ocr: bool = True,
    mode: MaskMode = MaskMode.REVERSIBLE,
    image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
    manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
) -> Tuple[int, List[RiskWarning]]:
    """Mask a PDF in native .pdf format (default) or export to clean .md / .txt / .docx."""
    fmt = output_format.lower().lstrip(".")
    if fmt == "pdf":
        return _apply_pdf_native_redaction(
            input_path=input_path,
            output_path=output_path,
            pairs=pairs,
            mode=mode,
            image_mask_style=image_mask_style,
            enable_ocr=enable_ocr,
            manual_boxes=manual_boxes,
        )

    raw_text, warnings = scan_pdf(input_path, enable_ocr=enable_ocr)
    masked, count = apply_replacements_to_text(raw_text, pairs)

    if numeric_options and numeric_secret:
        if numeric_options.enable_amount_scaling:
            masked = scale_text_amounts(masked, numeric_secret.scale_factor)
        if numeric_options.enable_date_shift:
            masked = shift_text_dates(masked, numeric_secret.date_shift_days)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "docx":
        out_doc = Document()
        for block in masked.split("\n"):
            if block.startswith("<!-- Page ") and block.endswith("-->"):
                continue
            out_doc.add_paragraph(block)
        strip_docx_metadata(out_doc)
        out_doc.save(str(output_path))
    else:
        output_path.write_text(masked, encoding="utf-8")

    return count, warnings
