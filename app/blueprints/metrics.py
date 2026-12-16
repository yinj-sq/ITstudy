# -*- coding: utf-8 -*-
"""可选 Prometheus 文本指标端点（/metrics）。

默认关闭（deploy.conf: metrics_enabled=0）；启用后建议同时设置
metrics_token，抓取时携带 `Authorization: Bearer <token>`。
仅暴露聚合计数（不包含用户名、题目等业务明细），适合校内 Prometheus
或运维脚本采集。
"""
import hmac
import threading
import time

from flask import Blueprint, Response, abort, current_app, g, request

metrics_bp = Blueprint('metrics', __name__, url_prefix='')

_STARTED_AT = time.time()
_LOCK = threading.Lock()
_REQUESTS = {}          # (method, status) -> count
_ERRORS_5XX = [0]
_TOTAL_SECONDS = [0.0]


@metrics_bp.after_app_request
def _count_request(response):
    try:
        method = request.method if request.method in (
            'GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS') else 'OTHER'
        key = (method, int(response.status_code))
        with _LOCK:
            _REQUESTS[key] = _REQUESTS.get(key, 0) + 1
            if response.status_code >= 500:
                _ERRORS_5XX[0] += 1
            start = getattr(g, '_itstudy_metrics_start', None)
            if start is not None:
                _TOTAL_SECONDS[0] += max(0.0, time.perf_counter() - start)
    except Exception:
        pass
    return response


@metrics_bp.before_app_request
def _mark_metrics_start():
    try:
        g._itstudy_metrics_start = time.perf_counter()
    except Exception:
        pass


def _label_escape(value):
    text = str(value)
    return (text.replace(chr(92), chr(92) * 2)
            .replace('"', chr(92) + '"').replace('\n', ' '))


@metrics_bp.route('/metrics')
def metrics():
    if not current_app.config.get('METRICS_ENABLED'):
        abort(404)
    token = (current_app.config.get('METRICS_TOKEN') or '').strip()
    if token:
        auth = request.headers.get('Authorization') or ''
        provided = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
        if not provided or not hmac.compare_digest(
                provided.encode('utf-8'), token.encode('utf-8')):
            return Response('Unauthorized', status=401,
                            mimetype='text/plain; charset=utf-8')
    now = time.time()
    uptime = max(0.0, now - _STARTED_AT)
    with _LOCK:
        req_items = sorted(_REQUESTS.items())
        errors_5xx = _ERRORS_5XX[0]
        total_seconds = _TOTAL_SECONDS[0]
        total_requests = sum(c for _, c in req_items)
    lines = [
        '# HELP itstudy_app_info ITstudy application build info',
        '# TYPE itstudy_app_info gauge',
        'itstudy_app_info{version="%s"} 1' % _label_escape(
            current_app.config.get('APP_VERSION') or ''),
        '# HELP itstudy_uptime_seconds Process uptime in seconds',
        '# TYPE itstudy_uptime_seconds gauge',
        'itstudy_uptime_seconds %.3f' % uptime,
        '# HELP itstudy_requests_total Total HTTP requests by method and status',
        '# TYPE itstudy_requests_total counter',
    ]
    for (method, status), count in req_items:
        lines.append('itstudy_requests_total{method="%s",status="%s"} %d' % (
            _label_escape(method), status, count))
    lines += [
        '# HELP itstudy_requests_sum_total Sum of request counts',
        '# TYPE itstudy_requests_sum_total counter',
        'itstudy_requests_sum_total %d' % total_requests,
        '# HELP itstudy_responses_5xx_total Total 5xx responses',
        '# TYPE itstudy_responses_5xx_total counter',
        'itstudy_responses_5xx_total %d' % errors_5xx,
        '# HELP itstudy_request_seconds_total Cumulative request handling seconds',
        '# TYPE itstudy_request_seconds_total counter',
        'itstudy_request_seconds_total %.6f' % total_seconds,
        '# HELP itstudy_cache_type Configured cache backend',
        '# TYPE itstudy_cache_type gauge',
        'itstudy_cache_type{type="%s"} 1' % _label_escape(
            current_app.config.get('CACHE_TYPE') or ''),
    ]
    body = '\n'.join(lines) + '\n'
    return Response(body, mimetype='text/plain; version=0.0.4; charset=utf-8')
