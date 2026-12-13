"""Runtime paths and per-session state. MaiBot owns config.toml; commands never rewrite it."""

import json
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..settings import Settings
from .log import logger


class ParserItem(SimpleNamespace):
    name: str
    cookies: str
    use_proxy: bool


class PluginConfig:
    emoji_cdn = (
        "https://cdn.jsdelivr.net/npm/emoji-datasource-facebook@14.0.0/img/facebook/64/"
    )
    emoji_style = "FACEBOOK"

    def __init__(self, settings: Settings, data_dir: Path):
        self.__dict__.update(settings.general.model_dump())
        self.admins = [
            item.strip()
            for item in (getattr(self, "admins", None) or [])
            if isinstance(item, str) and item.strip()
        ]
        self.proxy = self.proxy or None
        try:
            self.timezone = ZoneInfo(settings.general.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            logger.warning(
                "无效时区 %s，已回退到 Asia/Shanghai",
                settings.general.timezone,
            )
            self.timezone = ZoneInfo("Asia/Shanghai")
        self.max_duration = self.source_max_minute * 60
        self.max_size = self.source_max_size * 1024 * 1024
        self.data_dir = Path(data_dir)
        self.cache_dir = self.data_dir / "cache"
        self.cookie_dir = self.data_dir / "cookies"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        platforms = settings.model_dump(exclude={"general", "plugin"})
        self.parser = SimpleNamespace(
            **{k: ParserItem(name=k, **v) for k, v in platforms.items()}
        )
        self.enabled_platforms = {k for k, v in platforms.items() if v["enable"]}
        self.state_file = self.data_dir / "disabled_sessions.json"
        self._state_lock = Lock()
        self.disabled = self._load_disabled_sessions()

    def allows(self, stream: str) -> bool:
        return bool(
            stream
            and stream not in self.disabled
            and stream not in self.blacklist
            and (not self.whitelist or stream in self.whitelist)
        )

    def _load_disabled_sessions(self) -> set[str]:
        if not self.state_file.exists():
            return set()
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("会话开关状态文件损坏，已重置：%s", type(exc).__name__)
            return set()
        if not isinstance(raw, list):
            logger.warning("会话开关状态文件格式错误，已重置")
            return set()
        return {item for item in raw if isinstance(item, str) and item}

    def set_session_enabled(self, stream: str, enabled: bool) -> None:
        with self._state_lock:
            updated = self.disabled - {stream} if enabled else self.disabled | {stream}
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(sorted(updated), ensure_ascii=False), encoding="utf-8"
            )
            tmp.replace(self.state_file)
            self.disabled = updated
