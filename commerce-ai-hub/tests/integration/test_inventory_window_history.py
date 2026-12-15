import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select

from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.inventory import load_bundles, publish_inventory, verify_inventory_origin
from tests.integration.test_inventory_api import erp_snapshot


def advance(c, scope, original, stamp="2026-11-14T00:00:00Z"):
    later = deepcopy(original)
    later["capturedAt"] = later["stockObservedAt"] = stamp
    later["salesWindow"] = {"fromDate": "2026-11-02", "toDate": "2026-11-11"}
    for row in later["resources"]["sales"]["records"]:
        row.update(fromDate="2026-11-02", toDate="2026-11-11")
    return later, publish_inventory(c, scope, later)


def test_old_explicit_period_is_queryable_after_automatic_refresh(seeded, monkeypatch):
    c, scope, b, ref, _ = erp_snapshot(seeded, monkeypatch)
    later, newest = advance(c, scope, b)
    current, refs = load_bundles(c, scope, ["SA"])
    assert refs[0]["version"] == newest["version"]
    old, refs = load_bundles(c, scope, ["SA"], **dict(start=b["salesWindow"]["fromDate"], end=b["salesWindow"]["toDate"]))
    assert refs[0]["version"] == ref["version"]
    assert old[0]["salesWindow"] == b["salesWindow"]
    asyncio.run(verify_inventory_origin(c, scope, old))
    with pytest.raises(HubError, match="INVENTORY_WINDOW_CAPTURE_REQUIRED"):
        load_bundles(c, scope, ["SA"], "2026-11-03", "2026-11-12")


@pytest.mark.parametrize("revoke_latest", [True, False])
def test_period_lookup_cannot_resurrect_revoked_snapshots(seeded, monkeypatch, revoke_latest):
    c, scope, b, ref, _ = erp_snapshot(seeded, monkeypatch)
    _, newest = advance(c, scope, b)
    target = newest if revoke_latest else ref
    with c.db.uow() as s:
        row = s.scalar(select(FactRecord).where(FactRecord.content_hash == target["version"]))
        row.revoked = True
    with pytest.raises(HubError, match="SOURCE_REVOKED"):
        load_bundles(c, scope, ["SA"], b["salesWindow"]["fromDate"], b["salesWindow"]["toDate"])


def test_latest_revoked_copy_of_same_period_blocks_older_valid_copy(seeded, monkeypatch):
    c, scope, b, ref, _ = erp_snapshot(seeded, monkeypatch)
    replacement = deepcopy(b)
    replacement["capturedAt"] = replacement["stockObservedAt"] = "2026-11-14T00:00:00Z"
    newer = publish_inventory(c, scope, replacement)
    advance(c, scope, b, "2026-11-15T00:00:00Z")
    with c.db.uow() as s:
        s.scalar(select(FactRecord).where(FactRecord.content_hash == newer["version"])).revoked = True
    with pytest.raises(HubError, match="SOURCE_REVOKED"):
        load_bundles(c, scope, ["SA"], b["salesWindow"]["fromDate"], b["salesWindow"]["toDate"])


def test_historical_period_rechecks_current_erp_store_authorization(seeded, monkeypatch):
    c, scope, b, ref, allowed = erp_snapshot(seeded, monkeypatch)
    advance(c, scope, b)
    allowed.remove(2)
    old, _ = load_bundles(c, scope, ["SA"], b["salesWindow"]["fromDate"], b["salesWindow"]["toDate"])
    with pytest.raises(HubError, match="ERP_SCOPE_UNKNOWN"):
        asyncio.run(verify_inventory_origin(c, scope, old))


def test_historical_period_cannot_bypass_changed_source_mapping(seeded, monkeypatch):
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations
    c, scope, b, ref, _ = erp_snapshot(seeded, monkeypatch)
    p = deepcopy(operations.load_operations_profile())
    p["mappingVersion"] = "changed"
    monkeypatch.setattr(operations, "load_operations_profile", lambda: p)
    later = deepcopy(b)
    later["mappingHash"] = digest(p)
    advance(c, scope, later)
    with pytest.raises(HubError, match="INVENTORY_MAPPING_CHANGED"):
        load_bundles(c, scope, ["SA"], b["salesWindow"]["fromDate"], b["salesWindow"]["toDate"])
