import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app import auth
from app.db import init_db, get_conn
from app.desktop_oauth import DesktopOAuthFlows, FlowError

VERIFIER = 'desktop-verifier-' + 'a' * 40
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip('=')


class DesktopFlowTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.flows = DesktopOAuthFlows(clock=lambda: self.now, capacity=2)

    def test_proof_required_and_result_consumed_once(self):
        fid = self.flows.create(CHALLENGE)
        self.flows.authorize(fid, 'state'); self.flows.claim(fid, 'state')
        self.flows.finish(fid, result={'token': 'secret'})
        with self.assertRaises(FlowError): self.flows.poll(fid, 'x' * 43)
        self.assertEqual(self.flows.poll(fid, VERIFIER)['session']['token'], 'secret')
        with self.assertRaises(FlowError): self.flows.poll(fid, VERIFIER)

    def test_pending_exposes_no_identity_or_proof(self):
        fid = self.flows.create(CHALLENGE)
        self.assertEqual(self.flows.poll(fid, VERIFIER), {'status': 'pending'})

    def test_expiry_capacity_and_completed_result_ttl(self):
        a = self.flows.create(CHALLENGE); self.flows.create(CHALLENGE)
        with self.assertRaises(FlowError): self.flows.create(CHALLENGE)
        self.flows.authorize(a, 's'); self.flows.claim(a, 's'); self.flows.finish(a, result={})
        self.now += 61
        with self.assertRaises(FlowError): self.flows.poll(a, VERIFIER)
        self.flows.create(CHALLENGE)
        self.now += 600
        self.assertTrue(self.flows.create(CHALLENGE))

    def test_cancel_requires_proof_and_invalidates_callback(self):
        a = self.flows.create(CHALLENGE); self.flows.authorize(a, 's')
        with self.assertRaises(FlowError): self.flows.cancel(a, 'b' * 43)
        self.flows.cancel(a, VERIFIER)
        with self.assertRaises(FlowError): self.flows.claim(a, 's')

    def test_reopened_authorization_invalidates_old_state_and_cannot_overwrite_result(self):
        a = self.flows.create(CHALLENGE); self.flows.authorize(a, 'old'); self.flows.authorize(a, 'new')
        with self.assertRaises(FlowError): self.flows.claim(a, 'old')
        self.flows.claim(a, 'new'); self.flows.finish(a, error='cancelled')
        with self.assertRaises(FlowError): self.flows.finish(a, result={'token': 'bad'})
        self.assertEqual(self.flows.poll(a, VERIFIER), {'status': 'error', 'error': 'cancelled'})


class DesktopOAuthApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='myfund-google-test-')
        self.addCleanup(self.temp.cleanup)
        for key, value in {'DB_ENGINE': 'sqlite', 'DB_PATH': str(Path(self.temp.name) / 'test.db'),
                           'MYFUND_PUBLIC_BASE_URL': 'https://myfund.work', 'GOOGLE_CLIENT_ID': 'test',
                           'GOOGLE_CLIENT_SECRET': 'test', 'JWT_SECRET': 'test-only-desktop-oauth-key-at-least-32-bytes'}.items():
            self.enterContext(patch.object(auth.config, key, value))
        self.flows = DesktopOAuthFlows()
        self.enterContext(patch.object(auth, 'desktop_oauth_flows', self.flows))
        auth._oauth_state_store.clear(); auth._oauth_code_store.clear(); auth._google_bind_store.clear()
        init_db()
        app = FastAPI(); app.include_router(auth.router, prefix='/api')
        self.client = TestClient(app)
        self.email = 'google-test@example.invalid'
        owner = self
        class GoogleProvider:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *_args): pass
            async def post(self, *_args, **_kwargs):
                if getattr(owner, 'provider_error', False): raise RuntimeError('test-only upstream failure')
                return httpx.Response(200, json={'access_token': 'test-google'}, request=httpx.Request('POST', 'https://test.invalid/'))
            async def get(self, *_args, **_kwargs):
                if getattr(owner, 'cancel_during_google', None): owner.flows.cancel(owner.cancel_during_google, VERIFIER)
                return httpx.Response(200, json=getattr(owner, 'profile', {'sub': 'test-google-sub', 'email': owner.email, 'email_verified': True}), request=httpx.Request('GET', 'https://test.invalid/'))
        self.enterContext(patch.object(auth.httpx, 'AsyncClient', GoogleProvider))

    def start(self):
        response = self.client.post('/api/auth/oauth/google/desktop/start', json={'code_challenge': CHALLENGE})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        response = self.client.get(urlparse(data['authorize_url']).path + '?' + urlparse(data['authorize_url']).query, follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        state = parse_qs(urlparse(response.headers['location']).query)['state'][0]
        return data['flow_id'], state

    def poll(self, fid, verifier=VERIFIER):
        return self.client.post('/api/auth/oauth/google/desktop/poll', json={'flow_id': fid, 'code_verifier': verifier})

    def test_new_account_browser_callback_contains_no_token_and_only_originating_app_can_claim(self):
        fid, state = self.start()
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test-code'}, follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(r.headers['location'], 'https://myfund.work/oauth/google/desktop/complete?result=complete')
        self.assertNotIn('token', r.headers['location']); self.assertEqual(r.headers['cache-control'], 'no-store')
        self.assertEqual(self.poll(fid, 'b' * 43).status_code, 400)
        result = self.poll(fid); self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'complete'); self.assertTrue(result.json()['session']['token'])
        self.assertEqual(self.poll(fid).status_code, 400)

    def test_google_denial_and_client_cancellation(self):
        fid, state = self.start()
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'error': 'access_denied'}, follow_redirects=False)
        self.assertEqual(r.status_code, 303); self.assertEqual(self.poll(fid).json()['error'], 'cancelled')
        fid, state = self.start()
        self.client.post('/api/auth/oauth/google/desktop/cancel', json={'flow_id': fid, 'code_verifier': VERIFIER})
        self.assertEqual(self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False).status_code, 400)
        with get_conn() as c: self.assertIsNone(c.execute('SELECT id FROM user WHERE email=?', (self.email,)).fetchone())

    def test_existing_email_binding_uses_password_and_does_not_log_browser_in(self):
        with get_conn() as c:
            c.execute('INSERT INTO user (username,password_hash,email) VALUES (?,?,?)', ('existing', auth.hash_password('TestPassword123'), self.email))
        fid, state = self.start()
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        self.assertEqual(r.status_code, 307, r.text)
        token = parse_qs(urlparse(r.headers['location']).query)['token'][0]
        bad = self.client.post('/api/auth/oauth/google/bind', json={'bind_token': token, 'password': 'wrong'})
        self.assertEqual(bad.status_code, 401); self.assertEqual(self.poll(fid).json(), {'status': 'pending'})
        good = self.client.post('/api/auth/oauth/google/bind', json={'bind_token': token, 'password': 'TestPassword123'})
        self.assertEqual(good.json(), {'desktop_complete': True})
        self.assertEqual(self.poll(fid).json()['session']['username'], 'existing')
        self.assertEqual(self.client.post('/api/auth/oauth/google/bind', json={'bind_token': token, 'password': 'TestPassword123'}).status_code, 400)

    def test_web_google_login_still_uses_existing_code_exchange(self):
        r = self.client.get('/api/auth/oauth/google', follow_redirects=False)
        state = parse_qs(urlparse(r.headers['location']).query)['state'][0]
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        code = parse_qs(urlparse(r.headers['location']).query)['code'][0]
        result = self.client.post('/api/auth/oauth/google/exchange', json={'code': code})
        self.assertEqual(result.status_code, 200); self.assertTrue(result.json()['token'])
        self.assertEqual(self.client.post('/api/auth/oauth/google/exchange', json={'code': code}).status_code, 400)

    def test_disabled_google_account_cannot_sign_in(self):
        with get_conn() as c:
            c.execute('INSERT INTO user (username,password_hash,email,google_sub,enabled) VALUES (?,?,?,?,?)', ('disabled', '!no-password!', self.email, 'test-google-sub', 0))
        fid, state = self.start()
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        self.assertEqual(r.status_code, 303); self.assertEqual(self.poll(fid).json()['error'], 'account_disabled')

    def test_unsupported_google_config_invalid_challenge_and_state(self):
        self.assertEqual(self.client.post('/api/auth/oauth/google/desktop/start', json={'code_challenge': 'bad'}).status_code, 422)
        with patch.object(auth.config, 'GOOGLE_CLIENT_SECRET', ''):
            self.assertEqual(self.client.post('/api/auth/oauth/google/desktop/start', json={'code_challenge': CHALLENGE}).status_code, 501)
        self.assertEqual(self.client.get('/api/auth/oauth/google/callback', params={'state': 'fake', 'code': 'test'}, follow_redirects=False).status_code, 400)

    def test_upstream_failure_is_reported_to_client_without_waiting_for_timeout(self):
        self.provider_error = True
        fid, state = self.start()
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.poll(fid).json(), {'status': 'error', 'error': 'upstream_failed'})

    def test_unverified_and_missing_identity_never_create_accounts(self):
        for profile, error in [({'sub': 'test', 'email': self.email, 'email_verified': False}, 'email_unverified'),
                               ({'email': self.email, 'email_verified': True}, 'invalid_identity'),
                               ({'sub': 'test', 'email_verified': True}, 'invalid_identity')]:
            with self.subTest(profile=profile):
                self.profile = profile
                fid, state = self.start()
                r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
                self.assertEqual(r.status_code, 303)
                self.assertEqual(self.poll(fid).json()['error'], error)
                with get_conn() as c: self.assertIsNone(c.execute('SELECT id FROM user WHERE email=?', (self.email,)).fetchone())

    def test_cancel_during_provider_request_prevents_account_creation(self):
        fid, state = self.start(); self.cancel_during_google = fid
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        self.assertEqual(r.status_code, 400)
        with get_conn() as c: self.assertIsNone(c.execute('SELECT id FROM user WHERE email=?', (self.email,)).fetchone())

    def test_existing_google_user_and_web_password_binding_remain_supported(self):
        with get_conn() as c:
            c.execute('INSERT INTO user (username,password_hash,email,google_sub) VALUES (?,?,?,?)',
                      ('linked', '!no-password!', self.email, 'test-google-sub'))
        fid, state = self.start()
        self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        self.assertEqual(self.poll(fid).json()['session']['username'], 'linked')
        with get_conn() as c:
            c.execute('UPDATE user SET google_sub=NULL, password_hash=? WHERE email=?', (auth.hash_password('TestPassword123'), self.email))
        r = self.client.get('/api/auth/oauth/google', follow_redirects=False)
        state = parse_qs(urlparse(r.headers['location']).query)['state'][0]
        r = self.client.get('/api/auth/oauth/google/callback', params={'state': state, 'code': 'test'}, follow_redirects=False)
        bind_token = parse_qs(urlparse(r.headers['location']).query)['token'][0]
        result = self.client.post('/api/auth/oauth/google/bind', json={'bind_token': bind_token, 'password': 'TestPassword123'})
        self.assertTrue(result.json()['token']); self.assertNotIn('desktop_complete', result.json())
