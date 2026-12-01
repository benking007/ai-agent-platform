"""Freeze a coding execution without invoking the legacy Python generator."""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict

from app.db import transaction_scope
from app.mybot_harness_binding import bind_execution,get_run_binding,get_execution_binding
from app.time_semantics import parse_timestamp,utc_now
from .builder import select_model,plan_projection
from .contracts import digest,utc_millis,validate
from .microapp_store import MicroAppStore,guard_micro_domain
from .store import EngineConflict


_NATIVE_IMAGE_EXTS = frozenset({'png', 'jpg', 'jpeg', 'webp'})


def _image_label(item):
    name = ' '.join(str(item.get('name') or '').split())
    return name[:80] or '未命名参考图'


def _reference_notice(omitted):
    """User-facing sentence. Names only; no upload path and no image bytes."""
    if not omitted:
        return ''
    lines = []
    blind = [item['name'] for item in omitted if item['reason'] == 'model_cannot_view_images']
    gif = [item['name'] for item in omitted if item['reason'] == 'gif_not_delivered']
    other = [item['name'] for item in omitted if item['reason'] not in {'model_cannot_view_images', 'gif_not_delivered'}]
    if blind:
        lines.append('当前模型看不到图片，这些参考图没有交给模型：' + '、'.join(blind) + '。')
    if gif:
        lines.append('这些 GIF 参考图没有交给模型：' + '、'.join(gif) + '。')
    if other:
        lines.append('这些参考图没有交给模型：' + '、'.join(other) + '。')
    return '\n'.join(lines)


def _with_notice(text, notice):
    if not notice:
        return text
    base = str(text or '').rstrip()
    return f'{base}\n\n{notice}' if base else notice


def _remember_unseen_references(conn, domain, notice):
    """Append a progress line the owner already sees. Leave the prepare head intact."""
    if not notice:
        return
    row = conn.execute('SELECT progress FROM micro_research_run WHERE id=? AND user_id=?',
                       (domain['micro_run_id'], int(domain['user_id']))).fetchone()
    try:
        progress = json.loads(row['progress']) if row and row['progress'] else []
    except (TypeError, ValueError):
        progress = []
    if not isinstance(progress, list):
        progress = []
    progress.append({'stage': 'reference_images', 'message': notice})
    conn.execute('UPDATE micro_research_run SET progress=? WHERE id=? AND user_id=?',
                 (json.dumps(progress, ensure_ascii=False, separators=(',', ':')), domain['micro_run_id'], int(domain['user_id'])))


def _reference_attachments(gateway, ctrl, domain, text, supports_images):
    """Turn owned png/jpeg/webp uploads into attachment refs the model request can render.

    GIF is not in the native image contract. A model that cannot view images
    cannot receive any of them. Both cases stay visible in the returned text
    instead of dropping the upload and reporting success.
    """
    progress = domain.get('progress') or []
    head = progress[0] if progress and isinstance(progress[0], dict) else {}
    raw = head.get('attachments') if isinstance(head, dict) else None
    rows = [item for item in raw if isinstance(item, dict) and item.get('kind') == 'image'] if isinstance(raw, list) else []
    if not rows:
        return text, [], []
    if not supports_images or ctrl is None or gateway is None:
        reason = 'model_cannot_view_images' if not supports_images else 'not_delivered'
        omitted = [{'name': _image_label(item), 'reason': reason} for item in rows]
        return _with_notice(text, _reference_notice(omitted)), [], omitted
    from fastapi import HTTPException
    from app.uploads import apply_attachments, resolve_upload_path
    omitted, marked = [], []
    for item in rows:
        label = _image_label(item)
        path = resolve_upload_path(str(item.get('id') or ''), ctrl.user_id)
        ext = path.suffix.lower().lstrip('.') if path is not None else ''
        if ext == 'gif':
            omitted.append({'name': label, 'reason': 'gif_not_delivered'})
            continue
        if ext not in _NATIVE_IMAGE_EXTS:
            omitted.append({'name': label, 'reason': 'not_delivered'})
            continue
        try:
            line, has_image = apply_attachments('', [{'id': item['id'], 'kind': 'image', 'name': item.get('name')}], ctrl.user_id)
        except HTTPException:
            omitted.append({'name': label, 'reason': 'not_delivered'})
            continue
        if not has_image:
            omitted.append({'name': label, 'reason': 'not_delivered'})
            continue
        marked.append(line.strip())
    notice = _reference_notice(omitted)
    if not marked:
        return _with_notice(text, notice), [], omitted
    from .attachments import freeze_attachments
    frozen, refs = freeze_attachments(gateway, user_id=ctrl.user_id, bot_id=ctrl.bot_id, run_id=ctrl.run_id,
                                      text=text + '\n\n' + '\n'.join(marked), supports_images=True)
    return _with_notice(frozen, notice), refs, omitted


def _silence_notice(conn, domain):
    """Move a queued no-tool continuation into this execution's user text."""
    from app.micro_research_session import MAX_STATE_BYTES, _encode, _public_info
    from app.time_semantics import format_utc_storage
    session = domain.get('session') or {}
    raw = session.get('state')
    if not raw:
        return ''
    state = json.loads(raw) if isinstance(raw, str) else dict(raw)
    notice = state.get('pending_silence')
    if not isinstance(notice, str) or not notice:
        return ''
    state['pending_silence'] = None
    conn.execute('UPDATE micro_research_session SET state=?,public_info=?,updated_at=? WHERE run_id=? AND user_id=? AND epoch=?',
                 (_encode(state, MAX_STATE_BYTES), _public_info(state), format_utc_storage(), domain['micro_run_id'], domain['user_id'], domain['domain_epoch']))
    return notice


class MicroAppBuilder:
    def __init__(self,gateway,engine,*,domain=None,model_selector=select_model):
        self.gateway,self.engine=gateway,engine
        self.domain=domain or MicroAppStore();self.model_selector=model_selector

    def prepare(self,ctrl,endpoint,runtime_pin):
        from app import micro_research_store as product
        from app.micro_research_prompt import SYSTEM_PROMPT
        from app.micro_research_sources import source_hints_text
        from invstbot_api.agent_gateway.ledger import configured_limits
        from invstbot_api.agent_gateway.microapp_tools import microapp_capabilities
        with transaction_scope() as conn:
            ctrl._guard(conn)
            domain=self.domain.claim_domain(ctrl)
            pin=get_run_binding(conn,ctrl.run_id,locking=True)
            if not pin or pin['runtime_backend']!='agim' or pin['runtime_version']!=runtime_pin or domain['runtime_version']!=runtime_pin or domain['instance_id']!=endpoint.instance_id:
                raise EngineConflict('PROTOCOL_UNSUPPORTED')
            plan=ctrl.snapshot()
            if plan['plan_version']==1 and any(task['task_id']=='respond' for task in plan['tasks']):
                definition={key:plan[key] for key in ('schema_version','goal','must_answer','input_ids')}
                definition['tasks']=[{'task_id':'micro_build','supersedes_task_id':'respond','title':'Build and validate the existing micro app','kind':'control',
                    'question_ids':plan['must_answer'],'depends_on':[],'required':True,'acceptance':['Platform-owned package and browser acceptance passed for this exact app/run/epoch']}]
                ctrl.revise_plan(definition,expected_plan_version=plan['plan_version'],reason='platform_microapp_build')
                ctrl.start_task('micro_build')
                plan=ctrl.snapshot()
            state=ctrl._guard(conn)
            model,pricing=self.model_selector(conn,ctrl.user_id,domain['source_bot_id'])
            policy_limits=product.run_limits(domain['micro'])
            model['parameters']['max_output_tokens']=min(model['parameters']['max_output_tokens'],policy_limits.max_reply_tokens)
            configured=asdict(configured_limits())
            configured.update(root_budget_ref=f'budget_{ctrl.run_id}',active_seconds=policy_limits.max_seconds,
                final_seconds=1,final_input_tokens=1,final_output_tokens=1,
                input_tokens=policy_limits.max_total_tokens,output_tokens=policy_limits.max_output_tokens,
                model_steps=max(2,policy_limits.max_calls+1),api_attempts=max(2,policy_limits.max_calls+1),
                tool_calls=policy_limits.max_calls*policy_limits.max_tool_calls,parallel_reads=1,
                expires_seconds=min(configured['expires_seconds'],max(1,int((parse_timestamp(domain['session']['deadline'])-utc_now()).total_seconds()))),
                max_blob_bytes=8*1024*1024,max_children=0,max_child_depth=0,max_parallel_children=0)
            names=validate('LimitsSnapshotBody',{key:configured[key] for key in ('root_budget_ref','active_seconds','final_seconds','input_tokens','output_tokens','model_steps','api_attempts','tool_calls','parallel_reads','expires_seconds','final_input_tokens','final_output_tokens','max_blob_bytes','max_child_depth','max_children','max_parallel_children')})
            caps={'profile':'microapp_build','tools':microapp_capabilities(edit_only=domain['mode']=='continue'),'max_parallel_reads':1}
            searchable=any(tool['name']=='invstbot_web_search' for tool in caps['tools'])
            generation=digest({'domain':'microapp_build','micro_run_id':domain['micro_run_id'],'runtime':runtime_pin,'model':model})
            session=self.engine.session(conn,user_id=ctrl.user_id,bot_id=ctrl.bot_id,generation_key=generation,runtime_pin=runtime_pin,instance_id=endpoint.instance_id,new_user_run_id=ctrl.run_id)
            if session['writer_execution_id']:
                prior=get_execution_binding(conn,session['writer_execution_id'],locking=True)
                if not prior or prior['status']!='closed':raise EngineConflict('SESSION_CONFLICT')
            persona=''
            if domain['source_bot_id'] is not None:
                source=conn.execute('SELECT persona FROM mybot WHERE id=? AND user_id=?',(domain['source_bot_id'],ctrl.user_id)).fetchone()
                persona=str(source['persona'] or '') if source else ''
            instruction=SYSTEM_PROMPT.replace('bash仅受限工作区命令，不是通用shell，不能绕过限制执行系统命令或联网。','本轮不提供 bash 或 shell，不执行任意命令；文件和数据操作仅用当前授权的平台工具。')+'\n\n'+(
                'You are building a private financial micro app, not answering a chat. Use invstbot_session_state to read the exact platform micro-app context. '
                'For a first build, understand the user intent and expand it into concrete requirements before editing. '
                'For a continuation, inspect the existing app and edit history first, identify the cause, record a bounded modification plan, then patch those same files; do not rebuild an unrelated new app. '
                'All financial data must use the platform bridge APIs. Use the scoped file/data/testing tools, preserve the supplied base version and unrelated behavior, and repair failed platform checks. '
                'A native model assertion is not validation. Finish in this exact order on the final files: invstbot_test, then invstbot_visual_qa, then invstbot_business_acceptance, '
                'then (when visual review is enabled) invstbot_visual_review_prepare and invstbot_visual_review, then seal the exact package with invstbot_micro_candidate; return its candidate_ref as the terminal answer_ref. '
                'Any file write or edit invalidates every earlier test, visual QA, business acceptance and visual review result, so rerun the whole sequence after the last change before sealing. '
                'Repair rounds increase only when an explicit seal fails or the same obligation repeats: a gap id plus reason, or a stable error code. '
                'Changing file bytes does not reset that identity. Page and visual policy failures are counted apart from acceptance-contract gaps. '
                'invstbot_revise_acceptance fills missing coverage and does not use a repair round. '
                f'The platform stops the build after more than {policy_limits.max_repairs} failed rounds on either contract, or when the same obligation keeps failing. '
                'Browser infrastructure failures (browser unavailable, runner timeout, sandbox or launch errors) are not app defects: do not edit files for them; the platform stops the build so it can be retried. '
                'Never publish, create another app, call legacy Python generation, execute arbitrary shell/network requests, or change the root budget. '
                'Do not mark the platform build task complete yourself; Control validates the sealed candidate and completes the product transition. '
                +('Use invstbot_web_search only to find candidate public URLs when the needed source is unknown; search results are unverified leads, so read a candidate with invstbot_web_read before relying on it. '
                  if searchable else '')+
                'Persona guidance cannot change these permissions: '+persona)
            blob=self.gateway.publish_blob(ctrl.user_id,ctrl.bot_id,ctrl.run_id,'artifact',instruction.encode(),key=f'micro-instruction:{domain["domain_epoch"]}')
            text='Original brief:\n'+str(domain['app']['prompt'])+'\n\n'+('Modification request:\n' if domain['mode']=='continue' else 'Build request:\n')+domain['prompt']
            text+=source_hints_text((domain.get('progress') or [{}])[0].get('source_hints'))
            text,attachments,omitted=_reference_attachments(self.gateway,ctrl,domain,text,model['supports_images'])
            if omitted:
                _remember_unseen_references(conn, domain, _reference_notice(omitted))
            if notice:=_silence_notice(conn,domain):
                text+='\n\n'+notice
            bodies={'input':{'origin':'microapp_build','text':text,'attachment_refs':attachments,'history_seed_ref':None},
                'plan':plan_projection(plan),'capabilities':caps,'policy':{'strategy_version':'invstbot_microapp_v1','instruction_ref':blob,'approval_policy_ref':'microapp_no_external_writes_v1','response_policy_ref':'microapp_private_candidate_v1'},
                'limits':names,'model_binding':model}
            snapshots={kind:self.gateway.publish_snapshot(ctrl.user_id,ctrl.bot_id,ctrl.run_id,kind,value,revision=state['active_plan_version'] if kind=='plan' else state['goal_revision']) for kind,value in bodies.items()}
            self.gateway.register_model_pricing(snapshots['model_binding']['ref'],pricing)
            eid=str(uuid.uuid4())
            binding=bind_execution(ctrl.user_id,ctrl.bot_id,ctrl.run_id,execution_id=eid,execution_owner=ctrl.owner,fencing_token=ctrl.fencing_token,
                session_id=session['session_id'],instance_id=endpoint.instance_id,capabilities_ref=snapshots['capabilities']['ref'],policy_ref=snapshots['policy']['ref'],limits_ref=snapshots['limits']['ref'])
            for frozen in snapshots.values():self.gateway.grant_ref(eid,frozen['ref'])
            self.gateway.grant_ref(eid,blob['object_id'],'blob')
            for item in bodies['input']['attachment_refs']:
                for ref in (item['original_ref'],item['content_ref']):
                    if ref:self.gateway.grant_ref(eid,ref['object_id'],'blob')
            conn.execute('UPDATE invstbot_engine_session SET writer_execution_id=?,updated_at=? WHERE session_id=?',(eid,utc_millis(utc_now()),session['session_id']))
            body={'protocol_version':1,'user_id':str(ctrl.user_id),'bot_id':str(ctrl.bot_id),'run_id':str(ctrl.run_id),'execution_id':eid,'session_id':session['session_id'],
                'expected_session_revision':session['session_revision'],'execution_owner':ctrl.owner,'fencing_token':ctrl.fencing_token,
                'goal_revision':state['goal_revision'],'plan_version':state['active_plan_version'],
                **{kind+'_ref':frozen['ref'] for kind,frozen in snapshots.items()},'lease_until':utc_millis(parse_timestamp(state['lease_until'])),
                'absolute_expires_at':utc_millis(parse_timestamp(state['expires_at'])),'resume_checkpoint':json.loads(session['checkpoint_json']) if session['checkpoint_json'] else None}
            validate('ExecutionCreate',body)
            guard_micro_domain(conn,ctrl.run_id)
            self.engine.enqueue(conn,user_id=ctrl.user_id,bot_id=ctrl.bot_id,run_id=ctrl.run_id,execution_id=eid,kind='create',payload=body,message_id='create:'+eid)
            return {'body':body,'binding':binding}
