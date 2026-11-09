"""Fixed monthly source mirror. Offline collection; request paths only SELECT.

Raw provider columns, checksums, revisions and complete request windows are
retained. No economic series is inferred from a similarly named column.
"""
from __future__ import annotations
from clients.tushare_transport import post as tushare_post
from calendar import monthrange
from datetime import date,datetime,timezone
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
import httpx

APIS={'money':'cn_m','cpi':'cn_cpi','ppi':'cn_ppi','pmi':'cn_pmi'}
PMI={
 '110166523':('pmi010000','制造业采购经理指数（PMI）'),
 '110166522':('pmi010400','生产指数'),'110166521':('pmi010500','新订单指数'),
 '110166520':('pmi010900','新出口订单指数'),'110166519':('pmi011500','在手订单指数'),
 '110166518':('pmi011400','产成品库存指数'),'110166517':('pmi011100','采购量指数'),
 '110166516':('pmi011000','进口指数'),'110253920':('pmi011300','出厂价格指数'),
 '110166515':('pmi011200','主要原材料购进价格指数'),'110166514':('pmi010700','原材料库存指数'),
 '110166513':('pmi010800','从业人员指数'),'110166512':('pmi010600','供应商配送时间指数'),
 '110251896':('pmi011600','生产经营活动预期指数')}
FIELDS={kind:'' for kind in APIS}
FIELDS['pmi']='month,'+','.join(field for field,_ in PMI.values())


def canonical(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def initialize(conn,mysql=False):
    cur=conn.cursor()
    suffix=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4' if mysql else ''
    cur.execute('''CREATE TABLE IF NOT EXISTS open_tushare_monthly (
        api_name VARCHAR(32) NOT NULL,period_end VARCHAR(10) NOT NULL,
        collected_at VARCHAR(32) NOT NULL,payload_json LONGTEXT NOT NULL,
        checksum VARCHAR(64) NOT NULL,mapping_version VARCHAR(20) NOT NULL,
        PRIMARY KEY(api_name,period_end,collected_at))'''+suffix)
    cur.execute('''CREATE TABLE IF NOT EXISTS open_tushare_monthly_window (
        api_name VARCHAR(32) NOT NULL,start_month VARCHAR(6) NOT NULL,end_month VARCHAR(6) NOT NULL,
        collected_at VARCHAR(32) NOT NULL,row_count INTEGER NOT NULL,
        PRIMARY KEY(api_name,start_month,end_month,collected_at))'''+suffix)
    conn.commit()


def token_from_file(path=None):
    if not path:
        import os
        path = os.environ.get("FIN_DATA_TUSHARE_TOKEN_FILE") or os.environ.get("TUSHARE_TOKEN_FILE")
    if not path:
        try:
            from clients.tushare_client_pool import _read_env_token
            tok = _read_env_token()
            if tok and re.fullmatch(r"[0-9a-fA-F]{40,80}", tok):
                return tok
        except Exception:
            pass
        for candidate in (
            Path.home() / ".fin-data/tushare_token",
            Path("/root/.fin-data/tushare_token"),
            Path("/etc/financial-data/secrets/tushare_token"),
            Path("/home/ubuntu/.fin-data/tushare_token"),
        ):
            if candidate.is_file():
                path = candidate
                break
    if not path:
        raise ValueError("Tushare token not configured in env or token file")
    path=Path(path)
    if path.suffix.lower()=='.rtf':
        text=subprocess.run(['/usr/bin/textutil','-convert','txt','-stdout',str(path)],capture_output=True,text=True,check=True).stdout
    else:text=path.read_text()
    found=set(re.findall(r'(?<![0-9A-Za-z])[0-9a-fA-F]{40,80}(?![0-9A-Za-z])',text))
    if len(found)!=1:raise ValueError('token file must contain exactly one Tushare token')
    return found.pop()


def validate_window(kind,start_month,end_month):
    if kind not in APIS or not re.fullmatch(r'\d{6}',start_month) or not re.fullmatch(r'\d{6}',end_month):raise ValueError('invalid source/window')
    start=date(int(start_month[:4]),int(start_month[4:]),1);end=date(int(end_month[:4]),int(end_month[4:]),1)
    if start>end or (end.year-start.year)*12+end.month-start.month>120:raise ValueError('window must be at most 120 months')


def fetch(kind,start_month,end_month,token,client=None):
    validate_window(kind,start_month,end_month)
    payload={'api_name':APIS[kind],'token':token,'params':{'start_m':start_month,'end_m':end_month},'fields':FIELDS[kind]}
    if client is not None:
        response=tushare_post(client,json=payload,timeout=30);response.raise_for_status();body=response.json()
    else:
        with httpx.Client(timeout=30,follow_redirects=False) as http:
            response=tushare_post(http,json=payload);response.raise_for_status();body=response.json()
    if body.get('code')!=0:raise RuntimeError('Tushare request rejected; check API permission and provider status')
    data=body.get('data') or {};fields=data.get('fields');items=data.get('items')
    if not isinstance(fields,list) or not isinstance(items,list) or 'month' not in [str(f).lower() for f in fields] or len(items)>=2000:
        raise ValueError('incomplete or malformed provider page')
    rows=[];seen=set()
    for values in items:
        if len(values)!=len(fields):raise ValueError('provider column mismatch')
        row={str(k).lower():v for k,v in zip(fields,values)};month=str(row.get('month'))
        if not re.fullmatch(r'\d{6}',month) or not start_month<=month<=end_month or month in seen:raise ValueError('duplicate/outside period')
        seen.add(month);rows.append(row)
    return rows


def publish(conn,kind,start_month,end_month,rows,*,commit=True):
    validate_window(kind,start_month,end_month)
    if not isinstance(rows,list) or len(rows)>=2000:raise ValueError('incomplete or malformed source batch')
    seen=set()
    for row in rows:
        month=str(row.get('month'))
        if not re.fullmatch(r'\d{6}',month) or not start_month<=month<=end_month or month in seen:
            raise ValueError('duplicate/outside source period')
        date(int(month[:4]),int(month[4:]),1)
        seen.add(month)
    stamp=datetime.now(timezone.utc).isoformat()
    cur=conn.cursor()
    try:
        for row in rows:
            month=str(row['month']);y,m=int(month[:4]),int(month[4:]);period=date(y,m,monthrange(y,m)[1]).isoformat()
            payload=canonical(row);checksum=hashlib.sha256(payload.encode()).hexdigest()
            cur.execute('INSERT INTO open_tushare_monthly(api_name,period_end,collected_at,payload_json,checksum,mapping_version) VALUES(%s,%s,%s,%s,%s,%s)',
                (APIS[kind],period,stamp,payload,checksum,'pmi-v2' if kind=='pmi' else 'macro-v1'))
        cur.execute('INSERT INTO open_tushare_monthly_window(api_name,start_month,end_month,collected_at,row_count) VALUES(%s,%s,%s,%s,%s)',
                    (APIS[kind],start_month,end_month,stamp,len(rows)))
        if commit:conn.commit()
    except BaseException:conn.rollback();raise
    return dict(source=APIS[kind],rows=len(rows),collectedAt=stamp)


def read(conn,kind,start,end,codes):
    cur=conn.cursor()
    cur.execute('SELECT start_month,end_month,collected_at,row_count FROM open_tushare_monthly_window WHERE api_name=%s AND start_month<=%s AND end_month>=%s ORDER BY collected_at DESC LIMIT 1',
                (APIS[kind],start[:7].replace('-',''),end[:7].replace('-','')))
    window=cur.fetchone()
    if not window:return None
    observed=datetime.fromisoformat(str(window["collected_at"]))
    if observed.tzinfo is None:observed=observed.replace(tzinfo=timezone.utc)
    if not 0<=(datetime.now(timezone.utc)-observed).total_seconds()<604800:raise LookupError("Monthly source snapshot expired")
    first=window['start_month'][:4]+'-'+window['start_month'][4:]+'-01'
    last_month=window['end_month'];year,month=int(last_month[:4]),int(last_month[4:])
    last=date(year,month,monthrange(year,month)[1]).isoformat()
    cur.execute('SELECT period_end,payload_json,checksum,mapping_version FROM open_tushare_monthly WHERE api_name=%s AND period_end>=%s AND period_end<=%s AND collected_at=%s ORDER BY period_end LIMIT 20001',
                (APIS[kind],first,last,window['collected_at']))
    records=[dict(row) for row in cur.fetchall()]
    if len(records)>20000 or len(records)!=window['row_count']:raise ValueError('incomplete immutable cache batch')
    result=[];seen=set()
    for record in records:
        period=record['period_end']
        if period in seen:continue
        seen.add(period)
        if hashlib.sha256(record['payload_json'].encode()).hexdigest()!=record['checksum']:raise ValueError('cache checksum mismatch')
        raw=json.loads(record['payload_json'])
        raw_month=str(raw.get('month'));year,month=int(raw_month[:4]),int(raw_month[4:])
        if date(year,month,monthrange(year,month)[1]).isoformat()!=period:raise ValueError('period identity mismatch')
        if not start<=period<=end:continue
        def number(key):
            value=raw.get(key)
            if value is None:return None
            if isinstance(value,bool) or not math.isfinite(float(value)):raise ValueError('invalid macro number')
            return float(value)
        if kind=='pmi':
            if record['mapping_version']!='pmi-v2':raise LookupError('unverified_pmi_mapping')
            for code in codes or PMI:
                field,label=PMI[code];value=number(field)
                if value is not None:result.append(dict(indicatorCode=int(code),indicatorName=label,endDate=period,dataValue=value))
        else:
            mapping={'money':{'m0':'m0','m1':'m1','m2':'m2','m0_yoy':'m0YoyPct','m1_yoy':'m1YoyPct','m2_yoy':'m2YoyPct','m0_mom':'m0QoqPct','m1_mom':'m1QoqPct','m2_mom':'m2QoqPct'},
                     'cpi':{'nt_val':'currentMonthData','nt_yoy':'yoy','nt_mom':'mom'},
                     'ppi':{'ppi_yoy':'yoy','ppi_mom':'mom','ppi_accu':'accuYoy'}}[kind]
            row={'date':period}
            for private,public in mapping.items():
                value=number(private)
                if value is not None:row[public]=value
            if len(row)>1:result.append(row)
    return result
