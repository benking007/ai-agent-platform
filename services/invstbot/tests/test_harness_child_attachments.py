"""Typed upload provenance closes the private child -> root evidence path."""
import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest
from app.db import get_conn
from app.research_evidence import read_evidence,validate_findings_provenance
from invstbot_api.agent_gateway.contract import canonical,GatewayError
from invstbot_api.agent_gateway.service import GatewayService
from invstbot_api.harness.children import ChildStore
from test_gateway_children import parent,dispatch,finish
from test_harness_engine import engine

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'myfund/tests'))
import test_research_evidence as evidence_fixtures


def upload(p,*,kind='text',truncated=False):
    store=p['gateway'];claims=p['claims'];text='合成测试财报：本期营业收入100，经营现金流为正。'
    content=store.publish_blob(p['uid'],p['bid'],p['rid'],'artifact',text.encode())
    original=content if kind=='text' else store.publish_blob(p['uid'],p['bid'],p['rid'],'artifact',b'\x89PNG\r\n\x1a\nimage' if kind=='image' else b'%PDF synthetic original')
    if kind=='image':content=None
    for ref in (content,original):
        if ref:store.grant_ref(claims['execution_id'],ref['object_id'],'blob')
    with get_conn() as conn:create=json.loads(conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE kind='create'").fetchone()[0])
    body=store.control_read_snapshot(p['uid'],p['bid'],p['rid'],claims['execution_id'],create['input_ref'])['body']
    body['attachment_refs']=[{'source_id':'a'*32,'name':'source.txt' if kind=='text' else 'source.pdf' if kind=='pdf' else 'source.png',
        'mime':'text/plain' if kind=='text' else 'application/pdf' if kind=='pdf' else 'image/png','kind':kind,
        'original_ref':original,'content_ref':content,'truncated':truncated,'historical':False}]
    saved=store.publish_snapshot(p['uid'],p['bid'],p['rid'],'input',body);store.grant_ref(claims['execution_id'],saved['ref'])
    with get_conn() as conn:
        conn.execute('DELETE FROM invstbot_gateway_grant WHERE execution_id=? AND object_id=?',(claims['execution_id'],create['input_ref']))
        create['input_ref']=saved['ref']
        conn.execute("UPDATE invstbot_engine_delivery SET payload_json=? WHERE kind='create'",(canonical(create).decode(),))
    return content or original,text


@pytest.mark.parametrize('kind',['text','pdf'])
def test_accepted_complete_upload_finishes_parent_evidence_without_fake_tool_receipt(parent,kind):
    p=parent;blob,text=upload(p,kind=kind);ref=blob['object_id']
    receipt=dispatch(p,refs=[ref]);closed=finish(p,receipt,[ref])
    assert closed['result']['acceptance']=='accepted'
    context=p['gateway'].call_context(p['claims']);record=context['_mybot_research_evidence_state']['records'][0]
    assert record['id']==ref and record['result']==text
    assert record['source_kind']=='attachment' and record['source_locator']=='attachment:'+ref
    assert record['result_hash']==hashlib.sha256(text.encode()).hexdigest()
    with pytest.raises(GatewayError):p['gateway'].read_tool_receipt_by_ref(p['uid'],p['bid'],p['rid'],ref)
    visible={**context,'surface':'mybot_local','_mybot_research':True,'user_id':p['uid'],'bot_id':p['bid'],'run_id':p['rid']}
    assert read_evidence(visible,ref)['source_locator']=='attachment:'+ref
    assert validate_findings_provenance(evidence_fixtures.findings('attachment:'+ref),context['_mybot_research_evidence_state'])['ok']
    assert not validate_findings_provenance(evidence_fixtures.findings('toolreceipt:'+ref),context['_mybot_research_evidence_state'])['ok']
    with get_conn() as conn:child=ChildStore.get(conn,receipt['child_execution_id'])
    request={'command_id':'complete_file_evidence','operation':'complete_task','expected_plan_version':p['claims']['plan_version'],
        'payload':{'task_binding':{k:child[k] for k in ('task_id','task_revision','task_state_version')},'proposed_status':'completed','evidence_refs':[ref],'answer_ref':None}}
    GatewayService(p['gateway']).plan_command(p['claims'],request)
    task=next(t for t in p['ctrl'].snapshot()['tasks'] if t['task_id']=='facts')
    assert task['status']=='completed' and task['evidence_refs']==['attachment:'+ref]
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed'")
    assert p['gateway'].call_context(p['claims'])['_mybot_research_evidence_state']['records'][0]['id']==ref
    assert not p['gateway'].attachment_observations({**p['claims'],'goal_revision':p['claims']['goal_revision']+1})


@pytest.mark.parametrize('kind,truncated,selected',[('text',False,False),('text',True,True),('image',False,True)])
def test_unselected_incomplete_or_image_only_input_is_not_text_financial_evidence(parent,kind,truncated,selected):
    p=parent;blob,_=upload(p,kind=kind,truncated=truncated);ref=blob['object_id']
    receipt=dispatch(p,refs=[ref] if selected else [])
    finish(p,receipt,[ref] if selected else [])
    assert not p['gateway'].attachment_observations(p['claims'])
    assert not p['gateway'].call_context(p['claims']).get('_mybot_research_evidence_state')


def test_arbitrary_granted_artifact_and_directory_metadata_are_not_upload_observations(parent):
    p=parent;store=p['gateway'];obj=store.publish_blob(p['uid'],p['bid'],p['rid'],'artifact',b'not a frozen upload')
    store.grant_ref(p['claims']['execution_id'],obj['object_id'],'blob')
    with pytest.raises(GatewayError):dispatch(p,refs=[obj['object_id']])
    receipt=dispatch(p);assert finish(p,receipt,[obj['object_id']])['result']['acceptance']=='rejected'
    assert not store.attachment_observations(p['claims'])
