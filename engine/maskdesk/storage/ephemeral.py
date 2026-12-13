from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from maskdesk.models import (
    CATEGORY_TOKEN_LABELS,
    CustomTerm,
    EntityCategory,
    EntityMapping,
    NumericSecret,
)
from maskdesk.storage.workspace import _generate_numeric_secret, build_irreversible_mask

EPHEMERAL_PROJECT_ID = "__ephemeral__"
EPHEMERAL_PROJECT_NAME = "临时会话（用完即焚）"


class EphemeralSessionStore:
    """In-memory burn-after-use session store that NEVER touches SQLite or disk.

    Designed for high-frequency ad-hoc clipboard & quick-ask masking so random
    snippets never pollute formal client project vaults.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entities: List[EntityMapping] = []
        self._counters: Dict[str, int] = {}
        self._whitelist: List[str] = []
        self._numeric_secret: NumericSecret = _generate_numeric_secret()
        self._updated_at: str = datetime.now(timezone.utc).isoformat()

    def clear(self) -> int:
        with self._lock:
            cleared = len(self._entities)
            self._entities.clear()
            self._counters.clear()
            self._whitelist.clear()
            self._numeric_secret = _generate_numeric_secret()
            self._updated_at = datetime.now(timezone.utc).isoformat()
            return cleared

    def stats(self) -> Dict[str, object]:
        with self._lock:
            return {
                "project_id": EPHEMERAL_PROJECT_ID,
                "name": EPHEMERAL_PROJECT_NAME,
                "entity_count": len(self._entities),
                "updated_at": self._updated_at,
            }

    def get_numeric_secret(self) -> NumericSecret:
        with self._lock:
            return self._numeric_secret

    def list_custom_terms(self) -> List[CustomTerm]:
        return []

    def list_whitelist(self) -> List[str]:
        with self._lock:
            return list(self._whitelist)

    def add_whitelist(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        with self._lock:
            if clean not in self._whitelist:
                self._whitelist.append(clean)

    def list_entities(self) -> List[EntityMapping]:
        with self._lock:
            return [e.model_copy(deep=True) for e in self._entities]

    def get_or_create_entity(
        self,
        canonical_text: str,
        category: EntityCategory,
        aliases: Optional[List[str]] = None,
        distinct_alias_tokens: bool = False,
    ) -> EntityMapping:
        with self._lock:
            canonical_text = canonical_text.strip()
            clean_aliases = [
                a.strip() for a in (aliases or []) if a.strip() and a.strip() != canonical_text
            ]
            for ent in self._entities:
                known = {ent.canonical_text, *ent.aliases}
                if canonical_text in known or any(a in known for a in clean_aliases):
                    merged = set(ent.aliases)
                    if canonical_text != ent.canonical_text:
                        if len(canonical_text) > len(ent.canonical_text):
                            merged.add(ent.canonical_text)
                            ent.canonical_text = canonical_text
                            ent.irreversible_mask = build_irreversible_mask(canonical_text, ent.category)
                        else:
                            merged.add(canonical_text)
                    for a in clean_aliases:
                        if a != ent.canonical_text:
                            merged.add(a)
                    ent.aliases = sorted(merged, key=len, reverse=True)
                    if distinct_alias_tokens:
                        ent.distinct_alias_tokens = True
                    self._updated_at = datetime.now(timezone.utc).isoformat()
                    return ent.model_copy(deep=True)

            next_num = self._counters.get(category.value, 0) + 1
            self._counters[category.value] = next_num
            label = CATEGORY_TOKEN_LABELS.get(category, "敏感项")
            token = f"[{label}_{next_num:02d}]"
            mapping = EntityMapping(
                id=uuid.uuid4().hex[:12],
                canonical_text=canonical_text,
                aliases=sorted(set(clean_aliases), key=len, reverse=True),
                category=category,
                token=token,
                distinct_alias_tokens=distinct_alias_tokens,
                irreversible_mask=build_irreversible_mask(canonical_text, category),
            )
            self._entities.append(mapping)
            self._updated_at = datetime.now(timezone.utc).isoformat()
            return mapping.model_copy(deep=True)
