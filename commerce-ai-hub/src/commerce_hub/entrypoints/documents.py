"""Explicit local CLI publication; no web-based privilege or policy editing."""
import json
from pathlib import Path
import typer
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.documents import PublishedDocument
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import has_role
from commerce_hub.infrastructure.mysql import Actor, Database
from commerce_hub.infrastructure.artifacts import ArtifactStore
from commerce_hub.modules.assistant.documents import DocumentPublisher

app = typer.Typer(help='Publish versioned company Markdown packets and build the local knowledge index.')


def _knowledge_command(actor, retry_generation=None, *, status=False):
    import asyncio
    from commerce_hub.modules.intelligence.retrieval.company.embedding import OllamaEmbedding
    from commerce_hub.modules.intelligence.retrieval.company.milvus import MilvusVectors
    from commerce_hub.modules.intelligence.retrieval.company.indexer import KnowledgeIndexer
    settings = Settings()
    db = Database(settings)
    try:
        with db.uow() as tx:
            row = tx.get(Actor, actor)
            if not row or not row.enabled or not has_role(row, "DOCUMENT_PUBLISHER"):
                raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
            scope = AuthorizedScope(row.id, row.tenant_id, row.environment, tuple(row.store_ids), row.auth_epoch)
        indexer = KnowledgeIndexer(db, ArtifactStore(settings.artifact_root), settings,
                                   OllamaEmbedding(settings), MilvusVectors(settings))
        result = indexer.status(scope) if status else asyncio.run(indexer.build(scope, retry_generation_id=retry_generation))
        typer.echo(json.dumps(result, ensure_ascii=False))
    except (HubError, ValueError, OSError) as exc:
        typer.echo(exc.code if isinstance(exc, HubError) else 'KNOWLEDGE_INDEX_INVALID')
        raise typer.Exit(2) from None
    finally:
        db.engine.dispose()


@app.command('index')
def index_documents(actor: str = typer.Option(...), retry_generation: str | None = typer.Option(None)):
    """Explicitly build and verify a local Milvus generation, then atomically activate."""
    _knowledge_command(actor, retry_generation)


@app.command('status')
def index_status(actor: str = typer.Option(...)):
    """Read active index metadata without rebuilding or changing collections."""
    _knowledge_command(actor, status=True)


def load_packet(path: Path):
    if path.suffix.lower() != '.json' or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('Use an approved JSON packet (max 2 MiB); PDF requires verified text extraction first.')
    value = json.loads(path.read_text(encoding='utf-8'))
    if 'markdownFile' in value:
        relative = Path(value.pop('markdownFile'))
        target = (path.parent / relative).resolve()
        if relative.is_absolute() or not target.is_relative_to(path.parent.resolve()) or target.suffix.lower() != '.md':
            raise ValueError('markdownFile must reference a sibling Markdown file')
        if target.stat().st_size > 2 * 1024 * 1024:
            raise ValueError('Markdown exceeds 2 MiB')
        if 'markdown' in value:
            raise ValueError('Specify markdown or markdownFile, not both')
        declared = value.get('sourceFilename')
        if declared is not None and declared != target.name:
            raise ValueError('source filename must match the actual Markdown filename')
        value['sourceFilename'] = target.name
        value['markdown'] = target.read_text(encoding='utf-8')
    elif not value.get('sourceFilename'):
        raise ValueError('sourceFilename is required for embedded Markdown')
    return PublishedDocument.model_validate(value)


@app.command('import')
def import_document(path: Path = typer.Argument(..., exists=True, dir_okay=False), actor: str = typer.Option(...)):
    settings = Settings()
    db = Database(settings)
    try:
        document = load_packet(path)
        with db.uow() as s:
            row = s.get(Actor, actor)
            if not row or not row.enabled:
                raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
            scope = AuthorizedScope(row.id, row.tenant_id, row.environment, tuple(row.store_ids), row.auth_epoch)
        ref = DocumentPublisher(db, ArtifactStore(settings.artifact_root)).publish(scope, document)
        typer.echo(json.dumps(ref, ensure_ascii=False))
    except (HubError, ValueError, OSError) as exc:
        typer.echo(exc.code if isinstance(exc, HubError) else 'DOCUMENT_PACKET_INVALID')
        raise typer.Exit(2) from None
    finally:
        db.engine.dispose()


@app.command('revoke')
def revoke_document(version_id: str, actor: str = typer.Option(...), reason: str = typer.Option(...)):
    settings = Settings()
    db = Database(settings)
    try:
        with db.uow() as s:
            row = s.get(Actor, actor)
            if not row or not row.enabled:
                raise HubError('DOCUMENT_PUBLISH_ROLE_REQUIRED', 403)
            scope = AuthorizedScope(row.id, row.tenant_id, row.environment, tuple(row.store_ids), row.auth_epoch)
        ref = DocumentPublisher(db, ArtifactStore(settings.artifact_root)).revoke(scope, version_id, reason)
        typer.echo(json.dumps(ref, ensure_ascii=False))
    except (HubError, ValueError, OSError) as exc:
        typer.echo(exc.code if isinstance(exc, HubError) else 'DOCUMENT_PACKET_INVALID')
        raise typer.Exit(2) from None
    finally:
        db.engine.dispose()
