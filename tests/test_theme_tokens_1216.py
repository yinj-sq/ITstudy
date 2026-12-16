# -*- coding: utf-8 -*-
"""设计 token / 护眼深色主题 / 焦点样式回归（2026-12-16）。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_theme_css_tokens_and_focus_styles():
    css = (ROOT / 'static' / 'css' / 'theme.css').read_text(encoding='utf-8')
    assert '--brand-600: #2563eb' in css
    assert '--font-sans' in css and '--font-mono' in css
    # 常驻蓝框改为键盘焦点才显示
    assert 'button[title], a[title]' in css and 'outline: none;' in css
    assert ':focus-visible' in css
    # 护眼与深色主题
    assert 'html[data-itstudy-theme="eye"]' in css
    assert 'html[data-bs-theme="dark"]' in css
    # 护眼主题不得把深色下拉菜单/深色弹窗覆盖成浅底
    assert 'html[data-itstudy-theme="eye"] .dropdown-menu:not(.dropdown-menu-dark)' in css
    assert 'html[data-itstudy-theme="eye"] .dropdown-menu-dark' in css
    assert 'html[data-itstudy-theme="eye"] .modal-content:not(.bg-dark)' in css


def test_classroom_bigscreen_readable_in_eye_theme():
    html = (ROOT / 'templates' / 'admin_classroom.html').read_text(encoding='utf-8')
    assert 'html[data-itstudy-theme="eye"] body' in html
    assert 'background: #0a0a2e !important' in html
    # 底部管理栏有深色背景且不再仅 0.3 透明度
    assert '.admin-bar' in html and 'opacity: 0.9' in html
    assert 'rgba(10, 10, 46, .88)' in html
    # 设置弹窗输入框/说明文字显式深色可读样式
    assert '#settingsModal .form-control' in html
    assert '#settingsModal .text-muted' in html
    assert '.big-screen .form-select' in html


def test_base_template_theme_wiring():
    base = (ROOT / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert "versioned_static('css/theme.css')" in base
    assert 'id="themeToggleBtn"' in base
    assert 'itstudy_theme' in base
    assert "setAttribute('data-bs-theme', 'dark')" in base
    # theme.css 必须在内联样式之后引入，才能覆盖 body 背景
    assert base.index("versioned_static('css/theme.css')") > base.index('</style>')


def test_bootstrap_supports_data_bs_theme():
    boot = (ROOT / 'static' / 'bootstrap' / 'css' / 'bootstrap.min.css').read_text(
        encoding='utf-8', errors='replace')[:2000]
    assert 'Bootstrap  v5.3' in boot or 'Bootstrap v5.3' in boot
