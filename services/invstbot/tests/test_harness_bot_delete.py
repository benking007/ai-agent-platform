"""Deletion preserves late-accounting authority and releases only proven holds."""
import sqlite3
from unittest.mock import Mock,AsyncMock

from fastapi import HTTPException
import pytest

from app import config
from app.db import get_conn
from app.mybot_delete import delete_owned_bot
from app.mybot_turn_store import control_turn
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.harness.store import engine_schema
from invstbot_api.harness.children import child_schema
from invstbot_api.harness.child_runtime_store import child_runtime_schema
from test_agim_model_ledger import db,reserve,settle,account
from test_harness_engine import engine,event


@pytest.fixture
def deletion(db,tmp_path,monkeypatch):
    monkeypatch.setattr(config,'ARTIFACTS_ROOT',tmp_path/'artifacts')
    monkeypatch.setattr(config,'UPLOAD_DIR',str(tmp_path/'uploads'))
    with get_conn() as conn:conn.executescript(gateway_schema()+engine_schema()+child_schema()+child_runtime_schema())
    return db


def cancel():
    control_turn(1,10,100,'cancel',expected_plan_version=1,client_request_id='delete-test-cancel')
    # Other tests cover remote proof collection. This account fixture represents
    # the already-collected close; the active-binding regression below does not.
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=100")


def test_terminal_unsent_and_final_holds_release_in_delete_transaction_without_touching_other_bot(deletion):
    reserve(deletion[0]);reserve(deletion[1],attempt='other-bot')
    cancel();before=account()
    delete_owned_bot(1,10)
    assert account()==(before[0],before[1]-200)
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM mybot WHERE id=10').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM mybot_run WHERE id=100').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM mybot_turn_state WHERE run_id=100').fetchone()[0]==0
        assert tuple(conn.execute("SELECT status,held_points FROM invstbot_model_attempt WHERE http_attempt_id='http-1'").fetchone())==('released',0)
        assert tuple(conn.execute('SELECT status,held_points FROM invstbot_model_root_hold WHERE run_id=100').fetchone())==('released',0)
        assert tuple(conn.execute("SELECT status,held_points FROM invstbot_model_attempt WHERE http_attempt_id='other-bot'").fetchone())==('reserved',100)
        assert conn.execute('SELECT COUNT(*) FROM invstbot_harness_run WHERE run_id=100').fetchone()[0]==1


@pytest.mark.parametrize('status',['sending','unknown'])
def test_possibly_sent_model_blocks_delete_and_preserves_trusted_late_settlement(deletion,status):
    ledger=ModelAttemptLedger();reserve(deletion[0]);ledger.begin_send(deletion[0],'http-1')
    if status=='unknown':ledger.mark_unknown('http-1')
    cancel();before=account()
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and '结算' in error.value.detail
    assert account()==before
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM mybot_run WHERE id=100').fetchone()[0]==1
        assert conn.execute('SELECT held_points FROM invstbot_model_root_hold WHERE run_id=100').fetchone()[0]==100
    settle()
    charged=account()
    delete_owned_bot(1,10)
    assert account()==charged
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM invstbot_model_attempt WHERE http_attempt_id='http-1'").fetchone()[0]=='settled'
        assert conn.execute('SELECT COUNT(*) FROM invstbot_model_settlement').fetchone()[0]==1


def test_late_delete_failure_rolls_back_hold_release_and_unsent_cancellation(deletion):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:
        conn.execute("CREATE TRIGGER reject_native_delete BEFORE DELETE ON mybot BEGIN SELECT RAISE(ABORT,'injected delete crash');END")
    with pytest.raises(sqlite3.IntegrityError):delete_owned_bot(1,10)
    assert account()==before
    with get_conn() as conn:
        assert tuple(conn.execute('SELECT status,held_points FROM invstbot_model_attempt').fetchone())==('reserved',100)
        assert tuple(conn.execute('SELECT status,held_points FROM invstbot_model_root_hold').fetchone())==('held',100)
        assert conn.execute('SELECT COUNT(*) FROM mybot_turn_state WHERE run_id=100').fetchone()[0]==1


@pytest.mark.parametrize('status',['accepted','running','recovering','uncertain','approval_required'])
def test_unresolved_tool_side_effect_blocks_delete_without_losing_accounting_subject(deletion,status):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:
        conn.executescript(gateway_schema())
        conn.execute('INSERT INTO invstbot_gateway_call VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('tool:100:effect','tool','effect',1,10,100,'exec-100',1,'a'*64,'{}',status,None,'{}','gateway',0,'now','now'))
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and '结算' in error.value.detail
    assert account()==before
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM mybot WHERE id=10').fetchone()[0]==1
        assert conn.execute('SELECT status FROM invstbot_gateway_call').fetchone()[0]==status


def test_inconsistent_nonterminal_turn_does_not_release_holds_or_delete_root(deletion):
    reserve(deletion[0]);before=account()
    with get_conn() as conn:conn.execute("UPDATE mybot_run SET status='cancelled' WHERE id=100")
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and account()==before
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM mybot WHERE id=10').fetchone()[0]==1


def test_terminal_attempt_with_unreconciled_hold_is_not_orphaned_by_delete(deletion):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:conn.execute("UPDATE invstbot_model_attempt SET status='settled' WHERE http_attempt_id='http-1'")
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and account()==before


def test_cancelled_native_writer_must_close_before_accounting_subject_is_deleted(deletion):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='quiescing' WHERE run_id=100")
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and account()==before
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=100")
    delete_owned_bot(1,10)
    assert account()==(1000,0)


def test_first_model_cancel_without_account_or_attempts_does_not_create_account(deletion):
    cancel()
    with get_conn() as conn:conn.execute('DELETE FROM user_point_account WHERE user_id=1')
    delete_owned_bot(1,10)
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM user_point_account WHERE user_id=1').fetchone()[0]==0


@pytest.mark.parametrize('table',['invstbot_engine_delivery','invstbot_child_delivery'])
def test_pending_native_ack_is_not_orphaned_by_hard_delete(deletion,table):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:
        conn.execute('INSERT INTO '+table+"(message_id,user_id,bot_id,run_id,execution_id,kind,payload_json,payload_sha256,status,next_attempt_at,created_at,updated_at) VALUES('ack-1',1,10,100,'exec-100','ack','{}',?,'pending','now','now','now')",('a'*64,))
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and account()==before
    with get_conn() as conn:conn.execute('UPDATE '+table+" SET status='acked'")
    delete_owned_bot(1,10)


def test_private_child_writer_must_close_before_hard_delete(deletion):
    reserve(deletion[0]);cancel();before=account()
    with get_conn() as conn:
        conn.execute("INSERT INTO invstbot_child_runtime(execution_id,user_id,bot_id,run_id,descriptor_json,descriptor_sha256,answer_text,native_status,created_at,updated_at) VALUES('child-1',1,10,100,'{}',?,'','running','now','now')",('a'*64,))
    with pytest.raises(HTTPException) as error:delete_owned_bot(1,10)
    assert error.value.status_code==409 and account()==before
    with get_conn() as conn:conn.execute("UPDATE invstbot_child_runtime SET native_status='closed'")
    delete_owned_bot(1,10)


@pytest.mark.asyncio
async def test_collected_native_close_and_durable_ack_both_precede_real_delete(engine,tmp_path,monkeypatch):
    from invstbot_api.harness.worker import HarnessWorker
    e=engine;eid=e['prepared']['body']['execution_id']
    monkeypatch.setattr(config,'ARTIFACTS_ROOT',tmp_path/'artifacts')
    with get_conn() as conn:
        conn.executescript(child_schema()+child_runtime_schema())
        conn.execute("UPDATE invstbot_engine_delivery SET status='acked'")
    control_turn(e['uid'],e['bid'],e['rid'],'cancel',expected_plan_version=1,client_request_id='native-close-delete')
    with pytest.raises(HTTPException):delete_owned_bot(e['uid'],e['bid'])
    proof=event(e,1,'execution.closed',{'outcome':'interrupted','engine_outcome':'aborted','stop_reason':'cancelled',
        'checkpoint_id':None,'error_code':None,'candidate':None})
    e['store'].apply_event(proof)
    with get_conn() as conn:
        assert conn.execute('SELECT status FROM invstbot_harness_binding WHERE execution_id=?',(eid,)).fetchone()[0]=='closed'
    with pytest.raises(HTTPException):delete_owned_bot(e['uid'],e['bid'])
    native=Mock(capabilities=AsyncMock(return_value={'features':['replay','ack','snapshot','proxy-model','fenced-tools','session-cas']}),
        ack=AsyncMock(return_value={'execution_id':eid,'acked_seq':1}),aclose=AsyncMock())
    worker=HarnessWorker(e['settings'],e['issuer'],store=e['store'],gateway=e['gateway'],client_factory=lambda *_:native)
    try:
        await worker.deliver_once()
        native.ack.assert_awaited_once_with(eid,1)
        delete_owned_bot(e['uid'],e['bid'])
        with get_conn() as conn:
            assert conn.execute('SELECT COUNT(*) FROM mybot WHERE id=?',(e['bid'],)).fetchone()[0]==0
            assert conn.execute('SELECT COUNT(*) FROM invstbot_engine_event WHERE execution_id=?',(eid,)).fetchone()[0]==1
    finally:await worker.aclose()
