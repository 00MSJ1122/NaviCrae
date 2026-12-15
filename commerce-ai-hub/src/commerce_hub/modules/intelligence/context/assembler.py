import copy
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.bootstrap.releases import contracts, validate_contract
from commerce_hub.foundation.clock import canonical, digest
from commerce_hub.foundation.errors import HubError
from commerce_hub.contracts.scenarios import OPERATIONS


class ContextAssembler:
    def __init__(self, settings, store=None):
        self.settings, self.store = settings, store

    def _schema(self, definition, role=None, metric_only=False, value_only=False):
        core = contracts().schemas["cx-core"]
        found = {}
        todo = [definition]
        while todo:
            key = todo.pop()
            if key in found:
                continue
            value = copy.deepcopy(core["$defs"][key])
            found[key] = value
            import re

            todo.extend(re.findall(r"#/\$defs/([A-Za-z]+)", canonical(value)))
        if (role == "A03" or metric_only) and definition == "DomainExplanation":
            output = found[definition]["properties"]
            output["hypotheses"]["maxItems"] = 0
            output["comparisonRefs"]["maxItems"] = 0
            output["findings"]["items"] = {"$ref": "#/$defs/MetricClaim"}
            found["MetricClaim"]["properties"]["renderStyle"] = {"const": "VALUE"}
        if value_only and "MetricClaim" in found:
            found["MetricClaim"]["properties"]["renderStyle"] = {"const": "VALUE"}
        return {"$ref": "#/$defs/" + definition, "$defs": found}

    def assemble(self, ctx, request, assessment, metrics, evidence, candidate=None, domain_result=None):
        if len(evidence) > 8:
            raise HubError("NECESSARY_CONTEXT_LIMIT", 409)
        role = ctx.binding["agentId"]
        from commerce_hub.bootstrap.profiles import role_spec
        spec = role_spec(role)
        schema = spec["outputSchemaRef"]
        performance = request["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}
        projection_hash = None
        if performance:
            from commerce_hub.modules.intelligence.context.performance import fact_projection, prompt_set_hash
            if ctx.manifest.get("aiPromptSetHash") != prompt_set_hash():
                raise HubError("PROMPT_RELEASE_CHANGED", 409)
            facts, projection_hash = fact_projection(request, assessment, metrics, evidence, ctx.required_gaps)
            if self.store is not None:
                path = "ai/" + ctx.binding["scope"]["tenantId"] + "/" + ctx.binding["analysisId"] + "/fact-projection.json"
                raw = canonical(facts).encode()
                if role == "A08":
                    try:
                        frozen = self.store.read_named(path)
                    except FileNotFoundError:
                        raise HubError("FACT_PROJECTION_MISSING", 409) from None
                    if frozen != raw:
                        raise HubError("FACT_PROJECTION_MISMATCH", 409)
                else:
                    try:
                        self.store.put_named(path, raw)
                    except ValueError:
                        raise HubError("FACT_PROJECTION_MISMATCH", 409) from None
            assessment, metrics, evidence = facts["assessment"], facts["metrics"], facts["evidence"]
        envelope = {
            "binding": ctx.binding,
            "requirements": {
                "metricCodes": [m["metricCode"] for m in metrics],
                "evidenceIds": [e["evidenceId"] for e in evidence],
                "includePreferences": True,
                "maxInputTokens": self.settings.model_context_token_cap or 64000,
            },
            "objective": request["parameters"]["question"],
            "planningInput": None,
            "scenarioInput": request,
            "metrics": metrics,
            "evidence": evidence,
            "domainResults": [domain_result] if domain_result else [],
            "candidate": candidate,
            "review": None,
            "gaps": ctx.required_gaps if performance else [],
            "preferences": {
                "language": "en" if request["parameters"]["language"].startswith("en") else "zh-CN",
                "detailLevel": "DETAILED",
                "focus": None,
            },
            "financeAssessment": assessment if request["scenario"] == "CONTRIBUTION" else None,
            "marketingAssessment": assessment if request["scenario"] == "ADS_OPERATIONS" else None,
            "operationsAssessment": assessment if request["scenario"] in OPERATIONS else None,
            "cxAssessment": assessment if request["scenario"] == "CX_KNOWLEDGE" else None,
            "replenishmentAssessment": assessment if request["scenario"] == "REPLENISHMENT" else None,
        }
        stable = {k: v for k, v in envelope.items() if k != "binding"}
        stable["bindingIdentity"] = {
            k: ctx.binding[k]
            for k in ("analysisId", "taskId", "planVersion", "snapshotRef", "capabilityReleaseId")
        }
        envelope["contextFingerprint"] = digest(stable)
        validate_contract("ContextEnvelope", envelope)
        projection = {
            "objective": envelope["objective"],
            "scenarioInput": request,
            "operationsAssessment": assessment if request["scenario"] in OPERATIONS else None,
            "cxAssessment": assessment if request["scenario"] == "CX_KNOWLEDGE" else None,
            "replenishmentAssessment": assessment if request["scenario"] == "REPLENISHMENT" else None,
            "metrics": metrics,
            "evidence": [
                {
                    "evidenceId": e["evidenceId"],
                    "text": e["excerpt"],
                    "sourceRef": e["sourceRef"],
                    "locator": e["locator"],
                }
                for e in evidence
            ],
            "candidate": candidate["draft"] if candidate else None,
            "contextFingerprint": envelope["contextFingerprint"],
        }
        if performance:
            projection.update(factProjectionHash=projection_hash, gaps=ctx.required_gaps,
                              financeAssessment=assessment if request["scenario"] == "CONTRIBUTION" else None,
                              marketingAssessment=assessment if request["scenario"] == "ADS_OPERATIONS" else None)
        prompt = (
            ROOT
            / "assets/ai"
            / (
                "review-system.md"
                if role == "A08"
                else "operations-system.md"
                if request["scenario"] in OPERATIONS
                else "rp-system.md"
                if role == "A03"
                else "cx-system.md"
            )
        ).read_text(encoding="utf-8")
        if performance:
            prompt = (ROOT / "assets/ai" / spec["prompt"]).read_text(encoding="utf-8")
            prompt += "\n" + (ROOT / "assets/ai/base-policy.md").read_text(encoding="utf-8")
            if spec["procedure"]:
                prompt += "\n" + (ROOT / "assets/ai" / spec["procedure"]).read_text(encoding="utf-8")
        prompt += "\nRequired JSON schema:\n" + canonical(
            self._schema(schema, role, metric_only=request["scenario"] in OPERATIONS, value_only=performance)
        )
        model_request = {
            "taskType": "DOMAIN_EXPLAIN" if spec["taskType"] == "DOMAIN" else "REVIEW",
            "promptRef": "operations-v1"
            if role != "A08" and request["scenario"] in OPERATIONS
            else "rp-a03-v3"
            if role == "A03"
            else "cx-a09-v1"
            if role == "A09"
            else "shared-a08-v1",
            "outputSchemaRef": schema,
            "mode": "DIRECT",
            "messages": [
                {"role": "SYSTEM", "content": prompt},
                {"role": "USER", "content": canonical(projection)},
            ],
            "maxOutputTokens": 1600 if spec["taskType"] == "DOMAIN" else 1200,
            "temperature": 0,
            "cachePolicy": "NONE",
        }
        if performance:
            model_request["maxOutputTokens"] = min(2048, self.settings.model_max_output_tokens)
            model_request["promptRef"] = "finads/1:" + role + ":" + digest(prompt.encode())
        validate_contract("ModelRequest", model_request)
        return envelope, model_request
