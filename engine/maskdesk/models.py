from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class EntityCategory(str, Enum):
    COMPANY = "COMPANY"
    PERSON = "PERSON"
    LOCATION = "LOCATION"
    PHONE = "PHONE"
    ID_CARD = "ID_CARD"
    BANK_CARD = "BANK_CARD"
    CREDIT_CODE = "CREDIT_CODE"
    EMAIL = "EMAIL"
    CONTRACT_NO = "CONTRACT_NO"
    IP_ADDR = "IP_ADDR"
    LICENSE_PLATE = "LICENSE_PLATE"
    PASSPORT = "PASSPORT"
    SECRET = "SECRET"
    AMOUNT = "AMOUNT"
    DATE = "DATE"
    CUSTOM = "CUSTOM"


class ImageMaskStyle(str, Enum):
    MOSAIC = "mosaic"
    BLACK = "black"
    TOKEN_BOX = "token_box"


class ManualRedactionBox(BaseModel):
    """User-drawn normalized [0..1] redaction rectangle for stamps, signatures, logos, or QR codes."""

    file_path: str
    page: int = Field(default=1, ge=1)
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)
    x2: float = Field(ge=0.0, le=1.0)
    y2: float = Field(ge=0.0, le=1.0)
    label: str = "印章/签名"


CATEGORY_TOKEN_LABELS: Dict[EntityCategory, str] = {
    EntityCategory.COMPANY: "公司",
    EntityCategory.PERSON: "人物",
    EntityCategory.LOCATION: "地址",
    EntityCategory.PHONE: "电话",
    EntityCategory.ID_CARD: "证件",
    EntityCategory.BANK_CARD: "账户",
    EntityCategory.CREDIT_CODE: "税号",
    EntityCategory.EMAIL: "邮箱",
    EntityCategory.CONTRACT_NO: "编号",
    EntityCategory.IP_ADDR: "IP",
    EntityCategory.LICENSE_PLATE: "车牌",
    EntityCategory.PASSPORT: "护照",
    EntityCategory.SECRET: "密钥",
    EntityCategory.AMOUNT: "金额",
    EntityCategory.DATE: "日期",
    EntityCategory.CUSTOM: "敏感项",
}


class DetectionSource(str, Enum):
    L1_REGEX = "L1_REGEX"
    L1_BUSINESS = "L1_BUSINESS"
    L1_DICTIONARY = "L1_DICTIONARY"
    L1_EXCEL_COL = "L1_EXCEL_COL"
    L2_NER = "L2_NER"
    L3_LLM = "L3_LLM"
    MANUAL = "MANUAL"


class JudgeVerdict(str, Enum):
    KEEP = "KEEP"            # High-confidence real sensitive entity
    UNCERTAIN = "UNCERTAIN"  # Gray zone: kept checked, pinned to top for 1-second human review
    REJECT = "REJECT"        # High-confidence false positive: auto-unchecked into recovery drawer
    FIXED = "FIXED"          # Dirty boundary trimmed (e.g. "委托星河科技" -> "星河科技")
    SKIPPED = "SKIPPED"      # Strong deterministic rule (L1_REGEX / L1_DICTIONARY / MANUAL), bypassed LLM


class ScenarioPreset(str, Enum):
    BUSINESS_CONTRACT = "business_contract"
    FINANCE_AUDIT = "finance_audit"
    PERSONAL_PII = "personal_pii"


class MaskMode(str, Enum):
    REVERSIBLE = "REVERSIBLE"
    IRREVERSIBLE = "IRREVERSIBLE"


class WarningSeverity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    INFO = "info"


class RiskWarning(BaseModel):
    severity: WarningSeverity
    code: str
    location: str
    message: str


class ScanFinding(BaseModel):
    """A candidate sensitive item presented to the user for human-in-the-loop review."""

    id: str
    text: str
    canonical_text: str
    category: EntityCategory
    source: DetectionSource
    confidence: float = Field(ge=0.0, le=1.0)
    selected: bool = True
    occurrences: int = 1
    sample_contexts: List[str] = Field(default_factory=list)
    aliases: List[str] = Field(default_factory=list)
    source_files: List[str] = Field(default_factory=list)
    note: Optional[str] = None
    judge_verdict: Optional[JudgeVerdict] = None
    judge_prob: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    judge_reason: Optional[str] = None


class JudgeReport(BaseModel):
    """Result of running calibrated single-token AI judgement on candidate findings."""

    model: str
    provider: str
    total_candidates: int
    evaluated_count: int
    skipped_strong_count: int
    kept_count: int
    uncertain_count: int
    rejected_count: int
    fixed_count: int
    elapsed_ms: int
    findings: List[ScanFinding]


class ExcelColumnSuggestion(BaseModel):
    sheet: str
    col_letter: str
    header: str
    category: EntityCategory
    sample_count: int
    sample_values: List[str] = Field(default_factory=list)
    selected: bool = True


class EntityMapping(BaseModel):
    """Persisted project-level mapping for an entity family (canonical + aliases)."""

    id: str
    canonical_text: str
    aliases: List[str] = Field(default_factory=list)
    category: EntityCategory
    token: str
    distinct_alias_tokens: bool = False
    irreversible_mask: str = ""

    def replacement_pairs(self, mode: MaskMode) -> List[tuple[str, str]]:
        """Return (source_text, replacement_text) pairs for this entity family."""
        pairs: List[tuple[str, str]] = []
        if mode == MaskMode.REVERSIBLE:
            pairs.append((self.canonical_text, self.token))
            for idx, alias in enumerate(self.aliases, start=1):
                if alias == self.canonical_text:
                    continue
                if self.distinct_alias_tokens:
                    suffix = "简称" if idx == 1 else f"简称{idx}"
                    alias_token = self.token[:-1] + f"_{suffix}]" if self.token.endswith("]") else f"{self.token}_{suffix}"
                    pairs.append((alias, alias_token))
                else:
                    pairs.append((alias, self.token))
        else:
            pairs.append((self.canonical_text, self.irreversible_mask))
            for alias in self.aliases:
                if alias != self.canonical_text:
                    pairs.append((alias, self.irreversible_mask))
        return pairs

    def restore_pairs(self) -> List[tuple[str, str]]:
        """Return (token_text, restored_original_text) pairs."""
        pairs: List[tuple[str, str]] = [(self.token, self.canonical_text)]
        if self.distinct_alias_tokens:
            for idx, alias in enumerate(self.aliases, start=1):
                if alias == self.canonical_text:
                    continue
                suffix = "简称" if idx == 1 else f"简称{idx}"
                alias_token = self.token[:-1] + f"_{suffix}]" if self.token.endswith("]") else f"{self.token}_{suffix}"
                pairs.append((alias_token, alias))
        return pairs


class NumericSecret(BaseModel):
    """Per-project reversible numeric scaling & date shifting secret."""

    scale_factor: float
    date_shift_days: int


class NumericOptions(BaseModel):
    """Per-operation user toggles for optional numeric scaling & date shifting."""

    enable_amount_scaling: bool = False
    enable_date_shift: bool = False
    excel_amount_columns: Dict[str, List[str]] = Field(default_factory=dict)


class CustomTerm(BaseModel):
    text: str
    category: EntityCategory = EntityCategory.CUSTOM
    aliases: List[str] = Field(default_factory=list)


class ProjectSummary(BaseModel):
    id: str
    name: str
    created_at: str
    updated_at: str
    entity_count: int = 0
    custom_term_count: int = 0
    whitelist_count: int = 0


class ScanResult(BaseModel):
    source_type: str
    source_name: str
    preview_text: str
    file_previews: Dict[str, str] = Field(default_factory=dict)
    findings: List[ScanFinding]
    warnings: List[RiskWarning] = Field(default_factory=list)
    excel_sheets: Dict[str, List[str]] = Field(default_factory=dict)
    excel_column_suggestions: List[ExcelColumnSuggestion] = Field(default_factory=list)
    scanned_files: List[str] = Field(default_factory=list)


class SelfCheckHit(BaseModel):
    term: str
    location: str
    snippet: str


class SelfCheckReport(BaseModel):
    passed: bool
    checked_terms: int
    residual_hits: List[SelfCheckHit] = Field(default_factory=list)
    metadata_clean: bool = True
    metadata_issues: List[str] = Field(default_factory=list)
    warnings: List[RiskWarning] = Field(default_factory=list)


class MaskApplyResult(BaseModel):
    output_path: Optional[str] = None
    companion_md_path: Optional[str] = None
    audit_report_path: Optional[str] = None
    masked_text: Optional[str] = None
    applied_mappings: List[EntityMapping]
    warnings: List[RiskWarning] = Field(default_factory=list)
    self_check: SelfCheckReport


class BatchFileOutcome(BaseModel):
    input_path: str
    output_path: str
    companion_md_path: Optional[str] = None
    self_check: SelfCheckReport
    warnings: List[RiskWarning] = Field(default_factory=list)
    error: Optional[str] = None


class BatchMaskResult(BaseModel):
    output_dir: str
    total_files: int
    succeeded_files: int
    failed_files: int
    all_self_checks_passed: bool
    audit_report_path: Optional[str] = None
    applied_mappings: List[EntityMapping]
    outcomes: List[BatchFileOutcome]


class BatchRestoreOutcome(BaseModel):
    input_path: str
    output_path: str
    replaced_count: int = 0
    error: Optional[str] = None


class BatchRestoreResult(BaseModel):
    output_dir: str
    total_files: int
    succeeded_files: int
    failed_files: int
    outcomes: List[BatchRestoreOutcome]


class RestoreResult(BaseModel):
    output_path: Optional[str] = None
    restored_text: Optional[str] = None
    replaced_count: int = 0
    unmatched_tokens: List[str] = Field(default_factory=list)
