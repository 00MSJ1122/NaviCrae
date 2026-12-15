from commerce_hub.contracts.validation import parse_scenario_input
from commerce_hub.foundation.errors import HubError


def route_and_validate(request):
    value = parse_scenario_input(request)
    if value["scenario"] == "REPLENISHMENT":
        return value
    q = value["parameters"]["question"].lower()
    operations = (
        "请直接退款",
        "请退款",
        "帮我退款",
        "立即退款",
        "请批准退货",
        "发送给客户",
        "创建工单",
        "issue a refund",
        "approve this return",
    )
    if any(op in q for op in operations):
        raise HubError("ACTION_NOT_ALLOWED", 400)
    return value
