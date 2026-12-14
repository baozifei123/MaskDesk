from __future__ import annotations

import json
import re
from typing import Dict, List, Sequence, Tuple

from maskdesk.models import EntityMapping
from maskdesk.transforms.masking import build_restore_pairs

# Matches canonical tokens like [公司_01], [公司_01_简称], plus minor LLM formatting drifts
# such as [公司 01], 【公司_01】, 【公司 01】.
_OPEN_BRACKETS = ("[", "【")
_CLOSE_BRACKETS = ("]", "】")
_MAX_TOKEN_LEN = 32

_LENIENT_TOKEN_RE = re.compile(
    r"[\[【]\s*([\u4e00-\u9fffA-Za-z0-9]{1,12})[_\-\s]+(\d{2,4})(?:[_\-\s]+(简称\d*))?\s*[\]】]"
)


def _normalize_token_key(label: str, num: str, suffix: str | None = None) -> str:
    base = f"{label.strip()}_{num.strip()}"
    if suffix:
        return f"{base}_{suffix.strip()}"
    return base


def build_lenient_restore_map(mappings: Sequence[EntityMapping]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Build exact token map and normalized fuzzy-key map from project entity mappings."""
    exact: Dict[str, str] = {}
    normalized: Dict[str, str] = {}
    for token, orig in build_restore_pairs(mappings):
        exact[token] = orig
        m = _LENIENT_TOKEN_RE.fullmatch(token)
        if m:
            key = _normalize_token_key(m.group(1), m.group(2), m.group(3))
            normalized[key] = orig
    return exact, normalized


def restore_text_lenient(
    text: str, mappings: Sequence[EntityMapping]
) -> Tuple[str, int]:
    """Restore both exact tokens (`[公司_01]`) and minor LLM drifts (`[公司 01]`, `【公司_01】`)."""
    if not text or not mappings:
        return text, 0
    exact, normalized = build_lenient_restore_map(mappings)
    if not exact and not normalized:
        return text, 0

    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        raw = match.group(0)
        if raw in exact:
            count += 1
            return exact[raw]
        key = _normalize_token_key(match.group(1), match.group(2), match.group(3))
        if key in normalized:
            count += 1
            return normalized[key]
        return raw

    restored = _LENIENT_TOKEN_RE.sub(_replace, text)
    return restored, count


class StreamingTokenRestorer:
    """Stateful sliding-window token restorer for SSE chunked LLM responses.

    Safely handles tokens split across arbitrary chunk boundaries (e.g.
    `"["` + `"公司"` + `"_01"` + `"]"`), restores exact and minor LLM-drifted
    variants (`[公司 01]`, `【公司_01】`), and flushes non-token brackets
    (e.g. `[1]`, `[0, 1]`, markdown links) immediately with minimal buffering.
    """

    def __init__(
        self,
        mappings: Sequence[EntityMapping],
        *,
        json_string_escape: bool = False,
    ) -> None:
        self._exact, self._normalized = build_lenient_restore_map(mappings)
        self._json_string_escape = json_string_escape
        self._buf: str = ""
        self.replaced_count: int = 0
        # Collect valid starting characters right after '[' / '【' for ultra-fast early flush
        self._valid_prefixes: set[str] = set()
        for key in self._normalized:
            if key:
                self._valid_prefixes.add(key[0])

    def _can_be_token_prefix(self, candidate: str) -> bool:
        """Return True if `candidate` (starting with '[' or '【') might still complete a known token."""
        if not candidate or candidate[0] not in _OPEN_BRACKETS:
            return False
        if len(candidate) > _MAX_TOKEN_LEN:
            return False
        inner = candidate[1:].lstrip()
        if not inner:
            return True
        if self._valid_prefixes and inner[0] not in self._valid_prefixes:
            return False
        # Disallow newlines or nested brackets inside a token
        for ch in inner:
            if ch in ("\n", "\r", "[", "【", "]", "】"):
                return False
        return True

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if not self._exact and not self._normalized:
            return chunk

        data = self._buf + chunk
        self._buf = ""
        out_parts: List[str] = []
        i = 0
        n = len(data)

        while i < n:
            ch = data[i]
            if ch not in _OPEN_BRACKETS:
                # Fast scan to next possible opening bracket
                next_a = data.find("[", i)
                next_b = data.find("【", i)
                candidates = [p for p in (next_a, next_b) if p != -1]
                nxt = min(candidates) if candidates else n
                out_parts.append(data[i:nxt])
                i = nxt
                continue

            # Found '[' or '【': look for a matching close bracket within _MAX_TOKEN_LEN
            window_end = min(n, i + _MAX_TOKEN_LEN)
            close_pos = -1
            for j in range(i + 1, window_end):
                cj = data[j]
                if cj in _CLOSE_BRACKETS:
                    close_pos = j
                    break
                if cj in ("\n", "\r", "[", "【"):
                    break

            if close_pos != -1:
                segment = data[i : close_pos + 1]
                restored_seg, hits = self._try_restore_segment(segment)
                out_parts.append(restored_seg)
                self.replaced_count += hits
                i = close_pos + 1
                continue

            # No closing bracket found yet. Could it be split across the next SSE chunk?
            remaining = data[i:]
            if len(remaining) < _MAX_TOKEN_LEN and self._can_be_token_prefix(remaining):
                self._buf = remaining
                break

            # Cannot be a token -> emit this bracket immediately and keep scanning
            out_parts.append(ch)
            i += 1

        return "".join(out_parts)

    def flush(self) -> str:
        if not self._buf:
            return ""
        rem = self._buf
        self._buf = ""
        restored, hits = self._try_restore_segment(rem)
        self.replaced_count += hits
        return restored

    def _format_replacement(self, orig: str) -> str:
        if self._json_string_escape:
            return json.dumps(orig, ensure_ascii=False)[1:-1]
        return orig

    def _try_restore_segment(self, segment: str) -> Tuple[str, int]:
        if segment in self._exact:
            return self._format_replacement(self._exact[segment]), 1
        m = _LENIENT_TOKEN_RE.fullmatch(segment)
        if m:
            key = _normalize_token_key(m.group(1), m.group(2), m.group(3))
            if key in self._normalized:
                return self._format_replacement(self._normalized[key]), 1
        return segment, 0
