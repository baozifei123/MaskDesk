from __future__ import annotations

import re
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, Field

from maskdesk.detectors.l1_rules import DEFAULT_PUBLIC_WHITELIST, L1RuleDetector
from maskdesk.detectors.l2_onnx_ner import OnnxNerDetector
from maskdesk.models import (
    CustomTerm,
    DetectionSource,
    EntityCategory,
    EntityMapping,
    MaskMode,
    NumericSecret,
    ScanFinding,
)
from maskdesk.pipeline import MaskDeskPipeline, merge_findings
from maskdesk.storage.ephemeral import (
    EPHEMERAL_PROJECT_ID,
    EPHEMERAL_PROJECT_NAME,
    EphemeralSessionStore,
)
from maskdesk.storage.workspace import WorkspaceStore
from maskdesk.transforms.masking import (
    apply_replacements_to_text,
    build_replacement_pairs,
    restore_text,
)


class FirewallMode(str, Enum):
    SMART = "smart"    # Vault + L1 strict rules + L1 business + high-confidence L2 NER + public whitelist
    STRICT = "strict"  # Vault + L1 deterministic rules ONLY (zero NER/heuristic false positives)


# Curated public whitelist to prevent "AI becoming dumb" when macro regulators,
# exchanges, public platforms, or mainstream dev tools are mentioned in prompts.
# Note: Any entity explicitly registered in a project's vault or custom terms
# ALWAYS overrides this whitelist.
FIREWALL_PUBLIC_WHITELIST: Set[str] = set(DEFAULT_PUBLIC_WHITELIST) | {
    # Chinese & international regulators / exchanges / public bodies
    "国资委",
    "国务院国资委",
    "审计署",
    "海关总署",
    "国家统计局",
    "司法部",
    "公安部",
    "最高法",
    "最高检",
    "上交所",
    "深交所",
    "北交所",
    "港交所",
    "香港联交所",
    "香港联合交易所",
    "联交所",
    "全国股转公司",
    "新三板",
    "科创板",
    "创业板",
    "中国基金业协会",
    "基金业协会",
    "中国期货业协会",
    "银行业协会",
    "纳斯达克",
    "纽交所",
    "美联储",
    "NASDAQ",
    "NYSE",
    "SEC",
    "PCAOB",
    "IASB",
    # Public AI / cloud / software / office platforms (prevent mangling prompts & code)
    "OpenAI",
    "Anthropic",
    "DeepSeek",
    "Claude",
    "ChatGPT",
    "Gemini",
    "Kimi",
    "Cursor",
    "Cherry Studio",
    "Microsoft",
    "Microsoft Corp",
    "Microsoft Corporation",
    "Google",
    "Apple",
    "Amazon",
    "AWS",
    "Azure",
    "GitHub",
    "GitLab",
    "Python",
    "TypeScript",
    "JavaScript",
    "React",
    "Tauri",
    "FastAPI",
    "SQLite",
    "PostgreSQL",
    "Docker",
    "Kubernetes",
    "Linux",
    "Windows",
    "macOS",
    "Excel",
    "Word",
    "PowerPoint",
    "WPS",
    "Ollama",
    "LM Studio",
    "阿里云",
    "腾讯云",
    "华为云",
    "字节跳动",
    "腾讯",
    "阿里巴巴",
    "百度",
    "华为",
    "微信",
    "企业微信",
    "钉钉",
    "飞书",
    "抖音",
    "小红书",
    "同花顺",
    "东方财富",
    "万得",
    "Wind",
    "见微数据",
}

_MACRO_COUNTRIES_AND_REGIONS: Set[str] = {
    "中国", "中华人民共和国", "大陆", "中国大陆", "内地", "中国内地",
    "香港", "中国香港", "香港特别行政区", "澳门", "中国澳门", "澳门特别行政区",
    "台湾", "中国台湾", "长三角", "珠三角", "粤港澳大湾区", "京津冀",
    "华东", "华南", "华北", "华中", "西南", "西北", "东北",
    "美国", "英国", "德国", "法国", "日本", "韩国", "新加坡", "澳大利亚",
    "加拿大", "欧盟", "欧洲", "北美", "东南亚", "亚太", "全球", "境外", "境内",
}

_PROVINCE_CITY_UNITS: Tuple[str, ...] = (
    "北京", "上海", "天津", "重庆",
    "河北", "山西", "辽宁", "吉林", "黑龙江", "江苏", "浙江", "安徽", "福建", "江西",
    "山东", "河南", "湖北", "湖南", "广东", "海南", "四川", "贵州", "云南", "陕西",
    "甘肃", "青海", "内蒙古", "广西", "西藏", "宁夏", "新疆",
    "杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "台州",
    "南京", "无锡", "徐州", "常州", "苏州", "南通", "连云港", "淮安", "盐城", "扬州", "镇江", "泰州", "宿迁",
    "广州", "深圳", "珠海", "汕头", "佛山", "韶关", "湛江", "肇庆", "江门", "茂名", "惠州", "梅州", "东莞", "中山",
    "成都", "绵阳", "武汉", "宜昌", "长沙", "郑州", "合肥", "福州", "厦门", "泉州",
    "济南", "青岛", "烟台", "潍坊", "西安", "大连", "沈阳", "长春", "哈尔滨",
    "石家庄", "太原", "呼和浩特", "南昌", "南宁", "海口", "贵阳", "昆明", "拉萨", "兰州", "西宁", "银川", "乌鲁木齐",
)

_DETAIL_ADDRESS_RE = re.compile(
    r"(?:路|街|道|巷|弄|胡同|号|室|楼|座|栋|幢|单元|层|园|广场|大厦|中心|写字楼|"
    r"村|镇|乡|小区|花园|公寓|别墅|工业区|开发区|科技园|产业园|园区|区.*\d|\d{2,})"
)

_MACRO_ZONE_ONLY_RE = re.compile(
    r"^(?:中国)?(?:[\u4e00-\u9fff]{2,4}(?:省|自治区|市)){0,2}"
    r"(?:(?:自由贸易试验区|自贸区|高新区|经开区|保税区|新区))?$"
)


def is_macro_location(text: str) -> bool:
    """Return True if text is only a country/province/city macro location without street/building detail."""
    s = text.strip()
    if not s:
        return False
    if s in _MACRO_COUNTRIES_AND_REGIONS:
        return True
    if _DETAIL_ADDRESS_RE.search(s):
        return False
    # Exact province/city or province+city combinations (e.g. "上海市", "广东省深圳市", "浙江杭州")
    stripped = s
    if stripped.startswith("中国"):
        stripped = stripped[2:]
    if not stripped:
        return True
    for _ in range(2):
        matched = False
        for unit in _PROVINCE_CITY_UNITS:
            for suffix in ("省", "市", "自治区", "特别行政区", ""):
                token = unit + suffix
                if token and stripped.startswith(token):
                    stripped = stripped[len(token) :]
                    matched = True
                    break
            if matched:
                break
        if not matched:
            break
    if not stripped:
        return True
    # Pure macro district/zone label without street or number (e.g. "上海市浦东新区" is still district-level;
    # keep province/city + optional "自贸区", mask specific districts unless just province/city).
    if stripped in ("自贸区", "自由贸易试验区"):
        return True
    return False


_TSV_NUMBER_CELL_RE = re.compile(
    r"^([￥¥$€]?\s*-?)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(\s*(?:万元|亿元|千元|元|万|亿)?)?$"
)


def detect_tsv_table(text: str) -> Tuple[bool, int, int]:
    """Detect whether clipboard text looks like an Excel/spreadsheet TSV block.

    Returns (is_tsv, row_count, max_cols).
    """
    if "\t" not in text:
        return False, 0, 0
    lines = [ln for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        return False, 0, 0
    tab_lines = [ln for ln in lines if "\t" in ln]
    if not tab_lines:
        return False, 0, 0
    # At least half of non-empty lines contain tabs, or single-row multi-cell copy (>= 2 tabs)
    max_cols = max(len(ln.split("\t")) for ln in tab_lines)
    is_tsv = (len(tab_lines) >= 2 and len(tab_lines) * 2 >= len(lines)) or (len(lines) == 1 and max_cols >= 3)
    return is_tsv, len(lines), max_cols


def scale_tsv_numeric_cells(text: str, scale_factor: float) -> Tuple[str, int]:
    """Proportionally scale numeric/currency cells inside a TSV block while preserving headers, years, percentages & IDs."""
    if not text or scale_factor <= 0:
        return text, 0
    lines = text.splitlines(keepends=True)
    scaled_count = 0
    out_lines: List[str] = []

    for row_idx, raw_line in enumerate(lines):
        ending = ""
        body = raw_line
        if body.endswith("\r\n"):
            ending = "\r\n"
            body = body[:-2]
        elif body.endswith("\n"):
            ending = "\n"
            body = body[:-1]

        if "\t" not in body:
            out_lines.append(raw_line)
            continue

        cells = body.split("\t")
        new_cells: List[str] = []
        for col_idx, cell in enumerate(cells):
            stripped = cell.strip()
            # Skip likely header row if it's purely text, and skip percentages/dates/tokens
            if (
                not stripped
                or "%" in stripped
                or "[" in stripped
                or "-" in stripped[1:]
                or "/" in stripped
            ):
                new_cells.append(cell)
                continue
            m = _TSV_NUMBER_CELL_RE.match(stripped)
            if not m:
                new_cells.append(cell)
                continue
            prefix, int_part, dec_part, suffix = m.groups()
            suffix = suffix or ""
            raw_digits = int_part.replace(",", "")
            # Protect 4-digit years (1900..2099), long IDs/accounts (>= 12 digits), and tiny serial numbers in col 0
            if dec_part is None and not prefix.strip() and not suffix:
                val_int = int(raw_digits)
                if 1900 <= val_int <= 2099:
                    new_cells.append(cell)
                    continue
                if len(raw_digits) >= 12:
                    new_cells.append(cell)
                    continue
                if col_idx == 0 and 0 <= val_int <= 999:
                    new_cells.append(cell)
                    continue
            try:
                num = float(f"{raw_digits}.{dec_part}" if dec_part is not None else raw_digits)
            except ValueError:
                new_cells.append(cell)
                continue
            if num == 0:
                new_cells.append(cell)
                continue
            scaled = num * scale_factor
            use_commas = "," in int_part
            decimals = len(dec_part) if dec_part is not None else (2 if abs(num) >= 100 else 2)
            if decimals == 0:
                formatted = f"{round(scaled):,}" if use_commas else str(int(round(scaled)))
            else:
                formatted = f"{scaled:,.{decimals}f}" if use_commas else f"{scaled:.{decimals}f}"
            leading_ws = cell[: len(cell) - len(cell.lstrip())]
            trailing_ws = cell[len(cell.rstrip()) :]
            new_cells.append(f"{leading_ws}{prefix}{formatted}{suffix}{trailing_ws}")
            scaled_count += 1
        out_lines.append("\t".join(new_cells) + ending)

    return "".join(out_lines), scaled_count


class FirewallScanResult(BaseModel):
    project_id: str
    project_name: str
    firewall_mode: FirewallMode
    preserve_macro_location: bool
    is_tsv: bool = False
    tsv_rows: int = 0
    tsv_cols: int = 0
    findings: List[ScanFinding] = Field(default_factory=list)
    existing_token_map: Dict[str, str] = Field(default_factory=dict)


class FirewallMaskResult(BaseModel):
    project_id: str
    project_name: str
    masked_text: str
    replaced_count: int
    scaled_cells: int = 0
    summary_tokens: List[str] = Field(default_factory=list)
    applied_mappings: List[EntityMapping] = Field(default_factory=list)


class FirewallRestoreResult(BaseModel):
    project_id: str
    project_name: str
    restored_text: str
    replaced_count: int
    unmatched_tokens: List[str] = Field(default_factory=list)


class FirewallEngine:
    """Unified zero/low-friction privacy firewall engine shared by Clipboard HUD, Proxy, and MCP."""

    def __init__(
        self,
        store: WorkspaceStore,
        ephemeral: EphemeralSessionStore,
        l2_detector: Optional[OnnxNerDetector] = None,
    ) -> None:
        self.store = store
        self.ephemeral = ephemeral
        self.l2 = l2_detector

    def _resolve_project_context(
        self, project_id: str
    ) -> Tuple[str, str, List[CustomTerm], List[str], List[EntityMapping], NumericSecret]:
        if project_id == EPHEMERAL_PROJECT_ID:
            return (
                EPHEMERAL_PROJECT_ID,
                EPHEMERAL_PROJECT_NAME,
                self.ephemeral.list_custom_terms(),
                self.ephemeral.list_whitelist(),
                self.ephemeral.list_entities(),
                self.ephemeral.get_numeric_secret(),
            )
        name = self.store.get_project_name(project_id)
        return (
            project_id,
            name,
            self.store.list_custom_terms(project_id),
            self.store.list_whitelist(project_id),
            self.store.list_entities(project_id),
            self.store.get_numeric_secret(project_id),
        )

    def _build_override_set(
        self, custom_terms: Sequence[CustomTerm], entities: Sequence[EntityMapping]
    ) -> Set[str]:
        overrides: Set[str] = set()
        for ct in custom_terms:
            overrides.add(ct.text)
            overrides.update(ct.aliases)
        for ent in entities:
            overrides.add(ent.canonical_text)
            overrides.update(ent.aliases)
        return overrides

    def scan(
        self,
        project_id: str,
        text: str,
        firewall_mode: FirewallMode = FirewallMode.SMART,
        preserve_macro_location: bool = True,
    ) -> FirewallScanResult:
        pid, pname, custom_terms, project_wl, entities, _ = self._resolve_project_context(project_id)
        is_tsv, tsv_rows, tsv_cols = detect_tsv_table(text)

        if not text or not text.strip():
            return FirewallScanResult(
                project_id=pid,
                project_name=pname,
                firewall_mode=firewall_mode,
                preserve_macro_location=preserve_macro_location,
                is_tsv=is_tsv,
                tsv_rows=tsv_rows,
                tsv_cols=tsv_cols,
                findings=[],
                existing_token_map={},
            )

        global_wl = set(self.store.list_global_whitelist())
        combined_wl = set(FIREWALL_PUBLIC_WHITELIST) | global_wl | set(project_wl)

        # Promote persisted project entities into L1 custom dictionary so known entities ALWAYS hit at 1.0
        merged_terms: List[CustomTerm] = list(custom_terms)
        seen_terms = {t.text for t in merged_terms}
        existing_token_map: Dict[str, str] = {}
        for ent in entities:
            existing_token_map[ent.canonical_text] = ent.token
            for a in ent.aliases:
                existing_token_map[a] = ent.token
            if ent.canonical_text not in seen_terms:
                merged_terms.append(
                    CustomTerm(text=ent.canonical_text, category=ent.category, aliases=ent.aliases)
                )
                seen_terms.add(ent.canonical_text)

        override_set = self._build_override_set(custom_terms, entities)
        effective_wl = {w for w in combined_wl if w not in override_set}

        l1 = L1RuleDetector(
            custom_terms=merged_terms,
            whitelist=effective_wl,
            use_default_public_whitelist=True,
        )
        l1_findings = l1.scan(text)

        if firewall_mode == FirewallMode.STRICT:
            # STRICT mode: keep ONLY persisted vault/dictionary hits + deterministic regex rules (zero heuristic/NER noise)
            filtered = [
                f
                for f in l1_findings
                if f.source in (DetectionSource.L1_DICTIONARY, DetectionSource.L1_REGEX)
            ]
            merged = merge_findings(filtered, [])
        else:
            # SMART mode: Vault + L1 strict + L1 business + high-confidence L2 ONNX NER
            l2_findings: List[ScanFinding] = []
            if self.l2 is not None and self.l2.available:
                raw_l2 = self.l2.scan(text)
                # High-confidence threshold & whitelist filter for zero/low-friction firewall channel
                l2_findings = [
                    f
                    for f in raw_l2
                    if f.confidence >= 0.78 and not l1._is_whitelisted(f.canonical_text)
                ]
            merged = merge_findings(l1_findings, l2_findings)

        # Apply macro-location preservation & whitelist guard
        final_findings: List[ScanFinding] = []
        for f in merged:
            if f.canonical_text in effective_wl and f.source != DetectionSource.L1_DICTIONARY:
                continue
            if (
                preserve_macro_location
                and f.category == EntityCategory.LOCATION
                and f.source != DetectionSource.L1_DICTIONARY
                and is_macro_location(f.canonical_text)
            ):
                continue
            final_findings.append(f)

        return FirewallScanResult(
            project_id=pid,
            project_name=pname,
            firewall_mode=firewall_mode,
            preserve_macro_location=preserve_macro_location,
            is_tsv=is_tsv,
            tsv_rows=tsv_rows,
            tsv_cols=tsv_cols,
            findings=final_findings,
            existing_token_map=existing_token_map,
        )

    def _register_findings(
        self,
        project_id: str,
        findings: Sequence[ScanFinding],
        distinct_alias_tokens: bool = False,
    ) -> List[EntityMapping]:
        mappings: List[EntityMapping] = []
        for f in findings:
            if not f.selected or not f.canonical_text.strip():
                continue
            if project_id == EPHEMERAL_PROJECT_ID:
                m = self.ephemeral.get_or_create_entity(
                    canonical_text=f.canonical_text,
                    category=f.category,
                    aliases=f.aliases,
                    distinct_alias_tokens=distinct_alias_tokens,
                )
            else:
                m = self.store.get_or_create_entity(
                    project_id=project_id,
                    canonical_text=f.canonical_text,
                    category=f.category,
                    aliases=f.aliases,
                    distinct_alias_tokens=distinct_alias_tokens,
                )
            mappings.append(m)
        return mappings

    def mask(
        self,
        project_id: str,
        text: str,
        findings: Sequence[ScanFinding],
        mode: MaskMode = MaskMode.REVERSIBLE,
        scale_tsv_amounts: bool = False,
    ) -> FirewallMaskResult:
        pid, pname, _, _, _, numeric_secret = self._resolve_project_context(project_id)
        mappings = self._register_findings(pid, findings, distinct_alias_tokens=False)
        pairs = build_replacement_pairs(mappings, mode)
        masked_text, replaced_count = apply_replacements_to_text(text, pairs)

        scaled_cells = 0
        if scale_tsv_amounts:
            is_tsv, _, _ = detect_tsv_table(masked_text)
            if is_tsv:
                masked_text, scaled_cells = scale_tsv_numeric_cells(
                    masked_text, numeric_secret.scale_factor
                )

        summary_tokens = [m.token if mode == MaskMode.REVERSIBLE else m.irreversible_mask for m in mappings]
        return FirewallMaskResult(
            project_id=pid,
            project_name=pname,
            masked_text=masked_text,
            replaced_count=replaced_count,
            scaled_cells=scaled_cells,
            summary_tokens=summary_tokens[:5],
            applied_mappings=mappings,
        )

    def restore(self, project_id: str, text: str) -> FirewallRestoreResult:
        """Restore tokens back to originals. Intentionally NEVER auto-reverses freeform amounts."""
        pid, pname, _, _, entities, _ = self._resolve_project_context(project_id)
        res = restore_text(
            text=text,
            mappings=entities,
            numeric_secret=None,
            reverse_amounts=False,
            reverse_dates=False,
        )
        return FirewallRestoreResult(
            project_id=pid,
            project_name=pname,
            restored_text=res.restored_text,
            replaced_count=res.replaced_count,
            unmatched_tokens=res.unmatched_tokens,
        )

    def silent_mask(
        self,
        project_id: str,
        text: str,
        firewall_mode: FirewallMode = FirewallMode.SMART,
        preserve_macro_location: bool = True,
        mode: MaskMode = MaskMode.REVERSIBLE,
        scale_tsv_amounts: bool = False,
    ) -> FirewallMaskResult:
        scan_res = self.scan(
            project_id=project_id,
            text=text,
            firewall_mode=firewall_mode,
            preserve_macro_location=preserve_macro_location,
        )
        return self.mask(
            project_id=project_id,
            text=text,
            findings=scan_res.findings,
            mode=mode,
            scale_tsv_amounts=scale_tsv_amounts,
        )
