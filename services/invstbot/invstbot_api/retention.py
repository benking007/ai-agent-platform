"""Conservative, explicit SQL-body retention; never a funds/product deletion.

The Control worker calls these synchronous bounded transactions off its loop.
Native session retirement is a separate, durable, service-authenticated proof.
An expired TTL alone never authorizes deletion of live or uncertain material.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import timedelta
import hashlib
import json
import time

from app.db import get_conn,transaction_scope,_is_mysql_conn
from app.time_semantics import utc_now,format_utc_storage,parse_timestamp
from .harness.contracts import canonical_bytes,digest,validate,utc_millis
from .agent_gateway.ledger import _transaction_retry

RETIRED_BODY='!invstbot-retired-v1:'
_TERMINAL=frozenset({'completed','partial','failed','cancelled'})


@dataclass(frozen=True)
class RetentionPolicy:
    enabled:bool=False
    age_days:int=30
    batch_roots:int=10
    batch_objects:int=64
    batch_calls:int=32
    batch_actions:int=64
    batch_bytes:int=16*1024*1024
    interval_seconds:int=300

    def __post_init__(self):
        if not 1<=self.age_days<=3650 or not 1<=self.batch_roots<=100 or not 1<=self.batch_objects<=512 or not 1<=self.batch_calls<=256 or not 1<=self.batch_actions<=256 or not 1024*1024<=self.batch_bytes<=64*1024*1024 or not 10<=self.interval_seconds<=86400:
            raise ValueError('invalid bounded retention policy')

    @classmethod
    def from_environment(cls,env):
        enabled=env.get('INVSTBOT_RETENTION_ENABLED','0')
        if enabled not in {'0','1'}:raise ValueError('retention enabled must be 0 or 1')
        return cls(enabled=enabled=='1',age_days=int(env.get('INVSTBOT_RETENTION_DAYS','30')),
            batch_roots=int(env.get('INVSTBOT_RETENTION_BATCH_ROOTS','10')),batch_objects=int(env.get('INVSTBOT_RETENTION_BATCH_OBJECTS','64')),
            batch_calls=int(env.get('INVSTBOT_RETENTION_BATCH_CALLS','32')),batch_actions=int(env.get('INVSTBOT_RETENTION_BATCH_ACTIONS','64')),
            batch_bytes=int(env.get('INVSTBOT_RETENTION_BATCH_BYTES',str(16*1024*1024))),interval_seconds=int(env.get('INVSTBOT_RETENTION_INTERVAL_SECONDS','300')))


def retention_schema(mysql=False):
    text='MEDIUMTEXT' if mysql else 'TEXT';binary=' COLLATE utf8mb4_bin' if mysql else ''
    tail=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin' if mysql else ''
    keys=',KEY idx_retention_root(user_id,bot_id,run_id,target_type)' if mysql else ''
    session_keys=',KEY idx_retention_session_queue(status,next_attempt_at)' if mysql else ''
    return f'''
CREATE TABLE IF NOT EXISTS invstbot_retention_tombstone (
 target_type VARCHAR(24){binary} NOT NULL,target_id VARCHAR(191){binary} NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 sha256 CHAR(64) NOT NULL,bytes_count BIGINT NOT NULL,metadata_json {text} NOT NULL,
 retired_at VARCHAR(40) NOT NULL,PRIMARY KEY(target_type,target_id){keys}
){tail};
CREATE TABLE IF NOT EXISTS invstbot_retention_cursor (
 scope VARCHAR(64){binary} PRIMARY KEY,last_run_id BIGINT NOT NULL,last_item_id VARCHAR(191){binary} NOT NULL DEFAULT '',updated_at VARCHAR(40) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS invstbot_retention_session (
 session_id VARCHAR(128){binary} PRIMARY KEY,user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,
 generation_key CHAR(64) NOT NULL,session_revision BIGINT NOT NULL,checkpoint_json {text} NULL,
 anchor_json {text} NOT NULL,control_id VARCHAR(128){binary} NOT NULL,status VARCHAR(24) NOT NULL,
 lease_owner VARCHAR(128){binary} NULL,lease_until VARCHAR(40) NULL,attempts BIGINT NOT NULL DEFAULT 0,
 next_attempt_at VARCHAR(40) NOT NULL,accepted_json {text} NULL,created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL{session_keys}
){tail};
''' + ('''CREATE INDEX idx_gateway_grant_object ON invstbot_gateway_grant(object_id,execution_id);
CREATE INDEX idx_retention_child_session ON invstbot_harness_child(session_id,parent_execution_id);
CREATE INDEX idx_retention_binding_session ON invstbot_harness_binding(session_id,run_id);
CREATE INDEX idx_retention_child_run ON invstbot_harness_child(run_id,execution_id);
CREATE INDEX idx_retention_delivery_execution ON invstbot_engine_delivery(execution_id,status,kind);
''' if mysql else '''CREATE INDEX IF NOT EXISTS idx_retention_root ON invstbot_retention_tombstone(user_id,bot_id,run_id,target_type);
CREATE INDEX IF NOT EXISTS idx_retention_session_queue ON invstbot_retention_session(status,next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_gateway_grant_object ON invstbot_gateway_grant(object_id,execution_id);
CREATE INDEX IF NOT EXISTS idx_retention_child_session ON invstbot_harness_child(session_id,parent_execution_id);
CREATE INDEX IF NOT EXISTS idx_retention_binding_session ON invstbot_harness_binding(session_id,run_id);
CREATE INDEX IF NOT EXISTS idx_retention_child_run ON invstbot_harness_child(run_id,execution_id);
CREATE INDEX IF NOT EXISTS idx_retention_delivery_execution ON invstbot_engine_delivery(execution_id,status,kind);
''')


def _missing(exc,table):
    return bool(exc.args and exc.args[0]==1146) or ('no such table: '+table in str(exc).lower())


def session_retirement(conn,session_id,*,locking=False):
    """Exact table absence is legacy; permission/partial migration errors fail."""
    try:row=conn.execute('SELECT * FROM invstbot_retention_session WHERE session_id=?'+_lock(conn,locking),(session_id,)).fetchone()
    except Exception as exc:
        if _missing(exc,'invstbot_retention_session'):return None
        raise
    return dict(row) if row else None


def _lock(conn,enabled=True):return ' FOR UPDATE' if enabled and _is_mysql_conn(conn) else ''
def _json(value):return canonical_bytes(value).decode()
def _count(conn,sql,args=()):return int(conn.execute(sql,args).fetchone()[0])


class RetentionStore:
    def __init__(self,policy=None,*,clock=utc_now):self.policy=policy or RetentionPolicy();self.clock=clock

    def _cutoff(self):return self.clock()-timedelta(days=self.policy.age_days)

    def _roots(self,conn,scope):
        row=conn.execute('SELECT last_run_id FROM invstbot_retention_cursor WHERE scope=?'+_lock(conn),(scope,)).fetchone()
        last=int(row['last_run_id']) if row else 0
        roots=conn.execute('SELECT run_id,user_id,bot_id FROM invstbot_harness_run WHERE run_id>? ORDER BY run_id LIMIT ?',(last,self.policy.batch_roots)).fetchall()
        if not roots and last:
            roots=conn.execute('SELECT run_id,user_id,bot_id FROM invstbot_harness_run ORDER BY run_id LIMIT ?',(self.policy.batch_roots,)).fetchall()
        after=int(roots[-1]['run_id']) if roots else 0
        conn.execute('INSERT OR IGNORE INTO invstbot_retention_cursor(scope,last_run_id,updated_at) VALUES(?,0,?)',(scope,format_utc_storage(self.clock())))
        conn.execute('UPDATE invstbot_retention_cursor SET last_run_id=?,updated_at=? WHERE scope=?',(after,format_utc_storage(self.clock()),scope))
        return [dict(r) for r in roots]

    def _page(self,conn,rid,kind,query,column,args,limit):
        """Advance across protected records too, rather than starving later ids."""
        scope=kind+':'+str(rid)
        row=conn.execute('SELECT last_item_id FROM invstbot_retention_cursor WHERE scope=?'+_lock(conn),(scope,)).fetchone()
        last=row['last_item_id'] if row else ''
        rows=conn.execute(query+' AND '+column+'>? ORDER BY '+column+' LIMIT ?',(*args,last,limit)).fetchall()
        if not rows and last:rows=conn.execute(query+' ORDER BY '+column+' LIMIT ?',(*args,limit)).fetchall()
        after=str(rows[-1][0]) if rows else ''
        conn.execute('INSERT OR IGNORE INTO invstbot_retention_cursor(scope,last_run_id,last_item_id,updated_at) VALUES(?,0,?,?)',(scope,after,format_utc_storage(self.clock())))
        conn.execute('UPDATE invstbot_retention_cursor SET last_item_id=?,updated_at=? WHERE scope=?',(after,format_utc_storage(self.clock()),scope))
        return rows

    def _quiet(self,conn,root):
        """Root -> bindings/children locks, no account writes or vendor I/O."""
        uid,bid,rid=(root[k] for k in ('user_id','bot_id','run_id'))
        bot=conn.execute('SELECT id FROM mybot WHERE id=? AND user_id=?'+_lock(conn),(bid,uid)).fetchone()
        run=conn.execute('SELECT status,finished_at FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?'+_lock(conn),(rid,uid,bid)).fetchone()
        turn=conn.execute('SELECT phase,updated_at FROM mybot_turn_state WHERE run_id=? AND user_id=? AND bot_id=?'+_lock(conn),(rid,uid,bid)).fetchone()
        # Deletion is not a substitute for native/usage proof below. A partial
        # surviving product identity is neither a valid terminal nor deletion.
        if run or turn:
            if not run or not turn or turn['phase'] not in _TERMINAL or run['status'] not in {'succeeded','failed','cancelled','stopped','completed','partial'}:return None
            stamp=parse_timestamp(turn['updated_at'])
            if not stamp or stamp>self._cutoff():return None
        elif bot:return None
        bindings=[dict(r) for r in conn.execute('SELECT * FROM invstbot_harness_binding WHERE run_id=? AND user_id=? AND bot_id=? ORDER BY fencing_token LIMIT 129'+_lock(conn),(rid,uid,bid)).fetchall()]
        if not bindings or len(bindings)>128 or any(b['status']!='closed' or not parse_timestamp(b['updated_at']) or parse_timestamp(b['updated_at'])>self._cutoff() for b in bindings):return None
        if _count(conn,"SELECT COUNT(*) FROM invstbot_model_attempt WHERE run_id=? AND status IN ('reserved','sending','unknown')",(rid,)):return None
        if _count(conn,"SELECT COUNT(*) FROM invstbot_model_root_hold WHERE run_id=? AND held_points>0",(rid,)):return None
        if _count(conn,"SELECT COUNT(*) FROM invstbot_gateway_call WHERE run_id=? AND ((kind='tool' AND status NOT IN ('succeeded','failed','rejected')) OR (kind='model' AND status NOT IN ('succeeded','failed','rejected','uncertain')))",(rid,)):return None
        for b in bindings:
            if not self._acked(conn,'invstbot_engine_delivery',b['execution_id'],b['event_seq']):return None
        children=conn.execute('SELECT execution_id,status,created_at FROM invstbot_harness_child WHERE run_id=? ORDER BY execution_id LIMIT 65'+_lock(conn),(rid,)).fetchall()
        if len(children)>64:return None
        for child in children:
            runtime=conn.execute('SELECT native_status,event_seq FROM invstbot_child_runtime WHERE execution_id=?'+_lock(conn),(child['execution_id'],)).fetchone()
            if child['status'] not in {'closed','cancelled'}:return None
            if runtime and (runtime['native_status']!='closed' or not self._acked(conn,'invstbot_child_delivery',child['execution_id'],runtime['event_seq'])):return None
            if not runtime and _count(conn,'SELECT COUNT(*) FROM invstbot_child_delivery WHERE execution_id=?',(child['execution_id'],)):return None
        return bindings

    @staticmethod
    def _acked(conn,table,eid,seq):
        if _count(conn,'SELECT COUNT(*) FROM '+table+" WHERE execution_id=? AND status!='acked'",(eid,)):return False
        extraction="CAST(JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.acked_seq')) AS UNSIGNED)" if _is_mysql_conn(conn) else "CAST(json_extract(payload_json,'$.acked_seq') AS INTEGER)"
        return bool(_count(conn,'SELECT COUNT(*) FROM '+table+" WHERE execution_id=? AND kind='ack' AND status='acked' AND "+extraction+'>=?',(eid,int(seq))))

    def _prepare_session(self,conn,session,eligible_instances):
        sid=session['session_id'];old=session_retirement(conn,sid,locking=True)
        if old:return old
        if session['writer_execution_id'] or session['quarantine_execution_id']:return None
        rows=conn.execute('SELECT run_id,user_id,bot_id FROM invstbot_harness_binding WHERE session_id=? ORDER BY run_id LIMIT 129',(sid,)).fetchall()
        if not rows or len(rows)>128:return None
        anchors=[]
        for root in {r['run_id']:dict(r) for r in rows}.values():
            quiet=self._quiet(conn,root)
            if not quiet:return None
            anchors.extend(b for b in quiet if b['session_id']==sid)
        anchor=max(anchors,key=lambda b:(b['run_id'],b['fencing_token']))
        if anchor['instance_id'] not in eligible_instances:return None
        final_state=conn.execute('SELECT active_plan_version FROM mybot_turn_state WHERE run_id=?',(anchor['run_id'],)).fetchone()
        if final_state:anchor['plan_version']=int(final_state['active_plan_version'])
        else:
            # A deleted Bot may have removed the product turn. Only a durable
            # accepted event can then establish the final native plan version;
            # an original create snapshot may predate many plan revisions.
            event=conn.execute('SELECT payload_json FROM invstbot_engine_event WHERE execution_id=? ORDER BY event_seq DESC LIMIT 1',(anchor['execution_id'],)).fetchone()
            if not event:return None
            value=json.loads(event['payload_json'])
            if not isinstance(value.get('plan_version'),int):return None
            anchor['plan_version']=value['plan_version']
        control_id='retire_'+digest({'session_id':sid,'generation_key':session['generation_key'],'revision':session['session_revision'],'checkpoint':json.loads(session['checkpoint_json']) if session['checkpoint_json'] else None})[:40]
        now=format_utc_storage(self.clock())
        conn.execute("INSERT INTO invstbot_retention_session(session_id,user_id,bot_id,generation_key,session_revision,checkpoint_json,anchor_json,control_id,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'retiring',?,?,?)",
            (sid,session['user_id'],session['bot_id'],session['generation_key'],session['session_revision'],session['checkpoint_json'],_json(anchor),control_id,now,now,now))
        return session_retirement(conn,sid,locking=True)

    @_transaction_retry
    def claim_retirements(self,owner,*,eligible_instances=frozenset(),limit=10,lease_seconds=30):
        if not self.policy.enabled or not eligible_instances:return []
        if not isinstance(owner,str) or not 1<=len(owner)<=128 or not 1<=limit<=100 or not 1<=lease_seconds<=120:raise ValueError('invalid retention lease')
        claimed=[];now=format_utc_storage(self.clock())
        with transaction_scope() as conn:
            # Discover via the finite run cursor; an old protected session never
            # permanently starves later terminal roots.
            for root in self._roots(conn,'sessions'):
                quiet=self._quiet(conn,root)
                if not quiet:continue
                for sid in {b['session_id'] for b in quiet}:
                    session=conn.execute('SELECT * FROM invstbot_engine_session WHERE session_id=?'+_lock(conn),(sid,)).fetchone()
                    if session:self._prepare_session(conn,dict(session),eligible_instances)
            # Preparing a batch can cross a UTC second. Newly persisted work
            # must be claimable now rather than waiting an entire sweep period.
            now=format_utc_storage(self.clock())
            rows=conn.execute("SELECT * FROM invstbot_retention_session WHERE status='retiring' AND next_attempt_at<=? AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_attempt_at,session_id LIMIT ?"+_lock(conn),(now,now,limit)).fetchall()
            for row in rows:
                anchor=json.loads(row['anchor_json'])
                if anchor['instance_id'] not in eligible_instances:continue
                conn.execute('UPDATE invstbot_retention_session SET lease_owner=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE session_id=?',
                    (owner,format_utc_storage(self.clock()+timedelta(seconds=lease_seconds)),now,row['session_id']))
                retirement={'session_id':row['session_id'],'expected_session_revision':row['session_revision'],'expected_checkpoint':json.loads(row['checkpoint_json']) if row['checkpoint_json'] else None}
                control=validate('Control',{'control_id':row['control_id'],'run_id':str(anchor['run_id']),'execution_id':anchor['execution_id'],'operation':'retire_session',
                    'previous_fencing_token':anchor['fencing_token'],'committed_fencing_token':anchor['fencing_token'],'committed_plan_version':anchor['plan_version'],
                    'reason':'retention_expired','committed_at':utc_millis(parse_timestamp(row['created_at'])),'session_retirement':retirement})
                claimed.append({'session_id':row['session_id'],'control_id':row['control_id'],'anchor':anchor,'retirement':retirement,'committed_at':control['committed_at'],'control':control})
        return claimed

    @_transaction_retry
    def finish_retirement(self,session_id,owner,control_id,accepted_response=None):
        if accepted_response is not None:validate('ControlAccepted',accepted_response)
        with transaction_scope() as conn:
            row=session_retirement(conn,session_id,locking=True)
            if not row or row['control_id']!=control_id:return False
            if row['status']=='retired':return accepted_response is not None and row['accepted_json']==_json(accepted_response)
            if row['lease_owner']!=owner:return False
            anchor=json.loads(row['anchor_json'])
            if accepted_response is not None and (accepted_response['execution_id']!=anchor['execution_id'] or accepted_response['control_id']!=control_id):raise ValueError('retirement acknowledgement identity mismatch')
            now=format_utc_storage(self.clock());delay=min(3600,2**min(11,int(row['attempts'])))
            conn.execute('UPDATE invstbot_retention_session SET status=?,accepted_json=?,lease_owner=NULL,lease_until=NULL,next_attempt_at=?,updated_at=? WHERE session_id=?',
                ('retired' if accepted_response is not None else 'retiring',_json(accepted_response) if accepted_response is not None else None,format_utc_storage(self.clock()+timedelta(seconds=delay)),now,session_id))
            return True

    def _session_safe(self,conn,eid):
        # Ownership/session ids are immutable. Current grant rows are locked
        # below; a missing or unretired new session always protects the body.
        execution=conn.execute('SELECT session_id,user_id,bot_id FROM invstbot_harness_binding WHERE execution_id=?',(eid,)).fetchone()
        if execution:
            proof=session_retirement(conn,execution['session_id'])
            return bool(self._valid_proof(proof) and (proof['user_id'],proof['bot_id'])==(execution['user_id'],execution['bot_id']))
        child=conn.execute('SELECT run_id,status,session_id,parent_execution_id FROM invstbot_harness_child WHERE execution_id=?',(eid,)).fetchone()
        runtime=conn.execute('SELECT native_status,event_seq FROM invstbot_child_runtime WHERE execution_id=?',(eid,)).fetchone()
        if not (child and child['status'] in {'closed','cancelled'} and runtime and runtime['native_status']=='closed' and self._acked(conn,'invstbot_child_delivery',eid,runtime['event_seq'])):return False
        parent=conn.execute('SELECT session_id FROM invstbot_harness_binding WHERE execution_id=?',(child['parent_execution_id'],)).fetchone()
        if not parent:return False
        if _count(conn,'SELECT COUNT(*) FROM invstbot_harness_child c LEFT JOIN invstbot_harness_binding p ON p.execution_id=c.parent_execution_id WHERE c.session_id=? AND (p.session_id IS NULL OR p.session_id<>?)',(child['session_id'],parent['session_id'])):return False
        proof=session_retirement(conn,parent['session_id']) if parent else None
        # The negotiated session-retirement feature must cover the generation's
        # private depth-one histories as well. ACK alone is never retirement.
        return self._valid_proof(proof)

    @staticmethod
    def _valid_proof(proof):
        if not proof or proof['status']!='retired' or not proof['accepted_json']:return False
        response=validate('ControlAccepted',json.loads(proof['accepted_json']));anchor=json.loads(proof['anchor_json'])
        return response['control_id']==proof['control_id'] and response['execution_id']==anchor['execution_id']

    def _record(self,conn,root,kind,ident,sha,size,metadata):
        conn.execute('INSERT INTO invstbot_retention_tombstone(target_type,target_id,user_id,bot_id,run_id,sha256,bytes_count,metadata_json,retired_at) VALUES(?,?,?,?,?,?,?,?,?)',
            (kind,ident,root['user_id'],root['bot_id'],root['run_id'],sha,size,_json(metadata),format_utc_storage(self.clock())))

    def _object_safe(self,conn,object_id):
        obj=conn.execute('SELECT object_id FROM invstbot_gateway_object WHERE object_id=?'+_lock(conn),(object_id,)).fetchone()
        if not obj:return False
        grants=conn.execute('SELECT execution_id FROM invstbot_gateway_grant WHERE object_id=? ORDER BY execution_id LIMIT 257'+_lock(conn),(object_id,)).fetchall()
        if len(grants)>256:return False
        return all(self._session_safe(conn,g['execution_id']) for g in grants)

    def _call_refs_safe(self,conn,call):
        refs=set()
        def visit(value):
            if isinstance(value,dict):
                if isinstance(value.get('object_id'),str):refs.add(value['object_id'])
                if isinstance(value.get('receipt_ref'),str):refs.add(value['receipt_ref'])
                for item in value.values():visit(item)
            elif isinstance(value,list):
                for item in value:visit(item)
        visit(json.loads(call['descriptor_json']))
        if call['receipt_json']:visit(json.loads(call['receipt_json']))
        return all(self._object_safe(conn,ref) for ref in sorted(refs))

    def _retire(self,conn,root,table,idcol,ident,kind,columns,replacements,remaining):
        if conn.execute('SELECT 1 FROM invstbot_retention_tombstone WHERE target_type=? AND target_id=?',(kind,str(ident))).fetchone():return 0
        length='+'.join('COALESCE(LENGTH('+c+'),0)' for c in columns)
        size=conn.execute('SELECT '+length+' AS n FROM '+table+' WHERE '+idcol+'=?',(ident,)).fetchone()
        # Canonical JSON adds bounded column-name/framing bytes. Reject large
        # bodies before fetching them into Python, not after a wide SELECT *.
        if not size or int(size['n'])>remaining:return 0
        row=conn.execute('SELECT '+','.join(columns)+' FROM '+table+' WHERE '+idcol+'=?'+_lock(conn),(ident,)).fetchone()
        if not row:return 0
        body={c:row[c] for c in columns};raw=canonical_bytes(body)
        if len(raw)>remaining:return 0
        self._record(conn,root,kind,str(ident),hashlib.sha256(raw).hexdigest(),len(raw),{'columns':{k:{'sha256':digest(v),'bytes':len(canonical_bytes(v))} for k,v in body.items()}})
        conn.execute('UPDATE '+table+' SET '+','.join(k+'=?' for k in replacements)+' WHERE '+idcol+'=?',(*replacements.values(),ident))
        return len(raw)

    @_transaction_retry
    def sweep(self):
        result={'examined_roots':0,'objects':0,'calls':0,'actions':0,'workspaces':0,'bytes':0,'protected_read_bytes':0}
        if not self.policy.enabled:return result
        with transaction_scope() as conn:
            for root in self._roots(conn,'bodies'):
                result['examined_roots']+=1;quiet=self._quiet(conn,root)
                if not quiet or not all(self._session_safe(conn,b['execution_id']) for b in quiet):continue
                rid=root['run_id'];remaining=lambda:self.policy.batch_bytes-result['bytes']-result['protected_read_bytes']
                if result['objects']<self.policy.batch_objects:
                    objects=self._page(conn,rid,'objects',"SELECT o.object_id,o.bytes_count FROM invstbot_gateway_object o WHERE user_id=? AND run_id=? AND kind IN ('model_payload','tool_result') AND bytes_count<=? AND NOT EXISTS(SELECT 1 FROM invstbot_retention_tombstone t WHERE t.target_type='object' AND t.target_id=o.object_id)",'o.object_id',(root['user_id'],rid,self.policy.batch_bytes*3//4-2),self.policy.batch_objects-result['objects'])
                    for candidate in objects:
                        if ((int(candidate['bytes_count'])+2)//3)*4>remaining():continue
                        obj=conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?'+_lock(conn),(candidate['object_id'],)).fetchone()
                        # A current locking read sees grants committed before the
                        # object lock; grant_ref takes this same object lock.
                        size=len(obj['body'].encode() if isinstance(obj['body'],str) else obj['body'])
                        if not self._object_safe(conn,obj['object_id']):result['protected_read_bytes']+=size;continue
                        if size>remaining():continue
                        self._record(conn,root,'object',obj['object_id'],obj['sha256'],obj['bytes_count'],{'kind':obj['kind'],'revision':obj['revision'],'request_key':obj['request_key']})
                        conn.execute('UPDATE invstbot_gateway_object SET body=? WHERE object_id=?',(RETIRED_BODY+obj['sha256'],obj['object_id']))
                        result['objects']+=1;result['bytes']+=size
                call_size='COALESCE(LENGTH(descriptor_json),0)+COALESCE(LENGTH(context_json),0)+COALESCE(LENGTH(receipt_json),0)'
                calls=self._page(conn,rid,'calls','SELECT call_key,'+call_size+' AS body_bytes FROM invstbot_gateway_call c WHERE run_id=? AND '+call_size+'<=? AND NOT EXISTS(SELECT 1 FROM invstbot_retention_tombstone t WHERE t.target_type=\'call\' AND t.target_id=c.call_key)','c.call_key',(rid,self.policy.batch_bytes),self.policy.batch_calls-result['calls']) if result['calls']<self.policy.batch_calls else []
                for candidate in calls:
                    stream_size=_count(conn,'SELECT COALESCE(SUM(LENGTH(payload_json)),0) FROM invstbot_gateway_stream WHERE call_key=?',(candidate['call_key'],))
                    if int(candidate['body_bytes'])+stream_size>remaining():continue
                    call=conn.execute('SELECT * FROM invstbot_gateway_call WHERE call_key=?'+_lock(conn),(candidate['call_key'],)).fetchone()
                    if not self._session_safe(conn,call['execution_id']) or not self._call_refs_safe(conn,call):result['protected_read_bytes']+=int(candidate['body_bytes']);continue
                    descriptor=json.loads(call['descriptor_json']);context=json.loads(call['context_json']);receipt=json.loads(call['receipt_json']) if call['receipt_json'] else None
                    compact=copy_receipt(receipt)
                    if call['kind']=='tool':descriptor={k:v for k,v in descriptor.items() if k!='arguments'};descriptor['arguments']={}
                    body={'descriptor_json':call['descriptor_json'],'context_json':call['context_json'],'receipt_json':call['receipt_json']}
                    raw=canonical_bytes(body)
                    if len(raw)+stream_size>remaining():result['protected_read_bytes']+=int(candidate['body_bytes']);continue
                    size=self._retire(conn,root,'invstbot_gateway_call','call_key',call['call_key'],'call',tuple(body),
                        {'descriptor_json':_json(descriptor),'context_json':_json({'_body_retired_v1':True,**({'http_attempt_id':context['http_attempt_id']} if context.get('http_attempt_id') else {})}),'receipt_json':_json(compact) if compact else None},remaining())
                    if not size:continue
                    conn.execute('DELETE FROM invstbot_gateway_stream WHERE call_key=?',(call['call_key'],))
                    result['calls']+=1;result['bytes']+=size+stream_size
                workspace=conn.execute('SELECT root_run_id FROM invstbot_micro_workspace WHERE root_run_id=?',(rid,)).fetchone()
                if workspace:
                    size=self._retire(conn,root,'invstbot_micro_workspace','root_run_id',rid,'micro_workspace',('files_json','state_json','reports_json','control_json','candidate_json'),
                        {'files_json':'{}','state_json':'{}','reports_json':'{}','control_json':'{}','candidate_json':None},remaining())
                    if size:result['workspaces']+=1;result['bytes']+=size
                if result['actions']<self.policy.batch_actions:
                    action_key="CONCAT(CAST(a.root_run_id AS CHAR),':',a.action_id)" if _is_mysql_conn(conn) else "CAST(a.root_run_id AS TEXT)||':'||a.action_id"
                    actions=self._page(conn,rid,'actions',"SELECT a.action_id,LENGTH(a.result_json) AS body_bytes FROM invstbot_micro_action a WHERE root_run_id=? AND LENGTH(a.result_json)<=? AND NOT EXISTS(SELECT 1 FROM invstbot_retention_tombstone t WHERE t.target_type='micro_action' AND t.target_id="+action_key+")",'a.action_id',(rid,self.policy.batch_bytes),self.policy.batch_actions-result['actions'])
                    for candidate in actions:
                        if int(candidate['body_bytes'])>remaining():continue
                        action=conn.execute('SELECT action_id,result_json FROM invstbot_micro_action WHERE root_run_id=? AND action_id=?'+_lock(conn),(rid,candidate['action_id'])).fetchone()
                        ident=str(rid)+':'+action['action_id'];raw=action['result_json'].encode()
                        if len(raw)>remaining() or conn.execute("SELECT 1 FROM invstbot_retention_tombstone WHERE target_type='micro_action' AND target_id=?",(ident,)).fetchone():continue
                        self._record(conn,root,'micro_action',ident,hashlib.sha256(raw).hexdigest(),len(raw),{})
                        conn.execute('UPDATE invstbot_micro_action SET result_json=? WHERE root_run_id=? AND action_id=?',(_json({'retired':True,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}),rid,action['action_id']))
                        result['actions']+=1;result['bytes']+=len(raw)
                if remaining()<=0:break
        return result


def copy_receipt(receipt):
    if not receipt or 'result' not in receipt:return receipt
    result=receipt['result']
    return {**receipt,'result':{'retired':True,'sha256':digest(result),'bytes':len(canonical_bytes(result))} if result is not None else None}
