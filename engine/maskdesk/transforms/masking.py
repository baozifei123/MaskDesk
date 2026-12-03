from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from maskdesk.models import EntityMapping, MaskMode, NumericSecret, RestoreResult
from maskdesk.transforms.numeric import unscale_text_amounts, unshift_text_dates

_TOKEN_LIKE_RE = re.compile(r"\[[一-鿿A-Za-z0-9]+_\d{2,}(?:_简称\d*)?\]")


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
    """Restore semantic tokens (and optionally scaled amounts / shifted dates) in text."""
    pairs = build_restore_pairs(mappings)
    restored, count = apply_replacements_to_text(text, pairs)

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
