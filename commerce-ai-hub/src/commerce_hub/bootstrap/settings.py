from decimal import Decimal
from pathlib import Path
from typing import Literal
from pydantic import Field, SecretStr, field_validator, model_validator
from urllib.parse import urlsplit
from pydantic_settings import BaseSettings, SettingsConfigDict

from commerce_hub.foundation.paths import ROOT


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", extra="ignore", populate_by_name=True, frozen=True
    )
    profile: Literal["cx_mvp"] = Field(default="cx_mvp", validation_alias="HUB_PROFILE")
    enabled_scenarios: list[str] = [
        "CX_KNOWLEDGE",
        "REPLENISHMENT",
        "SUPPLY_OPERATIONS",
        "SERVICE_OPERATIONS",
        "CONTRIBUTION",
        "ADS_OPERATIONS",
    ]
    cache_policy: Literal["NONE"] = "NONE"
    provider_mode: Literal["replay", "real-model"] = Field(
        default="real-model", validation_alias="MVP_PROVIDER_MODE"
    )
    source_mode: Literal["fixture", "erp-readonly"] = "fixture"
    operations_source_mode: Literal["fixture", "erp-readonly"] = "fixture"
    performance_source_mode: Literal["fixture", "erp-readonly"] = "erp-readonly"
    performance_diagnostics_enabled: bool = False
    embedded_analysis_worker: bool = False
    operations_stall_hours: int = Field(default=48, ge=1, le=720)
    rp_erp_write_enabled: bool = False
    business_forms_erp_write_enabled: bool = False
    rp_erp_app_id: SecretStr = SecretStr("")
    rp_erp_app_secret: SecretStr = SecretStr("")
    rp_erp_as_of: str = "2026-09-30"
    rp_erp_skus: str = "SKT-AT-NV-M"
    replenishment_source_mode: Literal["fixture", "erp-readonly"] = "fixture"
    replenishment_max_age_minutes: int = Field(default=1440, ge=1, le=10080)
    demo_mode: bool = True
    environment: Literal["sandbox"] = "sandbox"
    mysql_dsn: SecretStr = SecretStr("")
    demo_database_name: str = "commerce_hub_agents"
    artifact_root: Path = ROOT / "var/private"
    demo_username_a: str = Field(default="support-a", min_length=1, max_length=100)
    demo_password_a: SecretStr = SecretStr("")
    demo_password_b: SecretStr = SecretStr("")
    demo_password_approver: SecretStr = SecretStr("")
    allowed_origin: str = "http://127.0.0.1:8000"
    cookie_secure: bool = False
    model_base_url: str = ""
    model_id: str = ""
    model_api_key: SecretStr = SecretStr("")
    model_context_token_cap: int = 0
    model_max_output_tokens: int = 1600
    model_input_price: Decimal | None = None
    model_output_price: Decimal | None = None
    pricing_ref: str = ""
    model_bound_confirmed: bool = False
    analysis_cost_cap_usd: Decimal = Decimal("0.20")  # legacy USD profiles only
    analysis_cost_cap: Decimal = Decimal("0.50")
    billing_currency: Literal["USD", "CNY"] = "CNY"
    model_cached_input_price: Decimal = Decimal("0.03264")
    demo_business_asof: str = "2026-11-12T00:00:00Z"
    erp_base_url: str = "https://47.107.76.124/lingxing-erp"
    erp_connection_id: str = Field(default='TEACHING_ERP', pattern=r'^(TEACHING_ERP|OWN_ERP_[A-Z0-9_]{1,24})$')
    erp_username: SecretStr = SecretStr("")
    erp_password: SecretStr = SecretStr("")
    erp_ca_file: str = ""
    erp_source_profile_id: str = ""
    erp_source_timezone: str = ""
    knowledge_base_url: str = "https://47.107.76.124/data-lab"
    knowledge_api_key: SecretStr = SecretStr("")
    knowledge_ca_file: str = ""
    assistant_classifier_enabled: bool = True
    knowledge_retrieval_mode: Literal['LEXICAL', 'HYBRID'] = 'LEXICAL'
    knowledge_embedding_url: str = 'http://127.0.0.1:11434'
    knowledge_embedding_model: str = 'bge-m3:latest'
    knowledge_embedding_dimension: Literal[1024] = 1024
    knowledge_milvus_url: str = 'http://127.0.0.1:19530'
    knowledge_milvus_collection: str = 'commerce_hub_company_kb_v1'
    knowledge_milvus_token: SecretStr = SecretStr('')
    knowledge_dense_min_score: float = Field(default=0.55, ge=0, le=1)
    knowledge_bm25_min_terms: int = Field(default=2, ge=2, le=20)

    @field_validator('knowledge_embedding_url', 'knowledge_milvus_url')
    @classmethod
    def knowledge_loopback_url(cls, value):
        parsed = urlsplit(value)
        if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}
                or parsed.username or parsed.password or parsed.path not in {'', '/'}
                or parsed.query or parsed.fragment or not parsed.port):
            raise ValueError('knowledge service URL must be a bare loopback HTTP endpoint')
        return value.rstrip('/')

    @field_validator('knowledge_milvus_collection')
    @classmethod
    def company_collection_only(cls, value):
        import re
        if value != 'commerce_hub_company_kb_v1' and not re.fullmatch(r'commerce_hub_company_kb_test_[a-zA-Z0-9_]{1,64}', value):
            raise ValueError('project-owned Milvus collection required')
        return value

    @model_validator(mode="after")
    def enforce_profile(self):
        if (
            not self.enabled_scenarios
            or not set(self.enabled_scenarios)
            <= {"CX_KNOWLEDGE", "REPLENISHMENT", "SUPPLY_OPERATIONS", "SERVICE_OPERATIONS", "CONTRIBUTION", "ADS_OPERATIONS"}
            or not self.demo_mode
        ):
            raise ValueError("only CX_KNOWLEDGE/REPLENISHMENT sandbox profiles are enabled")
        if self.cost_cap <= 0:
            raise ValueError("positive cost cap required")
        if self.artifact_root.resolve().is_relative_to(ROOT / "src/commerce_hub/entrypoints/web"):
            raise ValueError("private artifacts must not be under web root")
        return self

    def source_mode_for(self, scenario):
        if scenario in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            return self.performance_source_mode
        if scenario in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
            return self.operations_source_mode
        return self.replenishment_source_mode if scenario == "REPLENISHMENT" else self.source_mode

    @property
    def cost_cap(self) -> Decimal:
        return self.analysis_cost_cap if self.billing_currency == "CNY" else self.analysis_cost_cap_usd

    @property
    def model_status(self) -> str:
        if self.provider_mode == "replay":
            return "DEMO_REPLAY"
        required = (
            self.model_base_url,
            self.model_id,
            self.model_api_key.get_secret_value(),
            self.pricing_ref,
        )
        prices = (self.model_input_price, self.model_output_price)
        if (
            not self.model_bound_confirmed
            or not all(required)
            or self.model_context_token_cap <= 0
            or any(p is None or p < 0 for p in prices)
        ):
            return "NOT_CONFIGURED"
        return "CONFIGURED_NOT_VERIFIED"

    @property
    def release_id(self) -> str:
        return (
            "cap-agents-langgraph-real-v2"
            if self.provider_mode == "real-model"
            else "cap-agents-langgraph-replay-v2"
        )

    def check_release(self, provider_mode: str, release_id: str) -> None:
        if provider_mode != self.provider_mode or release_id != self.release_id:
            raise ValueError("RELEASE_MISMATCH")
