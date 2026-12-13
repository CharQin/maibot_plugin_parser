"""NapCat emoji-like arbitration for multi-bot link parsing."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .log import logger

ApiCall = Callable[..., Awaitable[Any]]
_SET_API = "adapter.napcat.message.set_msg_emoji_like"
_FETCH_API = "adapter.napcat.message.fetch_emoji_like"
_FETCH_FALLBACK_API = "adapter.napcat.message.get_emoji_likes"


@dataclass(frozen=True, slots=True)
class ReactionContext:
    """Minimum event data required by the emoji arbitration protocol."""

    message_id: int
    message_time: int
    self_id: int


class EmojiLikeArbiter:
    """Restore the upstream 289/124 NapCat reaction arbitration."""

    _CLAIM_EMOJI_ID = 289
    _FEEDBACK_EMOJI_ID = 124
    _WAIT_SEC = 1.0
    _FEEDBACK_WAIT_SEC = 0.7
    _TIME_SLICE = 60

    def __init__(self, api_call: ApiCall):
        self._api_call = api_call

    async def compete(self, ctx: ReactionContext) -> bool:
        """Return whether this bot should parse the message.

        Fail-open is intentional: an unavailable reaction API must not disable
        normal parsing. API failures only mean that no arbitration mark is sent.
        """

        try:
            users = await self._fetch_users(ctx.message_id, self._CLAIM_EMOJI_ID)
            if users:
                return False

            await self._set_like(ctx.message_id, self._CLAIM_EMOJI_ID)
            await asyncio.sleep(self._WAIT_SEC)

            users = await self._fetch_users(ctx.message_id, self._CLAIM_EMOJI_ID)
            if not users:
                return True

            order = self._decide_order(users, ctx.message_time)
            if not order:
                return True
            if len(order) == 1:
                return order[0] == ctx.self_id

            for candidate in order:
                if candidate == ctx.self_id:
                    try:
                        await self._set_like(ctx.message_id, self._FEEDBACK_EMOJI_ID)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("发送胜出确认表情失败：%s", type(exc).__name__)

                await asyncio.sleep(self._FEEDBACK_WAIT_SEC)
                feedback = await self._fetch_users(
                    ctx.message_id, self._FEEDBACK_EMOJI_ID
                )
                if feedback:
                    return candidate == ctx.self_id
            return False
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("贴表情仲裁不可用，继续正常解析：%s", type(exc).__name__)
            return True

    async def _set_like(self, message_id: int, emoji_id: int) -> None:
        result = await self._api_call(
            _SET_API,
            version="1",
            message_id=message_id,
            emoji_id=emoji_id,
            set=True,
        )
        self._raise_if_failed(result)

    async def _fetch_users(self, message_id: int, emoji_id: int) -> list[int] | None:
        result = None
        for api_name, params in (
            (
                _FETCH_API,
                {
                    "message_id": message_id,
                    "emojiId": str(emoji_id),
                    "emojiType": "1",
                    "count": 20,
                },
            ),
            (
                _FETCH_FALLBACK_API,
                {
                    "message_id": message_id,
                    "emoji_id": str(emoji_id),
                    "emoji_type": "1",
                    "count": 20,
                },
            ),
        ):
            try:
                candidate = await self._api_call(
                    api_name,
                    version="1",
                    params=params,
                )
                self._raise_if_failed(candidate)
                result = candidate
                break
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                continue
        if result is None:
            return None

        data = result.get("data", result) if isinstance(result, dict) else result
        if not isinstance(data, dict):
            return []
        likes = (
            data.get("emojiLikesList")
            or data.get("emoji_likes_list")
            or data.get("likes")
            or []
        )
        users: list[int] = []
        if not isinstance(likes, list):
            return users
        for item in likes:
            if not isinstance(item, dict):
                continue
            raw = (
                item.get("tinyId")
                or item.get("tiny_id")
                or item.get("user_id")
                or item.get("uin")
            )
            try:
                users.append(int(raw))
            except (TypeError, ValueError):
                continue
        return users

    @staticmethod
    def _raise_if_failed(result: Any) -> None:
        if not isinstance(result, dict):
            return
        status = str(result.get("status") or "").strip().lower()
        retcode = result.get("retcode")
        if (status and status != "ok") or (
            retcode is not None and str(retcode).strip() not in {"", "0"}
        ):
            raise RuntimeError(
                str(result.get("message") or result.get("wording") or "")
            )

    @classmethod
    def _decide_order(cls, users: list[int], message_time: int) -> list[int]:
        participants = sorted(set(users))
        if not participants:
            return []
        base = (message_time // cls._TIME_SLICE) % len(participants)
        return [
            participants[(base + offset) % len(participants)]
            for offset in range(len(participants))
        ]
