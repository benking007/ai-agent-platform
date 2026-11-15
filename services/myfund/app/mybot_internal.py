"""Internal execution actors are never public Bot resources."""
import re
import sqlite3

from fastapi import Depends,HTTPException,Request
from .auth import get_current_user
from .db import get_conn,_is_mysql_conn
from .mybot_harness_binding import _database_identity

_READY=set()


def actor_table_ready(conn):
    key=_database_identity(conn)
    if _is_mysql_conn(conn):key=(*key,getattr(getattr(conn,'_raw',None),'db',None))
    if key in _READY:return True
    try:conn.execute('SELECT app_id,user_id,execution_bot_id FROM invstbot_microapp_actor LIMIT 0')
    except sqlite3.OperationalError as exc:
        if (exc.args and exc.args[0]==1146) or 'no such table:' in str(exc).lower():return False
        raise
    _READY.add(key);return True


def internal_actor(conn,bot_id):
    return actor_table_ready(conn) and conn.execute('SELECT app_id FROM invstbot_microapp_actor WHERE execution_bot_id=?',(int(bot_id),)).fetchone() is not None


def public_bot_predicate(conn,alias='mybot'):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',alias):raise ValueError('invalid trusted SQL alias')
    return f'NOT EXISTS (SELECT 1 FROM invstbot_microapp_actor internal_actor WHERE internal_actor.execution_bot_id={alias}.id)' if actor_table_ready(conn) else '1=1'


async def reject_internal_actor(request:Request,user:dict=Depends(get_current_user)):
    value=request.path_params.get('bot_id')
    if value is None:return
    try:bot_id=int(value)
    except (ValueError,TypeError):return
    import asyncio
    def check():
        with get_conn() as conn:
            if internal_actor(conn,bot_id):raise HTTPException(404,'bot 不存在')
    await asyncio.to_thread(check)


def native_micro_bound(conn,run_id):
    try:row=conn.execute('SELECT root_run_id FROM invstbot_microapp_run WHERE micro_run_id=?',(str(run_id),)).fetchone()
    except sqlite3.OperationalError as exc:
        if (exc.args and exc.args[0]==1146) or 'no such table:' in str(exc).lower():return False
        raise
    return row is not None


def legacy_micro_predicate(conn,alias='r'):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',alias):raise ValueError('invalid trusted SQL alias')
    try:conn.execute('SELECT micro_run_id FROM invstbot_microapp_run LIMIT 0')
    except sqlite3.OperationalError as exc:
        if (exc.args and exc.args[0]==1146) or 'no such table:' in str(exc).lower():return '1=1'
        raise
    return f'NOT EXISTS (SELECT 1 FROM invstbot_microapp_run native_micro WHERE native_micro.micro_run_id={alias}.id)'


def native_micro_accounting(conn,run_id):
    if not native_micro_bound(conn,run_id):return None
    root=conn.execute('SELECT root_run_id FROM invstbot_microapp_run WHERE micro_run_id=?',(str(run_id),)).fetchone()['root_run_id']
    totals=conn.execute("SELECT COALESCE(SUM(CASE WHEN status='settled' THEN actual_input ELSE 0 END),0) AS input_tokens,"
        "COALESCE(SUM(CASE WHEN status='settled' THEN actual_output ELSE 0 END),0) AS output_tokens,"
        "COALESCE(SUM(CASE WHEN status='settled' THEN cached_input ELSE 0 END),0) AS cached_input_tokens,"
        "COALESCE(SUM(total_points),0) AS points,COALESCE(SUM(CASE WHEN status IN ('sending','unknown') THEN 1 ELSE 0 END),0) AS unknown_calls "
        "FROM invstbot_model_attempt WHERE run_id=?",(root,)).fetchone()
    return {'usage':{key:int(totals[key]) for key in ('input_tokens','output_tokens','cached_input_tokens')},
        'billing':{'status':'settled' if not totals['unknown_calls'] else 'usage_pending','points':int(totals['points']),
            'refunded_points':0,'billing_owner':'model_proxy_attempt_v1','unknown_calls':int(totals['unknown_calls'])},'billing_owner':'model_proxy_attempt_v1'}
