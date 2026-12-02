"""行业门类回填脚本单测（add-sw-industry-source，零网络：stub client）。

覆盖：
(a) 默认源 = 申万一级批量映射，在册 A 股全池写入并统一覆盖既有分类；
(b) 探针覆盖率门禁（低于阈值整批中止、不写库）；
(c) 映射未覆盖代码保持空值、不跨体系补齐；
(d) cninfo 降级路径保留原语义（只补空值、逐票取数）；
(e) 主表为空且未显式指定标的 → 退 2。
"""

from __future__ import annotations

import pytest
from scripts.backfill_industry import main, run_backfill

from finance_agent.data.snapshot import (
    get_security_master,
    init_snapshot_db,
    update_security_master_industry,
    upsert_security_master,
)

_CODES = ["600001", "600002", "600003", "600004", "600005"]


class FakeIndustryClient:
    """只实现 ``fetch_industry`` 的 cninfo stub 客户端（零网络）。"""

    def __init__(self, *, data=None, fail=()):
        self.data = data or {}
        self.fail = set(fail)
        self.calls: list[str] = []

    def fetch_industry(self, code: str) -> dict:
        self.calls.append(code)
        if code in self.fail:
            raise RuntimeError("cninfo down")
        return self.data.get(code, {})


class FakeSwClient:
    """只实现 ``fetch_industry_map_sw`` 的申万 stub 客户端（零网络）。"""

    def __init__(self, *, mapping=None, fail=False):
        self.mapping = mapping or {}
        self.fail = fail
        self.calls = 0

    def fetch_industry_map_sw(self) -> dict[str, str]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("sw down")
        return dict(self.mapping)


def _seed_db(tmp_path):
    db = tmp_path / "snap.db"
    init_snapshot_db(db)
    upsert_security_master(
        [{"code": code, "name": code, "list_date": "2020-01-02"} for code in _CODES]
        + [{"code": "600519", "name": "贵州茅台", "list_date": "2001-08-27"}],
        db_path=db,
    )
    update_security_master_industry({"600519": "食品饮料"}, db_path=db)
    return db


def _seed_pool_db(tmp_path):
    db = tmp_path / "pool.db"
    init_snapshot_db(db)
    upsert_security_master(
        [
            {"code": "600001", "name": "沪主板", "list_date": "2020-01-02"},
            {"code": "920001", "name": "北交所", "list_date": "2024-01-02"},
            {"code": "900901", "name": "沪B", "list_date": "2020-01-02"},
            {
                "code": "600002",
                "name": "已退市",
                "list_date": "2010-01-02",
                "delist_date": "2023-01-02",
            },
        ],
        db_path=db,
    )
    return db


def test_default_sw_source_overwrites_existing_and_writes_all(tmp_path):
    """默认源 = 申万：在册 A 股全池写入，既有 cninfo 分类被统一覆盖。"""
    db = _seed_db(tmp_path)
    mapping = dict.fromkeys(_CODES, "电子") | {"600519": "白酒"}
    summary = run_backfill(db_path=db, client=FakeSwClient(mapping=mapping))

    assert summary["source"] == "sw"
    assert summary["attempted"] == len(_CODES) + 1
    assert summary["found"] == len(_CODES) + 1
    assert summary["written"] == len(_CODES) + 1
    master = get_security_master(db_path=db)
    assert master["600001"]["industry_l1"] == "电子"
    assert master["600519"]["industry_l1"] == "白酒"  # 统一为申万口径


def test_sw_probe_below_threshold_aborts_without_write(tmp_path):
    db = _seed_db(tmp_path)
    summary = run_backfill(
        db_path=db,
        probe=5,
        min_success_rate=0.9,
        client=FakeSwClient(mapping={"600001": "电子", "600002": "银行"}),
    )

    assert summary["source"] == "sw"
    assert summary["aborted"] is True
    assert summary["probe_success_rate"] == pytest.approx(2 / 5)
    assert summary["found"] == 2  # 全池映射覆盖数（不只是探针段）
    assert summary["written"] == 0
    master = get_security_master(db_path=db)
    assert all(master[code]["industry_l1"] is None for code in _CODES)
    assert master["600519"]["industry_l1"] == "食品饮料"


def test_sw_uncovered_codes_stay_empty(tmp_path):
    db = _seed_db(tmp_path)
    summary = run_backfill(
        db_path=db, client=FakeSwClient(mapping=dict.fromkeys(_CODES[:3], "电子"))
    )

    assert summary["found"] == 3
    assert summary["uncovered"] == 3  # 600004 / 600005 / 600519
    master = get_security_master(db_path=db)
    assert master["600004"]["industry_l1"] is None
    assert master["600005"]["industry_l1"] is None
    assert master["600519"]["industry_l1"] == "食品饮料"  # 未被映射覆盖，保持原值


def test_sw_mapping_failure_aborts_without_write(tmp_path):
    db = _seed_db(tmp_path)
    summary = run_backfill(db_path=db, client=FakeSwClient(fail=True))

    assert summary["source"] == "sw"
    assert summary["aborted"] is True
    assert summary["written"] == 0


def test_sw_empty_pool_returns_zero_without_error(tmp_path):
    db = _seed_db(tmp_path)
    summary = run_backfill(symbols=[], client=FakeSwClient(mapping={"600001": "电子"}))

    assert summary["attempted"] == 0
    assert summary["found"] == 0
    assert summary["written"] == 0
    assert summary["aborted"] is False


def test_active_a_share_pool_excludes_b_share_and_delisted(tmp_path):
    import scripts.backfill_industry as backfill_module

    db = _seed_pool_db(tmp_path)
    assert backfill_module._active_a_share_codes(db) == ["600001", "920001"]


def test_cninfo_source_preserves_missing_only_semantics(tmp_path):
    """降级路径保留原语义：只补空值，既有值不被覆盖。"""
    db = _seed_db(tmp_path)
    client = FakeIndustryClient(data={code: {"industry": "电子"} for code in _CODES})
    summary = run_backfill(db_path=db, source="cninfo", client=client)

    assert summary["source"] == "cninfo"
    assert summary["attempted"] == len(_CODES)
    assert summary["written"] == len(_CODES)
    assert "600519" not in client.calls  # 已有行业值不重取
    master = get_security_master(db_path=db)
    assert master["600519"]["industry_l1"] == "食品饮料"


def test_cninfo_only_non_empty_industry_written(tmp_path):
    db = _seed_db(tmp_path)
    client = FakeIndustryClient(
        data={
            "600001": {"industry": "电子"},
            "600002": {"industry": ""},
            "600003": {},
            "600004": {"name": "无行业字段"},
        }
    )
    summary = run_backfill(db_path=db, source="cninfo", client=client)

    assert summary["found"] == 1
    assert summary["written"] == 1
    master = get_security_master(db_path=db)
    assert master["600001"]["industry_l1"] == "电子"
    assert master["600002"]["industry_l1"] is None


def test_cninfo_probe_below_threshold_aborts_without_write(tmp_path):
    db = _seed_db(tmp_path)
    client = FakeIndustryClient(
        data={"600001": {"industry": "电子"}, "600002": {"industry": "银行"}}
    )
    summary = run_backfill(
        db_path=db, source="cninfo", probe=5, min_success_rate=0.9, client=client
    )

    assert summary["aborted"] is True
    assert summary["probe_success_rate"] == pytest.approx(2 / 5)
    assert summary["written"] == 0


def test_cninfo_probe_pass_then_full_backfill(tmp_path):
    db = _seed_db(tmp_path)
    client = FakeIndustryClient(data={code: {"industry": "电子"} for code in _CODES})
    summary = run_backfill(db_path=db, source="cninfo", probe=2, client=client)

    assert summary["aborted"] is False
    assert summary["probe_success_rate"] == pytest.approx(1.0)
    assert summary["written"] == len(_CODES)


def test_cninfo_lookup_exception_counted_not_fatal(tmp_path):
    db = _seed_db(tmp_path)
    client = FakeIndustryClient(
        data={code: {"industry": "电子"} for code in _CODES},
        fail=("600001",),
    )
    summary = run_backfill(db_path=db, source="cninfo", client=client)

    assert summary["failed"] == 1
    assert summary["written"] == len(_CODES) - 1
    master = get_security_master(db_path=db)
    assert master["600001"]["industry_l1"] is None


def test_empty_master_without_symbols_exits_2(tmp_path):
    db = tmp_path / "empty.db"
    init_snapshot_db(db)
    assert main(["--db", str(db)]) == 2


def test_missing_pool_excludes_existing_and_limit_applies(tmp_path):
    """cninfo 缺省池 = industry_l1 为空的代码（按代码升序），供 --limit 截断。"""
    import scripts.backfill_industry as backfill_module

    db = _seed_db(tmp_path)
    assert backfill_module._missing_industry_codes(db) == sorted(_CODES)
