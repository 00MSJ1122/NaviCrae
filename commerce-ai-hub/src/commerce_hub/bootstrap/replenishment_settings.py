"""ERP port options only. Environment is read exclusively by bootstrap.settings.Settings."""

from pydantic import BaseModel, ConfigDict, SecretStr
from typing import Literal


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ERP_BASE_URL: str = "https://47.107.76.124/lingxing-erp"
    ERP_CONNECTION_ID: str = "TEACHING_ERP"
    ERP_APP_ID: str = ""
    ERP_APP_SECRET: SecretStr = SecretStr("")
    ERP_TLS_VERIFY: Literal[True] = True
    ERP_CA_FILE: str = ""
    ERP_TIMEOUT_READ: float = 8.0
    ERP_TIMEOUT_WRITE: float = 15.0
    ERP_MAX_CONCURRENCY: int = 3
    ERP_PAGE_LIMIT: int = 200
    ERP_SNAPSHOT_ENABLED: bool = True
    ERP_WRITE_ENABLED: bool = False
    ERP_LIVE: bool = False
    ERP_AS_OF: str = "2026-09-30"
    ERP_SKUS: str = "SKT-AT-NV-M"

    @property
    def erp_skus(self):
        return tuple(x.strip() for x in self.ERP_SKUS.split(",") if x.strip())
