"""Read only the actual incoming text/card, never image captions or quoted context by accident."""

import re
from dataclasses import dataclass
from typing import Any

from .utils import extract_json_url, first_url

_MEDIA_REF_RE = re.compile(r"(?:^|\s)(?:BV[0-9A-Za-z]{10}|av\d{1,12})(?:\s|$)", re.I)


def detect_adapter_mode(
    platform: str = "",
    additional_config: dict[str, Any] | None = None,
    *,
    stream_id: str = "",
) -> str:
    """根据入站平台与扩展元数据自动推断适配模式。"""
    extra = additional_config if isinstance(additional_config, dict) else {}
    if any(str(k).startswith("qq_official_") for k in extra):
        return "qq_official"

    plat = str(platform or "").strip().lower()
    if plat == "telegram":
        return "telegram"
    if plat == "weixin_clawbot":
        return "weixin_clawbot"
    if plat in {"qq_official", "qqbot"}:
        return "qq_official"
    if plat in {"qq", "onebot", "napcat", "snowluma"}:
        return "napcat"

    sid = str(stream_id or "").strip().lower()
    if sid.startswith("telegram"):
        return "telegram"
    if sid.startswith("weixin_clawbot"):
        return "weixin_clawbot"
    if sid.startswith("qq_official"):
        return "qq_official"
    if sid.startswith("qq_"):
        return "napcat"
    return "basic"


@dataclass(frozen=True)
class Incoming:
    stream: str
    bot_id: str
    text: str
    message_id: str = ""
    message_time: int = 0
    is_group: bool = False
    platform: str = ""
    adapter_mode: str = "basic"


def _collect_segments(
    raw_segments: list[Any],
    texts: list[str],
    mentions: set[str],
    cards: list[Any],
    *,
    read_reply: bool,
    depth: int = 0,
) -> str:
    quoted = ""
    if depth > 4:
        return quoted
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        kind, data = seg.get("type"), seg.get("data")
        if kind == "text" and isinstance(data, str):
            texts.append(data)
            mentions.update(re.findall(r"<@!?([^>\s]+)>", data))
        elif kind == "at" and isinstance(data, dict) and data.get("target_user_id"):
            mentions.add(str(data["target_user_id"]))
        elif kind in {"dict", "json"}:
            if isinstance(data, dict) and data.get("type") == "json":
                data = data.get("data")
            if isinstance(data, dict) and "meta" not in data and "data" in data:
                data = data["data"]
            cards.append(data)
        elif kind == "forward" and isinstance(data, list):
            # Telegram 等适配器把用户转发的消息包装在 forward 段内。
            for node in data:
                if isinstance(node, dict) and isinstance(node.get("content"), list):
                    nested_quoted = _collect_segments(
                        node["content"],
                        texts,
                        mentions,
                        cards,
                        read_reply=False,
                        depth=depth + 1,
                    )
                    if not quoted and nested_quoted:
                        quoted = nested_quoted
        elif read_reply and kind == "reply" and isinstance(data, dict):
            quoted = data.get("target_message_content") or ""
    return quoted


def incoming(message: dict, *, require_at: bool, read_reply: bool) -> Incoming | None:
    stream = str(message.get("session_id") or "")
    if not stream or message.get("is_notify") or message.get("is_command"):
        return None
    info = message.get("message_info") or {}
    extra = info.get("additional_config") or {}
    platform = str(message.get("platform") or "").strip()
    adapter_mode = detect_adapter_mode(platform, extra, stream_id=stream)
    bot_id = str(extra.get("self_id") or message.get("account_id") or "")
    if bot_id and str((info.get("user_info") or {}).get("user_id")) == bot_id:
        return None
    texts, mentions, cards = [], set(), []
    quoted = _collect_segments(
        message.get("raw_message") or [],
        texts,
        mentions,
        cards,
        read_reply=read_reply,
    )
    at_self = bool(message.get("is_at") or bot_id in mentions)
    if (mentions and not at_self) or (
        require_at and info.get("group_info") and not at_self
    ):
        return None
    cards.extend(
        c.get("payload")
        for c in extra.get("platform_card_payloads", [])
        if isinstance(c, dict)
    )
    text = next((url for c in cards if (url := extract_json_url(c))), "".join(texts))
    if not message.get("raw_message"):
        text = (
            text
            or message.get("plain_text")
            or message.get("processed_plain_text")
            or ""
        )
    if quoted and isinstance(quoted, str):
        quoted = quoted.strip()
        quoted_url = extract_json_url(quoted) or first_url(quoted)
        current_has_media = bool(first_url(text) or _MEDIA_REF_RE.search(text))
        if quoted_url and not current_has_media:
            text = quoted_url
        elif not text and quoted:
            text = quoted
    text = text.strip()
    if not text:
        return None
    try:
        message_time = int(float(message.get("timestamp") or 0))
    except (TypeError, ValueError, OverflowError):
        message_time = 0
    return Incoming(
        stream,
        bot_id,
        text,
        message_id=str(message.get("message_id") or "").strip(),
        message_time=message_time,
        is_group=bool(info.get("group_info")),
        platform=platform,
        adapter_mode=adapter_mode,
    )
