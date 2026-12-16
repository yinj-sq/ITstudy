# -*- coding: utf-8 -*-
"""上传课件 HTML 资源路径改写与静态直服适配。

从 app.utils 拆分出的纯函数模块；app.utils 继续 re-export 保持兼容。
"""
import os
import re
from urllib.parse import quote, unquote

from flask import request


_COURSEWARE_HTML_MAX_BYTES = 8 * 1024 * 1024
_COURSEWARE_ATTR_URL_RE = re.compile(
    r'''(?P<pre>\b(?:src|href)\s*=\s*(?P<q>["']))(?P<url>/[^"'\s<>]+)'''
    r'''(?P=q)''', re.I)
_COURSEWARE_CSS_URL_RE = re.compile(
    r'''url\(\s*(?P<q>["']?)(?P<url>/[^)"'\s<>]+)(?P=q)\s*\)''', re.I)
_COURSEWARE_STRING_URL_RE = re.compile(
    r'''(?P<q>["'])(?P<url>/[^"'\r\n\\]+)(?P=q)''')
_COURSEWARE_VITE_BASE_RE = re.compile(
    r'''(?P<head>["']modulepreload["']\s*,\s*[\w$]+\s*=\s*function'''
    r'''\s*\(\s*(?P<arg>[\w$]+)\s*\)\s*\{\s*return\s*)'''
    r'''["']/["']\s*\+\s*(?P=arg)''')
_COURSEWARE_ROUTER_WINDOW_RE = re.compile(
    r'''(?P<head>function\s+[\w$]+\s*\(\{(?=[^}]*\bbasename\s*[:=])'''
    r'''(?=[^}]*\bchildren\s*[:=])[^}]*\bwindow\s*:\s*(?P<arg>[\w$]+)'''
    r'''[^}]*\}\)\s*\{)''')
THREE_CDN_MODULE_RE = re.compile(
    r'https?://(?:cdn\.jsdelivr\.net/npm|unpkg\.com)/three@[^/"\'\s)>,]+'
    r'/build/three\.module(?:\.min)?\.js', re.I)
THREE_CDN_JSM_RE = re.compile(
    r'https?://(?:cdn\.jsdelivr\.net/npm|unpkg\.com)/three@[^/"\'\s)>,]+'
    r'/examples/jsm/', re.I)
# 上传课件直接引用官方 GeoGebra 引导脚本：外网地址被 CSP 拦截且无法
# 离线运行。改写为随包副本；桥接脚本再把 applet 的 codebase 固定到本地
# 完整引擎（deployggb.js 自身默认仍指向 geogebra.org）。
GGB_CDN_DEPLOY_RE = re.compile(
    r'''(?:https?:)?//(?:www\.)?geogebra\.org/apps/deployggb\.js'''
    r'''(?:\?[^"'\s<>]*)?''', re.I)
GGB_LOCAL_DEPLOY_URL = '/static/geogebra/GeoGebra/deployggb.js'


def _courseware_abs_to_rel(url, doc_dir_parts, dir_root, *, directory=False):
    core = unquote(re.split(r'[?#]', url, maxsplit=1)[0])
    if (not core or core == '/' or not core.startswith('/') or '//' in core
            or re.search(r'[\x00-\x1f\x7f]', core)
            or has_dot_segment(core) or has_win_path_alias(core)):
        return None
    if core.startswith(('/static/', '/study/', '/api/', '/chem-lab/')):
        return None
    parts = core.strip('/').split('/')
    root = os.path.realpath(dir_root)
    root_prefix = os.path.normcase(root) + os.sep
    for size in range(len(doc_dir_parts), -1, -1):
        rel_parts = doc_dir_parts[:size] + parts
        abs_path = os.path.realpath(os.path.join(root, *rel_parts))
        if (os.path.normcase(abs_path).startswith(root_prefix)
                and (os.path.isfile(abs_path)
                     or (directory and os.path.isdir(abs_path)))):
            return '/'.join(rel_parts) + ('/' if core.endswith('/') else '')
    return None


def _courseware_url_rewriter(dir_root, doc_rel_path, dir_name, target_root):
    doc_dir_parts = doc_rel_path.split('/')[:-1]
    original_root = f'/static/uploads/{dir_name}/'

    def rewrite(url, *, directory=False):
        core = re.split(r'[?#]', url, maxsplit=1)[0]
        decoded = unquote(core)
        if decoded.startswith(original_root):
            rel = decoded[len(original_root):]
            abs_path = os.path.realpath(os.path.join(dir_root, rel))
            root = os.path.normcase(os.path.realpath(dir_root)) + os.sep
            if (not rel or has_dot_segment(rel) or has_win_path_alias(rel)
                    or not os.path.normcase(abs_path).startswith(root)
                    or not (os.path.isfile(abs_path)
                            or (directory and os.path.isdir(abs_path)))):
                return None
        else:
            rel = _courseware_abs_to_rel(
                core, doc_dir_parts, dir_root, directory=directory)
        if not rel:
            return None
        return target_root.rstrip('/') + '/' + quote(rel, safe='/') + url[len(core):]

    return rewrite


def adapt_courseware_script(script, dir_root, doc_rel_path, dir_name, target_root):
    rewrite = _courseware_url_rewriter(
        dir_root, doc_rel_path, dir_name, target_root)

    def string_sub(match):
        url = rewrite(match.group('url'), directory=True)
        if url is None:
            return match.group(0)
        return match.group('q') + url + match.group('q')

    script = _COURSEWARE_STRING_URL_RE.sub(string_sub, script)
    script = GGB_CDN_DEPLOY_RE.sub(GGB_LOCAL_DEPLOY_URL, script)

    def router_sub(match):
        body = script[match.end():match.end() + 400]
        factory = re.search(r'([\w$]+)\(\{\s*window\s*:\s*' +
                            re.escape(match.group('arg')) + r'\s*,\s*v5Compat\s*:', body)
        if not factory:
            return match.group(0)
        browser_history = re.search(
            r'function\s+' + re.escape(factory.group(1)) + r'\([^)]*\)\s*\{[\s\S]{0,500}?'
            r'\{\s*pathname\s*:\s*[\w$]+\s*,\s*search\s*:\s*[\w$]+\s*,\s*hash\s*:\s*[\w$]+\s*\}'
            r'\s*=\s*[^;]{0,80}\.location\s*;', script)
        if not browser_history and factory.group(1) != 'createBrowserHistory':
            return match.group(0)
        arg = match.group('arg')
        return match.group('head') + arg + '=' + arg + '||globalThis.__ITSTUDY_COURSEWARE_ROUTER_WINDOW__;'

    script = _COURSEWARE_ROUTER_WINDOW_RE.sub(router_sub, script)
    if '__vite__mapDeps' in script:
        parts = doc_rel_path.split('/')[:-1]
        if parts and parts[-1] == 'assets':
            parts.pop()
        package_root = target_root.rstrip('/') + '/' + quote('/'.join(parts), safe='/')
        package_root = package_root.rstrip('/') + '/'
        # Vite 的预加载基址独立于 import.meta.url，不能只修正入口标签。
        script = _COURSEWARE_VITE_BASE_RE.sub(
            lambda m: m.group('head') + repr(package_root) + '+' + m.group('arg'),
            script)
    return script


def adapt_courseware_css(css, dir_root, doc_rel_path, dir_name, target_root):
    rewrite = _courseware_url_rewriter(
        dir_root, doc_rel_path, dir_name, target_root)

    def css_sub(match):
        url = rewrite(match.group('url'))
        if url is None:
            return match.group(0)
        q = match.group('q')
        return f'url({q}{url}{q})'

    return _COURSEWARE_CSS_URL_RE.sub(css_sub, css)


def adapt_courseware_html(html, dir_root, doc_rel_path, dir_name,
                          static_prefix='/static/uploads', *, target_root=None):
    target_root = target_root or static_prefix.rstrip('/') + '/' + quote(dir_name, safe='')
    rewrite = _courseware_url_rewriter(
        dir_root, doc_rel_path, dir_name, target_root)
    rewritten = 0
    html, n_ggb = GGB_CDN_DEPLOY_RE.subn(GGB_LOCAL_DEPLOY_URL, html)
    rewritten += n_ggb

    def attr_sub(match):
        nonlocal rewritten
        url = rewrite(match.group('url'))
        if url is None:
            return match.group(0)
        rewritten += 1
        return match.group('pre') + url + match.group('q')

    html = _COURSEWARE_ATTR_URL_RE.sub(attr_sub, html)

    def inline_script_sub(match):
        nonlocal rewritten
        script = adapt_courseware_script(
            match.group(2), dir_root, doc_rel_path, dir_name, target_root)
        if script != match.group(2):
            rewritten += 1
        return match.group(1) + script + match.group(3)

    html = re.sub(r'(<script\b(?![^>]*\bsrc\s*=)[^>]*>)([\s\S]*?)(</script\s*>)',
                  inline_script_sub, html, flags=re.I)
    adapted = adapt_courseware_css(html, dir_root, doc_rel_path, dir_name, target_root)
    if adapted != html:
        rewritten += 1
    html = adapted
    html, n_module = THREE_CDN_MODULE_RE.subn(
        '/study/three/0.186.1/build/three.module.js', html)
    html, n_jsm = THREE_CDN_JSM_RE.subn(
        '/study/three/0.186.1/examples/jsm/', html)
    rewritten += n_module + n_jsm
    if (n_module or n_jsm) and 'importmap' not in html.lower():
        importmap = ('<script type="importmap">{"imports":{"three":'
                     '"/study/three/0.186.1/build/three.module.js",'
                     '"three/addons/":"/study/three/0.186.1/examples/jsm/"}}'
                     '</script>')
        matched = re.search(r'<head\b[^>]*>', html, re.I)
        at = matched.end() if matched else 0
        html = html[:at] + importmap + html[at:]
    return html, rewritten


def adapt_uploaded_courseware_response(response, static_folder):
    """静态直服上传课件 HTML 的适配入口（after_request 钩子调用）。

    任何路径打开的上传 HTML（目录页内的相对链接、课堂条目直链）都经过
    这里，避免只有桥接路由/条目入口才适配。仅处理 text/html 且大小受限；
    无法安全解码或无需改写时原样返回。
    """
    if request.method != 'GET' or response.status_code != 200:
        return response
    path = request.path or ''
    if (not path.lower().startswith('/static/uploads/')
            or not path.lower().endswith(('.html', '.htm'))):
        return response
    if 'text/html' not in (response.headers.get('Content-Type') or '').lower():
        return response
    length = response.content_length
    if length is None or length <= 0 or length > _COURSEWARE_HTML_MAX_BYTES:
        return response
    parts = path.split('/')
    if len(parts) < 5:
        return response
    dir_name = parts[3]
    rel_path = '/'.join(parts[4:])
    if (not dir_name or not rel_path
            or has_dot_segment(rel_path) or has_win_path_alias(rel_path)
            or has_dot_segment(dir_name) or has_win_path_alias(dir_name)):
        return response
    uploads_root = os.path.realpath(os.path.join(static_folder, 'uploads'))
    dir_root = os.path.realpath(os.path.join(uploads_root, dir_name))
    if not os.path.normcase(dir_root).startswith(
            os.path.normcase(uploads_root) + os.sep):
        return response

    if response.direct_passthrough:
        response.direct_passthrough = False
    try:
        data = response.get_data()
    except RuntimeError:
        return response
    if not data:
        return response

    charset = 'utf-8'
    declared = re.search(
        br'charset\s*=\s*["\']?\s*([\w.-]+)', data[:2048], re.I)
    if declared:
        candidate = declared.group(1).decode('ascii', 'ignore')
        try:
            import codecs
            codecs.lookup(candidate)
            charset = candidate
        except LookupError:
            pass
    try:
        if (charset.lower() in ('utf-8', 'utf8')
                and data.startswith(b'\xef\xbb\xbf')):
            html = data.decode('utf-8-sig')
        else:
            html = data.decode(charset)
    except (UnicodeDecodeError, ValueError):
        response.set_data(data)
        return response

    html, rewritten = adapt_courseware_html(
        html, dir_root, rel_path, dir_name)
    if not rewritten:
        response.set_data(data)
        return response
    response.set_data(html.encode('utf-8'))
    response.headers['Content-Type'] = 'text/html; charset=utf-8'
    # 内容已变化：缓存校验器由 add_cache_headers 按新内容重算。
    response.headers.pop('ETag', None)
    response.headers.pop('Last-Modified', None)
    return response



def has_dot_segment(path):
    """路径中是否含 '.'/'..' 段、反斜杠或百分号编码的点段。

    静态目录的归属鉴权按原始 path 的段索引判定（如 cloud_drive/<sid>），
    而 Werkzeug 的 safe_join 会先 posixpath.normpath 再拼接——请求
    /static/uploads/cloud_drive/5/../6/x 能通过"第 5 段 == 自己 id"的
    检查，随后被折叠为 6/x 而提供他人文件（waitress 会 percent-decode
    但不归一化点段，故 curl --path-as-is / %2e%2e 可直达）。
    同理课件目录 show_in_student / file_permissions 校验也会因
    dir_name、rel 取自未归一化路径而失效。凡含点段一律 fail-closed。
    """
    if '\\' in path:
        return True
    for seg in path.split('/'):
        if seg in ('.', '..'):
            return True
        # 解码后仍带 %2e 属双重编码，normpath 不识别但统一拒绝更稳
        if '%2e' in seg.lower():
            return True
    return False


# Windows 设备名（Win32 在任意目录都会解析为设备，`static/uploads/CON`
# 可能打开控制台设备而非同名文件）
_WIN_DEVICE_NAMES = (
    {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
    | {f'COM{i}' for i in range(1, 10)}
    | {f'LPT{i}' for i in range(1, 10)}
)
# 8.3 短名别名（如 CLOUD_~1、PROGRA~1）：NTFS 可能用短名解析到真实文件，
# 而鉴权按 URL 段名判断会把它当成未知目录放行。
_WIN_SHORT_NAME_RE = re.compile(r'^[^.]{1,8}~[0-9]{1,6}(?:\.[^.]{0,3})?$', re.I)


def has_win_path_alias(path):
    """静态路径是否含 Windows 文件系统别名（大小写以外的解析差异）。

    Windows 上以下写法都会命中真实文件，但 URL 字符串与文件系统语义不同：
      - 段尾的点/空格被 Win32 剥离（guide.pdf. / guide.pdf ）
      - 冒号开启 NTFS 备用数据流（guide.pdf::$DATA）或盘符
      - 8.3 短名（CLOUD_~1）
      - 设备名（CON/NUL/COM1…）
    大小写差异由调用方统一 lower() 后比较；本函数只负责上述"别名"形态。
    """
    for seg in str(path or '').split('/'):
        if not seg:
            continue
        if seg.endswith(('.', ' ')) or ':' in seg:
            return True
        if _WIN_SHORT_NAME_RE.match(seg):
            return True
        if seg.split('.', 1)[0].upper() in _WIN_DEVICE_NAMES:
            return True
    return False



