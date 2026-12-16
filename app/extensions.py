from flask_sqlalchemy import SQLAlchemy
from flask_caching import Cache
from flask_migrate import Migrate
import logging
import time


class ResilientCache(Cache):
    """缓存异常降级：Redis 等共享后端运行期断连时回退进程内 SimpleCache。

    单进程默认 SimpleCache 不会触发降级；启用 Redis 后若网络抖动/Redis 重启，
    原本所有 cache.get/set 都会抛 ConnectionError 导致页面 500/503。
    降级只保证课堂不中断（回退本地短缓存），并限频记录 warning 便于运维排查。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._fallback_cache = None
        self._last_warn = 0.0

    def _fallback(self):
        if self._fallback_cache is None:
            from cachelib import SimpleCache
            self._fallback_cache = SimpleCache(
                threshold=20000, default_timeout=300)
        return self._fallback_cache

    def _warn(self, method, exc):
        now = time.time()
        if now - self._last_warn > 60:
            self._last_warn = now
            logging.getLogger(__name__).warning(
                '缓存后端异常，已临时降级为进程内缓存（%s: %s）', method, exc)

    def _safe(self, method, *args, **kwargs):
        try:
            return getattr(super(), method)(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — 缓存失败不应中断业务
            self._warn(method, exc)
            return getattr(self._fallback(), method)(*args, **kwargs)

    def get(self, *args, **kwargs):
        return self._safe('get', *args, **kwargs)

    def set(self, *args, **kwargs):
        return self._safe('set', *args, **kwargs)

    def add(self, *args, **kwargs):
        return self._safe('add', *args, **kwargs)

    def delete(self, *args, **kwargs):
        return self._safe('delete', *args, **kwargs)

    def delete_many(self, *args, **kwargs):
        return self._safe('delete_many', *args, **kwargs)

    def get_many(self, *args, **kwargs):
        return self._safe('get_many', *args, **kwargs)

    def set_many(self, *args, **kwargs):
        return self._safe('set_many', *args, **kwargs)

    def pop(self, *args, **kwargs):
        return self._safe('pop', *args, **kwargs)

    def clear(self, *args, **kwargs):
        try:
            result = super().clear(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self._warn('clear', exc)
            result = None
        if self._fallback_cache is not None:
            try:
                self._fallback_cache.clear()
            except Exception:
                pass
        return result


db = SQLAlchemy()
cache = ResilientCache()
migrate = Migrate()
