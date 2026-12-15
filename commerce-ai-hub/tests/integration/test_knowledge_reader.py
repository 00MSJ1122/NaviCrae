import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import KnowledgeDocument
from commerce_hub.modules.intelligence.retrieval.lexical_reader import LexicalKnowledgeReader
from commerce_hub.modules.domain.scenarios.cx_knowledge.policy import select_applicable_policy


def test_selected_version_source_recheck_and_no_extra_category(seeded):
    x = seeded
    req = x.cases[0]["request"]
    ref = x.snapshots.freeze(req, x.scope, x.settings.release_id)
    manifest = x.snapshots.read(ref, x.scope.to_wire())
    reader = LexicalKnowledgeReader(x.db, x.store)
    selected = select_applicable_policy(
        reader.list_policy_metadata(manifest), {}, req, manifest["policyRelease"]
    )
    hits = reader.retrieve(manifest, selected)
    assert {h["documentId"] for h in hits} == {"SYN-FAQ"}
    with x.db.uow() as s:
        s.get(KnowledgeDocument, selected[0]["id"]).revoked = True
    with pytest.raises(HubError) as e:
        reader.retrieve(manifest, selected)
    assert e.value.status == 403


def test_metadata_cannot_change_under_frozen_hash(seeded):
    x = seeded
    req = x.cases[0]["request"]
    manifest = x.snapshots.read(x.snapshots.freeze(req, x.scope, x.settings.release_id), x.scope.to_wire())
    reader = LexicalKnowledgeReader(x.db, x.store)
    selected = select_applicable_policy(
        reader.list_policy_metadata(manifest), {}, req, manifest["policyRelease"]
    )
    with x.db.uow() as s:
        row = s.get(KnowledgeDocument, selected[0]["id"])
        row.metadata_json = {**row.metadata_json, "approvedBy": "TAMPERED"}
    with pytest.raises(HubError, match="SOURCE_CHANGED"):
        reader.retrieve(manifest, selected)
