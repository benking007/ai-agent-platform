#!/usr/bin/env python3
"""Bounded internal deployment gate; no raw source messages or credentials."""
from __future__ import annotations
import json
import os
import urllib.error
import urllib.request

if __name__ == '__main__':
    request = urllib.request.Request('http://127.0.0.1:8020/ops/readiness',
        headers={'Authorization': 'Bearer ' + os.environ['COMPAT_OPS_TOKEN']})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        body = json.load(error)
    except (OSError, ValueError):
        body = {'status': 'not_ready', 'reason': 'transport_or_format'}
    print(json.dumps(body, ensure_ascii=False))
    raise SystemExit(0 if body.get('status') == 'ready' else 1)
