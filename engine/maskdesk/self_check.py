from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple
from xml.etree import ElementTree as ET

from maskdesk.documents.docx_doc import inspect_docx_metadata
from maskdesk.documents.ocr_doc import IMAGE_EXTENSIONS, ocr_extract_text
from maskdesk.documents.pptx_doc import inspect_pptx_metadata
from maskdesk.documents.xlsx_doc import inspect_xlsx_metadata
from maskdesk.models import RiskWarning, SelfCheckHit, SelfCheckReport

_OOXML_EXTENSIONS = {".docx", ".xlsx", ".pptx"}


def _snippet(text: str, start: int, end: int, radius: int = 16) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    s = text[left:right].replace("\n", " ").strip()
    if left > 0:
        s = "…" + s
    if right < len(text):
        s = s + "…"
    return s


def _scan_chunks_for_terms(
    chunks: Sequence[Tuple[str, str]],
    terms: Sequence[str],
    max_hits: int = 50,
) -> List[SelfCheckHit]:
    hits: List[SelfCheckHit] = []
    valid_terms = [t for t in sorted(set(terms), key=len, reverse=True) if t]
    if not valid_terms:
        return hits

    pattern = re.compile("|".join(re.escape(t) for t in valid_terms))
    for location, text in chunks:
        for m in pattern.finditer(text):
            hits.append(
                SelfCheckHit(
                    term=m.group(0),
                    location=location,
                    snippet=_snippet(text, m.start(), m.end()),
                )
            )
            if len(hits) >= max_hits:
                return hits
    return hits


def _extract_raw_ooxml_zip_chunks(path: Path) -> List[Tuple[str, str]]:
    """Non-circular adversarial check: inspect EVERY .xml and .rels member inside an OOXML ZIP container.

    Catches hidden leaks that high-level parsers miss: Track Changes <w:delText>, comment authors,
    hyperlink mailto/URL targets in .rels, Excel headers/footers, defined names, charts, SmartArt,
    slide masters, and docProps/custom.xml!
    """
    chunks: List[Tuple[str, str]] = []
    with zipfile.ZipFile(path, "r") as z:
        for info in z.infolist():
            fn = info.filename
            low = fn.lower()
            if not (low.endswith(".xml") or low.endswith(".rels")):
                continue
            # Guard against huge XML files (>30MB)
            if info.file_size > 30 * 1024 * 1024:
                continue
            raw = z.read(fn)
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                text_fallback = raw.decode("utf-8", errors="ignore")
                if text_fallback.strip():
                    chunks.append((fn, text_fallback))
                continue

            # Collect both element text (joined per paragraph/container so split <w:t> runs still get caught!)
            # and sensitive attribute values (author, Target, name, ref, etc.)
            text_parts: List[str] = []
            for elem in root.iter():
                local_tag = elem.tag.split("}")[-1]
                if elem.text and elem.text.strip():
                    text_parts.append(elem.text)
                elif local_tag in ("p", "row", "si", "r") and text_parts:
                    text_parts.append("\n")
                for attr_k, attr_v in elem.attrib.items():
                    if not attr_v:
                        continue
                    attr_local = attr_k.split("}")[-1].lower()
                    if attr_local in ("author", "target", "name", "display", "tooltip", "title", "creator"):
                        text_parts.append(f" [{attr_local}={attr_v}] ")

            joined = "".join(text_parts).strip()
            if joined:
                chunks.append((fn, joined))
    return chunks


def run_text_self_check(
    masked_text: str,
    selected_terms: Iterable[str],
    warnings: Optional[List[RiskWarning]] = None,
) -> SelfCheckReport:
    terms = sorted(set(t for t in selected_terms if t))
    hits = _scan_chunks_for_terms([("text", masked_text)], terms)
    return SelfCheckReport(
        passed=len(hits) == 0,
        checked_terms=len(terms),
        residual_hits=hits,
        metadata_clean=True,
        metadata_issues=[],
        warnings=list(warnings or []),
    )


def run_file_self_check(
    output_path: Path,
    selected_terms: Iterable[str],
    warnings: Optional[List[RiskWarning]] = None,
) -> SelfCheckReport:
    """Adversarial post-export verification: raw ZIP XML penetration scan for Office + OCR check for images."""
    terms = sorted(set(t for t in selected_terms if t))
    ext = output_path.suffix.lower()
    metadata_issues: List[str] = []
    chunks: List[Tuple[str, str]] = []

    if ext in _OOXML_EXTENSIONS:
        # Non-circular raw ZIP scan catches every XML/rels corner inside .docx/.xlsx/.pptx
        chunks = _extract_raw_ooxml_zip_chunks(output_path)
        if ext == ".docx":
            metadata_issues = inspect_docx_metadata(output_path)
        elif ext == ".pptx":
            metadata_issues = inspect_pptx_metadata(output_path)
        elif ext == ".xlsx":
            metadata_issues = inspect_xlsx_metadata(output_path)
    elif ext in IMAGE_EXTENSIONS:
        ocr_after = ocr_extract_text(str(output_path))
        chunks = [(output_path.name, ocr_after)]
    elif ext == ".pdf":
        import numpy as np
        import pymupdf

        doc = pymupdf.open(str(output_path))
        try:
            meta = doc.metadata or {}
            for key in ("author", "creator", "title", "subject", "keywords"):
                val = str(meta.get(key) or "").strip()
                if val:
                    metadata_issues.append(f"PDF 元数据 {key} 未清空：{val[:40]}")
            toc = doc.get_toc()
            if toc:
                chunks.append(("pdf:toc", "\n".join(str(t[1]) for t in toc)))
            for pno, page in enumerate(doc, start=1):
                txt = page.get_text("text").strip()
                if txt:
                    chunks.append((f"pdf:page_{pno}", txt))
                elif len(page.get_images()) > 0:
                    # Verify scanned PDF page pixels via post-redaction OCR
                    pix = page.get_pixmap(dpi=128, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n).copy()
                    pix = None
                    ocr_txt = ocr_extract_text(arr).strip()
                    del arr
                    if ocr_txt:
                        chunks.append((f"pdf:page_{pno}_ocr", ocr_txt))
                for link in page.get_links() or []:
                    uri = str(link.get("uri") or "")
                    if uri:
                        chunks.append((f"pdf:page_{pno}_link", uri))
                for annot in page.annots() or []:
                    info = annot.info or {}
                    a_txt = f"{info.get('title', '')} {info.get('content', '')}".strip()
                    if a_txt:
                        chunks.append((f"pdf:page_{pno}_annot", a_txt))
        finally:
            doc.close()
    else:
        chunks = [(output_path.name, output_path.read_text(encoding="utf-8"))]

    hits = _scan_chunks_for_terms(chunks, terms)
    metadata_clean = len(metadata_issues) == 0
    return SelfCheckReport(
        passed=(len(hits) == 0 and metadata_clean),
        checked_terms=len(terms),
        residual_hits=hits,
        metadata_clean=metadata_clean,
        metadata_issues=metadata_issues,
        warnings=list(warnings or []),
    )
