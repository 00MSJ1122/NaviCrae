import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from sqlalchemy import select
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import new_id, utcnow
from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor, AuthSession


def is_workspace_admin(actor):
    """ADMIN grants every action role inside the actor's authorized workspace."""
    return bool(actor and actor.enabled and "ADMIN" in actor.roles)


def has_role(actor, role):
    return bool(actor and actor.enabled and (is_workspace_admin(actor) or role in actor.roles))


def has_roles(actor, required_roles):
    return bool(actor and actor.enabled and (is_workspace_admin(actor) or set(required_roles) <= set(actor.roles)))


def hash_password(password, *, minimum_length=8):
    if len(password) < minimum_length or len(password) > 512:
        raise ValueError(f"password length must be {minimum_length}..512")
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + salt.hex() + "$" + key.hex()


def verify_password(password, encoded):
    try:
        name, n, r, p, salt, key = encoded.split("$")
        if name != "scrypt" or (int(n), int(r), int(p)) != (16384, 8, 1) or len(password) > 512:
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(got, bytes.fromhex(key))
    except (TypeError, ValueError):
        return False


DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class SessionLogin:
    token: str = field(repr=False)
    csrf_token: str = field(repr=False)
    scope: AuthorizedScope


class AuthService:
    def __init__(self, db):
        self.db = db

    def login(self, username, password):
        with self.db.uow() as s:
            actor = s.scalar(select(Actor).where(Actor.username == username))
            valid = verify_password(password, actor.password_hash if actor else DUMMY_HASH)
            if not actor or not actor.enabled or not actor.store_ids or not valid:
                raise HubError("INVALID_CREDENTIALS", 401)
            token = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            scope = self._scope(actor)
            s.add(
                AuthSession(
                    id=new_id(),
                    session_token_hash=token_hash(token),
                    actor_id=actor.id,
                    issued_auth_epoch=actor.auth_epoch,
                    csrf_token=csrf,
                    expires_at=utcnow() + timedelta(hours=2),
                )
            )
            return SessionLogin(token, csrf, scope)

    def _scope(self, actor):
        return AuthorizedScope(
            actor.id, actor.tenant_id, actor.environment, tuple(sorted(actor.store_ids)), actor.auth_epoch
        )

    def resolve_session(self, token):
        if not token or len(token) > 256:
            raise HubError("SESSION_REQUIRED", 401)
        with self.db.uow() as s:
            row = s.scalar(select(AuthSession).where(AuthSession.session_token_hash == token_hash(token)))
            if not row or row.revoked_at or row.expires_at <= utcnow():
                raise HubError("SESSION_REQUIRED", 401)
            actor = s.get(Actor, row.actor_id)
            if (
                not actor
                or not actor.enabled
                or not actor.store_ids
                or actor.auth_epoch != row.issued_auth_epoch
            ):
                raise HubError("SESSION_REVOKED", 401)
            return self._scope(actor), row.csrf_token

    def resolve_scope(self, token):
        return self.resolve_session(token)[0]

    def logout(self, token):
        with self.db.uow() as s:
            row = s.scalar(
                select(AuthSession)
                .where(AuthSession.session_token_hash == token_hash(token))
                .with_for_update()
            )
            if row:
                row.revoked_at = utcnow()


class CurrentAccess:
    def __init__(self, db):
        self.db = db

    def check(self, binding, session=None):
        scope = binding.get("scope", binding)
        if session is None:
            with self.db.uow() as s:
                return self.check(scope, s)
        actor = session.scalar(select(Actor).where(Actor.id == scope["actorId"]).with_for_update())
        if (
            not actor
            or not actor.enabled
            or actor.auth_epoch != scope["authorizationEpoch"]
            or actor.tenant_id != scope["tenantId"]
            or actor.environment != scope["environment"]
            or not set(scope["storeIds"]) <= set(actor.store_ids)
        ):
            raise HubError("ACCESS_REVOKED", 403)
        return None
