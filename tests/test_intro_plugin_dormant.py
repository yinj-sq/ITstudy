# -*- coding: utf-8 -*-
"""插件目录移除后：学习资源页不显示残留的休眠插件资源与专属学科。"""
import os

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import Resource, Subject


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    root = tmp_path_factory.mktemp('intro_plugins_empty')
    old = os.environ.get('ITSTUDY_INTRO_PLUGINS_DIR')
    os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = str(root)
    try:
        return create_app()
    finally:
        if old is None:
            os.environ.pop('ITSTUDY_INTRO_PLUGINS_DIR', None)
        else:
            os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = old


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _admin_client(app):
    client = app.test_client()
    with client.session_transaction() as s:
        s['is_admin'] = True
        s['csrf_token'] = 'x'
    return client


def test_dormant_plugin_resource_hidden_from_study(app):
    with app.app_context():
        subj = Subject.query.filter_by(name='化学').first()
        if subj is None:
            subj = Subject(name='化学', sort_order=999)
            db.session.add(subj)
            db.session.flush()
        res = Resource.query.filter_by(builtin_key='chem_intro').first()
        if res is None:
            res = Resource(
                title='初识化学', url='/chem-intro/', subject_id=subj.id,
                creator_type='admin', creator_name='系统内置',
                is_builtin=True, builtin_key='chem_intro',
                show_in_student=True, show_in_classroom=True, quiz_mode='none')
            db.session.add(res)
            db.session.commit()
        res_id = res.id
        subj_id = subj.id
        # 化学学科若还有其它可见资源则保留该学科分类；本用例只验证资源本身
        other_chem = Resource.query.filter(
            Resource.id != res_id, Resource.subject_id == subj_id).first()
    cache.clear()
    admin = _admin_client(app)
    html = admin.get('/study').get_data(as_text=True)
    assert '初识化学' not in html
    assert 'href="/chem-intro/"' not in html
    if other_chem is None:
        assert f'subject={subj_id}' not in html
    assert admin.get(f'/study/lesson/{res_id}').status_code == 404
    payload = admin.get('/api/resources').get_json()
    titles = [item['title'] for item in payload['data']]
    assert '初识化学' not in titles
