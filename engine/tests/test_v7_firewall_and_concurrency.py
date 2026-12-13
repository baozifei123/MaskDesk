from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from maskdesk.api.server import create_app
from maskdesk.detectors.firewall_policy import (
    FirewallEngine,
    FirewallMode,
    detect_tsv_table,
    is_macro_location,
    scale_tsv_numeric_cells,
)
from maskdesk.detectors.l1_rules import L1RuleDetector
from maskdesk.models import DetectionSource, EntityCategory, ScanFinding
from maskdesk.storage.ephemeral import EPHEMERAL_PROJECT_ID, EphemeralSessionStore
from maskdesk.storage.workspace import WorkspaceStore


def test_workspace_sqlite_wal_and_concurrent_access(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent_vault.db"
    store = WorkspaceStore(db_path=db_path)
    proj = store.create_project("并发压测项目")

    # Verify WAL mode is active
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            store.get_or_create_entity(
                proj.id,
                f"虚构测试企业{idx}有限公司",
                EntityCategory.COMPANY,
                aliases=[f"虚构{idx}"],
            )
            store.add_global_whitelist(f"全局放行词{idx % 4}")
            _ = store.list_entities(proj.id)
            _ = store.list_projects()
        except Exception as exc:  # pragma: no cover - test fails if any error collected
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(_worker, range(36)))

    assert errors == []
    assert len(store.list_entities(proj.id)) == 36
    assert len(store.list_global_whitelist()) == 4
    store.close()


def test_english_company_l1_detection() -> None:
    det = L1RuleDetector()
    text = (
        "We signed an NDA with Nova Semiconductor Co., Ltd. and "
        "Apex Holdings Pte. Ltd., advised by Meridian BioPharma GmbH."
    )
    findings = det.scan(text)
    companies = {f.canonical_text for f in findings if f.category == EntityCategory.COMPANY}
    assert "Nova Semiconductor Co., Ltd." in companies
    assert "Apex Holdings Pte. Ltd." in companies
    assert "Meridian BioPharma GmbH" in companies


def test_macro_location_granularity_and_public_whitelist(tmp_path: Path) -> None:
    assert is_macro_location("上海市") is True
    assert is_macro_location("广东省深圳市") is True
    assert is_macro_location("中国") is True
    assert is_macro_location("上海市浦东新区世纪大道1090号523室") is False
    assert is_macro_location("深圳市南山区高新南一道88号") is False

    store = WorkspaceStore(db_path=tmp_path / "fw.db")
    eph = EphemeralSessionStore()

    class _FakeL2:
        available = True

        def scan(self, text: str) -> list[ScanFinding]:
            out: list[ScanFinding] = []
            if "上海市" in text:
                out.append(
                    ScanFinding(
                        id="loc1",
                        text="上海市",
                        canonical_text="上海市",
                        category=EntityCategory.LOCATION,
                        source=DetectionSource.L2_NER,
                        confidence=0.92,
                    )
                )
            if "世纪大道1090号523室" in text:
                out.append(
                    ScanFinding(
                        id="loc2",
                        text="世纪大道1090号523室",
                        canonical_text="世纪大道1090号523室",
                        category=EntityCategory.LOCATION,
                        source=DetectionSource.L2_NER,
                        confidence=0.92,
                    )
                )
            if "证监会" in text:
                out.append(
                    ScanFinding(
                        id="pub1",
                        text="证监会",
                        canonical_text="证监会",
                        category=EntityCategory.COMPANY,
                        source=DetectionSource.L2_NER,
                        confidence=0.95,
                    )
                )
            return out

    fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=_FakeL2())  # type: ignore[arg-type]
    sample = "我们在上海市向证监会咨询，并寄送到世纪大道1090号523室，联系星河智算科技有限公司。"

    smart_keep_macro = fw.scan(
        EPHEMERAL_PROJECT_ID, sample, firewall_mode=FirewallMode.SMART, preserve_macro_location=True
    )
    texts = {f.canonical_text for f in smart_keep_macro.findings}
    assert "上海市" not in texts
    assert "证监会" not in texts
    assert "世纪大道1090号523室" in texts
    assert "星河智算科技有限公司" in texts

    smart_all_loc = fw.scan(
        EPHEMERAL_PROJECT_ID, sample, firewall_mode=FirewallMode.SMART, preserve_macro_location=False
    )
    assert "上海市" in {f.canonical_text for f in smart_all_loc.findings}

    # STRICT mode ignores unvaulted business/NER entities, keeping only deterministic regex + vaulted terms
    strict_res = fw.scan(
        EPHEMERAL_PROJECT_ID,
        "联系星河智算科技有限公司，手机号 13812345678",
        firewall_mode=FirewallMode.STRICT,
    )
    strict_texts = {f.canonical_text for f in strict_res.findings}
    assert "13812345678" in strict_texts
    assert "星河智算科技有限公司" not in strict_texts
    store.close()


def test_tsv_detection_scaling_and_safe_restore(tmp_path: Path) -> None:
    tsv = "序号\t客户名称\t年度\t营收(万元)\t增长率\n1\t星河智算科技有限公司\t2025\t1,200.50\t15.3%\n2\t晨曦精密制造有限公司\t2026\t850.00\t-4.2%"
    is_tsv, rows, cols = detect_tsv_table(tsv)
    assert is_tsv is True
    assert rows == 3
    assert cols == 5

    scaled, count = scale_tsv_numeric_cells(tsv, 0.5)
    assert count == 2
    assert "2025" in scaled
    assert "2026" in scaled
    assert "15.3%" in scaled
    assert "600.25" in scaled
    assert "425.00" in scaled

    # Ephemeral mask & restore must NOT corrupt freeform numbers in AI reply
    store = WorkspaceStore(db_path=tmp_path / "tsv.db")
    eph = EphemeralSessionStore()
    fw = FirewallEngine(store=store, ephemeral=eph, l2_detector=None)
    masked = fw.silent_mask(
        EPHEMERAL_PROJECT_ID,
        tsv,
        firewall_mode=FirewallMode.SMART,
        scale_tsv_amounts=True,
    )
    assert "[公司_01]" in masked.masked_text
    assert masked.scaled_cells == 2
    assert "\t" in masked.masked_text
    # Ensure formal SQLite projects were NOT polluted
    assert store.list_projects() == []

    ai_reply = "根据第 1 条分析，[公司_01] 在 2025 年增速达 15.3%，优于 [公司_02]。"
    restored = fw.restore(EPHEMERAL_PROJECT_ID, ai_reply)
    assert "星河智算科技有限公司" in restored.restored_text
    assert "晨曦精密制造有限公司" in restored.restored_text
    assert "2025" in restored.restored_text
    assert "15.3%" in restored.restored_text

    # Burn after use
    assert eph.clear() == 2
    assert eph.list_entities() == []
    store.close()


def test_firewall_and_global_whitelist_api_endpoints(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "api_fw.db", model_dir=None, session_token="tok-v7")
    client = TestClient(app)
    headers = {"X-MaskDesk-Token": "tok-v7"}

    # Global whitelist round-trip
    r = client.post("/api/global-whitelist", json={"text": "星河内部术语"}, headers=headers)
    assert r.status_code == 200
    assert "星河内部术语" in r.json()["items"]

    r = client.get("/api/global-whitelist", headers=headers)
    assert r.status_code == 200
    assert "星河内部术语" in r.json()["items"]

    # Silent mask & restore via ephemeral session
    r = client.post(
        "/api/firewall/silent-mask",
        json={
            "project_id": EPHEMERAL_PROJECT_ID,
            "text": "请联系星河智算科技有限公司，电话 13900001111。",
            "firewall_mode": "smart",
            "preserve_macro_location": True,
        },
        headers=headers,
    )
    assert r.status_code == 200
    masked_data = r.json()
    assert masked_data["replaced_count"] >= 2
    assert "星河智算科技有限公司" not in masked_data["masked_text"]

    r = client.post(
        "/api/firewall/restore",
        json={
            "project_id": EPHEMERAL_PROJECT_ID,
            "text": masked_data["masked_text"],
        },
        headers=headers,
    )
    assert r.status_code == 200
    assert "星河智算科技有限公司" in r.json()["restored_text"]
    assert "13900001111" in r.json()["restored_text"]

    # Ephemeral stats & clear
    st = client.get("/api/firewall/ephemeral/stats", headers=headers).json()
    assert st["entity_count"] >= 2
    cl = client.post("/api/firewall/ephemeral/clear", headers=headers).json()
    assert cl["cleared"] >= 2

    # Remove global whitelist item
    r = client.delete("/api/global-whitelist?text=星河内部术语", headers=headers)
    assert r.status_code == 200
    assert "星河内部术语" not in r.json()["items"]
