"""Bounded local extraction. Document text is data, never executable instructions."""

import base64
import csv
import io
import json
import re
import zipfile
from xml.etree import ElementTree as ET
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from .form_file_reader import label_key, read_visual_file
from .form_catalog import get_definition, normalize_values


ALIASES = {
    "warehouse_name": ["仓库", "入库仓库", "出库仓库", "调出仓库"],
    "to_warehouse_name": ["调入仓库", "目的仓库"],
    "warehouse_id": ["仓库ID", "仓库编号"], "purchase_order_sn": ["采购单号", "关联采购单号"],
    "receipt_no": ["签收凭证编号", "签收单号"], "bill_no": ["费用凭证编号", "账单号", "发票号"],
    "supplier_name": ["供应商", "供应商名称"], "type": ["入库类型", "ERP入库类型代码"],
    "purchase_unit_price": ["采购单价"], "freight": ["运费"], "other_fee": ["其他费用"],
    "remark": ["备注"], "reason": ["原因", "业务原因", "盘点原因"],
    "channel": ["运输渠道"], "destination": ["目的地"], "shipment_id": ["货件号"],
    "etd": ["预计发货日期"], "eta": ["预计到达日期"],
    "source_recommendation_no": ["来源建议编号"], "carrier": ["承运商"],
    "tracking_no": ["运单号", "物流单号"], "logistics_channel": ["物流渠道"],
    "box_count": ["箱数"], "total_weight": ["总重量", "总重量（kg）"],
    "total_volume": ["总体积", "总体积（m³）"], "expected_ship_date": ["预计发货日期"],
    "expected_arrival_date": ["预计到达日期"], "counterparty": ["往来方"],
    "currency": ["币种"], "amount": ["实际费用", "金额"], "occurred_at": ["发生日期"],
    "warehouse_code": ["仓库编码"], "name": ["仓库名称"], "warehouse_type": ["仓库类型"],
    "country": ["国家"], "manager": ["负责人"], "sku": ["SKU", "商品编码", "商品货号", "货号"],
    "quantity": ["数量", "实收数量", "签收数量", "实发数量", "调拨数量", "计划数量"],
    "available_qty": ["良品数", "良品数量"], "defective_qty": ["次品数", "次品数量"],
    "inventory_id": ["库存批次ID", "库存批次编号"], "good": ["实盘良品数"], "defective": ["实盘次品数"],
}


def _grid_text(grid):
    return "\n".join("\t".join(str(v or "") if v != 0 else "0" for v in row) for row in grid)


def _file_text(filename, encoded, line_aliases):
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise HubError("FORM_FILE_INVALID", 400) from None
    if not raw or len(raw) > 500000:
        raise HubError("FORM_FILE_SIZE_LIMIT", 400)
    suffix = (filename or "").rsplit(".", 1)[-1].lower()
    if suffix in {"txt", "csv", "tsv", "json"}:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                return raw.decode(encoding), digest(raw), []
            except UnicodeDecodeError:
                continue
        raise HubError("FORM_FILE_ENCODING_INVALID", 400)
    if suffix in {"xlsx", "docx"}:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if len(archive.infolist()) > 300 or sum(x.file_size for x in archive.infolist()) > 3000000:
                    raise HubError("FORM_FILE_SIZE_LIMIT", 400)
                if suffix == "docx":
                    root = ET.fromstring(archive.read("word/document.xml"))
                    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                    chunks = []
                    for block in root.find(w + "body"):
                        if block.tag == w + "tbl":
                            chunks.append(_grid_text([["".join(n.text or "" for n in c.iter(w + "t")) for c in row.findall(w + "tc")] for row in block.findall(w + "tr")]))
                        else:
                            chunks.append("".join(n.text or "" for n in block.iter(w + "t")))
                    return "\n".join(chunks), digest(raw), []
                ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                shared = []
                if "xl/sharedStrings.xml" in archive.namelist():
                    shared = ["".join(n.text or "" for n in si.iter("{" + ns["m"] + "}t"))
                              for si in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
                sheets = sorted(n for n in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
                if len(sheets) != 1:
                    raise HubError("FORM_SINGLE_SHEET_REQUIRED", 400)
                grid = []
                for row in ET.fromstring(archive.read(sheets[0])).findall(".//m:row", ns):
                    cells = {}
                    for cell in row.findall("m:c", ns):
                        coordinate = re.match(r"([A-Z]+)", cell.get("r", ""))
                        if not coordinate:
                            continue
                        col = 0
                        for char in coordinate[1]:
                            col = col * 26 + ord(char) - 64
                        if col > 40:
                            raise HubError("FORM_TABLE_LIMIT", 400)
                        if cell.find("m:f", ns) is not None:
                            cells[col-1] = ""  # Cached formula values are not signed business evidence.
                            continue
                        value = cell.findtext("m:v", default="", namespaces=ns)
                        if cell.get("t") == "s":
                            value = shared[int(value)]
                        elif cell.get("t") == "inlineStr":
                            value = "".join(cell.find("m:is", ns).itertext())
                        cells[col-1] = value
                    grid.append([cells.get(i, "") for i in range(max(cells, default=-1)+1)])
                    if len(grid) > 250:
                        raise HubError("FORM_TABLE_LIMIT", 400)
                return _grid_text(grid), digest(raw), []
        except (zipfile.BadZipFile, KeyError, ValueError, IndexError, AttributeError, TypeError, ET.ParseError):
            raise HubError("FORM_FILE_INVALID", 400) from None
    if suffix in {"png", "jpg", "jpeg", "pdf"}:
        result = read_visual_file(raw, suffix, line_aliases)
        return result["text"], digest(raw), result["warnings"], result
    raise HubError("FORM_FILE_TYPE_UNSUPPORTED", 400)



def _visual_lines(text, scalar_keys, lookup):
    """Turn positioned PDF/OCR cells into explicit labels without inferring values."""
    aliases = sorted((a for a, key in lookup.items() if key in scalar_keys), key=len, reverse=True)
    # Spaces within a label (e.g. ERP 入库类型代码) are harmless; values are untouched.
    label_pattern = "|".join(r"\s*".join(map(re.escape, a)) for a in aliases)
    explicit = re.compile(r"(?P<label>" + label_pattern + r")\s*[:：=]", re.IGNORECASE)
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("\t")]
        if len(cells) == 2 and lookup.get(label_key(cells[0])) in scalar_keys:
            yield cells[0] + "：" + cells[1]
            continue
        matches = list(explicit.finditer(line))
        if matches and not line[:matches[0].start()].strip():
            for i, match in enumerate(matches):
                end = matches[i+1].start() if i+1 < len(matches) else len(line)
                value = line[match.end():end].strip()
                # A trailing unrelated label/value must not contaminate the numeric cell.
                value = re.split(r"(?:\s+|(?<=元))[A-Za-z\u4e00-\u9fff][^:：=\s]{0,29}[:：=]",
                                 value, maxsplit=1)[0]
                yield match["label"] + "：" + value
            continue
        # Unruled label/value rows usually contain spaces instead of tab separators.
        match = re.match(r"^(" + label_pattern + r")\s+(.+)$", line, re.IGNORECASE)
        if match:
            yield match[1] + "：" + match[2]
        else:
            yield line


def extract_form(kind, text="", filename=None, content=None):
    d = get_definition(kind)
    scalar_keys = {f["key"] for f in d["fields"]}
    descriptors = {f["key"]: f for f in d["fields"]}
    line_keys = {f["key"] for f in d["lineFields"]}
    aliases = {key: list(value) for key, value in ALIASES.items()}
    if kind in {"INBOUND_ORDER", "SUPPLIER_RECEIPT", "OUTBOUND_CONFIRM", "TRANSFER_RECEIVE"}:
        aliases["quantity"] = ["数量", "实收数量", "签收数量", "实发数量", "调拨数量"]
    lookup = {label_key(alias): key for key in scalar_keys | line_keys
              for alias in [key, *aliases.get(key, [])]}
    warnings, file_hash, file_result = [], None, {}
    visual = bool(content and (filename or "").rsplit(".", 1)[-1].lower() in {"pdf", "png", "jpg", "jpeg"})
    if content:
        result = _file_text(filename, content, [[key, *aliases.get(key, [])] for key in sorted(line_keys)])
        file_text, file_hash, warnings = result[:3]
        if len(result) == 4:
            file_result = result[3]
        text = file_text + "\n\n" + text
    if len(text) > 50000:
        raise HubError("FORM_TEXT_LIMIT", 400)
    values, provenance = {}, {}
    conflicts = set()
    stripped = text.strip(" \r\n")
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            for key, value in parsed.items():
                target = lookup.get(label_key(key), key)
                if target in scalar_keys or target == "item_list" and d["lineFields"]:
                    values[target] = value
                    provenance[target] = {"source": "FORM_TEXT", "locator": "JSON:" + key}
        except (ValueError, AttributeError):
            warnings.append("文件内容无法识别，请核对原文或手工补齐")
    else:
        lines = list(_visual_lines(stripped, scalar_keys, lookup)) if visual else stripped.splitlines()
        table_header, delimiter = None, None
        table_rows, blocks, block = [], [], []

        def finish_table():
            nonlocal block
            if block and (not visual or block not in blocks):
                table_rows.extend(block)
                blocks.append(block)
            block = []

        for index, line in enumerate(lines):
            if not line.strip():
                finish_table()
                table_header, delimiter = None, None
                continue
            # Explicit scalar fields end the preceding detail table.
            match = re.match(r"^\s*([^:：=]{1,50})\s*[:：=]\s*(.*?)\s*$", line)
            key = lookup.get(label_key(match[1])) if match else None
            if key in scalar_keys:
                finish_table()
                table_header, delimiter = None, None
                value = match[2]
                if visual and descriptors[key]["kind"] in {"decimal", "integer", "positive"}:
                    value = re.sub(r"\s*(?:元|人民币|RMB|CNY)\s*$", "", value, flags=re.IGNORECASE)
                # Compare numeric representations exactly after contract normalization.
                comparable = normalize_values(kind, {key: value})[0][key]
                old_comparable = normalize_values(kind, {key: values.get(key)})[0][key]
                same = values.get(key) == value or comparable is not None and comparable == old_comparable
                if key in conflicts or key in values and not same:
                    values[key] = None
                    if key not in conflicts:
                        warnings.append(f"{match[1]}出现不同值，请人工核对")
                    conflicts.add(key)
                else:
                    values[key] = value
                provenance[key] = {"source": "FORM_TEXT", "locator": f"第{index+1}行"}
                continue
            selected = next((v for v in ["\t", ",", "|"] if v in line), None)
            cells = [x.strip() for x in next(csv.reader([line], delimiter=selected))] if selected else []
            if visual and not cells and delimiter is None:
                cells = line.split()
            mapped = [lookup.get(label_key(x)) for x in cells]
            if line_keys and line_keys <= set(mapped):
                finish_table()
                table_header, delimiter = mapped, selected
                continue
            if table_header and cells and label_key(cells[0]) in {"合计", "小计", "总计", "total", "subtotal"}:
                finish_table()
                table_header, delimiter = None, None
                continue
            if table_header and cells and len(cells) == len(table_header):
                row = {key: value for key, value in zip(table_header, cells) if key in line_keys}
                block.append(row)
            else:
                finish_table()
                table_header, delimiter = None, None
        finish_table()
        if table_rows:
            values["item_list"] = table_rows
            provenance["item_list"] = {"source": "FORM_TABLE", "locator": "明细表"}
    normalized, issues = normalize_values(kind, values)
    if visual:
        for item in provenance.values():
            item["method"] = file_result.get("method")
    return normalized, provenance, {"textHash": digest(text), "fileHash": file_hash,
        "filename": filename, "warnings": warnings, "issues": issues,
        "method": file_result.get("method", "LOCAL_EXPLICIT_FIELDS"),
        **({"ocrPages": file_result["ocrPages"]} if "ocrPages" in file_result else {})}
