"""Published chunks must retain section ownership, hashes and source mappings."""
from sqlalchemy import select
from commerce_hub.infrastructure.artifacts import ArtifactRef
from tests.integration.test_assistant_documents import components, packet


def test_published_chunks_remain_separate_for_restricted_section(seeded):
    from commerce_hub.infrastructure.knowledge_models import KnowledgeChunk
    from commerce_hub.infrastructure.document_models import DocumentSection
    publisher, _ = components(seeded)
    doc = packet(sourceFilename='公司制度.md')
    ref = publisher.publish(seeded.scope, doc)
    with seeded.db.uow() as s:
        sections = list(s.scalars(select(DocumentSection).where(DocumentSection.version_id == ref['id'])))
        chunks = list(s.scalars(select(KnowledgeChunk).where(KnowledgeChunk.section_id.in_([x.id for x in sections]))))
    assert len(chunks) >= len(sections)
    by_id = {x.id: x for x in sections}
    for chunk in chunks:
        text = seeded.store.read(ArtifactRef(chunk.content_ref, chunk.content_hash)).decode()
        section = by_id[chunk.section_id]
        original = seeded.store.read(ArtifactRef(section.content_ref, section.content_hash)).decode()
        assert text == original[chunk.start_offset:chunk.end_offset]
        assert len(text) <= 900
        if 'SECRET-SALARY' in text:
            assert section.required_roles == ['HR']
    assert publisher.publish(seeded.scope, doc) == ref
    with seeded.db.uow() as s:
        assert len(list(s.scalars(select(KnowledgeChunk)))) == len(chunks)
