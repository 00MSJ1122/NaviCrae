import pytest

from commerce_hub.entrypoints.api.routers.replenishment_basis import rule_basis


def saved_result(**overrides):
    fields = {"dailyDemand": "0.0667", "leadDays": "20", "safetyDays": "7",
              "available": "0", "existingSupply": "0", "moq": "24", "pack": "12",
              "unitCost": "298", "currency": "CNY"}
    fields.update(overrides)
    metrics = {"target": "2", "netGap": "2", "orderQuantity": "24", "draftAmount": "7152"}
    return {
        "inputFields": [{"key": k, "value": v, "status": "READY" if v is not None else "MISSING",
                         "source": "QUERY" if k == "safetyDays" else "SOURCE"} for k, v in fields.items()],
        "metrics": [{"code": "replenishment." + k, "value": v} for k, v in metrics.items()],
        "daily": [{"day": i, "inflow": "0", "isShortage": True} for i in range(1, 8)],
        "claims": [],
    }


def test_rule_basis_remains_visible_without_published_model_answer():
    fields = {"dailyDemand": "0.1333333333333333333333", "leadDays": "20", "safetyDays": "7",
              "available": "0", "existingSupply": "0", "moq": "24", "pack": "12", "unitCost": "298", "currency": "CNY"}
    metrics = {"target": "4", "netGap": "4",
               "orderQuantity": "24", "draftAmount": "7152"}
    result = {"inputFields": [{"key": k, "value": v, "source": "QUERY" if k == "safetyDays" else "SOURCE"} for k, v in fields.items()],
              "metrics": [{"code": "replenishment."+k, "value": v} for k, v in metrics.items()],
              "daily": [{"day": 1, "isShortage": True}], "claims": []}
    basis = rule_basis(result, [{"id": "source-evidence"}])
    assert len(basis) == 5
    assert "4 件" in basis[0]["calculation"]
    assert "本次扫描设置" in basis[0]["source"]
    assert "24 × 298 = 7152 人民币" == basis[3]["calculation"]
    assert all(b["evidenceIds"] == ["source-evidence"] for b in basis)
    assert result["claims"] == []


def test_missing_rule_inputs_stay_unknown_and_are_not_fabricated_as_zero():
    basis = rule_basis({"inputFields": [], "metrics": [], "daily": []}, [])
    assert "未知" in basis[0]["calculation"]
    assert all(not b["evidenceIds"] for b in basis)
    assert "暂无法确定" in basis[0]["explanation"]
    assert "缺失数据不会按零处理" in basis[1]["explanation"]
    assert all("ERP" not in b["sourceDetail"] for b in basis)


def test_explains_small_gap_and_supplier_minimum_in_plain_language():
    basis = rule_basis(saved_result(), [{"id": "source-evidence"}],
                       inventory_context={"dateFrom": "2026-10-16", "dateTo": "2026-11-14"},
                       source_mode="erp-readonly")
    assert "共 30 天" in basis[0]["explanation"]
    assert "将期间销量除以 30 天" in basis[0]["explanation"]
    assert "采购到货需要 20 天" in basis[0]["explanation"]
    assert "预留 7 天安全库存" in basis[0]["explanation"]
    assert "目标库存为 2 件" in basis[0]["explanation"]
    assert "日均销量：ERP 业务资料中的期间已发货销量计算" in basis[0]["sourceDetail"]
    assert "安全库存天数：本次扫描设置" in basis[0]["sourceDetail"]
    assert "扣除后仍缺 2 件" in basis[1]["explanation"]
    assert "至少采购 24 件" in basis[2]["explanation"]
    assert "正好是 2 箱" in basis[2]["explanation"]
    assert "最终建议补货 24 件" in basis[2]["explanation"]
    assert "多出的 22 件来自最低起订量和整箱采购要求" in basis[2]["explanation"]
    assert "每件 298 人民币" in basis[3]["explanation"]
    assert "采购金额为 7152 人民币" in basis[3]["explanation"]
    assert "未计入税费、运费" in basis[3]["explanation"]


def test_explains_pack_rounding_when_gap_exceeds_minimum():
    result = saved_result()
    for item in result["metrics"]:
        item["value"] = {"replenishment.target": "25", "replenishment.netGap": "25",
                         "replenishment.orderQuantity": "36", "replenishment.draftAmount": "10728"}[item["code"]]
    text = rule_basis(result, [])[2]["explanation"]
    assert "已达到最低起订量 24 件" in text
    assert "向上凑整到 3 箱" in text
    assert "最终建议补货 36 件" in text
    assert "多出的 11 件来自整箱采购要求" in text


def test_zero_gap_does_not_turn_supplier_minimum_into_purchase_demand():
    result = saved_result(available="10")
    for item in result["metrics"]:
        if item["code"] != "replenishment.target":
            item["value"] = "0"
    basis = rule_basis(result, [])
    assert "当前无需为此追加补货" in basis[1]["explanation"]
    assert "建议补货 0 件" in basis[2]["explanation"]
    assert "不会单独触发采购" in basis[2]["explanation"]


def test_manual_demand_is_not_attributed_to_erp_sales():
    result = saved_result()
    next(f for f in result["inputFields"] if f["key"] == "dailyDemand")["source"] = "MANUAL"
    basis = rule_basis(result, [], inventory_context={"dateFrom": "2026-11-01", "dateTo": "2026-11-14"})
    assert "采用人工补录的日均销量" in basis[0]["explanation"]
    assert "将期间销量除以" not in basis[0]["explanation"]
    assert "日均销量：人工补录" in basis[0]["sourceDetail"]


@pytest.mark.parametrize("raw,status", [(None, "MISSING"), ("bad", "INVALID"), ("-1", "READY")])
def test_missing_or_invalid_inventory_never_gets_explained_as_zero(raw, status):
    result = saved_result(available=raw)
    next(f for f in result["inputFields"] if f["key"] == "available")["status"] = status
    text = rule_basis(result, [])[1]["explanation"]
    assert "库存缺口暂无法确定" in text
    assert "缺失数据不会按零处理" in text
    assert "当前可售库存为 0 件" not in text


def test_tiny_positive_demand_is_not_presented_as_zero():
    text = rule_basis(saved_result(dailyDemand="0.000000000001"), [])[0]["explanation"]
    assert "日均销量约为 不足 0.0001 件" in text
    assert "日均销量约为 0 件" not in text


def test_projection_explains_no_inflows_and_early_stockout():
    result = saved_result(existingSupply="10")
    text = rule_basis(result, [])[4]["explanation"]
    assert "并不代表每天都会卖出 1 件" in text
    assert "未计入在途到货" in text
    assert "未加入这条新补货建议" in text
    assert "第 1 天首次出现缺口" in text
    assert "到货前仍有断货风险" in text
    # Effective supply used by the net-gap rule is not represented as a daily chart inflow.
    assert "有效在途" not in rule_basis(result, [])[4]["sourceDetail"]


def test_projection_reports_only_saved_daily_inflows():
    result = saved_result()
    result["daily"] = [{"day": 1, "inflow": "12", "isShortage": False}]
    text = rule_basis(result, [])[4]["explanation"]
    assert "到货共 12 件" in text
    assert "按到货日计入余量" in text
    assert "预测期内未出现缺口" in text


def test_non_erp_sources_are_not_labelled_as_erp():
    basis = rule_basis(saved_result(), [], source_mode="fixture")
    assert "来源业务资料" in basis[0]["sourceDetail"]
    assert "ERP" not in basis[0]["sourceDetail"]


def test_missing_currency_does_not_treat_the_action_default_as_a_confirmed_currency():
    result = saved_result(currency=None)
    result["action"] = {"currency": "CNY"}
    assert "采购金额暂无法确定" in rule_basis(result, [])[3]["explanation"]
