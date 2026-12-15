from decimal import Decimal, ROUND_UP
from commerce_hub.foundation.errors import HubError

D = Decimal


def money(value):
    return format(D(value).quantize(D("0.000001"), rounding=ROUND_UP), "f")


def reserve_cost(budget, worst, suffix):
    total = sum(D(budget[k]) for k in ("knownSpent", "reservedWorstCost", "uncertainHold"))
    if worst < 0 or suffix < 0 or total + worst + suffix > D(budget["costCap"]):
        raise HubError("COST_BUDGET_EXCEEDED", 409)
    budget["reservedWorstCost"] = money(D(budget["reservedWorstCost"]) + worst)
