"""Account locks must preserve scopes, level gates and reserved quota units."""
import json
from concurrent.futures import ThreadPoolExecutor
import pytest
from compat.config import Settings
from compat.store import Store
from compat.errors import APIError


def environment(tmp_path):
    store=Store(Settings(database=str(tmp_path/'policy.db'),requests_per_minute=1000))
    store.initialize()
    token=store.create_session({'issuer':'test','sub':'a'})
    principal=store.session(token)['user']['id']
    key=store.create_key(principal,'test')
    with store.transaction() as conn:
        conn.execute('INSERT INTO principal_policies(principal_id,max_level,daily_units) VALUES(?,?,?)',(principal,2,10))
        conn.execute('INSERT INTO key_policies(key_id,scopes_json) VALUES(?,?)',(key['key']['id'],json.dumps(['api-001'])))
    return store,principal,key


def test_level_scope_and_rotation_cannot_expand_permissions(tmp_path):
    store,principal,key=environment(tmp_path)
    with pytest.raises(APIError) as error:store.admit(key['api_key'],'x',reference_id='api-001',level=3)
    assert error.value.code==40301
    with pytest.raises(APIError):store.admit(key['api_key'],'x',reference_id='api-002',level=1)
    new=store.rotate_key(principal,key['key']['id'],24)
    with pytest.raises(APIError):store.admit(new['api_key'],'x',reference_id='api-002')
    rid=store.admit(new['api_key'],'x',reference_id='api-001',level=2,default_units=5)
    store.finalize(rid,200)
    assert store.usage(principal)['entitlement']['used_units']==5


def test_parallel_units_reservation_and_failure_release(tmp_path):
    store,principal,key=environment(tmp_path)
    def run(_):
        try:return store.admit(key['api_key'],'x',reference_id='api-001',level=2,default_units=5)
        except APIError:return None
    with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(run,range(6)))
    admitted=[x for x in results if x]
    assert len(admitted)==2
    assert store.usage(principal)['entitlement']['reserved_units']==10
    store.finalize(admitted[0],503)
    store.finalize(admitted[0],200) # terminal failure cannot be charged later
    assert store.usage(principal)['entitlement']['reserved_units']==5
    store.admit(key['api_key'],'x',reference_id='api-001',level=1,default_units=5)


def test_emergency_disable_and_cost_change_preserve_existing_reservation(tmp_path):
    store,principal,key=environment(tmp_path)
    rid=store.admit(key['api_key'],'x',reference_id='api-001',default_units=5)
    with store.transaction() as conn:
        conn.execute('INSERT INTO operation_policies(reference_id,units,enabled) VALUES(?,?,?)',('api-001',2,0))
    with pytest.raises(APIError):store.admit(key['api_key'],'x',reference_id='api-001')
    store.finalize(rid,200)
    assert store.usage(principal)['entitlement']['used_units']==5


@pytest.mark.parametrize('raw',[
    '{"api-001":false}', '"prefix-api-001"', 'null', 'true', '{broken',
    '["api-001","api-001"]', '["api-000"]', '["api-319"]', '[1]',
])
def test_malformed_scope_configuration_fails_closed_without_quota(tmp_path,raw):
    store,principal,key=environment(tmp_path)
    with store.transaction() as conn:
        conn.execute('UPDATE key_policies SET scopes_json=? WHERE key_id=?',(raw,key['key']['id']))
    with pytest.raises(APIError) as error:
        store.admit(key['api_key'],'x',reference_id='api-001')
    assert error.value.code==50302
    usage=store.usage(principal)
    assert usage['used']==0 and usage['reserved']==0
    assert usage['entitlement']['used_units']==0 and usage['entitlement']['reserved_units']==0


def test_empty_scope_list_is_an_explicit_deny_all_policy(tmp_path):
    store,principal,key=environment(tmp_path)
    with store.transaction() as conn:
        conn.execute('UPDATE key_policies SET scopes_json=? WHERE key_id=?',('[]',key['key']['id']))
    with pytest.raises(APIError) as error:
        store.admit(key['api_key'],'x',reference_id='api-001')
    assert error.value.code==40301
    assert store.usage(principal)['reserved']==0
