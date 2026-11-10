"""Shared quota gate for explicitly configured offline Tushare collectors."""
from __future__ import annotations
import math
import os
from functools import lru_cache


@lru_cache(maxsize=8)
def _limiter(path,rate):
    from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
    return GlobalAdaptiveLimiter(rate_per_min=rate,baseline_rate_per_min=rate,state_path=path)


def post(client,*,json,**kwargs):
    """No token, URL parameters or provider bodies enter the shared state file."""
    from jobs.tushare_global_limiter import DEFAULT_STATE_PATH
    path=os.getenv('FIN_DATA_TUSHARE_LIMITER_STATE','') or DEFAULT_STATE_PATH
    rate=float(os.getenv('FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN','100'))
    if not math.isfinite(rate) or not 0<rate<=10000:raise ValueError('invalid provider quota configuration')
    limiter=_limiter(path,rate);limiter.wait()
    response=client.post('https://api.tushare.pro',json=json,**kwargs)
    limited=response.status_code==429
    if not limited and len(response.content)<=1000000:
        try:
            body=response.json()
            limited=body.get('code')!=0 and any(term in str(body.get('msg','')) for term in ('频率','每分钟','每小时'))
        except (ValueError,AttributeError):pass
    if limited:
        limiter.on_rate_limit(endpoint=str(json['api_name']),attempt=0,error=RuntimeError('provider_rate_limit'))
    return response
