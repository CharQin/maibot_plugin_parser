import asyncio
import hashlib
import json
import re
import shutil
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import unquote, urlparse
from uuid import uuid4

from .log import logger

K = TypeVar("K")
V = TypeVar("V")


@lru_cache(maxsize=1)
def get_ffmpeg_executable() -> str:
    """返回可用的 ffmpeg 可执行文件。

    优先使用系统 PATH 中的 ffmpeg；未安装时回退到随 Python 依赖自动安装的
    imageio-ffmpeg 自带二进制，避免用户额外手工安装系统包。
    """
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise RuntimeError(
            "ffmpeg 未安装：请检查 imageio-ffmpeg 依赖，或将 ffmpeg 加入 PATH"
        ) from exc

    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError(
            "ffmpeg 不可用：imageio-ffmpeg 未能提供可执行文件，请将 ffmpeg 加入 PATH"
        ) from exc


_AUDIO_STREAM_RE = re.compile(r"Audio:\s*([^,\s]+)(?:\s*\(([^)]+)\))?", re.IGNORECASE)
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


async def _probe_duration_seconds(path: Path) -> float:
    """探测音视频时长（秒）；失败时返回 0.0。"""
    ffprobe = shutil.which("ffprobe")
    try:
        if ffprobe:
            probe = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await probe.communicate()
            text = (out or b"").decode(errors="ignore").strip()
            if text:
                val = float(text)
                return val if val > 0 else 0.0

        probe = await asyncio.create_subprocess_exec(
            get_ffmpeg_executable(),
            "-hide_banner",
            "-i",
            str(path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await probe.communicate()
        match = _DURATION_RE.search((err or b"").decode(errors="ignore"))
        if not match:
            return 0.0
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except Exception as exc:
        logger.warning(f"[视频] 时长探测失败: {exc}")
        return 0.0


def is_mp4_file(path: Path) -> bool:
    """检查文件头是否为标准 MP4 (ftyp)。"""
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
        return len(header) >= 8 and header[4:8] == b"ftyp"
    except OSError:
        return False


def is_qq_official_voice_format(path: Path) -> bool:
    """检查音频文件头是否属于 QQ 官方适配器支持的语音格式（SILK/WAV/OGG/MP3）。"""
    try:
        with path.open("rb") as handle:
            binary = handle.read(16)
    except OSError:
        return False
    if binary.startswith((b"\x02#!SILK_V3", b"#!SILK_V3")):
        return True
    if binary[:4] == b"RIFF" and binary[8:12] == b"WAVE":
        return True
    if binary.startswith(b"OggS"):
        return True
    if binary.startswith(b"ID3"):
        return True
    return (
        len(binary) >= 4
        and binary[0] == 0xFF
        and (binary[1] & 0xE0) == 0xE0
        and (binary[1] & 0x18) != 0x08
        and (binary[1] & 0x06) == 0x02
        and (binary[2] >> 4) not in (0, 15)
        and (binary[2] & 0x0C) != 0x0C
    )


async def _probe_audio_profile(path: Path) -> str:
    """优先用 ffprobe，缺失时用 imageio-ffmpeg 的 ffmpeg 输出探测音频 profile。"""
    ffprobe = shutil.which("ffprobe")
    try:
        if ffprobe:
            probe = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=profile",
                "-of",
                "default=nw=1:nk=1",
                str(path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await probe.communicate()
            return (out or b"").decode(errors="ignore").strip()

        probe = await asyncio.create_subprocess_exec(
            get_ffmpeg_executable(),
            "-hide_banner",
            "-i",
            str(path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await probe.communicate()
        match = _AUDIO_STREAM_RE.search((err or b"").decode(errors="ignore"))
        if not match:
            return ""
        codec = match.group(1).strip()
        profile = (match.group(2) or "").strip()
        return " ".join(part for part in (codec, profile) if part)
    except Exception as exc:
        logger.warning(f"[视频] 音频 profile 探测失败，跳过转码: {exc}")
        return ""


class LimitedSizeDict(OrderedDict[K, V]):
    """
    定长字典
    """

    def __init__(self, *args, max_size=20, **kwargs):
        self.max_size = max_size
        super().__init__(*args, **kwargs)

    def __setitem__(self, key: K, value: V):
        super().__setitem__(key, value)
        if len(self) > self.max_size:
            self.popitem(last=False)  # 移除最早添加的项


async def safe_unlink(path: Path):
    """
    安全删除文件
    """
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
    except Exception:
        logger.warning(f"删除 {path} 失败")


async def exec_ffmpeg_cmd(cmd: list[str]) -> None:
    """执行命令

    Args:
        cmd (list[str]): 命令序列
    """
    if not cmd:
        raise RuntimeError("ffmpeg 命令不能为空")
    resolved_cmd = [get_ffmpeg_executable(), *cmd[1:]]
    try:
        process = await asyncio.create_subprocess_exec(
            *resolved_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        return_code = process.returncode
    except FileNotFoundError:
        raise RuntimeError(
            "ffmpeg 不可用：系统 PATH 与 imageio-ffmpeg 均未提供可执行文件"
        )

    if return_code != 0:
        error_msg = stderr.decode().strip()
        raise RuntimeError(f"ffmpeg 执行失败: {error_msg}")


async def merge_av(
    *,
    v_path: Path,
    a_path: Path,
    output_path: Path,
) -> None:
    """原子地合并视频和音频，失败时不留下可被误复用的半成品。"""

    target_path = output_path
    temp_path = output_path.with_name(
        f".{output_path.stem}.{uuid4().hex}.merge{output_path.suffix}"
    )
    logger.info(f"Merging {v_path.name} and {a_path.name} to {output_path.name}")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(v_path),
        "-i",
        str(a_path),
        "-c",
        "copy",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        str(temp_path),
    ]

    try:
        await exec_ffmpeg_cmd(cmd)
        if not temp_path.is_file() or temp_path.stat().st_size <= 0:
            raise RuntimeError("ffmpeg 未生成有效的合并文件")
        await asyncio.to_thread(temp_path.replace, target_path)
    except Exception:
        await safe_unlink(temp_path)
        raise

    cleanup = [path for path in (v_path, a_path) if path != target_path]
    await asyncio.gather(*(safe_unlink(path) for path in cleanup))
    logger.info(f"Merged {target_path.name}, {fmt_size(target_path)}")


async def merge_av_h264(
    *,
    v_path: Path,
    a_path: Path,
    output_path: Path,
) -> None:
    """合并视频和音频，并使用 H.264 编码

    Args:
        v_path (Path): 视频文件路径
        a_path (Path): 音频文件路径
        output_path (Path): 输出文件路径
    """
    logger.info(
        f"Merging {v_path.name} and {a_path.name} to {output_path.name} with H.264"
    )

    # 修改命令以确保视频使用 H.264 编码
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(v_path),
        "-i",
        str(a_path),
        "-c:v",
        "libx264",  # 明确指定使用 H.264 编码
        "-preset",
        "medium",  # 编码速度和质量的平衡
        "-crf",
        "23",  # 质量因子，值越低质量越高
        "-c:a",
        "aac",  # 音频使用 AAC 编码
        "-b:a",
        "128k",  # 音频比特率
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        str(output_path),
    ]

    await exec_ffmpeg_cmd(cmd)
    await asyncio.gather(safe_unlink(v_path), safe_unlink(a_path))
    logger.info(f"Merged {output_path.name} with H.264, {fmt_size(output_path)}")


async def encode_video_to_h264(video_path: Path) -> Path:
    """将视频重新编码到 h264

    Args:
        video_path (Path): 视频路径

    Returns:
        Path: 编码后的视频路径
    """
    output_path = video_path.with_name(f"{video_path.stem}_h264{video_path.suffix}")
    if output_path.exists():
        return output_path
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "23",
        str(output_path),
    ]
    try:
        await exec_ffmpeg_cmd(cmd)
    except Exception:
        await safe_unlink(output_path)
        raise
    logger.info(f"视频重新编码为 H.264 成功: {output_path}, {fmt_size(output_path)}")
    await safe_unlink(video_path)
    return output_path


async def transcode_video_audio_to_lc(path: Path) -> Path:
    """把视频中非 AAC-LC 的音频转码为标准 AAC-LC，保持视频流 copy。

    用于解决 QQ 等平台因音频 profile（如 HE-AACv2）导致的视频无法正常渲染问题。
    """
    out_path = path.with_name(f"{path.stem}_lc.mp4")
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path

    profile = await _probe_audio_profile(path)

    if not profile or profile.lower() in ("lc", "aac_lc", "aac lc"):
        return path

    temp_path = path.with_name(f".{path.stem}.{uuid4().hex}_lc.mp4")
    try:
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_executable(),
            "-y",
            "-v",
            "error",
            "-i",
            str(path),
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-profile:a",
            "aac_low",
            "-movflags",
            "+faststart",
            str(temp_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
    except Exception as e:
        await safe_unlink(temp_path)
        logger.warning(f"[视频] ffmpeg 调用异常，跳过转码: {e}")
        return path

    if proc.returncode != 0 or not temp_path.is_file() or temp_path.stat().st_size <= 0:
        await safe_unlink(temp_path)
        logger.warning(
            f"[视频] 音频转码失败(profile={profile})，改用原文件: "
            f"{(err or b'')[:200]!r}"
        )
        return path

    try:
        await asyncio.to_thread(temp_path.replace, out_path)
    except Exception as e:
        await safe_unlink(temp_path)
        logger.warning(f"[视频] 保存转码结果失败，改用原文件: {e}")
        return path

    logger.info(
        f"[视频] 音频 {profile} -> AAC-LC 完成: {out_path.name} "
        f"({out_path.stat().st_size} bytes)"
    )
    return out_path


async def ensure_mp4_container(path: Path) -> Path:
    """确保视频封装为 MP4 (ftyp)，满足 QQ 官方适配器等严格容器校验。"""
    if await asyncio.to_thread(is_mp4_file, path):
        return path

    out_path = path.with_name(f"{path.stem}_mp4.mp4")
    if out_path.is_file() and out_path.stat().st_size > 0 and await asyncio.to_thread(
        is_mp4_file, out_path
    ):
        return out_path

    temp_path = path.with_name(f".{path.stem}.{uuid4().hex}_mp4.mp4")
    try:
        for video_args in (
            ["-c:v", "copy"],
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24"],
        ):
            proc = await asyncio.create_subprocess_exec(
                get_ffmpeg_executable(),
                "-y",
                "-v",
                "error",
                "-i",
                str(path),
                *video_args,
                "-c:a",
                "aac",
                "-profile:a",
                "aac_low",
                "-movflags",
                "+faststart",
                str(temp_path),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if (
                proc.returncode == 0
                and temp_path.is_file()
                and temp_path.stat().st_size > 0
                and await asyncio.to_thread(is_mp4_file, temp_path)
            ):
                await asyncio.to_thread(temp_path.replace, out_path)
                return out_path
            await safe_unlink(temp_path)
    except Exception as exc:
        await safe_unlink(temp_path)
        logger.warning(f"[视频] MP4 重封装失败: {exc}")
    return path


async def compress_video_to_fit(path: Path, target_bytes: int) -> Path | None:
    """将超大视频压缩至目标字节数以内（H.264 + AAC-LC），失败返回 None。"""
    if target_bytes <= 0 or not path.is_file():
        return None
    if path.stat().st_size <= target_bytes:
        return path

    target_mb = max(1, target_bytes // (1024 * 1024))
    out_path = path.with_name(f"{path.stem}_fit{target_mb}m.mp4")
    if out_path.is_file() and 0 < out_path.stat().st_size <= target_bytes:
        return out_path

    duration = await _probe_duration_seconds(path)
    if duration <= 0:
        return None

    audio_kbps = 64 if duration > 180 else 96
    total_kbps = int((target_bytes * 8 * 0.86) / duration / 1000)
    video_kbps = total_kbps - audio_kbps
    if video_kbps < 120:
        logger.warning(
            "[视频] 时长 %.1fs 压缩至 %d MB 目标码率过低 (%dkbps)，放弃压缩",
            duration,
            target_mb,
            video_kbps,
        )
        return None

    vf_args: list[str] = []
    if video_kbps < 450:
        vf_args = ["-vf", "scale='min(854,iw)':-2"]
    elif video_kbps < 900:
        vf_args = ["-vf", "scale='min(1280,iw)':-2"]

    temp_path = path.with_name(f".{path.stem}.{uuid4().hex}_fit.mp4")
    try:
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_executable(),
            "-y",
            "-v",
            "error",
            "-i",
            str(path),
            *vf_args,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-b:v",
            f"{video_kbps}k",
            "-maxrate",
            f"{int(video_kbps * 1.25)}k",
            "-bufsize",
            f"{int(video_kbps * 2)}k",
            "-c:a",
            "aac",
            "-profile:a",
            "aac_low",
            "-b:a",
            f"{audio_kbps}k",
            "-movflags",
            "+faststart",
            str(temp_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if (
            proc.returncode != 0
            or not temp_path.is_file()
            or temp_path.stat().st_size <= 0
        ):
            await safe_unlink(temp_path)
            logger.warning(
                "[视频] 自动压缩失败: %r", (err or b"")[:200]
            )
            return None
        if temp_path.stat().st_size > target_bytes:
            logger.warning(
                "[视频] 压缩后仍超过目标体积: %.2f MB > %.2f MB",
                temp_path.stat().st_size / 1024 / 1024,
                target_bytes / 1024 / 1024,
            )
            await safe_unlink(temp_path)
            return None
        await asyncio.to_thread(temp_path.replace, out_path)
        logger.info(
            "[视频] 自动压缩完成: %s (%.2f MB -> %.2f MB)",
            out_path.name,
            path.stat().st_size / 1024 / 1024,
            out_path.stat().st_size / 1024 / 1024,
        )
        return out_path
    except Exception as exc:
        await safe_unlink(temp_path)
        logger.warning(f"[视频] 自动压缩异常: {exc}")
        return None


def fmt_size(file_path: Path) -> str:
    """格式化文件大小

    Args:
        video_path (Path): 视频路径
    """
    return f"大小: {file_path.stat().st_size / 1024 / 1024:.2f} MB"


def generate_file_name(url: str, default_suffix: str = "") -> str:
    """根据 url 生成文件名

    Args:
        url (str): url
        default_suffix (str): 默认后缀. Defaults to "".

    Returns:
        str: 文件名
    """
    # 根据 url 获取文件后缀
    path = Path(urlparse(url).path)
    suffix = path.suffix if path.suffix else default_suffix
    # 获取 url 的 md5 值
    url_hash = hashlib.md5(url.encode()).hexdigest()[:16]
    file_name = f"{url_hash}{suffix}"
    return file_name


URL_RE = re.compile(r"https?://[^\s\"'<>\\，。！？；：、）】》」』]+")
_URL_TRAILING = ".,;:!?，。！？；：、】》」』"


def trim_url(value: str) -> str:
    """去掉句子标点，但保留 URL 内成对出现的括号。"""

    value = value.rstrip(_URL_TRAILING)
    for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
        while value.endswith(closing) and value.count(closing) > value.count(opening):
            value = value[:-1]
    return value


def first_url(value: str) -> str | None:
    """返回文本中的第一个规范化 URL。"""

    if not isinstance(value, str):
        return None
    match = URL_RE.search(value)
    return trim_url(match.group(0)) if match else None


def _iter_json_string_values(obj: Any):
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _iter_json_string_values(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_json_string_values(item)
    elif isinstance(obj, str):
        yield obj


def _clean_embedded_url(value: str) -> str:
    return unquote(value.strip().replace("\\/", "/"))


def extract_json_url(data: dict | str) -> str | None:
    """处理 JSON 类型消息段，提取可交给解析器处理的 URL。"""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return None

    if not isinstance(data, dict):
        return None

    meta = data.get("meta")
    if not isinstance(meta, dict):
        meta = {}

    # 优先读取 QQ 卡片中明确表达跳转目标的字段。
    priority_paths = (
        ("miniapp", "legacyUrl"),
        ("miniapp", "pcJumpUrl"),
        ("miniapp", "jumpUrl"),
        ("miniapp", "sourceUrl"),
        ("miniapp", "url"),
        ("detail_1", "qqdocurl"),
        ("detail_1", "jumpUrl"),
        ("detail_1", "url"),
        ("detail_1", "sourceUrl"),
        ("detail_1", "shareUrl"),
        ("detail_1", "targetUrl"),
        ("news", "jumpUrl"),
        ("news", "url"),
        ("news", "sourceUrl"),
        ("news", "shareUrl"),
        ("music", "musicUrl"),
        ("music", "jumpUrl"),
        ("music", "url"),
    )
    for key1, key2 in priority_paths:
        node = meta.get(key1)
        if not isinstance(node, dict):
            continue
        value = node.get(key2)
        if not isinstance(value, str):
            continue
        match = URL_RE.search(_clean_embedded_url(value))
        if match:
            return trim_url(match.group(0))

    # 部分 OneBot/QQ 卡片会把真实 URL 藏在更深层字段中。
    candidates: list[str] = []
    for value in _iter_json_string_values(data):
        cleaned = _clean_embedded_url(value)
        candidates.extend(
            trim_url(match.group(0)) for match in URL_RE.finditer(cleaned)
        )

    if not candidates:
        return None

    # QZone 分享卡优先，之后保持常见分享短链优先级。
    preferred_keywords = (
        "mobile.qzone.qq.com/l",
        "h5.qzone.qq.com/ugc/share",
        "m.qzone.qq.com",
        "user.qzone.qq.com",
        "qzone.qq.com",
        "b23.tv",
        "bili2233.cn",
        "bilibili.com",
        "xhslink.cn",
        "xhslink.com",
        "xiaohongshu.com",
    )
    for keyword in preferred_keywords:
        for url in candidates:
            if keyword in url:
                return url

    return candidates[0]
