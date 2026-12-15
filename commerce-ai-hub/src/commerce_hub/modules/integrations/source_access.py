"""Fresh origin check outside DB transactions, before report/evidence disclosure."""

from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import load_profile
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.modules.integrations.adapters.teaching_erp.pull import collect
import json


class SourceAccessGuard:
    def __init__(self, db, store, settings, analyses, profile_loader=None, collector=None):
        self.db, self.store, self.settings, self.analyses = db, store, settings, analyses
        self.profile_loader = profile_loader or (lambda: load_profile(settings))
        self.collector = collector or self._collect

    async def _collect(self, p, wire, order_sn):
        async with ErpClient(self.settings) as client:
            return await collect(client, p, wire, order_sn, self.settings.erp_source_timezone)

    async def check(self, scope, analysis_id):
        with self.db.uow() as s:
            _, manifest = self.analyses.authorize(s, scope, analysis_id)
        await self.manifest(manifest)

    async def manifest(self, manifest):
        if manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.modules.integrations.performance_sources import guard_manifest
            await guard_manifest(self, manifest)
            return
        if manifest.get("inventoryContext") and manifest["sourceMode"] == "erp-readonly":
            from types import SimpleNamespace
            from .scoped_replenishment import scope_from_wire
            from .inventory import verify_inventory_origin

            bundles = [json.loads(self.store.read(ArtifactRef(r["payloadRef"], r["contentHash"])))
                       for r in manifest["sourceFacts"]]
            await verify_inventory_origin(SimpleNamespace(db=self.db, store=self.store, settings=self.settings),
                                          scope_from_wire(manifest["scope"]), bundles)
        if (
            manifest["request"]["scenario"] in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}
            and manifest["sourceMode"] == "erp-readonly"
        ):
            from commerce_hub.modules.integrations.adapters.teaching_erp.operations import (
                verify_operations_origin,
            )

            await verify_operations_origin(self, manifest)
        if manifest["request"]["scenario"] in {"REPLENISHMENT", "SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
            CurrentAccess(self.db).check(manifest["scope"])
            from commerce_hub.modules.integrations.replenishment_snapshots import guard_current

            with self.db.uow() as s:
                guard_current(self.analyses.snapshots, manifest, s)
            return
        if manifest["sourceMode"] != "erp-readonly":
            return
        wire = manifest["scope"]
        CurrentAccess(self.db).check(wire)
        p = self.profile_loader()
        for ref in manifest["facts"]:
            # Internal content is loaded only after current local authorization.
            data = json.loads(self.store.read(ArtifactRef(ref["payloadRef"], ref["contentHash"])))
            frozen = data["erpProfile"]
            if frozen["profileHash"] != digest(p) or frozen["mappingVersion"] != p.get("mappingVersion"):
                raise HubError("ERP_MAPPING_CHANGED", 403)
            fresh = await self.collector(p, wire, data["orderId"])
            if fresh["erpProjectionHash"] != data["erpProjectionHash"]:
                raise HubError("SOURCE_CHANGED", 409)
        CurrentAccess(self.db).check(wire)
