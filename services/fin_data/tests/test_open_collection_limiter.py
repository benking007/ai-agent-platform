"""Cross-process state compatibility and adaptive backoff of offline sources."""
import json
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from clients import tushare_transport


def test_reserved_slot_rechecks_backoff_from_another_worker(tmp_path):
    clock=[1000.0];path=tmp_path/'quota.json';sleeps=[]
    other=GlobalAdaptiveLimiter(100,state_path=path,clock=lambda:clock[0],sleep=lambda _:None)
    def sleep(seconds):
        sleeps.append(seconds);clock[0]+=seconds
        if len(sleeps)==1:
            other.on_rate_limit(endpoint='daily',attempt=0,error=RuntimeError('provider_rate_limit'))
    one=GlobalAdaptiveLimiter(100,state_path=path,clock=lambda:clock[0],sleep=sleep)
    assert one.wait()==0
    assert one.wait()>=60
    assert len(sleeps)==2 and sleeps[-1]>=59.999
    assert other.snapshot()['current_rate_per_min']==50


def test_offline_transport_uses_shared_gate_and_never_persists_tokens(tmp_path,monkeypatch):
    path=tmp_path/'quota.json';monkeypatch.setenv('FIN_DATA_TUSHARE_LIMITER_STATE',str(path))
    monkeypatch.setenv('FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN','100')
    class Response:
        status_code=429;content=b''
    class Client:
        def post(self,url,**kwargs):
            assert url=='https://api.tushare.pro'
            assert kwargs['json']['token']=='isolated-fixture-secret'
            return Response()
    tushare_transport.post(Client(),json={'api_name':'daily','token':'isolated-fixture-secret'})
    state=path.read_text();assert 'isolated-fixture-secret' not in state
    assert json.loads(state)['rate_limit_count']==1
