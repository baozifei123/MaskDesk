from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Union

# Explicit monetary amounts ONLY:
# 1) Currency prefix + number (+ optional 万/亿/千/百 + optional 元)
# 2) Number + explicit currency unit (万元/亿元/元/美元/港元/欧元)
# Explicitly avoids years (2025年), percentages (13%), clauses (第3条), phone/IDs.
_PREFIX_AMOUNT_RE = re.compile(
    r"(?P<prefix>(?:RMB|CNY|USD|HKD|EUR|人民币|美元|港元|欧元|¥|￥|\$)\s*)"
    r"(?P<num>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<unit>(?:万|亿)?(?:元|人民币|美元|港元|欧元)?)"
    r"(?!\s*%)"
)

_SUFFIX_AMOUNT_RE = re.compile(
    r"(?<![\d.,A-Za-z¥￥$第])"
    r"(?P<num>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<unit>\s*(?:万元|亿元|元|万美元|亿美元|美元|万港元|亿港元|港元|万欧元|欧元|万人民币|亿人民币))"
)

# Valid calendar dates: YYYY-MM-DD, YYYY/MM/DD, YYYY年MM月DD日
_ISO_DATE_RE = re.compile(r"(?<!\d)(?P<y>(?:19|20)\d{2})(?P<sep>[-/])(?P<m>0?[1-9]|1[0-2])(?P=sep)(?P<d>0?[1-9]|[12]\d|3[01])(?!\d)")
_CN_DATE_RE = re.compile(r"(?<!\d)(?P<y>(?:19|20)\d{2})年(?P<m>0?[1-9]|1[0-2])月(?P<d>0?[1-9]|[12]\d|3[01])日")


def _format_scaled_number(num_str: str, factor: Decimal, inverse: bool = False) -> str:
    has_commas = "," in num_str
    clean = num_str.replace(",", "")
    if "." in clean:
        decimals = len(clean.split(".", 1)[1])
    else:
        decimals = 2 if not inverse else 0

    val = Decimal(clean)
    if inverse:
        result = val / factor
    else:
        result = val * factor

    # Preserve sensible precision; when restoring an integer-like original, snap close integers cleanly
    if inverse and abs(result - result.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) < Decimal("0.015"):
        quant = Decimal("1") if decimals == 0 else Decimal("1." + "0" * decimals)
        q = result.quantize(quant, rounding=ROUND_HALF_UP)
        if q == q.to_integral_value() and decimals == 0:
            formatted = f"{int(q):,}" if has_commas else str(int(q))
            return formatted
    quant_places = max(decimals, 2) if not inverse else decimals
    quant = Decimal("1") if quant_places == 0 else Decimal("1." + "0" * quant_places)
    q = result.quantize(quant, rounding=ROUND_HALF_UP)
    if has_commas:
        return f"{q:,.{quant_places}f}"
    return f"{q:.{quant_places}f}"


def scale_text_amounts(text: str, scale_factor: float) -> str:
    """Proportionally scale explicit monetary amounts in text without touching years/percentages/clauses."""
    factor = Decimal(str(scale_factor))

    def _replace_prefix(m: re.Match[str]) -> str:
        scaled = _format_scaled_number(m.group("num"), factor, inverse=False)
        return f"{m.group('prefix')}{scaled}{m.group('unit')}"

    # Track spans already scaled by prefix pattern so suffix pattern doesn't scale them twice
    out_parts: list[str] = []
    last_end = 0
    for m in _PREFIX_AMOUNT_RE.finditer(text):
        out_parts.append(_scale_suffix_only(text[last_end : m.start()], factor, inverse=False))
        out_parts.append(_replace_prefix(m))
        last_end = m.end()
    out_parts.append(_scale_suffix_only(text[last_end:], factor, inverse=False))
    return "".join(out_parts)


def unscale_text_amounts(text: str, scale_factor: float) -> str:
    """Reverse proportional scaling of explicit monetary amounts in text."""
    factor = Decimal(str(scale_factor))

    def _replace_prefix(m: re.Match[str]) -> str:
        restored = _format_scaled_number(m.group("num"), factor, inverse=True)
        return f"{m.group('prefix')}{restored}{m.group('unit')}"

    out_parts: list[str] = []
    last_end = 0
    for m in _PREFIX_AMOUNT_RE.finditer(text):
        out_parts.append(_scale_suffix_only(text[last_end : m.start()], factor, inverse=True))
        out_parts.append(_replace_prefix(m))
        last_end = m.end()
    out_parts.append(_scale_suffix_only(text[last_end:], factor, inverse=True))
    return "".join(out_parts)


def _scale_suffix_only(segment: str, factor: Decimal, inverse: bool) -> str:
    def _rep(m: re.Match[str]) -> str:
        val = _format_scaled_number(m.group("num"), factor, inverse=inverse)
        return f"{val}{m.group('unit')}"

    return _SUFFIX_AMOUNT_RE.sub(_rep, segment)


def _shift_calendar_date(y: int, m: int, d: int, days: int) -> date | None:
    try:
        return date(y, m, d) + timedelta(days=days)
    except ValueError:
        return None


def shift_text_dates(text: str, shift_days: int) -> str:
    """Shift explicit calendar dates in text by shift_days."""
    if shift_days == 0:
        return text

    def _rep_iso(m: re.Match[str]) -> str:
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
        shifted = _shift_calendar_date(y, mo, d, shift_days)
        if not shifted:
            return m.group(0)
        sep = m.group("sep")
        m_pad = len(m.group("m")) == 2
        d_pad = len(m.group("d")) == 2
        ms = f"{shifted.month:02d}" if m_pad else str(shifted.month)
        ds = f"{shifted.day:02d}" if d_pad else str(shifted.day)
        return f"{shifted.year:04d}{sep}{ms}{sep}{ds}"

    def _rep_cn(m: re.Match[str]) -> str:
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
        shifted = _shift_calendar_date(y, mo, d, shift_days)
        if not shifted:
            return m.group(0)
        m_pad = len(m.group("m")) == 2
        d_pad = len(m.group("d")) == 2
        ms = f"{shifted.month:02d}" if m_pad else str(shifted.month)
        ds = f"{shifted.day:02d}" if d_pad else str(shifted.day)
        return f"{shifted.year:04d}年{ms}月{ds}日"

    text = _ISO_DATE_RE.sub(_rep_iso, text)
    text = _CN_DATE_RE.sub(_rep_cn, text)
    return text


def unshift_text_dates(text: str, shift_days: int) -> str:
    return shift_text_dates(text, -shift_days)


def scale_excel_value(value: Union[int, float], scale_factor: float) -> float:
    dec = (Decimal(str(value)) * Decimal(str(scale_factor))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return float(dec)


def unscale_excel_value(value: Union[int, float], scale_factor: float) -> float:
    dec = (Decimal(str(value)) / Decimal(str(scale_factor))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return float(dec)


def shift_excel_date(value: Union[datetime, date], shift_days: int) -> Union[datetime, date]:
    return value + timedelta(days=shift_days)


def unshift_excel_date(value: Union[datetime, date], shift_days: int) -> Union[datetime, date]:
    return value - timedelta(days=shift_days)
