import pytest
from commerce_hub.foundation.errors import HubError


def bundle():
    return {
        "schemaVersion": "operations-v1",
        "tenantId": "DEMO_TA",
        "environment": "sandbox",
        "storeId": "ERP_S1",
        "sourceMode": "fixture",
        "dataAsOf": "2026-09-30T00:00:00+08:00",
        "capturedAt": "2026-11-13T00:00:00+08:00",
        "resources": {
            "orders": {
                "status": "AVAILABLE",
                "coverage": "COMPLETE",
                "reason": None,
                "records": [{"id": "o1", "sku": "s1", "quantity": "3", "status": "OPEN"}],
            }
        },
    }


def test_operations_preserves_unknown_resources_and_timezone():
    from commerce_hub.contracts.operations import validate_bundle, resource

    value = validate_bundle(bundle())
    assert resource(value, "orders")[0]["quantity"] == "3"
    assert resource(value, "trackingEvents") is None
    assert value["dataAsOf"].endswith("+08:00")


@pytest.mark.parametrize(
    "change", ["negative", "not_finite", "personal", "naive_time", "future_capture", "unknown_status"]
)
def test_operations_rejects_invalid_or_personal_source(change):
    from commerce_hub.contracts.operations import validate_bundle

    b = bundle()
    if change == "negative":
        b["resources"]["orders"]["records"][0]["quantity"] = "-1"
    if change == "not_finite":
        b["resources"]["orders"]["records"][0]["quantity"] = "NaN"
    if change == "personal":
        b["resources"]["orders"]["records"][0]["buyer"] = "private customer"
    if change == "naive_time":
        b["dataAsOf"] = "2026-09-30T00:00:00"
    if change == "future_capture":
        b["capturedAt"] = "2026-09-01T00:00:00Z"
    if change == "unknown_status":
        b["resources"]["orders"]["status"] = "DONE"
    with pytest.raises(HubError):
        validate_bundle(b)


def test_missing_is_distinct_from_complete_empty():
    from commerce_hub.contracts.operations import validate_bundle, resource

    b = bundle()
    b["resources"]["orders"]["records"] = []
    assert resource(validate_bundle(b), "orders") == []
    b["resources"]["orders"] = {
        "status": "UNAVAILABLE",
        "reason": "SOURCE_MISSING",
        "coverage": "PARTIAL",
        "records": [],
    }
    assert resource(validate_bundle(b), "orders") is None


def test_erp_operations_requires_current_explicit_local_mapping(monkeypatch):
    from commerce_hub.modules.integrations.operations import validate_local_mapping
    from commerce_hub.foundation.clock import digest
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.adapters.teaching_erp import operations

    profile = {
        "approvedBy": "USER_2026-11-13",
        "actorId": "A",
        "tenantId": "T",
        "environment": "sandbox",
        "stores": [{"localStoreId": "S"}],
    }
    monkeypatch.setattr(operations, "load_operations_profile", lambda: profile)
    wire = {"actorId": "A", "tenantId": "T", "environment": "sandbox"}
    value = {"sourceMode": "erp-readonly", "storeId": "S", "mappingHash": digest(profile)}
    validate_local_mapping(value, wire)
    profile["stores"][0]["localStoreId"] = "another"
    with pytest.raises(HubError, match="OPERATIONS_MAPPING_CHANGED"):
        validate_local_mapping(value, wire)
