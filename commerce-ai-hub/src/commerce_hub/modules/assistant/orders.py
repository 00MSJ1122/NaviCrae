from commerce_hub.modules.integrations.erp_connection import erp_system, dataset_kind, approved_profile
"""Exact read-only order status with bounded, freshly authorized snapshot fallback."""
import json
from sqlalchemy import select
from commerce_hub.contracts.assistant import AssistantResponse, AssistantSlots
from commerce_hub.foundation.clock import canonical, digest, new_id, parse_time, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import FactRecord
from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import load_profile
from commerce_hub.modules.assistant.order_source import selected_profile, authorize, collect_status

CACHE_MAX_SECONDS = 900
STATUS_FIELDS = {'payment_status': 'paymentStatus', 'fulfillment_status': 'fulfillmentStatus', 'refund_status': 'refundStatus', 'updated_at': 'sourceUpdatedAt'}


class OrderStatusTool:
    def __init__(self, c, profile_loader=None, client_factory=None):
        self.c = c
        self.profile_loader = profile_loader
        self.client_factory = client_factory or (lambda: ErpClient(c.settings))

    def _profile(self, scope, store_id):
        if self.profile_loader:
            return self.profile_loader()
        if self.c.settings.erp_source_profile_id:
            return load_profile(self.c.settings)
        if self.c.settings.operations_source_mode == 'erp-readonly':
            from commerce_hub.modules.integrations.adapters.teaching_erp.operations import load_operations_profile

            return selected_profile(load_operations_profile(), scope.to_wire(), store_id)
        raise HubError('ERP_MAPPING_NOT_CONFIGURED', 409)

    def _local(self, scope, store_id, profile):
        CurrentAccess(self.c.db).check(scope.to_wire())
        scope.require_store(store_id)
        if (profile.get('localActorId') != scope.actor_id or profile.get('localTenantId') != scope.tenant_id
                or profile.get('environment') != scope.environment or profile.get('localStoreId') != store_id
                or profile.get('published') is not True):
            raise HubError('ERP_MAPPING_DENIED', 403)

    async def _authorize(self, client, scope, profile):
        await authorize(client, profile, scope.to_wire())

    async def query(self, scope, order_number, store_id):
        CurrentAccess(self.c.db).check(scope.to_wire())
        scope.require_store(store_id)
        if not order_number or len(order_number) > 128:
            return AssistantResponse(request_id='', status='NO_EVIDENCE', route='ORDER_STATUS', answer='请提供明确订单号。')
        if self.c.settings.source_mode != 'erp-readonly' and self.c.settings.operations_source_mode != 'erp-readonly':
            return AssistantResponse(request_id='', status='CAPABILITY_NOT_CONNECTED', route='ORDER_STATUS', answer='订单实时查询尚未配置 ERP 来源；本地合成数据不替代实时订单状态。')
        profile = self._profile(scope, store_id)
        self._local(scope, store_id, profile)
        stale = False
        async with self.client_factory() as client:
            # Authorization must succeed in this request before any cache is considered.
            await self._authorize(client, scope, profile)
            try:
                data = await collect_status(client, profile, scope.to_wire(), order_number, self.c.settings.erp_source_timezone)
                if data['storeId'] != store_id:
                    raise HubError('ERP_MAPPING_DENIED', 403)
                ref = self._publish(scope, data)
                row, data = self._cached(scope, store_id, order_number, profile, version=ref['sourceVersion'])
            except HubError as exc:
                if exc.code != 'ERP_TRANSPORT_UNAVAILABLE':
                    raise
                cached = self._cached(scope, store_id, order_number, profile, optional=True)
                if cached is None:
                    raise exc
                row, data = cached
                stale = True
        current_profile = self._profile(scope, store_id)
        self._local(scope, store_id, current_profile)
        if digest(profile) != digest(current_profile):
            raise HubError('ERP_MAPPING_CHANGED', 403)
        return self._response(row, data, stale)

    def _publish(self, scope, data):
        artifact = self.c.store.put_immutable(canonical(data).encode())
        version = 'observed-sha256:' + artifact.content_hash
        with self.c.db.uow() as s:
            CurrentAccess(self.c.db).check(scope.to_wire(), s)
            old = s.scalar(select(FactRecord).where(FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment, FactRecord.source_system == erp_system(self.c.settings, 'ORDER_STATUS'),
                FactRecord.source_id == data['sourceId'], FactRecord.source_version == version))
            if old and (old.revoked or old.store_id != data['storeId']):
                raise HubError('SOURCE_REVOKED', 403)
            if not old:
                s.add(FactRecord(id=new_id(), tenant_id=scope.tenant_id, environment=scope.environment,
                    store_id=data['storeId'], source_system=erp_system(self.c.settings, 'ORDER_STATUS'), source_id=data['sourceId'],
                    source_version=version, kind='ORDER_STATUS', payload_ref=artifact.path,
                    content_hash=artifact.content_hash, observed_at=parse_time(data['captureCompletedAt'])))
        return {'sourceVersion': version, 'contentHash': artifact.content_hash}

    def _cached(self, scope, store_id, order_number, profile, version=None, optional=False):
        with self.c.db.uow() as s:
            CurrentAccess(self.c.db).check(scope.to_wire(), s)
            query = select(FactRecord).where(FactRecord.tenant_id == scope.tenant_id,
                FactRecord.environment == scope.environment, FactRecord.store_id == store_id,
                FactRecord.source_system == erp_system(self.c.settings, 'ORDER_STATUS'), FactRecord.kind == 'ORDER_STATUS')
            if version:
                query = query.where(FactRecord.source_version == version)
            rows = list(s.scalars(query.order_by(FactRecord.observed_at.desc(), FactRecord.ingested_at.desc())))
            for row in rows:
                value = json.loads(self.c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
                if value.get('orderId') != order_number:
                    continue
                if row.revoked:
                    raise HubError('SOURCE_REVOKED', 403)
                if value.get('erpProfile', {}).get('profileHash') != digest(profile):
                    raise HubError('ERP_MAPPING_CHANGED', 403)
                if value.get('storeId') != store_id or value.get('order', {}).get('order_sn') != order_number:
                    raise HubError('ERP_EXACT_MATCH_FAILED', 409)
                age = (utcnow() - row.observed_at).total_seconds()
                if not version and not 0 <= age <= CACHE_MAX_SECONDS:
                    break
                return row, value
        if optional:
            return None
        raise HubError('ORDER_EVIDENCE_NOT_FOUND', 404)

    def _response(self, row, data, stale):
        order = data['order']
        facts = {target: order.get(source) for source, target in STATUS_FIELDS.items()}
        facts.update(orderNumber=data['orderId'], storeId=data['storeId'], trackingEvents=None,
                     stale=stale, cacheAgeSeconds=max(0, int((utcnow() - row.observed_at).total_seconds())))
        evidence = {'id': row.id, 'title': '订单状态只读采集', 'sourceLabel': 'ERP 业务数据', 'sourceSystem': row.source_system,
                    'version': row.source_version, 'contentHash': row.content_hash,
                    'capturedAt': data['captureCompletedAt'], 'sourceUpdatedAt': facts['sourceUpdatedAt'],
                    'locator': 'sales-orders/' + str(order.get('id', '')), 'storeId': data['storeId'],
                    'url': '/assistant/orders/evidence/' + row.id}
        answer = f"订单 {data['orderId']}：支付状态 {facts['paymentStatus'] or '未知'}；履约状态 {facts['fulfillmentStatus'] or '未知'}；退款状态 {facts['refundStatus'] or '未知'}。"
        return AssistantResponse(request_id='', status='ANSWERED', route='ORDER_STATUS',
            slots=AssistantSlots(order_number=data['orderId'], store_id=data['storeId']), answer=answer,
            facts=facts, evidence=[evidence], as_of=facts['sourceUpdatedAt'], captured_at=data['captureCompletedAt'],
            verification='DETERMINISTIC', usage={'currency': 'CNY', 'knownCost': '0', 'uncertainCost': '0', 'realProviderSends': 0},
            limitations=['物流轨迹未由当前白名单来源提供，保持未知。', '来源：ERP 业务数据。'] + (['临时连接失败；展示 15 分钟内的已核权快照，stale=true。'] if stale else []))

    async def evidence(self, scope, evidence_id):
        CurrentAccess(self.c.db).check(scope.to_wire())
        with self.c.db.uow() as s:
            row = s.get(FactRecord, evidence_id)
            if not row or row.tenant_id != scope.tenant_id or row.environment != scope.environment or row.store_id not in scope.store_ids:
                raise HubError('ORDER_EVIDENCE_DENIED', 403)
            if row.revoked or row.source_system != erp_system(self.c.settings, 'ORDER_STATUS') or row.kind != 'ORDER_STATUS':
                raise HubError('SOURCE_REVOKED', 403)
            data = json.loads(self.c.store.read(ArtifactRef(row.payload_ref, row.content_hash)))
            profile = self._profile(scope, row.store_id)
            self._local(scope, row.store_id, profile)
            if data.get('erpProfile', {}).get('profileHash') != digest(profile):
                raise HubError('ERP_MAPPING_CHANGED', 403)
            ref = {'id': row.id, 'version': row.source_version, 'contentHash': row.content_hash}
        async with self.client_factory() as client:
            await self._authorize(client, scope, profile)
        CurrentAccess(self.c.db).check(scope.to_wire())
        with self.c.db.uow() as s:
            if s.get(FactRecord, evidence_id).revoked:
                raise HubError('SOURCE_REVOKED', 403)
        return {**ref, 'order': {key: data['order'].get(key) for key in ('order_sn', *STATUS_FIELDS)},
                'storeId': data['storeId'], 'capturedAt': data['captureCompletedAt']}
