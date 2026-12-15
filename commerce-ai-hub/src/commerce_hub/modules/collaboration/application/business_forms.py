"""Extract locally, complete explicitly, approve independently, then wait for ERP submit."""

from datetime import timedelta
import base64
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select
from commerce_hub.foundation.clock import digest, iso, new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role, is_workspace_admin
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.business_form_models import BusinessForm, BusinessFormEvent, BusinessFormExecution
from commerce_hub.modules.integrations.adapters.teaching_erp.forms import gateway
from .form_catalog import CATALOG, ALIASES, get_definition, normalize_values, validate_values
from .form_extraction import extract_form


class BusinessForms:
    def __init__(self, c):
        self.c = c

    def access(self, session, scope, identifier=None, role=None):
        CurrentAccess(self.c.db).check(scope.to_wire(), session)
        actor = session.get(Actor, scope.actor_id)
        if role and not has_role(actor, role):
            raise HubError("ACTION_ROLE_DENIED", 403)
        if identifier is None:
            return None
        row = session.scalar(select(BusinessForm).where(BusinessForm.id == identifier).with_for_update())
        if not row:
            raise HubError("FORM_NOT_FOUND", 404)
        if row.tenant_id != scope.tenant_id or row.environment != scope.environment or not set(row.store_ids) <= set(scope.store_ids):
            raise HubError("FORM_SCOPE_DENIED", 403)
        return row

    def event(self, session, row, scope, action, **details):
        session.add(BusinessFormEvent(id=new_id(), form_id=row.id, revision=row.revision,
            actor_id=scope.actor_id, action=action, details_json=details))

    def issues(self, kind, values, source):
        issues = validate_values(kind, values)
        if kind == "INBOUND_ORDER" and not source.get("purchase"):
            issues.append({"field": "source", "label": "关联采购单", "reason": "请选择准确的采购单或送货单并重新生成"})
        if kind == "STOCK_COUNT" and not source.get("inventoryHash"):
            issues.append({"field": "warehouse_id", "label": "盘点底账", "reason": "填写仓库后保存，以读取库存批次；实盘数须人工补齐"})
        return issues

    def view(self, session, row, history=True):
        execution = session.get(BusinessFormExecution, row.id)
        d = get_definition(row.business_type)
        source = row.source_json
        result = {"id": row.id, "businessType": row.business_type, "label": d["label"], "effect": d["effect"],
            "storeIds": row.store_ids, "state": row.state, "revision": row.revision, "values": row.values_json,
            "issues": self.issues(row.business_type, row.values_json, source), "provenance": row.provenance_json,
            "createdBy": row.creator_id, "approvedBy": row.approver_id, "createdAt": iso(row.created_at),
            "updatedAt": iso(row.updated_at), "expiresAt": iso(row.expires_at) if row.expires_at else None,
            "capturedAt": source.get("capturedAt"), "source": {k: v for k, v in source.items() if k != "documents"},
            "documents": [{"name": x["name"], "kind": x["kind"], "hash": x["hash"],
                "url": f"/api/v1/business-forms/{row.id}/documents/{i}"} for i, x in enumerate(source.get("documents", []))],
            "execution": ({"state": execution.state, "executionKey": execution.execution_key,
                           **execution.receipt} if execution else None)}
        if history:
            result["events"] = [{"action": e.action, "revision": e.revision, "actorId": e.actor_id,
                "details": e.details_json, "at": iso(e.created_at)} for e in session.scalars(
                    select(BusinessFormEvent).where(BusinessFormEvent.form_id == row.id).order_by(BusinessFormEvent.created_at))]
        return result

    def catalog(self, scope):
        with self.c.db.uow() as session:
            self.access(session, scope)
            actor = session.get(Actor, scope.actor_id)
            roles, admin = actor.roles, is_workspace_admin(actor)
        from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile
        profile = load_operations_profile()
        if profile.get("tenantId") != scope.tenant_id or profile.get("environment") != scope.environment:
            raise HubError("FORM_SCOPE_DENIED", 403)
        stores = [x for x in profile["stores"] if x["localStoreId"] in scope.store_ids]
        return {"types": [{"businessType": key, **value} for key, value in CATALOG.items()], "aliases": ALIASES,
            "stores": [{"id": x["localStoreId"], "name": x["store_name"]} for x in stores], "roles": roles,
            "admin": admin,
            "writeEnabled": self.c.settings.business_forms_erp_write_enabled,
            "trigger": "APPROVE_THEN_MANUAL_SUBMIT", "extraction": "支持PDF文字与表格、扫描PDF和图片文字识别；缺失或不清晰字段人工补齐"}

    def list(self, scope, page=1, page_size=10, state=""):
        with self.c.db.uow() as session:
            self.access(session, scope)
            query = select(BusinessForm.id, BusinessForm.store_ids).where(
                BusinessForm.tenant_id == scope.tenant_id, BusinessForm.environment == scope.environment)
            if state:
                query = query.where(BusinessForm.state == state)
            rows = session.execute(query.order_by(BusinessForm.updated_at.desc(), BusinessForm.id.desc()))
            identifiers = [row.id for row in rows if set(row.store_ids) <= set(scope.store_ids)]
            total = len(identifiers)
            page = min(page, max(1, (total + page_size - 1) // page_size))
            return {
                "items": [self.view(session, session.get(BusinessForm, identifier), False)
                          for identifier in identifiers[(page - 1) * page_size:page * page_size]],
                "pagination": {"page": page, "pageSize": page_size, "totalRows": total},
            }

    def get(self, scope, identifier):
        with self.c.db.uow() as session:
            return self.view(session, self.access(session, scope, identifier))

    def document(self, scope, identifier, index):
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier)
            documents = row.source_json.get("documents", [])
            if type(index) is not int or index < 0 or index >= len(documents):
                raise HubError("FORM_DOCUMENT_NOT_FOUND", 404)
            item = documents[index]
            content = self.c.store.read(ArtifactRef(item["path"], item["hash"]))
            return content, item["name"]

    async def _source(self, scope, store_id, kind, resource, identifier, values):
        d = get_definition(kind)
        if bool(resource) != bool(identifier) or resource and resource not in d["sources"]:
            raise HubError("FORM_SOURCE_DENIED", 400)
        if d["mode"] != "create" and not resource:
            raise HubError("FORM_SOURCE_REQUIRED", 400)
        async with gateway(self.c, scope, store_id, d["shared"]) as erp:
            source = {"storeId": store_id, "storeIds": erp.store_ids, "scopeLevel": "TENANT_SHARED" if d["shared"] else "STORE",
                "mappingHash": erp.mapping_hash, "capturedAt": iso(utcnow()), "resource": resource, "id": identifier}
            source["erpStoreName"] = erp.store["store_name"]
            row = await erp.source(resource, identifier) if resource else None
            if row:
                source.update({"row": row, "rowHash": digest(row)})
                if kind == "INBOUND_ORDER":
                    if resource == "purchase-orders":
                        source["purchase"] = row
                    else:
                        number = row.get("purchase_order_sn")
                        po = await erp.find("purchase-orders", "order_sn", number) if number else None
                        if po:
                            source["purchase"] = await erp.source("purchase-orders", po["id"])
            if kind == "STOCK_COUNT" and values.get("warehouse_id"):
                snapshot = await erp.inventory_snapshot(values["warehouse_id"])
                source.update({"inventorySnapshot": snapshot, "inventoryHash": digest(snapshot)})
            await erp.authorize()
        return source

    async def create(self, scope, body, key):
        d = get_definition(body.businessType)
        if not key or len(key) > 128:
            raise HubError("IDEMPOTENCY_KEY_REQUIRED", 400)
        request_hash = digest(body.model_dump())
        key_hash = digest(key)
        with self.c.db.uow() as session:
            self.access(session, scope, role="ANALYST")
            old = session.scalar(select(BusinessForm).where(BusinessForm.tenant_id == scope.tenant_id,
                BusinessForm.environment == scope.environment, BusinessForm.creator_id == scope.actor_id,
                BusinessForm.request_key == key_hash))
            if old:
                if old.request_hash != request_hash:
                    raise HubError("IDEMPOTENCY_CONFLICT", 409)
                self.access(session, scope, old.id)
                return self.view(session, old)
        values, provenance, extraction = await run_in_threadpool(
            extract_form, body.businessType, body.text, body.filename, body.contentBase64)
        source = await self._source(scope, body.storeId, body.businessType, body.sourceResource, body.sourceId, values)
        erp_row = source.get("row") or {}
        if body.businessType == "INBOUND_ORDER" and body.sourceResource == "purchase-orders":
            erp_row = {**erp_row, "purchase_order_sn": erp_row.get("order_sn")}
        # Planned quantities cannot serve as proof of actual receipt/count/inspection.
        scalar_keys = {f["key"] for f in d["fields"]}
        for field in scalar_keys:
            if values.get(field) is None and field not in provenance and erp_row.get(field) is not None:
                values[field] = erp_row[field]
                provenance[field] = {"source": "ERP", "locator": f"{body.sourceResource}/{body.sourceId}:{field}"}
        if d["lineFields"] and body.businessType != "STOCK_COUNT" and not values.get("item_list"):
            values["item_list"] = [{f["key"]: line.get("sku") if f["key"] == "sku" else None for f in d["lineFields"]}
                                   for line in erp_row.get("item_list", []) if line.get("sku")]
            if values["item_list"]:
                provenance["item_list"] = {"source": "ERP_SKU_ONLY", "locator": "ERP商品编码；实际数量须人工填写"}
        if body.businessType == "STOCK_COUNT" and not values.get("item_list") and source.get("inventorySnapshot"):
            values["item_list"] = [{"inventory_id": x["id"], "good": None, "defective": None}
                                   for x in source["inventorySnapshot"]["rows"]]
        values, invalid = normalize_values(body.businessType, values)
        source["extraction"] = {**extraction, "issues": extraction["issues"] + invalid}
        identifier = new_id()
        documents = []
        if body.text:
            ref = self.c.store.put_named(f"business-forms/{identifier}/source.txt", body.text.encode("utf8"))
            documents.append({"name": "原始表单文字.txt", "kind": "text", "path": ref.path, "hash": ref.content_hash})
        if body.contentBase64:
            ref = self.c.store.put_named(f"business-forms/{identifier}/attachment", base64.b64decode(body.contentBase64, validate=True))
            documents.append({"name": body.filename or "原始表单附件", "kind": "file", "path": ref.path, "hash": ref.content_hash})
        source["documents"] = documents
        with self.c.db.uow() as session:
            self.access(session, scope, role="ANALYST")
            # Serialize extraction retries on the creator's current-access row lock.
            old = session.scalar(select(BusinessForm).where(BusinessForm.tenant_id == scope.tenant_id,
                BusinessForm.environment == scope.environment, BusinessForm.creator_id == scope.actor_id,
                BusinessForm.request_key == key_hash))
            if old:
                if old.request_hash != request_hash:
                    raise HubError("IDEMPOTENCY_CONFLICT", 409)
                return self.view(session, self.access(session, scope, old.id))
            row = BusinessForm(id=identifier, tenant_id=scope.tenant_id, environment=scope.environment,
                store_ids=source["storeIds"], business_type=body.businessType, creator_id=scope.actor_id,
                creator_epoch=scope.auth_epoch, state="NEEDS_COMPLETION" if self.issues(body.businessType, values, source) else "PENDING_APPROVAL",
                revision=1, values_json=values, source_json=source, provenance_json=provenance,
                request_key=key_hash, request_hash=request_hash)
            session.add(row)
            session.flush()
            self.event(session, row, scope, "FORM_GENERATED", values=values, sourceHash=digest(source))
            return self.view(session, row)

    async def edit(self, scope, identifier, body):
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "ANALYST")
            self._editable(session, row, scope, body.revision)
            kind, source, current = row.business_type, dict(row.source_json), dict(row.values_json)
        values, invalid = normalize_values(kind, {**current, **body.values})
        # Refresh the frozen ERP source only during an explicit edit/review cycle.
        fresh = await self._source(scope, source["storeId"], kind, source.get("resource"), source.get("id"), values)
        fresh["documents"] = source.get("documents", [])
        if kind == "STOCK_COUNT" and not values.get("item_list") and fresh.get("inventorySnapshot"):
            values["item_list"] = [{"inventory_id": x["id"], "good": None, "defective": None}
                                   for x in fresh["inventorySnapshot"]["rows"]]
        fresh["extraction"] = {**source.get("extraction", {}), "issues": invalid}
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "ANALYST")
            self._editable(session, row, scope, body.revision)
            provenance = dict(row.provenance_json)
            for key in body.values:
                provenance[key] = {"source": "MANUAL", "actorId": scope.actor_id, "reason": body.reason, "at": iso(utcnow())}
            row.values_json, row.source_json, row.provenance_json = values, fresh, provenance
            row.revision += 1
            row.approver_id = row.approver_epoch = row.approval_hash = row.approved_at = row.expires_at = None
            row.state = "NEEDS_COMPLETION" if self.issues(kind, values, fresh) else "PENDING_APPROVAL"
            self.event(session, row, scope, "FORM_EDITED_APPROVAL_CLEARED", values=values, reason=body.reason, sourceHash=digest(fresh))
            session.flush()
            return self.view(session, row)

    async def reextract(self, scope, identifier, body):
        """Retry saved evidence, filling unknown values while preserving employee edits."""
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "ANALYST")
            self._editable(session, row, scope, body.revision)
            source, current = dict(row.source_json), dict(row.values_json)
            kind = row.business_type
            old_provenance = dict(row.provenance_json)
        document = next((x for x in source.get("documents", []) if x["kind"] == "file"), None)
        if not document:
            raise HubError("FORM_DOCUMENT_NOT_FOUND", 404)
        raw = self.c.store.read(ArtifactRef(document["path"], document["hash"]))
        text_documents = [x for x in source.get("documents", []) if x["kind"] == "text"]
        text = "\n".join(self.c.store.read(ArtifactRef(x["path"], x["hash"])).decode("utf8") for x in text_documents)
        values, provenance, extraction = await run_in_threadpool(
            extract_form, kind, text, document["name"], base64.b64encode(raw).decode("ascii"))
        filled = []
        for key, value in values.items():
            if key == "item_list":
                continue
            if current.get(key) is None and value is not None and old_provenance.get(key, {}).get("source") != "MANUAL":
                current[key], old_provenance[key] = value, provenance[key]
                filled.append(key)
        if values.get("item_list") and old_provenance.get("item_list", {}).get("source") != "MANUAL":
            if not current.get("item_list") or old_provenance.get("item_list", {}).get("source") == "ERP_SKU_ONLY":
                current["item_list"] = values["item_list"]
                old_provenance["item_list"] = provenance["item_list"]
                filled.append("item_list")
        fresh = await self._source(scope, source["storeId"], kind, source.get("resource"), source.get("id"), current)
        fresh.update({"documents": source.get("documents", []), "extraction": extraction})
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "ANALYST")
            self._editable(session, row, scope, body.revision)
            row.values_json, row.source_json, row.provenance_json = current, fresh, old_provenance
            row.revision += 1
            row.approver_id = row.approver_epoch = row.approval_hash = row.approved_at = row.expires_at = None
            row.state = "NEEDS_COMPLETION" if self.issues(kind, current, fresh) else "PENDING_APPROVAL"
            self.event(session, row, scope, "FORM_REEXTRACTED", filledFields=filled, method=extraction["method"],
                       sourceHash=digest(fresh))
            session.flush()
            return self.view(session, row)

    def _editable(self, session, row, scope, revision):
        if row.creator_id != scope.actor_id and not is_workspace_admin(session.get(Actor, scope.actor_id)):
            raise HubError("FORM_CREATOR_REQUIRED", 403)
        if row.revision != revision:
            raise HubError("FORM_REVISION_CONFLICT", 409)
        if row.state in {"EXECUTING", "EXECUTED", "UNKNOWN"} or session.get(BusinessFormExecution, row.id):
            raise HubError("FORM_EXECUTION_IMMUTABLE", 409)

    def approve(self, scope, identifier, body):
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "APPROVER")
            if row.creator_id == scope.actor_id and not is_workspace_admin(session.get(Actor, scope.actor_id)):
                raise HubError("APPROVER_MUST_DIFFER", 400)
            if row.revision != body.revision or row.state != "PENDING_APPROVAL":
                raise HubError("FORM_REVISION_CONFLICT", 409)
            issues = self.issues(row.business_type, row.values_json, row.source_json)
            if issues:
                raise HubError("FORM_REQUIRED_FIELDS_MISSING", 409, issues=issues)
            if row.business_type == "INBOUND_ORDER" and not row.source_json.get("purchase"):
                raise HubError("FORM_PURCHASE_LINK_REQUIRED", 409)
            if row.business_type == "STOCK_COUNT" and not row.source_json.get("inventoryHash"):
                raise HubError("FORM_COUNT_SNAPSHOT_REQUIRED", 409)
            row.approval_hash = digest([row.business_type, row.revision, row.values_json, row.source_json])
            row.approver_id, row.approver_epoch = scope.actor_id, scope.auth_epoch
            row.approved_at, row.expires_at = utcnow(), utcnow() + timedelta(hours=24)
            row.state = "APPROVED"
            self.event(session, row, scope, "FORM_APPROVED_WAITING_ERP", note=body.note, approvalHash=row.approval_hash)
            session.flush()
            return self.view(session, row)

    def reject(self, scope, identifier, body):
        with self.c.db.uow() as session:
            row = self.access(session, scope, identifier, "APPROVER")
            if row.creator_id == scope.actor_id and not is_workspace_admin(session.get(Actor, scope.actor_id)):
                raise HubError("APPROVER_MUST_DIFFER", 400)
            if row.revision != body.revision or row.state not in {"PENDING_APPROVAL", "APPROVED"}:
                raise HubError("FORM_REVISION_CONFLICT", 409)
            row.state, row.approval_hash = "REJECTED", None
            self.event(session, row, scope, "FORM_REJECTED", note=body.note)
            session.flush()
            return self.view(session, row)

    def execution_guard(self, session, scope, identifier):
        row = self.access(session, scope, identifier, "EXECUTOR")
        for actor_id, epoch, role in ((row.creator_id, row.creator_epoch, "ANALYST"), (row.approver_id, row.approver_epoch, "APPROVER")):
            actor = session.get(Actor, actor_id) if actor_id else None
            if (not actor or not actor.enabled or actor.auth_epoch != epoch or not has_role(actor, role)
                or actor.tenant_id != row.tenant_id or actor.environment != row.environment
                or not set(row.store_ids) <= set(actor.store_ids)):
                raise HubError("APPROVAL_ACCESS_REVOKED", 403)
        if (row.creator_id == row.approver_id and not is_workspace_admin(session.get(Actor, row.approver_id))
                or not row.expires_at or row.expires_at <= utcnow()):
            raise HubError("FORM_APPROVAL_EXPIRED", 409)
        if row.approval_hash != digest([row.business_type, row.revision, row.values_json, row.source_json]):
            raise HubError("FORM_APPROVAL_CONTENT_CHANGED", 409)
        if validate_values(row.business_type, row.values_json):
            raise HubError("FORM_REQUIRED_FIELDS_MISSING", 409)
        return row
