# -*- coding: utf-8 -*-
"""合规文档与公开页面回归（2026-12-16）。"""
import pathlib

from app import create_app

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_legal_docs_exist_with_required_sections():
    privacy = (ROOT / 'docs' / '隐私政策.md').read_text(encoding='utf-8')
    for kw in ('未成年人', '个人信息', 'AI', '保留', '监护人同意', '删除'):
        assert kw in privacy, f'隐私政策缺少 {kw}'
    terms = (ROOT / 'docs' / '用户协议.md').read_text(encoding='utf-8')
    for kw in ('账号', '考试', 'AI 助手', '知识产权'):
        assert kw in terms, f'用户协议缺少 {kw}'
    third = (ROOT / 'docs' / '第三方组件与许可说明.md').read_text(encoding='utf-8')
    for kw in ('SheetJS', 'AGPL-3.0', 'GeoGebra', 'Bootstrap'):
        assert kw in third, f'第三方说明缺少 {kw}'


def test_legal_pages_publicly_accessible():
    app = create_app()
    client = app.test_client()
    for path, title, kw in (
        ('/privacy', '隐私政策', '未成年人'),
        ('/terms', '用户协议', '考试'),
        ('/third-party', '第三方组件与许可说明', 'SheetJS'),
    ):
        resp = client.get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert title in html and kw in html


def test_footer_links_to_legal_pages():
    base = (ROOT / 'templates' / 'base.html').read_text(encoding='utf-8')
    assert 'href="/privacy"' in base
    assert 'href="/terms"' in base
    assert 'href="/third-party"' in base
