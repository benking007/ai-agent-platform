import asyncio
import base64
import hashlib
import json
import os
import signal
import struct
import zlib

import pytest

from app import micro_research_validation as validation
from app import micro_research_vision as vision
from app.llm import LLMError


HTML = '<!doctype html><html><head><title>Research fixture</title><style>body{background:white;color:#151719;font:16px serif;padding:20px}button{background:#F31549;color:white;padding:12px}</style></head><body><main><h1>Research fixture</h1><p id="value">Loading</p><button>Refresh</button></main><script>invstbotMicro.quote({symbol:"600036",market:"CN"}).then(r=>document.querySelector("#value").textContent=String(r.quote.price));</script></body></html>'


def _png(width, height):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\xff\xff' * width) * height)) + chunk(b'IEND', b''))


def captures():
    screenshots = []
    for name, width, height in validation.SCREENSHOT_VIEWPORTS:
        png = _png(width, height)
        screenshots.append({'name': name, 'viewport': {'width': width, 'height': height}, 'mime_type': 'image/png',
            'sha256': hashlib.sha256(png).hexdigest(), 'bytes': len(png), 'data_base64': base64.b64encode(png).decode()})
    return {'ok': True, 'scope': 'isolated_mock_screenshot', 'data_mode': 'deterministic_public_fixture',
            'html_hash': hashlib.sha256(HTML.encode()).hexdigest(), 'screenshots': screenshots}


def response(**patch):
    return {'content': json.dumps({'status': 'passed', 'summary': 'Both screenshots have readable hierarchy.',
        'issues': [], 'suggestions': ['Increase spacing before the data label.'],
        'limitations': ['Static screenshots do not verify live data or interactions.'], **patch}), 'finish_reason': 'stop'}


def review(callback, capture=None, **kwargs):
    return asyncio.run(vision.review_screenshots('mybot_pro', capture or captures(), {'goal': 'Compare public quotes'},
                                                 callback, vision_supported=True, **kwargs))


def test_private_multimodal_request_uses_both_real_pngs_and_only_persists_hash_evidence():
    source = captures()
    seen = []
    async def completion(model, messages, **kwargs):
        seen.append((model, messages, kwargs))
        return response()
    report = review(completion, source)
    assert report['status'] == 'passed' and report['ok'] is True
    assert report['scope'] == 'multimodal_screenshot_review'
    assert len(report['evidence']) == 2
    model, messages, options = seen[0]
    assert model == 'mybot_pro' and options == {'tools': [], 'max_tokens': 2048, 'role': 'mybot'}
    images = [part for part in messages[1]['content'] if part['type'] == 'image_url']
    assert [part['image_url']['url'] for part in images] == ['data:image/png;base64,' + row['data_base64'] for row in source['screenshots']]
    serialized = json.dumps(report)
    assert 'data_base64' not in serialized and 'image_url' not in serialized and 'data:image/' not in serialized
    assert all(row['data_base64'] not in serialized for row in source['screenshots'])
    assert all(row['sha256'] in serialized for row in source['screenshots'])


@pytest.mark.parametrize('enabled', [None, False])
def test_unknown_visual_configuration_is_unverified_and_never_calls_model(enabled):
    async def forbidden(*_args, **_kwargs):
        raise AssertionError('unconfigured visual request')
    report = asyncio.run(vision.review_screenshots('mybot_pro', captures(), {}, forbidden, vision_supported=enabled))
    assert report['status'] == 'unverified' and not report['ok']
    assert report['errors'] == ['visual_model_not_configured']


def test_provider_image_rejection_is_unverified_and_does_not_leak_provider_message():
    async def unsupported(*_args, **_kwargs):
        raise LLMError('unsupported image_url PRIVATE_TRACE', status_code=400)
    report = review(unsupported)
    assert report['status'] == 'unverified'
    assert report['errors'] == ['visual_model_unavailable']
    assert 'PRIVATE_TRACE' not in json.dumps(report)


@pytest.mark.parametrize('change', [
    lambda item: item.update(screenshots=[]),
    lambda item: item.update(data_mode='live_user_data'),
    lambda item: item['screenshots'][0].update(viewport={'width': 960, 'height': 20000}),
    lambda item: item['screenshots'][0].update(sha256='f' * 64),
    lambda item: item['screenshots'][0].update(data_base64='A' * (2 * validation.MAX_SCREENSHOT_BYTES)),
    lambda item: item['screenshots'][0].update(data_base64=base64.b64encode(_png(10, 10)).decode()),
])
def test_missing_dom_only_oversized_or_mismatched_captures_cannot_pass(change):
    source = captures()
    change(source)
    async def forbidden(*_args, **_kwargs):
        raise AssertionError('invalid screenshots reached model')
    report = review(forbidden, source)
    assert report['status'] == 'unverified' and report['errors'] == ['visual_capture_unavailable']


@pytest.mark.parametrize('result', [
    {'content': 'not JSON'},
    response(extra='not in closed schema'),
    response(issues=[{'severity': 'major', 'viewport': 'narrow', 'category': 'layout', 'description': 'Clipped main action', 'suggestion': 'Wrap the toolbar'}]),
    response(status='failed'),
    response(summary='data:image/png;base64,PRIVATE'),
    {**response(), 'finish_reason': 'length'},
    {**response(), 'tool_calls': [{'id': 'not_allowed'}]},
    {'content': '{"status":"failed","status":"passed","summary":"Looks fine","issues":[],"suggestions":[],"limitations":[]}'},
])
def test_malformed_truncated_or_inconsistent_model_verdict_is_unverified(result):
    async def completion(*_args, **_kwargs):
        return result
    report = review(completion)
    assert report['status'] == 'unverified' and not report['ok']
    assert report['errors'] == ['visual_response_invalid']


def test_actionable_failed_and_explicitly_unverified_visual_results_remain_distinct():
    async def failed(*_args, **_kwargs):
        return response(status='failed', issues=[{'severity': 'major', 'viewport': 'narrow', 'category': 'layout',
            'description': 'The primary button is clipped.', 'suggestion': 'Wrap the action row at 360px.'}])
    report = review(failed)
    assert report['status'] == 'failed' and not report['ok']
    assert report['issues'][0]['viewport'] == 'narrow'
    async def uncertain(*_args, **_kwargs):
        return response(status='unverified', summary='Text is too small to assess reliably.')
    assert review(uncertain)['status'] == 'unverified'


def test_budget_and_stop_control_exceptions_propagate_without_becoming_advisory_passes():
    async def budget(*_args, **_kwargs):
        raise RuntimeError('token_budget_exceeded')
    with pytest.raises(RuntimeError, match='token_budget_exceeded'):
        review(budget)
    async def stop(*_args, **_kwargs):
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        review(stop)


def test_capture_uses_bounded_worker_output_and_rejects_invalid_input(monkeypatch):
    calls = []
    async def worker(payload, timeout, **kwargs):
        calls.append((payload, timeout, kwargs))
        return captures()
    monkeypatch.setattr(validation, '_run_browser_payload', worker)
    result = asyncio.run(validation.capture_screenshots(HTML, ['quote']))
    assert result['ok'] and calls[0][0]['mode'] == 'screenshots'
    assert calls[0][2]['max_output_bytes'] == validation.MAX_CAPTURE_OUTPUT_BYTES
    with pytest.raises(validation.MicroPolicyError):
        asyncio.run(validation.capture_screenshots(HTML, ['private_holdings']))
    with pytest.raises(validation.MicroPolicyError):
        asyncio.run(validation.capture_screenshots('x' * (validation.MAX_FILE_BYTES + 1)))


def test_capture_cancel_kills_the_disposable_worker_group_and_scrubs_credentials(monkeypatch):
    events = []
    class Process:
        pid = 987654321
        returncode = None
        async def communicate(self, _payload):
            started.set()
            await asyncio.Event().wait()
        async def wait(self):
            self.returncode = -9
            events.append('wait')
    async def create(*_args, **kwargs):
        assert kwargs['start_new_session'] is True
        assert 'MICRO_VISION_FAKE_SECRET' not in kwargs['env']
        return Process()
    monkeypatch.setenv('MICRO_VISION_FAKE_SECRET', 'never inherit')
    monkeypatch.setattr(validation.asyncio, 'create_subprocess_exec', create)
    monkeypatch.setattr(validation.os, 'killpg', lambda pid, sig: events.append((pid, sig)))
    async def run():
        nonlocal started
        started = asyncio.Event()
        task = asyncio.create_task(validation.capture_screenshots(HTML, ['quote']))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    started = None
    asyncio.run(run())
    assert events == [(987654321, signal.SIGKILL), 'wait']


def test_real_isolated_chromium_captures_both_bounded_pngs_for_multimodal_review():
    if os.getenv('MICRO_BROWSER_INTEGRATION') != '1':
        pytest.skip('opt-in real sandboxed Chromium integration')
    result = asyncio.run(validation.capture_screenshots(HTML, ['quote']))
    assert result['ok'], result.get('errors')
    images, evidence, html_hash = vision._validated_captures(result)
    assert len(images) == len(evidence) == 2 and html_hash == hashlib.sha256(HTML.encode()).hexdigest()
    assert all(row['bytes'] < validation.MAX_SCREENSHOT_BYTES for row in evidence)
    async def inspect(_model, messages, **_kwargs):
        assert len([part for part in messages[1]['content'] if part['type'] == 'image_url']) == 2
        return response()
    assert review(inspect, result)['status'] == 'passed'
