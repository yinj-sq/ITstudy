# -*- coding: utf-8 -*-
"""目录 1 信息科技内置资源（三套 Python + 流程图画板）回归（2026-12-04）。

覆盖：内置资源种子/信息科技学科授权、教师编辑+只读可见、学生跟随教师、
采集注入标记与课堂目录。
"""
import json
import os
import uuid
from urllib.parse import quote

import pytest

from app import create_app
from app.blueprints.builtin_it import (BUILTIN_IT_RESOURCES,
                                       ensure_builtin_it_resources)
from app.extensions import cache, db
from app.models import (Class, ClassroomSession, Resource, Student, Subject,
                        Teacher, TeachingSession, resource_audience,
                        teacher_class, teacher_subject)
from app.services.resource_access import (student_classroom_scoped_resources,
                                          teacher_visible_resources)

CSRF = 'builtin-it-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _client(app, **sess):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return client


def _resources():
    return Resource.query.filter(
        Resource.builtin_key.in_([x[0] for x in BUILTIN_IT_RESOURCES])
    ).order_by(Resource.id).all()


def _cleanup(app, ids):
    with app.app_context():
        TeachingSession.query.filter(
            TeachingSession.teacher_id == ids['teacher']).delete(
                synchronize_session=False)
        ClassroomSession.query.filter_by(class_id=ids['cls']).delete(
            synchronize_session=False)
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id == ids['teacher']))
        db.session.execute(teacher_subject.delete().where(
            teacher_subject.c.teacher_id.in_(
                [ids['teacher'], ids['no_teacher']])))
        Student.query.filter_by(id=ids['student']).delete(
            synchronize_session=False)
        Teacher.query.filter_by(id=ids['teacher']).delete(
            synchronize_session=False)
        Teacher.query.filter_by(id=ids['no_teacher']).delete(
            synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        Subject.query.filter_by(id=ids['other']).delete(synchronize_session=False)
        db.session.commit()
        cache.clear()


def test_seed_resources_subject_audience_and_injection(app):
    with app.app_context():
        resources = _resources()
    if len(resources) != len(BUILTIN_IT_RESOURCES):
        pytest.skip('内置信息科技资源未准备（缺少 1/ 或 static/uploads 素材）')
    with app.app_context():
        ensure_builtin_it_resources()
        subj = Subject.query.filter_by(name='信息科技').first()
        assert subj is not None
        assert Subject.query.filter_by(name='高中信息科技').first() is None
        for res in resources:
            assert res.is_builtin is True
            assert res.subject_id == subj.id
            assert res.quiz_mode == 'inject'
            assert res.injected is True
            assert res.quiz_inject_state == 'verified'
            if res.builtin_key == 'it_flow_topology':
                assert '流程拓扑图画板' in res.title
            rows = db.session.execute(resource_audience.select().where(
                resource_audience.c.resource_id == res.id)).fetchall()
            assert any(r.grade is None and r.subject_id == subj.id
                       for r in rows)
            tree = json.loads(res.lesson_tree)
            assert len(tree[0]['items']) == 1
            assert tree[0]['items'][0]['src'].endswith(
                '/' + res.url.rsplit('/', 1)[-1])
            perms = json.loads(res.file_permissions or '{}')
            assert all(v.get('show') is False for v in perms.values())
            from app.blueprints.resources import _build_study_resource_data
            rd = _build_study_resource_data([res])[0]
            assert len(rd['visible_files']) == 1
            assert rd['visible_files'][0]['is_homepage'] is True
            html = os.path.join(
                os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))),
                'static', 'uploads', *res.url.split('/')[3:])
            assert os.path.isfile(html)
            with open(html, encoding='utf-8', errors='ignore') as f:
                body = f.read()
            assert 'ITSTUDY_QUIZ_COLLECTOR' in body
            assert f'__INJECT_RESOURCE_ID__ = {res.id}' in body
            if res.builtin_key != 'it_flow_topology':
                assert 'ITSTUDY_COPYRIGHT' in body
                assert 'YINJUN' in body


def test_flow_lab_static_page_and_wasm_csp(app):
    with app.app_context():
        flow = Resource.query.filter_by(
            builtin_key='it_flow_topology').first()
        url = flow.url if flow else ''
    if not flow:
        pytest.skip('流程拓扑图画板内置资源未准备')
    admin = _client(app, is_admin=True)
    resp = admin.get(quote(url, safe='/'))
    assert resp.status_code == 200
    csp = resp.headers.get('Content-Security-Policy', '')
    assert "wasm-unsafe-eval" in csp


def test_teacher_and_student_scope_and_static_access(app):
    with app.app_context():
        resources = _resources()
    if len(resources) != len(BUILTIN_IT_RESOURCES):
        pytest.skip('内置信息科技资源未准备')
    sfx = uuid.uuid4().hex[:8]
    ids = {}
    with app.app_context():
        subj = Subject.query.filter_by(name='信息科技').first()
        other = Subject(name=f'__it_other_{sfx}', sort_order=990)
        cls = Class(name=f'__it_cls_{sfx}')
        teacher = Teacher(username=f'__it_t_{sfx}', display_name='信息教师',
                          grade='高一')
        teacher.set_password('pass123456')
        no_teacher = Teacher(username=f'__it_t2_{sfx}', display_name='其他教师',
                             grade='高一')
        no_teacher.set_password('pass123456')
        db.session.add_all([other, cls, teacher, no_teacher])
        db.session.flush()
        teacher.subjects.append(subj)
        teacher.classes.append(cls)
        no_teacher.subjects.append(other)
        student = Student(name='信息学生', student_number=f'__it_s_{sfx}',
                          student_class=cls.name, class_id=cls.id,
                          has_changed_password=True)
        student.set_password('pass123456')
        db.session.add(student)
        db.session.flush()
        session = ClassroomSession(class_id=cls.id, is_active=True)
        db.session.add(session)
        db.session.add(TeachingSession(
            resource_id=resources[0].id, teacher_id=teacher.id,
            teacher_name='信息教师', class_id=cls.id, status='active'))
        db.session.commit()
        ids.update(cls=cls.id, teacher=teacher.id, no_teacher=no_teacher.id,
                   student=student.id, other=other.id)
        from app.blueprints.resources import _invalidate_study_caches
        _invalidate_study_caches()
    try:
        with app.app_context():
            ids_set = {r.id for r in teacher_visible_resources(
                ids['teacher'], mode='edit', classroom=True).all()}
            ro_ids = {r.id for r in teacher_visible_resources(
                ids['teacher'], mode='readonly', classroom=True).all()}
            assert {r.id for r in resources} <= ids_set
            assert {r.id for r in resources} <= ro_ids
            scoped = {r.id for r in student_classroom_scoped_resources(
                ids['cls'])}
            assert {r.id for r in resources} <= scoped
            other_ids = {r.id for r in teacher_visible_resources(
                ids['no_teacher'], mode='readonly', classroom=True).all()}
            assert not ({r.id for r in resources} & other_ids)
        student = _client(app, student_id=ids['student'],
                          student_name='信息学生')
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='信息教师', teacher_mode='edit')
        url = quote(resources[0].url, safe='/')
        assert student.get(url).status_code == 200
        assert teacher.get(url).status_code == 200
    finally:
        _cleanup(app, ids)
