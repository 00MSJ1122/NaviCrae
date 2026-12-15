import pytest
from commerce_hub.bootstrap.settings import Settings


def test_default_profile_is_scoped():
    s = Settings(_env_file=None)
    assert s.profile == "cx_mvp"
    assert set(s.enabled_scenarios) == {
        "CX_KNOWLEDGE",
        "REPLENISHMENT",
        "SUPPLY_OPERATIONS",
        "SERVICE_OPERATIONS",
        "CONTRIBUTION",
        "ADS_OPERATIONS",
    }
    assert s.provider_mode == "replay"
    assert s.source_mode == "fixture"
    assert s.embedded_analysis_worker is False


@pytest.mark.parametrize(
    "values",
    [
        {"profile": "production"},
        {"enabled_scenarios": ["VOC"]},
        {"cache_policy": "GLOBAL"},
        {"provider_mode": "auto"},
    ],
)
def test_unsupported_capability_is_rejected(values):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **values)


def test_real_missing_key_never_falls_back():
    s = Settings(_env_file=None, provider_mode="real-model", model_api_key="")
    assert s.provider_mode == "real-model"
    assert s.model_status == "NOT_CONFIGURED"


def test_worker_cannot_accept_another_release():
    s = Settings(_env_file=None)
    with pytest.raises(ValueError):
        s.check_release("real-model", "cap-cx-mvp-real-v1")
