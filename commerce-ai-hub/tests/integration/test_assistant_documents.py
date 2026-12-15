import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select
from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.clock import utcnow, iso
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor


def packet(**changes):
    from commerce_hub.contracts.documents import PublishedDocument
    value = {'documentId': 'EMP-HANDBOOK', 'documentType': 'HANDBOOK', 'title': '员工手册测试', 'version': '1',
        'owner': 'HR', 'approvedBy': 'test-publisher', 'sourceKind': 'SYNTHETIC',
        'effectiveFrom': iso(utcnow() - timedelta(days=1)), 'effectiveUntil': iso(utcnow() + timedelta(days=365)),
        'verifiedUntil': iso(utcnow() + timedelta(days=30)), 'requiredRoles': [], 'sectionRoles': {'薪酬': ['HR']},
        'markdown': '# 员工手册\n## 年假\n员工年假按已批准规则办理。\n## 薪酬\n薪酬内部审核流程 SECRET-SALARY。'}
    value.update(changes)
    return PublishedDocument.model_validate(value)


def components(seeded):
    from commerce_hub.modules.assistant.documents import DocumentPublisher
    from commerce_hub.modules.intelligence.retrieval.document_reader import DocumentReader
    with seeded.db.uow() as s:
        actor = s.get(Actor, seeded.scope.actor_id)
        actor.roles = list(dict.fromkeys([*actor.roles, 'DOCUMENT_PUBLISHER']))
    publisher = DocumentPublisher(seeded.db, seeded.store)
    reader = DocumentReader(seeded.db, seeded.store)
    return publisher, reader


def test_default_document_visible_to_employees(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    hits = reader.search(seeded.scope, '年假', ['HANDBOOK'])
    assert len(hits) == 1
    assert hits[0]['text'] == '## 年假\n员工年假按已批准规则办理。\n'
    assert hits[0]['sourceKind'] == 'SYNTHETIC'


def test_sensitive_section_requires_role(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    assert reader.search(seeded.scope, '薪酬', ['HANDBOOK']) == []
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR']
    assert reader.search(seeded.scope, '薪酬', ['HANDBOOK'])[0]['text'].endswith('SECRET-SALARY。')


def test_filters_before_ranking_no_title_leak(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet(title='SECRET-TITLE', requiredRoles=['HR']))
    hits = reader.search(seeded.scope, '年假', ['HANDBOOK'])
    assert hits == [] and 'SECRET-TITLE' not in str(hits)
    # ANALYST/EXECUTOR/APPROVER must not implicitly become HR.
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST', 'APPROVER']
    assert reader.search(seeded.scope, '年假', ['HANDBOOK']) == []


def test_role_revoked_blocks_evidence_reread(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR']
    hit = reader.search(seeded.scope, '薪酬', ['HANDBOOK'])[0]
    assert reader.evidence(seeded.scope, hit['id'])['text'] == hit['text']
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST']
    with pytest.raises(HubError) as caught:
        reader.evidence(seeded.scope, hit['id'])
    assert caught.value.status == 403


def test_document_and_section_roles_both_required(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet(requiredRoles=['MANAGER']))
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR']
    assert reader.search(seeded.scope, '薪酬', ['HANDBOOK']) == []
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR', 'MANAGER']
    assert reader.search(seeded.scope, '薪酬', ['HANDBOOK'])


def test_effective_version_and_conflicts(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    publisher.publish(seeded.scope, packet(version='2', sectionRoles={}, markdown='## 年假\n第二版年假说明。'))
    hits = reader.search(seeded.scope, '年假', ['HANDBOOK'])
    assert {h['version'] for h in hits} == {'1', '2'}
    assert all(h['versionConflict'] for h in hits)
    publisher.publish(seeded.scope, packet(version='3', supersedes=['1', '2'], sectionRoles={}, markdown='## 年假\n新版年假说明。'))
    hits = reader.search(seeded.scope, '年假', ['HANDBOOK'])
    assert len(hits) == 1 and hits[0]['version'] == '3' and not hits[0]['versionConflict']
    publisher.publish(seeded.scope, packet(documentId='EXPIRED', effectiveFrom=iso(utcnow()-timedelta(days=30)), effectiveUntil=iso(utcnow()-timedelta(days=1))))
    assert not any(h['documentId'] == 'EXPIRED' for h in reader.search(seeded.scope, '年假', ['HANDBOOK']))


def test_generated_answer_keeps_versioned_sources_separate(seeded):
    from commerce_hub.contracts.assistant import AssistantSlots
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    c = Container(seeded.settings, seeded.db, seeded.store)
    tool = c.assistant.documents
    record = c.assistant.repository.begin(seeded.scope, 'document-test-session', 'generate-doc', {'question': '员工手册年假'})
    response = asyncio.run(tool.query(seeded.scope, AssistantSlots(), '员工手册年假', record))
    assert response.status == 'ANSWERED'
    assert response.verification == 'MODEL_GROUNDED'
    assert '员工年假按已批准规则办理' in response.answer
    assert response.evidence[0]['text'] not in response.answer
    assert '##' not in response.answer
    assert response.facts['answerGeneration']['status'] == 'GENERATED'
    assert response.evidence[0]['version'] == '1'
    assert response.usage['realProviderSends'] == 0
    assert '薪酬' not in response.answer


def test_curriculum_not_company_policy(seeded):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        packet(sourceKind='TEACHING_CURRICULUM')
    publisher, _ = components(seeded)
    doc = packet(sourceKind='BUSINESS', approvedBy='')
    with pytest.raises(HubError, match='DOCUMENT_APPROVAL_REQUIRED'):
        publisher.publish(seeded.scope, doc)


def test_missing_company_document_gap(seeded):
    c = Container(seeded.settings, seeded.db, seeded.store)
    from tests.integration.test_api_reports import client_for
    response = client_for(c).post('/assistant/ask', json={'question': '员工手册年假几天'}, headers={'Idempotency-Key': 'docs-empty'})
    assert response.status_code == 200
    assert response.json()['status'] == 'NO_EVIDENCE'
    assert '公司' in response.json()['answer']
    assert response.json()['evidence'] == []


def test_republish_same_hash_idempotent(seeded):
    publisher, reader = components(seeded)
    doc = packet()
    assert publisher.publish(seeded.scope, doc) == publisher.publish(seeded.scope, doc)
    with pytest.raises(HubError, match='DOCUMENT_VERSION_IMMUTABLE'):
        publisher.publish(seeded.scope, doc.model_copy(update={'markdown': '## 年假\n已修改内容', 'section_roles': {}}))


def test_duplicate_assistant_result_rechecks_current_roles(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['HR']
    from tests.integration.test_api_reports import client_for
    c = Container(seeded.settings, seeded.db, seeded.store)
    client = client_for(c)
    body = {'question': '员工手册薪酬审核流程'}
    headers = {'Idempotency-Key': 'private-doc'}
    first = client.post('/assistant/ask', json=body, headers=headers)
    assert 'SECRET-SALARY' in first.json()['answer']
    with seeded.db.uow() as s:
        s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST']
    denied = client.post('/assistant/ask', json=body, headers=headers)
    assert denied.status_code == 403
    assert 'SECRET-SALARY' not in denied.text


@pytest.mark.parametrize('fence', ['```', '~~~'])
def test_fenced_heading_does_not_escape_section_acl(seeded, fence):
    from commerce_hub.modules.assistant.documents import sections
    text = f'# Compensation\nRestricted introduction.\n{fence}markdown\n# Example heading\n{fence}\nSECRET-SALARY after the example.\n'
    parts = sections(text, {'Compensation': ['HR']})
    assert parts
    assert all('HR' in roles for _, _, roles, body in parts if 'SECRET-SALARY' in body)
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet(markdown=text, sectionRoles={'Compensation': ['HR']}))
    assert reader.search(seeded.scope, 'SECRET-SALARY', ['HANDBOOK']) == []


def test_expired_successor_does_not_resurrect_obsolete_policy(seeded):
    from commerce_hub.infrastructure.document_models import DocumentVersion
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    replacement = publisher.publish(seeded.scope, packet(version='2', supersedes=['1']))
    assert {h['version'] for h in reader.search(seeded.scope, '年假', ['HANDBOOK'])} == {'2'}
    with seeded.db.uow() as s:
        s.get(DocumentVersion, replacement['id']).verified_until = utcnow() - timedelta(seconds=1)
    assert reader.search(seeded.scope, '年假', ['HANDBOOK']) == []


def test_publish_requires_explicit_role(seeded):
    from commerce_hub.modules.assistant.documents import DocumentPublisher
    with pytest.raises(HubError, match='DOCUMENT_PUBLISH_ROLE_REQUIRED'):
        DocumentPublisher(seeded.db, seeded.store).publish(seeded.scope, packet())


def test_supported_revoke_is_scoped_role_checked_and_audited(seeded):
    from commerce_hub.infrastructure.mysql import AuditEvent
    from commerce_hub.infrastructure.document_models import DocumentVersion
    publisher, reader = components(seeded)
    ref = publisher.publish(seeded.scope, packet())
    hit = reader.search(seeded.scope, '年假', ['HANDBOOK'])[0]
    publisher.revoke(seeded.scope, ref['id'], '制度更新撤回')
    assert reader.search(seeded.scope, '年假', ['HANDBOOK']) == []
    with pytest.raises(HubError):
        reader.evidence(seeded.scope, hit['id'])
    publisher.revoke(seeded.scope, ref['id'], '重复撤回')
    with seeded.db.uow() as s:
        audits = list(s.scalars(select(AuditEvent).where(AuditEvent.event_type == 'INTERNAL_DOCUMENT_REVOKED')))
        assert len(audits) == 1
        assert audits[0].details_json['documentVersionId'] == ref['id']
        assert audits[0].details_json['reason'] == '制度更新撤回'
        assert s.get(DocumentVersion, ref['id']).revoked
        s.get(Actor, seeded.scope.actor_id).roles = ['ANALYST']
    with pytest.raises(HubError, match='DOCUMENT_PUBLISH_ROLE_REQUIRED'):
        publisher.revoke(seeded.scope, ref['id'], '撤回')


def test_cli_import_and_revoke_persist_private_evidence(seeded, tmp_path, monkeypatch):
    import json
    from typer.testing import CliRunner
    from commerce_hub.entrypoints.cli import app
    from commerce_hub.infrastructure.mysql import AuditEvent
    _, reader = components(seeded)
    markdown = tmp_path / 'handbook.md'
    markdown.write_text('## 年假\n按已审批规则办理。', encoding='utf-8')
    value = packet(sectionRoles={}, markdown='## 年假\n按已审批规则办理。').model_dump(by_alias=True)
    value.pop('markdown')
    value['markdownFile'] = 'handbook.md'
    path = tmp_path / 'packet.json'
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    runner = CliRunner()
    monkeypatch.setenv('ARTIFACT_ROOT', str(seeded.store.root))
    imported = runner.invoke(app, ['documents', 'import', str(path), '--actor', seeded.scope.actor_id])
    assert imported.exit_code == 0, imported.output
    ref = json.loads(imported.output)
    assert reader.search(seeded.scope, '年假', ['HANDBOOK'])
    revoked = runner.invoke(app, ['documents', 'revoke', ref['id'], '--actor', seeded.scope.actor_id, '--reason', 'CLI 撤回'])
    assert revoked.exit_code == 0, revoked.output
    assert reader.search(seeded.scope, '年假', ['HANDBOOK']) == []
    with seeded.db.uow() as s:
        assert s.scalar(select(AuditEvent).where(AuditEvent.event_type == 'INTERNAL_DOCUMENT_REVOKED'))


def test_document_revocation_blocks_old_quote(seeded):
    from commerce_hub.infrastructure.document_models import DocumentVersion
    publisher, reader = components(seeded)
    ref = publisher.publish(seeded.scope, packet())
    hit = reader.search(seeded.scope, '年假', ['HANDBOOK'])[0]
    with seeded.db.uow() as s:
        s.scalar(select(DocumentVersion).where(DocumentVersion.id == ref['id'])).revoked = True
    assert reader.search(seeded.scope, '年假', ['HANDBOOK']) == []
    with pytest.raises(HubError):
        reader.evidence(seeded.scope, hit['id'])


def test_admin_can_publish_read_all_workspace_roles_and_revoke_without_publisher_role(seeded):
    from dataclasses import replace
    from commerce_hub.modules.assistant.documents import DocumentPublisher
    from commerce_hub.modules.intelligence.retrieval.document_reader import DocumentReader

    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ["ADMIN"]
    publisher = DocumentPublisher(seeded.db, seeded.store)
    reader = DocumentReader(seeded.db, seeded.store)
    document = publisher.publish(seeded.scope, packet(requiredRoles=["MANAGER"]))
    hit = reader.search(seeded.scope, "薪酬", ["HANDBOOK"])[0]
    assert "SECRET-SALARY" in hit["text"]
    other_tenant = replace(seeded.scope, tenant_id="OTHER_WORKSPACE")
    with pytest.raises(HubError, match="ACCESS_REVOKED"):
        reader.evidence(other_tenant, hit["id"])
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ["ANALYST"]
    with pytest.raises(HubError, match="DOCUMENT_EVIDENCE_DENIED"):
        reader.evidence(seeded.scope, hit["id"])
    with seeded.db.uow() as session:
        session.get(Actor, seeded.scope.actor_id).roles = ["ADMIN"]
    publisher.revoke(seeded.scope, document["id"], "管理员撤回过期版本")
    assert reader.search(seeded.scope, "薪酬", ["HANDBOOK"]) == []
