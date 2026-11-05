from unittest.mock import patch

import pytest

from compat.config import Settings
from compat.errors import APIError
from compat.store import Store


def test_expiration_is_checked_after_waiting_for_account_lock(tmp_path, monkeypatch):
    store=Store(Settings(database=str(tmp_path/'platform.db')))
    store.initialize()
    token=store.create_session({'issuer':'https://test.invalid','sub':'1'})
    principal=store.session(token)['user']['id']
    key=store.create_key(principal,'expiring')
    with store.transaction() as conn:
        conn.execute('UPDATE api_keys SET expires_at=? WHERE id=?',(110,key['key']['id']))
    original=store._principal
    with patch('compat.store.time.time',return_value=100) as clock:
        def after_lock(conn,principal_id):
            result=original(conn,principal_id)
            clock.return_value=120
            return result
        monkeypatch.setattr(store,'_principal',after_lock)
        with pytest.raises(APIError) as error:
            store.admit(key['api_key'],'stock')
        assert error.value.code==40101
    assert store.usage(principal)['used']==0
