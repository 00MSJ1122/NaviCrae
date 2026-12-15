import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, insert, update, delete
from .database import dumps, environment


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


class ErpError(Exception):
    def __init__(self, code, message, status=400, details=None):
        self.code, self.message, self.status, self.details = code, message, status, details
        super().__init__(message)


def require(condition, message, code='BUSINESS_VALIDATION_FAILED', status=409):
    if not condition:
        raise ErpError(code, message, status)


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 210000).hex()


def valid_password(password, expected):
    return hmac.compare_digest(password_hash(password, expected.split(':')[0]), expected)


class Security:
    def __init__(self, db):
        self.db = db

    def bootstrap(self):
        cfg = environment()
        with self.db.transaction() as c:
            if c.execute(select(self.db.accounts.c.id).limit(1)).first():
                return
            secret = cfg.get('ERP_ADMIN_PASSWORD', '')
            require(len(secret) >= 12, '必须配置至少12位的新管理员密码')
            for name, perms in [('administrator', ['*']), ('reader', ['*:read']),
                                ('operator', ['*:read', '*:write', '*:action:*'])]:
                c.execute(insert(self.db.roles).values(name=name, data=dumps({'permissions': perms})))
            c.execute(insert(self.db.accounts).values(username=cfg.get('ERP_ADMIN_USER', 'admin'),
                password_hash=password_hash(secret), data=dumps({'name': '系统管理员', 'role_id': 1,
                    'enabled': True, 'scope': None, 'tenant_id': 1, 'department': '系统管理', 'created_at': now()})))

    def account(self, c, aid):
        row = c.execute(select(self.db.accounts).where(self.db.accounts.c.id == aid)).mappings().first()
        require(row is not None, '账号不存在', 'UNAUTHORIZED', 401)
        data = json.loads(row['data'])
        role = c.execute(select(self.db.roles).where(self.db.roles.c.id == data['role_id'])).mappings().first()
        require(role is not None, '角色不存在', 'UNAUTHORIZED', 401)
        return {'id': row['id'], 'username': row['username'], **data,
                'role': role['name'], 'role_name': role['name'], 'permissions': json.loads(role['data'])['permissions']}

    def login(self, c, username, password):
        row = c.execute(select(self.db.accounts).where(self.db.accounts.c.username == username)).mappings().first()
        if not row or not valid_password(password, row['password_hash']):
            raise ErpError('UNAUTHORIZED', '账号或密码错误', 401)
        actor = self.account(c, row['id'])
        require(actor.get('enabled'), '账号已停用', 'UNAUTHORIZED', 401)
        return self.issue(c, actor)

    def issue(self, c, actor):
        tokens = {}
        for kind, hours in [('access_token', 2), ('refresh_token', 24 * 7)]:
            token = secrets.token_urlsafe(36)
            c.execute(insert(self.db.sessions).values(token_hash=hashlib.sha256(token.encode()).hexdigest(),
                account_id=actor['id'], kind=kind, expires_at=(datetime.now(timezone.utc)+timedelta(hours=hours)).isoformat()))
            tokens[kind] = token
        return {'code': 0, 'message': 'success', 'data': {**tokens, 'expires_in': 7200, 'user': actor}}

    def authenticate(self, c, token, refresh=False):
        row = c.execute(select(self.db.sessions).where(
            self.db.sessions.c.token_hash == hashlib.sha256(token.encode()).hexdigest())).mappings().first()
        require(row and row['kind'] == ('refresh_token' if refresh else 'access_token')
                and datetime.fromisoformat(row['expires_at']) > datetime.now(timezone.utc), '登录已失效', 'UNAUTHORIZED', 401)
        actor = self.account(c, row['account_id'])
        require(actor.get('enabled'), '账号已停用', 'UNAUTHORIZED', 401)
        return actor

    def permit(self, actor, resource, method='GET', action=None):
        perms = actor['permissions']
        suffix = 'read' if method == 'GET' else 'action:'+action if action else 'write'
        candidates = {'*', '*:'+suffix, resource+':'+suffix}
        if action:
            candidates |= {'*:action:*', resource+':action:*'}
        require(bool(set(perms) & candidates), '权限不足', 'FORBIDDEN', 403)

    def manage(self, c, actor, group, body, rid=None):
        require(actor['id'] == 1 and actor['role'] == 'administrator', '仅系统管理员可维护账号权限', 'FORBIDDEN', 403)
        t = self.db.accounts if group == 'accounts' else self.db.roles
        if body is None:
            rows = c.execute(select(t).order_by(t.c.id)).mappings().all()
            return {'items': [self.account(c, r['id']) if group == 'accounts' else
                    {'id': r['id'], 'name': r['name'], **json.loads(r['data'])} for r in rows], 'total': len(rows)}
        old = c.execute(select(t).where(t.c.id == rid)).mappings().first() if rid else None
        require(not rid or old, '记录不存在', 'NOT_FOUND', 404)
        data = json.loads(old['data']) if old else {}
        if group == 'accounts':
            require(rid != 1 or body.get('enabled', True) and body.get('role_id', 1) == 1,
                    '不能停用或降权系统管理员')
            password = body.get('password')
            require(old or password and len(password) >= 12, '新账号须设置至少12位密码')
            if password is not None:
                require(len(password) >= 12, '密码至少12位')
            data.update({k: v for k, v in body.items() if k not in {'username', 'password'}})
            data.setdefault('enabled', True)
            data.setdefault('scope', None)
            data.setdefault('tenant_id', 1)
            require(c.execute(select(self.db.roles.c.id).where(self.db.roles.c.id == data.get('role_id'))).first(), '角色不存在')
            values = {'username': body.get('username', old['username'] if old else ''), 'data': dumps(data)}
            if password:
                values['password_hash'] = password_hash(password)
        else:
            require(rid != 1 or body.get('permissions', ['*']) == ['*'], '不能修改管理员权限')
            data.update({'permissions': body.get('permissions', data.get('permissions', []))})
            values = {'name': body.get('name', old['name'] if old else ''), 'data': dumps(data)}
        if old:
            c.execute(update(t).where(t.c.id == rid).values(**values))
            if group == 'accounts':
                c.execute(delete(self.db.sessions).where(self.db.sessions.c.account_id == rid))
            else:
                for account in c.execute(select(self.db.accounts)).mappings():
                    if json.loads(account['data'])['role_id'] == rid:
                        c.execute(delete(self.db.sessions).where(self.db.sessions.c.account_id == account['id']))
        else:
            rid = c.execute(insert(t).values(**values)).inserted_primary_key[0]
        return self.account(c, rid) if group == 'accounts' else {'id': rid, **values, **data}
