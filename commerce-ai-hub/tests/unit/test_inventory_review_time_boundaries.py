from datetime import date, datetime
import json
from pathlib import Path
import pytest
from commerce_hub.entrypoints.api.routers import inventory as api
from commerce_hub.modules.domain.inventory.query import query_inventory


def test_capture_business_today_is_beijing_even_when_host_date_is_previous_day(monkeypatch):
    class HostUTCDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 12)

    class BeijingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert str(tz) == "Asia/Shanghai"
            return cls(2026, 11, 13, 0, 15, tzinfo=tz)

    monkeypatch.setattr(api, "date", HostUTCDate)
    monkeypatch.setattr(api, "datetime", BeijingClock)
    assert api.CaptureRequest(dateFrom="2026-11-13", dateTo="2026-11-13").dateTo == "2026-11-13"
    with pytest.raises(ValueError):
        api.CaptureRequest(dateFrom="2026-11-14", dateTo="2026-11-14")


@pytest.mark.parametrize("asof,expected", [("2026-11-12T16:00:00Z", "20"), ("2026-11-11T16:00:00Z", None)])
def test_erp_batch_age_requires_matching_official_quantity_and_observation(asof, expected):
    b = json.loads(Path("fixtures/inventory/demo.json").read_text("utf8"))
    b["sourceMode"] = "erp-readonly"
    b["resources"]["batches"]["records"][0]["asOf"] = asof
    result = query_inventory(
        b,
        dict(
            dateFrom="2026-11-01", dateTo="2026-11-10", skus=["TEE-R-M"], storeIds=["SA"], warehouseIds=["W1"]
        ),
    )
    assert result["rows"][0]["metrics"]["ageDays"]["value"] == expected
