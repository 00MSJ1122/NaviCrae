"""Publication and evidence-grounded company document answers."""
import re
from sqlalchemy import select
from commerce_hub.contracts.assistant import AssistantResponse
from commerce_hub.foundation.clock import digest, new_id, parse_time
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import CurrentAccess, has_role
from commerce_hub.infrastructure.mysql import Actor, AuditEvent
from commerce_hub.infrastructure.document_models import DocumentVersion, DocumentSection
from commerce_hub.modules.intelligence.retrieval.company.chunks import ensure_chunks


def sections(markdown, section_roles):
    lines = markdown.splitlines(keepends=True)
    headings, fence = [], None
    for i, line in enumerate(lines):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line.rstrip('\r\n'))
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = (marker[1][0], len(marker[1]))
            continue
        # Deliberately bounded Markdown subset: ATX headings only, no setext reinterpretation.
        if re.match(r'^ {0,3}(?:={3,}|-{3,})\s*$', line) and i and lines[i - 1].strip():
            raise HubError('DOCUMENT_SETEXT_HEADING_UNSUPPORTED', 400)
        match = re.match(r'^ {0,3}(#{1,6})[ \t]+(.+?)\s*$', line)
        if match:
            title = re.sub(r'[ \t]+#+[ \t]*$', '', match[2]).strip()
            headings.append((i, (len(match[1]), title)))
    found = {heading[1] for _, heading in headings}
    if set(section_roles) - found or len(found) != len(headings):
        raise HubError('DOCUMENT_SECTION_ACL_AMBIGUOUS', 400)
    bounds = [(0, None)] if not headings or headings[0][0] else []
    bounds += headings
    result, ancestors = [], []
    for index, (start, heading) in enumerate(bounds):
        stop = bounds[index + 1][0] if index + 1 < len(bounds) else len(lines)
        title = heading[1] if heading else '正文'
        level = heading[0] if heading else 0
        while ancestors and ancestors[-1][0] >= level:
            ancestors.pop()
        inherited = [r for _, roles in ancestors for r in roles]
        own = section_roles.get(title, [])
        ancestors.append((level, own))
        text = ''.join(lines[start:stop])
        # Heading-only blocks contain no policy statement and are not candidates.
        if not ''.join(lines[start + int(heading is not None):stop]).strip():
            continue
        if len(text) > 20000 or len(title) > 200 or len(result) >= 500:
            raise HubError('DOCUMENT_SECTION_SIZE_LIMIT', 400)
        result.append((title, f'lines:{start + 1}-{stop}', list(dict.fromkeys([*inherited, *own])), text))
    if not result:
        raise HubError('DOCUMENT_CONTENT_REQUIRED', 400)
    return result


class DocumentPublisher:
    def __init__(self, db, store):
        self.db, self.store = db, store

    def publish(self, scope, document):
        if document.review_status == 'APPROVED' and not document.approved_by.strip():
            raise HubError('DOCUMENT_APPROVAL_REQUIRED', 400)
        parts = sections(document.markdown, document.section_roles)
        packet_hash = digest(document.model_dump(by_alias=True))
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            actor = s.get(Actor, scope.actor_id)
            if not has_role(actor, "DOCUMENT_PUBLISHER"):
                raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
            if document.supersedes:
                known = set(s.scalars(select(DocumentVersion.version).where(
                    DocumentVersion.tenant_id == scope.tenant_id,
                    DocumentVersion.environment == scope.environment,
                    DocumentVersion.document_id == document.document_id,
                    DocumentVersion.version.in_(document.supersedes))))
                if set(document.supersedes) - known:
                    raise HubError('DOCUMENT_SUPERSESSION_UNKNOWN', 400)
            if document.review_status == 'DRAFT' and document.supersedes:
                approved = s.scalar(select(DocumentVersion.id).where(
                    DocumentVersion.tenant_id == scope.tenant_id,
                    DocumentVersion.environment == scope.environment,
                    DocumentVersion.document_id == document.document_id,
                    DocumentVersion.version.in_(document.supersedes),
                    DocumentVersion.review_status == 'APPROVED',
                ).limit(1))
                if approved:
                    raise HubError('DRAFT_SUPERSESSION_DENIED', 400)
            old = s.scalar(select(DocumentVersion).where(DocumentVersion.tenant_id == scope.tenant_id,
                DocumentVersion.environment == scope.environment, DocumentVersion.document_id == document.document_id,
                DocumentVersion.version == document.version).with_for_update())
            if old:
                legacy_packet = document.model_dump(by_alias=True)
                legacy_packet.pop('reviewStatus')
                legacy_packet.pop('sourceFilename')
                same_legacy = (old.review_status == 'APPROVED' and old.source_filename is None
                               and document.review_status == 'APPROVED' and old.packet_hash == digest(legacy_packet))
                if (old.packet_hash != packet_hash and not same_legacy) or old.revoked:
                    raise HubError('DOCUMENT_VERSION_IMMUTABLE', 409)
                return {'id': old.id, 'documentId': old.document_id, 'version': old.version, 'contentHash': old.content_hash}
            artifact = self.store.put_immutable(document.markdown.encode())
            row = DocumentVersion(id=new_id(), tenant_id=scope.tenant_id, environment=scope.environment,
                document_id=document.document_id, document_type=document.document_type, title=document.title,
                version=document.version, owner=document.owner, publisher_id=scope.actor_id,
                approved_by=document.approved_by, source_kind=document.source_kind,
                review_status=document.review_status, source_filename=document.source_filename,
                effective_from=parse_time(document.effective_from), effective_until=parse_time(document.effective_until),
                verified_until=parse_time(document.verified_until), supersedes=document.supersedes,
                required_roles=document.required_roles, content_hash=artifact.content_hash,
                content_ref=artifact.path, packet_hash=packet_hash)
            s.add(row)
            s.flush()
            for ordinal, (title, locator, roles, text) in enumerate(parts):
                ref = self.store.put_immutable(text.encode())
                section = DocumentSection(id=new_id(), version_id=row.id, ordinal=ordinal, title=title,
                    locator=locator, required_roles=roles, content_ref=ref.path, content_hash=ref.content_hash)
                s.add(section)
                s.flush()
                ensure_chunks(s, self.store, section)
            return {'id': row.id, 'documentId': row.document_id, 'version': row.version, 'contentHash': row.content_hash}


    def revoke(self, scope, version_id, reason):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise HubError('DOCUMENT_REVOCATION_REASON_REQUIRED', 400)
        with self.db.uow() as s:
            CurrentAccess(self.db).check(scope.to_wire(), s)
            if not has_role(s.get(Actor, scope.actor_id), "DOCUMENT_PUBLISHER"):
                raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
            row = s.get(DocumentVersion, version_id, with_for_update=True)
            if not row or row.tenant_id != scope.tenant_id or row.environment != scope.environment:
                raise HubError('DOCUMENT_EVIDENCE_DENIED', 403)
            if not row.revoked:
                row.revoked = True
                s.add(AuditEvent(id=new_id(), actor_id=scope.actor_id, event_type='INTERNAL_DOCUMENT_REVOKED',
                    reason_code='PUBLISHER_WITHDRAWAL', details_json={'documentVersionId': row.id,
                    'tenantId': row.tenant_id, 'environment': row.environment, 'reason': reason.strip()}))
            return {'id': row.id, 'documentId': row.document_id, 'version': row.version, 'revoked': True}


class DocumentTool:
    def __init__(self, reader, hybrid_reader=None, answerer=None):
        self.reader, self.hybrid_reader, self.answerer = reader, hybrid_reader, answerer

    async def query(self, scope, slots, question, record=None):
        types = ['HANDBOOK', 'PROCESS', 'POLICY', 'COMPLIANCE', 'FAQ']
        search_question = question
        travel_allowance = bool(re.fullmatch(r'\s*(?:公司|出差|差旅)?餐补(?:标准|额度|金额)(?:是|为)?(?:多少|多少钱|是什么)[？?]?\s*', question))
        if travel_allowance:
            search_question += ' 公司差旅申请与费用报销 餐补 国际差旅'
        if self.hybrid_reader:
            result = await self.hybrid_reader.search(scope, search_question, types)
            hits, diagnostics = result.hits, result.diagnostics
            if travel_allowance:
                diagnostics['queryExpansion'] = 'COMPANY_TRAVEL_ALLOWANCE'
        else:
            hits = self.reader.search(scope, question, types)
            diagnostics = {'mode':'LEXICAL', 'keywordHitCount':len(hits), 'vectorHitCount':0,
                           'embeddingCalls':0, 'generation':None, 'fusion':None}
        response = AssistantResponse(request_id='', route='DOCUMENT_QA', slots=slots, status='NO_EVIDENCE',
            usage={'currency': 'CNY', 'knownCost': '0', 'uncertainCost': '0', 'realProviderSends': 0})
        response.facts = {'retrieval':diagnostics}
        mode = diagnostics['mode']
        if not hits:
            response.answer = '当前没有与问题相关且可引用的公司资料；请核对问题或联系资料责任人补充。'
            response.limitations = ['未使用教学课程或外部参考库代替公司制度。', f'检索方式：{mode}。']
            if diagnostics.get('degradedReason'):
                response.limitations.append('向量检索降级：' + diagnostics['degradedReason'])
            return response
        response.evidence = hits
        if self.answerer is None or record is None:
            response.status = 'FAILED'
            response.answer = '已找到相关公司资料，但回答服务暂不可用。请稍后重试，或查看下方资料依据。'
            return response
        answer, usage, grounding, failure = await self.answerer.generate(scope, record, question, hits)
        response.usage = usage
        response.facts['answerGeneration'] = {'status': 'FAILED' if failure else 'GENERATED',
            'providerMode': self.answerer.settings.provider_mode, 'grounding': grounding, 'failure': failure}
        if failure:
            response.status = 'FAILED'
            response.answer = '已找到相关公司资料，但本次未能完成可靠的自然语言回答。请稍后重试，或查看下方资料依据。'
            return response
        response.status, response.verification = 'ANSWERED', 'MODEL_GROUNDED'
        response.answer = answer
        response.limitations = []
        if any(h['reviewStatus'] == 'DRAFT' for h in hits):
            response.limitations.append('建议稿尚未正式生效，待公司确认；不视为已批准制度。')
        if any(h['versionConflict'] for h in hits):
            response.limitations.append('存在并行有效且未声明替代关系的版本；请文档责任人确认。')
        if any(h['sourceKind'] == 'SYNTHETIC' for h in hits):
            response.limitations.append('当前引用的是测试资料。')
        return response
