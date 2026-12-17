# -*- coding: utf-8 -*-
"""Introduction/ 学习资源插件的 Flask 路由（按启动扫描结果动态注册）。"""
from flask import Blueprint

from app.services.intro_plugins import serve_plugin_alias, serve_plugin_site


def _make_blueprint(plugin):
    bp = Blueprint(f'intro_{plugin.id}', __name__, url_prefix='')

    # 注意：插件站点为匿名可访问（不加 authenticated_required）。
    # 原因：插件页由 CSP sandbox 隔离为 opaque origin，页内子资源请求
    # （CSS/JS/iframe 子页面）不会携带 SameSite=Lax 的会话 cookie，
    # 会被登录检查 302 到 / 导致样式/子页面全部加载失败（排版混乱）。
    # 插件内容是公开的第三方教育内容（PhET 等），匿名可访问无信息泄露；
    # 平台内的可见性控制（导航/资源列表）保持不变，登录用户仍按
    # require_plugin_access 的授权规则校验。
    @bp.route(plugin.url_prefix, defaults={'filename': ''})
    @bp.route(plugin.url_prefix + '<path:filename>')
    def site(filename=''):
        return serve_plugin_site(plugin, filename)

    for index, alias in enumerate(plugin.root_aliases):
        def make_alias_view(bound_alias):
            def alias_view(filename=''):
                return serve_plugin_alias(plugin, bound_alias, filename)
            return alias_view

        bp.add_url_rule(
            alias['url_prefix'] + '<path:filename>',
            endpoint=f'alias_{index}',
            view_func=make_alias_view(alias),
        )
    return bp


def register_intro_blueprints(app):
    for plugin in app.extensions.get('intro_plugins') or []:
        app.register_blueprint(_make_blueprint(plugin))
