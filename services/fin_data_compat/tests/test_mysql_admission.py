"""Opt-in concurrency checks against an isolated MySQL/MariaDB test database."""
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import uuid

import pytest

from compat.config import Settings
from compat.errors import APIError
from compat.store import Store


@pytest.fixture
def mysql_store():
    host = os.getenv('COMPAT_TEST_MYSQL_HOST')
    if not host:
        pytest.skip('Set COMPAT_TEST_MYSQL_HOST for isolated database checks')
    name = os.getenv('COMPAT_TEST_MYSQL_DATABASE', 'fin_data_open_test')
    if not name.endswith('_test'):
        pytest.fail('MySQL admission tests require a database ending in _test')
    store = Store(Settings(database_engine='mysql',database=name,mysql_host=host,
                           mysql_port=int(os.getenv('COMPAT_TEST_MYSQL_PORT','3306')),
                           mysql_user=os.getenv('COMPAT_TEST_MYSQL_USER','root'),
                           mysql_password=os.getenv('COMPAT_TEST_MYSQL_PASSWORD',''),
                           auto_migrate=False,daily_limit=1,requests_per_minute=100))
    store.initialize()
    session=store.create_session({'issuer':'https://test.invalid','sub':uuid.uuid4().hex,'username':'QA'})
    principal=store.session(session)['user']['id']
    return store,principal


def test_mysql_workers_cannot_overspend_a_shared_account_budget(mysql_store):
    store,principal=mysql_store
    keys=[store.create_key(principal,'first')['api_key'],store.create_key(principal,'second')['api_key']]
    barrier=threading.Barrier(8)
    def admit(index):
        barrier.wait(timeout=5)
        try:
            return 'ok',store.admit(keys[index%2],'test_operation')
        except APIError as error:
            return 'error',error.code
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(admit,range(8)))
    accepted=[value for status,value in results if status=='ok']
    assert len(accepted)==1,results
    assert [value for status,value in results if status=='error']==[42902]*7
    store.finalize(accepted[0],200)
    assert store.usage(principal)['used']==1
    assert store.usage(principal)['reserved']==0


def test_mysql_revocation_rotation_and_failed_reservations(mysql_store):
    store,principal=mysql_store
    old=store.create_key(principal,'old')
    request=store.admit(old['api_key'],'test_operation')
    store.finalize(request,503)
    assert store.usage(principal)['used']==0
    rotated=store.rotate_key(principal,old['key']['id'],0)
    with pytest.raises(APIError) as error:
        store.admit(old['api_key'],'test_operation')
    assert error.value.code==40101
    request=store.admit(rotated['api_key'],'test_operation')
    store.finalize(request,200)
    fresh=store.create_key(principal,'same quota')
    with pytest.raises(APIError) as error:
        store.admit(fresh['api_key'],'test_operation')
    assert error.value.code==42902
    store.revoke_key(principal,fresh['key']['id'])
    with pytest.raises(APIError) as error:
        store.admit(fresh['api_key'],'test_operation')
    assert error.value.code==40101


def test_mysql_weighted_units_and_rotated_scopes_are_shared(mysql_store):
    import json
    store,principal=mysql_store
    old=store.create_key(principal,'scoped')
    with store.transaction() as conn:
        conn.execute('UPDATE principals SET daily_limit=100 WHERE id=?',(principal,))
        conn.execute('INSERT INTO principal_policies(principal_id,max_level,daily_units) VALUES(?,?,?)',(principal,2,10))
        conn.execute('INSERT INTO key_policies(key_id,scopes_json) VALUES(?,?)',(old['key']['id'],json.dumps(['api-001'])))
    rotated=store.rotate_key(principal,old['key']['id'],24)
    with pytest.raises(APIError) as error:store.admit(rotated['api_key'],'x',reference_id='api-002')
    assert error.value.code==40301
    with pytest.raises(APIError):store.admit(old['api_key'],'x',reference_id='api-001',level=3)
    keys=[old['api_key'],rotated['api_key']];barrier=threading.Barrier(8)
    def admit(index):
        barrier.wait(timeout=10)
        try:return store.admit(keys[index%2],'x',reference_id='api-001',level=2,default_units=5)
        except APIError as exc:
            assert exc.code==42902
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:accepted=[r for r in pool.map(admit,range(8)) if r]
    assert len(accepted)==2
    assert store.usage(principal)['entitlement']['reserved_units']==10
    store.finalize(accepted[0],503)
    store.finalize(accepted[0],200)
    assert store.usage(principal)['entitlement']['reserved_units']==5
    store.admit(rotated['api_key'],'x',reference_id='api-001',level=1,default_units=5)


def test_mysql_placeholders_skip_literals_and_escape_percent(mysql_store):
    store,principal=mysql_store
    with store.transaction() as conn:
        conn.execute("UPDATE principals SET display_name='why? 100%' WHERE id=?",(principal,))
        row=conn.execute("SELECT display_name FROM principals WHERE display_name LIKE '%? 100%%' AND id=?",(principal,)).fetchone()
    assert row['display_name']=='why? 100%'
