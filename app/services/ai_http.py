# -*- coding: utf-8 -*-
"""AI 上游 HTTP 响应读取与 SSE 行解码（自 app.blueprints.ai 拆分）。"""
import json as _json
import re
import time


# ── AI 上游响应上限（学生可自填地址，视上游为不可信）──
# requests 的 timeout 只限制连接/单次读；恶意上游可返回超大 JSON 或
# 每 <timeout 吐 1 字节长期占用 Waitress 线程。统一限制单次 JSON 响应
# 2MB、流式正文 200 万字符，并在读取循环里检查绝对 deadline。
_AI_MAX_JSON_BYTES = 2 * 1024 * 1024
_AI_MAX_STREAM_CHARS = 2_000_000
# 生图接口的 b64 图片会撑大 JSON，单独给 32MB 上限；单张图片落盘上限 20MB
_AI_IMAGE_MAX_JSON_BYTES = 32 * 1024 * 1024
_AI_IMAGE_MAX_FILE_BYTES = 20 * 1024 * 1024


def _read_limited_json(resp, timeout, max_bytes=None):
    """读取上游 JSON 响应：累计字节 ≤ max_bytes（默认 2MB），总时长 ≤ timeout 秒。"""
    max_bytes = max_bytes or _AI_MAX_JSON_BYTES
    deadline = time.monotonic() + max(1, timeout or 1)
    buf = bytearray()
    for chunk in resp.iter_content(chunk_size=16384):
        if time.monotonic() > deadline:
            raise TimeoutError('AI 响应读取超时')
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ValueError('AI 响应超过大小限制')
    # 上游常只写 application/json / text/event-stream 而不带 charset；
    # requests 对 text/* 会误猜 ISO-8859-1，导致中文 JSON 变乱码。
    # 有显式 charset 才采用，否则固定 UTF-8。
    headers = getattr(resp, 'headers', None) or {}
    ctype = (headers.get('Content-Type') or '').lower()
    m = re.search(r'charset=([A-Za-z0-9._-]+)', ctype)
    encoding = m.group(1) if m else 'utf-8'
    return _json.loads(bytes(buf).decode(encoding, errors='replace'))

def _iter_ai_lines(resp):
    """逐行读取上游 SSE，显式按 UTF-8 解码。

    requests 对 ``text/event-stream``（无 charset）会按 ISO-8859-1 猜测，
    中文流式内容会整段变成乱码；SSE 规范固定 UTF-8，这里优先 UTF-8，
    仅在上游确实返回非 UTF-8 字节时回退到响应头声明的编码。
    """
    fallback = getattr(resp, 'encoding', None) or 'utf-8'
    for raw in resp.iter_lines(decode_unicode=False):
        if not raw:
            continue
        if isinstance(raw, str):
            # 测试桩/自定义 transport 可能忽略 decode_unicode=False
            yield raw
            continue
        try:
            yield raw.decode('utf-8')
        except UnicodeDecodeError:
            yield raw.decode(fallback, errors='replace')
