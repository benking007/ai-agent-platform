"""Isolated real-process qualification rig; never a serving entrypoint.

Provider content/usage is synthetic. Product HTTP, SQL, native Pi, mTLS,
Gateway tools, Control ownership, replay and points accounting are real.
"""
from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import platform
import time
import uuid

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import config
from app.db import get_conn, init_db
from app.mybot_harness_binding import clear_schema_cache
from app.mybot_turn_schema import turn_schema
from invstbot_api.harness.client import HarnessClient, HarnessEndpoint
from invstbot_api.harness.tokens import PlatformTokenIssuer, SigningKey
from test_harness_process_e2e import material, _public, SyntheticProvider


def _bind(env, name):
    os.environ.update(env)
    config.DB_ENGINE, config.DB_PATH = 'sqlite', env['DB_PATH']
    config.UPLOAD_DIR = env['UPLOAD_DIR']
    config.JWT_SECRET = env['JWT_SECRET']
    config.KEY_ENC_KEY = env['MYFUND_KEY_ENC_KEY']
    target = os.open(str(Path(env['LAB_ROOT']) / (name + '.log')), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(target, 1); os.dup2(target, 2); os.close(target)
    clear_schema_cache()


def _mark(env, event, **values):
    line = json.dumps({'event': event, 'at': time.time(), **values}, separators=(',', ':')).encode() + b'\n'
    fd = os.open(str(Path(env['LAB_ROOT']) / 'provider-events.jsonl'), os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try: os.write(fd, line)
    finally: os.close(fd)


class LabProvider(SyntheticProvider):
    async def stream(self, claims, model, request, timeout):
        _mark(os.environ, 'sent', run_id=claims['run_id'], execution_id=claims['execution_id'])
        with get_conn() as conn:
            message = conn.execute('SELECT user_message FROM mybot_run WHERE id=?', (int(claims['run_id']),)).fetchone()[0]
        if '[lab-hold]' in message:
            yield json.dumps({'id': 'lab-hold', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'synthetic',
                'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': '正在执行隔离测试。'}, 'finish_reason': None}]}, ensure_ascii=False)
            await asyncio.sleep(90)
            yield '[DONE]'
            return
        # Keep enough overlap to measure actual concurrent roots and SSE readers.
        await asyncio.sleep(.12)
        # Script a fresh clock lookup for EACH actual user turn. Native keeps
        # its real full history; only fixture decisions ignore prior tool calls.
        start = max((i for i, item in enumerate(request['messages']) if item['role'] == 'user' and message in str(item['content'])), default=0)
        decisions = {**request, 'messages': request['messages'][start:]}
        async for line in super().stream(claims, model, decisions, timeout):
            yield line


def _gateway(env):
    _bind(env, 'gateway')
    from invstbot_api.gateway import MutualTLSProtocol, load_trust
    from invstbot_api.agent_gateway.app import create_gateway_app
    from invstbot_api.agent_gateway.store import GatewayStore
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter
    from invstbot_api.harness.security import InternalAuthenticator
    import uvicorn
    class Tools(PlatformToolAdapter):
        async def startup(self): self.component_status = {'local_clock': 'ready'}
    app = create_gateway_app(InternalAuthenticator(load_trust(env['INVSTBOT_GATEWAY_TRUST_FILE'])), GatewayStore(), LabProvider(), Tools())
    uvicorn.run(app, host='127.0.0.1', port=int(env['LAB_GATEWAY_PORT']), http=MutualTLSProtocol, loop='asyncio', ws='none',
        proxy_headers=False, access_log=False, log_level='warning', ssl_certfile=env['INVSTBOT_GATEWAY_TLS_CERT'],
        ssl_keyfile=env['INVSTBOT_GATEWAY_TLS_KEY'], ssl_ca_certs=env['INVSTBOT_GATEWAY_TLS_CLIENT_CA'], ssl_cert_reqs=ssl.CERT_REQUIRED)


def _api(env, index):
    _bind(env, 'api-' + str(index))
    from invstbot_api.asgi import app
    from app.auth import get_current_user
    app.dependency_overrides[get_current_user] = lambda: {'id': int(env['LAB_USER_ID'])}
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=int(env['LAB_API_PORT_' + str(index)]), loop='asyncio', ws='none',
        proxy_headers=False, access_log=False, log_level='warning')


def _control(env):
    _bind(env, 'control')
    from app.control_process import ControlProcessLock
    from invstbot_api.harness.settings import HarnessSettings
    from invstbot_api.harness.worker import HarnessWorker
    from invstbot_api.harness.bootstrap import install
    async def run():
        settings = HarnessSettings.from_environment(os.environ)
        install(settings=settings)
        lock = await asyncio.to_thread(ControlProcessLock().acquire)
        worker = HarnessWorker.from_environment(settings)
        stopped = asyncio.Event(); loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT): loop.add_signal_handler(sig, stopped.set)
        watch = asyncio.create_task(lock.watch()); main = asyncio.create_task(worker.run_forever()); stop = asyncio.create_task(stopped.wait())
        ready = Path(env['LAB_ROOT']) / 'control.ready'
        ready.write_text(str(os.getpid()))
        try:
            done, _ = await asyncio.wait({watch, main, stop}, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is not stop: await task
        finally:
            for task in (watch, main, stop): task.cancel()
            await asyncio.gather(watch, main, stop, return_exceptions=True)
            await worker.aclose(); await asyncio.to_thread(lock.close)
            if ready.exists() and ready.read_text() == str(os.getpid()): ready.unlink()
    asyncio.run(run())


def _port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); return sock.getsockname()[1]


class HarnessLab:
    def __init__(self, path, monkeypatch, *, bots=4):
        self.root = Path(path); self.monkeypatch = monkeypatch
        self.runtime = Path(os.environ.get('AGIM_RUNTIME_DIR', ''))
        self.node = os.environ.get('AGIM_NODE_BIN', '/Users/a/.nvm/versions/node/v24.14.0/bin/node')
        if not (self.runtime / 'dist-runtime/runtime-service/cli.js').is_file(): raise ValueError('A built, explicit AGIM_RUNTIME_DIR is required')
        self.build = json.loads((self.runtime / 'dist-runtime/contracts/build.json').read_text())
        self.root.mkdir(exist_ok=True, parents=True)
        monkeypatch.setattr(config, 'DB_ENGINE', 'sqlite'); monkeypatch.setattr(config, 'DB_PATH', str(self.root / 'lab.db'))
        monkeypatch.setattr(config, 'UPLOAD_DIR', str(self.root / 'uploads'))
        clear_schema_cache(); init_db()
        from invstbot_api.migrate import apply_migrations
        with get_conn() as conn:
            conn.executescript(turn_schema()); apply_migrations(conn)
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES('qualification','unused')").lastrowid)
            self.bots = [int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'隔离验收',1,1)", (self.uid,)).lastrowid) for _ in range(bots)]
            from app.points import _ensure_account
            _ensure_account(conn, self.uid); conn.execute('UPDATE user_point_account SET balance=1000000 WHERE user_id=?', (self.uid,))
            conn.execute("UPDATE model SET price_per_1k_input=1000,price_per_1k_output=2000 WHERE catalog='mybot'")
        self.tls = material(self.root)
        service, execution, native = (Ed25519PrivateKey.generate() for _ in range(3))
        self.issuer = PlatformTokenIssuer(service_key=SigningKey('services', 'control', service), execution_key=SigningKey('executions', 'execution', execution))
        scopes = ['gateway:read', 'gateway:write', 'models:call', 'tools:call']
        trust = {'audience': 'gateway', 'service_issuer': 'services', 'execution_issuer': 'executions', 'services': {
            'agim-harness': {'keys': {'native': _public(native)}, 'certificate_sha256': [self.tls['native']['fingerprint']], 'scopes': scopes}}, 'execution_keys': {'execution': _public(execution)}}
        (self.root / 'trust.json').write_text(json.dumps(trust))
        ports = {name: _port() for name in ('gateway', 'native', 'api0', 'api1')}
        self.endpoint = HarnessEndpoint(f"https://127.0.0.1:{ports['native']}", self.tls['ca'], self.tls['control']['cert'], self.tls['control']['key'],
            'qualification-native', self.build['runtime_version'], self.build['build_sha'])
        self.pools = {'local': self.endpoint.__dict__}
        signing = {}
        for name, kid, private in [('service', 'control', service), ('execution', 'execution', execution), ('native', 'native', native)]:
            keypath = self.root / (name + '-signing.key')
            keypath.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())); keypath.chmod(0o600)
            if name != 'native': signing[name] = {'issuer': 'services' if name == 'service' else 'executions', 'kid': kid, 'private_key_file': str(keypath)}
        (self.root / 'signing.json').write_text(json.dumps(signing))
        self.native_config = self.root / 'native.json'
        self.native_config.write_text(json.dumps({'stateDir': str(self.root / 'native-state'), 'contractFile': str(Path(__file__).parents[3] / 'contracts/harness/v1/schema.json'),
            'host': '127.0.0.1', 'port': ports['native'], 'maxExecutions': 6, 'maxBlobBytes': 8*1024*1024,
            'gatewayOrigin': f"https://127.0.0.1:{ports['gateway']}", 'tls': {'keyFile': self.tls['native']['key'], 'certFile': self.tls['native']['cert'], 'caFile': self.tls['ca']},
            'serviceIdentity': {'issuer': 'services', 'kid': 'native', 'privateKeyFile': str(self.root / 'native-signing.key'), 'scopes': scopes},
            'trust': {'serviceIssuer': 'services', 'executionIssuer': 'executions', 'services': {'invstbot-control': {'keys': {'control': _public(service)},
                'certificate_sha256': [self.tls['control']['fingerprint']], 'scopes': ['harness:read', 'harness:write', 'harness:control']}}, 'executionKeys': {'execution': _public(execution)}}}))
        self.env = {'LAB_ROOT': str(self.root), 'LAB_USER_ID': str(self.uid), 'LAB_GATEWAY_PORT': str(ports['gateway']),
            'LAB_API_PORT_0': str(ports['api0']), 'LAB_API_PORT_1': str(ports['api1']), 'DB_ENGINE': 'sqlite', 'DB_PATH': config.DB_PATH, 'UPLOAD_DIR': config.UPLOAD_DIR,
            'JWT_SECRET': 'isolated-qualification-' + uuid.uuid4().hex, 'MYFUND_KEY_ENC_KEY': uuid.uuid4().hex, 'MYFUND_DISABLE_DOTENV': '1',
            'MYBOT_HISTORY_SUMMARY_LLM': '0', 'AGIM_SYNTHETIC_SCENARIO': 'success', 'INVSTBOT_HARNESS_BACKEND': 'agim',
            'INVSTBOT_AGIM_POOLS': json.dumps(self.pools), 'INVSTBOT_AGIM_PRIMARY_POOL': 'local', 'INVSTBOT_AGIM_BOT_IDS': ','.join(map(str, self.bots)),
            'INVSTBOT_AGIM_MAX_PARALLEL': '2', 'INVSTBOT_CONTROL_SIGNING_FILE': str(self.root / 'signing.json'),
            'INVSTBOT_GATEWAY_TLS_CERT': self.tls['gateway']['cert'], 'INVSTBOT_GATEWAY_TLS_KEY': self.tls['gateway']['key'],
            'INVSTBOT_GATEWAY_TLS_CLIENT_CA': self.tls['ca'], 'INVSTBOT_GATEWAY_TRUST_FILE': str(self.root / 'trust.json')}
        self.context = multiprocessing.get_context('spawn'); self.processes = {}; self.client = HarnessClient(self.endpoint, self.issuer)
        self.urls = [f'http://127.0.0.1:{ports["api"+str(i)]}' for i in (0, 1)]
        self.metrics = {'schema_version': 1, 'fixture_provider': True, 'production_qualified': False, 'build': self.build,
            'host': {'system': platform.system(), 'machine': platform.machine(), 'python': platform.python_version(), 'cpu_count': os.cpu_count()}}

    def start(self, name):
        if name == 'native':
            log = (self.root / 'native.log').open('ab')
            try:
                p = subprocess.Popen([self.node, 'dist-runtime/runtime-service/cli.js', '--config', str(self.native_config)], cwd=self.runtime,
                    env={**os.environ, 'HOME': str(self.root)}, stdout=log, stderr=subprocess.STDOUT)
            finally: log.close()
        else:
            role = 'api' if name.startswith('api') else name
            env = {**self.env, 'INVSTBOT_SERVICE_ROLE': role}
            target = _api if role == 'api' else _control if role == 'control' else _gateway
            args = (env, int(name[-1])) if role == 'api' else (env,)
            p = self.context.Process(target=target, args=args); p.start()
        self.processes[name] = p
        return p

    def stop(self, name, *, kill=False):
        p = self.processes.pop(name, None)
        if p is None: return
        if isinstance(p, subprocess.Popen):
            if p.poll() is None:
                (p.kill if kill else p.terminate)()
                try: p.wait(10)
                except subprocess.TimeoutExpired: p.kill(); p.wait(5)
        else:
            if p.is_alive(): (p.kill if kill else p.terminate)()
            p.join(10)
            if p.is_alive(): p.kill(); p.join(5)

    async def ready(self, apis=True):
        async with httpx.AsyncClient(trust_env=False) as client:
            for _ in range(150):
                try:
                    await self.client.capabilities()
                    if apis:
                        for url in self.urls:
                            response = await client.get(url + '/api/health/ready', timeout=2)
                            assert response.status_code == 200 and isinstance(response.json(), dict)
                    if 'control' in self.processes:
                        assert (self.root / 'control.ready').exists()
                    return
                except (OSError, httpx.HTTPError, AssertionError): await asyncio.sleep(.1)
        raise AssertionError('Lab readiness failed: ' + self.logs())

    async def launch(self):
        for name in ('gateway', 'native', 'api0', 'api1', 'control'): self.start(name)
        await self.ready()

    def logs(self):
        return '\n'.join(p.name + ':\n' + p.read_text(errors='replace')[-1800:] for p in self.root.glob('*.log'))

    def rows(self, sql, params=()):
        with get_conn() as conn: return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def resident_kib(self):
        pids = [str(p.pid) for p in self.processes.values() if p.pid]
        result = subprocess.run(['ps', '-o', 'rss=', '-p', ','.join(pids)], capture_output=True, text=True, timeout=2)
        return sum(int(line.strip()) for line in result.stdout.splitlines() if line.strip().isdigit())

    def sent(self, run_id):
        path = self.root / 'provider-events.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip() and json.loads(line)['run_id'] == str(run_id)] if path.exists() else []

    async def wait(self, check, *, seconds=30):
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            value = check()
            if value: return value
            await asyncio.sleep(.05)
        raise AssertionError('Lab condition timed out: ' + self.logs())

    async def close(self):
        await self.client.aclose()
        for name in ('control', 'api0', 'api1', 'native', 'gateway'): self.stop(name)
        clear_schema_cache()

    def report(self, name, **values):
        value = {**self.metrics, 'case': name, **values}
        (self.root / 'report.json').write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
        destination = os.environ.get('INVSTBOT_QUALIFICATION_OUTPUT')
        if destination:
            output = Path(destination); output.mkdir(exist_ok=True, parents=True)
            (output / (name + '.json')).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
