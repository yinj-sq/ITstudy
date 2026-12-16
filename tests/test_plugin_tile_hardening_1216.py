# -*- coding: utf-8 -*-
"""插件地理瓦片代理加固回归（2026-12-16）。

- 仅允许 http(s) 且主机命中白名单；3xx 重定向拒绝跟随（防开放重定向 SSRF）；
- 响应体读取上限 5MB，超限拒绝；
- 失败缓存键改为 URL 哈希且有界（≤512 条），不会因海量不同 URL 无限增长；
- 缓存查找按扩展名探测，不再每次 listdir；
- 转换结果缓存加锁，多线程并发读不再触发字典迭代异常。
"""
import threading

from app.services import intro_plugins as ip


class _FakeResp:
    def __init__(self, body, ctype):
        self.headers = {'Content-Type': ctype}
        self._body = body

    def read(self, n=-1):
        if n is not None and n >= 0:
            return self._body[:n]
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, body=None, ctype='image/png', raises=False):
        self.body = body or b''
        self.ctype = ctype
        self.raises = raises

    def open(self, req, timeout=None):
        if self.raises:
            raise OSError('simulated fetch failure')
        return _FakeResp(self.body, self.ctype)


def _reset_tile_state():
    with ip._tile_lock:
        ip._tile_fetch_failed.clear()


def test_host_ok_only_http_s_and_allowlist():
    assert ip._host_ok('https://tile.openstreetmap.org/1/2/3.png',
                       ['openstreetmap.org']) is True
    assert ip._host_ok('http://openstreetmap.org/x.png',
                       ['openstreetmap.org']) is True
    assert ip._host_ok('ftp://openstreetmap.org/x.png',
                       ['openstreetmap.org']) is False
    assert ip._host_ok('file:///openstreetmap.org/x.png',
                       ['openstreetmap.org']) is False
    assert ip._host_ok('https://evil.example/x.png',
                       ['openstreetmap.org']) is False


def test_redirect_handler_refuses_redirects():
    h = ip._NoRedirectHandler()
    assert h.redirect_request(None, None, 302, 'Found', {}, 'http://127.0.0.1/') is None
    assert h.redirect_request(None, None, 301, 'Moved', {}, 'http://169.254.169.254/') is None


def test_fetch_tile_rejects_oversize_and_hashes_failed_key(monkeypatch):
    _reset_tile_state()
    url = 'https://tile.openstreetmap.org/1/2/3.png'
    big = b'\x89PNG\r\n\x1a\n' + b'x' * (ip._TILE_MAX_BYTES + 10)
    monkeypatch.setattr(ip, '_tile_opener', _FakeOpener(body=big))
    try:
        body, ext = ip._fetch_tile(url, timeout=2, retry_after=600)
        assert (body, ext) == (None, None), '超限瓦片应被拒绝'
        with ip._tile_lock:
            assert url not in ip._tile_fetch_failed, '失败缓存键不得为完整 URL'
            assert ip._fnv(url) in ip._tile_fetch_failed
    finally:
        _reset_tile_state()


def test_fetch_tile_valid_png_returned(monkeypatch):
    _reset_tile_state()
    url = 'https://tile.openstreetmap.org/4/5/6.png'
    good = b'\x89PNG\r\n\x1a\n' + b'y' * 120
    monkeypatch.setattr(ip, '_tile_opener', _FakeOpener(body=good,
                                                        ctype='image/png'))
    try:
        body, ext = ip._fetch_tile(url, timeout=2, retry_after=600)
        assert body == good and ext == '.png'
        with ip._tile_lock:
            assert ip._fnv(url) not in ip._tile_fetch_failed
    finally:
        _reset_tile_state()


def test_failed_tile_cache_is_bounded(monkeypatch):
    _reset_tile_state()
    monkeypatch.setattr(ip, '_tile_opener', _FakeOpener(raises=True))
    try:
        for i in range(ip._TILE_FAILED_MAX + 120):
            ip._fetch_tile(f'https://tile.openstreetmap.org/{i}/0/0.png',
                           timeout=1, retry_after=600)
        with ip._tile_lock:
            assert 0 < len(ip._tile_fetch_failed) <= ip._TILE_FAILED_MAX
            for k in ip._tile_fetch_failed:
                assert len(k) == 8 and '/' not in k
    finally:
        _reset_tile_state()


def test_find_tile_probes_extensions_without_listdir(tmp_path):
    (tmp_path / 'abcdef01.png').write_bytes(b'x')
    hit = ip._find_tile(str(tmp_path), 'abcdef01')
    assert hit and hit.endswith('abcdef01.png')
    # 非法 key（路径穿越/超长）一律拒绝
    assert ip._find_tile(str(tmp_path), '../abcdef01') is None
    assert ip._find_tile(str(tmp_path), 'a' * 100) is None
    assert ip._find_tile(str(tmp_path), 'no-such-key') is None


def test_transform_cache_thread_safe(tmp_path):
    f = tmp_path / 'page.html'
    f.write_text('<html><body>hello</body></html>', encoding='utf-8')
    ip.clear_transform_cache()
    errors = []

    def worker():
        try:
            for _ in range(40):
                data = ip._read_transformed(str(f), 'tag', lambda s: s + '!')
                assert data == '<html><body>hello</body></html>!'
        except Exception as exc:  # noqa: BLE001 — 收集线程异常供断言
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors, f'并发转换缓存异常: {errors}'
    ip.clear_transform_cache()
