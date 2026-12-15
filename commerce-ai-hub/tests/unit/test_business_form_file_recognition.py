"""Real PDF and offline Chinese OCR regressions for uploaded business forms."""
import base64
import io
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.collaboration.application import form_file_reader as reader
from commerce_hub.modules.collaboration.application.form_extraction import extract_form
from commerce_hub.modules.collaboration.application.form_catalog import validate_values

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/business_forms"


def extract_file(name):
    return extract_form("INBOUND_ORDER", filename=name,
                        content=base64.b64encode((FIXTURES / name).read_bytes()).decode())


@pytest.mark.parametrize("name", ["receipt.pdf", "receipt-table.pdf"])
def test_text_pdf_extracts_required_fields_table_and_explicit_zero(name):
    values, provenance, result = extract_file(name)
    assert values["warehouse_name"] == "深圳中心仓"
    assert values["receipt_no"] == "TEST-RCV-20261118-001"
    assert values["purchase_order_sn"] == "PO20261106-0079"
    assert values["supplier_name"] == "绍兴澄美纺织有限公司"
    assert values["type"] == 0
    assert values["freight"] == values["other_fee"] == "0"
    assert values["item_list"] == [
        {"sku": "SH2604-WR-M", "quantity": 12},
        {"sku": "SH2604-WR-L", "quantity": 12},
        {"sku": "SH2604-WR-XL", "quantity": 12},
    ]
    assert validate_values("INBOUND_ORDER", values) == result["issues"] == []
    assert result["fileHash"] and result["method"] == "PDF_TEXT"
    assert provenance["item_list"]["method"] == "PDF_TEXT"
    if name == "receipt.pdf":
        assert values["remark"] is None
        assert result["warnings"] == ["备注出现不同值，请人工核对"]


@pytest.mark.parametrize("name,method", [("receipt.jpg", "IMAGE_OCR"), ("receipt-scan.pdf", "PDF_TEXT_AND_OCR")])
def test_real_chinese_ocr_fills_image_and_scan_without_cloud_calls(name, method):
    values, provenance, result = extract_file(name)
    assert values["warehouse_name"] == "深圳中心仓"
    assert values["receipt_no"] == "TEST-RCV-20261118-001"
    assert values["type"] == 0
    assert values["freight"] == values["other_fee"] == "0"
    assert values["item_list"] == [
        {"sku": "SH2604-WR-M", "quantity": 12},
        {"sku": "SH2604-WR-L", "quantity": 12},
        {"sku": "SH2604-WR-XL", "quantity": 12},
    ]
    assert result["method"] == provenance["warehouse_name"]["method"] == method
    assert result["ocrPages"] == [1]
    assert any("核对" in warning for warning in result["warnings"])


@pytest.mark.parametrize("suffix", ["pdf", "jpg"])
def test_invalid_visual_file_is_rejected(suffix):
    with pytest.raises(HubError, match="FORM_FILE_INVALID"):
        extract_form("INBOUND_ORDER", filename="bad." + suffix,
                     content=base64.b64encode(b"not a valid document").decode())


def test_recognition_timeout_is_bounded_and_actionable(monkeypatch):
    def timeout(*args, **kwargs):
        assert kwargs["timeout"] == reader.RECOGNITION_TIMEOUT
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr(reader.subprocess, "run", timeout)
    with pytest.raises(HubError, match="FORM_RECOGNITION_TIMEOUT"):
        reader.read_visual_file(b"pdf", "pdf", [])


def test_low_confidence_ocr_cell_stays_unknown_and_columns_stay_aligned():
    def cell(x, y, text, score=1):
        return [[[x, y], [x+90, y], [x+90, y+20], [x, y+20]], text, score]
    rows = [cell(0, 0, "SKU"), cell(200, 0, "实收数量"),
            cell(0, 40, "0012"), cell(200, 40, "12", .6),
            cell(0, 80, "SKU-B"), cell(200, 80, "0")]
    text, uncertain = reader._ocr_rows(rows, [["SKU"], ["实收数量"]])
    values, _, _ = extract_form("INBOUND_ORDER", text)
    assert uncertain
    assert values["item_list"] == [{"sku": "0012", "quantity": None}, {"sku": "SKU-B", "quantity": 0}]


def test_page_limit_and_oversized_image_are_bounded(monkeypatch):
    monkeypatch.setattr(reader, "MAX_PAGES", 1)
    with pytest.raises(HubError, match="FORM_FILE_PAGE_LIMIT"):
        reader.recognize((FIXTURES / "receipt.pdf").read_bytes(), "pdf", [])
    monkeypatch.setattr(reader, "MAX_PIXELS", 10)
    stream = io.BytesIO()
    Image.new("RGB", (4, 4)).save(stream, format="PNG")
    with pytest.raises(HubError, match="FORM_IMAGE_SIZE_LIMIT"):
        reader.recognize(stream.getvalue(), "png", [])


def test_duplicate_rows_within_one_table_are_not_silently_collapsed(monkeypatch):
    monkeypatch.setattr("commerce_hub.modules.collaboration.application.form_extraction.read_visual_file",
        lambda *args: {"text": "SKU\t实收数量\n0012\t12\n0012\t12", "warnings": [],
                       "method": "PDF_TEXT", "ocrPages": []})
    values, _, _ = extract_form("INBOUND_ORDER", filename="duplicate.pdf", content=base64.b64encode(b"pdf").decode())
    assert len(values["item_list"]) == 2
    assert any("重复" in issue["reason"] for issue in validate_values("INBOUND_ORDER", values))


def test_failed_worker_is_never_reported_as_success(monkeypatch):
    monkeypatch.setattr(reader.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=b""))
    with pytest.raises(HubError, match="FORM_FILE_RECOGNITION_FAILED"):
        reader.read_visual_file(b"pdf", "pdf", [])
