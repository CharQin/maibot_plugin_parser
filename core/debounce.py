"""Session and resource level debouncing."""

import time

from .config import PluginConfig


class Debouncer:
    """会话级防抖器，支持链接和资源指纹。"""

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.interval = self.cfg.debounce_interval
        self._cache: dict[tuple[str, str], float] = {}

    def _hit(self, session: str, key: str) -> bool:
        if self.interval <= 0:
            return False

        now = time.monotonic()
        expire = now - self.interval
        # dict 保持插入顺序，从最旧记录开始清理即可，避免无活动会话永久占用内存。
        while self._cache:
            old_key = next(iter(self._cache))
            if self._cache[old_key] >= expire:
                break
            self._cache.pop(old_key, None)

        composite_key = (session, key)
        if composite_key in self._cache:
            return True
        self._cache[composite_key] = now
        return False

    def hit_link(self, session: str, link: str) -> bool:
        """基于链接的防抖。"""

        return self._hit(session, f"link:{link}")

    def hit_resource(self, session: str, resource_id: str) -> bool:
        """基于资源指纹的防抖。"""

        return self._hit(session, f"res:{resource_id}")
