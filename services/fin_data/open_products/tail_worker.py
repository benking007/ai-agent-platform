"""Fixed-source offline tail products; strict source windows, identities and paging."""
from __future__ import annotations
from clients.tushare_transport import post as tushare_post

import argparse
from datetime import date, timedelta
import hashlib
import io
import json
import os
import re
import time

import httpx
from core.db_connection import get_connection
from . import tail_products as products
from . import supplementary_cache as cache
from . import cb_cache
from .tushare_macro_cache import token_from_file

TUSHARE = {'cb_basic', 'stock_company', 'stock_basic', 'fut_inv_weekly', 'anns_d'}
HOSTS = {'www.chinamoney.org.cn', 'www.chinamoney.com.cn', 'static.cninfo.com.cn', 'disc.static.szse.cn', 'static.sse.com.cn'}


def fetch(api, params, token, client=None):
    if api not in TUSHARE:
        raise ValueError('unreviewed source API')
    owned = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=False)
    rows, seen = [], set()
    try:
        for offset in range(0, 100000, 1000):
            response = tushare_post(client, json={'api_name': api, 'token': token,
                'params': {**params, 'offset': offset, 'limit': 1000}, 'fields': ''})
            response.raise_for_status()
            if len(response.content) > 16_000_000:
                raise ValueError('provider byte limit')
            body = response.json()
            if body.get('code') != 0:
                raise RuntimeError('provider_permission_or_transport_failure')
            data = body['data']
            if not isinstance(data.get('fields'), list) or not isinstance(data.get('items'), list):
                raise ValueError('provider shape changed')
            page = []
            for item in data['items']:
                if len(item) != len(data['fields']):
                    raise ValueError('provider column alignment changed')
                page.append(dict(zip(data['fields'], item)))
            digest = hashlib.sha256(cache.canonical(page).encode()).hexdigest()
            if page and digest in seen:
                raise ValueError('provider pagination repeated')
            seen.add(digest)
            rows.extend(page)
            if len(rows) > 100000:
                raise ValueError('provider row budget')
            if len(page) < 1000:
                return rows
        raise ValueError('provider pagination incomplete')
    finally:
        if owned:
            client.close()


def _legacy_tls_client():
    import ssl
    ctx = ssl.create_default_context()
    ctx.options |= getattr(ssl, 'OP_LEGACY_SERVER_CONNECT', 0x4)
    return httpx.Client(timeout=30, follow_redirects=False, verify=ctx)


def public(url, *, method='GET', client=None):
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.hostname not in HOSTS or parts.username or parts.password or parts.port not in {443, None}:
        raise ValueError('unreviewed public source')
    owned = client is None
    client = client or _legacy_tls_client()
    try:
        for attempt in range(3):
            try:
                with client.stream(method, url, headers={'User-Agent': 'MyFund-open-data/1.0', 'Referer': 'https://www.chinamoney.org.cn/'}) as response:
                    response.raise_for_status()
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > 20_000_000:
                            raise ValueError('public source budget')
                        chunks.append(chunk)
                    return b''.join(chunks)
            except httpx.HTTPStatusError as exc:
                if attempt == 2 or exc.response.status_code not in {429,502,503,504}:
                    raise
            except httpx.TransportError:
                if attempt == 2:
                    raise
            time.sleep(attempt+1)
    finally:
        if owned:
            client.close()


def publish(conn, number, records, start, end, source, *, scope_kind='global', scope_key='*', commit=True, source_expiry=None):
    units = {'value': 'CNY per 100 face / percent yield / years duration' if number == 298 else
             'original reported mass unit' if number == 288 else 'CNY million for plannedSizeMax' if number == 295 else 'text/boolean'}
    return cache.publish(conn, number, records, scope_kind=scope_kind, scope_key=scope_key, start=start, end=end,
        source=source, method='official-tail-v1', evidence={'rows_sha256': hashlib.sha256(cache.canonical(records).encode()).hexdigest()},
        units=units, ttl=604800 if number != 298 else 86400, commit=commit,source_expiry=source_expiry)


def quality(count, start, end, source, *, publication, verified_empty=False):
    return {'quality': {'status': 'ready', 'complete': True, 'row_count': count, 'coverage_start': start,
                        'coverage_end': end, 'source': source, 'method_version': 'official-tail-v1', 'verified_empty': verified_empty,
                        'observed_at': publication['observed_at'], 'valid_until': publication['valid_until']}}


def valuation_catalog(when, client=None, *, with_rows=False, cache_conn=None, max_pages=None):
    """Enumerate the *actual public* CFETS sample, never a hard-coded bond list."""
    if client is None:
        with _legacy_tls_client() as owned:
            return valuation_catalog(when,owned,with_rows=with_rows,cache_conn=cache_conn,max_pages=max_pages)
    from urllib.parse import urlencode
    params = {'lang': 'CN', 'showDate': date.fromisoformat(when).isoformat(), 'bondCcy': '01', 'pageSize': 1000}
    base = 'https://www.chinamoney.org.cn/ags/ms/cm-u-bk-bond/'
    count = json.loads(public(base + 'ClsBndValCount?' + urlencode(params), method='POST', client=client))
    total = int(count['data']['total']); pages = (total + 999) // 1000
    if not 0 <= total <= 100000 or not 0 <= pages <= 100:
        raise ValueError('CFETS public universe count unavailable')
    if total == 0:
        raise LookupError('CFETS has not published this valuation date')
    if max_pages is not None and pages > max_pages:
        pages = max_pages
        total = min(total, pages * 1000)
    codes, seen_pages, unique_rows, raw_count, issues, conflicted, observed_pages = set(), set(), {}, 0, [], set(), []
    from . import tail_issue_store
    for page in range(1, pages + 1):
        if page>1:
            time.sleep(1)
        identity=hashlib.sha256(cache.canonical(['CFETS',when,total,1000,page]).encode()).hexdigest()
        saved=tail_issue_store.page(cache_conn,identity) if cache_conn is not None else None
        if saved is not None:
            body,observed=saved
        else:
            body = json.loads(public(base + 'ClsBndVal?' + urlencode({**params, 'pageNum': page}), method='POST', client=client))
            observed=time.time()
        rows = body['records']
        if not isinstance(rows, list) or int(body.get('data', {}).get('pageSize', 0)) != 1000 or len(rows) != min(1000, total-(page-1)*1000):
            raise ValueError('CFETS universe shape changed')
        if cache_conn is not None and saved is None:
            observed=tail_issue_store.page(cache_conn,identity,body)
        observed_pages.append(observed)
        digest = hashlib.sha256(cache.canonical(rows).encode()).hexdigest()
        if digest in seen_pages:
            raise ValueError('CFETS public pagination repeated')
        seen_pages.add(digest)
        raw_count+=len(rows)
        for row in rows:
            code = row.get('bondcode')
            if not isinstance(code, str) or not re.fullmatch(r'[0-9A-Za-z.]{6,24}', code) or row.get('showDate') != when:
                raise ValueError('CFETS universe identity/date mismatch')
            if code in codes:
                if code in conflicted:
                    continue
                # Official recommended sections can repeat the same valuation
                # with an extra presentation bondType. Never merge conflicting
                # numbers or different legal names/currencies.
                ignored={'bondType','bondTypeName','rcmmndtnMsg'}
                if {k:v for k,v in unique_rows[code].items() if k not in ignored}!={k:v for k,v in row.items() if k not in ignored}:
                    issues.append({'code':code,'reason':'duplicate_source_value_conflict','versions':[unique_rows.pop(code),row]})
                    conflicted.add(code)
                continue
            codes.add(code)
            unique_rows[code]=row
    if raw_count != total:
        raise ValueError('CFETS public universe incomplete')
    output={'complete': True, 'public_source_universe': True, 'total': len(unique_rows), 'provider_rows': total,
            'observed_at':min(observed_pages), 'valid_until':min(observed_pages)+86400,
            'source_security_count':len(codes),'quarantined_count':len(conflicted),'duplicate_presentation_rows': total-len(codes),
            'members': [{'scope_id': code, 'code': code} for code in sorted(unique_rows)]}
    if with_rows:
        output['rows']=list(unique_rows.values())
        output['issues']=issues
    return output


def collect(conn, args, token, client=None):
    start, end = date.fromisoformat(args.start).isoformat(), date.fromisoformat(args.end).isoformat()
    if start > end or (date.fromisoformat(end) - date.fromisoformat(start)).days > 3660:
        raise ValueError('bounded date window required')
    if args.kind in {'cb-master', 'issuers'}:
        raw = [row for row in fetch('cb_basic', {}, token, client) if re.fullmatch(r'\d{6}\.(SH|SZ)', str(row.get('ts_code', '')))]
        if not raw:
            raise ValueError('convertible source universe incomplete')
        if len({row['ts_code'] for row in raw}) != len(raw):
            raise ValueError('duplicate convertible security')
        if args.kind == 'cb-master':
            publications=[]
            for row in raw:
                publications.append(cb_cache.publish(conn, 'basic', row['ts_code'], None, None, [row]))
            return quality(len(raw), start, end, 'tushare:cb_basic', publication=min(publications,key=lambda item:item['valid_until']))
        companies = [row for exchange in ('SSE', 'SZSE', 'BSE') for row in fetch('stock_company', {'exchange': exchange}, token, client)]
        listing = {}
        for status in ('L', 'D', 'P'):
            listing.update({row['ts_code']: status for row in fetch('stock_basic', {'list_status': status}, token, client)})
        records = products.issuers(raw, companies, listing)
        publication=publish(conn, 275, records, start, end, 'tushare:issuer-crosswalk')
        return quality(len(records), start, end, 'tushare:issuer-crosswalk',publication=publication)
    if args.kind in {'cb-coupons', 'cb-ratings', 'cb-daily'}:
        if not args.code or not re.fullmatch(r'\d{6}\.(SH|SZ)', args.code):
            raise ValueError('explicit convertible security required')
        kind = args.kind[3:]
        rows = cb_cache.fetch(kind, args.code, start, end, token, client)
        if not rows:
            return {'quality': {'status': 'not_disclosed', 'complete': True,
                    'evidence': {'api': cb_cache.APIS[kind], 'symbol': args.code, 'start': start, 'end': end, 'provider_completed': True}}}
        publication=cb_cache.publish(conn, kind, args.code, start if kind in {'daily', 'ratings'} else None,
                         end if kind in {'daily', 'ratings'} else None, rows)
        return quality(len(rows), start, end, 'tushare:' + cb_cache.APIS[kind],publication=publication)
    if args.kind == 'weekly':
        if not args.code or not re.fullmatch(r'[A-Z]{1,4}', args.code):
            raise ValueError('explicit SHFE/INE metal required')
        raw = fetch('fut_inv_weekly', {'ts_code': args.code, 'start_date': start.replace('-', ''), 'end_date': end.replace('-', '')}, token, client)
        records = products.weekly_inventory(raw)
        if any(row['data']['futureCode'] != args.code for row in records):
            raise ValueError('inventory product mismatch')
        publication=publish(conn, 288, records, start, end, 'tushare:SHFE-weekly', scope_kind='future', scope_key=args.code)
        return quality(len(records), start, end, 'tushare:SHFE-weekly',publication=publication)
    if args.kind == 'valuation':
        from urllib.parse import urlencode
        records = []
        if not args.code or not re.fullmatch(r'[0-9A-Za-z.]{6,24}', args.code) or (date.fromisoformat(end) - date.fromisoformat(start)).days > 93:
            raise ValueError('explicit bond and maximum 93-day public source window required')
        for offset in range((date.fromisoformat(end) - date.fromisoformat(start)).days + 1):
            when = (date.fromisoformat(start) + timedelta(days=offset)).isoformat()
            url = 'https://www.chinamoney.org.cn/ags/ms/cm-u-bk-bond/ClsBndVal?' + urlencode({
                'lang': 'CN', 'bondType': '', 'showDate': when, 'pageNum': 1, 'bondCcy': '01', 'bondCode': args.code})
            body = json.loads(public(url, method='POST', client=client))
            try:
                records.extend(products.valuations(body, when, args.code))
            except LookupError:
                continue
        if not records:
            raise LookupError('requested bond has no verified public CFETS valuation')
        # Source public view exposes only part of its universe: no claims for absent codes/dates.
        publications=[]
        for record in records:
            when = record['data']['publishDate']
            publications.append(publish(conn, 298, [record], when, when, 'CFETS-public-valuation', scope_kind='bond', scope_key=args.code))
        return quality(len(records), min(row['data']['publishDate'] for row in records), max(row['data']['publishDate'] for row in records), 'CFETS-public-valuation',publication=min(publications,key=lambda item:item['valid_until']))
    if args.kind == 'valuation-latest':
        raw=None
        for offset in range(8):
            when=(date.fromisoformat(end)-timedelta(days=offset)).isoformat()
            try:
                raw=valuation_catalog(when,client,with_rows=True,cache_conn=conn,max_pages=1)
                break
            except LookupError:
                continue
        if raw is None:
            raise LookupError('No official valuation release within eight days')
        from . import tail_issue_store
        tail_issue_store.record(conn,'CFETS-public-valuation',when,raw['issues'])
        records=products.valuations({'head':{'rep_code':'200'},'records':raw['rows']},when)
        if not records:
            raise ValueError('Valuation publication lost source identities')
        publications=[]
        try:
            for index,record in enumerate(records):
                publications.append(publish(conn,298,[record],when,when,'CFETS-public-valuation',scope_kind='bond',scope_key=record['data']['bondCode'],commit=False,source_expiry=raw['valid_until']))
                if (index+1)%500==0:
                    conn.commit()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return quality(len(records),when,when,'CFETS-public-valuation',publication={'observed_at':raw['observed_at'],
            'valid_until':min(raw['valid_until'],min(item['valid_until'] for item in publications))})
    if args.kind == 'proposals':
        if not args.code or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', args.code):
            raise ValueError('governed equity symbol required')
        cursor = conn.cursor()
        cursor.execute("SELECT symbol,code,name FROM core_instruments WHERE symbol=%s AND currency='CNY' "
                       "AND instrument_type='equity' AND is_index=0 AND governance_flag='active'", (args.code,))
        master = cursor.fetchone()
        if not master:
            raise ValueError('issuer equity not governed')
        raw = fetch('anns_d', {'ts_code': args.code, 'start_date': start.replace('-', ''), 'end_date': end.replace('-', '')}, token, client)
        records = []
        for announcement in raw:
            title = announcement.get('title', '')
            if not re.search(r'(?:债券|转债)预案(?:$|[（(])', title) or '可转' not in title or any(word in title for word in ('修订', '摘要', '英文', '提示性')):
                continue
            url = announcement['url']
            if url.startswith('http://static.cninfo.com.cn/'):
                url = 'https://' + url[7:]
            blob = public(url, client=client)
            if not blob.startswith(b'%PDF-'):
                raise ValueError('proposal source is not a PDF')
            import pdfplumber
            with pdfplumber.open(io.BytesIO(blob)) as pdf:
                if len(pdf.pages) > 250:
                    raise ValueError('proposal page budget')
                text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
            records.append(products.proposal(announcement, text, dict(master)))
        if not records:
            raise LookupError('no initial convertible proposals verified in this window')
        publication=publish(conn, 295, records, start, end, 'CNINFO-initial-convertible-proposals', scope_kind='stock', scope_key=master['code'])
        return quality(len(records), start, end, 'CNINFO-initial-convertible-proposals',publication=publication)
    raise ValueError('unknown tail job')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('cb-master', 'issuers', 'weekly', 'valuation', 'valuation-latest', 'proposals', 'weekly-universe', 'valuation-universe', 'cb-universe', 'cb-coupons', 'cb-ratings', 'cb-daily'))
    parser.add_argument('--code'); parser.add_argument('--start', default='2026-01-01'); parser.add_argument('--end', default=date.today().isoformat())
    parser.add_argument('--token-file', default=os.getenv('FIN_DATA_TUSHARE_TOKEN_FILE'))
    args = parser.parse_args()
    token = token_from_file(args.token_file) if args.kind not in {'valuation', 'valuation-latest', 'valuation-universe'} else ''
    if args.kind == 'valuation-universe':
        print(json.dumps(valuation_catalog(args.end)))
        return
    if args.kind in {'weekly-universe', 'cb-universe'}:
        raw = fetch('fut_inv_weekly', {'start_date': args.start.replace('-', ''), 'end_date': args.end.replace('-', '')}, token) if args.kind == 'weekly-universe' else [row for row in fetch('cb_basic', {}, token) if re.fullmatch(r'\d{6}\.(SH|SZ)', str(row.get('ts_code', '')))]
        codes = sorted({row['ts_code'] for row in raw if row.get('ts_code')})
        pattern = r'[A-Z]{1,4}' if args.kind == 'weekly-universe' else r'\d{6}\.(SH|SZ)'
        if not codes or any(not re.fullmatch(pattern, code) for code in codes):
            raise ValueError('source universe unavailable or role changed')
        print(json.dumps({'complete': True, 'total': len(codes), 'members': [{'scope_id': code, 'code': code} for code in codes]}))
        return
    conn = get_connection()
    try:
        print(json.dumps(collect(conn, args, token), ensure_ascii=False))
    finally:
        conn.close()


if __name__ == '__main__':
    main()
