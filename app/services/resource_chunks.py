# -*- coding: utf-8 -*-
"""分块上传纯工具：分块合并、完成标记、陈旧任务清理与任务互斥锁。

自 app.blueprints.resources 拆分；resources 继续导入这些名称保持兼容。
"""
import filecmp
import json as _json
import logging
import os
import shutil
import threading
import time

from flask import request, session

from app.utils import secure_filename_with_unicode


_CHUNK_MERGE_LOG = logging.getLogger(__name__)


def _chunk_upload_scope():
    """分块上传任务命名空间：管理员与各教师互相隔离，防跨账号窥探/删除。"""
    if session.get('is_admin'):
        return 'admin'
    tid = session.get('teacher_id')
    return f't{tid}' if tid else 'anon'


def _scoped_upload_id(upload_id):
    safe = secure_filename_with_unicode(upload_id or '')
    if not safe:
        return ''
    return f'{_chunk_upload_scope()}__{safe}'


def _chunk_task_total_bytes(tmp_dir):
    """任务已接收分块总字节（优先 .size 元数据，缺失时扫描分块文件）。"""
    meta = os.path.join(tmp_dir, '.size')
    try:
        with open(meta, encoding='utf-8') as f:
            return max(0, int(f.read().strip() or 0))
    except (OSError, ValueError):
        total = 0
        try:
            for name in os.listdir(tmp_dir):
                if name.isdigit():
                    try:
                        total += os.path.getsize(os.path.join(tmp_dir, name))
                    except OSError:
                        pass
        except OSError:
            pass
        return total


def _write_chunk_task_total(tmp_dir, total):
    try:
        tmp = os.path.join(tmp_dir, '.size.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(str(max(0, int(total))))
        os.replace(tmp, os.path.join(tmp_dir, '.size'))
    except OSError:
        pass


def _chunk_owner_usage(chunks_root):
    """当前上传者名下全部分块任务占用总字节（用于配额检查）。"""
    prefix = _chunk_upload_scope() + '__'
    total = 0
    try:
        for name in os.listdir(chunks_root):
            if not name.startswith(prefix):
                continue
            task_root = os.path.join(chunks_root, name)
            if not os.path.isdir(task_root):
                continue
            try:
                entries = os.listdir(task_root)
            except OSError:
                continue
            for entry in entries:
                sub_dir = os.path.join(task_root, entry)
                if os.path.isdir(sub_dir):
                    total += _chunk_task_total_bytes(sub_dir)
    except OSError:
        pass
    return total


def _incoming_chunk_size(chunk):
    """当前分块字节数（FileStorage 流可 seek；退化时用请求体长度估算）。"""
    try:
        chunk.stream.seek(0, os.SEEK_END)
        size = chunk.stream.tell()
        chunk.stream.seek(0)
        return max(0, int(size))
    except Exception:
        return max(0, int(request.content_length or 0))


def _chunk_done_meta_path(chunks_root, safe_upload_id, tmp_name):
    """分块任务完成标记（与临时分块目录同级，合并后 tmp_dir 删除也不受影响）。"""
    return os.path.join(chunks_root, safe_upload_id, tmp_name + '.done')


def _write_chunk_done_meta(path, rel_path, size):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            _json.dump({'filename': rel_path, 'size': size,
                        'created': time.time()}, f, ensure_ascii=False)
    except OSError:
        _CHUNK_MERGE_LOG.warning('写入分块完成标记失败: %s', path, exc_info=True)


def _read_chunk_done_meta(path):
    try:
        with open(path, encoding='utf-8') as f:
            meta = _json.load(f)
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


_CHUNK_CLEANUP_LAST = [0.0]
_CHUNK_CLEANUP_LOCK = threading.Lock()


def _cleanup_stale_chunk_tasks(chunks_root, max_age=24 * 3600,
                               interval=3600):
    """全局清理超时的分块任务目录与完成标记（每小时最多扫描一次）。

    完成标记（.done）在合并成功后保留 24h 供客户端重试识别；若只在
    同一 upload_id 的请求里清理，再未上传的文件会永久残留小目录。
    """
    now = time.time()
    with _CHUNK_CLEANUP_LOCK:
        if now - _CHUNK_CLEANUP_LAST[0] < interval:
            return
        _CHUNK_CLEANUP_LAST[0] = now
    try:
        for entry in os.listdir(chunks_root):
            entry_path = os.path.join(chunks_root, entry)
            if not os.path.isdir(entry_path):
                continue
            try:
                if now - os.path.getmtime(entry_path) > max_age:
                    shutil.rmtree(entry_path, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


def _merge_chunks_to_file(tmp_dir, dest_path, total_chunks, merge_flag,
                          part_path=None):
    """把分块顺序合并到目标文件（先写 .part 再原子替换）。

    目标已存在时：内容相同则保留原文件（重复重试幂等）；内容不同则覆盖
    （同一资源目录同一相对路径视为同一文件），不再生成「名称 (1)」重复
    文件——旧逻辑在「合并成功但前端超时重试」时会悄悄留下重复文件。
    part_path 按上传任务区分（含 tmp_name），避免同一目标并发合并时
    两路写同一个 .part 文件。
    """
    tmp_out = part_path or (dest_path + '.part')
    with open(tmp_out, 'wb') as outf:
        for i in range(total_chunks):
            chunk_path = os.path.join(tmp_dir, str(i))
            with open(chunk_path, 'rb') as inf:
                # 流式复制：50GB 级文件合并时不整块驻留内存
                shutil.copyfileobj(inf, outf, 1024 * 1024)
            try:
                os.utime(merge_flag, None)
            except OSError:
                pass
    if os.path.exists(dest_path):
        try:
            same = (os.path.getsize(dest_path) == os.path.getsize(tmp_out)
                    and filecmp.cmp(tmp_out, dest_path, shallow=False))
        except OSError:
            same = False
        if same:
            os.remove(tmp_out)
            return
    os.replace(tmp_out, dest_path)


def _stale_merging_flag(flag_path, max_age=600):
    """合并标记是否陈旧（进程崩溃残留）：按 mtime 判龄，超时视为可移除。"""
    try:
        return time.time() - os.path.getmtime(flag_path) > max_age
    except OSError:
        return False


_CHUNK_TASK_LOCK_MAX_AGE = 30  # 秒：进程崩溃残留的锁文件按龄回收


def _acquire_chunk_task_lock(lock_path, wait_seconds=5.0):
    """获取同一上传任务目录内的短临界区互斥锁（O_EXCL 锁文件）。

    保护「检查 .merging → 写入分块 → 判定全部分块到齐 → 原子创建 .merging」
    这一串动作：此前检查与 chunk.save 非原子，并发到达的重复末块可能在
    合并方读取分块时覆盖同名分块文件，导致合并产物损坏。
    成功返回 fd，超时/异常返回 None。
    """
    deadline = time.time() + wait_seconds
    while True:
        try:
            if os.path.exists(lock_path):
                try:
                    if time.time() - os.path.getmtime(lock_path) > _CHUNK_TASK_LOCK_MAX_AGE:
                        os.remove(lock_path)
                except OSError:
                    pass
            return os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() >= deadline:
                return None
            time.sleep(0.02)
        except OSError:
            return None


def _release_chunk_task_lock(lock_path, fd):
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        os.remove(lock_path)
    except OSError:
        pass


