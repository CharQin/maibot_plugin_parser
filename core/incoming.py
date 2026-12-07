"""Read only the actual incoming text/card, never image captions or quoted context by accident."""

import re
from dataclasses import dataclass

from .utils import extract_json_url, first_url

_MEDIA_REF_RE = re.compile(r"(?:^|\s)(?:BV[0-9A-Za-z]{10}|av\d{1,12})(?:\s|$)", re.I)


@dataclass(frozen=True)
class Incoming:
    stream: str
    bot_id: str
    text: str
    message_id: str = ""
    message_time: int = 0
    is_group: bool = False


def incoming(message: dict, *, require_at: bool, read_reply: bool) -> Incoming | None:
    stream = str(message.get("session_id") or "")
    if not stream or message.get("is_notify") or message.get("is_command"):
        return None
    info = message.get("message_info") or {}
    extra = info.get("additional_config") or {}
    bot_id = str(extra.get("self_id") or message.get("account_id") or "")
    if bot_id and str((info.get("user_info") or {}).get("user_id")) == bot_id:
        return None
    texts, mentions, cards = [], set(), []
    quoted = ""
    for seg in message.get("raw_message") or []:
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
        elif read_reply and kind == "reply" and isinstance(data, dict):
            quoted = data.get("target_message_content") or ""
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
    )
