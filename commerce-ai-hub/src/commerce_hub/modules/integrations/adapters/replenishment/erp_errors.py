"""ERP 响应到错误的映射：状态码语义化，便于前端分辨。"""

from commerce_hub.foundation.replenishment_errors import ErpConflict, ErpError

STATUS_TO_CODE = {
    400: "APPROVAL_INPUT_INVALID",
    401: "ERP_AUTH_FAILED",
    403: "SCOPE_DENIED",
    404: "ERP_RESOURCE_NOT_FOUND",
    409: "ERP_STATE_CONFLICT",
    429: "ERP_BUSY",
    503: "ERP_BUSY",
}


def _message(payload: object) -> str:
    if isinstance(payload, dict):
        for key in ("message", "error", "msg"):
            value = payload.get(key)
            if value:
                return str(value)
    return str(payload)[:200]


def to_error(status: int, payload: object) -> ErpError:
    code = STATUS_TO_CODE.get(status, "ERP_STATE_CONFLICT" if status == 409 else "ERP_UNAVAILABLE")
    message = _message(payload)
    if status == 409:
        return ErpConflict(code, message, status, payload if isinstance(payload, dict) else None)
    return ErpError(code, message, status, payload if isinstance(payload, dict) else None)
