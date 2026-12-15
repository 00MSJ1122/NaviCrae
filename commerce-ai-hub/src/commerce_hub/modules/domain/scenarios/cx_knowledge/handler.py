from dataclasses import asdict
from commerce_hub.contracts.validation import validate_contract
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.analysis import TaskLease
from commerce_hub.modules.domain.scenarios.cx_knowledge.routing import route_and_validate
from commerce_hub.modules.domain.scenarios.cx_knowledge.policy import select_applicable_policy
from commerce_hub.modules.domain.rules.cx_return import evaluate_return


class CxKnowledgeHandler:
    stages = ("observe_order", "match_policy", "register_evidence", "assess_return_rules")

    def result(
        self,
        ctx,
        work,
        status="READY",
        metrics=None,
        evidence=None,
        explanation=None,
        semantic="NOT_RUN",
        gap=None,
    ):
        request, assessment, b = work["request"], work["assessment"], ctx.binding
        gaps = []
        if gap:
            code, kind = gap
            assessment["answerDisposition"] = "REVIEW_REQUIRED" if status == "INVALID" else "NEEDS_INPUT"
            gaps = [
                {
                    "requirementId": "cx." + code.lower(),
                    "kind": kind,
                    "description": code,
                    "required": True,
                    "recoverableInSnapshot": False,
                }
            ]
        value = {
            "kind": "DOMAIN_RESULT",
            "scenario": "CX_KNOWLEDGE",
            "inputHash": digest(request),
            "snapshotRef": b["snapshotRef"],
            "dataStatus": status,
            "metrics": metrics or [],
            "explanation": explanation,
            "semanticStatus": semantic,
            "requiredGaps": gaps,
            "evidenceIds": evidence or [],
            "cxAssessment": assessment,
        }
        validate_contract("DomainResult", value)
        return {**work, "result": value}

    async def observe_order(self, ctx, data, services, work):
        request = route_and_validate(data)
        p, manifest, b = request["parameters"], ctx.manifest, ctx.binding
        assessment = {
            "intent": p["intent"],
            "answerDisposition": "ANSWERED" if p["intent"] == "KNOWLEDGE_QA" else "CONDITIONAL",
            "returnRuleResult": None,
            "policyIds": [],
            "ruleVersion": None,
            "requiredHumanRoles": [],
            "notices": [
                ("合成演示资料" if manifest["sourceMode"] == "fixture" else "教学ERP只读观察资料")
                + "，仅内部参考，不构成批准、退款、认证或对客发送。"
            ],
            "evaluatedAt": request["asOf"],
        }

        work = {"request": request, "assessment": assessment}

        def result(*a, **kw):
            return self.result(ctx, work, *a, **kw)

        fact = {}
        if p["purpose"] == "ORDER_ASSESSMENT":
            if not manifest["facts"]:
                return result("MISSING", gap=("ORDER_SOURCE_MISSING", "SOURCE_MISSING"))
            fact = services.snapshot_reader.read_fact(manifest["facts"][0], manifest["scope"])
            if not fact.get("deliveredAt") or fact.get("requiredFieldsMissing"):
                assessment["returnRuleResult"] = "UNKNOWN"
                missing_evidence = []
                if manifest["sourceMode"] == "erp-readonly":
                    ref = manifest["facts"][0]
                    source = {
                        "kind": "FACT",
                        "sourceSystem": ref["sourceSystem"],
                        "sourceId": ref["sourceId"],
                        "sourceVersion": ref["sourceVersion"],
                        "contentHash": ref["contentHash"],
                        "locator": "order",
                    }
                    missing_evidence.append(
                        services.evidence_sink.register(
                            TaskLease(b, "A09", "DOMAIN"), source, canonical(fact).encode()
                        )
                    )
                return result(
                    "MISSING", evidence=missing_evidence, gap=("REQUIRED_ORDER_FACT_MISSING", "FACT_DETAIL")
                )
        return {**work, "fact": fact}

    async def match_policy(self, ctx, data, services, work):
        request = work["request"]
        manifest = ctx.manifest
        assessment = work["assessment"]
        fact = work.get("fact", {})

        def result(*a, **kw):
            return self.result(ctx, work, *a, **kw)

        try:
            metadata = services.knowledge_reader.list_policy_metadata(manifest)
            selected = select_applicable_policy(metadata, fact, request, manifest["policyRelease"])
            snippets = services.knowledge_reader.retrieve(manifest, selected)
        except HubError as e:
            if e.code not in {
                "POLICY_CONFLICT",
                "APPLICABLE_POLICY_MISSING",
                "POLICY_DATE_BASIS_UNKNOWN",
                "METADATA_LIMIT",
                "EVIDENCE_GAP",
            }:
                raise
            status = "INVALID" if e.code == "POLICY_CONFLICT" else "MISSING"
            return result(status, gap=(e.code, "POLICY"))
        assessment["policyIds"] = [r["documentId"] for r in selected]
        return {**work, "selected": selected, "snippets": snippets}

    async def register_evidence(self, ctx, data, services, work):
        p = work["request"]["parameters"]
        manifest, b = ctx.manifest, ctx.binding
        fact = work.get("fact", {})
        snippets = work["snippets"]
        lease = TaskLease(b, "A09", "DOMAIN")
        evidence_ids = []
        for chunk in snippets:
            source = {
                "kind": "KNOWLEDGE",
                "sourceSystem": "LOCAL_APPROVED",
                "sourceId": chunk["documentId"],
                "sourceVersion": chunk["version"],
                "contentHash": chunk["contentHash"],
                "locator": chunk["locator"],
            }
            evidence_ids.append(services.evidence_sink.register(lease, source, chunk["text"].encode()))
        if p["purpose"] == "ORDER_ASSESSMENT":
            ref = manifest["facts"][0]
            source = {
                "kind": "FACT",
                "sourceSystem": ref["sourceSystem"],
                "sourceId": ref["sourceId"],
                "sourceVersion": ref["sourceVersion"],
                "contentHash": ref["contentHash"],
                "locator": "order",
            }
            fact_eid = services.evidence_sink.register(lease, source, canonical(fact).encode())
            evidence_ids.append(fact_eid)
        return {**work, "evidence": evidence_ids}

    async def assess_return_rules(self, ctx, data, services, work):
        request = work["request"]
        p = request["parameters"]
        manifest, b = ctx.manifest, ctx.binding
        assessment = work["assessment"]
        fact = work.get("fact", {})

        def result(*a, **kw):
            return self.result(ctx, work, *a, **kw)

        evidence_ids, selected, metrics = work["evidence"], work["selected"], []
        if p["purpose"] == "ORDER_ASSESSMENT":
            rule = manifest["policyRelease"]["returnRule"]
            evaluated = services.steps.run(
                b,
                "cx-return-rule",
                {"facts": fact, "policies": selected, "rule": rule, "asOf": request["asOf"]},
                lambda: asdict(evaluate_return(fact, selected, rule, request["asOf"])),
            )
            assessment["returnRuleResult"] = evaluated["rule_result"]
            assessment["answerDisposition"] = evaluated["disposition"]
            assessment["ruleVersion"] = (
                (evaluated["rule_version"] + "@" + rule["policySetHash"][:16])
                if evaluated["rule_version"]
                else None
            )
            if evaluated["data_status"] != "READY":
                return result(
                    evaluated["data_status"], evidence=evidence_ids, gap=(evaluated["reason"], "FACT_DETAIL")
                )
            if evaluated["age_days"] is not None:
                metric = {
                    "metricRef": "cx:" + b["analysisId"] + ":ageDays",
                    "metricCode": "CX_RETURN_AGE_DAYS",
                    "value": str(evaluated["age_days"]),
                    "unit": "day",
                    "window": request["window"],
                    "grouping": {"storeId": fact["storeId"], "skuId": fact.get("skuId"), "warehouseId": None},
                    "status": "COMPLETE",
                    "ruleVersion": assessment["ruleVersion"] or "MANUAL_REVIEW",
                    "evidenceIds": evidence_ids,
                }
                validate_contract("Metric", metric)
                metrics.append(metric)
                ctx.metrics[metric["metricRef"]] = metric
            if assessment["answerDisposition"] == "REVIEW_REQUIRED":
                assessment["requiredHumanRoles"] = ["RETURN_SPECIALIST"]
        if (
            p["intent"] == "COMPLIANCE_CHECK"
            and p["productCategory"] in manifest["policyRelease"]["highRiskCategories"]
        ):
            assessment["answerDisposition"] = "REVIEW_REQUIRED"
            assessment["requiredHumanRoles"] = ["COMPLIANCE_SPECIALIST"]
        return result(metrics=metrics, evidence=evidence_ids)

    async def prepare(self, ctx, data, services):
        work = {}
        for name in self.stages:
            work = await getattr(self, name)(ctx, data, services, work)
            if "result" in work:
                return work["result"]
        return work["result"]

    async def run(self, ctx, data, services):
        prepared = await self.prepare(ctx, data, services)
        from commerce_hub.modules.domain.explainer import explain_prepared

        return await explain_prepared(ctx, data, services, prepared)
