"""Breaks caught: false approval, fabricated filename, and draft hiding approved policy."""
import asyncio
import json

import pytest
from pydantic import ValidationError
from commerce_hub.contracts.assistant import AssistantSlots
from commerce_hub.entrypoints.documents import load_packet
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.document_models import DocumentVersion
from commerce_hub.bootstrap.container import Container
from tests.integration.test_assistant_documents import components, packet


def draft(**changes):
    return packet(sectionRoles={}, reviewStatus='DRAFT', sourceKind='BUSINESS', approvedBy='',
                  sourceFilename='公司制度与员工手册.md', **changes)


def test_draft_has_no_fake_approval(seeded):
    publisher, reader = components(seeded)
    ref = publisher.publish(seeded.scope, draft())
    with seeded.db.uow() as s:
        version = s.get(DocumentVersion, ref['id'])
        assert version.approved_by == ''
        assert version.review_status == 'DRAFT'
        assert version.source_filename == '公司制度与员工手册.md'
    c = Container(seeded.settings, seeded.db, seeded.store)
    record = c.assistant.repository.begin(seeded.scope, 'publication-test', 'answer-policy', {'question': '年假'})
    response = asyncio.run(c.assistant.documents.query(seeded.scope, AssistantSlots(), '年假', record))
    assert response.status == 'ANSWERED'
    assert any('建议稿' in item and '尚未正式生效' in item for item in response.limitations)
    assert '生效 20' not in response.answer
    assert response.evidence[0]['reviewStatus'] == 'DRAFT'
    assert response.evidence[0]['sourceFilename'] == '公司制度与员工手册.md'
    assert '公司制度与员工手册.md' not in response.answer
    assert response.verification == 'MODEL_GROUNDED'


def test_approved_requires_approval(seeded):
    publisher, _ = components(seeded)
    with pytest.raises(HubError, match='DOCUMENT_APPROVAL_REQUIRED'):
        publisher.publish(seeded.scope, packet(approvedBy=''))


def write_packet(tmp_path, *, source_filename=None, embedded=False):
    value = packet(sectionRoles={}).model_dump(by_alias=True)
    if not embedded:
        value.pop('markdown')
        value['markdownFile'] = '公司制度.md'
        (tmp_path / '公司制度.md').write_text('## 年假\n待公司确认。', encoding='utf-8')
    if source_filename is not None:
        value['sourceFilename'] = source_filename
    path = tmp_path / 'publication.json'
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    return path


def test_import_captures_actual_chinese_basename(tmp_path):
    doc = load_packet(write_packet(tmp_path))
    assert doc.source_filename == '公司制度.md'


def test_import_rejects_conflicting_filename(tmp_path):
    with pytest.raises(ValueError, match='filename'):
        load_packet(write_packet(tmp_path, source_filename='其他制度.md'))


def test_embedded_new_packet_requires_filename(tmp_path):
    with pytest.raises(ValueError, match='sourceFilename'):
        load_packet(write_packet(tmp_path, embedded=True))
    assert load_packet(write_packet(tmp_path, embedded=True, source_filename='内嵌制度.md')).source_filename == '内嵌制度.md'


@pytest.mark.parametrize('filename', ['../policy.md', 'C:\\private\\policy.md', '/private/policy.md', 'bad\nname.md', '.', ''])
def test_filename_cannot_contain_path(filename):
    with pytest.raises(ValidationError):
        packet(sourceFilename=filename)


def test_legacy_filename_is_explicitly_unknown(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    c = Container(seeded.settings, seeded.db, seeded.store)
    record = c.assistant.repository.begin(seeded.scope, 'publication-test', 'answer-policy', {'question': '年假'})
    response = asyncio.run(c.assistant.documents.query(seeded.scope, AssistantSlots(), '年假', record))
    assert response.status == 'ANSWERED'
    assert response.evidence[0]['sourceFilename'] is None
    assert '未记录文件名' not in response.answer
    assert 'handbook.md' not in response.answer


def test_draft_does_not_supersede_approved(seeded):
    publisher, reader = components(seeded)
    publisher.publish(seeded.scope, packet())
    with pytest.raises(HubError, match='DRAFT_SUPERSESSION_DENIED'):
        publisher.publish(seeded.scope, draft(version='draft2', supersedes=['1']))
    assert {h['version'] for h in reader.search(seeded.scope, '年假', ['HANDBOOK'])} == {'1'}


def test_draft_promotes_only_by_new_approved_version(seeded):
    publisher, reader = components(seeded)
    first = draft()
    publisher.publish(seeded.scope, first)
    approved = first.model_copy(update={'version': '2', 'review_status': 'APPROVED',
                                       'approved_by': 'COMPANY-APPROVAL-1', 'supersedes': ['1']})
    publisher.publish(seeded.scope, approved)
    hits = reader.search(seeded.scope, '年假', ['HANDBOOK'])
    assert {h['version'] for h in hits} == {'2'}
    assert hits[0]['reviewStatus'] == 'APPROVED'
    assert hits[0]['sourceFilename'] == '公司制度与员工手册.md'
