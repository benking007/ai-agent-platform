"""Independent source serving cannot fetch, migrate, accept query credentials or use weak secrets."""
import pytest
from fastapi.testclient import TestClient

from open_service import create_app


def test_source_requires_strong_header_and_never_accepts_writes():
    with pytest.raises(ValueError, match='32'):
        create_app(token='short')
    with TestClient(create_app(token='x' * 40)) as client:
        assert client.get('/health').status_code == 401
        assert client.get('/health?token=' + 'x' * 40).status_code == 401
        assert client.get('/health', cookies={'fin_data_token': 'x' * 40}).status_code == 401
        auth = {'X-Fin-Data-Token': 'x' * 40}
        assert client.get('/health', headers=auth).json()['service'] == 'fin-data-open-data'
        assert client.post('/health', headers=auth).status_code == 405
        assert client.get('/health?' + 'x' * 64001, headers=auth).status_code == 413
