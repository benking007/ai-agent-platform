"""The shared Tushare quota file must not default to /tmp (PrivateTmp splits it)."""
from clients import tushare_transport
from jobs import tushare_global_limiter


def test_default_state_path_is_outside_tmp():
    assert not tushare_global_limiter.DEFAULT_STATE_PATH.startswith("/tmp")
    assert tushare_global_limiter.DEFAULT_STATE_PATH.endswith("data/tushare-global-rate.json")


def test_transport_gates_calls_even_without_explicit_state_path(monkeypatch, tmp_path):
    monkeypatch.delenv("FIN_DATA_TUSHARE_LIMITER_STATE", raising=False)
    default = tmp_path / "default.json"
    monkeypatch.setattr(tushare_global_limiter, "DEFAULT_STATE_PATH", str(default))

    class Response:
        status_code = 200
        content = b'{"code":0}'

        def json(self):
            return {"code": 0}

    class Client:
        def post(self, url, **kwargs):
            return Response()

    tushare_transport.post(Client(), json={"api_name": "daily", "token": "t"})
    assert default.exists()
