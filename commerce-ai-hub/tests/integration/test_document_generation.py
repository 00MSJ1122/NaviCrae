import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from commerce_hub.bootstrap.container import Container
from commerce_hub.infrastructure.assistant_models import AssistantDocumentCallRecord, AssistantModelCallRecord
from commerce_hub.infrastructure.document_models import DocumentVersion
from tests.integration.test_api_reports import client_for
from tests.integration.test_assistant_documents import components, packet


def ready(seeded):
    publisher, _ = components(seeded)
    ref = publisher.publish(seeded.scope, packet())
    c = Container(seeded.settings, seeded.db, seeded.store)
    return c, client_for(c), ref


def test_answer_uses_authorized_evidence_and_retry_does_not_resend(seeded, monkeypatch):
    c, client, _ = ready(seeded)
    sent = []

    async def answer(messages, tokens):
        context = json.loads(messages[-1]["content"])
        sent.append(context)
        assert "SECRET-SALARY" not in str(context)
        return {"envelope": {"output": {"paragraphs": [{
            "text": "申请年假时，请按照公司已经批准的年假规则办理。",
            "support": [{"source": "S1", "quote": "员工年假按已批准规则办理。"}],
        }]}}, "usage": {"inputTokens": 20, "outputTokens": 30, "cachedInputTokens": 0},
            "knownCost": "0.001", "actualModel": "REPLAY"}

    monkeypatch.setattr(c.gateway, "answer_documents", answer)
    body = {"question": "员工手册年假怎么申请"}
    headers = {"Idempotency-Key": "natural-answer"}
    first = client.post("/assistant/ask", json=body, headers=headers)
    assert first.status_code == 200, first.text
    value = first.json()
    assert value["answer"] == "申请年假时，请按照公司已经批准的年假规则办理。"
    assert value["verification"] == "MODEL_GROUNDED"
    assert value["evidence"][0]["text"].startswith("## 年假")
    assert value["usage"]["knownCost"] == "0.001000"
    again = client.post("/assistant/ask", json=body, headers=headers)
    assert again.json() == value
    assert len(sent) == 1
    with seeded.db.uow() as session:
        call = session.scalar(select(AssistantDocumentCallRecord))
        assert call.state == "SUCCEEDED" and call.known_cost == "0.001000"


@pytest.mark.parametrize("problem", ["bad-citation", "timeout", "malformed"])
def test_generation_failure_never_returns_raw_excerpts_as_answer(seeded, monkeypatch, problem):
    c, client, _ = ready(seeded)

    async def broken(messages, tokens):
        if problem == "timeout":
            raise TimeoutError()
        output = {"paragraphs": [{"text": "已完成回答", "support": [{"source": "S99", "quote": "不存在"}]}]}
        if problem == "malformed":
            output = {"answer": "不符合协议"}
        return {"envelope": {"output": output}, "usage": {
            "inputTokens": 10, "outputTokens": 20, "cachedInputTokens": 0}, "knownCost": "0.001"}

    monkeypatch.setattr(c.gateway, "answer_documents", broken)
    body, headers = {"question": "员工年假"}, {"Idempotency-Key": "failed-generation"}
    value = client.post("/assistant/ask", json=body, headers=headers).json()
    assert value["status"] == "FAILED"
    assert "未能完成" in value["answer"] and "##" not in value["answer"]
    assert value["evidence"] and value["facts"]["answerGeneration"]["status"] == "FAILED"
    assert client.post("/assistant/ask", json=body, headers=headers).json() == value
    with seeded.db.uow() as session:
        call = session.scalar(select(AssistantDocumentCallRecord))
        assert call.state == ("UNKNOWN" if problem == "timeout" else "SUCCEEDED")


def test_source_revoked_during_generation_blocks_answer(seeded, monkeypatch):
    c, client, ref = ready(seeded)
    original = c.gateway.answer_documents

    async def revoke(messages, tokens):
        wire = await original(messages, tokens)
        with seeded.db.uow() as session:
            session.get(DocumentVersion, ref["id"]).revoked = True
        return wire

    monkeypatch.setattr(c.gateway, "answer_documents", revoke)
    response = client.post("/assistant/ask", json={"question": "员工年假"},
                           headers={"Idempotency-Key": "revoked-generation"})
    assert response.status_code == 403
    assert "员工年假按" not in response.text


def test_document_and_classifier_calls_have_separate_idempotent_ledgers(seeded):
    c, _, _ = ready(seeded)
    repo = c.assistant.repository
    record = repo.begin(seeded.scope, "ledger-session", "two-calls", {"question": "年假"})
    classifier = repo.claim_model(record["id"], {"purpose": "classification"}, Decimal("0.01"), "model", "price")
    answer = repo.claim_answer(record["id"], {"purpose": "answer"}, Decimal("0.05"), "model", "price")
    assert classifier["owner"] and answer["owner"]
    assert not repo.claim_answer(record["id"], {"purpose": "answer"}, Decimal("0.05"), "model", "price")["owner"]
    with seeded.db.uow() as session:
        assert session.scalar(select(AssistantDocumentCallRecord)).request_id == record["id"]
        assert session.scalar(select(AssistantModelCallRecord)).request_id == record["id"]
