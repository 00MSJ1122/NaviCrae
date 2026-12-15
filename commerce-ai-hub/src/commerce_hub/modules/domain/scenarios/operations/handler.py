import copy
from decimal import Decimal, ROUND_HALF_UP
from datetime import timedelta
from commerce_hub.foundation.clock import parse_time, iso
from commerce_hub.contracts.operations import validate_bundle
from commerce_hub.contracts.analysis import TaskLease
from commerce_hub.foundation.clock import canonical, digest


class OperationsHandler:
    stages = (
        "observe_operations",
        "normalize_links",
        "assess_operations",
        "assess_quality_trends",
        "assess_fulfillment",
        "form_operations_candidate",
    )

    def __init__(self, stall_hours=48):
        self.stall_hours = stall_hours

    async def record_issues(self, bundle, data):
        from commerce_hub.modules.domain.operations.records import record_issues

        work = {"bundle": bundle}
        for phase in (self.assess_operations, self.assess_quality_trends, self.assess_fulfillment):
            work = await phase(None, data, None, work)
        allowed = {"08", "09", "10"} if data["scenario"] == "SUPPLY_OPERATIONS" else {"11", "12", "13"}
        return record_issues(bundle, work["rules"], set(data["parameters"].get("modules", allowed)))

    async def observe_operations(self, ctx, data, services, work):
        fact = services.snapshot_reader.read_fact(ctx.manifest["facts"][0], ctx.manifest["scope"])
        return {"bundle": fact}

    async def normalize_links(self, ctx, data, services, work):
        return {"bundle": validate_bundle(work["bundle"])}

    async def assess_operations(self, ctx, data, services, work):
        if data["scenario"] == "SUPPLY_OPERATIONS":
            from commerce_hub.modules.domain.operations.supply import analyze_supply

            rules = analyze_supply(work["bundle"], data["asOf"])
        else:
            from commerce_hub.modules.domain.operations.service import analyze_service

            from commerce_hub.modules.domain.operations.quality import current_cohorts

            current = copy.deepcopy(work["bundle"])
            if "cohorts" in current["resources"]:
                current["resources"]["cohorts"]["records"] = current_cohorts(current, data["asOf"])
            rules = analyze_service(current, data["asOf"], self.stall_hours)
        return {**work, "rules": rules}

    async def assess_quality_trends(self, ctx, data, services, work):
        from commerce_hub.modules.domain.operations.quality import (
            analyze_quality_trends,
            supply_quality_signals,
        )

        extra = (
            supply_quality_signals if data["scenario"] == "SUPPLY_OPERATIONS" else analyze_quality_trends
        )(work["bundle"], data["asOf"])
        rules = copy.deepcopy(work["rules"])
        for key in ("findings", "metrics", "gaps", "suggestions"):
            rules[key].extend(extra[key])
        for stage in rules["stages"]:
            if any(g["stage"] == stage["code"] for g in extra["gaps"]):
                stage["status"] = "PARTIAL"
        return {**work, "rules": rules}

    async def assess_fulfillment(self, ctx, data, services, work):
        from commerce_hub.modules.domain.operations.fulfillment import analyze_fulfillment

        linked = analyze_fulfillment(work["bundle"], data["asOf"], self.stall_hours)
        if data["scenario"] == "SERVICE_OPERATIONS":
            rules = {k: work["rules"][k] + linked[k] for k in work["rules"]}
        else:
            rules = work["rules"]
        return {
            **work,
            "rules": rules,
            "linkedFulfillment": linked if data["scenario"] == "SUPPLY_OPERATIONS" else None,
        }

    async def form_operations_candidate(self, ctx, data, services, work):
        b = ctx.binding
        ref = ctx.manifest["facts"][0]
        fact = work["bundle"]
        source = {
            "kind": "FACT",
            "sourceSystem": ref["sourceSystem"],
            "sourceId": ref["sourceId"],
            "sourceVersion": ref["sourceVersion"],
            "contentHash": ref["contentHash"],
            "locator": "operations",
        }
        eid = services.evidence_sink.register(
            TaskLease(b, b["agentId"], "DOMAIN"),
            source,
            canonical(services.snapshot_reader.read_fact(ref, ctx.manifest["scope"])).encode(),
        )
        rules = work["rules"]
        allowed = {"08", "09", "10"} if data["scenario"] == "SUPPLY_OPERATIONS" else {"11", "12", "13"}
        selected = set(data["parameters"].get("modules", allowed))
        stages = [x for x in rules["stages"] if x["code"] in selected]
        findings = [{**x, "evidenceIds": [eid]} for x in rules["findings"] if x["stage"] in selected]
        gaps = [x for x in rules["gaps"] if x["stage"] in selected]
        names = {
            "purchaseOrders": "08",
            "transportEvents": "08",
            "documents": "08",
            "receipts": "09",
            "qualityInspections": "09",
            "inventory": "10",
            "transfers": "10",
            "orders": "11",
            "allocations": "11",
            "packages": "11",
            "outbounds": "11",
            "trackingEvents": "12",
            "tickets": "12",
            "returns": "13",
            "refunds": "13",
            "voices": "13",
            "cohorts": "13",
            "shippingPlans": "08",
            "shipments": "08",
            "fbaDeliveries": "08",
            "supplierDeliveries": "09",
            "invoices": "08",
        }
        for name, group in fact["resources"].items():
            stage = names[name]
            if stage in selected and group["coverage"] != "COMPLETE":
                gaps.append(
                    {
                        "stage": stage,
                        "resource": name,
                        "reason": group.get("reason") or "PARTIAL_SOURCE_COVERAGE",
                    }
                )
        if "10" in selected:
            inventory = fact["resources"].get("inventory", {}).get("records", [])
            comparable = {}
            for row in inventory:
                key = (
                    row.get("sku"),
                    row.get("warehouseId"),
                    parse_time(row["asOf"]) if row.get("asOf") else None,
                    row.get("unit"),
                )
                comparable.setdefault(key, set()).add(row.get("system"))
            if not comparable or any(
                None in key or len(systems - {None}) < 2 for key, systems in comparable.items()
            ):
                gaps.append(
                    {
                        "stage": "10",
                        "resource": "inventory",
                        "reason": "CROSS_SYSTEM_STOCK_SOURCE_MISSING: 同SKU、仓、时点、单位缺少第二独立系统库存源",
                    }
                )
        for stage in stages:
            if any(g["stage"] == stage["code"] for g in gaps) and stage["status"] == "COMPLETE":
                stage["status"] = "PARTIAL"
        metrics = []
        rounded_metrics = False
        metric_labels = {}
        metric_source_basis = {}
        raw_metrics = []
        for raw in rules["metrics"]:
            owner = (
                ("10" if raw["code"] in {"inventory_available", "transfer_in_transit"} else "09")
                if data["scenario"] == "SUPPLY_OPERATIONS"
                else ("11" if raw["code"] in {"shipped_quantity", "unshipped_quantity"} else "13")
            )
            if owner in selected:
                raw_metrics.append(raw)
        for raw in raw_metrics[:24]:
            metric_window = raw.get("window", data["window"])
            if raw["code"] in {"inventory_available", "net_unreceived_supply", "transfer_in_transit"}:
                observed = parse_time(fact["dataAsOf"])
                metric_window = {"from": iso(observed - timedelta(microseconds=1)), "to": iso(observed)}
            original_code = raw["code"]
            code = (
                original_code
                if len(original_code) <= 80
                else original_code[:55] + ":" + digest(original_code)[:16]
            )
            metric_labels[code] = original_code
            if raw.get("sourceBasis"):
                metric_source_basis[code] = raw["sourceBasis"]
            value = raw["value"]
            if value is not None:
                number = Decimal(str(value))
                rounded = number.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                rounded_metrics |= rounded != number
                value = None if rounded == 0 and number != 0 else format(rounded.normalize(), "f")
            metrics.append(
                {
                    "metricRef": "ops:" + b["analysisId"] + ":" + code,
                    "metricCode": code,
                    "value": value,
                    "unit": raw["unit"],
                    "window": metric_window,
                    "grouping": {
                        "storeId": fact["storeId"],
                        "skuId": raw.get("sku")
                        or (
                            original_code.split(":", 1)[1]
                            if original_code.startswith(("quality_rate_", "quality_complaint"))
                            and ":" in original_code
                            else None
                        ),
                        "warehouseId": raw.get("warehouseId"),
                    },
                    "status": "COMPLETE" if value is not None else "MISSING",
                    "ruleVersion": "operations-rules-v1",
                    "evidenceIds": [eid],
                }
            )
        for stage in stages:
            code = "stage_" + stage["code"] + "_findings"
            metrics.append(
                {
                    "metricRef": "ops:" + b["analysisId"] + ":" + code,
                    "metricCode": code,
                    "value": str(sum(f["stage"] == stage["code"] for f in findings)),
                    "unit": "count",
                    "window": data["window"],
                    "grouping": {"storeId": fact["storeId"], "skuId": None, "warehouseId": None},
                    "status": "COMPLETE" if stage["status"] == "COMPLETE" else "PARTIAL",
                    "ruleVersion": "operations-rules-v1",
                    "evidenceIds": [eid],
                }
            )
        ready = all(x["status"] == "COMPLETE" for x in stages) and not gaps
        assessment = {
            "scenario": data["scenario"],
            "metricLabels": metric_labels,
            "metricSourceBasis": metric_source_basis,
            "metricPrecision": "展示至六位小数；过小而不能表达的非零值显示未知"
            if rounded_metrics
            else "原始精度",
            "storeId": fact["storeId"],
            "datasetKind": fact["datasetKind"],
            "dataAsOf": fact["dataAsOf"],
            "capturedAt": fact["capturedAt"],
            "stages": stages,
            "findings": findings[:200],
            "gaps": gaps[:200],
            "suggestions": [x for x in rules["suggestions"] if x["stage"] in selected][:200],
            "sourceCoverage": {
                k: {
                    "status": v["status"],
                    "coverage": v["coverage"],
                    "scopeLevel": v["scopeLevel"],
                    "reason": v.get("reason"),
                    "records": len(v["records"]),
                }
                for k, v in fact["resources"].items()
            },
            "linkedSupply": {
                "nextScenario": "SUPPLY_OPERATIONS",
                "storeId": fact["storeId"],
                "notice": "存在质量复核建议，可在补货场景按同一店铺检查供应质量。",
            }
            if data["scenario"] == "SERVICE_OPERATIONS"
            and any(s["code"] == "REVIEW_REPLENISHMENT_QUALITY" for s in rules["suggestions"])
            else None,
            "linkedFulfillment": {
                "status": "NOT_REVIEWED_IN_THIS_REPORT",
                "nextScenario": "SERVICE_OPERATIONS",
                "storeId": fact["storeId"],
                "notice": "本次供应报告不输出履约结论；请在客服运营场景按同一店铺另行核查。",
            }
            if work.get("linkedFulfillment") is not None
            else None,
            "sourceLabel": fact["sourceLabel"],
            "queryWindow": fact.get("queryWindow"),
            "projectionTruncated": len(findings) > 200 or len(gaps) > 200 or len(raw_metrics) > 24,
            "projectionTotals": {"findings": len(findings), "gaps": len(gaps), "metrics": len(raw_metrics)},
            "notices": [
                "仅内部分析核查与协调建议，实际操作由原系统负责人执行。",
                "不同资源为有界观察，不代表原系统原子历史快照。",
            ],
        }
        if assessment["projectionTruncated"]:
            assessment["notices"].append(
                "结果展示达到上限，仅显示部分；请缩小采集范围后重跑，不代表完整无异常。"
            )
            ready = False
            gaps.append(
                {"stage": sorted(selected)[0], "resource": "analysis", "reason": "REPORT_PROJECTION_LIMIT"}
            )
        required = [
            {
                "requirementId": "operations." + str(i),
                "kind": "FACT_DETAIL",
                "description": g["stage"] + " " + g["resource"] + ": " + g["reason"],
                "required": True,
                "recoverableInSnapshot": False,
            }
            for i, g in enumerate(gaps[:16])
        ]
        value = {
            "kind": "DOMAIN_RESULT",
            "scenario": data["scenario"],
            "inputHash": digest(data),
            "snapshotRef": b["snapshotRef"],
            "dataStatus": "READY" if ready else "MISSING",
            "metrics": metrics,
            "explanation": None,
            "semanticStatus": "NOT_RUN",
            "requiredGaps": required,
            "evidenceIds": [eid],
            "operationsAssessment": assessment,
        }
        return {**work, "result": value}
