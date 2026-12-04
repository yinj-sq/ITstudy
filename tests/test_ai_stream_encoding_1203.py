# -*- coding: utf-8 -*-
"""AI 上游中文解码回归（2026-12-03）。

OpenAI 兼容服务的 SSE 常返回 ``Content-Type: text/event-stream`` 不带
charset，requests 会按 ISO-8859-1 猜测；此前 ``iter_lines(decode_unicode=True)``
直接把中文流变成乱码。这里守住显式 UTF-8 解码路径。
"""
from app.blueprints.ai import _iter_ai_lines


class _FakeSseResponse:
    # requests 对无 charset 的 text/event-stream 就是这个值
    encoding = 'ISO-8859-1'

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=False):
        assert decode_unicode is False
        return list(self._lines)


def test_sse_lines_decode_utf8_despite_iso_guess():
    lines = [
        'data: {"choices":[{"delta":{"content":"你好，世界"}}]}'.encode('utf-8'),
        b'',
        b'data: [DONE]',
    ]
    got = list(_iter_ai_lines(_FakeSseResponse(lines)))
    assert got == [
        'data: {"choices":[{"delta":{"content":"你好，世界"}}]}',
        'data: [DONE]',
    ]
    assert '你好，世界' in got[0]
    assert '�' not in got[0]


def test_sse_lines_fallback_to_declared_encoding_on_invalid_utf8():
    resp = _FakeSseResponse(['中文'.encode('gbk')])
    resp.encoding = 'gbk'
    assert list(_iter_ai_lines(resp)) == ['中文']
