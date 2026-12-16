# -*- coding: utf-8 -*-
"""安全遗留项回归（2026-12-16 第二批）。

- `_is_safe_url` 拒绝反斜杠协议相对变体（/\\evil.com），富文本清洗剥离该链接；
- 学生端维护模式阻断仿真实验入口 /chem-lab、/hardware-sim、/sim-lab；
- 分块上传提前校验单文件上限与按上传者配额；上传任务目录按管理员/教师隔离，
  其他教师无法查看或取消他人上传任务；
- 被停用的表管理员不得回退同名文件账号登录（见 test_security_helpers）。
"""
import hashlib
import io

import pytest

from app import create_app
from app.extensions import db
from app.models import SystemConfig, Teacher

CSRF = 'sec2-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture
def chunk_env(app, tmp_path, monkeypatch):
    from app.blueprints import resources
    monkeypatch.setattr(resources, '_BASE', str(tmp_path))
    return tmp_path


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def _post_chunk(client, data, index, total, *, upload_id, title,
                filename='big.txt'):
    return client.post('/admin/resources/chunk_upload', data={
        'csrf_token': CSRF,
        'chunk': (io.BytesIO(data), 'blob'),
        'chunk_index': str(index), 'total_chunks': str(total),
        'filename': filename, 'title': title, 'upload_id': upload_id,
        'subfolder': '',
    }, content_type='multipart/form-data', headers={'X-CSRFToken': CSRF})


def test_safe_url_rejects_backslash_variants():
    from app.filters import _is_safe_url, sanitize_rich_text
    assert _is_safe_url('/\\evil.example.com') is False
    assert _is_safe_url('\\\\evil.example.com') is False
    assert _is_safe_url('/\\/evil.example.com') is False
    assert _is_safe_url('/static/ok.html') is True
    assert _is_safe_url('https://example.com/a') is True
    html = str(sanitize_rich_text(
        '<a href="/\\evil.example.com">点我</a>'
        '<img src="/\\evil2.example.com/x.png" alt="x">'))
    assert 'evil.example.com' not in html
    assert 'evil2.example.com' not in html
    assert 'href=' not in html and 'src=' not in html


def test_maintenance_mode_blocks_simulation_entries(app):
    with app.app_context():
        SystemConfig.set('student_access_enabled', 'false')
        db.session.commit()
        SystemConfig._invalidate_cache()
    try:
        client = app.test_client()
        for path in ('/chem-lab', '/hardware-sim', '/sim-lab'):
            resp = client.get(path)
            assert resp.status_code == 503, path
    finally:
        with app.app_context():
            SystemConfig.set('student_access_enabled', 'true')
            db.session.commit()
            SystemConfig._invalidate_cache()


def test_chunk_upload_quota_and_single_file_limit(app, chunk_env, monkeypatch):
    monkeypatch.setitem(app.config, 'CHUNK_UPLOAD_QUOTA_BYTES', 10)
    admin = _client(app, is_admin=True, admin_name='管理员')
    first = _post_chunk(admin, b'12345678', 0, 2,
                        upload_id='quota-1', title='配额测试')
    assert first.status_code == 200 and first.json['success'] is True
    second = _post_chunk(admin, b'87654321', 1, 2,
                         upload_id='quota-1', title='配额测试')
    assert second.status_code == 413
    assert second.json['success'] is False and '配额' in second.json['msg']
    # 单文件上限在分块写入前提前判定（不需等到合并阶段）
    from app.blueprints import resources as res_mod
    monkeypatch.setattr(res_mod, 'MAX_RESOURCE_FILE_MERGE_BYTES', 5)
    monkeypatch.setitem(app.config, 'CHUNK_UPLOAD_QUOTA_BYTES', 0)
    over = _post_chunk(admin, b'123456', 0, 1,
                       upload_id='limit-1', title='配额测试')
    assert over.status_code == 413
    assert over.json['success'] is False and '上限' in over.json['msg']


def test_chunk_tasks_isolated_between_teachers(app, chunk_env):
    import uuid
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        t_a = Teacher(username=f'__sec2_a_{sfx}', display_name='甲老师')
        t_b = Teacher(username=f'__sec2_b_{sfx}', display_name='乙老师')
        for t in (t_a, t_b):
            t.set_password('pass123456')
        db.session.add_all([t_a, t_b])
        db.session.commit()
        tid_a, tid_b = t_a.id, t_b.id
    try:
        teacher_a = _client(app, is_teacher=True, teacher_id=tid_a,
                            teacher_name='甲老师', teacher_mode='edit')
        teacher_b = _client(app, is_teacher=True, teacher_id=tid_b,
                            teacher_name='乙老师', teacher_mode='edit')
        resp = _post_chunk(teacher_a, b'AAAA', 0, 2,
                           upload_id='shared-1', title='隔离测试')
        assert resp.status_code == 200 and resp.json['success'] is True
        tmp_name = hashlib.sha256('big.txt'.encode('utf-8')).hexdigest()
        chunks_root = chunk_env / 'static' / 'chunks'
        a_dir = chunks_root / f't{tid_a}__shared-1' / tmp_name
        assert (a_dir / '0').is_file()
        # 乙教师看不到甲的已收分块
        status = teacher_b.get('/admin/resources/chunk_status', query_string={
            'upload_id': 'shared-1', 'filename': 'big.txt',
            'title': '隔离测试', 'total_chunks': 2})
        assert status.status_code == 200
        assert status.json['received'] == []
        # 乙教师取消同名 upload_id 不会删除甲的任务目录
        cancel = teacher_b.post('/admin/resources/cancel_upload/shared-1',
                                headers={'X-CSRFToken': CSRF})
        assert cancel.status_code == 200
        assert (a_dir / '0').is_file()
        # 乙教师自己的同名任务使用独立目录，互不覆盖
        resp_b = _post_chunk(teacher_b, b'BBBB', 0, 2,
                             upload_id='shared-1', title='隔离测试')
        assert resp_b.status_code == 200 and resp_b.json['success'] is True
        b_dir = chunks_root / f't{tid_b}__shared-1' / tmp_name
        assert (b_dir / '0').read_bytes() == b'BBBB'
        assert (a_dir / '0').read_bytes() == b'AAAA'
    finally:
        with app.app_context():
            Teacher.query.filter(Teacher.id.in_([tid_a, tid_b])).delete(
                synchronize_session=False)
            db.session.commit()
