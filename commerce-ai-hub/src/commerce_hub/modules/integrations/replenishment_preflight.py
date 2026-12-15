"""Read ERP again before the first business write, without trusting timestamps as facts."""

from commerce_hub.foundation.clock import canonical, iso, new_id, utcnow
from decimal import Decimal
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import AuditEvent
from .scoped_replenishment import scoped_row, projection


def legacy_facts(payload):
    numbers = (
        "stock", "available", "existingSupply", "leadDays", "safetyDays",
        "moq", "pack", "unitCost", "dailySales",
    )
    result = {
        key: payload.get(key) for key in (*numbers, "supplierName", "warehouse", "defect", "arrivals")
    }
    for key in numbers:
        if result[key] is not None:
            value = Decimal(str(result[key]))
            if not value.is_finite():
                raise ValueError("nonfinite ERP fact")
            result[key] = format(value.normalize(), "f")
    return result


async def verify_before_submit(c, scope, manifest, plan):
    if manifest["sourceMode"] != "erp-readonly":
        return {"checkedAt": iso(utcnow()), "mode": "fixture"}
    frozen = c.snapshots.read_fact(manifest["facts"][0], manifest["scope"])
    context = manifest.get("inventoryContext")
    try:
        if context:
            from .inventory import load_bundles, verify_inventory_origin, completed_bundles, publish_inventory
            from .adapters.teaching_erp.inventory import InventoryClient, collect_inventory
            from .adapters.teaching_erp.operations import load_operations_profile

            old, refs = load_bundles(c, scope, [context["storeId"]], context["dateFrom"], context["dateTo"])
            await verify_inventory_origin(c, scope, old)
            async with InventoryClient(c.settings) as client:
                fresh = await collect_inventory(
                    client,
                    load_operations_profile(),
                    scope.to_wire(),
                    [context["storeId"]],
                    context["dateFrom"],
                    context["dateTo"],
                )
                await verify_inventory_origin(c, scope, fresh, client=client)
            # Compare source facts before applying manual completion. A source filling an
            # old gap is a change, even when it happens to equal the previous manual value.
            from .replenishment_attribution import apply_attributions

            old_attributed = apply_attributions(c, scope, old[0])
            fresh_attributed = apply_attributions(c, scope, fresh[0])
            before = projection(scoped_row(old_attributed, context, plan["sku"]))
            try:
                after = projection(scoped_row(fresh_attributed, context, plan["sku"]))
            except HubError:
                for bundle in fresh:
                    publish_inventory(c, scope, bundle)
                raise HubError("ERP_FACTS_CHANGED", 409) from None

            def supply_state(bundle):
                groups = bundle["resources"]
                return {
                    "inventory": sorted(
                        [
                            {k: v for k, v in r.items() if k != "asOf"}
                            for r in groups["inventory"]["records"]
                            if r.get("sku") == plan["sku"]
                        ],
                        key=canonical,
                    ),
                    "products": sorted(
                        [r for r in groups["products"]["records"] if r.get("sku") == plan["sku"]],
                        key=canonical,
                    ),
                    "quality": sorted(
                        [
                            r
                            for r in groups.get("quality", {}).get("records", [])
                            if r.get("sku") == plan["sku"]
                        ],
                        key=canonical,
                    ),
                    "sales": sorted(
                        [r for r in groups["sales"]["records"] if r.get("sku") == plan["sku"]], key=canonical
                    ),
                    "arrivals": sorted(
                        [r for r in groups["arrivals"]["records"] if r.get("sku") == plan["sku"]],
                        key=canonical,
                    ),
                    "pending": sorted(
                        [
                            r
                            for r in bundle.get("attributionIssues", [])
                            if r.get("sku") in (None, plan["sku"])
                        ],
                        key=canonical,
                    ),
                    "coverage": [
                        groups[n]["coverage"] for n in ("inventory", "sales", "arrivals", "products")
                    ],
                }

            if canonical(before) != canonical(after) or canonical(supply_state(old[0])) != canonical(
                supply_state(fresh[0])
            ):
                for bundle in fresh:
                    publish_inventory(c, scope, bundle)
                raise HubError("ERP_FACTS_CHANGED", 409)
            enriched = completed_bundles(c, scope, old, refs)[0]
            effective = projection(scoped_row(enriched, context, plan["sku"]))
            if canonical(effective) != canonical({k: frozen.get(k) for k in effective}):
                raise HubError("ERP_FACTS_CHANGED", 409)
        else:
            from .adapters.replenishment.erp_snapshot_reader import ErpSnapshotReader
            from .adapters.replenishment.batch_reader import BatchErpClient
            from .replenishment_capture import capture

            source = c.snapshots.read_fact(manifest["sourceFacts"][0], manifest["scope"])
            client = BatchErpClient(c.replenishment_erp_options())
            reader = ErpSnapshotReader(client, (plan["sku"],), c.settings.rp_erp_as_of)
            try:
                await reader.warm()
                raw = reader.payload[plan["sku"]]
                before = legacy_facts(source)
                after = legacy_facts(raw)
                if canonical(before) != canonical(after):
                    await capture(c, scope, reader)
                    raise HubError("ERP_FACTS_CHANGED", 409)
            finally:
                await client.aclose()
    except HubError:
        raise
    except Exception:
        raise HubError("ERP_RECHECK_FAILED", 409) from None
    checked = {
        "checkedAt": iso(utcnow()),
        "sourceVersion": manifest["facts"][0]["sourceVersion"],
        "storeId": context["storeId"] if context else manifest["facts"][0]["storeId"],
        "warehouseId": context["warehouseId"] if context else None,
    }
    with c.db.uow() as session:
        session.add(
            AuditEvent(
                id=new_id(),
                actor_id=scope.actor_id,
                event_type="ERP_PREFLIGHT_PASSED",
                reason_code="READ_ONLY_FACTS_UNCHANGED",
                details_json=checked,
            )
        )
    return checked
