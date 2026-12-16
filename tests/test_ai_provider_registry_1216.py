# -*- coding: utf-8 -*-
"""多服务商 AI 配置校准回归（2026-12 文档核对）。

覆盖 Minimax / DeepSeek / Qwen / Kimi / GLM / Step / Gemini / GPT / Agnes：
- 对话/视觉预设覆盖 9 家最新根地址与模型名，全部 OpenAI 兼容且通过校验；
- 生图预设覆盖可用厂商，不包含已下线的 StepFun 与无公开生图接口的 Kimi；
- Gemini 生图自动附加 response_format=b64_json 且每次 1 张；
- GPT Image 不发送 response_format、正确解析 b64_json；
- StepFun 生图域名被明确拒绝并提示下线；
- MiniMax base_resp 错误码解析为可读错误。
"""
import base64
import json
import types

import pytest

from app import create_app
from app.blueprints.ai import (
    IMAGE_MODEL_PRESETS, VISION_MODEL_PRESETS, _call_chat, _image_api_generate,
    _resolve_image_config, _valid_api_url, _valid_model_name)

CSRF = 'provider-csrf'
PNG_BYTES = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


@pytest.fixture(scope='module')
def app():
    return create_app()


class _FakeResp:
    def __init__(self, payload):
        self.status_code = 200
        self.headers = {'Content-Type': 'application/json'}
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')

    def iter_content(self, chunk_size=16384):
        yield self._body

    def close(self):
        pass


def test_chat_presets_cover_all_vendors_with_latest_endpoints():
    presets = list(VISION_MODEL_PRESETS)
    models = {p['model'] for p in presets}
    urls = {p['api_url'] for p in presets}
    for expected_model in (
            'deepseek-flash', 'qwen3.6-plus', 'glm-5.3-flash', 'glm-4v-flash',
            'MiniMax-M3.1-Flash', 'kimi-k3.1-pro', 'step-3.7-flash',
            'gemini-3-flash-preview', 'gpt-5.2', 'agnes-3.0-pro'):
        assert expected_model in models, f'缺少模型预设 {expected_model}'
    for url in (
            'https://api.deepseek.com',
            'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'https://api.moonshot.cn/v1',
            'https://open.bigmodel.cn/api/paas/v4',
            'https://api.minimax.cn/v1',
            'https://api.stepfun.com/v1',
            'https://generativelanguage.googleapis.com/v1beta/openai',
            'https://api.openai.com/v1',
            'https://apihub.agnes-ai.com/v1'):
        assert url in urls, f'缺少根地址 {url}'
    for p in presets:
        assert p['provider'] == 'openai'
        assert _valid_api_url(p['api_url'])
        assert _valid_model_name(p['model'])
        assert p['hint'] and p['label'] and p['key']
    assert len({p['key'] for p in presets}) == len(presets)


def test_image_presets_cover_vendors_and_exclude_retired():
    presets = list(IMAGE_MODEL_PRESETS)
    models = {p['model'] for p in presets}
    for expected in ('gpt-image-2.5-flare', 'qwen-image-3.0-pro', 'glm-image',
                     'MiniMax-H3-Image', 'gemini-3.1-flash-image',
                     'agnes-image-2.5-flash'):
        assert expected in models, f'缺少生图预设 {expected}'
    joined = ' '.join(p['api_url'] for p in presets)
    assert 'stepfun' not in joined.lower(), 'StepFun 文生图已下线，不应提供预设'
    assert 'moonshot' not in joined.lower(), 'Kimi 无公开文生图接口，不应提供预设'
    for p in presets:
        assert _valid_api_url(p['api_url'])
        assert _valid_model_name(p['model'])
        assert p['hint'] and p['size']
    # Agnes 预设使用档位尺寸（保存校验需接受 1K）
    agnes = next(p for p in presets if p['key'] == 'agnes_image')
    assert agnes['size'] == '1K'


def test_admin_config_page_renders_all_presets(app):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(is_admin=True, admin_name='管理员', csrf_token=CSRF)
    html = client.get('/admin/ai_config').get_data(as_text=True)
    assert 'imagePresetSelect' in html and 'applyImagePreset' in html
    for p in list(VISION_MODEL_PRESETS) + list(IMAGE_MODEL_PRESETS):
        assert p['model'] in html, f'页面未渲染预设模型 {p["model"]}'
        assert p['api_url'] in html, f'页面未渲染预设地址 {p["api_url"]}'
    assert '阶跃星辰（StepFun）文生图接口已于 2026-10-10 下线' in html
    assert 'Agnes' in html and 'Gemini' in html and 'Kimi' in html


def test_gemini_image_payload_forces_b64_and_single_image(monkeypatch):
    from app.blueprints import ai as ai_module
    captured = {}

    def fake_request(method, url, **kwargs):
        captured['url'] = url
        captured['json'] = kwargs.get('json')
        return _FakeResp({'data': [{'b64_json': base64.b64encode(PNG_BYTES).decode()}]})

    monkeypatch.setattr(ai_module, '_safe_ai_request', fake_request)
    cfg = {
        'api_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'api_key': 'gem-key', 'model': 'gemini-3.1-flash-image',
        'size': '1024x1024', 'quality': '', 'timeout': 30, 'max_images': 3,
    }
    ok, result = _image_api_generate('一只猫', cfg)
    assert ok is True
    raw, mime = result[0]
    assert raw == PNG_BYTES and mime == 'image/png'
    payload = captured['json']
    assert captured['url'].endswith('/images/generations')
    assert payload['response_format'] == 'b64_json'
    assert payload['n'] == 1, 'Gemini 兼容层每次仅支持 1 张图片'


def test_gpt_image_payload_has_no_response_format(monkeypatch):
    from app.blueprints import ai as ai_module
    captured = {}

    def fake_request(method, url, **kwargs):
        captured['json'] = kwargs.get('json')
        return _FakeResp({'data': [
            {'b64_json': base64.b64encode(PNG_BYTES).decode()},
            {'b64_json': base64.b64encode(PNG_BYTES).decode()},
        ]})

    monkeypatch.setattr(ai_module, '_safe_ai_request', fake_request)
    cfg = {
        'api_url': 'https://api.openai.com/v1', 'api_key': 'sk-test',
        'model': 'gpt-image-2.5-flare', 'size': '1024x1024',
        'quality': 'high', 'timeout': 60, 'max_images': 2,
    }
    ok, result = _image_api_generate('一只猫', cfg)
    assert ok is True and len(result) == 2
    payload = captured['json']
    assert 'response_format' not in payload, 'GPT Image 不接受 response_format'
    assert payload['quality'] == 'high' and payload['n'] == 2


def test_stepfun_image_endpoint_rejected_as_retired(app, monkeypatch):
    from app.blueprints import ai as ai_module
    fake_cfg = types.SimpleNamespace(
        enabled=True, provider='openai_images',
        api_url='https://api.stepfun.com/v1', model='step-2x-large',
        size='1024x1024', quality='', timeout_seconds=60, max_images=1,
        api_key='step-key')
    monkeypatch.setattr(ai_module, '_image_config', lambda: fake_cfg)
    monkeypatch.setattr(ai_module, '_image_role_allowed', lambda cfg: True)
    with app.test_request_context('/'):
        from flask import session as flask_session
        flask_session['is_admin'] = True
        ok, msg, status = _resolve_image_config()
    assert ok is False and status == 400
    assert '2026-10-10' in msg and '下线' in msg


def test_minimax_base_resp_error_parsed(app, monkeypatch):
    from app.blueprints import ai as ai_module
    payload = {'base_resp': {'status_code': 1004, 'status_msg': 'not authorized'}}

    def fake_request(method, url, **kwargs):
        return _FakeResp(payload)

    monkeypatch.setattr(ai_module, '_safe_ai_request', fake_request)
    with app.app_context():
        ok, msg, status, _stop, _meta = _call_chat(
            'openai', 'mm-key', 'https://api.minimax.cn/v1',
            'MiniMax-M3.1-Flash', [{'role': 'user', 'content': 'hi'}],
            100, 0.7)
    assert ok is False
    assert 'not authorized' in msg
