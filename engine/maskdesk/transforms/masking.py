from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from maskdesk.models import EntityMapping, MaskMode, NumericSecret, RestoreResult
from maskdesk.transforms.numeric import unscale_text_amounts, unshift_text_dates

_TOKEN_LIKE_RE = re.compile(r"[\[【]\s*[一-鿿A-Za-z0-9]{1,12}[_\-\s]+\d{2,4}(?:[_\-\s]+简称\d*)?\s*[\]】]")
_LENIENT_RESTORE_RE = re.compile(
    r"[\[【]\s*([一-鿿A-Za-z0-9]{1,12})[_\-\s]+(\d{2,4})(?:[_\-\s]+(简称\d*))?\s*[\]】]"
)


def build_replacement_pairs(
    mappings: Sequence[EntityMapping], mode: MaskMode
) -> List[Tuple[str, str]]:
    """Collect deduplicated (source, target) pairs sorted longest-source-first."""
    pair_map: Dict[str, str] = {}
    for m in mappings:
        for src, dst in m.replacement_pairs(mode):
            if src and src not in pair_map:
                pair_map[src] = dst
    return sorted(pair_map.items(), key=lambda kv: len(kv[0]), reverse=True)


def build_restore_pairs(mappings: Sequence[EntityMapping]) -> List[Tuple[str, str]]:
    """Collect deduplicated (token, original) pairs sorted longest-token-first."""
    pair_map: Dict[str, str] = {}
    for m in mappings:
        for token, orig in m.restore_pairs():
            if token and token not in pair_map:
                pair_map[token] = orig
    return sorted(pair_map.items(), key=lambda kv: len(kv[0]), reverse=True)


def apply_replacements_to_text(
    text: str, pairs: Sequence[Tuple[str, str]]
) -> Tuple[str, int]:
    """Single-pass non-overlapping longest-first text replacement."""
    if not text or not pairs:
        return text, 0
    ordered = sorted(
        [(src, dst) for src, dst in pairs if src],
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    if not ordered:
        return text, 0
    lookup = dict(ordered)
    pattern = re.compile("|".join(re.escape(src) for src, _ in ordered))
    count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return lookup[match.group(0)]

    return pattern.sub(_sub, text), count


def restore_text(
    text: str,
    mappings: Sequence[EntityMapping],
    numeric_secret: Optional[NumericSecret] = None,
    reverse_amounts: bool = False,
    reverse_dates: bool = False,
) -> RestoreResult:
    """Restore semantic tokens (including minor LLM bracket/spacing drifts) in text."""
    pairs = build_restore_pairs(mappings)
    restored, count = apply_replacements_to_text(text, pairs)

    # Second lenient pass for LLM-drifted token formatting (e.g. 【公司_01】, [公司 01], [公司-01])
    if pairs and ("[" in restored or "【" in restored):
        norm_lookup: Dict[str, str] = {}
        for token, orig in pairs:
            m = _LENIENT_RESTORE_RE.fullmatch(token)
            if m:
                key = f"{m.group(1)}_{m.group(2)}" + (f"_{m.group(3)}" if m.group(3) else "")
                if key not in norm_lookup:
                    norm_lookup[key] = orig
        if norm_lookup:
            def _lenient_sub(match: re.Match[str]) -> str:
                nonlocal count
                key = f"{match.group(1)}_{match.group(2)}" + (f"_{match.group(3)}" if match.group(3) else "")
                if key in norm_lookup:
                    count += 1
                    return norm_lookup[key]
                return match.group(0)

            restored = _LENIENT_RESTORE_RE.sub(_lenient_sub, restored)

    if numeric_secret:
        if reverse_amounts:
            restored = unscale_text_amounts(restored, numeric_secret.scale_factor)
        if reverse_dates:
            restored = unshift_text_dates(restored, numeric_secret.date_shift_days)

    # Detect any leftover token-like placeholders that didn't match this project's vault
    unmatched = sorted(set(_TOKEN_LIKE_RE.findall(restored)))
    return RestoreResult(
        restored_text=restored,
        replaced_count=count,
        unmatched_tokens=unmatched,
    )
