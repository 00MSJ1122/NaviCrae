"""T6 快照端口与本地样本源：同一份数据必须绑定出同一个 snapshotId。"""

import json

from commerce_hub.modules.integrations.adapters.replenishment.fixture_source import FixtureSource


def _write(tmp_path, payload):
    path = tmp_path / "skus.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    return path


def _payload(available="55"):
    return {
        "asOf": "2026-09-30T00:00:00+08:00",
        "skus": [
            {
                "sku": "SKU-X",
                "warehouse": "华东服装仓",
                "buckets": {"stock": "100", "reserved": "30", "frozen": "10", "unsellable": "5"},
                "available": available,
                "existingSupply": "20",
                "dailyDemand": "10",
                "leadDays": 2,
                "safetyDays": 7,
                "moq": 10,
                "pack": 10,
                "unitCost": "68",
                "supplierName": "杭州青缇针织有限公司",
                "arrivalDay": 2,
                "quality": {
                    "maturedOrders": 20,
                    "qualityComplaints": 0,
                    "threshold": "0.05",
                    "minCohort": 20,
                },
            }
        ],
    }


def test_snapshot_id_is_stable_for_same_content(tmp_path):
    path = _write(tmp_path, _payload())
    first = FixtureSource(path).bind()
    second = FixtureSource(path).bind()
    assert first.snapshot_id == second.snapshot_id
    assert first.manifest_hash == second.manifest_hash
    assert len(first.snapshot_id) == 26


def test_snapshot_id_changes_when_content_changes(tmp_path):
    first = FixtureSource(_write(tmp_path, _payload())).bind()
    tmp2 = tmp_path / "second"
    tmp2.mkdir()
    second = FixtureSource(_write(tmp2, _payload(available="56"))).bind()
    assert first.snapshot_id != second.snapshot_id


def test_builtin_fixture_covers_seven_skus():
    source = FixtureSource.default()
    source.bind()
    assert source.list_skus() == ["SKU-A", "SKU-B", "SKU-C", "SKU-D", "SKU-E", "SKU-F", "SKU-G"]


def test_sku_a_numbers_match_gold_case():
    source = FixtureSource.default()
    source.bind()
    snap = source.load("SKU-A")
    assert snap.available == 55
    assert snap.existing_supply == 20
    assert snap.moq == 10
    assert snap.pack == 10
    assert snap.arrival_day == 2
    assert snap.target == 90


def test_sku_c_has_no_available():
    source = FixtureSource.default()
    source.bind()
    assert source.load("SKU-C").available is None


def test_unknown_sku_raises():
    source = FixtureSource.default()
    source.bind()
    import pytest

    from commerce_hub.foundation.replenishment_errors import AppError

    with pytest.raises(AppError) as exc:
        source.load("SKU-ZZZ")
    assert exc.value.code == "SNAPSHOT_NOT_FOUND"
