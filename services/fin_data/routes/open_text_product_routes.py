"""Native, indexed read-only subsets of persisted research, news and announcements."""
from __future__ import annotations
from datetime import date, datetime
import json
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql

router=APIRouter(prefix='/api/open-data/v1/text-products',tags=['open-data-source'])


def literal(value):return '%'+value.replace('!','!!').replace('%','!%').replace('_','!_')+'%'


def stamp(value):
    return value.isoformat(sep=' ') if isinstance(value,datetime) else str(value)


def query_rows(conn,kind,*,start,end,stock_code=None,title=None,record_id=None,institution=None,page=1,page_size=100):
    from open_products import text_native
    authority={'news':'open_text_news_batch','research':'open_research_snapshot',
               'institutions':'open_research_snapshot','announcements':'open_announcement_catalog_batch'}.get(kind)
    if authority is None:raise ValueError('unsupported text product')
    probe=conn.cursor();has_native=False
    try:
        probe.execute('SELECT 1 FROM '+authority+' LIMIT 1')
        has_native=probe.fetchone() is not None
    except Exception as exc:
        missing=(getattr(exc,'args',())[0:1]==(1146,) or ('no such table: '+authority) in str(exc))
        if not missing:raise
    finally:
        close=getattr(probe,'close',None)
        if close:close()
    if has_native:
        # Once native authority exists, absent/corrupt subordinate indexes and
        # empty/expired generations cannot escape through an old legacy table.
        return text_native.read(conn,kind,start=start,end=end,stock_code=stock_code,title=title,record_id=record_id,institution=institution,page=page,page_size=page_size)
    start=start or '2020-01-01';end=end or datetime.now().isoformat(sep=' ',timespec='seconds')
    if kind=='institutions':
        expression="JSON_EXTRACT(summary_json,'$.orgCode')"
        if is_mysql():expression='JSON_UNQUOTE('+expression+')'
        params=[]
        where='summary_json IS NOT NULL'
        if title:
            where+=" AND institution LIKE %s ESCAPE '!'";params.append(literal(title))
        subquery=f"SELECT {expression} AS org_code,MAX(id) AS latest_id FROM text_research_report WHERE {where} GROUP BY {expression} HAVING org_code IS NOT NULL AND org_code<>''"
        cur=conn.cursor()
        cur.execute('SELECT COUNT(*) AS n FROM ('+subquery+') publishers',tuple(params));total=int(cur.fetchone()['n'])
        if total==0:raise LookupError('product_window_incomplete')
        cur.execute('SELECT publishers.org_code,t.institution FROM ('+subquery+') publishers JOIN text_research_report t ON t.id=publishers.latest_id ORDER BY publishers.org_code LIMIT %s OFFSET %s',(*params,page_size,(page-1)*page_size))
        rows=[dict(institutionCode=str(row['org_code']),institutionName=row['institution']) for row in cur.fetchall()]
        return dict(source='native_text_v1',kind=kind,items=rows,total=total,page=page,page_size=page_size)
    tables={'news':('text_news_flash','create_time'),'research':('text_research_report','publish_date'),
            'announcements':('text_announcement','publish_date')}
    if kind not in tables:raise ValueError('unsupported text product')
    table,column=tables[kind];params=[start,end]
    where=f't.{column}>=%s AND t.{column}<=%s'
    join=''
    security=None
    if stock_code:
        if kind=='news':raise ValueError('news entity mapping is not verified')
        field='symbol' if '.' in stock_code else 'code'
        master_cursor=conn.cursor()
        master_cursor.execute('SELECT id,code,symbol FROM core_instruments WHERE '+field+"=%s AND instrument_type='equity' AND market IN ('SH','SZ','BJ') AND currency='CNY' AND is_index=0 AND governance_flag='active' LIMIT 2",(stock_code,))
        matches=[dict(row) for row in master_cursor.fetchall()]
        if len(matches)!=1:raise LookupError('security_identity_unverified')
        security=matches[0]
        join=' JOIN core_instruments i ON i.id=t.instrument_id'
        where+=' AND i.id=%s'
        params.append(security['id'])
    if title:
        where+=" AND t.title LIKE %s ESCAPE '!'";params.append(literal(title))
    if record_id:
        if kind!='announcements':raise ValueError('record selector not supported')
        where+=' AND t.id=%s';params.append(record_id)
    if institution:
        if kind!='research':raise ValueError('institution selector not supported')
        # orgCode comes directly from the publisher record, not a guessed name.
        expression="JSON_EXTRACT(t.summary_json,'$.orgCode')"
        if is_mysql():expression='JSON_UNQUOTE('+expression+')'
        where+=' AND '+expression+'=%s';params.append(institution)
    cur=conn.cursor()
    cur.execute(f'SELECT COUNT(*) AS n FROM {table} t'+join+' WHERE '+where,tuple(params));total=int(cur.fetchone()['n'])
    if total==0:
        # Legacy text crawlers have no complete-window manifest. An empty local
        # slice cannot prove that no announcement/report exists at the source.
        raise LookupError('product_window_incomplete')
    columns={'news':'t.id,t.title,t.summary,t.create_time',
             'research':'t.report_id,t.title,t.institution,t.author,t.publish_date,t.summary_json',
             'announcements':'t.id,t.ann_id,t.title,t.publish_date,t.url'}[kind]
    cur.execute(f'SELECT {columns} FROM {table} t'+join+' WHERE '+where+f' ORDER BY t.{column} DESC,t.id DESC LIMIT %s OFFSET %s',(*params,page_size,(page-1)*page_size))
    items=[]
    for raw in cur.fetchall():
        row=dict(raw)
        if kind=='news':
            item=dict(newsId=row['id'],title=row['title'],summary=row['summary'],date=stamp(row['create_time']))
        elif kind=='research':
            item=dict(reportId=row['report_id'],title=row['title'],institutionName=row['institution'],
                      author=row['author'],date=str(row['publish_date']))
        else:
            item=dict(announcementId=int(row['id']),guid=row['ann_id'],title=row['title'],date=str(row['publish_date']))
            url=str(row.get('url') or '')
            if url.startswith('finalpage/'):
                item['attachmentUrl']='https://static.cninfo.com.cn/'+url
            elif url.startswith(('https://static.cninfo.com.cn/','https://disc.static.szse.cn/','https://www.sse.com.cn/')):
                item['attachmentUrl']=url
        if security:item['stockCode']=security['code']
        items.append({k:v for k,v in item.items() if v is not None})
    result=dict(source='native_text_v1',kind=kind,items=items,total=total,page=page,page_size=page_size)
    if security:result['security']=dict(code=security['code'],symbol=security['symbol'])
    return result


@router.get('/{kind}')
def text_product(kind:str,start:str|None=Query(None,max_length=19),end:str|None=Query(None,max_length=19),
                 stock_code:str|None=Query(None,pattern=r'^\d{6}(?:\.(?:SH|SZ|BJ))?$'),
                 title:str|None=Query(None,max_length=200),record_id:int|None=Query(None,ge=1,le=2147483647),
                 institution:str|None=Query(None,max_length=64),page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    try:
        if start is not None:datetime.fromisoformat(start)
        if end is not None:datetime.fromisoformat(end)
        if start is not None and end is not None and start>end:raise ValueError('reversed window')
    except ValueError:return JSONResponse(status_code=400,content={'error':'invalid_window'})
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return query_rows(conn,kind,start=start,end=end,stock_code=stock_code,title=title,record_id=record_id,
                          institution=institution,page=page,page_size=page_size)
    except LookupError:return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
    except ValueError:return JSONResponse(status_code=400,content={'error':'invalid_product_query'})
    except Exception as exc:
        if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table' in str(exc).lower():
            return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
