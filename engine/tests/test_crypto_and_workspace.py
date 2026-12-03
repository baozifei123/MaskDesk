from pathlib import Path
import pytest

from maskdesk.models import EntityCategory, MaskMode
from maskdesk.security.crypto import InvalidPasswordError
from maskdesk.storage.workspace import WorkspaceStore


def test_encrypted_sqlite_hides_client_secrets(tmp_path: Path):
    db_path = tmp_path / "vault.db"
    store = WorkspaceStore(db_path)
    proj = store.create_project("星河审计项目")
    store.get_or_create_entity(
        proj.id,
        canonical_text="杭州星河科技有限公司",
        category=EntityCategory.COMPANY,
        aliases=["星河科技"],
    )
    store.add_custom_term(proj.id, "天枢计划", EntityCategory.CUSTOM, aliases=["天枢"])
    store.close()

    raw_bytes = db_path.read_bytes()
    assert "杭州星河科技有限公司".encode("utf-8") not in raw_bytes
    assert "星河科技".encode("utf-8") not in raw_bytes
    assert "天枢计划".encode("utf-8") not in raw_bytes

    # Re-open with machine key succeeds
    reopened = WorkspaceStore(db_path)
    entities = reopened.list_entities(proj.id)
    assert len(entities) == 1
    assert entities[0].canonical_text == "杭州星河科技有限公司"
    assert entities[0].token == "[公司_01]"
    assert "星河科技" in entities[0].aliases
    reopened.close()


def test_master_password_protection_and_wrong_password(tmp_path: Path):
    db_path = tmp_path / "locked.db"
    store = WorkspaceStore(db_path, master_password="StrongPassword!123")
    proj = store.create_project("保密项目")
    store.get_or_create_entity(proj.id, "宁波远景贸易有限公司", EntityCategory.COMPANY)
    store.close()

    with pytest.raises(InvalidPasswordError):
        WorkspaceStore(db_path, master_password="WrongPassword")

    with pytest.raises(InvalidPasswordError):
        WorkspaceStore(db_path, master_password=None)

    unlocked = WorkspaceStore(db_path, master_password="StrongPassword!123")
    assert unlocked.list_entities(proj.id)[0].canonical_text == "宁波远景贸易有限公司"
    unlocked.close()


def test_cross_file_consistency_wipe_and_glossary_portability(tmp_path: Path):
    db_path = tmp_path / "work.db"
    store = WorkspaceStore(db_path)
    p1 = store.create_project("项目A")

    # First file encounters full name
    e1 = store.get_or_create_entity(p1.id, "杭州星河科技有限公司", EntityCategory.COMPANY, aliases=["星河科技"])
    # Second file encounters only short name -> must reuse same token!
    e2 = store.get_or_create_entity(p1.id, "星河科技", EntityCategory.COMPANY)
    assert e1.id == e2.id
    assert e2.token == "[公司_01]"
    assert e2.canonical_text == "杭州星河科技有限公司"

    # Distinct alias token option
    e3 = store.get_or_create_entity(
        p1.id, "杭州星河科技有限公司", EntityCategory.COMPANY, aliases=["星河科技"], distinct_alias_tokens=True
    )
    pairs = dict(e3.replacement_pairs(MaskMode.REVERSIBLE))
    assert pairs["杭州星河科技有限公司"] == "[公司_01]"
    assert pairs["星河科技"] == "[公司_01_简称]"

    # Export & import encrypted glossary
    store.add_custom_term(p1.id, "北斗核心算法", EntityCategory.CUSTOM, aliases=["北斗"])
    store.add_whitelist(p1.id, "测试放行词")
    blob = store.export_encrypted_glossary(p1.id, password="share-pwd")
    assert "北斗核心算法" not in blob

    p2 = store.create_project("项目B")
    stats = store.import_encrypted_glossary(p2.id, blob, password="share-pwd")
    assert stats["custom_terms"] == 1
    assert stats["whitelist_terms"] == 1
    assert store.list_custom_terms(p2.id)[0].text == "北斗核心算法"

    with pytest.raises(InvalidPasswordError):
        store.import_encrypted_glossary(p2.id, blob, password="bad-pwd")

    # Wipe project A
    store.wipe_project(p1.id)
    assert [p.id for p in store.list_projects()] == [p2.id]
    store.close()


def test_self_contained_machine_key_and_corrupt_key_recovery(tmp_path: Path):
    # New machine vault stores DPAPI key atomically inside SQLite (no orphan .key file)
    db_path = tmp_path / "atomic.db"
    store = WorkspaceStore(db_path)
    p = store.create_project("原子密钥项目")
    store.get_or_create_entity(p.id, "杭州星河科技有限公司", EntityCategory.COMPANY)
    store.close()
    assert not db_path.with_suffix(".key").exists()

    reopened = WorkspaceStore(db_path)
    assert reopened.list_entities(p.id)[0].canonical_text == "杭州星河科技有限公司"
    reopened.close()

    # Simulate legacy orphan .key mismatch: strip machine_key_blob and plant mismatched .key
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM meta WHERE key = 'machine_key_blob'")
    conn.commit()
    conn.close()
    db_path.with_suffix(".key").write_bytes(b"RAW:" + b"\x01" * 32)

    recovered = WorkspaceStore(db_path)
    # Quarantined corrupt DB backup exists and fresh DB is operational
    backups = list(tmp_path.glob("atomic.corrupt.*.db"))
    assert len(backups) == 1
    p_new = recovered.create_project("自愈后新项目")
    assert p_new.name == "自愈后新项目"
    recovered.close()
