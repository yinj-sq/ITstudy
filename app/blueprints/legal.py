# -*- coding: utf-8 -*-
"""公开合规文档页面：隐私政策 / 用户协议 / 第三方组件与许可说明。

文档正文存放在项目 docs/ 下的 Markdown 文件（可修订模板），页面按原样
预格式化展示（自动 HTML 转义，无脚本执行风险），无需登录即可访问。
"""
import os

from flask import Blueprint, abort, render_template

legal_bp = Blueprint('legal', __name__, url_prefix='')

_DOCS = {
    'privacy': ('隐私政策', '隐私政策.md'),
    'terms': ('用户协议', '用户协议.md'),
    'third_party': ('第三方组件与许可说明', '第三方组件与许可说明.md'),
}


def _docs_dir():
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    return os.path.join(root, 'docs')


def _render_doc(key):
    title, filename = _DOCS[key]
    path = os.path.join(_docs_dir(), filename)
    try:
        with open(path, encoding='utf-8') as f:
            content = f.read()
    except OSError:
        abort(404)
    return render_template('legal.html', title=title, content=content)


@legal_bp.route('/privacy')
def privacy():
    return _render_doc('privacy')


@legal_bp.route('/terms')
def terms():
    return _render_doc('terms')


@legal_bp.route('/third-party')
def third_party():
    return _render_doc('third_party')
