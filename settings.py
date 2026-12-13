"""MaiBot 配置模型：每个平台对应 config.toml 的同名节。"""

from typing import Any, Literal

from maibot_sdk import Field, PluginConfigBase


def ui(
    label: str,
    *,
    placeholder: str | None = None,
    hint: str | None = None,
    hidden: bool = False,
    input_type: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """生成 WebUI 字段的中文展示元数据。"""
    metadata: dict[str, Any] = {"label": label}
    if placeholder is not None:
        metadata["placeholder"] = placeholder
    if hint is not None:
        metadata["hint"] = hint
    if hidden:
        metadata["hidden"] = True
    if input_type is not None:
        metadata["input_type"] = input_type
    metadata.update(extra)
    return metadata


class PluginSection(PluginConfigBase):
    """插件总开关和配置版本。"""

    __ui_label__ = "插件状态"
    __ui_order__ = 0

    enabled: bool = Field(
        default=True,
        description="关闭后将停止链接解析、后台任务和相关命令。",
        json_schema_extra=ui("启用插件"),
    )
    config_version: str = Field(
        default="1.0.2",
        description="由插件自动维护，请勿手动修改。",
        json_schema_extra=ui("配置版本", hidden=True),
    )


class General(PluginConfigBase):
    """解析范围、消息发送、网络请求和缓存清理设置。"""

    __ui_label__ = "解析与发送"
    __ui_order__ = 5

    admins: list[str] = Field(
        default_factory=list,
        description="管理命令授权，格式为 平台:用户ID，例如 qq:12345。",
        json_schema_extra=ui(
            "管理员账号",
            placeholder="qq:12345",
            hint="每行填写一个账号；管理员可开启或关闭会话解析，并可扫码登录 B 站。",
        ),
    )
    timezone: str = Field(
        default="Asia/Shanghai",
        description="用于缓存清理计划和需要时区的日期处理。",
        json_schema_extra=ui("时区", placeholder="Asia/Shanghai"),
    )
    adapter_mode: Literal[
        "auto", "napcat", "qq_official", "telegram", "weixin_clawbot", "basic"
    ] = Field(
        default="auto",
        description="选择当前消息适配器。auto：按会话自动识别；napcat：NapCat / SnowLuma / OneBot；qq_official：QQ 官方；telegram：Telegram；weixin_clawbot：微信 ClawBot；basic：基础文本图片模式。",
        json_schema_extra=ui(
            "消息适配器",
            hint="推荐使用“自动识别”，同时兼容 NapCat/SnowLuma 及 MaiBot 内置的 QQ 官方、Telegram、微信 ClawBot 适配器。",
        ),
    )
    enable_plugin_api: bool = Field(
        default=False,
        description="允许其他插件在获得会话授权后调用本插件发送解析结果。",
        json_schema_extra=ui("允许其他插件调用"),
    )
    shared_media_paths: bool = Field(
        default=False,
        description="仅适用于与 MaiBot 同机或挂载相同缓存路径的 NapCat。",
        json_schema_extra=ui(
            "共享媒体路径发送",
            hint="开启后可通过本地文件地址发送大视频和文件；跨机或路径不一致时请关闭。",
        ),
    )
    whitelist: list[str] = Field(
        default_factory=list,
        description="仅在这些 MaiBot 会话中解析；留空表示不限制。",
        json_schema_extra=ui(
            "解析白名单",
            placeholder="填写会话 ID",
            hint="每行填写一个会话 ID，不是群号；可通过 /解析状态 查看当前会话 ID。",
        ),
    )
    blacklist: list[str] = Field(
        default_factory=list,
        description="在这些 MaiBot 会话中禁止解析。",
        json_schema_extra=ui(
            "解析黑名单",
            placeholder="填写会话 ID",
            hint="黑名单优先于白名单；每行填写一个会话 ID。",
        ),
    )
    require_at_in_group: bool = Field(
        default=False,
        description="开启后，群聊中只有专门 @ 机器人并附带链接时才解析。",
        json_schema_extra=ui("群聊必须 @ 机器人"),
    )
    enable_reply_parse: bool = Field(
        default=False,
        description="允许从被引用消息附带的文字中提取链接。",
        json_schema_extra=ui(
            "解析引用消息",
            hint="仅当适配器提供了引用消息正文时生效。",
        ),
    )
    enable_emoji_reaction: bool = Field(
        default=True,
        description="NapCat 群聊中给触发解析的用户消息贴表情，并用于多机器人仲裁。",
        json_schema_extra=ui(
            "启用贴表情仲裁",
            hint="使用 QQ 表情 289 占位、124 确认胜出；适配器不支持时会自动跳过，不影响解析。",
        ),
    )
    debounce_interval: int = Field(
        default=300,
        description="同一会话内重复链接的忽略时间，单位为秒。",
        json_schema_extra=ui("重复链接防抖时间（秒）", hint="设为 0 可关闭防抖。"),
        ge=0,
    )
    source_max_size: int = Field(
        default=90,
        description="单个资源允许下载的最大大小，单位为 MB。",
        json_schema_extra=ui("资源大小上限（MB）"),
        gt=0,
    )
    source_max_minute: int = Field(
        default=15,
        description="单个音视频资源允许的最大时长，单位为分钟。",
        json_schema_extra=ui("资源时长上限（分钟）"),
        gt=0,
    )
    audio_to_file: bool = Field(
        default=True,
        description="开启后音频以文件发送；关闭后尝试作为语音发送。",
        json_schema_extra=ui("音频按文件发送"),
    )
    single_heavy_render_card: bool = Field(
        default=False,
        description="单条视频、音频或文件也生成预览卡片。",
        json_schema_extra=ui("单条大媒体仍生成卡片"),
    )
    forward_threshold: int = Field(
        default=2,
        description="消息内容数量达到该值时，NapCat 适配器尝试使用合并转发。",
        json_schema_extra=ui("合并转发阈值"),
        ge=1,
    )
    show_download_fail_tip: bool = Field(
        default=True,
        description="媒体下载失败、超过大小/时长限制或当前适配器不支持该媒体类型时，是否在聊天中发送提示消息。",
        json_schema_extra=ui(
            "媒体获取失败时发送提示",
            hint="关闭后，单个媒体下载/转码/超限失败时不再发送报错文本，静默跳过。",
        ),
    )
    show_parse_fail_tip: bool = Field(
        default=True,
        description="链接解析本身失败（如链接失效、风控或网络错误）时，是否在聊天中发送失败提示。",
        json_schema_extra=ui(
            "链接解析失败时发送提示",
            hint="关闭后，自动解析链接失败时不再向聊天发送报错信息。",
        ),
    )
    auto_compress_video: bool = Field(
        default=True,
        description="当视频超过内联传输上限且适配器不支持流式上传时，自动尝试使用 ffmpeg 压缩后再发送。",
        json_schema_extra=ui(
            "大视频自动压缩兜底",
            hint="NapCat 优先使用分片流式上传无损发送；QQ 官方或其他不支持流式上传的适配器在视频偏大时可自动压缩。",
        ),
    )
    send_timeout: int = Field(
        default=300,
        description="等待适配器完成媒体发送的最长时间，单位为秒。",
        json_schema_extra=ui(
            "媒体发送超时（秒）",
            hint="大视频上传可能超过 30 秒；缩短此值会增加误判失败和重复消息的风险。",
        ),
        gt=0,
    )
    cache_retention_hours: int = Field(
        default=24,
        description="自动清理时仅删除超过该时长未修改的缓存文件，单位为小时。",
        json_schema_extra=ui(
            "缓存保留时长（小时）",
            hint="保留较新文件和正在写入的媒体，避免定时清理破坏正在发送的任务。",
        ),
        gt=0,
    )
    download_timeout: int = Field(
        default=280,
        description="媒体下载请求的超时时间，单位为秒。",
        json_schema_extra=ui("媒体下载超时（秒）"),
        gt=0,
    )
    download_retry_times: int = Field(
        default=2,
        description="媒体下载失败后的重试次数。",
        json_schema_extra=ui("媒体下载重试次数"),
        ge=0,
    )
    common_timeout: int = Field(
        default=15,
        description="普通网页和接口请求的超时时间，单位为秒。",
        json_schema_extra=ui("普通请求超时（秒）"),
        gt=0,
    )
    proxy: str = Field(
        default="",
        description="可选的 HTTP/SOCKS 代理地址，留空表示直连。",
        json_schema_extra=ui("代理地址", placeholder="http://127.0.0.1:7890"),
    )
    clean_cron: str = Field(
        default="30 2 * * *",
        description="自动清理插件缓存目录的 Cron 表达式。",
        json_schema_extra=ui(
            "缓存清理计划",
            placeholder="30 2 * * *",
            hint="默认每天凌晨 2:30 清理；格式为分 时 日 月 周。",
        ),
    )


class PlatformSettings(PluginConfigBase):
    """所有平台解析器共用的基础设置。"""

    enable: bool = Field(
        default=False,
        description="是否启用此平台的链接解析。",
        json_schema_extra=ui("启用该平台"),
    )
    use_proxy: bool = Field(
        default=False,
        description="此平台请求是否使用“解析与发送”中配置的代理。",
        json_schema_extra=ui("使用代理"),
    )
    cookies: str = Field(
        default="",
        description="用于需要登录状态的平台，留空表示不提供 Cookie。",
        json_schema_extra=ui(
            "登录 Cookie",
            placeholder="粘贴浏览器 Cookie",
            input_type="password",
            hint="可填写对应平台的 Cookie；B 站也可使用 /登录B站 扫码登录。",
        ),
    )


class BilibiliSettings(PlatformSettings):
    """哔哩哔哩视频、图文、动态、直播和收藏夹解析设置。"""

    __ui_label__ = "B站解析器"
    __ui_order__ = 10

    enable: bool = Field(
        default=True,
        description="是否启用 B 站链接解析。",
        json_schema_extra=ui("启用 B 站解析"),
    )
    video_codec_list: list[str] = Field(
        default=["AVC", "AV1", "HEV"],
        description="B 站视频编码优先级，可填写 AVC、AV1、HEV。",
        json_schema_extra=ui(
            "视频编码优先级",
            placeholder="AVC、AV1、HEV",
            hint="每行一个编码；排在前面的编码优先，不可用时自动回退。",
        ),
    )
    video_quality: str = Field(
        default="_720P",
        description="B 站视频清晰度代号，例如 _720P、_1080P。",
        json_schema_extra=ui(
            "视频清晰度",
            placeholder="_720P",
            hint="账号权限不足或资源不支持时会自动选择可用清晰度。",
        ),
    )
    block_pcdn: bool = Field(
        default=False,
        description="过滤可能无法播放的 PCDN/MCDN 视频地址。",
        json_schema_extra=ui("屏蔽 PCDN/MCDN 节点"),
    )


class DouyinSettings(PlatformSettings):
    """抖音视频和图文解析设置。"""

    __ui_label__ = "抖音解析器"
    __ui_order__ = 20

    enable: bool = Field(
        default=True,
        description="是否启用抖音链接解析。",
        json_schema_extra=ui("启用抖音解析"),
    )


class KuaishouSettings(PlatformSettings):
    """快手视频和图文解析设置。"""

    __ui_label__ = "快手解析器"
    __ui_order__ = 30

    enable: bool = Field(
        default=True,
        description="是否启用快手链接解析。",
        json_schema_extra=ui("启用快手解析"),
    )


class QzoneSettings(PlatformSettings):
    """QQ 空间动态、说说和分享卡片解析设置。"""

    __ui_label__ = "QQ 空间解析器"
    __ui_order__ = 40

    qzone_credential_source: Literal["manual", "snowluma"] = Field(
        default="manual",
        description="QQ 空间登录态来源。manual：手动 Cookie；snowluma：从 SnowLuma 获取。",
        json_schema_extra=ui(
            "QQ 空间登录态来源",
            hint="手动模式使用本节的登录 Cookie；SnowLuma 模式会自动获取并缓存凭证。",
        ),
    )
    snowluma_http_url: str = Field(
        default="http://127.0.0.1:3000",
        description="SnowLuma OneBot 服务的 HTTP 地址。",
        json_schema_extra=ui(
            "SnowLuma 服务地址",
            placeholder="http://127.0.0.1:3000",
        ),
    )
    snowluma_access_token: str = Field(
        default="",
        description="访问 SnowLuma 服务时使用的令牌，未设置可留空。",
        json_schema_extra=ui(
            "SnowLuma 访问令牌",
            input_type="password",
            placeholder="未设置可留空",
        ),
    )
    snowluma_credential_cache_seconds: int = Field(
        default=300,
        description="从 SnowLuma 获取的登录凭证缓存时间，单位为秒。",
        json_schema_extra=ui("SnowLuma 凭证缓存（秒）"),
        ge=0,
    )
    send_blue_links: bool = Field(
        default=False,
        description="在动态正文之外，额外发送其中外部链接的标题和地址。",
        json_schema_extra=ui("附带动态外部链接"),
    )


class ShipinhaoSettings(PlatformSettings):
    """微信视频号链接解析设置。"""

    __ui_label__ = "微信视频号解析器"
    __ui_order__ = 50


class WeiboSettings(PlatformSettings):
    """微博正文、图片和视频解析设置。"""

    __ui_label__ = "微博解析器"
    __ui_order__ = 60

    enable: bool = Field(
        default=True,
        description="是否启用微博链接解析。",
        json_schema_extra=ui("启用微博解析"),
    )


class XhsSettings(PlatformSettings):
    """小红书笔记、图片和视频解析设置。"""

    __ui_label__ = "小红书解析器"
    __ui_order__ = 70

    enable: bool = Field(
        default=True,
        description="是否启用小红书链接解析。",
        json_schema_extra=ui("启用小红书解析"),
    )


class XiaoheiheSettings(PlatformSettings):
    """小黑盒帖子、图文和视频解析设置。"""

    __ui_label__ = "小黑盒解析器"
    __ui_order__ = 80

    enable: bool = Field(
        default=True,
        description="是否启用小黑盒链接解析。",
        json_schema_extra=ui("启用小黑盒解析"),
    )
    show_body_text: bool = Field(
        default=True,
        description="解析结果中显示帖子正文。",
        json_schema_extra=ui("显示帖子正文"),
    )
    use_original_image: bool = Field(
        default=True,
        description="优先下载原始图片，而不是压缩预览图。",
        json_schema_extra=ui("使用原图"),
    )
    mixed_layout: bool = Field(
        default=True,
        description="按图文交错顺序组织发送内容。",
        json_schema_extra=ui("图文混排"),
    )
    video_send_mode: Literal["first", "all", "none"] = Field(
        default="first",
        description="视频发送方式。first：仅首条；all：全部；none：不发送。",
        json_schema_extra=ui(
            "视频发送方式",
            hint="选择“仅首条”可减少重复视频；选择“全部”会发送帖子中的全部视频。",
        ),
    )


class ZhihuSettings(PlatformSettings):
    """知乎问题、回答和文章解析设置。"""

    __ui_label__ = "知乎解析器"
    __ui_order__ = 90


class TiktokSettings(PlatformSettings):
    """TikTok 视频和图文解析设置。"""

    __ui_label__ = "TikTok 解析器"
    __ui_order__ = 100

    use_proxy: bool = Field(
        default=True,
        description="TikTok 请求是否使用全局代理。",
        json_schema_extra=ui("使用代理"),
    )


class YoutubeSettings(PlatformSettings):
    """YouTube 视频和 Shorts 解析设置。"""

    __ui_label__ = "YouTube 解析器"
    __ui_order__ = 110

    use_proxy: bool = Field(
        default=True,
        description="YouTube 请求是否使用全局代理。",
        json_schema_extra=ui("使用代理"),
    )


class InstagramSettings(PlatformSettings):
    """Instagram 帖子和 Reels 解析设置。"""

    __ui_label__ = "Instagram 解析器"
    __ui_order__ = 120

    use_proxy: bool = Field(
        default=True,
        description="Instagram 请求是否使用全局代理。",
        json_schema_extra=ui("使用代理"),
    )


class TwitterSettings(PlatformSettings):
    """X / Twitter 帖子和视频解析设置。"""

    __ui_label__ = "X / Twitter 解析器"
    __ui_order__ = 130

    use_proxy: bool = Field(
        default=True,
        description="X / Twitter 请求是否使用全局代理。",
        json_schema_extra=ui("使用代理"),
    )


class AcfunSettings(PlatformSettings):
    """AcFun 视频和文章解析设置。"""

    __ui_label__ = "A 站解析器"
    __ui_order__ = 140


class NcmSettings(PlatformSettings):
    """网易云音乐歌曲和分享链接解析设置。"""

    __ui_label__ = "网易云音乐解析器"
    __ui_order__ = 150


class NgaSettings(PlatformSettings):
    """NGA 帖子解析设置。"""

    __ui_label__ = "NGA 解析器"
    __ui_order__ = 160


class AllcppSettings(PlatformSettings):
    """CPP 无差别同人站图文解析设置。"""

    __ui_label__ = "CPP 无差别同人站解析器"
    __ui_order__ = 170

    show_work_content: bool = Field(
        default=False,
        description="解析结果中显示作品图文正文。",
        json_schema_extra=ui("显示作品正文"),
    )
    text_max_length: int = Field(
        default=100,
        description="文字类图文消息最多保留的字数。",
        json_schema_extra=ui("文字消息最大字数"),
        gt=0,
    )


class MetubeSettings(PlatformSettings):
    """MeTube 视频下载服务设置。"""

    __ui_label__ = "MeTube 解析器"
    __ui_order__ = 180

    metube_url: str = Field(
        default="http://127.0.0.1:8081",
        description="MeTube 服务的访问地址。",
        json_schema_extra=ui("MeTube 服务地址", placeholder="http://127.0.0.1:8081"),
    )
    video_quality: str = Field(
        default="720",
        description="请求 MeTube 下载的视频清晰度上限。",
        json_schema_extra=ui(
            "清晰度上限",
            placeholder="720",
            hint="可填写 240、360、480、720、1080、best 或 worst。",
        ),
    )
    video_codec: str = Field(
        default="h264",
        description="MeTube 输出视频的目标编码。",
        json_schema_extra=ui(
            "目标视频编码",
            placeholder="h264",
            hint="常用值：h264、h265、av1、vp9。",
        ),
    )
    video_format: str = Field(
        default="mp4",
        description="MeTube 输出视频的目标容器格式。",
        json_schema_extra=ui(
            "目标视频格式", placeholder="mp4", hint="常用值：mp4、mkv、webm。"
        ),
    )
    wait_timeout: int = Field(
        default=600,
        description="等待 MeTube 完成下载和转码的总超时时间，单位为秒。",
        json_schema_extra=ui("任务总超时（秒）"),
        gt=0,
    )
    delete_after_fetch: bool = Field(
        default=True,
        description="取回文件后删除 MeTube 服务中的对应任务记录。",
        json_schema_extra=ui("取回后删除任务"),
    )


class Settings(PluginConfigBase):
    """万能链接解析器配置。"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    general: General = Field(default_factory=General)
    bilibili: BilibiliSettings = Field(default_factory=BilibiliSettings)
    douyin: DouyinSettings = Field(default_factory=DouyinSettings)
    kuaishou: KuaishouSettings = Field(default_factory=KuaishouSettings)
    qzone: QzoneSettings = Field(default_factory=QzoneSettings)
    shipinhao: ShipinhaoSettings = Field(default_factory=ShipinhaoSettings)
    weibo: WeiboSettings = Field(default_factory=WeiboSettings)
    xhs: XhsSettings = Field(default_factory=XhsSettings)
    xiaoheihe: XiaoheiheSettings = Field(default_factory=XiaoheiheSettings)
    zhihu: ZhihuSettings = Field(default_factory=ZhihuSettings)
    tiktok: TiktokSettings = Field(default_factory=TiktokSettings)
    youtube: YoutubeSettings = Field(default_factory=YoutubeSettings)
    instagram: InstagramSettings = Field(default_factory=InstagramSettings)
    twitter: TwitterSettings = Field(default_factory=TwitterSettings)
    acfun: AcfunSettings = Field(default_factory=AcfunSettings)
    ncm: NcmSettings = Field(default_factory=NcmSettings)
    nga: NgaSettings = Field(default_factory=NgaSettings)
    allcpp: AllcppSettings = Field(default_factory=AllcppSettings)
    metube: MetubeSettings = Field(default_factory=MetubeSettings)
