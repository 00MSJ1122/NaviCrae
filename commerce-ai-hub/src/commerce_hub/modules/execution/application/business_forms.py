"""Only an explicit submit command executes an approved, frozen platform form."""

from decimal import Decimal, InvalidOperation
from datetime import timedelta
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from commerce_hub.foundation.clock import digest, iso, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.business_form_models import BusinessFormClaim, BusinessFormExecution
from commerce_hub.modules.collaboration.application.form_catalog import get_definition
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import canonical_snapshot, gateway, unwrap


def equal(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        return all(key in left and equal(left[key], value) for key, value in right.items())
    if isinstance(left, list) and isinstance(right, list):
        for key in ("sku", "inventory_id", "id"):
            if left and right and all(isinstance(x, dict) and x.get(key) is not None for x in left + right):
                a, b = {x[key]: x for x in left}, {x[key]: x for x in right}
                if len(a) != len(left) or len(b) != len(right):
                    return False
                return set(a) == set(b) and all(equal(a[k], b[k]) for k in b)
        return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right))
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float, Decimal)) or isinstance(right, (int, float, Decimal)):
        try:
            return Decimal(str(left)) == Decimal(str(right))
        except InvalidOperation:
            return False
    return left == right


def numeric_wire(value):
    number = Decimal(value)
    out = float(number)
    if Decimal(str(out)) != number:
        raise HubError("FORM_DECIMAL_PRECISION_UNSUPPORTED", 409)
    return out


def create_body(kind, values, source, key):
    d = get_definition(kind)
    if kind == "STOCK_COUNT":
        return {"count_no": "BF-" + key, "warehouse_id": values["warehouse_id"], "reason": values["reason"]}
    body = {f["key"]: values.get(f["key"]) for f in d["fields"] if f["key"] not in {"reason", "receipt_no", "bill_no"}}
    for f in d["fields"]:
        if f["kind"] == "decimal" and body.get(f["key"]) is not None:
            body[f["key"]] = numeric_wire(body[f["key"]])
    if d["lineFields"]:
        body["item_list"] = values["item_list"]
        body["quantity"] = sum(line["quantity"] for line in values["item_list"])
    if kind in {"INBOUND_ORDER", "OUTBOUND_ORDER", "TRANSFER_ORDER"}:
        body["order_sn"] = "BF-" + key
    elif kind == "SHIPPING_PLAN":
        body.update({"plan_no": "BF-" + key, "store_name": source["erpStoreName"], "sku_count": len(values["item_list"])})
    elif kind == "LOGISTICS_COST":
        body.update({"reference_no": source["row"]["shipment_id"], "type": "头程运费"})
    return body


def business_claims(kind, values, source):
    claims = []
    if kind in {"INBOUND_ORDER", "SUPPLIER_RECEIPT"}:
        claims.append(["RECEIPT", values["receipt_no"]])
        if source.get("resource") == "supplier-deliveries":
            claims.append(["DELIVERY_RECEIVE", source["id"]])
    elif kind == "LOGISTICS_COST":
        claims.append(["FREIGHT_BILL", values["bill_no"]])
    elif kind == "WAREHOUSE_CREATE":
        claims.append(["WAREHOUSE", values["warehouse_code"]])
    elif kind in {"QUALITY_INSPECTION", "OUTBOUND_CONFIRM", "TRANSFER_RECEIVE", "STOCK_ADJUSTMENT"}:
        claims.append([kind, source["resource"], source["id"]])
    return claims


class BusinessFormExecutions:
    def __init__(self, c):
        self.c = c

    def _save(self, scope, identifier, **details):
        with self.c.db.uow() as session:
            self.c.business_forms.execution_guard(session, scope, identifier)
            record = session.get(BusinessFormExecution, identifier)
            record.receipt = {**record.receipt, **details}

    async def _write(self, erp, scope, identifier, phase, method, path, body):
        # Commit the phase before sending; crashes become a read-only reconciliation.
        self._save(scope, identifier, phase=phase)
        return await erp.write(method, path, body)

    async def execute(self, scope, identifier, revision):
        with self.c.db.uow() as session:
            row = self.c.business_forms.access(session, scope, identifier, "EXECUTOR")
            old = session.get(BusinessFormExecution, identifier)
            if old:
                if old.state == "SUCCEEDED":
                    return {**old.receipt, "idempotent": True}
                raise HubError("FORM_RECONCILIATION_REQUIRED", 409)
            if row.revision != revision or row.state != "APPROVED":
                raise HubError("FORM_APPROVAL_REQUIRED", 409)
            self.c.business_forms.execution_guard(session, scope, identifier)
            kind, values, source, approved_hash = row.business_type, dict(row.values_json), dict(row.source_json), row.approval_hash
        if not self.c.settings.business_forms_erp_write_enabled:
            raise HubError("ERP_WRITE_DISABLED", 403)
        d = get_definition(kind)
        async with gateway(self.c, scope, source["storeId"], d["shared"]) as erp:
            try:
                preflight = await erp.preflight(kind, values, source)
            except HubError as exc:
                with self.c.db.uow() as session:
                    row = self.c.business_forms.access(session, scope, identifier, "EXECUTOR")
                    if row.state == "APPROVED" and row.revision == revision and not session.get(BusinessFormExecution, identifier):
                        row.state, row.approval_hash = "NEEDS_REVIEW", None
                        self.c.business_forms.event(session, row, scope, "FORM_PREFLIGHT_BLOCKED", error=exc.code)
                raise
            key = identifier + "-v" + str(revision)
            try:
                with self.c.db.uow() as session:
                    row = self.c.business_forms.execution_guard(session, scope, identifier)
                    if (row.revision != revision or row.state != "APPROVED" or row.approval_hash != approved_hash
                        or session.get(BusinessFormExecution, identifier)):
                        raise HubError("FORM_RECONCILIATION_REQUIRED", 409)
                    claim_keys = sorted(digest([row.tenant_id, row.environment, claim]) for claim in business_claims(kind, values, source))
                    if claim_keys and session.scalar(select(BusinessFormClaim).where(BusinessFormClaim.claim_key.in_(claim_keys))):
                        raise HubError("FORM_DUPLICATE_SUBMISSION", 409)
                    for claim_key in claim_keys:
                        session.add(BusinessFormClaim(claim_key=claim_key, form_id=identifier))
                    session.add(BusinessFormExecution(form_id=identifier, execution_key=key, revision=revision,
                        state="RUNNING", receipt={"phase": "PREPARED", "preflight": preflight,
                            "reconcileAfter": iso(utcnow() + timedelta(seconds=180))}))
                    row.state = "EXECUTING"
                    self.c.business_forms.event(session, row, scope, "ERP_SUBMIT_CLICKED", executionKey=key)
            except IntegrityError:
                raise HubError("FORM_DUPLICATE_SUBMISSION", 409) from None
            try:
                receipt = await self._perform(erp, scope, identifier, kind, values, source, key)
                with self.c.db.uow() as session:
                    row = self.c.business_forms.access(session, scope, identifier, "EXECUTOR")
                    record = session.get(BusinessFormExecution, identifier)
                    record.state = "SUCCEEDED"
                    record.receipt = {**record.receipt, **receipt, "state": "SUCCEEDED", "phase": "VERIFIED",
                        "completedAt": iso(utcnow()), "idempotent": False}
                    row.state = "EXECUTED"
                    self.c.business_forms.event(session, row, scope, "ERP_RESULT_VERIFIED", receipt=record.receipt)
                    return record.receipt
            except Exception as exc:
                with self.c.db.uow() as session:
                    row = self.c.business_forms.access(session, scope, identifier)
                    record = session.get(BusinessFormExecution, identifier)
                    record.state = "UNKNOWN"
                    record.receipt = {**record.receipt, "error": getattr(exc, "code", "ERP_RESULT_UNCERTAIN")}
                    row.state = "UNKNOWN"
                    self.c.business_forms.event(session, row, scope, "ERP_RESULT_NEEDS_RECONCILIATION", error=record.receipt["error"])
                raise HubError("FORM_RECONCILIATION_REQUIRED", 409) from None

    async def _perform(self, erp, scope, identifier, kind, values, source, key):
        d = get_definition(kind)
        resource, mode = d["resource"], d["mode"]
        base = "/api/v1/" + resource
        target_id = source.get("id")
        expected = None
        if mode == "create":
            expected = create_body(kind, values, source, key)
            self._save(scope, identifier, expected=expected, targetResource=resource)
            created = unwrap(await self._write(erp, scope, identifier, "CREATE_SENT", "POST", base, expected))
            target_id = created.get("id")
            if type(target_id) is not int or target_id <= 0:
                raise HubError("ERP_IDENTITY_MISMATCH", 409)
            self._save(scope, identifier, phase="CREATED", targetId=target_id)
            current = await erp.detail(resource, target_id)
            if not equal(current, expected):
                raise HubError("ERP_FORM_CONTENT_MISMATCH", 409)
            if kind == "STOCK_COUNT":
                if not equal(canonical_snapshot(current.get("snapshot")), source["inventorySnapshot"]):
                    raise HubError("FORM_STOCK_CHANGED", 409)
                update = {"revision": current["revision"], "reason": values["reason"], "counts": values["item_list"]}
                await self._write(erp, scope, identifier, "COUNT_UPDATE_SENT", "PUT", base + f"/{target_id}", update)
                current = await erp.detail(resource, target_id)
                if not equal(current.get("counts"), values["item_list"]):
                    raise HubError("ERP_FORM_CONTENT_MISMATCH", 409)
                await self._write(erp, scope, identifier, "COUNT_SUBMIT_SENT", "POST", base + f"/{target_id}/submit",
                    {"revision": current["revision"], "reason": values["reason"]})
            if kind == "SHIPPING_PLAN":
                await self._write(erp, scope, identifier, "PLAN_SUBMIT_SENT", "POST",
                    f"/api/v1/workflows/shipping-plans/{target_id}/submit", {})
        elif mode == "update":
            expected = create_body(kind, values, source, key)
            self._save(scope, identifier, targetResource=resource, targetId=target_id, expected=expected)
            await self._write(erp, scope, identifier, "UPDATE_SENT", "PUT", base + f"/{target_id}", expected)
        else:
            self._save(scope, identifier, targetResource=resource, targetId=target_id)
            if mode == "inspect":
                await self._write(erp, scope, identifier, "INSPECT_SENT", "POST",
                    f"/api/v1/workflows/supplier-deliveries/{target_id}/inspect", {"item_list": values["item_list"]})
            elif mode == "receive":
                await self._write(erp, scope, identifier, "RECEIVE_SENT", "POST",
                    f"/api/v1/workflows/supplier-deliveries/{target_id}/receive", {"item_list": values["item_list"]} if getattr(self.c.settings, "erp_connection_id", "TEACHING_ERP") != "TEACHING_ERP" else {})
            elif mode in {"confirm", "receive-transfer"}:
                result = await self._write(erp, scope, identifier, "STOCK_ACTION_SENT", "POST",
                    "/api/v1/stock/outbound-orders/" + mode, {"ids": [target_id]})
                if result.get("fail") != 0 or result.get("success") != 1:
                    raise HubError("ERP_BATCH_ITEM_FAILED", 409)
            elif mode == "post":
                await self._write(erp, scope, identifier, "COUNT_POST_SENT", "POST", base + f"/{target_id}/post",
                    {"revision": source["row"]["revision"], "reason": values["reason"]})
            else:
                raise HubError("FORM_OPERATION_UNSUPPORTED", 409)
        return await self._verify(erp, kind, values, source, resource, target_id, expected)

    async def _verify(self, erp, kind, values, source, resource, identifier, expected):
        row = await erp.detail(resource, identifier)
        linked = None
        if expected and not equal(row, expected):
            raise HubError("ERP_FORM_CONTENT_MISMATCH", 409)
        accepted_approvals = {"待审核", "待审批", "已提交", "审核通过", "已批准", "approved", "submitted"}
        if getattr(self.c.settings, 'erp_connection_id', 'TEACHING_ERP') != 'TEACHING_ERP':
            accepted_approvals |= {'审批中', '已通过'}
        if kind == "SHIPPING_PLAN" and row.get("approval_status") not in accepted_approvals:
            raise HubError("ERP_SUBMIT_UNCONFIRMED", 409)
        if kind == "STOCK_COUNT" and (row.get("state") not in {"submitted", "approved", "posted"} or not equal(row.get("counts"), values["item_list"])):
            raise HubError("ERP_SUBMIT_UNCONFIRMED", 409)
        if kind == "STOCK_ADJUSTMENT" and row.get("state") != "posted":
            raise HubError("ERP_POST_UNCONFIRMED", 409)
        if kind == "SUPPLIER_RECEIPT" and row.get("status_text") != "已收货":
            raise HubError("ERP_RECEIPT_UNCONFIRMED", 409)
        if kind == "SUPPLIER_RECEIPT":
            linked = await erp.received_inbound(identifier)
            if (linked.get("purchase_order_sn") != source["row"].get("purchase_order_sn")
                or not equal(linked.get("item_list"), values["item_list"])):
                raise HubError("ERP_RECEIVED_INBOUND_UNCONFIRMED", 409)
        if kind == "QUALITY_INSPECTION":
            lines = {x.get("sku"): x for x in row.get("item_list", [])}
            if any(not equal(lines.get(x["sku"], {}), x) for x in values["item_list"]):
                raise HubError("ERP_INSPECTION_UNCONFIRMED", 409)
        if kind in {"OUTBOUND_CONFIRM", "TRANSFER_RECEIVE"}:
            if kind == "OUTBOUND_CONFIRM":
                evidence = await erp.posting_evidence(identifier)
                totals = {}
                for item in evidence:
                    if item.get("resource") != "outbound-orders" or item.get("record_id") != identifier:
                        raise HubError("ERP_POST_UNCONFIRMED", 409)
                    try:
                        delta = Decimal(str(item.get("delta_quantity")))
                        if not delta.is_finite():
                            raise InvalidOperation
                    except InvalidOperation:
                        raise HubError("ERP_POST_UNCONFIRMED", 409) from None
                    totals[item.get("sku")] = totals.get(item.get("sku"), Decimal(0)) - delta
                if totals != {x["sku"]: x["quantity"] for x in values["item_list"]}:
                    raise HubError("ERP_POST_UNCONFIRMED", 409)
            else:
                transfer = await erp.transfer_state(identifier)
                if not transfer or transfer.get("state") != "received":
                    raise HubError("ERP_RECEIPT_UNCONFIRMED", 409)
        await erp.authorize()
        verified_row = linked or row
        return {"targetResource": resource, "targetId": identifier,
            "erpNo": verified_row.get("order_sn") or verified_row.get("plan_no") or verified_row.get("count_no") or verified_row.get("delivery_no")
                or verified_row.get("shipment_id") or verified_row.get("warehouse_code") or verified_row.get("reference_no"),
            "erpStatus": verified_row.get("status_text") or verified_row.get("state") or "已登记",
            **({"inboundId": linked["id"], "inboundNo": linked["order_sn"], "deliveryNo": row.get("delivery_no")} if linked else {}),
            "erpApprovalStatus": row.get("approval_status"), "verifiedHash": digest(row),
            "effect": get_definition(kind)["effect"]}

    async def reconcile(self, scope, identifier):
        with self.c.db.uow() as session:
            row = self.c.business_forms.access(session, scope, identifier, "EXECUTOR")
            record = session.get(BusinessFormExecution, identifier)
            if not record:
                raise HubError("FORM_EXECUTION_NOT_FOUND", 404)
            if record.state == "SUCCEEDED":
                return {**record.receipt, "idempotent": True}
            if record.state == "RUNNING" and record.receipt.get("reconcileAfter", "") > iso(utcnow()):
                raise HubError("FORM_EXECUTION_IN_PROGRESS", 409)
            kind, values, source, saved = row.business_type, dict(row.values_json), dict(row.source_json), dict(record.receipt)
            key = record.execution_key
        d = get_definition(kind)
        async with gateway(self.c, scope, source["storeId"], d["shared"]) as erp:
            target_id = saved.get("targetId")
            if not target_id:
                field = {"inbound-orders": "order_sn", "outbound-orders": "order_sn", "shipping-plans": "plan_no",
                         "stock-counts": "count_no", "warehouses": "warehouse_code"}.get(d["resource"])
                if not field:
                    raise HubError("FORM_MANUAL_RECONCILIATION_REQUIRED", 409)
                expected = saved.get("expected") or create_body(kind, values, source, key)
                found = await erp.find(d["resource"], field, expected[field])
                if not found:
                    raise HubError("FORM_RECONCILIATION_REQUIRED", 409)
                target_id = found["id"]
            receipt = await self._verify(erp, kind, values, source, d["resource"], target_id, saved.get("expected"))
            with self.c.db.uow() as session:
                row = self.c.business_forms.access(session, scope, identifier, "EXECUTOR")
                record = session.get(BusinessFormExecution, identifier)
                record.state = "SUCCEEDED"
                record.receipt = {**saved, **receipt, "state": "SUCCEEDED", "phase": "VERIFIED", "idempotent": True,
                                  "completedAt": iso(utcnow()), "error": None}
                row.state = "EXECUTED"
                self.c.business_forms.event(session, row, scope, "ERP_READ_ONLY_RECONCILED", receipt=receipt)
                return record.receipt
