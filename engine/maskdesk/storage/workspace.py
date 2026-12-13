from __future__ import annotations

import base64
import json
import os
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from maskdesk.models import (
    CATEGORY_TOKEN_LABELS,
    CustomTerm,
    EntityCategory,
    EntityMapping,
    NumericSecret,
    ProjectSummary,
)
from maskdesk.security.crypto import (
    CryptoBox,
    InvalidPasswordError,
    load_or_create_machine_key,
    protect_machine_key_blob,
    unprotect_machine_key_blob,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _generate_numeric_secret() -> NumericSecret:
    """Generate a non-trivial reversible scale factor and date shift."""
    # Scale factor in [0.37, 0.89] with 4 decimal places, avoiding near-0.5/1.0
    while True:
        val = round(0.37 + (secrets.randbelow(5200) / 10000.0), 4)
        if abs(val - 0.5) > 0.03:
            break
    # Date shift between +-17 and +-89 days
    magnitude = 17 + secrets.randbelow(73)
    sign = 1 if secrets.randbelow(2) == 0 else -1
    return NumericSecret(scale_factor=val, date_shift_days=sign * magnitude)


def build_irreversible_mask(text: str, category: EntityCategory) -> str:
    """Create a readable irreversible masked display string."""
    s = text.strip()
    n = len(s)
    if n == 0:
        return "***"
    if category == EntityCategory.PHONE and n >= 7:
        return f"{s[:3]}****{s[-4:]}"
    if category == EntityCategory.ID_CARD and n >= 10:
        return f"{s[:4]}{'*' * (n - 8)}{s[-4:]}"
    if category == EntityCategory.BANK_CARD and n >= 10:
        return f"{s[:4]}{'*' * (n - 8)}{s[-4:]}"
    if category == EntityCategory.EMAIL and "@" in s:
        local, domain = s.split("@", 1)
        keep = local[:2] if len(local) > 2 else local[:1]
        return f"{keep}***@{domain}"
    if category == EntityCategory.COMPANY and n >= 5:
        return f"{s[:2]}***{s[-2:]}"
    if category == EntityCategory.PERSON:
        return f"{s[0]}{'*' * max(1, n - 1)}"
    if n <= 2:
        return s[0] + "*"
    if n <= 4:
        return s[0] + "**" + s[-1]
    return f"{s[:2]}***{s[-2:]}"


class WorkspaceStore:
    """Project-scoped encrypted SQLite store for mappings, glossaries, and secrets."""

    SENTINEL = "maskdesk-vault-ok-v1"

    def __init__(self, db_path: Path, master_password: Optional[str] = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._open_connection()
        self._init_schema()
        self._crypto = self._init_crypto(master_password)

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                enc_payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                enc_payload TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_entities_project ON entities(project_id);
            """
        )
        self._conn.commit()

    def _get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value)
            )
            self._conn.commit()

    def _init_crypto(self, master_password: Optional[str]) -> CryptoBox:
        mode = self._get_meta("key_mode")
        if mode is None:
            if master_password:
                salt = os.urandom(16)
                box = CryptoBox.from_password(master_password, salt)
                self._set_meta("key_mode", "password")
                self._set_meta("password_salt", base64.b64encode(salt).decode("ascii"))
                self._set_meta("sentinel", box.encrypt_str(self.SENTINEL))
                return box
            # Store DPAPI-wrapped machine key directly inside SQLite meta (atomic, no orphan .key file!)
            key = os.urandom(32)
            box = CryptoBox(key)
            self._set_meta("key_mode", "machine")
            self._set_meta("machine_key_blob", protect_machine_key_blob(key))
            self._set_meta("sentinel", box.encrypt_str(self.SENTINEL))
            return box

        if mode == "password":
            if not master_password:
                raise InvalidPasswordError("Workspace requires master password")
            salt_b64 = self._get_meta("password_salt")
            if not salt_b64:
                raise InvalidPasswordError("Missing password salt in vault metadata")
            box = CryptoBox.from_password(master_password, base64.b64decode(salt_b64))
            sentinel = self._get_meta("sentinel")
            if not sentinel or box.decrypt_str(sentinel) != self.SENTINEL:
                raise InvalidPasswordError("Invalid vault password or key")
            return box

        # Machine-key mode: prefer self-contained meta blob, fallback to legacy .key file
        blob = self._get_meta("machine_key_blob")
        if blob:
            # Self-contained vault: NEVER silently wipe a valid v0.2+ vault if opened under wrong Windows user!
            key = unprotect_machine_key_blob(blob)
            box = CryptoBox(key)
            sentinel = self._get_meta("sentinel")
            if not sentinel or box.decrypt_str(sentinel) != self.SENTINEL:
                raise InvalidPasswordError(
                    "当前 Windows 账户无法解密此本机密钥库（可能由其他账户或另一台电脑创建），为防误删数据已中止自动重置。"
                )
            return box

        # Legacy v0.1 orphan .key migration path
        try:
            key_path = self.db_path.with_suffix(".key")
            if not key_path.exists():
                raise InvalidPasswordError("Legacy machine key file missing")
            key = load_or_create_machine_key(key_path)
            box = CryptoBox(key)
            sentinel = self._get_meta("sentinel")
            if not sentinel or box.decrypt_str(sentinel) != self.SENTINEL:
                raise InvalidPasswordError("Invalid legacy machine vault key")
            self._set_meta("machine_key_blob", protect_machine_key_blob(key))
            return box
        except InvalidPasswordError:
            return self._quarantine_and_reinit_machine_vault()

    def _quarantine_and_reinit_machine_vault(self) -> CryptoBox:
        """Backup an unrecoverable machine-key DB and initialize a clean vault."""
        import shutil

        self._conn.close()
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup = self.db_path.with_name(f"{self.db_path.stem}.corrupt.{ts}.db")
        reset_in_place = False
        try:
            shutil.move(str(self.db_path), str(backup))
        except OSError:
            try:
                shutil.copy2(str(self.db_path), str(backup))
            except OSError:
                pass
            try:
                self.db_path.unlink(missing_ok=True)
            except OSError:
                reset_in_place = True
        legacy_key = self.db_path.with_suffix(".key")
        try:
            legacy_key.unlink(missing_ok=True)
        except OSError:
            pass

        self._conn = self._open_connection()
        self._init_schema()
        if reset_in_place:
            self._conn.executescript("DELETE FROM entities; DELETE FROM projects; DELETE FROM meta;")
            self._conn.commit()
        key = os.urandom(32)
        box = CryptoBox(key)
        self._set_meta("key_mode", "machine")
        self._set_meta("machine_key_blob", protect_machine_key_blob(key))
        self._set_meta("sentinel", box.encrypt_str(self.SENTINEL))
        return box

    def _load_project_payload(self, project_id: str) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT enc_payload FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Project not found: {project_id}")
            return json.loads(self._crypto.decrypt_str(row["enc_payload"], aad=project_id.encode()))

    def _save_project_payload(self, project_id: str, payload: dict) -> None:
        with self._lock:
            enc = self._crypto.encrypt_str(
                json.dumps(payload, ensure_ascii=False), aad=project_id.encode()
            )
            self._conn.execute(
                "UPDATE projects SET enc_payload = ?, updated_at = ? WHERE id = ?",
                (enc, _utc_now(), project_id),
            )
            self._conn.commit()

    def create_project(self, name: str) -> ProjectSummary:
        with self._lock:
            project_id = uuid.uuid4().hex[:12]
            now = _utc_now()
            clean_name = name.strip() or "未命名项目"
            payload = {
                "name": clean_name,
                "numeric_secret": _generate_numeric_secret().model_dump(),
                "custom_terms": [],
                "whitelist_terms": [],
                "token_counters": {},
                "custom_prefixes": {},
                "excel_scaled_columns": {},
            }
            enc = self._crypto.encrypt_str(
                json.dumps(payload, ensure_ascii=False), aad=project_id.encode()
            )
            # Store opaque placeholder in plaintext column so client project names never sit unencrypted in SQLite!
            self._conn.execute(
                "INSERT INTO projects(id, name, created_at, updated_at, enc_payload) VALUES (?, ?, ?, ?, ?)",
                (project_id, f"vault:{project_id}", now, now, enc),
            )
            self._conn.commit()
            return ProjectSummary(
                id=project_id,
                name=clean_name,
                created_at=now,
                updated_at=now,
            )

    def list_projects(self) -> List[ProjectSummary]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created_at, updated_at, enc_payload FROM projects ORDER BY updated_at DESC"
            ).fetchall()
            summaries: List[ProjectSummary] = []
            for row in rows:
                pid = row["id"]
                payload = json.loads(self._crypto.decrypt_str(row["enc_payload"], aad=pid.encode()))
                display_name = payload.get("name") or row["name"]
                ent_count = self._conn.execute(
                    "SELECT COUNT(*) AS c FROM entities WHERE project_id = ?", (pid,)
                ).fetchone()["c"]
                summaries.append(
                    ProjectSummary(
                        id=pid,
                        name=display_name,
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                        entity_count=ent_count,
                        custom_term_count=len(payload.get("custom_terms", [])),
                        whitelist_count=len(payload.get("whitelist_terms", [])),
                    )
                )
            return summaries

    def get_project_name(self, project_id: str) -> str:
        with self._lock:
            payload = self._load_project_payload(project_id)
            return str(payload.get("name") or project_id)

    def record_scaled_excel_columns(
        self, project_id: str, file_key: str, sheet_columns: Dict[str, List[str]]
    ) -> None:
        """Persist scaled Excel columns (keyed by masked filename & global fallback) for effortless restoration."""
        if not sheet_columns:
            return
        payload = self._load_project_payload(project_id)
        records: Dict[str, Dict[str, List[str]]] = payload.get("excel_scaled_columns", {})
        records[file_key] = sheet_columns
        # Also merge into a project-wide sheet fallback so renamed restored files still unscale cleanly
        fallback = dict(records.get("__latest__", {}))
        fallback.update(sheet_columns)
        records["__latest__"] = fallback
        payload["excel_scaled_columns"] = records
        self._save_project_payload(project_id, payload)

    def get_scaled_excel_columns(
        self, project_id: str, file_key: Optional[str] = None
    ) -> Dict[str, List[str]]:
        payload = self._load_project_payload(project_id)
        records: Dict[str, Dict[str, List[str]]] = payload.get("excel_scaled_columns", {})
        if file_key and file_key in records:
            return dict(records[file_key])
        return dict(records.get("__latest__", {}))

    def wipe_project(self, project_id: str) -> None:
        """Permanently delete a project, all mappings, and VACUUM free pages."""
        with self._lock:
            self._conn.execute("DELETE FROM entities WHERE project_id = ?", (project_id,))
            self._conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            self._conn.commit()
            self._conn.execute("VACUUM")

    def get_numeric_secret(self, project_id: str) -> NumericSecret:
        payload = self._load_project_payload(project_id)
        return NumericSecret(**payload["numeric_secret"])

    def list_custom_terms(self, project_id: str) -> List[CustomTerm]:
        payload = self._load_project_payload(project_id)
        return [CustomTerm(**item) for item in payload.get("custom_terms", [])]

    def add_custom_term(
        self,
        project_id: str,
        text: str,
        category: EntityCategory = EntityCategory.CUSTOM,
        aliases: Optional[List[str]] = None,
    ) -> CustomTerm:
        text = text.strip()
        payload = self._load_project_payload(project_id)
        terms = payload.get("custom_terms", [])
        clean_aliases = [a.strip() for a in (aliases or []) if a.strip() and a.strip() != text]
        for item in terms:
            if item["text"] == text:
                existing = set(item.get("aliases", []))
                existing.update(clean_aliases)
                item["aliases"] = sorted(existing, key=len, reverse=True)
                item["category"] = category.value
                self._save_project_payload(project_id, payload)
                return CustomTerm(**item)
        term = CustomTerm(text=text, category=category, aliases=clean_aliases)
        terms.append(term.model_dump())
        payload["custom_terms"] = terms
        self._save_project_payload(project_id, payload)
        return term

    def remove_custom_term(self, project_id: str, text: str) -> None:
        payload = self._load_project_payload(project_id)
        payload["custom_terms"] = [
            t for t in payload.get("custom_terms", []) if t["text"] != text
        ]
        self._save_project_payload(project_id, payload)

    def list_whitelist(self, project_id: str) -> List[str]:
        payload = self._load_project_payload(project_id)
        return list(payload.get("whitelist_terms", []))

    def add_whitelist(self, project_id: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        payload = self._load_project_payload(project_id)
        wl = set(payload.get("whitelist_terms", []))
        wl.add(text)
        payload["whitelist_terms"] = sorted(wl)
        self._save_project_payload(project_id, payload)

    def remove_whitelist(self, project_id: str, text: str) -> None:
        payload = self._load_project_payload(project_id)
        wl = [t for t in payload.get("whitelist_terms", []) if t != text]
        payload["whitelist_terms"] = wl
        self._save_project_payload(project_id, payload)

    def set_category_prefix(self, project_id: str, category: EntityCategory, prefix: str) -> None:
        payload = self._load_project_payload(project_id)
        prefixes = payload.get("custom_prefixes", {})
        prefixes[category.value] = prefix.strip()
        payload["custom_prefixes"] = prefixes
        self._save_project_payload(project_id, payload)

    def list_global_whitelist(self) -> List[str]:
        with self._lock:
            enc = self._get_meta("global_whitelist_enc")
            if not enc:
                return []
            try:
                raw = self._crypto.decrypt_str(enc, aad=b"global_whitelist")
                items = json.loads(raw)
                if isinstance(items, list):
                    return [str(x).strip() for x in items if str(x).strip()]
            except Exception:
                return []
            return []

    def add_global_whitelist(self, text: str) -> List[str]:
        clean = text.strip()
        with self._lock:
            wl = set(self.list_global_whitelist())
            if clean:
                wl.add(clean)
            ordered = sorted(wl)
            enc = self._crypto.encrypt_str(
                json.dumps(ordered, ensure_ascii=False), aad=b"global_whitelist"
            )
            self._set_meta("global_whitelist_enc", enc)
            return ordered

    def remove_global_whitelist(self, text: str) -> List[str]:
        clean = text.strip()
        with self._lock:
            ordered = [t for t in self.list_global_whitelist() if t != clean]
            enc = self._crypto.encrypt_str(
                json.dumps(ordered, ensure_ascii=False), aad=b"global_whitelist"
            )
            self._set_meta("global_whitelist_enc", enc)
            return ordered

    def list_entities(self, project_id: str) -> List[EntityMapping]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT enc_payload FROM entities WHERE project_id = ? ORDER BY created_at ASC",
                (project_id,),
            ).fetchall()
            entities: List[EntityMapping] = []
            for row in rows:
                raw = self._crypto.decrypt_str(row["enc_payload"], aad=project_id.encode())
                entities.append(EntityMapping(**json.loads(raw)))
            return entities

    def _save_entity(self, project_id: str, mapping: EntityMapping) -> None:
        with self._lock:
            enc = self._crypto.encrypt_str(
                mapping.model_dump_json(), aad=project_id.encode()
            )
            exists = self._conn.execute(
                "SELECT 1 FROM entities WHERE id = ? AND project_id = ?", (mapping.id, project_id)
            ).fetchone()
            if exists:
                self._conn.execute(
                    "UPDATE entities SET enc_payload = ? WHERE id = ? AND project_id = ?",
                    (enc, mapping.id, project_id),
                )
            else:
                self._conn.execute(
                    "INSERT INTO entities(id, project_id, created_at, enc_payload) VALUES (?, ?, ?, ?)",
                    (mapping.id, project_id, _utc_now(), enc),
                )
            self._conn.commit()

    def get_or_create_entity(
        self,
        project_id: str,
        canonical_text: str,
        category: EntityCategory,
        aliases: Optional[List[str]] = None,
        distinct_alias_tokens: bool = False,
    ) -> EntityMapping:
        """Allocate or reuse a consistent project-wide token for an entity family."""
        with self._lock:
            canonical_text = canonical_text.strip()
            clean_aliases = [
                a.strip() for a in (aliases or []) if a.strip() and a.strip() != canonical_text
            ]
            existing_entities = self.list_entities(project_id)

            for ent in existing_entities:
                known = {ent.canonical_text, *ent.aliases}
                if canonical_text in known or any(a in known for a in clean_aliases):
                    # Merge any newly discovered aliases into this entity family
                    merged_aliases = set(ent.aliases)
                    if canonical_text != ent.canonical_text:
                        # If new canonical is longer than existing canonical, promote it
                        if len(canonical_text) > len(ent.canonical_text):
                            merged_aliases.add(ent.canonical_text)
                            ent.canonical_text = canonical_text
                            ent.irreversible_mask = build_irreversible_mask(canonical_text, ent.category)
                        else:
                            merged_aliases.add(canonical_text)
                    for a in clean_aliases:
                        if a != ent.canonical_text:
                            merged_aliases.add(a)
                    ent.aliases = sorted(merged_aliases, key=len, reverse=True)
                    if distinct_alias_tokens:
                        ent.distinct_alias_tokens = True
                    self._save_entity(project_id, ent)
                    return ent

            payload = self._load_project_payload(project_id)
            counters: Dict[str, int] = payload.get("token_counters", {})
            next_num = counters.get(category.value, 0) + 1
            counters[category.value] = next_num
            payload["token_counters"] = counters
            self._save_project_payload(project_id, payload)

            prefixes: Dict[str, str] = payload.get("custom_prefixes", {})
            label = prefixes.get(category.value) or CATEGORY_TOKEN_LABELS.get(category, "敏感项")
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
            self._save_entity(project_id, mapping)
            return mapping

    def delete_entity(self, project_id: str, entity_id: str) -> bool:
        """Delete a single persisted entity mapping from a project vault."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM entities WHERE project_id = ? AND id = ?",
                (project_id, entity_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def merge_entities(self, project_id: str, primary_id: str, secondary_id: str) -> EntityMapping:
        with self._lock:
            entities = {e.id: e for e in self.list_entities(project_id)}
            if primary_id not in entities or secondary_id not in entities:
                raise KeyError("Entity not found")
            primary = entities[primary_id]
            secondary = entities[secondary_id]
            merged_aliases = set(primary.aliases) | {secondary.canonical_text} | set(secondary.aliases)
            merged_aliases.discard(primary.canonical_text)
            primary.aliases = sorted(merged_aliases, key=len, reverse=True)
            self._save_entity(project_id, primary)
            self._conn.execute(
                "DELETE FROM entities WHERE id = ? AND project_id = ?", (secondary_id, project_id)
            )
            self._conn.commit()
            return primary

    def export_encrypted_glossary(self, project_id: str, password: str) -> str:
        """Export custom terms and whitelist as a password-encrypted portable bundle."""
        payload = self._load_project_payload(project_id)
        bundle = {
            "version": 1,
            "exported_at": _utc_now(),
            "custom_terms": payload.get("custom_terms", []),
            "whitelist_terms": payload.get("whitelist_terms", []),
            "custom_prefixes": payload.get("custom_prefixes", {}),
        }
        salt = os.urandom(16)
        box = CryptoBox.from_password(password, salt)
        envelope = {
            "format": "maskdesk-glossary-v1",
            "salt": base64.b64encode(salt).decode("ascii"),
            "data": box.encrypt_str(json.dumps(bundle, ensure_ascii=False)),
        }
        return json.dumps(envelope, ensure_ascii=False, indent=2)

    def import_encrypted_glossary(self, project_id: str, envelope_json: str, password: str) -> Dict[str, int]:
        """Import a password-encrypted glossary bundle into the target project."""
        envelope = json.loads(envelope_json)
        if envelope.get("format") != "maskdesk-glossary-v1":
            raise ValueError("Unsupported glossary bundle format")
        salt = base64.b64decode(envelope["salt"])
        box = CryptoBox.from_password(password, salt)
        bundle = json.loads(box.decrypt_str(envelope["data"]))

        added_terms = 0
        for item in bundle.get("custom_terms", []):
            self.add_custom_term(
                project_id,
                text=item["text"],
                category=EntityCategory(item.get("category", EntityCategory.CUSTOM.value)),
                aliases=item.get("aliases", []),
            )
            added_terms += 1

        added_wl = 0
        for w in bundle.get("whitelist_terms", []):
            self.add_whitelist(project_id, w)
            added_wl += 1

        for cat_str, prefix in bundle.get("custom_prefixes", {}).items():
            try:
                self.set_category_prefix(project_id, EntityCategory(cat_str), prefix)
            except ValueError:
                continue

        return {"custom_terms": added_terms, "whitelist_terms": added_wl}
