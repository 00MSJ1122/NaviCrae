import json
from typer.testing import CliRunner
from commerce_hub.entrypoints.cli import app
from tests.integration.test_knowledge_indexer import setup, LocalEmbedding, LocalVectors


def test_index_and_status_cli_publish_actual_generation(seeded, monkeypatch):
    setup(seeded)
    from commerce_hub.modules.intelligence.retrieval.company import embedding, milvus
    monkeypatch.setattr(embedding, 'OllamaEmbedding', lambda _: LocalEmbedding())
    monkeypatch.setattr(milvus, 'MilvusVectors', lambda _: LocalVectors())
    monkeypatch.setenv('ARTIFACT_ROOT', str(seeded.store.root))
    runner = CliRunner()
    indexed = runner.invoke(app, ['documents', 'index', '--actor', seeded.scope.actor_id])
    assert indexed.exit_code == 0, indexed.output
    result = json.loads(indexed.output)
    assert result['state'] == 'ACTIVE' and result['chunkCount'] == 2
    status = runner.invoke(app, ['documents', 'status', '--actor', seeded.scope.actor_id])
    assert status.exit_code == 0, status.output
    assert json.loads(status.output)['generation'] == result['generation']
