"""Authoritative depth-one child identities and shared-root admission.

A child is not another product run or a second points balance. Immutable wire
identity is separate from the Control monitor lease. Every live authorization
rechecks the original parent owner/fence/task, never substitutes today's owner.
"""
from __future__ import annotations
import base64
from datetime import timedelta
import hashlib
import json
import re
import uuid

from app.db import get_conn,transaction_scope,_is_mysql_conn
from app.mybot_harness_binding import get_execution_binding,get_run_binding
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import _owned,_state
from app.time_semantics import utc_now,parse_timestamp
from .contracts import canonical_bytes,validate,utc_millis
from .store import EngineConflict

_ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z')
_ACTIVE=frozenset({'queued','preparing','accepted','running'})
_TERMINAL=frozenset({'closed','cancelled','unknown','quarantined'})
_REFS=('input_ref','plan_ref','capabilities_ref','policy_ref','limits_ref','model_binding_ref')
_LINEAGE=('parent_run_id','parent_execution_id','parent_fencing_token','child_id','root_budget_ref','task_slice_ref','depth')


def child_schema(mysql=False):
    ident='VARCHAR(128) COLLATE utf8mb4_bin' if mysql else 'TEXT COLLATE BINARY'
    text='MEDIUMTEXT' if mysql else 'TEXT'
    tail=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if mysql else ''
    keys=',KEY idx_harness_child_pending(status,control_lease_until),KEY idx_harness_child_parent(parent_execution_id,status)' if mysql else ''
    return f'''
CREATE TABLE IF NOT EXISTS invstbot_harness_child (
 execution_id {ident} PRIMARY KEY, child_id {ident} NOT NULL,command_id {ident} NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,parent_run_id BIGINT NOT NULL,
 parent_execution_id {ident} NOT NULL,parent_execution_owner {ident} NOT NULL,parent_fencing_token BIGINT NOT NULL,
 session_id {ident} NOT NULL,execution_owner {ident} NOT NULL,fencing_token BIGINT NOT NULL,issued_fencing_token BIGINT NOT NULL,
 runtime_version VARCHAR(191) NOT NULL,protocol_version INT NOT NULL,billing_owner VARCHAR(64) NOT NULL,instance_id {ident} NOT NULL,
 goal_revision BIGINT NOT NULL,plan_version BIGINT NOT NULL,task_id {ident} NOT NULL,task_revision BIGINT NOT NULL,task_state_version BIGINT NOT NULL,
 root_budget_ref {ident} NOT NULL,task_slice_ref {ident} NOT NULL,depth INT NOT NULL,
 input_ref {ident} NOT NULL,plan_ref {ident} NOT NULL,capabilities_ref {ident} NOT NULL,policy_ref {ident} NOT NULL,limits_ref {ident} NOT NULL,model_binding_ref {ident} NOT NULL,
 status VARCHAR(24) NOT NULL,lease_until VARCHAR(32) NOT NULL,absolute_expires_at VARCHAR(32) NOT NULL,active_deadline VARCHAR(32) NOT NULL,
 request_hash CHAR(64) NOT NULL,control_owner {ident} NULL,control_lease_until VARCHAR(32) NULL,
 candidate_json {text} NULL,candidate_live INT NOT NULL DEFAULT 0,result_json {text} NULL,joined_at VARCHAR(32) NULL,error_code VARCHAR(128) NULL,
 created_at VARCHAR(32) NOT NULL,updated_at VARCHAR(32) NOT NULL,
 UNIQUE(parent_execution_id,child_id),UNIQUE(user_id,bot_id,run_id,command_id){keys}
){tail};
''' + ('' if mysql else '''CREATE INDEX IF NOT EXISTS idx_harness_child_pending ON invstbot_harness_child(status,control_lease_until);
CREATE INDEX IF NOT EXISTS idx_harness_child_parent ON invstbot_harness_child(parent_execution_id,status);
''')


def _missing(exc):
    return bool(exc.args and exc.args[0]==1146) or ('no such table: invstbot_harness_child' in str(exc))


def _id(value):
    if not isinstance(value,str) or not _ID.fullmatch(value):raise EngineConflict('CHILD_ID_INVALID')
    return value


def _row(conn,eid,locking=False):
    try:row=conn.execute('SELECT * FROM invstbot_harness_child WHERE execution_id=?'+(' FOR UPDATE' if locking and _is_mysql_conn(conn) else ''),(str(eid),)).fetchone()
    except Exception as exc:
        if _missing(exc):return None
        raise
    return dict(row) if row else None


def _snapshot(conn,ref,uid,bid,rid,kind):
    row=conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=? AND user_id=? AND bot_id=? AND run_id=?',(ref,uid,bid,rid)).fetchone()
    if not row or row['kind']!='snapshot:'+kind:raise EngineConflict('CHILD_SCOPE_INVALID')
    from invstbot_api.agent_gateway.store import GatewayStore
    value=GatewayStore.snapshot(row)
    validate('ImmutableSnapshot',value)
    return value['body']


def _parent_grant(conn,parent,ref):
    if not conn.execute('SELECT 1 FROM invstbot_gateway_grant WHERE execution_id=? AND object_id=?',(parent,ref)).fetchone():
        raise EngineConflict('CHILD_SCOPE_INVALID')


def _identity(row):
    value={k:str(row[k]) for k in ('user_id','bot_id','run_id','execution_id','session_id','execution_owner','capabilities_ref','policy_ref','limits_ref')}
    value.update({k:int(row[k]) for k in ('fencing_token','goal_revision','plan_version','parent_fencing_token','depth')})
    value.update({k:str(row[k]) for k in ('parent_run_id','parent_execution_id','child_id','root_budget_ref','task_slice_ref')})
    return value


class ChildBudgetController(TurnController):
    """Root accounting view with a live child gate on instrumented nested I/O."""
    def budget_mutate(self,mutator):
        with transaction_scope() as conn:
            self._guard(conn)
            ChildStore.guard(conn,self._harness_child_execution_id,expected_claims=self._harness_child_claims)
            return super().budget_mutate(mutator)


class ChildStore:
    @staticmethod
    def get(conn,execution_id,locking=False):return _row(conn,execution_id,locking)

    @staticmethod
    def controller_for_claims(claims):
        with get_conn() as conn:
            row=_row(conn,claims['execution_id'])
            if not row or any(_identity(row).get(k)!=claims.get(k) for k in _identity(row)):
                raise EngineConflict('CHILD_IDENTITY_MISMATCH')
        ctrl=ChildBudgetController(row['user_id'],row['bot_id'],row['run_id'],row['parent_execution_owner'],row['parent_fencing_token'])
        ctrl._harness_child_execution_id=row['execution_id']
        ctrl._harness_child_claims=dict(claims)
        return ctrl

    @staticmethod
    def guard(conn,execution_id,*,expected_claims=None,locking=True,require_active=True):
        # Unlocked identity lookup only chooses lock keys. Immutable ownership
        # is rechecked after root -> parent binding -> child current-read locks.
        first=_row(conn,execution_id)
        if first is None:raise EngineConflict('CHILD_NOT_FOUND')
        run=_owned(conn,first['user_id'],first['bot_id'],first['run_id'],locking=locking)
        state=_state(conn,first['user_id'],first['bot_id'],first['run_id'],locking=locking)
        parent=get_execution_binding(conn,first['parent_execution_id'],locking=locking)
        pin=get_run_binding(conn,first['run_id'],locking=locking)
        row=_row(conn,execution_id,locking)
        if row is None or (row['user_id'],row['bot_id'],row['run_id'])!=(first['user_id'],first['bot_id'],first['run_id']):raise EngineConflict('CHILD_IDENTITY_MISMATCH')
        identity=_identity(row)
        if expected_claims is not None and any(expected_claims.get(k)!=v or type(expected_claims.get(k)) is not type(v) for k,v in identity.items()):
            raise EngineConflict('CHILD_IDENTITY_MISMATCH')
        suffix=' LOCK IN SHARE MODE' if locking and _is_mysql_conn(conn) else ''
        user=conn.execute('SELECT enabled FROM user WHERE id=?'+suffix,(row['user_id'],)).fetchone()
        bot=conn.execute('SELECT enabled FROM mybot WHERE id=? AND user_id=?'+suffix,(row['bot_id'],row['user_id'])).fetchone()
        task=conn.execute('SELECT status,task_state_version FROM mybot_turn_task WHERE run_id=? AND task_id=? AND task_revision=?'+(' FOR UPDATE' if locking and _is_mysql_conn(conn) else ''),(row['run_id'],row['task_id'],row['task_revision'])).fetchone()
        dates=[parse_timestamp(value) for value in (state.get('lease_until'),state.get('expires_at'),run.get('execution_lease_until'),parent.get('lease_until') if parent else None)]
        now=utc_now()
        parent_active=bool(parent and pin and user and bot and user['enabled']==bot['enabled']==1
            and pin['runtime_backend']==parent['runtime_backend']=='agim'
            and pin['billing_owner']==parent['billing_owner']==row['billing_owner']=='model_proxy_attempt_v1'
            and pin['runtime_version']==parent['runtime_version']==row['runtime_version']
            and pin['protocol_version']==parent['protocol_version']==row['protocol_version']
            and parent['status'] in {'accepted','running'} and run['status']=='running'
            and state['phase'] in {'planning','running'} and state['outcome'] is None
            and state['execution_owner']==run['execution_owner']==row['parent_execution_owner']==parent['execution_owner']
            and int(state['fencing_token'])==row['parent_fencing_token']==parent['fencing_token']
            and state['goal_revision']==row['goal_revision'] and state['active_plan_version']==row['plan_version']
            and task and task['status']=='in_progress' and task['task_state_version']==row['task_state_version']
            and all(dates) and min(dates)>now)
        own_dates=[parse_timestamp(row[k]) for k in ('lease_until','absolute_expires_at','active_deadline')]
        active=bool(parent_active and row['status'] in {'accepted','running'} and all(own_dates) and min(own_dates)>now and row['fencing_token']==row['issued_fencing_token'])
        row.update(parent_active=parent_active,active=active,identity=identity,
                   effective_lease_epoch=min([x.timestamp() for x in dates+own_dates]) if all(dates+own_dates) else 0.0)
        if require_active and not active:raise EngineConflict('CHILD_AUTHORITY_REVOKED')
        return row

    def admit(self,parent_ctrl,*,parent_execution_id,child_id,task_binding,input_ref,plan_ref,capabilities_ref,policy_ref,limits_ref,model_binding_ref,
              request_hash,command_id=None,task_slice_ref=None,root_budget_ref=None,execution_id=None,session_id=None,execution_owner=None,instance_id='pending',lease_seconds=60):
        _id(child_id);command_id=_id(command_id or child_id)
        if not re.fullmatch(r'[a-f0-9]{64}',str(request_hash)):raise EngineConflict('CHILD_REQUEST_INVALID')
        if getattr(parent_ctrl,'_harness_child_execution_id',None):raise EngineConflict('CHILD_RECURSION_DENIED')
        with transaction_scope() as conn:
            state=parent_ctrl._guard(conn)
            existing=self.get_by_command(conn,parent_ctrl.user_id,parent_ctrl.bot_id,parent_ctrl.run_id,command_id,locking=True)
            if existing:
                if existing['request_hash']!=request_hash:raise EngineConflict('IDEMPOTENCY_CONFLICT')
                return existing
            if state['phase']=='finalizing':raise EngineConflict('CHILD_PARENT_INVALID')
            from invstbot_api.agent_gateway.ledger import _active_execution
            _active_execution(conn,parent_ctrl,parent_execution_id)
            parent=get_execution_binding(conn,parent_execution_id,locking=True)
            if not parent or parent['run_id']!=parent_ctrl.run_id or parent['execution_owner']!=parent_ctrl.owner or parent['fencing_token']!=parent_ctrl.fencing_token or parent['status'] not in {'accepted','running'}:
                raise EngineConflict('CHILD_PARENT_INVALID')
            lease=parse_timestamp(parent['lease_until'])
            if not lease or lease<=utc_now():raise EngineConflict('CHILD_PARENT_INVALID')
            task,_=parent_ctrl._task(conn,state,task_binding)
            if task['kind'] not in {'research','evidence','calculate','verify'}:raise EngineConflict('CHILD_SLICE_INVALID')
            uid,bid,rid=parent_ctrl.user_id,parent_ctrl.bot_id,parent_ctrl.run_id
            parent_limits=_snapshot(conn,parent['limits_ref'],uid,bid,rid,'limits')
            parent_caps=_snapshot(conn,parent['capabilities_ref'],uid,bid,rid,'capabilities')
            if parent_limits['max_child_depth']<1 or parent_limits['max_children']<1:raise EngineConflict('CHILDREN_DISABLED')
            total=conn.execute('SELECT COUNT(*) AS n FROM invstbot_harness_child WHERE user_id=? AND bot_id=? AND run_id=?',(uid,bid,rid)).fetchone()['n']
            active=conn.execute("SELECT COUNT(*) AS n FROM invstbot_harness_child WHERE parent_execution_id=? AND parent_fencing_token=? AND plan_version=? AND goal_revision=? AND status IN ('queued','preparing','accepted','running')",(parent_execution_id,parent_ctrl.fencing_token,state['active_plan_version'],state['goal_revision'])).fetchone()['n']
            if total>=parent_limits['max_children'] or active>=parent_limits['max_parallel_children']:raise EngineConflict('CHILD_LIMIT_REACHED')
            refs=dict(input_ref=input_ref,plan_ref=plan_ref,capabilities_ref=capabilities_ref,policy_ref=policy_ref,limits_ref=limits_ref,model_binding_ref=model_binding_ref)
            bodies={k:_snapshot(conn,value,uid,bid,rid,k.removesuffix('_ref')) for k,value in refs.items()}
            _parent_grant(conn,parent_execution_id,model_binding_ref)
            if policy_ref!=parent['policy_ref']:raise EngineConflict('CHILD_SCOPE_INVALID')
            local=bodies['limits_ref'];caps=bodies['capabilities_ref'];slice_plan=bodies['plan_ref']
            if local['root_budget_ref']!=parent_limits['root_budget_ref'] or (root_budget_ref and root_budget_ref!=parent_limits['root_budget_ref']):raise EngineConflict('CHILD_BUDGET_INVALID')
            for field in ('active_seconds','input_tokens','output_tokens','model_steps','api_attempts','tool_calls','parallel_reads','expires_seconds','max_blob_bytes'):
                if local[field]>parent_limits[field]:raise EngineConflict('CHILD_BUDGET_INVALID')
            if local['max_child_depth'] or local['max_children'] or local['max_parallel_children']:raise EngineConflict('CHILD_RECURSION_DENIED')
            if caps['profile']!='subagent_slice':raise EngineConflict('CHILD_SCOPE_INVALID')
            from invstbot_api.agent_gateway.contract import control_tool_schemas,digest
            from invstbot_api.agent_gateway.tool_adapter import LEGACY_AGENT_TOOLS,PlatformToolAdapter
            reserved=set(control_tool_schemas())|set(LEGACY_AGENT_TOOLS)|{'micro_app_card','ask_user','dispatch_slice','join_child','read_run_file','read_snapshot_file'}
            allowed={t['name']:t for t in parent_caps['tools']}
            for tool in caps['tools']:
                old=allowed.get(tool['name'])
                if (tool['name'] in reserved or not old or not old['read_only'] or not tool['read_only'] or tool['approval_required']
                    or (tool['parallel_safe'] and not old['parallel_safe']) or digest(tool['parameters'])!=digest(old['parameters']) or tool['schema_version']!=old['schema_version']):raise EngineConflict('CHILD_SCOPE_INVALID')
                actual=PlatformToolAdapter().describe(tool['name'])
                if not actual['read_only']:raise EngineConflict('CHILD_SCOPE_INVALID')
            if (slice_plan['plan_version']!=state['active_plan_version'] or slice_plan['goal_revision']!=state['goal_revision']
                or len(slice_plan['definition']['tasks'])!=1 or len(slice_plan['tasks'])!=1):raise EngineConflict('CHILD_SLICE_INVALID')
            sliced=slice_plan['definition']['tasks'][0];projection=slice_plan['tasks'][0]
            if (sliced['task_id']!=task_binding['task_id'] or sliced['task_revision']!=task_binding['task_revision']
                or not set(sliced['question_ids']).issubset(task['question_ids']) or projection['task_state_version']!=task_binding['task_state_version']
                or projection['status']!='in_progress' or projection['task_id']!=sliced['task_id']):raise EngineConflict('CHILD_SLICE_INVALID')
            hold=conn.execute('SELECT status FROM invstbot_model_root_hold WHERE run_id=?',(rid,)).fetchone()
            if not hold or hold['status'] not in {'held','deficit'}:raise EngineConflict('CHILD_ROOT_BUDGET_UNAVAILABLE')
            from app.mybot_turn_budget import TurnBudget
            from invstbot_api.agent_gateway.ledger import configured_limits
            remaining=TurnBudget(parent_ctrl,limits=configured_limits()).remaining_seconds()
            if remaining<=0:raise EngineConflict('BUDGET_EXHAUSTED')
            now=utc_now();deadline=min(parse_timestamp(state['expires_at']),now+timedelta(seconds=min(local['active_seconds'],remaining)))
            row=dict(execution_id=execution_id or str(uuid.uuid4()),child_id=child_id,command_id=command_id,user_id=uid,bot_id=bid,run_id=rid,parent_run_id=rid,
                parent_execution_id=parent_execution_id,parent_execution_owner=parent_ctrl.owner,parent_fencing_token=parent_ctrl.fencing_token,
                session_id=session_id or 'child_session_'+uuid.uuid4().hex,execution_owner=execution_owner or 'child_owner_'+uuid.uuid4().hex,
                fencing_token=1,issued_fencing_token=1,runtime_version=parent['runtime_version'],protocol_version=parent['protocol_version'],billing_owner=parent['billing_owner'],instance_id=_id(instance_id),
                goal_revision=state['goal_revision'],plan_version=state['active_plan_version'],task_id=task_binding['task_id'],task_revision=task_binding['task_revision'],task_state_version=task_binding['task_state_version'],
                root_budget_ref=parent_limits['root_budget_ref'],task_slice_ref=task_slice_ref or plan_ref,depth=1,**refs,status='queued',lease_until=utc_millis(min(deadline,lease,now+timedelta(seconds=lease_seconds))),
                absolute_expires_at=utc_millis(min(parse_timestamp(state['expires_at']),now+timedelta(seconds=local['expires_seconds']))),active_deadline=utc_millis(deadline),request_hash=request_hash,
                created_at=utc_millis(now),updated_at=utc_millis(now))
            for key in ('execution_id','session_id','execution_owner','root_budget_ref','task_slice_ref'):_id(row[key])
            try:
                if str(uuid.UUID(row['execution_id']))!=row['execution_id']:raise ValueError()
            except (ValueError,AttributeError):raise EngineConflict('CHILD_ID_INVALID')
            if row['task_slice_ref']!=plan_ref:raise EngineConflict('CHILD_SLICE_INVALID')
            keys=list(row);conn.execute('INSERT INTO invstbot_harness_child('+','.join(keys)+') VALUES('+','.join('?' for _ in keys)+')',tuple(row[k] for k in keys))
            # Six snapshots are server-published. Embedded documents can only
            # be copied from the parent's explicit object grants.
            blob_refs=[]
            original=bodies['input_ref']
            if original['origin']!='child' or original['history_seed_ref'] is not None:raise EngineConflict('CHILD_SCOPE_INVALID')
            if original['history_seed_ref']:blob_refs.append(original['history_seed_ref'])
            for attachment in original['attachment_refs']:
                blob_refs.extend(ref for ref in (attachment['original_ref'],attachment['content_ref']) if ref)
            instruction=bodies['policy_ref']['instruction_ref'];blob_refs.append(instruction)
            for ref in blob_refs:
                _parent_grant(conn,parent_execution_id,ref['object_id'])
                item=conn.execute('SELECT sha256,bytes_count FROM invstbot_gateway_object WHERE object_id=? AND user_id=? AND bot_id=?',(ref['object_id'],uid,bid)).fetchone()
                if not item or item['sha256']!=ref['sha256'] or item['bytes_count']!=ref['bytes']:raise EngineConflict('CHILD_SCOPE_INVALID')
            for ref in set(refs.values())|{ref['object_id'] for ref in blob_refs}:
                conn.execute('INSERT OR IGNORE INTO invstbot_gateway_grant(execution_id,object_id,created_at) VALUES(?,?,?)',(row['execution_id'],ref,utc_millis(now)))
            return dict(_row(conn,row['execution_id']))

    @staticmethod
    def get_by_command(conn,user_id,bot_id,run_id,command_id,locking=False):
        try:row=conn.execute('SELECT * FROM invstbot_harness_child WHERE user_id=? AND bot_id=? AND run_id=? AND command_id=?'+(' FOR UPDATE' if locking and _is_mysql_conn(conn) else ''),(int(user_id),int(bot_id),int(run_id),_id(command_id))).fetchone()
        except Exception as exc:
            if _missing(exc):return None
            raise
        return dict(row) if row else None

    @staticmethod
    def inspect(parent_ctrl,*,execution_id=None,child_id=None,command_id=None):
        with transaction_scope() as conn:
            parent_ctrl._guard(conn)
            if command_id:row=ChildStore.get_by_command(conn,parent_ctrl.user_id,parent_ctrl.bot_id,parent_ctrl.run_id,command_id)
            elif execution_id:row=_row(conn,execution_id)
            else:
                value=conn.execute('SELECT * FROM invstbot_harness_child WHERE user_id=? AND bot_id=? AND run_id=? AND child_id=?',(parent_ctrl.user_id,parent_ctrl.bot_id,parent_ctrl.run_id,child_id)).fetchone()
                row=dict(value) if value else None
            if not row or (row['user_id'],row['bot_id'],row['run_id'])!=(parent_ctrl.user_id,parent_ctrl.bot_id,parent_ctrl.run_id):raise EngineConflict('CHILD_NOT_FOUND')
            return row

    @staticmethod
    def active_for_task(conn,parent_execution_id,task_id,*,plan_version=None):
        try:return [dict(r) for r in conn.execute("SELECT * FROM invstbot_harness_child WHERE parent_execution_id=? AND task_id=? AND status IN ('queued','preparing','accepted','running')"+(' AND plan_version=?' if plan_version is not None else ''),(parent_execution_id,task_id,*((plan_version,) if plan_version is not None else ()))).fetchall()]
        except Exception as exc:
            if _missing(exc):return []
            raise

    def pending_children(self,limit=100):
        with get_conn() as conn:return [dict(r) for r in conn.execute("SELECT * FROM invstbot_harness_child WHERE status IN ('queued','preparing','accepted','running') AND (control_lease_until IS NULL OR control_lease_until<=?) ORDER BY created_at LIMIT ?",(utc_millis(utc_now()),min(100,int(limit)))).fetchall()]

    def claim_for_control(self,execution_id,owner,lease_seconds=60):
        _id(owner)
        with transaction_scope() as conn:
            row=self.guard(conn,execution_id,require_active=False)
            if not row['parent_active'] or row['status'] not in _ACTIVE:return None
            deadline=parse_timestamp(row['control_lease_until']) if row['control_lease_until'] else None
            if deadline and deadline>utc_now() and row['control_owner']!=owner:return None
            now=utc_now();lease=min(parse_timestamp(row['active_deadline']),parse_timestamp(row['absolute_expires_at']),now+timedelta(seconds=lease_seconds))
            if lease<=now:return None
            conn.execute("UPDATE invstbot_harness_child SET control_owner=?,control_lease_until=?,lease_until=?,status=CASE WHEN status IN ('queued','preparing') THEN 'accepted' ELSE status END,updated_at=? WHERE execution_id=?",(owner,utc_millis(lease),utc_millis(lease),utc_millis(now),execution_id))
            return self.guard(conn,execution_id)

    @staticmethod
    def mark_running(conn,execution_id):
        row=ChildStore.guard(conn,execution_id,locking=True)
        conn.execute("UPDATE invstbot_harness_child SET status='running',updated_at=? WHERE execution_id=? AND status IN ('accepted','running')",
            (utc_millis(utc_now()),execution_id))
        return _row(conn,execution_id)

    def renew_control(self,execution_id,owner,fencing_token,lease_seconds=60):
        with transaction_scope() as conn:
            row=self.guard(conn,execution_id,require_active=False)
            if not row['parent_active'] or row['control_owner']!=owner or row['fencing_token']!=fencing_token or row['status'] not in _ACTIVE:raise EngineConflict('CHILD_AUTHORITY_REVOKED')
            lease=min(parse_timestamp(row['active_deadline']),parse_timestamp(row['absolute_expires_at']),utc_now()+timedelta(seconds=lease_seconds))
            if lease<=utc_now():raise EngineConflict('CHILD_AUTHORITY_REVOKED')
            conn.execute('UPDATE invstbot_harness_child SET control_lease_until=?,lease_until=?,updated_at=? WHERE execution_id=?',(utc_millis(lease),utc_millis(lease),utc_millis(utc_now()),execution_id))
            return self.guard(conn,execution_id)

    renew_execution=renew_control

    @staticmethod
    def terminal(conn,execution_id,status,*,candidate=None,error_code=None):
        if status not in _TERMINAL:raise EngineConflict('CHILD_STATUS_INVALID')
        row=ChildStore.guard(conn,execution_id,require_active=False)
        if row['status'] in _TERMINAL:return row
        raw=canonical_bytes(candidate).decode() if candidate is not None else None
        if raw and len(raw.encode())>262144:raise EngineConflict('CHILD_RESULT_TOO_LARGE')
        fence=row['fencing_token']+(1 if status!='closed' else 0)
        conn.execute('UPDATE invstbot_harness_child SET status=?,fencing_token=?,candidate_json=?,candidate_live=?,error_code=?,control_owner=NULL,control_lease_until=NULL,updated_at=? WHERE execution_id=?',
            (status,fence,raw,1 if status=='closed' and row['active'] else 0,error_code,utc_millis(utc_now()),execution_id))
        return ChildStore.guard(conn,execution_id,require_active=False)

    def cancel(self,execution_id,*,error_code='CHILD_CANCELLED'):
        with transaction_scope() as conn:return self.terminal(conn,execution_id,'cancelled',error_code=error_code)

    def invalidate_parent(self,parent_execution_id,*,error_code='PARENT_REVOKED'):
        with transaction_scope() as conn:
            try:rows=conn.execute("SELECT execution_id FROM invstbot_harness_child WHERE parent_execution_id=? AND status IN ('queued','preparing','accepted','running')",(parent_execution_id,)).fetchall()
            except Exception as exc:
                if _missing(exc):return []
                raise
            return [self.terminal(conn,row['execution_id'],'cancelled',error_code=error_code) for row in rows]

    def list_for_parent(self,parent_execution_id):
        with get_conn() as conn:return [dict(r) for r in conn.execute('SELECT * FROM invstbot_harness_child WHERE parent_execution_id=? ORDER BY created_at,child_id',(parent_execution_id,)).fetchall()]

    @staticmethod
    def accept_result(parent_ctrl,execution_id,result):
        validate('ChildResult',result)
        with transaction_scope() as conn:
            parent_ctrl._guard(conn,allow_finalizing=False)
            row=ChildStore.guard(conn,execution_id,require_active=False)
            if not row['parent_active'] or row['parent_execution_owner']!=parent_ctrl.owner or row['parent_fencing_token']!=parent_ctrl.fencing_token or row['status']!='closed' or not row['candidate_live']:
                raise EngineConflict('CHILD_RESULT_STALE')
            raw=canonical_bytes(result).decode()
            if row['result_json']:
                if row['result_json']!=raw:raise EngineConflict('IDEMPOTENCY_CONFLICT')
                return json.loads(row['result_json'])
            conn.execute('UPDATE invstbot_harness_child SET result_json=?,joined_at=?,updated_at=? WHERE execution_id=?',(raw,utc_millis(utc_now()),utc_millis(utc_now()),execution_id))
            return result
