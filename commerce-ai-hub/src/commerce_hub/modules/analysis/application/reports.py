from commerce_hub.contracts.scenarios import assessment_key, OPERATIONS
import copy
import json
from sqlalchemy import select
from commerce_hub.bootstrap.releases import validate_contract
from commerce_hub.contracts.analysis import RunContext
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.artifacts import ArtifactRef
from commerce_hub.infrastructure.mysql import AgentTask, EvidenceItem, AnalysisSnapshot, AuditEvent
from commerce_hub.modules.domain.scenarios.cx_knowledge.validation import validate_explanation


class ReportService:
    def __init__(self, db, store, settings, snapshots, evidence, assembler, runner):
        self.db, self.store, self.settings = db, store, settings
        self.snapshots, self.evidence, self.assembler, self.runner = snapshots, evidence, assembler, runner

    def load_domain(self, s, analysis_id):
        task = s.scalar(
            select(AgentTask).where(AgentTask.analysis_id == analysis_id, AgentTask.task_type == "DOMAIN")
        )
        if not task or task.state != "SUCCEEDED" or not task.output_ref:
            raise HubError("DOMAIN_RESULT_NOT_READY", 409)
        result = json.loads(self.store.read(ArtifactRef(task.output_ref, task.output_hash)))
        validate_contract("DomainResult", result)
        return task, result

    def build_candidate(self, domain, domain_id, domain_hash):
        explanation = domain["explanation"]
        if not explanation or domain["dataStatus"] != "READY" or domain["semanticStatus"] != "VALIDATED":
            raise HubError("DOMAIN_NOT_PUBLISHABLE", 409)
        draft = {
            k: copy.deepcopy(explanation[k])
            for k in ("summary", "findings", "hypotheses", "limitations", "recommendationNotes")
        }
        draft["kind"] = "REPORT_DRAFT"
        digest_input = {
            "draft": draft,
            "sourceDomainResultIds": [domain_id],
            "planVersion": 1,
            "reportRevision": 0,
            "domainHash": domain_hash,
        }
        candidate = {
            "kind": "REPORT_CANDIDATE",
            "candidateId": domain_id,
            "planVersion": 1,
            "reportRevision": 0,
            "candidateDigest": digest(digest_input),
            "sourceDomainResultIds": [domain_id],
            "draft": draft,
        }
        validate_contract("ReportCandidate", candidate)
        return candidate

    async def prepare_review(self, lease):
        b = lease.binding
        manifest = self.snapshots.read(b["snapshotRef"], b["scope"])
        with self.db.uow() as s:
            task, domain = self.load_domain(s, b["analysisId"])
            self.evidence.guard_for_analysis(s, b["analysisId"], manifest, domain)
            candidate = self.build_candidate(domain, task.id, task.output_hash)
        self.store.put_named(
            "reports/" + b["analysisId"] + "/candidate-v1.json", canonical(candidate).encode()
        )
        evidence = self.evidence.contexts(b["analysisId"], domain["evidenceIds"], manifest)
        ctx = RunContext(b, manifest, {m["metricRef"]: m for m in domain["metrics"]}, domain["requiredGaps"])
        _, request = self.assembler.assemble(
            ctx,
            manifest["request"],
            domain.get(assessment_key(manifest["request"]["scenario"])),
            domain["metrics"],
            evidence,
            candidate,
            domain,
        )
        return {"candidate": candidate, "modelRequest": request, "domainHash": task.output_hash}

    async def generate_review(self, lease, prepared):
        b = lease.binding
        candidate = prepared["candidate"]
        binding = {"binding": b, "operationKey": "cx-review", "round": 0, "ordinal": 1, "taskType": "REVIEW"}
        envelope = await self.runner.generate(prepared["modelRequest"], binding)
        outcome = {
            "kind": "REVIEW_OUTCOME",
            "candidateId": candidate["candidateId"],
            "candidateDigest": candidate["candidateDigest"],
            "planVersion": 1,
            "reportRevision": 0,
            "review": envelope["output"],
        }
        validate_contract("ReviewOutcome", outcome)
        return {"candidate": candidate, "reviewOutcome": outcome, "domainHash": prepared["domainHash"]}

    async def run_review(self, lease):
        return await self.generate_review(lease, await self.prepare_review(lease))

    def usage(self, rt, mode):
        attempts = [p for c in rt["callLedger"].values() for p in c["attempts"]]
        replay = mode == "replay"
        return {
            "currency": rt["budget"].get("currency", "USD"),
            "realProviderSends": 0 if replay else sum(p["sentAt"] is not None for p in attempts),
            "simulation": replay,
            "knownCost": "0.00" if replay else rt["budget"]["knownSpent"],
            "uncertainCost": "0.00" if replay else rt["budget"]["uncertainHold"],
            "reservedCost": "0.00" if replay else rt["budget"]["reservedWorstCost"],
            "logicalCalls": rt["budget"]["logicalUsed"],
            "simulatedPhysical": rt["budget"]["physicalUsed"] if replay else 0,
        }

    def trace(self, s, analysis_id, mode):
        tasks = list(
            s.scalars(
                select(AgentTask).where(AgentTask.analysis_id == analysis_id).order_by(AgentTask.node_key)
            )
        )
        labels = {
            "observe_snapshot": "读取冻结库存",
            "route_intent": "判断补货意图",
            "calculate_metrics": "计算补货指标",
            "assess_quality": "校验质量门禁",
            "form_candidate": "形成补货建议",
            "cloud_explanation": "云端模型解释",
            "observe_order": "读取订单事实",
            "match_policy": "匹配适用政策",
            "register_evidence": "登记来源证据",
            "assess_return_rules": "判断退货与合规规则",
            "freeze_review_candidate": "冻结待审报告",
            "independent_cloud_review": "独立云端审校",
        }
        events = list(
            s.scalars(
                select(AuditEvent).where(
                    AuditEvent.analysis_id == analysis_id, AuditEvent.event_type == "GRAPH_NODE_COMPLETED"
                )
            )
        )
        return [
            {
                "nodes": [
                    {"code": e.reason_code, "label": labels.get(e.reason_code, e.reason_code)}
                    for e in sorted(events, key=lambda e: e.details_json["ordinal"])
                    if e.details_json["taskId"] == t.id
                ],
                "role": t.agent_id,
                "state": t.state,
                "attempt": t.attempt,
                "simulation": mode == "replay",
            }
            for t in tasks
        ]

    def build_view(
        self, s, a, manifest, domain=None, state=None, reason=None, candidate=None, review_pass=False
    ):
        state = state or a.state
        reason = reason or a.stop_reason
        failed = state == "FAILED"
        assessment = (
            (domain.get(assessment_key(manifest["request"]["scenario"]))) if domain and not failed else None
        )
        gaps = domain["requiredGaps"] if domain and not failed else []
        eids = domain["evidenceIds"] if domain and not failed else []
        refs = []
        for eid in eids:
            item = s.get(EvidenceItem, eid)
            if item and item.analysis_id == a.id:
                src = item.source_ref
                refs.append(
                    {
                        "evidenceId": eid,
                        "title": src["sourceId"],
                        "version": src["sourceVersion"],
                        "locator": src["locator"],
                    }
                )
        summary = None
        if assessment and manifest["request"]["scenario"] == "REPLENISHMENT":
            summary = "补货规则结论：" + str(assessment["view"]) + "；" + "；".join(assessment["limitations"])
        elif assessment and manifest["request"]["scenario"] in OPERATIONS:
            summary = (
                "业务规则核查："
                + "；".join(x["code"] + ":" + x["status"] for x in assessment["stages"])
                + "。仅内部分析和协调建议，不执行业务写入。"
            )
        elif assessment and manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            summary = ("利润贡献并非公司净利润。" if manifest["request"]["scenario"] == "CONTRIBUTION"
                       else "广告归因销售并非增量收益，当前结果不授权调整预算或出价。")
            summary += "数据质量：" + assessment["quality"] + "；确认状态：" + assessment["confirmation"]
        elif assessment:
            parts = [
                "处理方式：" + assessment["answerDisposition"],
                "依据：" + "、".join(assessment["policyIds"]),
            ]
            for metric in domain["metrics"]:
                parts.append("签收日历天数：" + str(metric["value"]) + "天")
            if gaps:
                parts.append("待补资料：" + "；".join(g["description"] for g in gaps))
            parts.append("仅内部参考，不构成批准、退款、认证或发送。")
            summary = "；".join(parts)
        verified = state == "SUCCEEDED" and a.provider_mode == "real-model" and review_pass
        performance = manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}
        from commerce_hub.contracts.performance import execution_mode
        mode = execution_mode(manifest["request"]) if performance else "DIAGNOSTIC"
        return {
            "executionMode": mode,
            "reviewApplicability": "NOT_APPLICABLE" if mode == "DETERMINISTIC" else "REQUIRED",
            "scenario": manifest["request"]["scenario"],
            "analysisId": a.id,
            "state": state,
            "stopReason": reason,
            "providerMode": a.provider_mode,
            "sourceMode": manifest["sourceMode"],
            "aiVerified": verified,
            "snapshotId": a.snapshot_id,
            "businessAsOf": manifest["request"]["asOf"],
            "assessment": assessment,
            "answer": candidate["draft"] if verified and candidate else None,
            "rulesOnlySummary": None if verified else summary,
            "demoReplaySummary": ("模拟表达示例：" + candidate["draft"]["summary"])
            if a.provider_mode == "replay" and candidate and review_pass
            else None,
            "requiredGaps": gaps,
            "metrics": domain["metrics"] if domain and not failed else [],
            "evidenceRefs": refs,
            "traceSummary": self.trace(s, a.id, a.provider_mode),
            "usageSummary": self.usage(a.runtime_json, a.provider_mode),
        }

    def finalize_review(self, s, lease, work, a, manifest):
        domain_task, domain = self.load_domain(s, a.id)
        expected = self.build_candidate(domain, domain_task.id, domain_task.output_hash)
        outcome = work["reviewOutcome"]
        validate_contract("ReviewOutcome", outcome)
        if (
            work["candidate"] != expected
            or work["domainHash"] != domain_task.output_hash
            or any(
                outcome[k] != expected[k]
                for k in ("candidateId", "candidateDigest", "planVersion", "reportRevision")
            )
        ):
            raise HubError("CANDIDATE_DIGEST_MISMATCH", 409)
        self.evidence.guard_for_analysis(s, a.id, manifest, domain)
        evidence = self.evidence.contexts(a.id, domain["evidenceIds"], manifest, s)
        validator = validate_explanation
        if manifest["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.modules.domain.scenarios.performance_validation import validate_explanation as validator
        validator(domain["explanation"], domain["metrics"], evidence)
        passed = outcome["review"]["decision"] == "PASS" and not outcome["review"]["issues"]
        real = a.provider_mode == "real-model"
        state = "SUCCEEDED" if passed and real else "DEGRADED"
        reason = None if state == "SUCCEEDED" else "DEMO_REPLAY" if passed and not real else "RULES_ONLY"
        view = self.build_view(s, a, manifest, domain, state, reason, expected, passed)
        return view, outcome, expected["candidateDigest"]

    def stop_fallback(self, s, a, reason):
        snap = s.get(AnalysisSnapshot, a.snapshot_id)
        if snap.manifest_json["request"]["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"} and reason not in {
            "MODEL_NOT_CONFIGURED", "MODEL_PREFLIGHT_REQUIRED", "COST_BUDGET_EXCEEDED",
            "LOGICAL_BUDGET_EXCEEDED", "PHYSICAL_BUDGET_EXCEEDED", "MODEL_NETWORK_UNCERTAIN",
            "MODEL_CONTEXT_LIMIT", "NECESSARY_CONTEXT_LIMIT", "SCHEMA_REPAIR_EXHAUSTED",
            "MODEL_HTTP_ERROR", "MODEL_RESPONSE_INVALID", "DEADLINE_EXCEEDED", "TASK_ATTEMPTS_EXHAUSTED"
        }:
            return None
        if reason in {
            "ACCESS_REVOKED",
            "SOURCE_CHANGED",
            "SOURCE_REVOKED",
            "FACT_ACCESS_DENIED",
            "SNAPSHOT_HASH_MISMATCH",
            "RESPONSE_INTEGRITY_FAILURE",
        }:
            return None
        try:
            task, domain = self.load_domain(s, a.id)
            if domain["dataStatus"] != "READY":
                return None
            snap = s.get(AnalysisSnapshot, a.snapshot_id)
            manifest = self.snapshots.read(
                {"snapshotId": snap.id, "manifestHash": snap.manifest_hash}, snap.manifest_json["scope"], s
            )
            self.evidence.guard_for_analysis(s, a.id, manifest, domain)
            return self.build_view(s, a, manifest, domain, "DEGRADED", "RULES_ONLY")
        except HubError:
            return None
