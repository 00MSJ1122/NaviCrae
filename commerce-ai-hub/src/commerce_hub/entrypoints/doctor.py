from sqlalchemy import text
from commerce_hub.bootstrap.releases import contracts
from commerce_hub.entrypoints.api.health import capabilities
from commerce_hub.foundation.clock import new_id


def diagnose(c):
    result = capabilities(c)
    result.update(realModelGate="BLOCKED", erpGate="PENDING", formalCxGate="BLOCKED_MISSING_CX_HELDOUT")
    try:
        with c.db.uow() as s:
            s.execute(text("SELECT 1 FROM alembic_version"))
        result["mysql"] = "READY"
        ref = c.store.put_named("doctor/" + new_id() + ".json", b'{"probe":true}')
        assert c.store.read(ref) == b'{"probe":true}'
        result["privateArtifacts"] = "READY"
        contracts()
        result["contracts"] = "READY"
        result["gate"] = "LOCAL_RUNTIME_READY"
    except Exception:
        result["gate"] = "IMPLEMENTATION_OR_LOCAL_ENV_FAILURE"
    if (
        c.settings.provider_mode == "real-model"
        and result["model"] != "PREFLIGHT_VERIFIED_NOT_QUALITY_ACCEPTED"
    ):
        result["gate"] = "BLOCKED_EXTERNAL_CONDITIONS"
    if c.settings.source_mode == "erp-readonly":
        result["gate"] = "BLOCKED_EXTERNAL_CONDITIONS"
    return result
