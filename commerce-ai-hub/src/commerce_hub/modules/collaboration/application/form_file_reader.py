"""Bounded PDF/text and offline OCR reader, isolated from the API process."""

import base64
import io
import json
import re
import subprocess
import sys
from threading import BoundedSemaphore

from commerce_hub.foundation.errors import HubError

MAX_PAGES = 10
MAX_PIXELS = 16_000_000
MAX_TEXT = 50_000
RECOGNITION_TIMEOUT = 60
_RECOGNITION_SLOTS = BoundedSemaphore(2)


def label_key(value):
    """Normalize field labels only; business identifiers must remain unchanged."""
    value = re.sub(r"[（(][^()（）]*[）)]", "", str(value or ""))
    return re.sub(r"\s+", "", value).strip(":：=").casefold()


def read_visual_file(raw, suffix, line_aliases):
    payload = json.dumps({"content": base64.b64encode(raw).decode("ascii"),
                          "suffix": suffix, "lineAliases": line_aliases}).encode("utf8")
    if not _RECOGNITION_SLOTS.acquire(timeout=2):
        raise HubError("FORM_RECOGNITION_BUSY", 409)
    try:
        process = subprocess.run(
            [sys.executable, "-m", __name__], input=payload, capture_output=True,
            timeout=RECOGNITION_TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise HubError("FORM_RECOGNITION_TIMEOUT", 400) from None
    finally:
        _RECOGNITION_SLOTS.release()
    try:
        result = json.loads(process.stdout)
    except (ValueError, UnicodeError):
        raise HubError("FORM_FILE_RECOGNITION_FAILED", 400) from None
    if process.returncode or result.get("error"):
        code = result.get("error", "FORM_FILE_RECOGNITION_FAILED")
        if code not in {"FORM_FILE_INVALID", "FORM_PDF_PASSWORD_REQUIRED", "FORM_FILE_PAGE_LIMIT",
                        "FORM_IMAGE_SIZE_LIMIT", "FORM_TEXT_LIMIT", "FORM_TABLE_LIMIT",
                        "FORM_OCR_UNAVAILABLE"}:
            code = "FORM_FILE_RECOGNITION_FAILED"
        raise HubError(code, 400)
    return result


def _grid_text(grid):
    if len(grid) > 250 or any(len(row) > 40 for row in grid):
        raise HubError("FORM_TABLE_LIMIT", 400)
    return "\n".join("\t".join(str(cell or "").replace("\n", " ") for cell in row) for row in grid)


def _ocr_rows(result, line_aliases):
    """Keep reading order and table columns, including an uncertain/missing cell."""
    rows = []
    uncertain = False
    for box, text, score in result or []:
        top, bottom = min(p[1] for p in box), max(p[1] for p in box)
        center = (top + bottom) / 2
        cell = {"x": (min(p[0] for p in box) + max(p[0] for p in box)) / 2,
                "text": text.strip() if score >= .85 else "", "center": center,
                "height": max(1, bottom - top)}
        uncertain = uncertain or score < .85
        row = next((r for r in reversed(rows[-3:])
                    if abs(r[0]["center"] - center) <= min(r[0]["height"], cell["height"]) * .55), None)
        if row is None:
            rows.append([cell])
        else:
            row.append(cell)
    rows.sort(key=lambda row: sum(c["center"] for c in row) / len(row))
    groups = [{label_key(a) for a in aliases} for aliases in line_aliases]
    output, columns = [], None
    for row in rows:
        row.sort(key=lambda cell: cell["x"])
        labels = {label_key(c["text"]) for c in row if c["text"]}
        if groups and all(labels & group for group in groups):
            columns = [c["x"] for c in row]
            output.append("\t".join(c["text"] for c in row))
            continue
        if columns is not None:
            if any(label_key(c["text"]) in {"合计", "小计", "总计", "total", "subtotal"} for c in row):
                output.append("")
                columns = None
                continue
            # A new label/value section or full-width note ends the detail table.
            if len(row) == 1 and (len(row[0]["text"]) > 80 or re.search(r"[:：=]", row[0]["text"])):
                columns = None
                output.append("")
            else:
                cells = [""] * len(columns)
                for cell in row:
                    col = min(range(len(columns)), key=lambda i: abs(columns[i] - cell["x"]))
                    cells[col] = (cells[col] + " " + cell["text"]).strip()
                output.append("\t".join(cells))
                continue
        output.append("\t".join(c["text"] for c in row))
    return "\n".join(output), uncertain


def _image_text(image, line_aliases):
    if image.width * image.height > MAX_PIXELS:
        raise HubError("FORM_IMAGE_SIZE_LIMIT", 400)
    try:
        from rapidocr_onnxruntime import RapidOCR
        import numpy as np
        # Models ship with the dependency. No credentials, cloud call or runtime download.
        engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, print_verbose=False)
        rgb = image.convert("RGB")
        rgb.thumbnail((2400, 2400))
        result, _ = engine(np.asarray(rgb)[:, :, ::-1].copy())
    except (ImportError, OSError, RuntimeError) as exc:
        raise HubError("FORM_OCR_UNAVAILABLE", 400) from exc
    return _ocr_rows(result, line_aliases)


def _read_pdf(raw, line_aliases):
    import pdfplumber
    import pypdfium2 as pdfium
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    chunks, ocr_pages, uncertain = [], [], False
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            if not pdf.pages:
                raise HubError("FORM_FILE_INVALID", 400)
            if len(pdf.pages) > MAX_PAGES:
                raise HubError("FORM_FILE_PAGE_LIMIT", 400)
            for page_no, page in enumerate(pdf.pages):
                text = page.extract_text() or ""
                image_area = sum(max(0, im["x1"]-im["x0"]) * max(0, im["bottom"]-im["top"])
                                 for im in page.images)
                if not text.strip() or len(text.strip()) < 200 and image_area > page.width * page.height * .6:
                    with pdfium.PdfDocument(raw) as rendered:
                        render_page = rendered[page_no]
                        try:
                            scale = min(2.5, 2200 / max(render_page.get_size()))
                            if scale <= 0:
                                raise HubError("FORM_FILE_INVALID", 400)
                            bitmap = render_page.render(scale=scale)
                            try:
                                text, low_confidence = _image_text(bitmap.to_pil(), line_aliases)
                            finally:
                                bitmap.close()
                        finally:
                            render_page.close()
                    uncertain = uncertain or low_confidence
                    ocr_pages.append(page_no + 1)
                    chunks.append(text)
                else:
                    tables = page.find_tables()
                    # Extract each table once, preserving cells instead of flattening columns.
                    boxes = [table.bbox for table in tables]
                    outside = page.filter(lambda obj: not any(
                        obj.get("x0", 0) >= x0-1 and obj.get("x1", 0) <= x1+1
                        and obj.get("top", 0) >= top-1 and obj.get("bottom", 0) <= bottom+1
                        for x0, top, x1, bottom in boxes))
                    chunks.append(outside.extract_text() or "")
                    chunks.extend(_grid_text(table.extract()) for table in tables)
                if sum(map(len, chunks)) > MAX_TEXT:
                    raise HubError("FORM_TEXT_LIMIT", 400)
                page.close()
    except PDFPasswordIncorrect:
        raise HubError("FORM_PDF_PASSWORD_REQUIRED", 400) from None
    return {"text": "\n\n".join(chunks), "method": "PDF_TEXT_AND_OCR" if ocr_pages else "PDF_TEXT",
            "ocrPages": ocr_pages, "uncertain": uncertain}


def recognize(raw, suffix, line_aliases):
    if suffix == "pdf":
        result = _read_pdf(raw, line_aliases)
    else:
        from PIL import Image, ImageOps, UnidentifiedImageError
        try:
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in {"PNG", "JPEG"}:
                    raise HubError("FORM_FILE_INVALID", 400)
                if image.width * image.height > MAX_PIXELS:
                    raise HubError("FORM_IMAGE_SIZE_LIMIT", 400)
                text, uncertain = _image_text(ImageOps.exif_transpose(image), line_aliases)
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
            raise HubError("FORM_FILE_INVALID", 400) from None
        result = {"text": text, "method": "IMAGE_OCR", "ocrPages": [1], "uncertain": uncertain}
    if len(result["text"]) > MAX_TEXT:
        raise HubError("FORM_TEXT_LIMIT", 400)
    warnings = []
    if result["ocrPages"]:
        warnings.append("已完成文字识别，请对照原件核对商品货号、单号及数量后再审批。")
    if result["uncertain"]:
        warnings.append("部分文字清晰度不足，未自动填入；请根据原件补齐。")
    if not result["text"].strip():
        warnings.append("未读取到可识别的表单文字，请上传清晰、方向正确的文件或手工补齐。")
    return {**result, "warnings": warnings}


def _main():
    try:
        data = json.loads(sys.stdin.buffer.read(700001))
        result = recognize(base64.b64decode(data["content"], validate=True), data["suffix"], data["lineAliases"])
    except HubError as exc:
        result = {"error": str(exc)}
    except Exception:
        # Parser exceptions must not expose document text, paths or parser internals.
        result = {"error": "FORM_FILE_INVALID"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf8"))


if __name__ == "__main__":
    _main()
