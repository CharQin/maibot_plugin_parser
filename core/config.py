"""Runtime paths and per-session state. MaiBot owns config.toml; commands never rewrite it."""

import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from ..settings import Settings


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
        self.proxy = self.proxy or None
        self.timezone = ZoneInfo(settings.general.timezone)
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
        self.disabled = (
            set(json.loads(self.state_file.read_text(encoding="utf-8")))
            if self.state_file.exists()
            else set()
        )

    def allows(self, stream: str) -> bool:
        return bool(
            stream
            and stream not in self.disabled
            and stream not in self.blacklist
            and (not self.whitelist or stream in self.whitelist)
        )

    def set_session_enabled(self, stream: str, enabled: bool) -> None:
        updated = self.disabled - {stream} if enabled else self.disabled | {stream}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(sorted(updated), ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(self.state_file)
        self.disabled = updated
