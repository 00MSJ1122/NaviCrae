"""错误与领域缺口的统一表示。"""

from commerce_hub.foundation.errors import HubError

from commerce_hub.contracts.common import ErrorCode


class DomainGap(Exception):
    """业务缺口：缺数据或数据非法，属于"不能算"，不是"系统坏了"。"""

    def __init__(
        self,
        code: ErrorCode,
        *,
        required: bool = True,
        detail: str | None = None,
        owner_system: str | None = None,
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.required = required
        self.detail = detail
        self.owner_system = owner_system


class AppError(HubError):
    """接口层可映射的错误。"""

    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(code, http_status)
        self.code = code
        self.message = message
        self.http_status = http_status

    def __str__(self):
        return self.message


class ErpError(Exception):
    """ERP 返回的失败，保留原始状态码与报文以便回查。"""

    def __init__(self, code: str, message: str, status: int, payload: dict | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status
        self.payload = payload or {}


class ErpConflict(ErpError):
    """409：可能是幂等命中，也可能是前置条件不满足。"""


class ScopeDenied(AppError):
    def __init__(self, message: str = "无权访问该数据范围") -> None:
        super().__init__("SCOPE_DENIED", message, 403)
