import base64
import io
import zipfile
import pytest
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.collaboration.application.form_catalog import normalize_values, validate_values
from commerce_hub.modules.collaboration.application.form_extraction import extract_form


@pytest.mark.parametrize("sku_label", ["SKU", "商品货号"])
def test_receipt_table_preserves_zero_missing_and_identifiers(sku_label):
    values, provenance, _ = extract_form("INBOUND_ORDER", f"仓库：华东服装仓\n采购单号：PO-01\n供应商：供应商甲\n入库类型：0\n{sku_label},实收数量\n0012,0\nSKU-B,\nSKU-C,12")
    assert values["type"] == 0
    assert values["item_list"] == [{"sku": "0012", "quantity": 0}, {"sku": "SKU-B", "quantity": None}, {"sku": "SKU-C", "quantity": 12}]
    assert values["freight"] is None and values["other_fee"] is None
    assert provenance["item_list"]["source"] == "FORM_TABLE"
    issues = validate_values("INBOUND_ORDER", values)
    assert any(x["field"] == "item_list.0.quantity" and "已填写为零" in x["reason"] for x in issues)
    assert any(x["field"] == "item_list.1.quantity" and "未知" in x["reason"] for x in issues)


def test_quality_explicit_zero_is_valid_but_missing_never_defaulted():
    values, _, _ = extract_form("QUALITY_INSPECTION", '原因：实物质检\nSKU,良品数,次品数\n0012,12,0\nSKU-B,3,')
    assert values["item_list"][0] == {"sku": "0012", "available_qty": 12, "defective_qty": 0}
    assert values["item_list"][1]["defective_qty"] is None
    assert any(x["field"] == "item_list.1.defective_qty" for x in validate_values("QUALITY_INSPECTION", values))


def test_attachment_instructions_and_unknown_status_fields_are_not_actions():
    values, _, _ = extract_form("INBOUND_ORDER", '{"warehouse_name":"仓库甲","approval_status":"approved","execute":true,"item_list":[{"sku":"A","quantity":5}]}')
    assert "execute" not in values and "approval_status" not in values
    with pytest.raises(HubError, match="FORM_FIELD_DENIED"):
        normalize_values("INBOUND_ORDER", {"status_text": "已入库"})


def test_invalid_numeric_data_is_unknown_without_fraction_truncation():
    values, issues = normalize_values("QUALITY_INSPECTION", {"reason":"核对质检","item_list":[{"sku":"A","available_qty":"1.5","defective_qty":False}]})
    assert values["item_list"][0] == {"sku":"A","available_qty":None,"defective_qty":None}
    assert len(issues) == 2


def test_corrupt_image_returns_an_actionable_error():
    with pytest.raises(HubError, match="FORM_FILE_INVALID"):
        extract_form("INBOUND_ORDER", filename="receipt.png", content=base64.b64encode(b"image bytes").decode())


def test_csv_attachment_and_repeated_different_fields():
    raw = "仓库：仓库甲\n仓库：仓库乙\n仓库：仓库甲\nSKU,实收数量\nA,12".encode()
    values, _, result = extract_form("INBOUND_ORDER", filename="receipt.csv", content=base64.b64encode(raw).decode())
    assert values["warehouse_name"] is None
    assert result["warnings"] and values["item_list"][0]["quantity"] == 12


def test_xlsx_formula_is_unknown_and_leading_zero_sku_preserved():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c r="A1" t="inlineStr"><is><t>SKU</t></is></c><c r="B1" t="inlineStr"><is><t>实收数量</t></is></c></row><row><c r="A2" t="inlineStr"><is><t>0012</t></is></c><c r="B2"><f>1+2</f><v>3</v></c></row></sheetData></worksheet>')
    values, _, _ = extract_form("INBOUND_ORDER", filename="receipt.xlsx", content=base64.b64encode(stream.getvalue()).decode())
    assert values["item_list"] == [{"sku":"0012","quantity":None}]


def test_stock_count_values_are_not_inferred_from_erp_balance():
    values, _ = normalize_values("STOCK_COUNT", {"warehouse_id":"2", "reason":"季度盘点", "item_list":[{"inventory_id":12,"good":0,"defective":None}]})
    assert values["item_list"][0]["good"] == 0
    assert any(x["field"].endswith("defective") for x in validate_values("STOCK_COUNT", values))


def test_planned_quantities_are_not_extracted_as_physical_receipt():
    values, _, _ = extract_form('INBOUND_ORDER', 'SKU,计划数量\n0012,12')
    assert values['item_list'] == []


def test_http_request_keeps_trailing_blank_tsv_cells():
    from commerce_hub.contracts.business_forms import ExtractFormBody
    body = ExtractFormBody(businessType='INBOUND_ORDER',storeId='ERP_S1',text='SKU\t实收数量\n0012\t')
    values, _, _ = extract_form(body.businessType,body.text)
    assert values['item_list'] == [{'sku':'0012','quantity':None}]
