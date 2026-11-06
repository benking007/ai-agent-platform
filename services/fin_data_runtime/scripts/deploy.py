#!/usr/bin/env python3
"""Checked production deployment; never prints expanded environment/secrets."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit

DEPLOY = Path(__file__).resolve().parents[1] / 'deploy'
SERVICES = ['fin-data', 'ifund', 'chart', 'gateway', 'findata-collector', 'ifund-collector',
            'operations-alert-receiver', 'prometheus', 'alertmanager', 'edge']
REQUIRED = ['RELEASE_VERSION', 'IFUND_SOURCE_DIR', 'FINDATA_DB_HOST', 'FINDATA_DB_NAME', 'FINDATA_DB_USER',
            'FINDATA_DB_PASSWORD', 'IFUND_DB_HOST', 'IFUND_DB_NAME', 'IFUND_DB_USER', 'IFUND_DB_PASSWORD',
            'PLATFORM_DB_HOST', 'PLATFORM_DB_NAME', 'PLATFORM_DB_USER', 'PLATFORM_DB_PASSWORD', 'FIN_DATA_TOKEN',
            'IFUND_SECRET_KEY', 'DATA_PLATFORM_CLIENT_SECRET', 'COMPAT_OPS_TOKEN', 'CHART_SERVICE_TOKEN',
            'COMPAT_IFUND_PAT', 'COMPAT_PUBLIC_ORIGIN', 'COMPAT_SSO_ORIGIN', 'COMPAT_SSO_API_ORIGIN',
            'OPS_TOKEN_FILE', 'TUSHARE_TOKEN_FILE', 'FUND_BENCHMARK_ROLES_FILE', 'FINDATA_READ_DB_USER', 'FINDATA_READ_DB_PASSWORD', 'IFUND_READ_DB_USER', 'IFUND_READ_DB_PASSWORD']


def read_env(path):
    if not path.is_file() or path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError('deployment environment must be a private mode-0600 file')
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or not re.fullmatch('[A-Z_][A-Z0-9_]*', key):
            raise ValueError('deployment environment must contain literal KEY=value lines')
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        if '\x00' in value or '\n' in value:
            raise ValueError('environment interpolation is not supported; use literal values')
        values[key] = value
    if any(not values.get(key) for key in REQUIRED):
        raise ValueError('missing required deployment variables: ' + ','.join(key for key in REQUIRED if not values.get(key)))
    if not re.fullmatch('[a-zA-Z0-9_.-]{1,80}', values['RELEASE_VERSION']):
        raise ValueError('invalid immutable release version')
    for key in ('FIN_DATA_TOKEN', 'IFUND_SECRET_KEY', 'DATA_PLATFORM_CLIENT_SECRET', 'COMPAT_OPS_TOKEN', 'CHART_SERVICE_TOKEN'):
        if len(values[key]) < 32 or '<' in values[key]:
            raise ValueError(key + ' must be a configured strong secret')
    for key in ('COMPAT_PUBLIC_ORIGIN', 'COMPAT_SSO_ORIGIN', 'COMPAT_SSO_API_ORIGIN'):
        parts = urlsplit(values[key])
        if not parts.hostname or parts.scheme not in {'http', 'https'} or parts.username or parts.password or parts.query or parts.fragment or parts.path not in {'', '/'}:
            raise ValueError(key + ' must be an origin')
        if key != 'COMPAT_SSO_API_ORIGIN' and parts.scheme != 'https' and parts.hostname not in {'127.0.0.1', 'localhost', '::1'}:
            raise ValueError('public origins require HTTPS outside loopback')
    for key in ('OPS_TOKEN_FILE', 'TUSHARE_TOKEN_FILE', 'FUND_BENCHMARK_ROLES_FILE'):
        source = Path(values[key])
        if not source.is_absolute() or not source.is_file() or source.stat().st_size > 100000:
            raise ValueError(key + ' must point to a bounded existing absolute file')
        if key != 'FUND_BENCHMARK_ROLES_FILE' and (source.parent.stat().st_mode & stat.S_IRWXO):
            raise ValueError('secret-file parent must not be accessible to other users')
    if Path(values['OPS_TOKEN_FILE']).read_text().strip() != values['COMPAT_OPS_TOKEN']:
        raise ValueError('operator token file and configured token do not match')
    if not re.fullmatch('[a-fA-F0-9]{40,80}', Path(values['TUSHARE_TOKEN_FILE']).read_text().strip()):
        raise ValueError('Tushare secret must contain only the authorized token')
    roles = json.loads(Path(values['FUND_BENCHMARK_ROLES_FILE']).read_text())
    if not isinstance(roles, (list, dict)):
        raise ValueError('fund benchmark role file is not a JSON object/list')
    if not (Path(values['IFUND_SOURCE_DIR']) / 'Dockerfile.open-data').is_file():
        raise ValueError('independent ifund source checkout is missing')
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preflight', 'build', 'migrate', 'start', 'stop', 'status', 'verify', 'rollback'))
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--previous-version', help='existing immutable image version, required for rollback')
    args = parser.parse_args()
    values = read_env(args.env_file)
    env = {**os.environ, **values}
    base = ['docker', 'compose', '--project-directory', str(DEPLOY), '-f', str(DEPLOY / 'compose.yaml')]
    config = subprocess.run(base + ['config', '--format', 'json'], env=env, capture_output=True, timeout=30)
    if config.returncode:
        raise RuntimeError('compose configuration invalid (expanded secrets suppressed)')
    body = json.loads(config.stdout)
    for name, service in body['services'].items():
        if name != 'edge' and service.get('ports'):
            raise ValueError('private service must not expose a host listener: ' + name)
    if args.action == 'preflight':
        print(json.dumps({'preflight': 'passed', 'services': len(body['services']), 'release': values['RELEASE_VERSION']}))
        return
    commands = {'build': ['build', 'fin-data', 'ifund', 'chart', 'gateway', 'operations-alert-receiver'],
                'start': ['up', '-d', '--no-build', '--wait', *SERVICES], 'stop': ['stop', *SERVICES],
                'status': ['ps'], 'verify': ['exec', '-T', 'gateway', 'python', 'scripts/check_readiness.py']}
    if args.action == 'migrate':
        for name in ('findata-migrate', 'ifund-migrate', 'gateway-migrate'):
            subprocess.run(base + ['--profile', 'migrate', 'run', '--rm', '--no-deps', name], env=env, check=True)
    elif args.action == 'rollback':
        if not args.previous_version or not re.fullmatch('[a-zA-Z0-9_.-]{1,80}', args.previous_version):
            raise ValueError('rollback requires an existing immutable previous image version')
        env['RELEASE_VERSION'] = args.previous_version
        subprocess.run(base + ['up', '-d', '--no-build', '--wait', *SERVICES], env=env, check=True)
        print('Previous images restored; additive database schemas and durable collection checkpoints retained')
    else:
        subprocess.run(base + commands[args.action], env=env, check=True)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        # Do not emit CalledProcessError command/env values on configuration failures.
        print(str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
