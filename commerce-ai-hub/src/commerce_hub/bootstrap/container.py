from commerce_hub.modules.integrations.adapters.data_lab.client import DataLabKnowledge
from commerce_hub.modules.integrations.source_access import SourceAccessGuard
from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.analysis import RunContext
from commerce_hub.foundation.identity import AuthService
from commerce_hub.infrastructure.mysql import Database
from commerce_hub.infrastructure.artifacts import ArtifactStore
from commerce_hub.modules.integrations.snapshots import SnapshotService
from commerce_hub.modules.intelligence.retrieval.lexical_reader import LexicalKnowledgeReader
from commerce_hub.modules.intelligence.gateway.chat_json import ReplayGateway
from commerce_hub.modules.intelligence.gateway.deepseek import DeepSeekGateway
from commerce_hub.modules.domain.scenarios.replenishment.handler import ReplenishmentHandler
from commerce_hub.modules.analysis.runtime.graphs.domain import run_domain_graph
from commerce_hub.modules.intelligence.context.assembler import ContextAssembler
from commerce_hub.modules.analysis.evidence.sink import EvidenceSink
from commerce_hub.modules.analysis.runtime.step_runner import PersistentStepRunner
from commerce_hub.modules.analysis.runtime.semantic_runner import SemanticRunner
from commerce_hub.modules.analysis.runtime.domain_semantic_adapter import DomainSemanticAdapter
from commerce_hub.modules.analysis.runtime.task_executor import TaskExecutor
from commerce_hub.modules.domain.scenarios.cx_knowledge.handler import CxKnowledgeHandler
from commerce_hub.modules.domain.ports import DomainServices
from commerce_hub.modules.analysis.application.reports import ReportService
from commerce_hub.modules.analysis.application.analyses import AnalysisService


class Container:
    def __init__(self, settings=None, db=None, store=None, gateway=None):
        self.settings = settings or Settings()
        if self.settings.provider_mode == "real-model" and gateway is None and self.settings.model_status != "NOT_CONFIGURED":
            if self.settings.billing_currency != "CNY":
                from commerce_hub.foundation.errors import HubError

                raise HubError("MODEL_PROFILE_NOT_APPROVED", 409)
            DeepSeekGateway(self.settings)._configuration()
        self.db = db or Database(self.settings)
        self.store = store or ArtifactStore(self.settings.artifact_root)
        self.auth = AuthService(self.db)
        self.external_knowledge = DataLabKnowledge(self.settings)
        self.snapshots = SnapshotService(self.db, self.store, self.settings)
        self.reader = LexicalKnowledgeReader(self.db, self.store)
        self.evidence = EvidenceSink(self.db, self.store, self.settings, self.snapshots, self.reader)
        self.steps = PersistentStepRunner(self.db, self.store, self.settings)
        self.assembler = ContextAssembler(self.settings, self.store)
        self.gateway = gateway or (
            ReplayGateway() if self.settings.provider_mode == "replay" else DeepSeekGateway(self.settings)
        )
        self.runner = SemanticRunner(self.db, self.store, self.settings, self.gateway)
        self.handler = CxKnowledgeHandler()
        self.replenishment_handler = ReplenishmentHandler()
        from commerce_hub.modules.domain.scenarios.contribution.handler import ContributionHandler
        from commerce_hub.modules.domain.scenarios.marketing.handler import MarketingHandler
        self.contribution_handler, self.marketing_handler = ContributionHandler(), MarketingHandler()
        from commerce_hub.modules.domain.scenarios.operations.handler import OperationsHandler

        self.operations_handler = OperationsHandler(self.settings.operations_stall_hours)
        self.reports = ReportService(
            self.db, self.store, self.settings, self.snapshots, self.evidence, self.assembler, self.runner
        )
        self.analyses = AnalysisService(
            self.db, self.store, self.settings, self.snapshots, self.reports, self.gateway
        )
        self.origin = SourceAccessGuard(self.db, self.store, self.settings, self.analyses)
        from commerce_hub.modules.assistant.service import AssistantService

        self.assistant = AssistantService(self)
        from commerce_hub.modules.collaboration.application.replenishment import ReplenishmentProposals
        from commerce_hub.modules.execution.application.replenishment import ReplenishmentExecutions

        self.proposals = ReplenishmentProposals(self)
        self.executions = ReplenishmentExecutions(self)
        from commerce_hub.modules.collaboration.application.business_forms import BusinessForms
        from commerce_hub.modules.execution.application.business_forms import BusinessFormExecutions

        self.business_forms = BusinessForms(self)
        self.business_form_executions = BusinessFormExecutions(self)
        from commerce_hub.modules.integrations.workspace_refresh import WorkspaceRefreshService

        self.workspace_refresh = WorkspaceRefreshService(self)
        self.executor = TaskExecutor(
            self.db,
            self.store,
            self.settings,
            domain_handler=self.run_domain,
            review_handler=self.run_review,
            source_guard=self.evidence.guard,
            result_builder=self.reports.build_view,
            review_finalizer=self.reports.finalize_review,
            stop_fallback=self.reports.stop_fallback,
        )

    async def run_domain(self, lease):
        manifest = self.snapshots.read(lease.binding["snapshotRef"], lease.binding["scope"])
        await self.origin.manifest(manifest)
        ctx = RunContext(lease.binding, manifest)
        semantic = DomainSemanticAdapter(ctx, self.assembler, self.runner, self.evidence)
        services = DomainServices(self.snapshots, self.reader, semantic, self.steps, self.evidence)
        scenario = manifest["request"]["scenario"]
        handler = (
            self.operations_handler
            if scenario in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}
            else self.replenishment_handler
            if scenario == "REPLENISHMENT"
            else self.handler
        )
        if scenario == "CONTRIBUTION":
            handler = self.contribution_handler
        elif scenario == "ADS_OPERATIONS":
            handler = self.marketing_handler
        result = await run_domain_graph(self, lease, ctx, services, handler)
        await self.origin.manifest(manifest)
        return result

    async def run_review(self, lease):
        manifest = self.snapshots.read(lease.binding["snapshotRef"], lease.binding["scope"])
        await self.origin.manifest(manifest)
        from commerce_hub.modules.analysis.runtime.graphs.review import run_review_graph

        result = await run_review_graph(self, lease)
        await self.origin.manifest(manifest)
        return result

    def replenishment_erp_options(self):
        from commerce_hub.bootstrap.replenishment_settings import Settings as ERPOptions

        return ERPOptions(
            ERP_BASE_URL=self.settings.erp_base_url,
            ERP_CONNECTION_ID=self.settings.erp_connection_id,
            ERP_APP_ID=self.settings.rp_erp_app_id.get_secret_value(),
            ERP_APP_SECRET=self.settings.rp_erp_app_secret.get_secret_value(),
            ERP_WRITE_ENABLED=self.settings.rp_erp_write_enabled,
            ERP_CA_FILE=self.settings.erp_ca_file,
            ERP_AS_OF=self.settings.rp_erp_as_of,
            ERP_SKUS=self.settings.rp_erp_skus,
        )

    def erp_action_adapter(self):
        from commerce_hub.foundation.errors import HubError
        from commerce_hub.modules.integrations.adapters.replenishment.erp_client import ErpClient
        from commerce_hub.modules.execution.adapters.actions.erp import ErpActionAdapter

        if self.settings.replenishment_source_mode != "erp-readonly":
            raise HubError("ERP_SOURCE_REQUIRED", 409)
        return ErpActionAdapter(ErpClient(self.replenishment_erp_options()))
