from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from maskdesk.models import NumericOptions, NumericSecret, RiskWarning
from maskdesk.transforms.masking import apply_replacements_to_text
from maskdesk.transforms.numeric import scale_text_amounts, shift_text_dates


def scan_text(text: str) -> Tuple[str, List[RiskWarning]]:
    return text, []


def apply_text_mask(
    text: str,
    pairs: Sequence[Tuple[str, str]],
    numeric_options: Optional[NumericOptions] = None,
    numeric_secret: Optional[NumericSecret] = None,
) -> str:
    masked, _ = apply_replacements_to_text(text, pairs)
    if numeric_options and numeric_secret:
        if numeric_options.enable_amount_scaling:
            masked = scale_text_amounts(masked, numeric_secret.scale_factor)
        if numeric_options.enable_date_shift:
            masked = shift_text_dates(masked, numeric_secret.date_shift_days)
    return masked


def read_text_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
