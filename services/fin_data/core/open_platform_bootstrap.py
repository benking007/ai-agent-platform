"""Explicit empty-database bootstrap; no startup DDL and no role guessing."""
from __future__ import annotations
from pathlib import Path
from datetime import date,datetime,timedelta
import hashlib,json,re,time,uuid
from core.db_config import is_mysql
from core.db_connection import adapt_schema
from open_products.supplementary_cache import canonical,_rows
ROOT=Path(__file__).resolve().parents[1]
AUDIT='''CREATE TABLE IF NOT EXISTS open_base_snapshot(batch_id VARCHAR(32) PRIMARY KEY,
 dataset VARCHAR(40) NOT NULL,scope_key VARCHAR(64) NOT NULL,observed_at DOUBLE NOT NULL,
 valid_until DOUBLE NOT NULL,row_count INTEGER NOT NULL,payload_json LONGTEXT NOT NULL,payload_hash VARCHAR(64) NOT NULL)'''


def statements(raw):
    return [value.strip() for value in re.sub(r'^\s*--.*$','',raw,flags=re.M).split(';') if value.strip()]


def sqlite_schema(raw):
    """Translate only the checked-in fixed phase1 CREATE grammar, fail closed."""
    out=[]
    for statement in statements(raw):
        match=re.fullmatch(r'CREATE TABLE IF NOT EXISTS `(\w+)`\s*\((.*)\)\s*ENGINE=InnoDB DEFAULT CHARSET=utf8mb4',statement,re.S)
        if not match:raise ValueError('Unreviewed base DDL grammar')
        table,body=match.groups();lines=[];indices=[]
        for line in body.splitlines():
            line=line.strip().rstrip(',')
            if not line:continue
            if line.startswith('PRIMARY KEY (`id`)'):continue
            if line.startswith('KEY '):
                index=re.fullmatch(r'KEY `(\w+)` (\(.+\))',line)
                if index is None:raise ValueError('Unreviewed index grammar')
                indices.append('CREATE INDEX IF NOT EXISTS `'+index[1]+'` ON `'+table+'`'+index[2]);continue
            line=re.sub(r"\s+COMMENT\s+'(?:[^']|'')*'",'',line)
            line=line.replace('BIGINT NOT NULL AUTO_INCREMENT','INTEGER PRIMARY KEY AUTOINCREMENT')
            line=re.sub(r'UNIQUE KEY `\w+`','UNIQUE',line)
            line=re.sub(r'\s+ON UPDATE CURRENT_TIMESTAMP','',line)
            lines.append(line)
        out.append('CREATE TABLE IF NOT EXISTS `'+table+'`('+','.join(lines)+')');out.extend(indices)
    return out


def execute_strict(conn,items,mysql):
    for statement in items:
        try:conn.execute(statement)
        except Exception as error:
            if mysql and getattr(error,'args',[None])[0] in {1050,1061}:continue
            raise


def migrate(conn,*,mysql=None):
    """The explicit --base-schema operation creates missing tables only.

    It deliberately does not run the legacy reclassifier, drop tables, rebuild
    market shells, modify existing columns or change any governed security row.
    """
    mysql=is_mysql() if mysql is None else mysql
    raw=(ROOT/'migrations/phase1_schema.sql').read_text()
    execute_strict(conn,statements(raw) if mysql else sqlite_schema(raw),mysql)
    from data_mirror._schema import ALL_DDL
    from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL
    for ddl in [*ALL_DDL,SHADOW_WRITE_AUDIT_DDL]:
        execute_strict(conn,statements(adapt_schema(ddl,mysql=True) if mysql else ddl),mysql)
    conn.execute(AUDIT)
    conn.execute('CREATE TABLE IF NOT EXISTS open_base_quarantine(identity_hash VARCHAR(64) PRIMARY KEY,provider_api VARCHAR(40) NOT NULL,source_identity VARCHAR(128) NOT NULL,reason VARCHAR(128) NOT NULL,payload_json LONGTEXT NOT NULL,observed_at DOUBLE NOT NULL)')
    conn.commit()
    return {'base_schema':'phase1-fixed-plus-mirrors-v1','existing_roles':'preserved'}


def save_audit(conn,dataset,scope,rows,*,ttl=172800,verified_empty=False):
    if not rows and not verified_empty:raise ValueError('Base source cannot be an unverified empty dataset')
    encoded=canonical(rows)
    if len(encoded.encode())>24000000:raise ValueError('Base source snapshot budget')
    now=time.time();batch=uuid.uuid4().hex
    conn.execute('INSERT INTO open_base_snapshot VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(batch,dataset,scope,now,now+ttl,len(rows),encoded,hashlib.sha256(encoded.encode()).hexdigest()));conn.commit()
    return {'observed_at':now,'valid_until':now+ttl,'row_count':len(rows)}


def quarantine(conn,api,row,reason):
    payload=canonical(row);key=hashlib.sha256(canonical([api,row]).encode()).hexdigest()
    conn.execute('INSERT OR IGNORE INTO open_base_quarantine VALUES(%s,%s,%s,%s,%s,%s)',(key,api,str(row.get('ts_code',''))[:128],reason,payload,time.time()))


def provider_rows(call,api,**params):
    value=call(api,**params)
    if hasattr(value,'to_dict'):value=value.to_dict('records')
    if not isinstance(value,list) or any(not isinstance(row,dict) for row in value):raise ValueError('Official master response shape')
    return value


def archive_inactive_equities(conn, source):
    """Retain authoritative historical identities without activating their role.

    The legacy active-master planner intentionally skips new D/P rows. Historical
    industry records still reference them. Never strip a provider prefix, infer a
    venue or alter an existing identity/role merely to fill this archive.
    """
    from core.a_share_master import normalize_a_equity_row, _insert_equity, apply_a_equity_master_plan
    core=_rows(conn,'SELECT symbol,code,market FROM core_instruments')
    symbols={str(row['symbol']).upper() for row in core}
    keys={(str(row['code']).upper(),str(row['market']).upper()) for row in core}
    inserts=[]
    for raw in source:
        if raw.get('list_status') not in {'D','P'} or not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',str(raw.get('ts_code',''))):continue
        row=normalize_a_equity_row(raw)
        if row is None or row.get('list_status') not in {'D','P'}:raise ValueError('Invalid inactive source identity')
        symbol=row['symbol'];key=(row['code'],row['market'])
        if symbol in symbols or key in keys:continue
        item=_insert_equity(row);item['governance_flag']='unclassified'
        item['source_priority']='stock_basic:'+row['list_status']
        inserts.append(item);symbols.add(symbol);keys.add(key)
    apply_a_equity_master_plan(conn.cursor(),conn,{'inserts':inserts})
    return len(inserts)


def equity(conn,call):
    from core.a_share_master import plan_a_equity_master,apply_a_equity_master_plan
    source=[]
    for status in ('L','D','P'):
        count=0
        for venue,suffix in [('SSE','SH'),('SZSE','SZ'),('BSE','BJ')]:
            rows=provider_rows(call,'stock_basic',list_status=status,exchange=venue,fields='ts_code,symbol,name,enname,market,exchange,list_status,list_date,delist_date,curr_type,industry',limit=6000)
            if len(rows)>=6000:raise ValueError('Stock master venue reaches documented cap')
            if any(row.get('list_status')!=status or row.get('exchange')!=venue for row in rows):raise ValueError('Stock status/exchange filter ignored')
            count+=len(rows);source.extend(rows)
        if status=='L' and count<4000:raise ValueError('Listed master completeness below established governance floor')
    if len({row.get('ts_code') for row in source})!=len(source):raise ValueError('Conflicting security identities')
    core=_rows(conn,'SELECT * FROM core_instruments')
    valid=[]
    for row in source:
        if re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',str(row.get('ts_code',''))):valid.append(row)
        else:quarantine(conn,'stock_basic',row,'noncanonical source identity; no prefix-based equity role')
    if sum(row['list_status']=='L' for row in valid)<4000:raise ValueError('Validated listed stock universe incomplete')
    plan=plan_a_equity_master(valid,core,statuses_covered=('L','D','P'),allow_reconcile=False)
    if plan['stats'].get('skipped_unparsed',0):raise ValueError('Unparsed stock identity')
    apply_a_equity_master_plan(conn.cursor(),conn,plan)
    archive_inactive_equities(conn,valid)
    return save_audit(conn,'stock_basic','LDP',source)


def canonical_etf_source(row):
    """An OF listing alias requires explicit exchange plus a past listing date.

    No code prefix or fund name participates in the venue/type decision.
    Original etf_basic records are retained unchanged in the source audit.
    """
    symbol=str(row.get('ts_code',''))
    if re.fullmatch(r'\d{6}\.(SH|SZ)',symbol):
        if row.get('exchange') in {'SH','SZ'} and row['exchange']!=symbol.rsplit('.',1)[1]:return None
        return dict(row)
    if not re.fullmatch(r'\d{6}\.OF',symbol) or row.get('list_status')!='L' or row.get('exchange') not in {'SH','SZ'}:return None
    try:
        listed=datetime.strptime(str(row['list_date']),'%Y%m%d').date()
    except (ValueError,TypeError,KeyError):return None
    if listed>date.today():return None
    return {**row,'ts_code':symbol.split('.')[0]+'.'+row['exchange'],'source_ts_code':symbol}


def etf(conn,call):
    from core.a_share_master import plan_a_etf_master,apply_a_etf_master_plan
    rows=[]
    for status in ('L','D','P'):
        part=provider_rows(call,'etf_basic',list_status=status,limit=5000)
        if len(part)>=5000 or any(row.get('list_status')!=status for row in part):raise ValueError('ETF complete master status unavailable')
        rows.extend(part)
    if not rows or len({row['ts_code'] for row in rows})!=len(rows):raise ValueError('ETF master empty/duplicate')
    valid=[]
    for row in rows:
        canonical=canonical_etf_source(row)
        if canonical is not None:valid.append(canonical)
        else:quarantine(conn,'etf_basic',row,'not an actual exchange-listed canonical ETF identity')
    canonical_rows={}
    for row in valid:
        old=canonical_rows.get(row['ts_code'])
        if old is not None:
            if {k:v for k,v in old.items() if k!='source_ts_code'}!={k:v for k,v in row.items() if k!='source_ts_code'}:raise ValueError('Ambiguous official ETF listing aliases')
            if 'source_ts_code' not in row:canonical_rows[row['ts_code']]=row
        else:canonical_rows[row['ts_code']]=row
    valid=list(canonical_rows.values())
    plan=plan_a_etf_master(valid,_rows(conn,'SELECT * FROM core_instruments'))
    apply_a_etf_master_plan(conn.cursor(),conn,plan)
    return save_audit(conn,'etf_basic','CN',rows)


def hk(conn,call):
    from core.hk_product_master import plan_hk_master,apply_hk_master_plan,plan_hk_equity_master,apply_hk_equity_master_plan,HK_BASIC_EXTENDED_FIELDS,normalize_hk_etf_row
    source=[]
    for status in ('L','D','P'):
        rows=provider_rows(call,'hk_basic',list_status=status,fields=HK_BASIC_EXTENDED_FIELDS,limit=8000)
        if len(rows)>=8000 or any(row.get('list_status')!=status for row in rows):raise ValueError('HK master status/completeness')
        source.extend(rows)
    if not source:raise ValueError('No official HK master')
    # Existing product-role governance identifies only explicit ETF/index tokens.
    # Names/prefixes are never used as authoritative type evidence.
    valid=[]
    for row in source:
        if re.fullmatch(r'\d{5}\.HK',str(row.get('ts_code',''))):valid.append(row)
        else:quarantine(conn,'hk_basic',row,'noncanonical HK source identity')
    core=_rows(conn,"SELECT * FROM core_instruments WHERE market='HK'")
    product_plan=plan_hk_master([value for row in valid if (value:=normalize_hk_etf_row(row)) is not None],[],core,etf_ingest_complete=False,index_ingest_complete=False)
    apply_hk_master_plan(conn.cursor(),conn,product_plan)
    core=_rows(conn,"SELECT * FROM core_instruments WHERE market='HK'")
    plan=plan_hk_equity_master(valid,core,statuses_covered=('L',))
    apply_hk_equity_master_plan(conn.cursor(),conn,plan)
    return save_audit(conn,'hk_basic','LDP',source)


def indexes(conn,call):
    source=[]
    for venue in ('SSE','SZSE','CSI','SW'):
        from crawl.crawl_open_market_products import pages
        rows=pages(call,'index_basic',{'market':venue})
        if any(row.get('market') not in (None,venue) for row in rows):raise ValueError('Index market filter mismatch')
        source.extend(rows)
    if not source:raise ValueError('Official index master unavailable')
    seen=set()
    for row in source:
        symbol=row.get('ts_code','');match=re.fullmatch(r'([0-9A-Za-z_-]{1,16})\.(SH|SZ|CSI|SI)',symbol)
        if not match or not row.get('name'):
            quarantine(conn,'index_basic',row,'source index identity outside reviewed core grammar');continue
        if symbol in seen:continue
        seen.add(symbol);code,market=match.groups();existing=_rows(conn,'SELECT id,instrument_type,governance_flag,is_index FROM core_instruments WHERE symbol=%s OR (code=%s AND market=%s)',(symbol,code,market))
        if existing:
            if len(existing)!=1 or existing[0]['instrument_type']!='index' or existing[0]['is_index']!=1 or existing[0]['governance_flag']=='quarantine':continue
            conn.execute('UPDATE core_instruments SET name=%s WHERE id=%s',(str(row['name'])[:64],existing[0]['id']))
        else:
            conn.execute('INSERT INTO core_instruments(symbol,code,market,exchange,name,currency,is_index,asset_type,instrument_type,governance_flag,source_priority) VALUES(%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s)',(symbol,code,market,{'SH':'SSE','SZ':'SZSE'}.get(market),str(row['name'])[:64],'CNY','SW_INDEX' if market=='SI' else 'INDEX','index','active','index_basic'))
    conn.commit();return save_audit(conn,'index_basic','CN',source)


def calendar(conn,call,market,start,end):
    first,last=date.fromisoformat(start),date.fromisoformat(end)
    if market=='BJ' and first<date(2021,11,15):raise ValueError('BSE calendar cannot precede its actual 2021-11-15 opening')
    if first>last or (last-first).days>3660 or market not in {'SH','SZ','BJ','HK'}:raise ValueError('Calendar scope/window')
    output=[];left=first
    while left<=last:
        right=min(last,date(left.year,12,31))
        api='hk_tradecal' if market=='HK' else 'trade_cal'
        params=dict(start_date=left.strftime('%Y%m%d'),end_date=right.strftime('%Y%m%d'))
        if market!='HK':params['exchange']='SZSE' if market=='SZ' else 'SSE'
        rows=provider_rows(call,api,**params);expected={ (left+timedelta(days=n)).isoformat() for n in range((right-left).days+1)};seen={}
        for row in rows:
            day=date.fromisoformat(str(row['cal_date'])).isoformat()
            flag=row['is_open']
            if isinstance(flag,bool) or str(flag) not in {'0','1'} or day in seen or day not in expected:raise ValueError('Calendar date/open flag changed')
            if market!='HK' and row.get('exchange')!=params['exchange']:raise ValueError('Calendar exchange filter ignored')
            seen[day]=int(flag)
        if set(seen)!=expected:raise ValueError('Calendar must contain every actual calendar day, not weekday guesses')
        output.extend(dict(market=market,trade_date=day,is_trade_day=flag,holiday_name=None) for day,flag in sorted(seen.items()));left=right+timedelta(days=1)
    try:
        for row in output:conn.execute('INSERT INTO core_trade_calendar(market,trade_date,is_trade_day,holiday_name) VALUES(%s,%s,%s,NULL) ON CONFLICT(market,trade_date) DO UPDATE SET is_trade_day=excluded.is_trade_day',(market,row['trade_date'],row['is_trade_day']))
        conn.commit()
    except BaseException:conn.rollback();raise
    return save_audit(conn,'hk_tradecal' if market=='HK' else 'trade_cal:SSE-policy-BJ' if market=='BJ' else 'trade_cal',market,output)


def industry(conn,call,version):
    if version not in {'SW2014','SW2021'}:raise ValueError('Explicit classification version required')
    rows=[]
    for level in (1,2,3):
        part=provider_rows(call,'index_classify',level='L'+str(level),src=version,limit=2000)
        if not part or len(part)>=2000 or any(row.get('level')!='L'+str(level) or row.get('src') not in (None,version,'SW') for row in part):raise ValueError('Industry version/level changed')
        rows.extend(part)
    identities={str(row['industry_code']):row for row in rows}
    if len(identities)!=len(rows):raise ValueError('Duplicate versioned classification code')
    try:
        for level in (1,2,3):
            for row in rows:
                if row['level']!='L'+str(level):continue
                parent=row.get('parent_code');parent_id=None
                if level>1:
                    found=_rows(conn,'SELECT id FROM core_industry_classification WHERE standard=%s AND code=%s AND level=%s',(version,str(parent),level-1))
                    if len(found)!=1:raise ValueError('Unresolved exact industry parent')
                    parent_id=found[0]['id']
                conn.execute('INSERT INTO core_industry_classification(standard,level,code,name,parent_id) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(standard,level,code) DO UPDATE SET name=excluded.name,parent_id=excluded.parent_id',(version,level,str(row['industry_code']),row['industry_name'],parent_id))
        conn.commit()
    except BaseException:conn.rollback();raise
    return save_audit(conn,'index_classify',version,rows)


def classification(conn,version):
    rows=_rows(conn,"SELECT * FROM open_base_snapshot WHERE dataset='index_classify' AND scope_key=%s ORDER BY observed_at DESC,batch_id DESC LIMIT 1",(version,))
    if not rows:raise LookupError('Verified classification must be collected first')
    row=rows[0]
    if row['valid_until']<=time.time() or hashlib.sha256(row['payload_json'].encode()).hexdigest()!=row['payload_hash']:raise LookupError('Latest classification expired/corrupted')
    items=json.loads(row['payload_json'])
    if len(items)!=row['row_count']:raise LookupError('Classification manifest mismatch')
    return items


def industry_members(conn,call,index_symbol):
    """L3 membership dates are source facts, never copied onto L1/L2 parents."""
    dictionary=classification(conn,'SW2021')
    matches=[row for row in dictionary if row['index_code']==index_symbol and row['level']=='L3']
    if len(matches)!=1:raise ValueError('One explicit SW2021 L3 role required')
    node=matches[0];industry_rows=_rows(conn,"SELECT id FROM core_industry_classification WHERE standard='SW2021' AND level=3 AND code=%s",(str(node['industry_code']),))
    if len(industry_rows)!=1:raise LookupError('Versioned classification identity unavailable')
    from crawl.crawl_open_market_products import pages
    source=[];mapped=0
    try:
        for state in ('Y','N'):
            rows=pages(call,'index_member_all',{'l3_code':index_symbol,'is_new':state})
            for row in rows:
                if row.get('is_new') not in (None,state):raise ValueError('Membership query state ignored')
                row['is_new']=state
                if row.get('l3_code')!=index_symbol:raise ValueError('Membership source role/filter ignored')
                symbol=row.get('ts_code','');masters=_rows(conn,"SELECT id FROM core_instruments WHERE symbol=%s AND instrument_type='equity' AND is_index=0 AND currency='CNY' AND governance_flag<>'quarantine' AND market IN ('SH','SZ','BJ')",(symbol,))
                if len(masters)!=1:
                    quarantine(conn,'index_member_all',row,'security master missing; no code-prefix role inference')
                    if state=='Y':raise LookupError('Current member needs authoritative security-master refresh')
                    continue
                begin=date.fromisoformat(str(row['in_date'])).isoformat();raw_end=row.get('out_date');end=date.fromisoformat(str(raw_end)).isoformat() if raw_end else None
                if begin>date.today().isoformat() or (end is not None and end<begin):raise ValueError('Membership dates invalid')
                if state=='Y' and end is not None and end<date.today().isoformat():raise ValueError('Current-member filter ignored')
                conn.execute('INSERT INTO core_instrument_industry_map(instrument_id,industry_id,standard,level,effective_date,expire_date) VALUES(%s,%s,%s,3,%s,%s) ON CONFLICT(instrument_id,standard,level,effective_date) DO UPDATE SET industry_id=excluded.industry_id,expire_date=excluded.expire_date',(masters[0]['id'],industry_rows[0]['id'],'SW2021',begin,end));mapped+=1
            source.extend(rows)
        if source and not mapped:raise LookupError('No verified membership identities for this L3')
        conn.commit()
    except BaseException:conn.rollback();raise
    result=save_audit(conn,'index_member_all:SW2021',index_symbol,source,verified_empty=not source)
    if not source:result['verified_empty']=True
    result['mapped_count']=mapped;result['row_count']=mapped
    return result
