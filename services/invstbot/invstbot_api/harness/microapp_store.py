"""Micro-app authority pinned to a private budget root and isolated actor.

The ordinary chat root is a budget/lease identity only. Product state, source
version and worker epoch remain owned by the existing micro-app domain.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from app.db import get_conn,transaction_scope,_is_mysql_conn
from app.mybot_harness_binding import pin_run
from app.mybot_turn_store import ensure_turn,_owned,_state,_release,_event
from app.time_semantics import format_utc_storage,parse_timestamp,utc_now
from .contracts import digest
from .store import EngineConflict

ORIGIN='microapp_build'
ACTOR_ICON='__invstbot_microapp_actor_v1__'
_ACTIVE={'queued','running','validating','interrupted'}
_ROLLOUT=(False,frozenset())


def microapp_enabled_for(user_id):
    enabled,allowed=_ROLLOUT
    return bool(enabled and (allowed is None or int(user_id) in allowed))


def microapp_schema(mysql=False):
    ident='VARCHAR(32) COLLATE utf8mb4_bin' if mysql else 'TEXT COLLATE BINARY'
    text='MEDIUMTEXT' if mysql else 'TEXT'
    tail=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if mysql else ''
    keys=',KEY idx_microapp_domain_active(status,root_run_id),KEY idx_microapp_domain_owner(user_id,app_id)' if mysql else ''
    sql=f'''
CREATE TABLE IF NOT EXISTS invstbot_microapp_actor (
 app_id {ident} PRIMARY KEY,user_id BIGINT NOT NULL,source_bot_id BIGINT NULL,
 execution_bot_id BIGINT NOT NULL UNIQUE,created_at VARCHAR(40) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS invstbot_microapp_run (
 micro_run_id {ident} PRIMARY KEY,root_run_id BIGINT NOT NULL UNIQUE,app_id {ident} NOT NULL,
 user_id BIGINT NOT NULL,source_bot_id BIGINT NULL,execution_bot_id BIGINT NOT NULL,
 runtime_version VARCHAR(128) NOT NULL,instance_id VARCHAR(128) NOT NULL,
 mode VARCHAR(16) NOT NULL,base_run_id {ident} NULL,base_version BIGINT NULL,base_hash CHAR(64) NULL,
 request_hash CHAR(64) NOT NULL,domain_epoch BIGINT NOT NULL DEFAULT 0,
 worker_token VARCHAR(64) NULL,workspace {text} NOT NULL,status VARCHAR(24) NOT NULL,
 terminal_json {text} NULL,error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL{keys}
){tail};
'''
    if not mysql:sql+='CREATE INDEX IF NOT EXISTS idx_microapp_domain_active ON invstbot_microapp_run(status,root_run_id);\nCREATE INDEX IF NOT EXISTS idx_microapp_domain_owner ON invstbot_microapp_run(user_id,app_id);\n'
    return sql


def _suffix(conn):return ' FOR UPDATE' if _is_mysql_conn(conn) else ''


def _missing(exc):
    return isinstance(exc,sqlite3.OperationalError) and (exc.args and exc.args[0]==1146 or 'no such table:' in str(exc).lower())


def get_micro_binding(conn,root_run_id,locking=False):
    try:row=conn.execute('SELECT * FROM invstbot_microapp_run WHERE root_run_id=?'+(_suffix(conn) if locking else ''),(int(root_run_id),)).fetchone()
    except Exception as exc:
        if _missing(exc):return None
        raise
    return dict(row) if row else None


def get_micro_run_binding(conn,micro_run_id,locking=False):
    try:row=conn.execute('SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?'+(_suffix(conn) if locking else ''),(micro_run_id,)).fetchone()
    except Exception as exc:
        if _missing(exc):return None
        raise
    return dict(row) if row else None


def _failure_base_row(conn, app_id, user_id, run_id):
    """A failed run's continuation seed counts as a base, not as a green candidate."""
    if not run_id:
        return None
    from app.micro_research_store import _failure_baseline
    from app.micro_research_validation import package_fingerprint
    row = conn.execute("SELECT status, error, self_test FROM micro_research_run WHERE id=? AND app_id=? AND user_id=?",
                       (run_id, app_id, user_id)).fetchone()
    seed = _failure_baseline(row)
    if not seed:
        return None
    return {"artifact_hash": package_fingerprint(seed["files"])}


def guard_micro_domain(conn,root_run_id,*,locking=True,require_active=True):
    first=get_micro_binding(conn,root_run_id)
    if first is None:raise EngineConflict('MICRO_DOMAIN_NOT_FOUND')
    root=_owned(conn,first['user_id'],first['execution_bot_id'],first['root_run_id'],locking=locking)
    state=_state(conn,first['user_id'],first['execution_bot_id'],first['root_run_id'],locking=locking)
    suffix=_suffix(conn) if locking else ''
    shared=' LOCK IN SHARE MODE' if locking and _is_mysql_conn(conn) else ''
    source=None
    if first['source_bot_id'] is not None:
        source=conn.execute('SELECT enabled FROM mybot WHERE id=? AND user_id=?'+shared,(first['source_bot_id'],first['user_id'])).fetchone()
    user=conn.execute('SELECT enabled FROM user WHERE id=?'+shared,(first['user_id'],)).fetchone()
    app=conn.execute('SELECT * FROM micro_research_app WHERE id=? AND user_id=?'+suffix,(first['app_id'],first['user_id'])).fetchone()
    run=conn.execute('SELECT * FROM micro_research_run WHERE id=? AND app_id=? AND user_id=?'+suffix,(first['micro_run_id'],first['app_id'],first['user_id'])).fetchone()
    row=get_micro_binding(conn,root_run_id,locking=locking)
    actor=conn.execute('SELECT * FROM invstbot_microapp_actor WHERE app_id=?'+suffix,(row['app_id'],)).fetchone()
    session=conn.execute('SELECT * FROM micro_research_session WHERE run_id=? AND app_id=? AND user_id=?'+suffix,(row['micro_run_id'],row['app_id'],row['user_id'])).fetchone()
    source_active=row['source_bot_id'] is None or bool(source and source['enabled']==1)
    app_active=bool(app and run and app['deleted_at'] is None and app['latest_run_id']==row['micro_run_id']
        and app['bot_id']==row['source_bot_id'] and run['bot_id']==row['source_bot_id'] and user and user['enabled']==1 and source_active
        and actor and actor['user_id']==row['user_id'] and actor['execution_bot_id']==row['execution_bot_id']
        and actor['source_bot_id']==row['source_bot_id'] and root.get('origin')==ORIGIN)
    base_valid=True
    if row['mode']=='continue':
        if row['base_version'] is not None:
            base=conn.execute('SELECT artifact_hash FROM micro_research_version WHERE app_id=? AND version=?'+suffix,(row['app_id'],row['base_version'])).fetchone()
        else:
            base=conn.execute('SELECT artifact_hash FROM micro_research_candidate WHERE app_id=? AND user_id=? AND run_id=?'+suffix,(row['app_id'],row['user_id'],row['base_run_id'])).fetchone()
            if base is None:
                base=conn.execute("SELECT v.artifact_hash FROM micro_research_version v JOIN micro_research_run r ON r.id=v.run_id AND r.app_id=v.app_id "
                    "WHERE v.app_id=? AND v.run_id=? AND r.user_id=? AND r.status IN ('saved','published')"+suffix,(row['app_id'],row['base_run_id'],row['user_id'])).fetchone()
            if base is None:
                base=_failure_base_row(conn,row['app_id'],row['user_id'],row['base_run_id'])
        base_valid=bool(base and base['artifact_hash']==row['base_hash'])
    dates=[parse_timestamp(session[key]) if session else None for key in ('lease_expires_at','deadline')]
    epoch_valid=bool(session and row['domain_epoch']==session['epoch'] and row['worker_token'] and row['worker_token']==session['worker_token'] and row['workspace']==session['workspace'])
    active=bool(app_active and base_valid and run['status']=='running' and row['status'] in {'running','validating'}
        and epoch_valid and all(dates) and min(dates)>utc_now() and root['status']=='running'
        and state['phase'] in {'planning','running','finalizing'} and state['outcome'] is None)
    row.update(active=active,app_active=app_active,base_valid=base_valid,session_active=epoch_valid,
        domain_worker={'epoch':row['domain_epoch'],'token':row['worker_token']},domain_workspace=row['workspace'],
        prompt=run['prompt'] if run else '',progress=json.loads(run['progress']) if run else [],
        root=dict(root),turn=state,micro=dict(run) if run else None,app=dict(app) if app else None,
        session=dict(session) if session else None)
    if require_active and not active:raise EngineConflict('MICRO_DOMAIN_REVOKED')
    return row


class MicroAppStore:
    @staticmethod
    def has_unknown_io(conn,root_run_id):
        from .io_state import has_unresolved_io
        return has_unresolved_io(conn,root_run_id)

    @staticmethod
    def park(conn,row,reason='MICRO_RESUME_REQUIRED'):
        state=row['turn']
        if state['phase'] not in {'paused','completed','partial','failed','cancelled'}:
            _release(conn,state,'paused');_event(conn,state,'turn.paused',{'reason_code':reason})
        now=format_utc_storage()
        conn.execute("UPDATE invstbot_microapp_run SET status='interrupted',error_code=?,updated_at=? WHERE root_run_id=?",(reason,now,row['root_run_id']))
        conn.execute('UPDATE micro_research_session SET worker_token=NULL,lease_expires_at=?,updated_at=? WHERE run_id=?',(now,now,row['micro_run_id']))
        conn.execute('UPDATE micro_research_run SET lease_expires_at=?,updated_at=? WHERE id=?',(now,now,row['micro_run_id']))

    def resume(self,user_id,app_id,micro_run_id):
        with transaction_scope() as conn:
            first=get_micro_run_binding(conn,micro_run_id)
            if not first or first['user_id']!=int(user_id) or first['app_id']!=app_id:raise EngineConflict('MICRO_DOMAIN_NOT_FOUND')
            row=guard_micro_domain(conn,first['root_run_id'],require_active=False)
            if not row['app_active'] or not row['base_valid'] or row['status']!='interrupted' or row['turn']['phase']!='paused' or not row['session'] or parse_timestamp(row['session']['deadline'])<=utc_now():
                raise EngineConflict('MICRO_RESUME_NOT_AVAILABLE')
            _release(conn,row['turn'],'queued');_event(conn,row['turn'],'turn.queued',{'reason_code':'microapp_owner_resume'})
            conn.execute("UPDATE invstbot_microapp_run SET status='queued',error_code=NULL,updated_at=? WHERE root_run_id=?",(format_utc_storage(),row['root_run_id']))
            return row

    @staticmethod
    def lock_actor(conn,user_id,app_id):
        actor=conn.execute('SELECT execution_bot_id FROM invstbot_microapp_actor WHERE app_id=? AND user_id=?',(app_id,user_id)).fetchone()
        if actor:conn.execute('SELECT id FROM mybot WHERE id=? AND user_id=?'+_suffix(conn),(actor['execution_bot_id'],user_id)).fetchone()
        app=conn.execute('SELECT bot_id FROM micro_research_app WHERE id=? AND user_id=?',(app_id,user_id)).fetchone()
        if app and app['bot_id'] is not None:
            conn.execute('SELECT id FROM mybot WHERE id=? AND user_id=?'+(' LOCK IN SHARE MODE' if _is_mysql_conn(conn) else ''),(app['bot_id'],user_id)).fetchone()

    def admit(self,conn,*,user_id,app_id,micro_run_id,endpoint,runtime_pin):
        from app import micro_research_store as product
        uid=int(user_id);suffix=_suffix(conn)
        user=conn.execute('SELECT id,enabled FROM user WHERE id=?'+suffix,(uid,)).fetchone()
        if not user or user['enabled']!=1:raise EngineConflict('MICRO_USER_DISABLED')
        app=product._own(conn,uid,app_id,lock=True);run=product._run(conn,uid,app_id,micro_run_id)
        if app['id']!=app_id or run['id']!=micro_run_id:raise EngineConflict('MICRO_IDENTITY_INVALID')
        if run['status']!='queued' or app['latest_run_id']!=micro_run_id:raise EngineConflict('MICRO_DOMAIN_REVOKED')
        source=app['bot_id']
        if source is not None:
            bot=conn.execute('SELECT enabled,icon FROM mybot WHERE id=? AND user_id=?'+(' LOCK IN SHARE MODE' if _is_mysql_conn(conn) else ''),(source,uid)).fetchone()
            if not bot or bot['enabled']!=1 or bot['icon']==ACTOR_ICON:raise EngineConflict('MICRO_SOURCE_BOT_DISABLED')
        meta=json.loads(run['progress'])[0];mode='continue' if meta.get('mode')=='continue' else 'create'
        version=meta.get('base_version') if mode=='continue' else None;base_run=meta.get('base_run_id') if mode=='continue' else None
        base_hash=None
        if mode=='continue':
            base=conn.execute('SELECT artifact_hash FROM micro_research_version WHERE app_id=? AND version=?'+suffix,(app_id,version)).fetchone() if version else conn.execute('SELECT artifact_hash FROM micro_research_candidate WHERE run_id=? AND app_id=? AND user_id=?'+suffix,(base_run,app_id,uid)).fetchone()
            if base is None and base_run:
                base=conn.execute("SELECT v.artifact_hash FROM micro_research_version v JOIN micro_research_run r ON r.id=v.run_id AND r.app_id=v.app_id WHERE v.app_id=? AND v.run_id=? AND r.user_id=? AND r.status IN ('saved','published')"+suffix,(app_id,base_run,uid)).fetchone()
            if base is None and base_run:
                base=_failure_base_row(conn,app_id,uid,base_run)
            if base is None:raise EngineConflict('MICRO_BASE_CHANGED')
            base_hash=base['artifact_hash']
            if meta.get('base_artifact_hash') and meta['base_artifact_hash']!=base_hash:raise EngineConflict('MICRO_BASE_CHANGED')
        request_hash=digest({'app_id':app_id,'micro_run_id':micro_run_id,'prompt':run['prompt'],'mode':mode,'base_run_id':base_run,'base_version':version,'base_hash':base_hash})
        old=get_micro_run_binding(conn,micro_run_id,locking=True)
        if old:
            if old['request_hash']!=request_hash or old['runtime_version']!=runtime_pin:raise EngineConflict('IDEMPOTENCY_CONFLICT')
            return old
        actor=conn.execute('SELECT * FROM invstbot_microapp_actor WHERE app_id=?'+suffix,(app_id,)).fetchone()
        now=format_utc_storage()
        if actor is None:
            cur=conn.execute('INSERT INTO mybot(user_id,name,persona,enabled,expert_mounted,icon) VALUES(?,?,?,1,0,?)',(uid,'microapp_'+app_id,'Internal micro-app execution authority',ACTOR_ICON))
            bid=int(cur.lastrowid)
            conn.execute('INSERT INTO invstbot_microapp_actor(app_id,user_id,source_bot_id,execution_bot_id,created_at) VALUES(?,?,?,?,?)',(app_id,uid,source,bid,now))
        else:
            if actor['user_id']!=uid or actor['source_bot_id']!=source:raise EngineConflict('MICRO_SOURCE_CHANGED')
            bid=actor['execution_bot_id']
        cur=conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin,execution_lease_until) VALUES(?,?,'queued',?,?,?)",(uid,bid,run['prompt'],ORIGIN,run['lease_expires_at']))
        rid=int(cur.lastrowid)
        ensure_turn(uid,bid,rid,text=run['prompt'],origin=ORIGIN,expires_at=run['lease_expires_at'])
        pin_run(uid,bid,rid,runtime_backend='agim',runtime_version=runtime_pin,protocol_version=1,billing_owner='model_proxy_attempt_v1')
        conn.execute("INSERT INTO invstbot_microapp_run(micro_run_id,root_run_id,app_id,user_id,source_bot_id,execution_bot_id,runtime_version,instance_id,mode,base_run_id,base_version,base_hash,request_hash,workspace,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?)",
            (micro_run_id,rid,app_id,uid,source,bid,runtime_pin,endpoint.instance_id,mode,base_run,version,base_hash,request_hash,run['workspace'],now,now))
        return get_micro_binding(conn,rid)

    def claim_domain(self,ctrl):
        from app.micro_research_session import claim_coding_session
        with transaction_scope() as conn:
            ctrl._guard(conn)
            row=guard_micro_domain(conn,ctrl.run_id,require_active=False)
            if not row['app_active'] or not row['base_valid'] or row['micro']['status'] not in {'queued','running'}:raise EngineConflict('MICRO_DOMAIN_REVOKED')
            if row['active']:return row
            claim=claim_coding_session(row['user_id'],row['app_id'],row['micro_run_id'])
            if claim is None:raise EngineConflict('SESSION_CONFLICT')
            conn.execute("UPDATE invstbot_microapp_run SET domain_epoch=?,worker_token=?,workspace=?,status='running',updated_at=? WHERE root_run_id=?",
                (claim['worker']['epoch'],claim['worker']['token'],claim['workspace'],format_utc_storage(),ctrl.run_id))
            conn.execute('UPDATE mybot_turn_state SET expires_at=? WHERE run_id=?',(claim['deadline'],ctrl.run_id))
            return guard_micro_domain(conn,ctrl.run_id)

    def renew(self,root_run_id):
        from app.micro_research_session import heartbeat_coding_session
        with transaction_scope() as conn:
            row=guard_micro_domain(conn,root_run_id)
            if not heartbeat_coding_session(row['user_id'],row['app_id'],row['micro_run_id'],row['domain_worker']):raise EngineConflict('MICRO_DOMAIN_REVOKED')
            return row

    def revoke(self,root_run_id,*,reason='MICRO_DOMAIN_REVOKED',status='cancelled'):
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        with transaction_scope() as conn:
            row=guard_micro_domain(conn,root_run_id,require_active=False)
            state=row['turn']
            if state['phase'] not in {'completed','partial','failed','cancelled'}:
                _release(conn,state,'cancelled' if status=='cancelled' else 'failed','cancelled' if status=='cancelled' else 'failed')
                _event(conn,state,'turn.cancelled' if status=='cancelled' else 'turn.failed',{'reason_code':reason})
            conn.execute('UPDATE invstbot_microapp_run SET status=?,error_code=?,updated_at=? WHERE root_run_id=? AND status IN (?,?,?,?)',
                (status,reason,format_utc_storage(),root_run_id,*sorted(_ACTIVE)))
            ModelAttemptLedger().release_final_hold(row['user_id'],row['execution_bot_id'],root_run_id)
            return row

    def active(self,limit=100,after_run_id=0):
        with get_conn() as conn:
            try:
                rows=conn.execute("SELECT * FROM invstbot_microapp_run WHERE status IN ('queued','running','validating','interrupted') AND root_run_id>? ORDER BY root_run_id LIMIT ?",(int(after_run_id),min(100,int(limit)))).fetchall()
                if not rows and after_run_id:rows=conn.execute("SELECT * FROM invstbot_microapp_run WHERE status IN ('queued','running','validating','interrupted') ORDER BY root_run_id LIMIT ?",(min(100,int(limit)),)).fetchall()
                return [dict(row) for row in rows]
            except Exception as exc:
                if _missing(exc):return []
                raise


def install_microapp_admission(settings,env):
    global _ROLLOUT
    from app.service_role import register_microapp_admission_hook
    from app import micro_research_store as product
    from fastapi import HTTPException
    from invstbot_api.agent_gateway.ledger import _transaction_retry
    enabled=str(env.get('INVSTBOT_MICROAPP_HARNESS_ENABLED','')).lower() in {'1','true'}
    ids=str(env.get('INVSTBOT_MICROAPP_USER_IDS','')).strip()
    allowed=None if ids=='*' else frozenset(int(value) for value in ids.split(',') if value.strip())
    if allowed is not None and any(uid<1 for uid in allowed):raise ValueError('invalid micro-app rollout users')
    _ROLLOUT=(enabled and settings is not None,allowed)
    owner=MicroAppStore()
    @_transaction_retry
    def admit(user,app_id,*,prompt=None,instruction=None,base_run_id=None,base_version=None,run_id=None,source_hints=None,restart=False,attachments=None):
        uid=int(user['id'])
        if run_id is not None:
            with get_conn() as conn:old=get_micro_run_binding(conn,run_id)
            if old is None:return None
            if old['user_id']!=uid or old['app_id']!=app_id:raise HTTPException(404,'应用不存在')
            if settings is None:raise HTTPException(503,'应用服务暂时不可用，请稍后恢复')
            try:settings.endpoint_for(runtime_pin=old['runtime_version'],instance_id=old['instance_id'])
            except ValueError:raise HTTPException(503,'应用服务暂时不可用，请稍后恢复') from None
            try:owner.resume(uid,app_id,run_id)
            except EngineConflict:raise HTTPException(409,'应用状态已变化，请刷新后重试') from None
            return product.get_run(uid,app_id,run_id)
        if not enabled or (allowed is not None and uid not in allowed):return None
        if settings is None:raise HTTPException(503,'应用服务暂时不可用，请稍后重试')
        accepted=None
        try:
            with transaction_scope() as conn:
                owner.lock_actor(conn,uid,app_id)
                accepted=product.create_run(uid,app_id,prompt,instruction=instruction,base_run_id=base_run_id,base_version=base_version,queued_for_control=True,source_hints=source_hints,restart=restart,attachments=attachments)
                owner.admit(conn,user_id=uid,app_id=app_id,micro_run_id=accepted['id'],endpoint=settings.primary,runtime_pin=settings.runtime_pin(settings.primary))
                return product.get_run(uid,app_id,accepted['id'])
        except EngineConflict:
            if accepted is not None:product._remove_workspace(uid,app_id,accepted['id'])
            raise HTTPException(409,'应用状态已变化，请刷新后重试') from None
        except BaseException:
            if accepted is not None:product._remove_workspace(uid,app_id,accepted['id'])
            raise
    register_microapp_admission_hook(admit)
    return owner
