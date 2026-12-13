import asyncio
import ipaddress
import socket
from re import Match
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from aiohttp import ClientError

from ..config import PluginConfig
from ..cookie import CookieJar
from ..data import Platform
from ..download import Downloader
from ..exception import ParseException
from .base import BaseParser, handle

_COOKIE_ALLOWED_HOSTS: tuple[str, ...] = ("music.163.com",)
_DIRECT_MP3_ALLOWED_HOSTS: tuple[str, ...] = ("music.126.net",)
_MEDIA_ALLOWED_HOSTS: tuple[str, ...] = (
    "music.163.com",
    "music.126.net",
    "126.net",
    "netease.com",
)
_MAX_REDIRECT_HOPS = 5


def _host_matches(host: str, allowed_suffixes: tuple[str, ...]) -> bool:
    return any(
        host == suffix or host.endswith(f".{suffix}") for suffix in allowed_suffixes
    )


def _is_forbidden_ip(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return not addr.is_global or (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_ncm_url(
    url: str,
    *,
    allowed_suffixes: tuple[str, ...],
    require_https: bool = False,
) -> str:
    """严格校验网易云目标 URL，拒绝 userinfo、非 HTTP(S)、IP/私网主机与越界域名。"""
    raw = str(url or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise ParseException("网易云链接格式无效")

    parsed = urlsplit(raw)
    allowed_schemes = ("https",) if require_https else ("http", "https")
    if parsed.scheme.lower() not in allowed_schemes:
        raise ParseException("仅允许 HTTP(S) 网易云链接")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ParseException("拒绝包含 userinfo 的链接")

    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise ParseException("网易云链接缺少主机名")

    # 直接拒绝任意 IP 字面量（包含回环、私网、链路本地等）
    try:
        ipaddress.ip_address(host)
        raise ParseException("拒绝直接访问 IP 地址")
    except ValueError:
        pass

    if host in {"localhost"} or host.endswith(".localhost") or host.endswith(".local"):
        raise ParseException("拒绝访问本地主机")

    if not _host_matches(host, allowed_suffixes):
        raise ParseException("链接主机不在网易云允许范围内")

    if parsed.port is not None and parsed.port not in (80, 443):
        raise ParseException("拒绝访问非标准端口")

    return raw


async def _ensure_public_dns(url: str) -> None:
    """确认域名解析结果不包含回环、私网或保留网段地址。"""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, port, type=socket.SOCK_STREAM
        )
    except OSError:
        return
    for info in infos:
        ip_text = info[4][0]
        if _is_forbidden_ip(ip_text):
            raise ParseException("拒绝访问解析到私网或回环地址的目标")


class NCMParser(BaseParser):
    """网易云音乐解析器"""

    platform: ClassVar[Platform] = Platform(name="ncm", display_name="网易云")

    def __init__(self, config: PluginConfig, downloader: Downloader):
        super().__init__(config, downloader)
        # self.headers 绝不挂载 Cookie，防止媒体下载或重定向时把平台 Cookie 泄露给外部主机。
        self.headers.update({"Referer": "https://music.163.com"})
        self.mycfg = config.parser.ncm
        self.cookiejar = CookieJar(config, self.mycfg, domain="music.163.com")

    def _media_headers(self) -> dict[str, str]:
        headers = self.headers.copy()
        headers.pop("cookie", None)
        headers.pop("Cookie", None)
        return headers

    def _auth_headers(self, url: str) -> dict[str, str]:
        headers = self._media_headers()
        if not self.cookiejar.cookies_str:
            return headers
        validate_ncm_url(
            url, allowed_suffixes=_COOKIE_ALLOWED_HOSTS, require_https=True
        )
        headers["Cookie"] = self.cookiejar.cookies_str
        return headers

    async def _resolve_safe_media_url(
        self,
        url: str,
        *,
        initial_allowed_suffixes: tuple[str, ...],
        redirect_allowed_suffixes: tuple[str, ...] = _MEDIA_ALLOWED_HOSTS,
    ) -> str:
        """手工逐跳跟随重定向，并在每一跳校验主机名与解析 IP，绝不携带平台 Cookie。"""
        current = validate_ncm_url(url, allowed_suffixes=initial_allowed_suffixes)
        headers = self._media_headers()
        for _ in range(_MAX_REDIRECT_HOPS + 1):
            await _ensure_public_dns(current)
            try:
                async with self.session.get(
                    current,
                    headers=headers,
                    allow_redirects=False,
                    proxy=self.proxy,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        location = resp.headers.get("Location")
                        if not location:
                            raise ParseException("网易云重定向缺少目标地址")
                        next_url = urljoin(current, location)
                        current = validate_ncm_url(
                            next_url, allowed_suffixes=redirect_allowed_suffixes
                        )
                        continue
                    if resp.status >= 400:
                        raise ClientError(f"[NCM] 媒体请求失败 HTTP {resp.status}")
                    return current
            except ParseException:
                raise
            except (ClientError, TimeoutError) as exc:
                raise ParseException("网易云媒体链接校验失败") from exc
        raise ParseException("网易云媒体链接重定向次数过多")

    @handle("163cn.tv", r"163cn\.tv/(?P<short_key>\w+)")
    async def _parse_short(self, searched: Match[str]):
        short_url = f"https://163cn.tv/{searched.group('short_key')}"
        # 校验短链仅重定向至网易云官方域名
        redirect_url = await self.get_redirect_url(
            short_url, headers=self._media_headers()
        )
        validate_ncm_url(redirect_url, allowed_suffixes=_MEDIA_ALLOWED_HOSTS)
        keyword, next_match = self.search_url(redirect_url)
        return await self.parse(keyword, next_match)

    @handle("y.music.163.com", r"y\.music\.163\.com/m/song\?.*id=(?P<song_id>\d+)")
    @handle("music.163.com", r"music\.163\.com/#/song\?.*id=(?P<song_id>\d+)")
    async def _parse_song(self, searched: Match[str]):
        song_id = searched.group("song_id")
        detail_url = (
            f"https://music.163.com/api/song/detail/?id={song_id}&ids=[{song_id}]"
        )
        play_url = (
            f"https://music.163.com/api/song/enhance/player/url?ids=[{song_id}]&br=320000"
        )

        # 1. 取歌曲元数据（仅对 music.163.com 携带 Cookie，且禁止自动跨站重定向）
        async with self.session.get(
            detail_url, headers=self._auth_headers(detail_url), allow_redirects=False
        ) as resp:
            if resp.status >= 400 or 300 <= resp.status < 400:
                raise ClientError(f"[NCM] 获取歌曲信息失败 HTTP {resp.status}")
            detail_json = await resp.json()

        song = detail_json.get("songs", [{}])[0]
        if not song:
            raise ValueError("[NCM] 未找到该歌曲")

        title = song.get("name", "")
        aliases = song.get("alias") or [""]
        sub_title = aliases[0] if aliases else ""
        album_name = song.get("album", {}).get("name", "")
        raw_cover = song.get("album", {}).get("picUrl", "")
        cover_url = f"{raw_cover}?param=640y640" if raw_cover else None
        duration_ms = song.get("duration", 0)

        # 作者信息
        ar_list = song.get("artists", [])
        author_name = " / ".join(ar.get("name", "") for ar in ar_list)
        author_avatar = ar_list[0].get("img1v1Url", "") if ar_list else None

        # 2. 取播放地址
        async with self.session.get(
            play_url, headers=self._auth_headers(play_url), allow_redirects=False
        ) as resp:
            if resp.status >= 400 or 300 <= resp.status < 400:
                raise ClientError(f"[NCM] 获取播放地址失败 HTTP {resp.status}")
            play_json = await resp.json()
        play_info = play_json.get("data", [{}])[0]
        audio_url = play_info.get("url", "")
        if not audio_url:
            raise ParseException("未能获取该歌曲的播放直链（可能需要会员或登录）")
        safe_audio_url = await self._resolve_safe_media_url(
            audio_url, initial_allowed_suffixes=_MEDIA_ALLOWED_HOSTS
        )

        # 3. 组装结果（媒体下载不携带 Cookie）
        media_headers = self._media_headers()
        author = self.create_author(
            author_name, author_avatar, headers=media_headers
        )
        audio_task = self.downloader.download_audio(
            safe_audio_url,
            headers=media_headers,
            proxy=self.proxy,
            allow_redirects=False,
        )
        audio = self.create_audio_content(audio_task, duration=duration_ms // 1000)

        return self.result(
            title=f"{title}{'（' + sub_title + '）' if sub_title else ''}",
            text=f"专辑：{album_name}",
            author=author,
            contents=[audio],
            timestamp=None,
            url=f"https://music.163.com/#/song?id={song_id}",
        )

    # 3. 直链 mp3 —— 严格校验主机并禁用危险重定向
    @handle(
        "music.126.net",
        r"https?://(?:[A-Za-z0-9-]+\.)*music\.126\.net/[^\s\"'<>]+\.mp3(?:\?[^\s\"'<>]*)?",
    )
    async def _parse_direct_mp3(self, searched: Match[str]):
        url = validate_ncm_url(
            searched.group(0), allowed_suffixes=_DIRECT_MP3_ALLOWED_HOSTS
        )
        safe_url = await self._resolve_safe_media_url(
            url,
            initial_allowed_suffixes=_DIRECT_MP3_ALLOWED_HOSTS,
            redirect_allowed_suffixes=_DIRECT_MP3_ALLOWED_HOSTS,
        )
        audio_task = self.downloader.download_audio(
            safe_url,
            headers=self._media_headers(),
            proxy=self.proxy,
            allow_redirects=False,
        )
        audio = self.create_audio_content(audio_task)
        return self.result(
            title="网易云音乐",
            text="直链音频",
            contents=[audio],
            url=url,
        )

    @handle(
        "music.163.com/song/media/outer/url",
        r"https?://music\.163\.com/song/media/outer/url\?[^\s\"'<>]+",
    )
    async def _parse_private_outer(self, searched: Match[str]):
        private_url = validate_ncm_url(
            searched.group(0), allowed_suffixes=_COOKIE_ALLOWED_HOSTS
        )
        safe_url = await self._resolve_safe_media_url(
            private_url,
            initial_allowed_suffixes=_COOKIE_ALLOWED_HOSTS,
            redirect_allowed_suffixes=_MEDIA_ALLOWED_HOSTS,
        )
        audio_task = self.downloader.download_audio(
            safe_url,
            headers=self._media_headers(),
            proxy=self.proxy,
            allow_redirects=False,
        )
        audio = self.create_audio_content(audio_task)
        return self.result(
            title="网易云音乐（私人直链）",
            text="直链音频",
            contents=[audio],
            url=private_url,
        )
