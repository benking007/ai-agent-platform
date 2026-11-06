"""Durable first-party codes, PKCE and account invalidation boundaries."""
import base64
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import hashlib
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app import config
from app.auth import create_token
from app.data_platform_sso import router
from app.db import get_conn, init_db

SECRET = 'test-only-data-platform-client-secret-strong'
CALLBACK = 'https://api.example.test/console-api/callback'
VERIFIER = 'v' * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip('=')


@pytest.fixture
def client():
    with tempfile.TemporaryDirectory() as folder, patch.multiple(config,
        DB_ENGINE='sqlite', DB_PATH=str(Path(folder) / 'test.db'),
        JWT_SECRET='test-only-data-platform-jwt-secret-strong',
        DATA_PLATFORM_CLIENT_ID='api-docs', DATA_PLATFORM_CLIENT_SECRET=SECRET,
        DATA_PLATFORM_REDIRECT_URI=CALLBACK):
        init_db()
        with get_conn() as conn:
            conn.execute("INSERT INTO user (username,password_hash,email) VALUES(?,?,?)", ('developer','unused','test@example.test'))
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as value:
            yield value


def authorization(client, **updates):
    body = dict(client_id='api-docs',redirect_uri=CALLBACK,state='s'*48,
                code_challenge=CHALLENGE,code_challenge_method='S256')
    body.update(updates)
    return client.post('/api/auth/data-platform/authorize',json=body,
                       headers={'Authorization': 'Bearer '+create_token(1,'developer')})


def exchange(client, redirect, **updates):
    from urllib.parse import urlsplit,parse_qs
    code = parse_qs(urlsplit(redirect).query)['code'][0]
    body = dict(client_id='api-docs',redirect_uri=CALLBACK,code=code,code_verifier=VERIFIER)
    body.update(updates)
    return client.post('/api/auth/data-platform/exchange',json=body,
                       headers={'X-Data-Platform-Secret':SECRET})


def test_readiness_checks_client_secret_callback_and_real_schema(client):
    endpoint = '/api/auth/data-platform/readiness'
    params = {'client_id': 'api-docs', 'redirect_uri': CALLBACK}
    assert client.get(endpoint, params=params).status_code == 401
    headers = {'X-Data-Platform-Secret': SECRET}
    assert client.get(endpoint, params={**params, 'redirect_uri': 'https://bad.example'}, headers=headers).status_code == 400
    result = client.get(endpoint, params=params, headers=headers)
    assert result.status_code == 200
    assert result.json()['service'] == 'data-platform-sso'


def test_code_is_one_time_and_contains_no_user_token(client):
    grant = authorization(client)
    assert grant.status_code == 200, grant.text
    assert grant.headers['cache-control'] == 'no-store'
    redirect = grant.json()['redirect_url']
    assert 'token=' not in redirect and 'test@example.test' not in redirect
    with get_conn() as conn:
        stored = conn.execute('SELECT * FROM data_platform_authorization_code').fetchone()
        assert stored['code_hash'] not in redirect
    result = exchange(client,redirect)
    assert result.status_code == 200, result.text
    assert result.json()['sub'] == '1'
    assert result.json()['email'] == 'test@example.test'
    assert 'token' not in result.json()
    assert exchange(client,redirect).status_code == 400


def test_redirect_client_and_proof_are_bound(client):
    assert authorization(client,redirect_uri='https://evil.example/callback').status_code == 400
    assert authorization(client,client_id='other').status_code == 400
    grant=authorization(client).json()['redirect_url']
    assert exchange(client,grant,code_verifier='b'*64).status_code == 400
    assert exchange(client,grant,redirect_uri=CALLBACK+'/other').status_code == 400
    assert exchange(client,grant).status_code == 200


def test_expired_disabled_and_revoked_accounts_cannot_exchange(client):
    for field,value in [('expires_at',int(time.time())-1),('enabled',0),('token_version',1)]:
        grant=authorization(client).json()['redirect_url']
        with get_conn() as conn:
            if field=='expires_at':
                conn.execute('UPDATE data_platform_authorization_code SET expires_at=?',(value,))
            else:
                conn.execute(f'UPDATE user SET {field}=? WHERE id=1',(value,))
        assert exchange(client,grant).status_code == 400
        with get_conn() as conn:
            conn.execute('UPDATE user SET enabled=1,token_version=0 WHERE id=1')


def test_service_auth_required_and_parallel_exchange_has_one_winner(client):
    grant=authorization(client).json()['redirect_url']
    from urllib.parse import urlsplit,parse_qs
    body=dict(client_id='api-docs',redirect_uri=CALLBACK,
              code=parse_qs(urlsplit(grant).query)['code'][0],code_verifier=VERIFIER)
    assert client.post('/api/auth/data-platform/exchange',json=body).status_code==401
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses=list(pool.map(lambda _:exchange(client,grant).status_code,range(2)))
    assert sorted(statuses)==[200,400]


def test_authorization_limit_is_account_scoped(client):
    for _ in range(20):
        assert authorization(client).status_code == 200
    assert authorization(client).status_code == 429
    with patch.object(config,'DATA_PLATFORM_CLIENT_SECRET',''):
        assert authorization(client).status_code == 501


def test_code_expiring_while_waiting_for_account_lock_is_rejected(client):
    from app import data_platform_sso as sso
    original = sso.transaction_scope
    with patch.object(sso.time, 'time', return_value=1000) as clock:
        grant = authorization(client).json()['redirect_url']

        class DelayedAccount:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, params=()):
                result = self.conn.execute(sql, params)
                if sql.startswith('SELECT id,username,display_name,email'):
                    clock.return_value = 1200
                return result

        @contextmanager
        def delayed_transaction():
            with original() as conn:
                yield DelayedAccount(conn)

        with patch.object(sso, 'transaction_scope', delayed_transaction):
            assert exchange(client, grant).status_code == 400
    with get_conn() as conn:
        assert conn.execute('SELECT consumed_at FROM data_platform_authorization_code').fetchone()[0] is None
