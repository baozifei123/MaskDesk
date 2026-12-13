from __future__ import annotations

import gc
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Set, Tuple

from maskdesk.detectors.l1_rules import (
    L1RuleDetector,
    _REGION_PREFIXES,
    generate_company_short_candidates,
)
from maskdesk.documents.docx_doc import (
    apply_docx_mask,
    export_docx_to_markdown,
    restore_docx,
    scan_docx,
)
from maskdesk.documents.ocr_doc import (
    IMAGE_EXTENSIONS,
    apply_image_mask,
    release_ocr_memory,
    scan_image,
)
from maskdesk.documents.pdf_doc import apply_pdf_mask, export_pdf_to_markdown, scan_pdf
from maskdesk.documents.pptx_doc import (
    apply_pptx_mask,
    export_pptx_to_markdown,
    restore_pptx,
    scan_pptx,
)
from maskdesk.documents.text_doc import (
    apply_text_mask,
    read_text_file,
    scan_text,
    write_text_file,
)
from maskdesk.documents.xlsx_doc import (
    apply_xlsx_mask,
    export_xlsx_to_markdown,
    restore_xlsx,
    scan_xlsx_fast,
)
from maskdesk.models import (
    BatchFileOutcome,
    BatchMaskResult,
    BatchRestoreOutcome,
    BatchRestoreResult,
    CustomTerm,
    DetectionSource,
    EntityCategory,
    EntityMapping,
    ExcelColumnSuggestion,
    ImageMaskStyle,
    ManualRedactionBox,
    MaskApplyResult,
    MaskMode,
    NumericOptions,
    RestoreResult,
    RiskWarning,
    ScanFinding,
    ScanResult,
    ScenarioPreset,
    SelfCheckReport,
    WarningSeverity,
)
from maskdesk.self_check import run_file_self_check, run_text_self_check
from maskdesk.storage.workspace import WorkspaceStore
from maskdesk.transforms.masking import (
    build_replacement_pairs,
    build_restore_pairs,
    restore_text,
)

SUPPORTED_EXTENSIONS: Set[str] = {
    ".docx",
    ".xlsx",
    ".pptx",
    ".pdf",
    ".md",
    ".txt",
    *IMAGE_EXTENSIONS,
}

MAX_BATCH_PREVIEW_CHARS = 80_000

# Default selected categories per scenario preset (never locks user overrides)
PRESET_DEFAULT_CATEGORIES: Dict[ScenarioPreset, Set[EntityCategory]] = {
    ScenarioPreset.BUSINESS_CONTRACT: {
        EntityCategory.COMPANY,
        EntityCategory.PERSON,
        EntityCategory.LOCATION,
        EntityCategory.PHONE,
        EntityCategory.ID_CARD,
        EntityCategory.BANK_CARD,
        EntityCategory.CREDIT_CODE,
        EntityCategory.EMAIL,
        EntityCategory.CONTRACT_NO,
        EntityCategory.LICENSE_PLATE,
        EntityCategory.PASSPORT,
        EntityCategory.SECRET,
        EntityCategory.CUSTOM,
    },
    ScenarioPreset.FINANCE_AUDIT: {
        EntityCategory.COMPANY,
        EntityCategory.PERSON,
        EntityCategory.BANK_CARD,
        EntityCategory.CREDIT_CODE,
        EntityCategory.ID_CARD,
        EntityCategory.PHONE,
        EntityCategory.EMAIL,
        EntityCategory.CONTRACT_NO,
        EntityCategory.LOCATION,
        EntityCategory.PASSPORT,
        EntityCategory.SECRET,
        EntityCategory.CUSTOM,
    },
    ScenarioPreset.PERSONAL_PII: {
        EntityCategory.PERSON,
        EntityCategory.PHONE,
        EntityCategory.ID_CARD,
        EntityCategory.BANK_CARD,
        EntityCategory.EMAIL,
        EntityCategory.LOCATION,
        EntityCategory.IP_ADDR,
        EntityCategory.LICENSE_PLATE,
        EntityCategory.PASSPORT,
        EntityCategory.SECRET,
        EntityCategory.CUSTOM,
    },
}

ProgressCallback = Callable[[int, int, str], None]


class ExtraDetector(Protocol):
    """Pluggable interface for L2 ONNX NER or L3 Ollama/OpenAI auditor."""

    def scan(self, text: str) -> List[ScanFinding]: ...


def expand_input_paths(paths: Sequence[Path]) -> List[Path]:
    """Expand mixed file & directory inputs into a sorted deduplicated list of supported files."""
    resolved: List[Path] = []
    seen: Set[Path] = set()
    for p in paths:
        p = Path(p)
        if not p.exists():
            continue
        if p.is_file():
            if p.suffix.lower() in SUPPORTED_EXTENSIONS and p.resolve() not in seen:
                seen.add(p.resolve())
                resolved.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if (
                    child.is_file()
                    and not child.name.startswith("~$")
                    and child.suffix.lower() in SUPPORTED_EXTENSIONS
                    and child.resolve() not in seen
                ):
                    seen.add(child.resolve())
                    resolved.append(child)
    return resolved


def merge_findings(primary: List[ScanFinding], extra: Sequence[ScanFinding]) -> List[ScanFinding]:
    """Merge secondary detector findings with bidirectional L1<->L2 cross-arbitration."""
    by_canonical: Dict[str, ScanFinding] = {f.canonical_text: f.model_copy(deep=True) for f in primary}
    covered_texts: Set[str] = set()
    for f in primary:
        covered_texts.add(f.canonical_text)
        covered_texts.update(f.aliases)

    for item in extra:
        term = item.canonical_text
        if not term:
            continue

        # 1. Exact agreement: cross-verify & boost confidence when L2 confirms L1_BUSINESS
        if term in by_canonical:
            existing = by_canonical[term]
            if existing.source == DetectionSource.L1_BUSINESS and item.source == DetectionSource.L2_NER:
                existing.confidence = max(existing.confidence, 0.98)
                existing.note = (
                    f"{existing.note} · L1+L2 双重确认"
                    if existing.note and "L1+L2" not in existing.note
                    else "L1+L2 双重确认"
                )
            for sf in item.source_files:
                if sf not in existing.source_files:
                    existing.source_files.append(sf)
            for al in item.aliases:
                if al != existing.canonical_text and al not in existing.aliases:
                    existing.aliases.append(al)
            for ctx in item.sample_contexts:
                if len(existing.sample_contexts) < 3 and ctx not in existing.sample_contexts:
                    existing.sample_contexts.append(ctx)
            continue

        if term in covered_texts:
            for existing in by_canonical.values():
                if term in existing.aliases:
                    for sf in item.source_files:
                        if sf not in existing.source_files:
                            existing.source_files.append(sf)
            continue

        # 2. L2 boundary refinement on greedy L1_BUSINESS company heuristics:
        # Only strip leading prefix when it genuinely does NOT start with a Chinese region
        # (e.g. NEVER strip "广州星辰精密" off "广州星辰精密汽车电子股份有限公司" -> "汽车电子股份有限公司"!)
        refined_key: Optional[str] = None
        if item.source == DetectionSource.L2_NER and item.category == EntityCategory.COMPANY and len(term) >= 4:
            for existing_key, existing_val in list(by_canonical.items()):
                if (
                    existing_val.source == DetectionSource.L1_BUSINESS
                    and existing_val.category == EntityCategory.COMPANY
                    and existing_key.endswith(term)
                    and len(existing_key) > len(term)
                ):
                    leading = existing_key[: len(existing_key) - len(term)]
                    starts_with_region = any(leading.startswith(reg) for reg in _REGION_PREFIXES)
                    looks_like_industry_frag = term.startswith(
                        (
                            "汽车电子", "汽车", "电子", "科技", "信息", "软件", "网络", "数据", "智能",
                            "实业", "贸易", "商贸", "投资", "资本", "控股", "集团", "医药", "生物",
                            "能源", "机械", "材料", "工程", "建设", "咨询", "服务", "物流", "通信",
                            "环保", "医疗", "地产", "文化", "传媒", "有限", "股份",
                        )
                    )
                    if (
                        1 <= len(leading) <= 6
                        and not starts_with_region
                        and not looks_like_industry_frag
                    ):
                        refined_key = existing_key
                        break

        if refined_key is not None:
            old_ent = by_canonical.pop(refined_key)
            covered_texts.discard(refined_key)
            new_ent = old_ent.model_copy(deep=True)
            new_ent.text = term
            new_ent.canonical_text = term
            new_ent.confidence = max(old_ent.confidence, 0.95)
            new_ent.note = "L2 已纠偏 L1 前缀边界"
            by_canonical[term] = new_ent
            covered_texts.add(term)
            continue

        # 3. Strong deterministic protection: never let shorter fragments split valid strong entities
        if any(
            term in existing_key
            and len(existing_key) > len(term)
            and by_canonical[existing_key].category
            in (
                EntityCategory.COMPANY,
                EntityCategory.CREDIT_CODE,
                EntityCategory.ID_CARD,
                EntityCategory.BANK_CARD,
                EntityCategory.PHONE,
                EntityCategory.SECRET,
                EntityCategory.PASSPORT,
                EntityCategory.LICENSE_PLATE,
            )
            for existing_key in by_canonical
        ):
            continue

        by_canonical[term] = item.model_copy(deep=True)
        covered_texts.add(term)
        covered_texts.update(item.aliases)

    # 4. Bidirectional Company Suffix-Fragment Subsumption:
    # If both full company "广州星辰精密汽车电子股份有限公司" and wrapped/partial suffix fragment
    # "汽车电子股份有限公司" exist in EITHER order (e.g. from PDF line breaks or multiple files),
    # subsume the shorter suffix fragment into the full company name!
    company_keys_desc = sorted(
        [k for k, v in by_canonical.items() if v.category == EntityCategory.COMPANY],
        key=len,
        reverse=True,
    )
    to_drop: Set[str] = set()
    for i, short_k in enumerate(company_keys_desc):
        for long_k in company_keys_desc[:i]:
            if long_k in to_drop:
                continue
            if long_k.endswith(short_k) and len(long_k) > len(short_k):
                # Merge occurrences & source_files into the full company name
                parent = by_canonical[long_k]
                frag = by_canonical[short_k]
                parent.occurrences = max(parent.occurrences, frag.occurrences)
                for sf in frag.source_files:
                    if sf not in parent.source_files:
                        parent.source_files.append(sf)
                to_drop.add(short_k)
                break
    for k in to_drop:
        by_canonical.pop(k, None)

    result = list(by_canonical.values())
    result.sort(key=lambda f: (-f.confidence, -f.occurrences, -len(f.text)))
    return result


def diffuse_findings_across_texts(
    findings: List[ScanFinding],
    file_texts: Sequence[Tuple[str, str]],
    whitelist_fn=None,
) -> List[ScanFinding]:
    """Entity diffusion: discover cross-file company short names and recalculate exact occurrences & source_files."""
    combined_masked = "\n".join(txt for _, txt in file_texts)
    for f in sorted(findings, key=lambda x: len(x.canonical_text), reverse=True):
        if f.category == EntityCategory.COMPANY:
            combined_masked = combined_masked.replace(f.canonical_text, " " * len(f.canonical_text))

    for f in findings:
        if f.category == EntityCategory.COMPANY:
            for cand in generate_company_short_candidates(f.canonical_text):
                if whitelist_fn and whitelist_fn(cand):
                    continue
                if cand not in f.aliases and cand in combined_masked:
                    f.aliases.append(cand)
                    combined_masked = combined_masked.replace(cand, " " * len(cand))

    for f in findings:
        terms = [f.canonical_text, *f.aliases]
        total_occ = 0
        files_hit: List[str] = []
        for fname, text in file_texts:
            file_hits = 0
            scratch = text
            for t in sorted(set(terms), key=len, reverse=True):
                if not t:
                    continue
                cnt = scratch.count(t)
                if cnt > 0:
                    file_hits += cnt
                    scratch = scratch.replace(t, " " * len(t))
            if file_hits > 0:
                total_occ += file_hits
                files_hit.append(fname)
        if total_occ > 0:
            f.occurrences = total_occ
        if files_hit:
            f.source_files = files_hit
    findings.sort(key=lambda f: (-f.confidence, -f.occurrences, -len(f.text)))
    return findings


def apply_preset_defaults(
    findings: List[ScanFinding], preset: Optional[ScenarioPreset]
) -> List[ScanFinding]:
    if preset is None:
        return findings
    enabled_cats = PRESET_DEFAULT_CATEGORIES.get(preset)
    if not enabled_cats:
        return findings
    for f in findings:
        if f.source in (DetectionSource.L1_DICTIONARY, DetectionSource.MANUAL, DetectionSource.L1_EXCEL_COL):
            f.selected = True
        else:
            f.selected = (f.category in enabled_cats) and (f.confidence >= 0.75)
    return findings


def _build_audit_report_md(
    project_name: str,
    mode: MaskMode,
    outcomes: Sequence[BatchFileOutcome],
    mappings: Sequence[EntityMapping],
    used_l3_llm: bool,
    llm_model: Optional[str] = None,
) -> str:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    all_passed = all(o.self_check.passed and not o.error for o in outcomes)
    lines: List[str] = [
        "# MaskDesk 脱敏合规体检单",
        "",
        f"- **生成时间**：{now_str}",
        f"- **所属项目**：{project_name}",
        f"- **脱敏模式**：{'可逆脱敏（AI 协作）' if mode == MaskMode.REVERSIBLE else '不可逆打码导出'}",
        f"- **联网与隐私声明**：{'已调用用户指定的 L3 二道审计模型（' + (llm_model or '自定义端点') + '），原文替换与映射均在本机完成' if used_l3_llm else '100% 纯本地离线处理（仅使用本机规则、内置 ONNX NER 与离线 OCR，零外联、零数据上传）'}",
        f"- **总体自检结论**：{'✅ 全部通过（零残留 · 元数据已清空）' if all_passed else '⚠️ 存在告警或失败项，请查看下方明细'}",
        f"- **本批替换实体族数**：{len(mappings)} 个（安全原因，本单据**不含**任何真实明文敏感词）",
        "",
        "## 文件处理与残留自检明细",
        "",
        "| 源文件 | 脱敏产物 | 残留自检 | 元数据清理 | 隐性风险提示 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for o in outcomes:
        src_name = Path(o.input_path).name
        out_name = Path(o.output_path).name if o.output_path else "—"
        if o.error:
            lines.append(f"| {src_name} | 失败 | ❌ {o.error} | — | — |")
            continue
        sc = o.self_check
        sc_badge = "✅ 零残留" if len(sc.residual_hits) == 0 else f"❌ 残留 {len(sc.residual_hits)} 处"
        meta_badge = "✅ 已清空" if sc.metadata_clean else "⚠️ 有残留"
        warn_summary = "；".join(f"{w.location}" for w in o.warnings) if o.warnings else "无"
        lines.append(f"| {src_name} | {out_name} | {sc_badge} | {meta_badge} | {warn_summary} |")

    lines.extend(
        [
            "",
            "> **提示**：请勿将本地加密映射数据库发送给外部 AI。本单据仅记录合规核查结论，可随脱敏稿一同留档。",
        ]
    )
    return "\n".join(lines) + "\n"


class MaskDeskPipeline:
    """High-level orchestrator for single-file and batch scanning, masking, self-check, and restoration."""

    def __init__(
        self,
        store: WorkspaceStore,
        l2_detector: Optional[ExtraDetector] = None,
        l3_auditor: Optional[ExtraDetector] = None,
    ) -> None:
        self.store = store
        self.l2_detector = l2_detector
        self.l3_auditor = l3_auditor

    def _build_l1(self, project_id: str) -> L1RuleDetector:
        custom_terms = self.store.list_custom_terms(project_id)
        whitelist = list(self.store.list_whitelist(project_id))
        if hasattr(self.store, "list_global_whitelist"):
            whitelist.extend(self.store.list_global_whitelist())
        existing_entities = self.store.list_entities(project_id)

        combined_custom = list(custom_terms)
        seen = {t.text for t in combined_custom}
        for ent in existing_entities:
            if ent.canonical_text not in seen:
                combined_custom.append(
                    CustomTerm(
                        text=ent.canonical_text,
                        category=ent.category,
                        aliases=ent.aliases,
                    )
                )
                seen.add(ent.canonical_text)

        return L1RuleDetector(custom_terms=combined_custom, whitelist=whitelist)

    def _invoke_extra_detector(
        self,
        detector: ExtraDetector,
        text: str,
        *,
        seen_lines: Optional[Set[str]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        count_occurrences: bool = True,
    ) -> List[ScanFinding]:
        sig = inspect.signature(detector.scan)
        kwargs: Dict[str, object] = {}
        if "seen_lines" in sig.parameters:
            kwargs["seen_lines"] = seen_lines
        if "cancel_check" in sig.parameters:
            kwargs["cancel_check"] = cancel_check
        if "progress_cb" in sig.parameters:
            kwargs["progress_cb"] = progress_cb
        if "count_occurrences" in sig.parameters:
            kwargs["count_occurrences"] = count_occurrences
        return detector.scan(text, **kwargs)  # type: ignore[call-arg]

    def _run_detectors(
        self,
        project_id: str,
        text: str,
        enable_l2: bool = True,
        enable_l3: bool = False,
        preset: Optional[ScenarioPreset] = None,
        extra_findings: Optional[Sequence[ScanFinding]] = None,
        l1: Optional[L1RuleDetector] = None,
        seen_lines: Optional[Set[str]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        sub_progress_cb: Optional[Callable[[str], None]] = None,
        count_occurrences: bool = True,
    ) -> List[ScanFinding]:
        if cancel_check and cancel_check():
            raise InterruptedError("用户已取消扫描")

        l1_det = l1 if l1 is not None else self._build_l1(project_id)
        findings = l1_det.scan(text)

        if extra_findings:
            filtered_extra = [
                f for f in extra_findings if not l1_det._is_whitelisted(f.canonical_text)
            ]
            findings = merge_findings(findings, filtered_extra)

        if enable_l2 and self.l2_detector is not None:
            if cancel_check and cancel_check():
                raise InterruptedError("用户已取消扫描")

            def _l2_prog(done: int, tot: int) -> None:
                if sub_progress_cb and tot > 2:
                    sub_progress_cb(f"L2 识别 {int(done * 100 / tot)}%")

            l2_raw = self._invoke_extra_detector(
                self.l2_detector,
                text,
                seen_lines=seen_lines,
                cancel_check=cancel_check,
                progress_cb=_l2_prog if sub_progress_cb else None,
                count_occurrences=count_occurrences,
            )
            l2_hits = [f for f in l2_raw if not l1_det._is_whitelisted(f.canonical_text)]
            findings = merge_findings(findings, l2_hits)

        if enable_l3 and self.l3_auditor is not None:
            if cancel_check and cancel_check():
                raise InterruptedError("用户已取消扫描")

            def _l3_prog(done: int, tot: int) -> None:
                if sub_progress_cb and tot > 1:
                    sub_progress_cb(f"L3 全文审计 {done}/{tot} 段")

            l3_raw = self._invoke_extra_detector(
                self.l3_auditor,
                text,
                cancel_check=cancel_check,
                progress_cb=_l3_prog if sub_progress_cb else None,
            )
            l3_hits = [f for f in l3_raw if not l1_det._is_whitelisted(f.canonical_text)]
            findings = merge_findings(findings, l3_hits)

        # Always run suffix-fragment subsumption even when L2/L3 are disabled
        findings = merge_findings(findings, [])
        return apply_preset_defaults(findings, preset)

    def scan_text(
        self,
        project_id: str,
        text: str,
        source_name: str = "clipboard.txt",
        enable_l2: bool = True,
        enable_l3: bool = False,
        preset: Optional[ScenarioPreset] = None,
    ) -> ScanResult:
        preview, warnings = scan_text(text)
        findings = self._run_detectors(
            project_id, preview, enable_l2=enable_l2, enable_l3=enable_l3, preset=preset
        )
        findings = diffuse_findings_across_texts(findings, [(source_name, preview)])
        return ScanResult(
            source_type="text",
            source_name=source_name,
            preview_text=preview,
            findings=findings,
            warnings=warnings,
            scanned_files=[source_name],
        )

    def _extract_single_file(
        self,
        file_path: Path,
        enable_ocr: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
        page_progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Tuple[str, str, List[RiskWarning], Dict[str, List[str]], List[ExcelColumnSuggestion], List[ScanFinding]]:
        if cancel_check and cancel_check():
            raise InterruptedError("用户已取消扫描")
        ext = file_path.suffix.lower()
        excel_sheets: Dict[str, List[str]] = {}
        excel_col_sugs: List[ExcelColumnSuggestion] = []
        excel_col_findings: List[ScanFinding] = []
        warnings: List[RiskWarning] = []

        if ext == ".docx":
            text, warnings = scan_docx(file_path)
            src_type = "docx"
        elif ext == ".pptx":
            text, warnings = scan_pptx(file_path)
            src_type = "pptx"
        elif ext == ".xlsx":
            text, warnings, excel_sheets, excel_col_sugs, excel_col_findings = scan_xlsx_fast(file_path)
            src_type = "xlsx"
        elif ext == ".pdf":
            text, warnings = scan_pdf(
                file_path,
                enable_ocr=enable_ocr,
                cancel_check=cancel_check,
                progress_cb=page_progress_cb,
            )
            src_type = "pdf"
        elif ext in IMAGE_EXTENSIONS:
            text, warnings = scan_image(file_path)
            src_type = "image"
        else:
            text = read_text_file(file_path)
            src_type = "text"

        return src_type, text, warnings, excel_sheets, excel_col_sugs, excel_col_findings

    def scan_file(
        self,
        project_id: str,
        file_path: Path,
        enable_l2: bool = True,
        enable_l3: bool = False,
        preset: Optional[ScenarioPreset] = None,
        enable_ocr: bool = True,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> ScanResult:
        file_path = Path(file_path)
        if cancel_check and cancel_check():
            raise InterruptedError("用户已取消扫描")

        def _page_cb(cur_p: int, tot_p: int) -> None:
            if progress_cb:
                progress_cb(1, 1, f"{file_path.name}（第 {cur_p}/{tot_p} 页）")

        src_type, text, warnings, excel_sheets, col_sugs, col_findings = self._extract_single_file(
            file_path,
            enable_ocr=enable_ocr,
            cancel_check=cancel_check,
            page_progress_cb=_page_cb if progress_cb else None,
        )

        def _sub_cb(stage: str) -> None:
            if progress_cb:
                progress_cb(1, 1, f"{file_path.name} · {stage}")

        findings = self._run_detectors(
            project_id,
            text,
            enable_l2=enable_l2,
            enable_l3=enable_l3,
            preset=preset,
            extra_findings=col_findings,
            cancel_check=cancel_check,
            sub_progress_cb=_sub_cb if progress_cb else None,
        )
        findings = diffuse_findings_across_texts(findings, [(file_path.name, text)])
        return ScanResult(
            source_type=src_type,
            source_name=file_path.name,
            preview_text=text,
            file_previews={file_path.name: text[:40_000]},
            findings=findings,
            warnings=warnings,
            excel_sheets=excel_sheets,
            excel_column_suggestions=col_sugs,
            scanned_files=[str(file_path)],
        )

    def scan_files_batch(
        self,
        project_id: str,
        input_paths: Sequence[Path],
        enable_l2: bool = True,
        enable_l3: bool = False,
        preset: Optional[ScenarioPreset] = None,
        enable_ocr: bool = True,
        progress_cb: Optional[ProgressCallback] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> ScanResult:
        """Scan multiple files in bounded concurrent mini-batches with cross-file L2 line dedup."""
        files = expand_input_paths(input_paths)
        if not files:
            raise ValueError(
                "未找到可扫描的支持格式文件（支持 .docx / .xlsx / .pptx / .pdf / .png / .jpg / .md / .txt）"
            )
        if len(files) == 1:
            if progress_cb:
                progress_cb(1, 1, files[0].name)
            return self.scan_file(
                project_id,
                files[0],
                enable_l2=enable_l2,
                enable_l3=enable_l3,
                preset=preset,
                enable_ocr=enable_ocr,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )

        all_findings: List[ScanFinding] = []
        all_warnings: List[RiskWarning] = []
        all_excel_sheets: Dict[str, List[str]] = {}
        all_col_sugs: List[ExcelColumnSuggestion] = []
        preview_sections: List[str] = []
        preview_chars = 0
        file_previews: Dict[str, str] = {}
        file_previews_budget = 240_000
        file_texts: List[Tuple[str, str]] = []
        valid_files: List[str] = []

        # Build L1 detector ONCE per batch (eliminates N redundant SQLite + AES-GCM decrypt rounds!)
        shared_l1 = self._build_l1(project_id)
        # Share cross-file L2 line dedup set so identical clauses/headers across 27+ files run L2 ONCE!
        batch_seen_lines: Set[str] = set()

        total = len(files)
        processed = 0
        # Bounded mini-batch size (4 concurrent file parsers) maximizes speed while keeping RAM tight
        mini_batch_size = 4

        def _extract_safe(fp: Path):
            if cancel_check and cancel_check():
                raise InterruptedError("用户已取消扫描")
            try:
                return fp, self._extract_single_file(
                    fp, enable_ocr=enable_ocr, cancel_check=cancel_check
                ), None
            except InterruptedError:
                raise
            except Exception as exc:
                return fp, None, exc

        with ThreadPoolExecutor(max_workers=mini_batch_size) as parse_pool:
            for b_start in range(0, total, mini_batch_size):
                if cancel_check and cancel_check():
                    raise InterruptedError("用户已取消本次批量扫描")

                wave_files = files[b_start : b_start + mini_batch_size]
                if progress_cb:
                    names_hint = "、".join(f.name for f in wave_files[:2])
                    if len(wave_files) > 2:
                        names_hint += f" 等 {len(wave_files)} 个文件"
                    progress_cb(min(total, processed + 1), total, f"并发解析：{names_hint}")

                extracted_wave = list(parse_pool.map(_extract_safe, wave_files))

                for fp, extracted, err in extracted_wave:
                    if cancel_check and cancel_check():
                        raise InterruptedError("用户已取消本次批量扫描")
                    processed += 1
                    if err is not None or extracted is None:
                        all_warnings.append(
                            RiskWarning(
                                severity=WarningSeverity.HIGH,
                                code="FILE_PARSE_SKIPPED",
                                location=fp.name,
                                message=f"已自动跳过无法解析的文件：{err}",
                            )
                        )
                        continue

                    _, text, warnings, sheets, col_sugs, col_findings = extracted
                    valid_files.append(str(fp))
                    file_texts.append((fp.name, text))
                    if file_previews_budget > 0:
                        per_cap = min(12_000, file_previews_budget)
                        excerpt = text[:per_cap]
                        if len(text) > per_cap:
                            excerpt += "\n\n…（单文件预览已截取前段，执行脱敏时将完整处理全文）"
                        file_previews[fp.name] = excerpt
                        file_previews_budget -= len(excerpt)
                    if preview_chars < MAX_BATCH_PREVIEW_CHARS:
                        header = f"===== 文件：{fp.name} =====\n"
                        remain = MAX_BATCH_PREVIEW_CHARS - preview_chars
                        snippet = text[:remain]
                        preview_sections.append(header + snippet)
                        preview_chars += len(header) + len(snippet)

                    for w in warnings:
                        all_warnings.append(
                            RiskWarning(
                                severity=w.severity,
                                code=w.code,
                                location=f"{fp.name} · {w.location}",
                                message=w.message,
                            )
                        )
                    for sheet_name, cols in sheets.items():
                        all_excel_sheets[f"{fp.name} :: {sheet_name}"] = cols
                    for sug in col_sugs:
                        sug_copy = sug.model_copy(deep=True)
                        sug_copy.sheet = f"{fp.name} :: {sug.sheet}"
                        all_col_sugs.append(sug_copy)

                    if progress_cb:
                        progress_cb(processed, total, fp.name)

                    def _sub_cb(stage: str, _idx: int = processed, _name: str = fp.name) -> None:
                        if progress_cb:
                            progress_cb(_idx, total, f"{_name} · {stage}")

                    per_file_findings = self._run_detectors(
                        project_id,
                        text,
                        enable_l2=enable_l2,
                        enable_l3=enable_l3,
                        preset=preset,
                        extra_findings=col_findings,
                        l1=shared_l1,
                        seen_lines=batch_seen_lines,
                        cancel_check=cancel_check,
                        sub_progress_cb=_sub_cb if progress_cb else None,
                        count_occurrences=False,
                    )
                    for f in per_file_findings:
                        f.source_files = [fp.name]
                    all_findings = merge_findings(all_findings, per_file_findings)

                if processed % 12 < mini_batch_size:
                    gc.collect()

        # Release temporary OCR model buffers after large batches to prevent multi-GB RAM retention
        if total >= 5:
            release_ocr_memory()

        if not valid_files:
            detail = "; ".join(w.message for w in all_warnings[:3])
            raise ValueError(f"批量队列中没有可成功解析的文件（{detail}）")

        all_findings = diffuse_findings_across_texts(
            all_findings, file_texts, whitelist_fn=shared_l1._is_whitelisted
        )
        all_findings = apply_preset_defaults(all_findings, preset)

        preview_joined = "\n\n".join(preview_sections)
        if preview_chars >= MAX_BATCH_PREVIEW_CHARS:
            preview_joined += f"\n\n…（批量模式共成功扫描 {len(valid_files)} 个文件，预览已截取前 {MAX_BATCH_PREVIEW_CHARS:,} 字以保证流畅，执行脱敏时将处理全部有效文件）"

        return ScanResult(
            source_type="batch",
            source_name=f"批量任务（成功 {len(valid_files)}/{total} 个文件）",
            preview_text=preview_joined,
            file_previews=file_previews,
            findings=all_findings,
            warnings=all_warnings,
            excel_sheets=all_excel_sheets,
            excel_column_suggestions=all_col_sugs,
            scanned_files=valid_files,
        )

    def _register_selected_findings(
        self,
        project_id: str,
        findings: Sequence[ScanFinding],
        distinct_alias_tokens: bool = False,
    ) -> List[EntityMapping]:
        mappings: List[EntityMapping] = []
        for f in findings:
            if not f.selected:
                continue
            mapping = self.store.get_or_create_entity(
                project_id=project_id,
                canonical_text=f.canonical_text,
                category=f.category,
                aliases=f.aliases,
                distinct_alias_tokens=distinct_alias_tokens,
            )
            mappings.append(mapping)
        return mappings

    @staticmethod
    def _all_selected_terms(mappings: Sequence[EntityMapping]) -> List[str]:
        terms: List[str] = []
        for m in mappings:
            terms.append(m.canonical_text)
            terms.extend(m.aliases)
        return terms

    def _get_project_name(self, project_id: str) -> str:
        for p in self.store.list_projects():
            if p.id == project_id:
                return p.name
        return project_id

    def apply_text(
        self,
        project_id: str,
        text: str,
        findings: Sequence[ScanFinding],
        mode: MaskMode = MaskMode.REVERSIBLE,
        distinct_alias_tokens: bool = False,
        numeric_options: Optional[NumericOptions] = None,
    ) -> MaskApplyResult:
        mappings = self._register_selected_findings(
            project_id, findings, distinct_alias_tokens=distinct_alias_tokens
        )
        pairs = build_replacement_pairs(mappings, mode)
        numeric_secret = self.store.get_numeric_secret(project_id)
        masked = apply_text_mask(
            text,
            pairs,
            numeric_options=numeric_options,
            numeric_secret=numeric_secret,
        )
        self_check = run_text_self_check(masked, self._all_selected_terms(mappings))
        return MaskApplyResult(
            masked_text=masked,
            applied_mappings=mappings,
            self_check=self_check,
        )

    def _apply_one_file_with_pairs(
        self,
        project_id: str,
        input_path: Path,
        output_path: Path,
        pairs: Sequence[Tuple[str, str]],
        selected_terms: Sequence[str],
        numeric_options: Optional[NumericOptions],
        numeric_secret,
        pdf_output_format: str,
        export_companion_md: bool,
        image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
        enable_ocr: bool = True,
        mode: MaskMode = MaskMode.REVERSIBLE,
        manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
    ) -> BatchFileOutcome:
        if input_path.resolve() == output_path.resolve():
            raise ValueError("Output path must not overwrite the original input file")

        ext = input_path.suffix.lower()
        warnings: List[RiskWarning] = []
        companion_md_path: Optional[Path] = None

        if ext == ".docx":
            _, warnings = apply_docx_mask(
                input_path, output_path, pairs, numeric_options=numeric_options, numeric_secret=numeric_secret, strip_metadata=True
            )
            if export_companion_md:
                companion_md_path = output_path.with_name(f"{output_path.stem}_AI.md")
                export_docx_to_markdown(output_path, companion_md_path)
        elif ext == ".pptx":
            _, warnings = apply_pptx_mask(
                input_path, output_path, pairs, numeric_options=numeric_options, numeric_secret=numeric_secret, strip_metadata=True
            )
            if export_companion_md:
                companion_md_path = output_path.with_name(f"{output_path.stem}_AI.md")
                export_pptx_to_markdown(output_path, companion_md_path)
        elif ext == ".xlsx":
            local_opts = numeric_options
            if numeric_options and numeric_options.excel_amount_columns:
                unwrapped: Dict[str, List[str]] = {}
                prefix = f"{input_path.name} :: "
                for k, cols in numeric_options.excel_amount_columns.items():
                    if k.startswith(prefix):
                        unwrapped[k[len(prefix) :]] = cols
                    elif " :: " not in k:
                        unwrapped[k] = cols
                local_opts = NumericOptions(
                    enable_amount_scaling=numeric_options.enable_amount_scaling,
                    enable_date_shift=numeric_options.enable_date_shift,
                    excel_amount_columns=unwrapped,
                )
            _, warnings = apply_xlsx_mask(
                input_path, output_path, pairs, numeric_options=local_opts, numeric_secret=numeric_secret, strip_metadata=True
            )
            # Persist scaled Excel columns (mapped to masked sheet names!) so RestoreStudio unscales automatically!
            if local_opts and local_opts.enable_amount_scaling and local_opts.excel_amount_columns:
                from maskdesk.documents.xlsx_doc import _sanitize_sheet_title
                from maskdesk.transforms.masking import apply_replacements_to_text

                masked_col_map: Dict[str, List[str]] = {}
                used_titles: Set[str] = set()
                for orig_sheet, cols in local_opts.excel_amount_columns.items():
                    rep_title, cnt = apply_replacements_to_text(orig_sheet, pairs)
                    final_sheet = _sanitize_sheet_title(rep_title, used_titles) if cnt > 0 else orig_sheet
                    used_titles.add(final_sheet)
                    masked_col_map[final_sheet] = list(cols)
                self.store.record_scaled_excel_columns(project_id, output_path.name, masked_col_map)
            if export_companion_md:
                companion_md_path = output_path.with_name(f"{output_path.stem}_AI.md")
                export_xlsx_to_markdown(output_path, companion_md_path)
        elif ext == ".pdf":
            file_boxes = [
                b
                for b in (manual_boxes or [])
                if b.file_path == str(input_path) or Path(b.file_path).name == input_path.name
            ]
            _, warnings = apply_pdf_mask(
                input_path,
                output_path,
                pairs,
                output_format=pdf_output_format,
                numeric_options=numeric_options,
                numeric_secret=numeric_secret,
                enable_ocr=enable_ocr,
                mode=mode,
                image_mask_style=image_mask_style,
                manual_boxes=file_boxes,
            )
            if export_companion_md and pdf_output_format.lower().lstrip(".") == "pdf":
                companion_md_path = output_path.with_name(f"{output_path.stem}_AI.md")
                export_pdf_to_markdown(output_path, companion_md_path, enable_ocr=enable_ocr)
        elif ext in IMAGE_EXTENSIONS:
            file_boxes = [
                b
                for b in (manual_boxes or [])
                if b.file_path == str(input_path) or Path(b.file_path).name == input_path.name
            ]
            _, warnings = apply_image_mask(
                input_path,
                output_path,
                pairs,
                style=image_mask_style,
                manual_boxes=file_boxes,
            )
        else:
            raw = read_text_file(input_path)
            masked = apply_text_mask(
                raw, pairs, numeric_options=numeric_options, numeric_secret=numeric_secret
            )
            write_text_file(output_path, masked)

        self_check = run_file_self_check(output_path, selected_terms, warnings=warnings)
        return BatchFileOutcome(
            input_path=str(input_path),
            output_path=str(output_path),
            companion_md_path=str(companion_md_path) if companion_md_path else None,
            self_check=self_check,
            warnings=warnings,
        )

    def apply_file(
        self,
        project_id: str,
        input_path: Path,
        output_path: Path,
        findings: Sequence[ScanFinding],
        mode: MaskMode = MaskMode.REVERSIBLE,
        distinct_alias_tokens: bool = False,
        numeric_options: Optional[NumericOptions] = None,
        pdf_output_format: str = "pdf",
        export_companion_md: bool = False,
        generate_audit_report: bool = False,
        used_l3_llm: bool = False,
        llm_model: Optional[str] = None,
        image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
        enable_ocr: bool = True,
        manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
    ) -> MaskApplyResult:
        input_path = Path(input_path)
        output_path = Path(output_path)

        mappings = self._register_selected_findings(
            project_id, findings, distinct_alias_tokens=distinct_alias_tokens
        )
        pairs = build_replacement_pairs(mappings, mode)
        numeric_secret = self.store.get_numeric_secret(project_id)
        selected_terms = self._all_selected_terms(mappings)

        outcome = self._apply_one_file_with_pairs(
            project_id=project_id,
            input_path=input_path,
            output_path=output_path,
            pairs=pairs,
            selected_terms=selected_terms,
            numeric_options=numeric_options,
            numeric_secret=numeric_secret,
            pdf_output_format=pdf_output_format,
            export_companion_md=export_companion_md,
            image_mask_style=image_mask_style,
            enable_ocr=enable_ocr,
            mode=mode,
            manual_boxes=manual_boxes,
        )

        audit_report_path: Optional[str] = None
        if generate_audit_report:
            report_file = output_path.parent / f"{output_path.stem}_脱敏体检单.md"
            report_md = _build_audit_report_md(
                project_name=self._get_project_name(project_id),
                mode=mode,
                outcomes=[outcome],
                mappings=mappings,
                used_l3_llm=used_l3_llm,
                llm_model=llm_model,
            )
            write_text_file(report_file, report_md)
            audit_report_path = str(report_file)

        return MaskApplyResult(
            output_path=outcome.output_path,
            companion_md_path=outcome.companion_md_path,
            audit_report_path=audit_report_path,
            applied_mappings=mappings,
            warnings=outcome.warnings,
            self_check=outcome.self_check,
        )

    def apply_files_batch(
        self,
        project_id: str,
        input_paths: Sequence[Path],
        output_dir: Path,
        findings: Sequence[ScanFinding],
        mode: MaskMode = MaskMode.REVERSIBLE,
        distinct_alias_tokens: bool = False,
        numeric_options: Optional[NumericOptions] = None,
        pdf_output_format: str = "pdf",
        export_companion_md: bool = False,
        generate_audit_report: bool = True,
        used_l3_llm: bool = False,
        llm_model: Optional[str] = None,
        image_mask_style: ImageMaskStyle = ImageMaskStyle.TOKEN_BOX,
        enable_ocr: bool = True,
        manual_boxes: Optional[Sequence[ManualRedactionBox]] = None,
    ) -> BatchMaskResult:
        files = expand_input_paths(input_paths)
        if not files:
            raise ValueError("未找到可脱敏的有效文件")

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        mappings = self._register_selected_findings(
            project_id, findings, distinct_alias_tokens=distinct_alias_tokens
        )
        pairs = build_replacement_pairs(mappings, mode)
        numeric_secret = self.store.get_numeric_secret(project_id)
        selected_terms = self._all_selected_terms(mappings)

        # Pre-assign deterministic output filenames, then export + self-check concurrently (4 workers)
        planned: List[Tuple[Path, Path]] = []
        used_names: Set[str] = set()
        for fp in files:
            ext = fp.suffix.lower()
            out_ext = f".{pdf_output_format.lstrip('.')}" if ext == ".pdf" else ext
            base_name = f"{fp.stem}_脱敏{out_ext}"
            candidate = base_name
            counter = 2
            while candidate.lower() in used_names:
                candidate = f"{fp.stem}_脱敏_{counter}{out_ext}"
                counter += 1
            used_names.add(candidate.lower())
            planned.append((fp, output_dir / candidate))

        store_lock = threading.Lock()

        def _export_one(pair_paths: Tuple[Path, Path]) -> BatchFileOutcome:
            fp, out_path = pair_paths
            try:
                # Serialize only the SQLite scaled-column write if an Excel file scales amounts
                if fp.suffix.lower() == ".xlsx" and numeric_options and numeric_options.enable_amount_scaling:
                    with store_lock:
                        return self._apply_one_file_with_pairs(
                            project_id=project_id,
                            input_path=fp,
                            output_path=out_path,
                            pairs=pairs,
                            selected_terms=selected_terms,
                            numeric_options=numeric_options,
                            numeric_secret=numeric_secret,
                            pdf_output_format=pdf_output_format,
                            export_companion_md=export_companion_md,
                            image_mask_style=image_mask_style,
                            enable_ocr=enable_ocr,
                            mode=mode,
                            manual_boxes=manual_boxes,
                        )
                return self._apply_one_file_with_pairs(
                    project_id=project_id,
                    input_path=fp,
                    output_path=out_path,
                    pairs=pairs,
                    selected_terms=selected_terms,
                    numeric_options=numeric_options,
                    numeric_secret=numeric_secret,
                    pdf_output_format=pdf_output_format,
                    export_companion_md=export_companion_md,
                    image_mask_style=image_mask_style,
                    enable_ocr=enable_ocr,
                    mode=mode,
                    manual_boxes=manual_boxes,
                )
            except Exception as exc:
                return BatchFileOutcome(
                    input_path=str(fp),
                    output_path=str(out_path),
                    self_check=SelfCheckReport(passed=False, checked_terms=len(selected_terms)),
                    error=str(exc),
                )

        if len(planned) <= 2:
            outcomes = [_export_one(item) for item in planned]
        else:
            with ThreadPoolExecutor(max_workers=4) as export_pool:
                outcomes = list(export_pool.map(_export_one, planned))

        audit_report_path: Optional[str] = None
        if generate_audit_report:
            report_file = output_dir / "脱敏体检单.md"
            report_md = _build_audit_report_md(
                project_name=self._get_project_name(project_id),
                mode=mode,
                outcomes=outcomes,
                mappings=mappings,
                used_l3_llm=used_l3_llm,
                llm_model=llm_model,
            )
            write_text_file(report_file, report_md)
            audit_report_path = str(report_file)

        succeeded = sum(1 for o in outcomes if not o.error)
        failed = len(outcomes) - succeeded
        all_passed = all(not o.error and o.self_check.passed for o in outcomes)

        return BatchMaskResult(
            output_dir=str(output_dir),
            total_files=len(outcomes),
            succeeded_files=succeeded,
            failed_files=failed,
            all_self_checks_passed=all_passed,
            audit_report_path=audit_report_path,
            applied_mappings=mappings,
            outcomes=outcomes,
        )

    def restore_text(
        self,
        project_id: str,
        text: str,
        reverse_amounts: bool = False,
        reverse_dates: bool = False,
    ) -> RestoreResult:
        mappings = self.store.list_entities(project_id)
        secret = self.store.get_numeric_secret(project_id)
        return restore_text(
            text,
            mappings,
            numeric_secret=secret,
            reverse_amounts=reverse_amounts,
            reverse_dates=reverse_dates,
        )

    def restore_file(
        self,
        project_id: str,
        input_path: Path,
        output_path: Path,
        reverse_amounts: bool = False,
        reverse_dates: bool = False,
        excel_amount_columns: Optional[Dict[str, List[str]]] = None,
    ) -> RestoreResult:
        input_path = Path(input_path)
        output_path = Path(output_path)
        if input_path.resolve() == output_path.resolve():
            raise ValueError("Output path must not overwrite the input file")

        mappings = self.store.list_entities(project_id)
        secret = self.store.get_numeric_secret(project_id)
        restore_pairs = build_restore_pairs(mappings)
        ext = input_path.suffix.lower()

        if ext == ".docx":
            count = restore_docx(
                input_path,
                output_path,
                restore_pairs,
                numeric_secret=secret,
                reverse_amounts=reverse_amounts,
                reverse_dates=reverse_dates,
            )
            return RestoreResult(output_path=str(output_path), replaced_count=count)

        if ext == ".pptx":
            count = restore_pptx(
                input_path,
                output_path,
                restore_pairs,
                numeric_secret=secret,
                reverse_amounts=reverse_amounts,
                reverse_dates=reverse_dates,
            )
            return RestoreResult(output_path=str(output_path), replaced_count=count)

        if ext == ".xlsx":
            resolved_cols = excel_amount_columns
            if reverse_amounts and not resolved_cols:
                resolved_cols = self.store.get_scaled_excel_columns(project_id, input_path.name)
            count = restore_xlsx(
                input_path,
                output_path,
                restore_pairs,
                numeric_secret=secret,
                reverse_amount_columns=resolved_cols if reverse_amounts else None,
                reverse_dates=reverse_dates,
            )
            return RestoreResult(output_path=str(output_path), replaced_count=count)

        raw = read_text_file(input_path)
        res = restore_text(
            raw,
            mappings,
            numeric_secret=secret,
            reverse_amounts=reverse_amounts,
            reverse_dates=reverse_dates,
        )
        write_text_file(output_path, res.restored_text or "")
        res.output_path = str(output_path)
        return res

    def restore_files_batch(
        self,
        project_id: str,
        input_paths: Sequence[Path],
        output_dir: Path,
        reverse_amounts: bool = False,
        reverse_dates: bool = False,
    ) -> BatchRestoreResult:
        files = [
            p
            for p in expand_input_paths(input_paths)
            if p.suffix.lower() not in (".pdf", *IMAGE_EXTENSIONS)
        ]
        if not files:
            raise ValueError("未找到可还原的文件（支持 .docx / .xlsx / .pptx / .md / .txt）")
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        outcomes: List[BatchRestoreOutcome] = []
        used_names: Set[str] = set()
        for fp in files:
            stem = fp.stem.removesuffix("_脱敏").removesuffix("_masked")
            base_name = f"{stem}_还原{fp.suffix}"
            candidate = base_name
            idx = 2
            while candidate.lower() in used_names:
                candidate = f"{stem}_还原_{idx}{fp.suffix}"
                idx += 1
            used_names.add(candidate.lower())
            out_path = output_dir / candidate
            try:
                res = self.restore_file(
                    project_id,
                    fp,
                    out_path,
                    reverse_amounts=reverse_amounts,
                    reverse_dates=reverse_dates,
                )
                outcomes.append(
                    BatchRestoreOutcome(
                        input_path=str(fp),
                        output_path=str(out_path),
                        replaced_count=res.replaced_count,
                    )
                )
            except Exception as exc:
                outcomes.append(
                    BatchRestoreOutcome(
                        input_path=str(fp),
                        output_path=str(out_path),
                        error=str(exc),
                    )
                )

        succeeded = sum(1 for o in outcomes if not o.error)
        return BatchRestoreResult(
            output_dir=str(output_dir),
            total_files=len(outcomes),
            succeeded_files=succeeded,
            failed_files=len(outcomes) - succeeded,
            outcomes=outcomes,
        )
