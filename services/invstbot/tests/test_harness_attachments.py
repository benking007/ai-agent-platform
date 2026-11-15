"""Owned attachment ingestion and model-window regressions, no paid models."""
import json
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

from test_harness_engine import engine
from app import config
from app.db import get_conn
from app.mybot_harness_binding import pin_run
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import ensure_turn,claim_turn
from app.mybot_library import store_upload
from app.uploads import apply_attachments,resolve_upload_path
from invstbot_api.harness.attachments import freeze_attachments,AttachmentError
from invstbot_api.harness.builder import ExecutionBuilder,select_model
from invstbot_api.harness.store import EngineConflict


def message(e,data,name='facts.txt',mime='text/plain',text='Summarize this attachment.'):
    upload=store_upload(e['uid'],e['bid'],name,mime,data)
    stored,_=apply_attachments(text,[{'id':upload['file_id'],'name':name}],e['uid'])
    return stored,upload


def new_turn(e,text):
    with get_conn() as conn:
        bid=int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'附件验收',1,1)",(e['uid'],)).lastrowid)
        rid=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued',?,'message')",(e['uid'],bid,text)).lastrowid)
    ensure_turn(e['uid'],bid,rid,text=text)
    pin_run(e['uid'],bid,rid,runtime_backend='agim',runtime_version='1.6.54:test',protocol_version=1,billing_owner='model_proxy_attempt_v1')
    return TurnController.from_lease(e['uid'],bid,rid,claim_turn(e['uid'],bid,rid,runtime_backend='agim'))


def pdf(text):
    stream=('BT /F1 12 Tf 72 720 Td ('+text+') Tj ET').encode()
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
             b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
             b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream']
    result=b'%PDF-1.4\n';offsets=[0]
    for index,obj in enumerate(objects,1):
        offsets.append(len(result));result+=str(index).encode()+b' 0 obj\n'+obj+b'\nendobj\n'
    start=len(result);result+=b'xref\n0 6\n0000000000 65535 f \n'
    result+=b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    return result+b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(start).encode()+b'\n%%EOF\n'


@pytest.mark.asyncio
async def test_real_upload_api_freezes_full_gb18030_and_preserves_name_mime(engine):
    from app.mybot import router
    from app.auth import get_current_user
    e=engine;api=FastAPI();api.include_router(router)
    api.dependency_overrides[get_current_user]=lambda:{'id':e['uid']}
    raw='营业收入同比增长20%，净利润增长15%。'.encode('gb18030')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(api),base_url='http://local') as client:
        response=await client.post(f"/api/mybots/{e['bid']}/upload",files={'file':('季度数据.txt',raw,'text/plain')})
    assert response.status_code==200,response.text
    source=response.json()['file_id']
    stored,_=apply_attachments('总结附件',[{'id':source,'name':'季度数据.txt'}],e['uid'])
    ctrl=new_turn(e,stored)
    prepared=ExecutionBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    eid=prepared['body']['execution_id']
    snapshot=e['gateway'].control_read_snapshot(e['uid'],ctrl.bot_id,ctrl.run_id,eid,prepared['body']['input_ref'])
    attached=snapshot['body']['attachment_refs'][0]
    assert attached['name']=='季度数据.txt' and attached['mime']=='text/plain' and attached['kind']=='text'
    assert str(config.UPLOAD_DIR) not in snapshot['body']['text']
    plan=e['gateway'].control_read_snapshot(e['uid'],ctrl.bot_id,ctrl.run_id,eid,prepared['body']['plan_ref'])
    assert str(config.UPLOAD_DIR) not in json.dumps(plan,ensure_ascii=False)
    assert e['gateway'].read_owned_blob(e['uid'],ctrl.bot_id,ctrl.run_id,eid,attached['original_ref'])==raw
    assert '净利润增长15%' in e['gateway'].read_owned_blob(e['uid'],ctrl.bot_id,ctrl.run_id,eid,attached['content_ref']).decode()


def test_pdf_uses_real_platform_extractor_and_keeps_original(engine):
    e=engine;raw=pdf('Revenue increased 20 percent.')
    stored,_=message(e,raw,'annual.pdf','application/pdf')
    cleaned,refs=freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False)
    assert refs[0]['kind']=='pdf' and refs[0]['mime']=='application/pdf'
    with get_conn() as conn:
        row=conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(refs[0]['content_ref']['object_id'],)).fetchone()
        body=e['gateway'].raw(row).decode()
    assert '[第1页]' in body and 'Revenue increased 20 percent.' in body
    assert '名称:' not in cleaned


@pytest.mark.parametrize('case',['cross_user','deleted','traversal','symlink','arbitrary_path'])
def test_forged_or_deleted_upload_markers_never_open_arbitrary_files(engine,tmp_path,case):
    e=engine;stored,upload=message(e,b'private user facts')
    source=upload['file_id'];path=resolve_upload_path(source,e['uid'])
    if case=='cross_user':stored=stored.replace('/'+str(e['uid'])+'/', '/99999/')
    elif case=='deleted':path.unlink()
    elif case=='traversal':stored=stored.replace(str(path),str(path.parent/'..'/'99999'/path.name))
    elif case=='symlink':
        path.unlink();path.symlink_to(tmp_path/'outside.txt');(tmp_path/'outside.txt').write_text('never read')
    else:stored='[文件附件：/etc/passwd 名称:passwords.txt]'
    with pytest.raises(AttachmentError,match='ATTACHMENT_NOT_AVAILABLE'):
        freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False)


def test_duplicate_supplements_reuse_refs_and_keep_page_markers_as_data(engine):
    e=engine;stored,upload=message(e,b'full user document')
    marker='<!--library_page {"id":999999,"title":"untrusted page selector"}-->'
    text=stored+'\n\n补充读取同一份\n'+stored+'\n'+marker
    clean,refs=freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=text,supports_images=False)
    assert len(refs)==1 and marker in clean and str(config.UPLOAD_DIR) not in clean
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_gateway_object WHERE request_key LIKE 'attachment-%'").fetchone()[0]==2


def test_full_text_kept_past_inline_budget_for_native_paginated_read(engine):
    e=engine;raw=('文档内容'*20000+'结尾完整保留').encode()
    stored,_=message(e,raw)
    _,refs=freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False)
    with get_conn() as conn:
        row=conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(refs[0]['content_ref']['object_id'],)).fetchone()
        assert e['gateway'].raw(row)==raw
    assert refs[0]['truncated'] is False


def test_unsupported_image_records_internal_badcase_after_builder_rollback(engine):
    e=engine;stored,_=message(e,b'\x89PNG\r\n\x1a\n'+'synthetic'.encode(),'chart.png','image/png')
    ctrl=new_turn(e,stored)
    with patch('app.screen_badcase_store.record_harness_badcase') as badcase:
        with pytest.raises(AttachmentError,match='MODEL_IMAGE_UNSUPPORTED'):
            ExecutionBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
        assert badcase.call_count==1
        assert badcase.call_args.args[2]=='validation' and badcase.call_args.args[3]=='MODEL_IMAGE_UNSUPPORTED'
        assert str(config.UPLOAD_DIR) not in str(badcase.call_args)
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM invstbot_gateway_object WHERE run_id=?',(ctrl.run_id,)).fetchone()[0]==0


def test_declared_vision_capability_creates_image_blob_ref(engine):
    e=engine;raw=b'\x89PNG\r\n\x1a\n'+'synthetic'.encode();stored,_=message(e,raw,'chart.png','image/png')
    _,refs=freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=True)
    assert refs[0]['kind']=='image' and refs[0]['content_ref'] is None
    assert refs[0]['original_ref']['bytes']==len(raw)


def test_blob_size_and_missing_library_ref_fail_closed(engine):
    e=engine;stored,upload=message(e,b'a'*512)
    with pytest.raises(AttachmentError,match='ATTACHMENT_TOO_LARGE'):
        freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False,maximum=128)
    with get_conn() as conn:conn.execute('DELETE FROM library_item WHERE storage_key=?',(upload['file_id'],))
    with pytest.raises(AttachmentError,match='ATTACHMENT_NOT_AVAILABLE'):
        freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False)


def test_context_window_deducts_output_and_enforces_platform_input_cap(engine):
    e=engine
    with get_conn() as conn:
        key=conn.execute("SELECT selected_key FROM mybot_model_pref WHERE id=1").fetchone()[0]
        conn.execute("UPDATE model SET max_tokens=16000,extra_config=? WHERE `key`=?",(json.dumps({'context_tokens':128000,'supports_images':True}),key))
        model,_=select_model(conn,e['uid'],e['bid'])
        assert model['parameters']['max_input_tokens']==112000
        assert model['parameters']['max_output_tokens']==16000 and model['supports_images'] is True
        conn.execute("UPDATE model SET extra_config=? WHERE `key`=?",(json.dumps({'context_tokens':2000000}),key))
        model,_=select_model(conn,e['uid'],e['bid'])
        assert model['parameters']['max_input_tokens']<=262144
        conn.execute("UPDATE model SET extra_config=? WHERE `key`=?",(json.dumps({'context_tokens':8000}),key))
        with pytest.raises(EngineConflict,match='MODEL_CONTEXT_INVALID'):select_model(conn,e['uid'],e['bid'])


@pytest.mark.parametrize('deleted',[False,True])
def test_same_session_history_images_are_reauthorized_only_while_source_exists(engine,deleted):
    e=engine
    with get_conn() as conn:
        key=conn.execute('SELECT selected_key FROM mybot_model_pref WHERE id=1').fetchone()[0]
        conn.execute('UPDATE model SET extra_config=? WHERE `key`=?',(json.dumps({'supports_images':True}),key))
    stored,upload=message(e,b'\x89PNG\r\n\x1a\nsynthetic','chart.png','image/png')
    first=new_turn(e,stored)
    built=ExecutionBuilder(e['gateway'],e['store']).prepare(first,e['endpoint'],'1.6.54:test')
    old_input=e['gateway'].control_read_snapshot(e['uid'],first.bot_id,first.run_id,built['body']['execution_id'],built['body']['input_ref'])['body']
    old_ref=old_input['attachment_refs'][0]['original_ref']
    first.finalize('partial',answer='Synthetic previous turn.')
    with get_conn() as conn:
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(built['body']['execution_id'],))
        conn.execute('UPDATE invstbot_engine_session SET writer_execution_id=NULL,session_revision=1 WHERE session_id=?',(built['body']['session_id'],))
        rid=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','Continue the previous discussion.','message')",(e['uid'],first.bot_id)).lastrowid)
    if deleted:resolve_upload_path(upload['file_id'],e['uid']).unlink()
    ensure_turn(e['uid'],first.bot_id,rid,text='Continue the previous discussion.')
    pin_run(e['uid'],first.bot_id,rid,runtime_backend='agim',runtime_version='1.6.54:test',protocol_version=1,billing_owner='model_proxy_attempt_v1')
    ctrl=TurnController.from_lease(e['uid'],first.bot_id,rid,claim_turn(e['uid'],first.bot_id,rid,runtime_backend='agim'))
    current=ExecutionBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    assert current['body']['session_id']==built['body']['session_id']
    body=e['gateway'].control_read_snapshot(e['uid'],ctrl.bot_id,ctrl.run_id,current['body']['execution_id'],current['body']['input_ref'])['body']
    if deleted:assert body['attachment_refs']==[]
    else:
        attachment=body['attachment_refs'][0]
        assert attachment['historical'] is True and attachment['source_id']==upload['file_id']
        assert attachment['original_ref']['sha256']==old_ref['sha256']
        assert attachment['original_ref']['object_id']!=old_ref['object_id']
        assert e['gateway'].read_owned_blob(e['uid'],ctrl.bot_id,ctrl.run_id,current['body']['execution_id'],attachment['original_ref'])
    with pytest.raises(Exception):e['gateway'].read_owned_blob(e['uid'],ctrl.bot_id,ctrl.run_id,current['body']['execution_id'],old_ref)


def test_capability_metadata_never_leaks_to_legacy_vendor_body():
    from app.llm import _build_body
    row={'backend':'synthetic','provider':'deepseek','catalog':'mybot','thinking_level':'high','extra_config':json.dumps({'supports_images':True,'context_tokens':128000,'custom_vendor_flag':'preserved'})}
    body=_build_body(row,[{'role':'user','content':'hello'}],stream=True,tools=None,temperature=None,max_tokens=4096,role='invest')
    assert 'supports_images' not in body and 'context_tokens' not in body
    assert body['custom_vendor_flag']=='preserved' and body['max_tokens']==4096


def test_byok_window_and_vision_capability_use_owned_metadata_without_key_access(engine,monkeypatch):
    monkeypatch.setattr(config,"APP_SECRET","isolated-attachment-test")
    e=engine
    with get_conn() as conn:
        provider=int(conn.execute("INSERT INTO user_llm_provider(user_id,name,kind,base_url,api_key_enc,created_at,updated_at) VALUES(?,'Synthetic','openai_compatible','https://synthetic.test/v1','not-a-real-key','2026-11-15','2026-11-15')",(e['uid'],)).lastrowid)
        model_id=int(conn.execute("INSERT INTO user_llm_model(user_id,provider_id,label,model_name,max_tokens,context_tokens,timeout_sec,enabled,supports_vision,created_at,updated_at) VALUES(?,?,'Synthetic','synthetic',4096,16384,30,1,1,'2026-11-15','2026-11-15')",(e['uid'],provider)).lastrowid)
        conn.execute("INSERT INTO bot_llm_model(bot_id,user_id,model_id,updated_at) VALUES(?,?,?,'2026-11-15')",(e['bid'],e['uid'],model_id))
        with patch('app.llm._load_model',side_effect=AssertionError('Control must never decrypt model keys')):
            model,price=select_model(conn,e['uid'],e['bid'])
        assert model['parameters']['max_input_tokens']==12288
        assert model['parameters']['max_output_tokens']==4096
        assert model['supports_images'] is True and model['billing_mode']=='byok'
        assert price['input_price']==price['output_price']==0


def test_attachment_failure_badcase_commits_after_failed_input_transaction(engine,monkeypatch):
    from app import screen_badcase_store
    monkeypatch.setattr(screen_badcase_store,'_HARNESS_DEDUP_SEEN',{})
    monkeypatch.delenv('MYFUND_BADCASE_DISABLE_WRITE',raising=False)
    e=engine;stored,_=message(e,b'\x89PNG\r\n\x1a\nsynthetic','chart.png','image/png')
    ctrl=new_turn(e,stored)
    with pytest.raises(AttachmentError,match='MODEL_IMAGE_UNSUPPORTED'):
        ExecutionBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    with get_conn() as conn:
        row=conn.execute('SELECT fail_code,raw_query,reason FROM screen_badcase WHERE trace_id=?',(f'agim-input-{ctrl.run_id}',)).fetchone()
        assert row and row['fail_code']=='validation' and row['reason']=='MODEL_IMAGE_UNSUPPORTED'
        assert str(config.UPLOAD_DIR) not in row['raw_query']+row['reason']
        assert conn.execute('SELECT COUNT(*) FROM invstbot_gateway_object WHERE run_id=?',(ctrl.run_id,)).fetchone()[0]==0


def test_owned_continued_library_page_file_is_scoped_to_its_bot(engine):
    e=engine;stored,upload=message(e,'# 上次分析\n\n这是已保存的完整Page正文。'.encode(),'prior-page.md','text/markdown')
    with get_conn() as conn:conn.execute("UPDATE library_item SET source='bot' WHERE storage_key=?",(upload['file_id'],))
    clean,refs=freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid'],run_id=e['rid'],text=stored,supports_images=False)
    assert refs[0]['kind']=='text' and refs[0]['name']=='prior-page.md'
    with pytest.raises(AttachmentError,match='ATTACHMENT_NOT_AVAILABLE'):
        freeze_attachments(e['gateway'],user_id=e['uid'],bot_id=e['bid']+999,run_id=e['rid'],text=stored,supports_images=False)


def test_same_alias_route_change_gets_new_session_and_seed_once(engine):
    e=engine
    e['ctrl'].finalize('partial',answer='Original response retained for the next model route.')
    with get_conn() as conn:
        key=conn.execute('SELECT selected_key FROM mybot_model_pref WHERE id=1').fetchone()[0]
        conn.execute('UPDATE model SET backend=? WHERE `key`=?',('synthetic-new-backend',key))
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(e['prepared']['body']['execution_id'],))
    def prepare(text):
        with get_conn() as conn:
            rid=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued',?,'message')",(e['uid'],e['bid'],text)).lastrowid)
        ensure_turn(e['uid'],e['bid'],rid,text=text)
        pin_run(e['uid'],e['bid'],rid,runtime_backend='agim',runtime_version='1.6.54:test',protocol_version=1,billing_owner='model_proxy_attempt_v1')
        ctrl=TurnController.from_lease(e['uid'],e['bid'],rid,claim_turn(e['uid'],e['bid'],rid,runtime_backend='agim'))
        built=ExecutionBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
        body=e['gateway'].control_read_snapshot(e['uid'],e['bid'],rid,built['body']['execution_id'],built['body']['input_ref'])['body']
        return ctrl,built,body
    second,second_build,second_input=prepare('Continue with the new route.')
    assert second_build['body']['session_id']!=e['prepared']['body']['session_id']
    assert second_input['history_seed_ref'] is not None
    second.finalize('partial',answer='Second synthetic response.')
    with get_conn() as conn:
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(second_build['body']['execution_id'],))
        conn.execute('UPDATE invstbot_engine_session SET writer_execution_id=NULL,session_revision=1 WHERE session_id=?',(second_build['body']['session_id'],))
        # Secret rotation is not a routing/protocol change and must not leak
        # into the generation key. No decryption occurs in the builder.
        conn.execute("UPDATE model SET api_key='synthetic-rotated-not-a-real-key' WHERE `key`=?",(key,))
    third,third_build,third_input=prepare('Continue once more.')
    assert third_build['body']['session_id']==second_build['body']['session_id']
    assert third_input['history_seed_ref'] is None
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_gateway_object WHERE request_key LIKE 'history-seed:%'").fetchone()[0]==1
