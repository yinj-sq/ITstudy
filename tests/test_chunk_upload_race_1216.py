# -*- coding: utf-8 -*-
"""分块上传并发安全回归（2026-12-16）。

- 同一上传任务的「检查 .merging → 写块 → 判定到齐 → 抢占合并权」由
  O_EXCL 锁文件串行化，并发重复末块不会在合并读取分块时覆盖分块文件；
- 并发重复末块请求全部得到 200/409（无 500），最终合并文件内容完整；
- 合并校验失败/异常时清理 .merging 标记；
- 锁文件超时（陈旧 30s）自动回收。
"""
import io
import threading
import time
import uuid

import pytest

from app import create_app

CSRF = 'chunk-race-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture
def upload_env(app, tmp_path, monkeypatch):
    from app.blueprints import resources
    monkeypatch.setattr(resources, '_BASE', str(tmp_path))
    return tmp_path


def _client(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(is_admin=True, csrf_token=CSRF)
    return c


def _chunk(client, index, total, data, *, filename='big.bin', title='并发上传',
           upload_id='race-1', subfolder=''):
    return client.post('/admin/resources/chunk_upload', data={
        'chunk': (io.BytesIO(data), 'blob'),
        'chunk_index': str(index), 'total_chunks': str(total),
        'filename': filename, 'title': title,
        'upload_id': upload_id, 'subfolder': subfolder,
    }, headers={'X-CSRFToken': CSRF})


def test_concurrent_duplicate_last_chunk_keeps_merge_intact(app, upload_env):
    root = upload_env
    title = f'并发上传_{uuid.uuid4().hex[:6]}'
    c0 = _client(app)
    first = _chunk(c0, 0, 2, b'AAAA-chunk0-', title=title, upload_id='race-a')
    assert first.status_code == 200 and first.json['is_complete'] is False

    n = 4
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        client = _client(app)
        barrier.wait(timeout=10)
        try:
            resp = _chunk(client, 1, 2, b'CCCC-chunk1-tail', title=title,
                          upload_id='race-a')
            results[i] = (resp.status_code, resp.get_json() or {})
        except Exception as exc:  # noqa: BLE001 — 收集线程异常供断言
            results[i] = ('EXC', str(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    for i, r in enumerate(results):
        assert isinstance(r, tuple) and r[0] in (200, 409), \
            f'线程{i} 响应异常: {r}'
    assert any(r[0] == 200 and r[1].get('is_complete') for r in results), \
        f'没有任何请求完成合并: {results}'
    target = root / 'static' / 'uploads' / title / 'big.bin'
    assert target.is_file(), '合并目标文件不存在'
    assert target.read_bytes() == b'AAAA-chunk0-CCCC-chunk1-tail'
    leftovers = list((root / 'static' / 'uploads').rglob('*.part.*'))
    assert not leftovers, f'残留临时文件: {leftovers}'


def test_merge_failure_cleans_merging_flag(app, tmp_path, monkeypatch):
    from app.blueprints import resources
    monkeypatch.setattr(resources, '_BASE', str(tmp_path))
    chunks_root = tmp_path / 'static' / 'chunks'
    tmp_dir = chunks_root / 'up1' / 'tmpname'
    tmp_dir.mkdir(parents=True)
    (tmp_dir / '0').write_bytes(b'data')
    merge_flag = tmp_dir / '.merging'
    merge_flag.write_text('')
    # 可执行扩展名在合并完成函数内被拒绝 → 提前返回且必须清理 .merging
    with app.test_request_context('/'):
        from flask import session as flask_session
        flask_session['is_admin'] = True
        resp = resources._complete_chunk_merge(
            str(tmp_dir), str(chunks_root), 'tmpname', str(merge_flag),
            'up1', '测试标题', '', 'payload.exe', 1)
        status = resp[1] if isinstance(resp, tuple) else resp.status_code
        resp_obj = resp[0] if isinstance(resp, tuple) else resp
        body = resp_obj.get_json()
    assert status == 400
    assert body['success'] is False
    assert not merge_flag.exists(), '校验失败后 .merging 标记未清理'


def test_chunk_task_lock_waits_for_holder_and_recovers_stale(tmp_path):
    from app.blueprints import resources
    lock = tmp_path / '.chunklock'
    fd = resources._acquire_chunk_task_lock(str(lock))
    assert fd is not None

    def holder():
        time.sleep(0.25)
        resources._release_chunk_task_lock(str(lock), fd)

    t = threading.Thread(target=holder)
    t.start()
    start = time.time()
    fd2 = resources._acquire_chunk_task_lock(str(lock), wait_seconds=3)
    elapsed = time.time() - start
    t.join()
    assert fd2 is not None and elapsed >= 0.2, '未等待锁持有者释放就拿到锁'
    resources._release_chunk_task_lock(str(lock), fd2)
    assert not lock.exists()

    # 陈旧锁（mtime 超过 30s）应被回收
    lock.write_text('')
    old = time.time() - 120
    import os
    os.utime(lock, (old, old))
    fd3 = resources._acquire_chunk_task_lock(str(lock), wait_seconds=0.5)
    assert fd3 is not None
    resources._release_chunk_task_lock(str(lock), fd3)
