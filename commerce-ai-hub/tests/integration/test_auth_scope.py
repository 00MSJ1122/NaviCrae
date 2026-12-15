import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import AuthService, CurrentAccess
from commerce_hub.infrastructure.mysql import Actor, AuthSession
from commerce_hub.entrypoints.api.auth import build_auth_router
from commerce_hub.bootstrap.settings import Settings


def test_password_and_cookie_are_not_persisted(actors):
    auth = AuthService(actors)
    login = auth.login("support-a", "synthetic-test-password")
    with actors.uow() as s:
        row = s.scalar(select(AuthSession))
        actor = s.get(Actor, "DEMO_A")
        assert row.session_token_hash != login.token
        assert "synthetic-test-password" not in actor.password_hash
    assert auth.resolve_scope(login.token).actor_id == "DEMO_A"
    with pytest.raises(HubError) as e:
        auth.login("support-a", "wrong")
    assert e.value.status == 401


def test_logout_not_worker_revoke_but_auth_epoch_is(actors):
    auth = AuthService(actors)
    login = auth.login("support-a", "synthetic-test-password")
    scope = auth.resolve_scope(login.token)
    auth.logout(login.token)
    with pytest.raises(HubError):
        auth.resolve_scope(login.token)
    CurrentAccess(actors).check(scope.to_wire())
    with actors.uow() as s:
        s.get(Actor, "DEMO_A").auth_epoch += 1
    with pytest.raises(HubError) as e:
        CurrentAccess(actors).check(scope.to_wire())
    assert e.value.status == 403


def test_cross_store_denied_without_expanding_scope(actors):
    auth = AuthService(actors)
    scope = auth.resolve_scope(auth.login("support-a", "synthetic-test-password").token)
    with pytest.raises(HubError) as e:
        scope.require_store("SX")
    assert e.value.status == 403
    assert scope.store_ids == ("SA",)


def test_http_auth_origin_csrf_and_extra_fields(actors):
    settings = Settings()
    app = FastAPI()
    app.include_router(build_auth_router(AuthService(actors), settings))
    with TestClient(app, base_url=settings.allowed_origin) as client:
        body = {"username": "support-a", "password": "synthetic-test-password"}
        assert (
            client.post("/auth/login", json=body, headers={"Origin": "https://evil.invalid"}).status_code
            == 403
        )
        reply = client.post("/auth/login", json=body, headers={"Origin": settings.allowed_origin})
        assert reply.status_code == 200
        assert "httponly" in reply.headers["set-cookie"].lower()
        csrf = reply.json()["csrfToken"]
        assert (
            client.post("/auth/logout", json={}, headers={"Origin": settings.allowed_origin}).status_code
            == 403
        )
        assert (
            client.post(
                "/auth/logout", json={}, headers={"Origin": settings.allowed_origin, "X-CSRF-Token": csrf}
            ).status_code
            == 200
        )
        assert client.get("/auth/session").status_code == 401
