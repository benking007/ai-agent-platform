"""每 4 小时预热 Yahoo 核心指数缓存，确保温度指数因子永不过期。"""

import asyncio
import os
import sys

os.environ.setdefault("YAHOO_V8_CACHE_TTL_SEC", str(5 * 60 * 60))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clients.yahoo_finance_client import _cache_ttl_sec, _cache_put, fetch_quote

TARGETS = [
    ("^GSPC", "10y"),
    ("^GSPC", "1d"),
    ("^NDX", "10y"),
    ("^NDX", "1d"),
    ("^VIX", "5y"),
    ("^VIX", "1d"),
]


async def main():
    for symbol, rng in TARGETS:
        try:
            result = await fetch_quote(symbol, range=rng)
            if result.get("success"):
                ttl_sec = _cache_ttl_sec(rng)
                if ttl_sec is not None:
                    await asyncio.to_thread(_cache_put, symbol, rng, "1d", result, ttl_sec)
                status = "OK"
            else:
                status = f"FAIL:{result.get('error', '?')[:40]}"
        except Exception as e:
            status = f"ERR:{e}"
        print(f"[preheat] {symbol} {rng} → {status}", flush=True)
        await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
