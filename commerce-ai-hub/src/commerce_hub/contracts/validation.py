import copy
import json
from functools import lru_cache
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from commerce_hub.foundation.paths import ROOT
from commerce_hub.foundation.clock import canonical, parse_time
from commerce_hub.foundation.errors import HubError


class ContractRegistry:
    def __init__(self):
        paths = {
            "cx-core": "cx-core.schema.json",
            "cx-runtime": "cx-runtime.schema.json",
            "base-core": "base-core.schema.json",
            "base-runtime": "base-runtime.schema.json",
            "tools": "tools.schema.json",
        }
        self.schemas = {
            k: json.loads((ROOT / "assets/contracts" / p).read_text(encoding="utf-8"))
            for k, p in paths.items()
        }
        self.registry = Registry().with_resources(
            (v["$id"], Resource.from_contents(v)) for v in self.schemas.values()
        )
        for v in self.schemas.values():
            Draft202012Validator.check_schema(v)

    def validate(self, definition, value, schema="cx-core"):
        if len(canonical(value).encode()) > 1024 * 1024:
            raise HubError("CONTRACT_SIZE_LIMIT")
        ref = self.schemas[schema]["$id"] + ("#/$defs/" + definition if definition else "")
        validator = Draft202012Validator(
            {"$ref": ref}, registry=self.registry, format_checker=FormatChecker()
        )
        if next(validator.iter_errors(value), None) is not None:
            raise HubError("CONTRACT_INVALID", 400, definition=definition or schema)

    def supports(self, agent, scenario, mode, task_type=None):
        if scenario in {"CONTRIBUTION", "ADS_OPERATIONS"}:
            from commerce_hub.bootstrap.profiles import role_spec
            spec = role_spec(agent)
            return (scenario in spec["scenarios"] and mode == "DIRECT"
                    and (task_type is None or task_type == spec["taskType"]))
        allowed = (
            {"A09": "DOMAIN", "A08": "REVIEW"}
            if scenario in {"CX_KNOWLEDGE", "SERVICE_OPERATIONS"}
            else {"A03": "DOMAIN", "A08": "REVIEW"}
        )
        return (
            scenario in {"CX_KNOWLEDGE", "REPLENISHMENT", "SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}
            and mode == "DIRECT"
            and agent in allowed
            and (task_type is None or allowed[agent] == task_type)
        )


@lru_cache(maxsize=1)
def contracts():
    return ContractRegistry()


def validate_contract(definition, value):
    contracts().validate(definition, value)


def parse_scenario_input(value):
    validate_contract("ScenarioInput", value)
    if value["scenario"] == "REPLENISHMENT" and value["currency"] != "CNY":
        raise HubError("BUSINESS_CURRENCY_NOT_SUPPORTED")
    if value["scenario"] not in {"CX_KNOWLEDGE", "REPLENISHMENT", "SUPPLY_OPERATIONS", "SERVICE_OPERATIONS", "CONTRIBUTION", "ADS_OPERATIONS"}:
        raise HubError("SCENARIO_NOT_ENABLED")
    if value["scenario"] in {"SUPPLY_OPERATIONS", "SERVICE_OPERATIONS"}:
        allowed = {"08", "09", "10"} if value["scenario"] == "SUPPLY_OPERATIONS" else {"11", "12", "13"}
        if not set(value["parameters"].get("modules", allowed)) <= allowed:
            raise HubError("OPERATIONS_MODULE_DENIED")
    if parse_time(value["window"]["from"]) >= parse_time(value["window"]["to"]) or parse_time(
        value["window"]["to"]
    ) > parse_time(value["asOf"]):
        raise HubError("INVALID_WINDOW")
    if value["scenario"] in {"CONTRIBUTION", "ADS_OPERATIONS"}:
        from commerce_hub.contracts.performance import execution_mode
        execution_mode(value)
        if value["skuIds"] or value["currency"] not in {"USD", "CNY"}:
            raise HubError("PERFORMANCE_SCOPE_INVALID", 400)
    if value["scenario"] == "REPLENISHMENT" and len(value["skuIds"]) != 1:
        raise HubError("SINGLE_SKU_REQUIRED")
    return copy.deepcopy(value)
