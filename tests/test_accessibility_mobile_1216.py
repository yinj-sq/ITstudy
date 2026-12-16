# -*- coding: utf-8 -*-
"""无障碍与移动端基础整改回归（2026-12-16）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_base_layout_has_skip_link_landmarks_and_mobile_rules():
    base = (ROOT / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert 'class="skip-link" href="#main-content"' in base
    assert '<main id="main-content"' in base
    assert 'aria-label="主导航"' in base
    theme = (ROOT / 'static' / 'css' / 'theme.css').read_text(encoding='utf-8')
    assert '.skip-link:focus' in theme
    assert '@media (max-width: 768px)' in theme
    assert 'img, video { max-width: 100%; height: auto; }' in theme
    spa = (ROOT / 'frontend' / 'index.html').read_text(encoding='utf-8')
    assert 'href="#main-content"' in spa
    assert 'role="main"' in spa


def test_login_forms_have_associated_labels():
    admin = (ROOT / 'templates' / 'admin_login.html').read_text(encoding='utf-8')
    assert 'for="adminUsername"' in admin and 'id="adminUsername"' in admin
    assert 'for="adminPassword"' in admin and 'id="adminPassword"' in admin
    teacher = (ROOT / 'templates' / 'teacher_login.html').read_text(encoding='utf-8')
    assert 'for="teacherUsername"' in teacher and 'id="teacherUsername"' in teacher
    assert 'for="teacherPassword"' in teacher
    assert 'for="readonlyCode"' in teacher


def test_key_data_tables_have_captions():
    for name, caption in (
            ('admin_logs.html', '操作日志列表'),
            ('admin_attendance.html', '实时签到列表'),
            ('admin_attendance_leaves.html', '学生请假申请列表'),
            ('student_knowledge.html', '知识点掌握统计'),
            ('student_leave.html', '我的请假记录')):
        html = (ROOT / 'templates' / name).read_text(encoding='utf-8')
        assert '<caption class="visually-hidden">' in html, name
        assert caption in html, name


def test_spa_login_labels_and_mobile_focus_styles():
    student = (ROOT / 'frontend' / 'views' / 'StudentLogin.js').read_text(encoding='utf-8')
    assert 'for="spaStudentAccount"' in student and 'id="spaStudentAccount"' in student
    assert 'for="spaStudentPassword"' in student and 'id="spaStudentPassword"' in student
    admin = (ROOT / 'frontend' / 'views' / 'AdminLogin.js').read_text(encoding='utf-8')
    assert 'for="spaAdminUsername"' in admin and 'id="spaAdminUsername"' in admin
    assert 'for="spaAdminPassword"' in admin and 'id="spaAdminPassword"' in admin
    spa = (ROOT / 'frontend' / 'index.html').read_text(encoding='utf-8')
    assert '@media (max-width: 640px)' in spa
    assert '*:focus-visible' in spa
    base = (ROOT / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert "setAttribute('aria-current', 'page')" in base
