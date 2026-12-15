import copy
import json
import pytest
from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.clock import digest
from commerce_hub.modules.domain.rules.cx_return import evaluate_return
from commerce_hub.modules.domain.scenarios.cx_knowledge.policy import select_applicable_policy
from commerce_hub.modules.intelligence.retrieval.lexical_reader import rank_chunks

seed = json.loads((ROOT / "fixtures/demo/seed.json").read_text(encoding="utf-8"))
cases = json.loads((ROOT / "evals/mvp_cases.json").read_text(encoding="utf-8"))["cases"]


def refs():
    return [
        {
            "documentId": d["documentId"],
            "version": d["version"],
            "metadata": {
                k: v for k, v in d.items() if k not in ("chunks", "contentHash", "metadataHash", "revoked")
            },
            "metadataHash": d["metadataHash"],
            "contentHash": d["contentHash"],
        }
        for d in seed["documents"]
    ]


def request(cid):
    return next(c["request"] for c in cases if c["caseId"] == cid)


def test_thirty_thirtyone_missing_and_future():
    selected = select_applicable_policy(refs(), {}, request("D04"), seed["policyRelease"])
    rule = {
        **seed["policyRelease"]["returnRule"],
        "policySetHash": digest(
            [{k: d[k] for k in ("documentId", "version", "metadataHash", "contentHash")} for d in selected]
        ),
    }
    for source, days, want in [
        ("SYN-ORDER-30", 30, "MATCHES_PUBLISHED_RULES"),
        ("SYN-ORDER-31", 31, "DOES_NOT_MATCH_PUBLISHED_RULES"),
    ]:
        fact = next(f for f in seed["facts"] if f["sourceId"] == source)
        out = evaluate_return(fact, selected, rule, request("D04")["asOf"])
        assert out.age_days == days and out.rule_result == want
        assert out.disposition == ("CONDITIONAL" if days == 30 else "REVIEW_REQUIRED")
    missing = next(f for f in seed["facts"] if f["deliveredAt"] is None)
    assert evaluate_return(missing, selected, rule, request("D04")["asOf"]).data_status == "MISSING"
    future = {**missing, "deliveredAt": "2026-12-01T00:00:00Z"}
    assert evaluate_return(future, selected, rule, request("D04")["asOf"]).rule_result == "UNKNOWN"
    mutated = copy.deepcopy(selected)
    mutated[0]["contentHash"] = "f" * 64
    assert (
        evaluate_return(seed["facts"][0], mutated, rule, request("D04")["asOf"]).rule_result
        == "MANUAL_REVIEW"
    )


@pytest.mark.parametrize("cid,code", [("D10", "APPLICABLE_POLICY_MISSING"), ("D11", "POLICY_CONFLICT")])
def test_expiry_and_conflict(cid, code):
    with pytest.raises(HubError, match=code):
        select_applicable_policy(refs(), {}, request(cid), seed["policyRelease"])


def test_metadata_overflow_and_unknown_date_basis():
    with pytest.raises(HubError, match="METADATA_LIMIT"):
        select_applicable_policy(refs() * 15, {}, request("D01"), seed["policyRelease"])
    rows = refs()
    rows[0]["metadata"]["dateBasis"] = "ORDER_DELIVERED_AT"
    with pytest.raises(HubError, match="POLICY_DATE_BASIS_UNKNOWN"):
        select_applicable_policy(rows, {}, request("D01"), seed["policyRelease"])


def test_lexical_english_and_zero_hit():
    d = seed["documents"][0]
    chunks = [{**x, "documentId": d["documentId"], "version": d["version"]} for x in d["chunks"]]
    hits = rank_chunks(request("D02")["parameters"]["question"], chunks)
    assert len(hits) == 1 and "clean" in hits[0]["text"].lower()
    with pytest.raises(HubError, match="EVIDENCE_GAP"):
        rank_chunks("unmatchedfoobar", chunks)


@pytest.mark.parametrize("condition", [None, "DAMAGED", "UNKNOWN", "MISSING"])
def test_only_verified_condition_and_known_empty_exceptions_can_match(condition):
    selected = select_applicable_policy(refs(), {}, request("D04"), seed["policyRelease"])
    rule = {
        **seed["policyRelease"]["returnRule"],
        "policySetHash": digest(
            [{k: d[k] for k in ("documentId", "version", "metadataHash", "contentHash")} for d in selected]
        ),
    }
    fact = copy.deepcopy(next(f for f in seed["facts"] if f["sourceId"] == "SYN-ORDER-30"))
    if condition == "MISSING":
        fact.pop("itemCondition", None)
    else:
        fact["itemCondition"] = condition
    assert (
        evaluate_return(fact, selected, rule, request("D04")["asOf"]).rule_result != "MATCHES_PUBLISHED_RULES"
    )
    fact["itemCondition"] = "VERIFIED_ACCEPTABLE"
    fact.pop("exceptionFlags", None)
    assert (
        evaluate_return(fact, selected, rule, request("D04")["asOf"]).rule_result != "MATCHES_PUBLISHED_RULES"
    )
