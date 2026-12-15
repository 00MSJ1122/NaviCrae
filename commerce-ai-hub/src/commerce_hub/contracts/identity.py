from dataclasses import dataclass
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError


@dataclass(frozen=True)
class AuthorizedScope:
    actor_id: str
    tenant_id: str
    environment: str
    store_ids: tuple[str, ...]
    auth_epoch: int

    def to_wire(self):
        body = {
            "tenantId": self.tenant_id,
            "environment": self.environment,
            "actorId": self.actor_id,
            "authorizationEpoch": self.auth_epoch,
            "storeIds": list(self.store_ids),
            "warehouseIds": [],
            "skuIds": [],
        }
        return {**body, "scopeHash": digest(body)}

    def require_store(self, store_id):
        if store_id not in self.store_ids:
            raise HubError("SCOPE_DENIED", 403)
