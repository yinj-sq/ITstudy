# -*- coding: utf-8 -*-
"""CSP 严格模式（nonce + 属性哈希）响应处理。

目标：平台动态页面不再依赖 script-src/style-src 的 'unsafe-inline'。
- 内联 <script>/<style> 标签注入逐请求随机 nonce；
- 为服务端 HTML 中已有的内联事件处理器（onclick 等）与 style 属性生成
  sha256 哈希，使用 script-src-attr/style-src-attr 的 'unsafe-hashes' 放行；
- 同时从内联脚本中的静态 style="..." 字面量提取样式哈希，减少 JS innerHTML
  生成的常见样式被拦截。
JS 动态拼接的未知样式值不属于可哈希白名单，会被浏览器忽略（不影响脚本执行）。
"""
import base64
import hashlib
import html as _html
import re
import secrets

_SCRIPT_TAG_RE = re.compile(r'<script\b([^>]*)>', re.I)
_STYLE_TAG_RE = re.compile(r'<style\b([^>]*)>', re.I)
_BLOCK_RE = re.compile(
    r'<(script|style)\b[^>]*>.*?</\1\s*>', re.I | re.S)
_HANDLER_RE = re.compile(
    r'\s(on[a-zA-Z]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+))',
    re.I)
_STYLE_ATTR_RE = re.compile(
    r'\sstyle\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+))', re.I)
_JS_STYLE_RE = re.compile(
    r'style\s*=\s*\\?["\']([^"\'\\<>{}\n]+?)\\?["\']', re.I)


def _hash_source(value):
    digest = hashlib.sha256(value.encode('utf-8')).digest()
    return "'sha256-" + base64.b64encode(digest).decode('ascii') + "'"


def _first_group(match, start):
    for idx in range(start, start + 3):
        if match.group(idx) is not None:
            return match.group(idx)
    return ''


def prepare_html(html_text):
    """为 HTML 注入内联标签 nonce 并提取属性哈希。

    返回 (new_html, nonce, handler_hashes, style_hashes)。
    """
    nonce = secrets.token_urlsafe(18)

    def add_nonce(match, tag):
        attrs = match.group(1) or ''
        if re.search(r'\bsrc\s*=', attrs, re.I) or re.search(
                r'\bnonce\s*=', attrs, re.I):
            return match.group(0)
        return f'<{tag} nonce="{nonce}"{attrs}>'

    new_html = _SCRIPT_TAG_RE.sub(lambda m: add_nonce(m, 'script'), html_text)
    new_html = _STYLE_TAG_RE.sub(lambda m: add_nonce(m, 'style'), new_html)
    # 属性扫描前屏蔽 script/style 内容，避免把 JS/CSS 代码里的字面量当作属性
    masked = _BLOCK_RE.sub(lambda m: ' ' * len(m.group(0)), new_html)

    handler_hashes = set()
    for match in _HANDLER_RE.finditer(masked):
        value = _html.unescape(_first_group(match, 2))
        if value.strip():
            handler_hashes.add(_hash_source(value))
    style_hashes = set()
    for match in _STYLE_ATTR_RE.finditer(masked):
        value = _html.unescape(_first_group(match, 1))
        if value.strip():
            style_hashes.add(_hash_source(value))
    # 内联脚本中常见的 innerHTML style="..." 静态字面量
    for block in re.finditer(
            r'<script\b[^>]*>(.*?)</script\s*>', new_html, re.I | re.S):
        for match in _JS_STYLE_RE.finditer(block.group(1)):
            value = _html.unescape(match.group(1))
            if value.strip():
                style_hashes.add(_hash_source(value))
    return new_html, nonce, sorted(handler_hashes), sorted(style_hashes)
