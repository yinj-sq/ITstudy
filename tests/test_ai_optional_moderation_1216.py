# -*- coding: utf-8 -*-
"""AI 可选策略回归（2026-12-16）：本地内容审核 / 未成年人保护模式 / 学生每日提问上限。

四者（含敏感词列表）默认全部关闭，兼容已在上游 AI 服务完成审核/未成年人
保护的部署；仅在管理员显式开启时生效。
"""
import json
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import AIChatMessage, Class, Student, SystemConfig

CSRF = 'ai-opt-csrf'
KEYS = ('ai_moderation_enabled', 'ai_moderation_words',
        'ai_minor_mode_enabled', 'ai_student_daily_limit')


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _save_old(app):
    with app.app_context():
        return {k: SystemConfig.get(k) for k in KEYS}


def _set_cfg(app, **values):
    with app.app_context():
        for k, v in values.items():
            SystemConfig.set(k, v)
        db.session.commit()
        SystemConfig._invalidate_cache()


def _restore_cfg(app, old):
    with app.app_context():
        for k, v in old.items():
            SystemConfig.set(k, v if v is not None else '')
        db.session.commit()
        SystemConfig._invalidate_cache()


def _setup_student(app, sfx, grade='高一'):
    with app.app_context():
        cls = Class(name=f'__opt_cls_{sfx}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='策略学生', student_number=f'__opt_s_{sfx}',
                      student_class=cls.name, class_id=cls.id, grade=grade,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        db.session.commit()
        return cls.id, stu.id


def _cleanup_student(app, cls_id, stu_id):
    with app.app_context():
        AIChatMessage.query.filter_by(student_id=stu_id).delete(
            synchronize_session=False)
        Student.query.filter_by(id=stu_id).delete(synchronize_session=False)
        Class.query.filter_by(id=cls_id).delete(synchronize_session=False)
        db.session.commit()


def _student_client(app, stu_id):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(student_id=stu_id, student_name='策略学生',
                 student_class_id=None, csrf_token=CSRF)
    return c


def _admin_client(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(is_admin=True, admin_name='管理员', csrf_token=CSRF)
    return c


def _fake_chat(monkeypatch, reply='正常回复内容'):
    from app.blueprints import ai as ai_module
    seen = {'calls': 0}

    def fake_resolve():
        return True, {
            'api_key': 'server-key', 'api_url': 'https://ai.example/v1',
            'model': 'server-model', 'provider': 'openai',
            'max_tokens': 2048, 'temperature': 0.7,
            'needs_dns_pinning': False, 'config_mode': 'admin',
            'vision_enabled': False,
        }, 200

    def fake_call(provider, api_key, api_url, model, messages, max_tokens,
                  temperature, stream=False, needs_dns_pinning=False,
                  timeout=120, deepseek_options=None):
        seen['calls'] += 1
        seen['messages'] = messages
        return True, reply, 200, 'stop', None

    monkeypatch.setattr(ai_module, '_resolve_effective_config', fake_resolve)
    monkeypatch.setattr(ai_module, '_call_chat', fake_call)
    return seen


def _post(client, path, payload):
    return client.post(path, json=payload, headers={'X-CSRFToken': CSRF})


def test_admin_settings_default_off_and_save(app):
    old = _save_old(app)
    try:
        _set_cfg(app, ai_moderation_enabled='0', ai_moderation_words='',
                 ai_minor_mode_enabled='0', ai_student_daily_limit='0')
        admin = _admin_client(app)
        page = admin.get('/admin/ai_config').get_data(as_text=True)
        assert '内容审核与未成年人模式' in page
        assert '默认全部关闭' in page

        resp = _post(admin, '/admin/ai_config/save', {
            'moderation_enabled': True,
            'moderation_words': '违禁词A\n违禁词B,违禁词C',
            'minor_mode_enabled': True,
            'student_daily_limit': 3,
        })
        assert resp.status_code == 200 and resp.get_json()['success'] is True
        with app.app_context():
            SystemConfig._invalidate_cache()
            assert SystemConfig.get_bool('ai_moderation_enabled') is True
            assert '违禁词A' in SystemConfig.get('ai_moderation_words')
            assert SystemConfig.get_bool('ai_minor_mode_enabled') is True
            assert SystemConfig.get('ai_student_daily_limit') == '3'
        # 非法上限拒绝
        bad = _post(admin, '/admin/ai_config/save', {'student_daily_limit': -1})
        assert bad.status_code == 400
        bad2 = _post(admin, '/admin/ai_config/save',
                     {'student_daily_limit': 10001})
        assert bad2.status_code == 400
    finally:
        _restore_cfg(app, old)


def test_moderation_disabled_by_default_allows_words(app, monkeypatch):
    old = _save_old(app)
    sfx = uuid.uuid4().hex[:8]
    cls_id, stu_id = _setup_student(app, sfx)
    try:
        # 关键词已配置但审核开关关闭：保持上游能力，不做本地拦截
        _set_cfg(app, ai_moderation_enabled='0',
                 ai_moderation_words='badword', ai_minor_mode_enabled='0',
                 ai_student_daily_limit='0')
        seen = _fake_chat(monkeypatch, reply='回答里也有 badword 但未开启审核')
        client = _student_client(app, stu_id)
        resp = _post(client, '/api/ai/chat', {
            'message': '提问 badword 内容', 'use_page_context': False})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
        assert 'badword' in resp.get_json()['reply']
        assert seen['calls'] == 1
    finally:
        _restore_cfg(app, old)
        _cleanup_student(app, cls_id, stu_id)


def test_moderation_enabled_blocks_input_and_masks_output(app, monkeypatch):
    old = _save_old(app)
    sfx = uuid.uuid4().hex[:8]
    cls_id, stu_id = _setup_student(app, sfx)
    try:
        _set_cfg(app, ai_moderation_enabled='1', ai_moderation_words='badword\n禁词',
                 ai_minor_mode_enabled='0', ai_student_daily_limit='0')
        seen = _fake_chat(monkeypatch, reply='这里有 badword 和 禁词 内容')
        client = _student_client(app, stu_id)

        # 输出命中：替换为拦截提示（不落库原词）
        resp = _post(client, '/api/ai/chat', {
            'message': '普通问题', 'use_page_context': False})
        assert resp.status_code == 200
        reply = resp.get_json()['reply']
        assert '拦截' in reply and 'badword' not in reply
        with app.app_context():
            msgs = AIChatMessage.query.filter_by(
                student_id=stu_id, role='assistant').all()
            assert len(msgs) == 1 and 'badword' not in (msgs[0].content or '')

        # 输入命中：直接 400，不调用上游也不落库
        resp2 = _post(client, '/api/ai/chat', {
            'message': '带 badword 的提问', 'use_page_context': False})
        assert resp2.status_code == 400
        assert resp2.get_json()['code'] == 'content_moderated'
        assert seen['calls'] == 1
        with app.app_context():
            assert AIChatMessage.query.filter_by(
                student_id=stu_id, role='user',
                content='带 badword 的提问').count() == 0
    finally:
        _restore_cfg(app, old)
        _cleanup_student(app, cls_id, stu_id)


def test_minor_mode_prompt_injected_only_when_enabled(app, monkeypatch):
    old = _save_old(app)
    sfx = uuid.uuid4().hex[:8]
    cls_id, stu_id = _setup_student(app, sfx)
    try:
        _set_cfg(app, ai_moderation_enabled='0', ai_moderation_words='',
                 ai_minor_mode_enabled='1', ai_student_daily_limit='0')
        seen = _fake_chat(monkeypatch)
        client = _student_client(app, stu_id)
        resp = _post(client, '/api/ai/chat', {
            'message': '你好', 'use_page_context': False})
        assert resp.status_code == 200
        system = seen['messages'][0]['content']
        assert '[未成年人保护模式]' in system
        assert '不适宜内容' in system and '个人隐私' in system

        _set_cfg(app, ai_minor_mode_enabled='0')
        seen2 = _fake_chat(monkeypatch)
        resp2 = _post(client, '/api/ai/chat', {
            'message': '你好2', 'use_page_context': False})
        assert resp2.status_code == 200
        assert '[未成年人保护模式]' not in seen2['messages'][0]['content']
    finally:
        _restore_cfg(app, old)
        _cleanup_student(app, cls_id, stu_id)


def test_student_daily_limit_optional(app, monkeypatch):
    old = _save_old(app)
    sfx = uuid.uuid4().hex[:8]
    cls_id, stu_id = _setup_student(app, sfx)
    try:
        _set_cfg(app, ai_moderation_enabled='0', ai_moderation_words='',
                 ai_minor_mode_enabled='0', ai_student_daily_limit='1')
        seen = _fake_chat(monkeypatch)
        client = _student_client(app, stu_id)
        first = _post(client, '/api/ai/chat', {
            'message': '第一次提问', 'use_page_context': False})
        assert first.status_code == 200
        second = _post(client, '/api/ai/chat', {
            'message': '第二次提问', 'use_page_context': False})
        assert second.status_code == 429
        assert second.get_json()['code'] == 'ai_daily_limit'
        assert seen['calls'] == 1
        # 管理员不受学生每日上限约束
        admin = _admin_client(app)
        admin_resp = _post(admin, '/api/ai/chat', {
            'message': '管理员提问', 'use_page_context': False})
        assert admin_resp.status_code == 200
    finally:
        _restore_cfg(app, old)
        _cleanup_student(app, cls_id, stu_id)


def test_stream_output_moderation_holds_back_blocked_word(app, monkeypatch):
    from app.blueprints import ai as ai_module
    old = _save_old(app)
    sfx = uuid.uuid4().hex[:8]
    cls_id, stu_id = _setup_student(app, sfx)
    try:
        _set_cfg(app, ai_moderation_enabled='1', ai_moderation_words='badword',
                 ai_minor_mode_enabled='0', ai_student_daily_limit='0')

        class FakeStream:
            encoding = 'utf-8'

            def iter_lines(self, decode_unicode=False):
                yield 'data: {"choices":[{"delta":{"content":"这是一段很长的安全前缀内容"}}]}'
                yield 'data: {"choices":[{"delta":{"content":"bad"}}]}'
                yield 'data: {"choices":[{"delta":{"content":"word后续"}}]}'
                yield 'data: [DONE]'

            def close(self):
                pass

        def fake_resolve():
            return True, {
                'api_key': 'k', 'api_url': 'https://ai.example/v1',
                'model': 'm', 'provider': 'openai', 'max_tokens': 100,
                'temperature': 0.5, 'needs_dns_pinning': False,
                'config_mode': 'admin', 'vision_enabled': False,
            }, 200

        def fake_call(*args, **kwargs):
            return True, FakeStream(), 200, None, None

        monkeypatch.setattr(ai_module, '_resolve_effective_config', fake_resolve)
        monkeypatch.setattr(ai_module, '_call_chat', fake_call)
        client = _student_client(app, stu_id)
        resp = client.post('/api/ai/chat/stream', json={
            'message': '正常问题', 'use_page_context': False,
        }, headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        events = [json.loads(line[6:]) for line in body.splitlines()
                  if line.startswith('data: ')]
        assert any(e.get('refusal') and '拦截' in (e.get('message') or '')
                   for e in events), f'流式输出未触发本地审核拦截: {events}'
        assert 'badword' not in body
        assert any(e.get('content') for e in events), '安全前缀应正常下发'
        with app.app_context():
            assert AIChatMessage.query.filter_by(
                student_id=stu_id, role='assistant').count() == 0
    finally:
        _restore_cfg(app, old)
        _cleanup_student(app, cls_id, stu_id)
