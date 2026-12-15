"""Human-readable names from the same authorized, frozen data used by the analysis."""
from commerce_hub.foundation.errors import HubError


def display_context(c, scope, manifest, session, cache=None):
    context = manifest.get("inventoryContext") or {}
    sku = next(iter(manifest["request"].get("skuIds", [])), None)
    result = {k: v for k, v in (manifest.get("displayContext") or {}).items()
              if k in {"productName", "storeName", "warehouseName", "salesNote"} and isinstance(v, str) and v}
    if not context or {"productName", "storeName", "warehouseName"} <= result.keys():
        return result
    cache = {} if cache is None else cache
    for ref in manifest.get("sourceFacts", []):
        if ref.get("storeId") != context.get("storeId"):
            continue
        key = ref["id"]
        try:
            if key not in cache:
                cache[key] = c.snapshots.read_fact(ref, scope.to_wire(), session)
            source = cache[key]
        except HubError:
            continue
        if not isinstance(source, dict):
            continue
        name = source.get("storeNames", {}).get(context["storeId"])
        if name:
            result.setdefault("storeName", name)
        resources = source.get("resources", {})
        products = [r for r in resources.get("products", {}).get("records", []) if r.get("sku") == sku]
        if len(products) == 1 and products[0].get("productName"):
            result.setdefault("productName", products[0]["productName"])
        warehouses = [r for r in resources.get("warehouses", {}).get("records", []) if r.get("id") == context.get("warehouseId")]
        if len(warehouses) == 1 and warehouses[0].get("name"):
            result.setdefault("warehouseName", warehouses[0]["name"])
    return result
