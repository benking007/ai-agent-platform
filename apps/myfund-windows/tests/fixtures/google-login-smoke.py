"""Local HTTP integration fixture. Fake Google only; no real accounts or OAuth."""
import argparse
import os
import sys
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--service-dir', required=True)
parser.add_argument('--port', type=int, default=5183)
args = parser.parse_args()
sys.path.insert(0, str(Path(args.service_dir).resolve()))
with tempfile.TemporaryDirectory(prefix='myfund-google-http-smoke-') as directory:
    os.environ.update(DB_ENGINE='sqlite', DB_PATH=str(Path(directory) / 'test.db'),
                      JWT_SECRET='test-only-google-smoke-key-at-least-32-bytes',
                      GOOGLE_CLIENT_ID='fixture-only', GOOGLE_CLIENT_SECRET='fixture-only',
                      MYFUND_PUBLIC_BASE_URL='https://myfund.work', MYFUND_SCHEDULER_ENABLED='0')
    from fastapi import FastAPI
    import httpx
    import uvicorn
    from app import auth
    from app.db import init_db

    class FakeGoogle:
        def __init__(self, **_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): pass
        async def post(self, *_args, **_kwargs):
            return httpx.Response(200, json={'access_token': 'fixture-google-only'}, request=httpx.Request('POST', 'https://fixture.invalid/'))
        async def get(self, *_args, **_kwargs):
            return httpx.Response(200, json={'sub': 'fixture-desktop-google', 'email': 'desktop-smoke@example.invalid', 'email_verified': True}, request=httpx.Request('GET', 'https://fixture.invalid/'))

    auth.httpx.AsyncClient = FakeGoogle
    init_db()
    app = FastAPI()
    app.include_router(auth.router, prefix='/api')
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False, log_level='warning')
