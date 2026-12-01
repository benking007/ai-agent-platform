"""Control-only product acceptance for private native micro-app executions."""
from __future__ import annotations

import json
from fastapi import HTTPException
from invstbot_api.agent_gateway.contract import GatewayError

from app.db import transaction_scope
from app.mybot_turn_store import _release,_event
from app.time_semantics import format_utc_storage,parse_timestamp,utc_now
from .contracts import canonical_bytes,validate
from .microapp_store import MicroAppStore,get_micro_binding,guard_micro_domain
from .microapp_builder import MicroAppBuilder
from .store import EngineConflict


def accounting_summary(conn,root_run_id):
    totals=conn.execute("SELECT COALESCE(SUM(CASE WHEN status='settled' THEN actual_input ELSE 0 END),0) AS input_tokens,"
        "COALESCE(SUM(CASE WHEN status='settled' THEN actual_output ELSE 0 END),0) AS output_tokens,"
        "COALESCE(SUM(CASE WHEN status='settled' THEN cached_input ELSE 0 END),0) AS cached_input_tokens,"
        "COALESCE(SUM(total_points),0) AS points,COALESCE(SUM(CASE WHEN status IN ('sending','unknown') THEN 1 ELSE 0 END),0) AS unknown_calls "
        "FROM invstbot_model_attempt WHERE run_id=?",(root_run_id,)).fetchone()
    usage={key:int(totals[key]) for key in ('input_tokens','output_tokens','cached_input_tokens')}
    return usage,{'status':'settled' if not totals['unknown_calls'] else 'usage_pending','points':int(totals['points']),
        'refunded_points':0,'billing_owner':'model_proxy_attempt_v1','unknown_calls':int(totals['unknown_calls'])}


class MicroAppDomain:
    def __init__(self,gateway,engine):
        self.gateway,self.engine=gateway,engine;self.store=MicroAppStore()
        self.builder=MicroAppBuilder(gateway,engine,domain=self.store)
        self._reconcile_cursor=0

    @staticmethod
    def _sync_display(conn,row):
        usage,billing=accounting_summary(conn,row['root_run_id'])
        if row['session']:
            state=json.loads(row['session']['state']);state['usage']=usage
            conn.execute('UPDATE micro_research_session SET state=? WHERE run_id=?',(json.dumps(state,ensure_ascii=False),row['micro_run_id']))
        conn.execute('UPDATE micro_research_run SET `usage`=?,billing=?,updated_at=? WHERE id=?',
            (json.dumps(usage),json.dumps(billing),format_utc_storage(),row['micro_run_id']))
        return usage,billing

    def fail(self,conn,root_run_id,reason,*,cancelled=False,product_error=None):
        from app.micro_research_recovery import CONTINUATION_ERRORS, product_failure_code
        from app.micro_research_session import purge_terminal_session
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        row=guard_micro_domain(conn,root_run_id,require_active=False)
        self._sync_display(conn,row)
        phase='cancelled' if cancelled else 'failed'
        product=product_failure_code(reason,product_error,cancelled=cancelled)
        if row['turn']['phase'] not in {'completed','partial','failed','cancelled'}:
            _release(conn,row['turn'],phase,phase);_event(conn,row['turn'],'turn.'+phase,{'reason_code':reason})
        if row['micro'] and row['micro']['status'] in {'queued','running'}:
            status='stopped' if cancelled else 'failed'
            seed_report=None
            keep_session_files=False
            if product in CONTINUATION_ERRORS:
                try:
                    seed_report=self._failure_baseline_report(conn,row)
                except (TypeError, ValueError, OSError):
                    seed_report=None
                    keep_session_files=True
            if seed_report is not None:
                conn.execute("UPDATE micro_research_run SET status=?,error=?,self_test=?,updated_at=? WHERE id=?",
                    (status,product,json.dumps(seed_report,ensure_ascii=False),format_utc_storage(),row['micro_run_id']))
                try:
                    from app.micro_research_store import _materialize_failure_package
                    _materialize_failure_package(row['micro']['workspace'], seed_report['continuation']['files'])
                except OSError:
                    keep_session_files=True
            else:
                conn.execute("UPDATE micro_research_run SET status=?,error=?,updated_at=? WHERE id=?",(status,product,format_utc_storage(),row['micro_run_id']))
            if not keep_session_files:
                purge_terminal_session(conn,row['micro_run_id'],status)
        conn.execute('UPDATE invstbot_microapp_run SET status=?,error_code=?,updated_at=? WHERE root_run_id=? AND status IN (?,?,?,?)',
            (phase,reason,format_utc_storage(),root_run_id,'queued','running','validating','interrupted'))
        ModelAttemptLedger().release_final_hold(row['user_id'],row['execution_bot_id'],root_run_id)

    @staticmethod
    def _failure_baseline_report(conn,row):
        """Keep the two files and the gap set before the session body is purged."""
        from app.micro_research_recovery import continuation_baseline, with_continuation, workspace_package_files
        files,report,requirements,acceptance_suite=None,{},None,None
        workspace=conn.execute('SELECT files_json,reports_json,state_json FROM invstbot_micro_workspace WHERE root_run_id=?',(row['root_run_id'],)).fetchone()
        if workspace:
            files=json.loads(workspace['files_json'])
            reports=json.loads(workspace['reports_json'])
            state=json.loads(workspace['state_json'])
            requirements=state.get('requirements') if isinstance(state,dict) else None
            suite={'schema_version':1,'cases':requirements['acceptance']} if isinstance(requirements,dict) and isinstance(requirements.get('acceptance'),list) else None
            if isinstance(state,dict) and isinstance(state.get('acceptance_suite'),dict):
                suite=state['acceptance_suite']
            acceptance_suite=suite
            report={'business_acceptance':reports.get('business_acceptance') if isinstance(reports,dict) else None,
                    'requirements':requirements,'acceptance_suite':suite}
        session_files=None
        disk=None
        if row.get('session'):
            raw=row['session'].get('files')
            if raw:
                session_files=json.loads(raw) if isinstance(raw,str) else raw
            disk=workspace_package_files(row['session'].get('workspace'))
        seed=None
        for candidate in (files, disk, session_files):
            if not isinstance(candidate, dict):
                continue
            seed=continuation_baseline(files=candidate,report=report,requirements=requirements,acceptance_suite=acceptance_suite)
            if seed:
                break
        if not seed:return None
        return with_continuation(report,seed)

    def _continue_without_tools(self,conn,domain,binding,terminal):
        """Requeue a model step that stopped without tools.

        The product run stays running. The next execution's user text carries
        ``TURN_WITHOUT_TOOLS``. The opaque engine checkpoint cannot be appended,
        so it is dropped and the model reads the injected sentence with the
        files and obligation ledger that are already committed. A seal failure
        is not handled here. Once silent steps have used the call allowance,
        the stop is ``generation_budget_exceeded``, the same budget stop the
        in-process loop raises after its last call.
        """
        from app.micro_research_harness_core import TURN_WITHOUT_TOOLS, silent_model_step
        from app.micro_research_session import MAX_STATE_BYTES, _encode, _public_info
        from app.micro_research_store import run_limits
        if terminal.get('outcome')!='failed' or not silent_model_step(terminal.get('stop_reason')) or not domain.get('micro'):
            return False
        row=conn.execute('SELECT state FROM micro_research_session WHERE run_id=? AND user_id=?',(domain['micro_run_id'],domain['user_id'])).fetchone()
        if row is None:
            return False
        state=json.loads(row['state'])
        count=int(state.get('silence_continuations') or 0)+1
        if count>=run_limits(domain['micro']).max_calls:
            self.fail(conn,domain['root_run_id'],'generation_budget_exceeded')
            return True
        state['silence_continuations']=count
        state['pending_silence']=TURN_WITHOUT_TOOLS
        now=format_utc_storage()
        conn.execute('UPDATE micro_research_session SET state=?,public_info=?,lease_expires_at=?,updated_at=? WHERE run_id=? AND user_id=?',
            (_encode(state,MAX_STATE_BYTES),_public_info(state),now,now,domain['micro_run_id'],domain['user_id']))
        conn.execute('UPDATE micro_research_run SET lease_expires_at=?,updated_at=? WHERE id=?',(now,now,domain['micro_run_id']))
        if binding.get('session_id'):
            conn.execute('UPDATE invstbot_engine_session SET checkpoint_json=NULL,updated_at=? WHERE session_id=?',(now,binding['session_id']))
        _release(conn,domain['turn'],'queued')
        _event(conn,domain['turn'],'turn.queued',{'reason_code':'microapp_turn_without_tools'})
        return True

    def accept(self,conn,binding,terminal,ctrl):
        from app import micro_research_store as product
        from invstbot_api.agent_gateway.microapp_tools import MicroappTools,build_stop
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        domain=guard_micro_domain(conn,ctrl.run_id)
        proposal=terminal.get('candidate')
        # A Gateway-recorded stop (browser infrastructure, repair cap, no
        # progress) is final for this run; resuming would hit it again.
        if not (proposal and proposal['proposed_outcome']=='succeeded') and (stop:=build_stop(conn,ctrl.run_id)):
            self.fail(conn,ctrl.run_id,stop['code'],product_error=stop['product_error']);return
        if terminal['outcome']=='interrupted':
            if self.store.has_unknown_io(conn,ctrl.run_id):
                self.store.park(conn,domain);return
            session=conn.execute('SELECT checkpoint_json FROM invstbot_engine_session WHERE session_id=?',(binding['session_id'],)).fetchone()
            if session and session['checkpoint_json'] and parse_timestamp(domain['session']['deadline'])>utc_now():
                _release(conn,domain['turn'],'queued');_event(conn,domain['turn'],'turn.queued',{'reason_code':'microapp_checkpoint_recovery'})
                return
            self.store.park(conn,domain);return
        if not proposal or proposal['proposed_outcome']!='succeeded':
            if self.store.has_unknown_io(conn,ctrl.run_id):
                self.store.park(conn,domain);return
            # A step with no tool call is not a failed build. Inject the same
            # sentence the in-process loop appends, and let the next execution
            # continue. A recorded seal stop was already taken above.
            if self._continue_without_tools(conn,domain,binding,terminal):return
            self.fail(conn,ctrl.run_id,'MICRO_NATIVE_INCOMPLETE');return
        try:
            sealed=MicroappTools.candidate_for_control(conn,ctrl.run_id)
            if not proposal.get('answer_ref') or proposal['answer_ref']!=sealed['candidate_ref']:raise EngineConflict('MICRO_CANDIDATE_REQUIRED')
            packet=validate('MicroappCandidate',json.loads(self.gateway.read_owned_blob(ctrl.user_id,ctrl.bot_id,ctrl.run_id,binding['execution_id'],proposal['answer_ref'])))
            if canonical_bytes(packet)!=canonical_bytes(sealed['candidate']):raise EngineConflict('MICRO_CANDIDATE_STALE')
            usage,billing=self._sync_display(conn,domain)
            product.complete_run_with_billing(domain['user_id'],domain['app_id'],domain['micro_run_id'],lambda:billing,
                self_test=sealed['self_test'],package=sealed['package'],usage=usage,worker=domain['domain_worker'],_harness_native=True)
            state=ctrl._guard(conn)
            seq=_event(conn,state,'task.completed',{'source':'platform_micro_candidate'},'micro_build')
            validation={'status':'passed','checks':[{'check':'platform_micro_candidate','passed':True}],'artifact_refs':[sealed['candidate_ref']]}
            conn.execute("UPDATE mybot_turn_task SET status='completed',task_state_version=?,state_json=?,updated_at=? WHERE run_id=? AND task_id='micro_build' AND status='in_progress'",
                (seq,json.dumps(validation),format_utc_storage(),ctrl.run_id))
            ctrl.finalize('succeeded',answer='microapp_candidate:'+sealed['candidate']['artifact_hash'])
            conn.execute("UPDATE invstbot_microapp_run SET status='passed',terminal_json=?,updated_at=? WHERE root_run_id=?",
                (json.dumps(sealed['candidate'],ensure_ascii=False),format_utc_storage(),ctrl.run_id))
            ModelAttemptLedger().release_final_hold(ctrl.user_id,ctrl.bot_id,ctrl.run_id)
        except (ValueError,KeyError,HTTPException,GatewayError) as exc:
            self.fail(conn,ctrl.run_id,getattr(exc,'code','MICRO_CANDIDATE_INVALID'))

    def reconcile(self):
        for first in self.store.active(after_run_id=self._reconcile_cursor):
            self._reconcile_cursor=first['root_run_id']
            with transaction_scope() as conn:
                row=guard_micro_domain(conn,first['root_run_id'],require_active=False)
                if not row['app_active'] or not row['base_valid'] or (row['micro'] and row['micro']['status'] in {'stopped','discarded'}):
                    self.fail(conn,first['root_run_id'],'MICRO_DOMAIN_REVOKED',cancelled=True)
                elif parse_timestamp(row['turn']['expires_at'])<=utc_now() or (row['session'] and parse_timestamp(row['session']['deadline'])<=utc_now()):
                    self.fail(conn,first['root_run_id'],'MICRO_ABSOLUTE_EXPIRY')
                elif row['turn']['phase'] in {'failed','cancelled','partial'}:
                    self.fail(conn,first['root_run_id'],'MICRO_EXECUTION_CLOSED',cancelled=row['turn']['phase']=='cancelled')
                elif row['turn']['phase']=='queued' and row['status'] in {'running','validating'} and self.store.has_unknown_io(conn,first['root_run_id']):
                    self.store.park(conn,row)
