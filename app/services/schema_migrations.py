# -*- coding: utf-8 -*-
"""统一数据库结构迁移入口。

启动时优先执行 Alembic 迁移链（migrations/ 单一真相源）；旧库/异常环境
（如缺少 Alembic 运行条件）自动回退 create_all()，随后仍执行幂等的手写
数据迁移 migrate_db()（数据修正/回填/旧列兼容）与索引补全，避免历史部署
因跳过某条 DDL 而缺列。
"""
import os
import threading

_DONE_URLS = set()
_LOCK = threading.Lock()
_PG_ADVISORY_LOCK_KEY = 5278453559210329


def migrations_dir(app):
    return os.path.abspath(os.path.join(app.root_path, '..', 'migrations'))


def _acquire_migration_lock(db):
    """PostgreSQL 跨进程 advisory lock：多进程/多实例同时首启只跑一轮迁移。"""
    if db.engine.dialect.name != 'postgresql':
        return None
    conn = None
    try:
        from sqlalchemy import text
        conn = db.engine.connect()
        conn.execute(text('SELECT pg_advisory_lock(:k)'),
                     {'k': _PG_ADVISORY_LOCK_KEY})
        return conn
    except Exception:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        return None


def _release_migration_lock(conn):
    if conn is None:
        return
    try:
        from sqlalchemy import text
        conn.execute(text('SELECT pg_advisory_unlock(:k)'),
                     {'k': _PG_ADVISORY_LOCK_KEY})
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


def ensure_schema(app):
    """在 app_context 内执行结构迁移与数据迁移；返回使用的引擎标记。"""
    from app.extensions import db
    db_url = str(app.config.get('SQLALCHEMY_DATABASE_URI') or '')
    engine_used = 'alembic'
    with _LOCK:
        already = db_url in _DONE_URLS
    lock_conn = None
    if not already:
        lock_conn = _acquire_migration_lock(db)
        # 拿到跨进程锁后重查已完成集合：另一进程可能刚完成迁移
        with _LOCK:
            already = db_url in _DONE_URLS
    try:
        if not already:
            try:
                from flask_migrate import stamp as alembic_stamp
                from flask_migrate import upgrade as alembic_upgrade
                from sqlalchemy import inspect as sa_inspect
                inspector = sa_inspect(db.engine)
                tables = set(inspector.get_table_names())
                if tables and 'alembic_version' not in tables:
                    # 历史部署由 create_all + migrate_db 建库，没有 Alembic 版本表：
                    # 先 create_all 补建缺失新表，再标记当前 head，后续由
                    # migrate_db 幂等补齐历史列级 DDL
                    db.create_all()
                    alembic_stamp(directory=migrations_dir(app), revision='head')
                    engine_used = 'create_all'
                else:
                    alembic_upgrade(directory=migrations_dir(app), revision='head')
                    # 兜底：旧版本若曾仅被 stamp 到 head 或迁移断链，补建缺失表；
                    # create_all 只建不存在的表，不改动已有表结构
                    db.create_all()
                    engine_used = 'alembic'
            except Exception:
                db.session.rollback()
                app.logger.warning(
                    'Alembic 迁移失败，回退 create_all + migrate_db（不阻断启动）',
                    exc_info=True)
                db.create_all()
                engine_used = 'create_all'
        from app.models import (migrate_db, migrate_ai_credentials,
                                create_db_indexes)
        migrate_db()
        migrated_credentials = migrate_ai_credentials()
        if migrated_credentials:
            app.logger.info('已加密迁移 %d 条 AI API Key', migrated_credentials)
        create_db_indexes()
        if not already:
            with _LOCK:
                _DONE_URLS.add(db_url)
        app.config['SCHEMA_ENGINE'] = engine_used
        return engine_used
    finally:
        _release_migration_lock(lock_conn)
