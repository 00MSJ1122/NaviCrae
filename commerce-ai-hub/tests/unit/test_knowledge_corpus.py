"""Validate real import packets and filename/source bindings, not human prose wording."""
import json
from pathlib import Path
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.entrypoints.documents import load_packet
from commerce_hub.modules.assistant.documents import sections


def test_company_catalog_is_importable_and_each_source_filename_is_real():
    directory = ROOT/'docs/company-knowledge'
    catalog = json.loads((directory/'catalog.json').read_text(encoding='utf-8'))
    assert len(catalog) == 4
    ids = set()
    for item in catalog:
        document = load_packet(directory/item['packet'])
        assert document.document_id == item['documentId']
        assert document.document_id not in ids
        ids.add(document.document_id)
        assert document.review_status == 'APPROVED' and document.source_kind == 'BUSINESS'
        assert document.approved_by
        assert document.supersedes == ['2026.11-draft1']
        assert document.source_filename == item['sourceFilename']
        assert document.markdown == (directory/item['sourceFilename']).read_text(encoding='utf-8')
        assert len(sections(document.markdown, document.section_roles)) > 1
        assert Path(document.source_filename).name == document.source_filename
