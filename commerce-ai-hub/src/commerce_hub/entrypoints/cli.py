import json
import typer
from commerce_hub.bootstrap.settings import ROOT, Settings
from commerce_hub.bootstrap.releases import contracts
from commerce_hub.infrastructure.mysql import Database
from commerce_hub.infrastructure.artifacts import ArtifactStore
from commerce_hub.modules.integrations.seed import SeedImporter
from commerce_hub.entrypoints.documents import app as documents_app

app = typer.Typer(no_args_is_help=True)
contract_app = typer.Typer()
demo_app = typer.Typer()
app.add_typer(contract_app, name="contracts")
app.add_typer(demo_app, name="demo")
app.add_typer(documents_app, name="documents")


@app.command()
def config():
    """Print non-secret capability flags only."""
    s = Settings()
    typer.echo(
        {
            "profile": s.profile,
            "providerMode": s.provider_mode,
            "sourceMode": s.source_mode,
            "model": s.model_status,
        }
    )


@contract_app.command("check")
def check_contracts(profile: str = "cx_mvp"):
    if profile != "cx_mvp":
        raise typer.BadParameter("only cx_mvp is supported")
    Settings()
    runtime = json.loads((ROOT / "assets/contracts/initial-runtime.json").read_text(encoding="utf-8"))
    contracts().validate(None, runtime, "cx-runtime")
    typer.echo("CX_CONTRACTS_PASS")


@demo_app.command("seed")
def seed(profile: str = "cx_mvp"):
    if profile != "cx_mvp":
        raise typer.BadParameter("only cx_mvp is supported")
    s = Settings()
    db = Database(s)
    data = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
    result = SeedImporter(db, ArtifactStore(s.artifact_root), s).run(data)
    typer.echo(json.dumps(result))


@demo_app.command("verify")
def verify(mode: str = "replay", cases: str = "evals/mvp_cases.json"):
    import asyncio
    from commerce_hub.bootstrap.container import Container
    from commerce_hub.entrypoints.verify import run_cases
    from commerce_hub.foundation.errors import HubError

    try:
        report = asyncio.run(run_cases(Container(), ROOT / cases, mode))
    except HubError as e:
        typer.echo("BLOCKED " + e.code)
        raise typer.Exit(2)
    output = (
        ROOT
        / "docs/delivery"
        / ("mvp-replay-report.json" if mode == "replay" else "mvp-real-boundaries-report.json")
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    typer.echo(
        json.dumps(
            {
                "gate": report["gate"],
                "passed": report["passed"],
                "total": report["total"],
                "realProviderSends": report["realProviderSends"],
            }
        )
    )
    raise typer.Exit(
        0 if report["gate"] == "LOCAL_REPLAY_PASS" else 2 if report["gate"] == "HUMAN_REVIEW_REQUIRED" else 1
    )


model_app = typer.Typer()
app.add_typer(model_app, name="model")


@model_app.command("preflight")
def model_preflight(profile: str = "cx_mvp"):
    import asyncio
    from commerce_hub.bootstrap.container import Container
    from commerce_hub.foundation.errors import HubError

    if profile != "cx_mvp":
        raise typer.BadParameter("only cx_mvp is supported")
    try:
        settings = Settings()
        if settings.provider_mode != "real-model":
            raise HubError("MODEL_NOT_CONFIGURED", 409)
        receipt = asyncio.run(Container(settings).gateway.preflight())
        typer.echo(json.dumps(receipt))
    except HubError as e:
        typer.echo("BLOCKED " + e.code)
        raise typer.Exit(2)


@app.command()
def doctor(profile: str = "cx_mvp"):
    if profile != "cx_mvp":
        raise typer.BadParameter("only cx_mvp is supported")
    from commerce_hub.bootstrap.container import Container
    from commerce_hub.entrypoints.doctor import diagnose

    result = diagnose(Container())
    typer.echo(json.dumps(result))
    raise typer.Exit(
        0
        if result["gate"] == "LOCAL_RUNTIME_READY"
        else 2
        if result["gate"] == "BLOCKED_EXTERNAL_CONDITIONS"
        else 1
    )


@app.command()
def worker(task: str = typer.Argument("analysis"), profile: str = "cx_mvp", once: bool = False):
    import asyncio
    from commerce_hub.bootstrap.container import Container
    from commerce_hub.entrypoints.workers.analysis import serve

    if profile != "cx_mvp":
        raise typer.BadParameter("only cx_mvp is supported")
    if task != "analysis":
        raise typer.BadParameter("only analysis worker is supported")
    asyncio.run(serve(Container().executor, once=once))


@demo_app.command("reset")
def reset_demo(confirm_demo_reset: bool = False):
    """Reset only this local synthetic database; stop API and Worker first."""
    from sqlalchemy import select, delete, func
    from commerce_hub.infrastructure.mysql import Actor, AgentTask, FactRecord, Base

    cfg = Settings()
    db = Database(cfg)
    url = db.engine.url
    with db.uow() as tx:
        allowed = (
            confirm_demo_reset
            and cfg.source_mode == "fixture"
            and url.host == "127.0.0.1"
            and url.port == 13308
            and url.database == "commerce_hub_agents"
            and set(tx.scalars(select(Actor.id))) <= {"DEMO_A", "DEMO_B"}
            and tx.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.state == "RUNNING"))
            == 0
            and tx.scalar(
                select(func.count()).select_from(FactRecord).where(FactRecord.source_system != "SYNTHETIC")
            )
            == 0
        )
        if not allowed:
            typer.echo("BLOCKED RESET_TARGET_OR_ACTIVE_TASK")
            raise typer.Exit(2)
        for table in reversed(Base.metadata.sorted_tables):
            tx.execute(delete(table))
    data = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
    SeedImporter(db, ArtifactStore(cfg.artifact_root), cfg).run(data)
    typer.echo("SYNTHETIC_DEMO_RESET_PASS")


erp_app = typer.Typer()
app.add_typer(erp_app, name="erp")


@erp_app.command("probe")
def erp_probe():
    import asyncio
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient

    async def run():
        async with ErpClient(Settings()) as c:
            await c.health()
            me = await c.me()
            return {
                "gate": "PENDING_RESTRICTED_ACCOUNT_AND_MAPPING",
                "httpCalls": c.calls,
                "sourceScopeKnown": "scope" in me,
                "businessWrites": 0,
            }

    try:
        typer.echo(json.dumps(asyncio.run(run())))
    except HubError as e:
        typer.echo("BLOCKED " + e.code)
        raise typer.Exit(2)


@erp_app.command("import")
def erp_import(order_sn: str, actor: str):
    import asyncio
    from sqlalchemy import select
    from commerce_hub.contracts.identity import AuthorizedScope
    from commerce_hub.infrastructure.mysql import Actor
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.adapters.teaching_erp.client import ErpClient
    from commerce_hub.modules.integrations.adapters.teaching_erp.mapping import load_profile
    from commerce_hub.modules.integrations.adapters.teaching_erp.pull import collect, publish

    cfg = Settings()
    db = Database(cfg)
    try:
        p = load_profile(cfg)
        with db.uow() as s:
            a = s.scalar(select(Actor).where(Actor.id == actor, Actor.enabled.is_(True)))
            if not a:
                raise HubError("ERP_MAPPING_DENIED", 403)
            scope = AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)

        async def run():
            async with ErpClient(cfg) as client:
                return await collect(client, p, scope.to_wire(), order_sn, cfg.erp_source_timezone)

        data = asyncio.run(run())
        typer.echo(json.dumps(publish(db, ArtifactStore(cfg.artifact_root), scope, data)))
    except HubError as e:
        typer.echo("BLOCKED " + e.code)
        raise typer.Exit(2)


knowledge_app = typer.Typer()
app.add_typer(knowledge_app, name="knowledge")


@knowledge_app.command("probe")
def knowledge_probe():
    import asyncio
    from commerce_hub.modules.integrations.adapters.data_lab.client import DataLabKnowledge
    from commerce_hub.foundation.errors import HubError

    try:
        typer.echo(json.dumps(asyncio.run(DataLabKnowledge(Settings()).probe())))
    except HubError as e:
        typer.echo("BLOCKED " + e.code)
        raise typer.Exit(2)


replenishment_app = typer.Typer()
app.add_typer(replenishment_app, name="replenishment")


@replenishment_app.command("import")
def replenishment_import(actor: str):
    import asyncio
    from commerce_hub.bootstrap.container import Container
    from commerce_hub.infrastructure.mysql import Actor
    from commerce_hub.contracts.identity import AuthorizedScope
    from commerce_hub.foundation.errors import HubError
    from commerce_hub.modules.integrations.replenishment_capture import capture

    c = Container()
    with c.db.uow() as s:
        a = s.get(Actor, actor)
        if not a or not a.enabled:
            raise HubError("ERP_CAPTURE_SCOPE_DENIED", 403)
        scope = AuthorizedScope(a.id, a.tenant_id, a.environment, tuple(a.store_ids), a.auth_epoch)
    typer.echo(json.dumps(asyncio.run(capture(c, scope))))
