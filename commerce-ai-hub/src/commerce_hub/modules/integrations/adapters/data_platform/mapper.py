"""One normalization boundary; only explicit normalized platform semantics are trusted."""
from pydantic import ValidationError
from commerce_hub.contracts.contribution import FinanceBundle
from commerce_hub.contracts.marketing import AdvertisingBundle
from commerce_hub.foundation.errors import HubError


def normalize(resource, payload, query):
    model = FinanceBundle if resource == "FINANCE_CONTRIBUTION" else AdvertisingBundle
    try:
        parsed = model.model_validate(payload)
    except ValidationError:
        raise HubError("PERFORMANCE_SOURCE_CONTRACT_INVALID", 409) from None
    if parsed.query.model_dump(by_alias=True) != query:
        raise HubError("PERFORMANCE_SOURCE_QUERY_MISMATCH", 409)
    return parsed.model_dump(by_alias=True)
