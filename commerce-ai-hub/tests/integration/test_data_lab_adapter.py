import asyncio
import httpx
import pytest
from commerce_hub.bootstrap.settings import Settings, ROOT
from commerce_hub.modules.integrations.adapters.data_lab.client import DataLabKnowledge
from commerce_hub.foundation.errors import HubError
from commerce_hub.bootstrap.container import Container
from tests.integration.test_api_reports import client_for


def hit(**kw):
    return {
        "id": "h1",
        "text": "订单状态字段仅用于说明。<img src=x onerror=alert(1)>",
        "sha256": "a" * 64,
        "chunk_index": 1,
        "version": "v1",
        "source": "curriculum/fields.md",
        "section": "订单字段",
        "title": "字段说明",
        "role": "student",
        "score": 0.6,
        **kw,
    }


def test_readonly_search_filters_teacher_gold_and_keeps_hash_meanings(tmp_path):
    seen = []

    def send(req):
        seen.append(req)
        return httpx.Response(
            200,
            json={
                "query": "订单字段",
                "hits": [
                    hit(),
                    hit(id="teacher", role="teacher"),
                    hit(id="gold", source="scenarios/cases.json", text='{"expected":42}'),
                ],
            },
        )

    s = Settings(
        knowledge_api_key="synthetic-test-key",
        knowledge_ca_file=str(ROOT / "assets/erp/observed-public-cert.pem"),
    )
    reader = DataLabKnowledge(s, transport=httpx.MockTransport(send))
    r = asyncio.run(reader.search("订单字段", 5))
    assert r["mode"] == "REFERENCE_ONLY" and r["approvedForBusinessDecision"] is False
    assert len(r["hits"]) == 1 and r["filteredCount"] == 2
    h = r["hits"][0]
    assert h["sourceSha256"] == "a" * 64 and h["contentHash"] != h["sourceSha256"]
    assert h["sourceRef"]["contentHash"] == h["contentHash"]
    assert seen[0].method == "POST" and seen[0].url.path == "/data-lab/knowledge/search"
    assert "synthetic-test-key" not in str(r)


def test_limits_auth_rate_limit_and_no_scope_bypass(seeded):
    def send(req):
        return httpx.Response(429, json={}, headers={"Retry-After": "5"})

    reader = DataLabKnowledge(
        seeded.settings.model_copy(
            update={
                "knowledge_api_key": __import__("pydantic").SecretStr("test"),
                "knowledge_ca_file": str(ROOT / "assets/erp/observed-public-cert.pem"),
            }
        ),
        transport=httpx.MockTransport(send),
    )
    with pytest.raises(HubError, match="KNOWLEDGE_RATE_LIMIT"):
        asyncio.run(reader.search("订单字段", 5))
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    assert (
        client.post("/knowledge/search", json={"query": "ab", "limit": 5, "role": "teacher"}).status_code
        == 400
    )
    assert client.post("/knowledge/search", json={"query": "a", "limit": 5}).status_code == 400
    noauth = __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(
        __import__("commerce_hub.entrypoints.api.app", fromlist=["create_app"]).create_app(container=c)
    )
    assert noauth.post("/knowledge/search", json={"query": "订单字段"}).status_code == 401


@pytest.mark.parametrize("title", ["教师答案", "订单算例", "gold answer"])
def test_reference_filter_checks_displayed_title(title, seeded):
    def send(req):
        return httpx.Response(200, json={"hits": [hit(title=title, text="普通课程材料")]})

    reader = DataLabKnowledge(seeded.settings, transport=httpx.MockTransport(send))
    assert asyncio.run(reader.search("订单字段", 5))["hits"] == []
