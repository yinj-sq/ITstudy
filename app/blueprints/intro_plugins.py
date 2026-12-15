# -*- coding: utf-8 -*-
"""Introduction/ 学习资源插件的 Flask 路由（按启动扫描结果动态注册）。"""
from flask import Blueprint

from app.decorators import authenticated_required
from app.services.intro_plugins import serve_plugin_alias, serve_plugin_site


def _make_blueprint(plugin):
    bp = Blueprint(f'intro_{plugin.id}', __name__, url_prefix='')

    @bp.route(plugin.url_prefix, defaults={'filename': ''})
    @bp.route(plugin.url_prefix + '<path:filename>')
    @authenticated_required
    def site(filename=''):
        return serve_plugin_site(plugin, filename)

    for index, alias in enumerate(plugin.root_aliases):
        def make_alias_view(bound_alias):
            @authenticated_required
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
