from collections import Counter
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from commerce_hub.bootstrap.container import Container
from commerce_hub.entrypoints.api.app import create_app
from tests.integration.test_api_reports import client_for
from tests.integration.test_assistant_documents import components, packet


class PageIds(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for key, value in attrs if key == "id")


def test_module_pages_use_authenticated_shared_workspace(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    raw = TestClient(create_app(c), base_url=c.settings.allowed_origin)
    client = client_for(c)
    pages = {
        "/workbench/operations?agent=supply": "operations",
        "/workbench/operations?agent=service": "operations",
        "/workbench/business-forms": "forms",
        "/workbench/knowledge": "knowledge",
    }
    for url, panel in pages.items():
        assert raw.get(url, follow_redirects=False).status_code == 303
        response = client.get(url)
        assert response.status_code == 200
        assert 'class="hub-shell"' in response.text
        assert f'data-agent="{panel}"' in response.text
        assert 'id="assistant-panel"' in response.text
        parser = PageIds()
        parser.feed(response.text)
        assert not [key for key, count in Counter(parser.ids).items() if count > 1]


def test_company_search_respects_roles_and_verifies_source(seeded):
    publisher, _ = components(seeded)
    publisher.publish(seeded.scope, packet(sourceFilename="员工制度.md"))
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    client = client_for(c)
    result = client.post("/assistant/documents/search", json={"question": "员工年假"})
    assert result.status_code == 200
    data = result.json()
    assert data["status"] == "ANSWERED"
    assert data["usage"]["realProviderSends"] == 0
    assert "SECRET-SALARY" not in result.text
    evidence = client.get(data["evidence"][0]["url"])
    assert evidence.status_code == 200
    assert "员工年假" in evidence.json()["text"]
    restricted = client.post("/assistant/documents/search", json={"question": "薪酬"})
    assert restricted.json()["evidence"] == []
    assert "SECRET-SALARY" not in restricted.text


def test_company_search_requires_session_csrf_and_nonempty_question(seeded):
    c = Container(seeded.settings, db=seeded.db, store=seeded.store)
    raw = TestClient(create_app(c), base_url=c.settings.allowed_origin)
    assert raw.post("/assistant/documents/search", json={"question": "年假"}).status_code == 401
    client = client_for(c)
    assert client.post("/assistant/documents/search", json={"question": "  "}).status_code == 400
    client.headers.pop("X-CSRF-Token")
    assert client.post("/assistant/documents/search", json={"question": "年假"}).status_code == 403
