# 万能链接解析器 · MaiBot 版

> **来源声明**：本项目是从 [饰乐（Zhalstar）的 AstrBot 万能解析器](https://github.com/Zhalstar/astrbot_plugin_parser) **适配移植**而来的非官方 MaiBot 版本，并非原作者面向 MaiBot 发布的官方版本。原项目的解析引擎、解析器与渲染资源版权归原作者及贡献者所有，本项目继续按 AGPL-3.0 发布。完整说明见 [NOTICE](NOTICE)。

把饰乐的 AstrBot 万能解析器 v1.6.2 移植到麦麦的原生插件 SDK；不需要安装或运行 AstrBot。目标版本为 **MaiBot 1.4.9（1.4.x）、SDK 2.23.x、Python 3.12+**。使用旧版 `BasePlugin` 的 MaiBot 0.x 不能直接加载。

## 安装与第一次使用

1. 把整个 `maibot_plugin_parser` 目录放进 **MaiBot 实例**的 `plugins` 目录。如果拿到的是 ZIP，直接解压到 `plugins`；检查只有一层：`plugins/maibot_plugin_parser/_manifest.json` 应与 `plugin.py` 同级。
2. 在插件管理中启用 **万能链接解析器**。MaiBot 1.4.9+ 会自动读取 `_manifest.json`，联合解析并把缺少的 Python 包安装到运行环境，随后自动恢复加载；无需提前手工执行 `pip install`。首次安装显示“宿主正在准备插件依赖”属于正常流程。
3. 仅在使用不支持依赖流水线的旧环境或手动部署时，才需要按实例环境安装 `requirements.txt`：

   ```sh
   uv pip install --python /MaiMBot/.venv/bin/python -r plugins/maibot_plugin_parser/requirements.txt
   ```

   不要单独安装 `maibot-plugin-sdk`，它由 MaiBot 宿主提供；插件包也没有把它声明为可安装依赖，以免替换共享环境中的 SDK。
4. 视频合并和转码会优先调用系统 `ffmpeg`，缺失时自动使用 `imageio-ffmpeg` 附带的二进制，因此不再要求手工安装系统 `ffmpeg`。`ffprobe` 也是可选的。部分 YouTube/Metube 格式仍可能需要 Node.js，但普通图文和 B 站等解析不依赖它。
5. 默认使用 **`auto`（自动识别）**，可按会话自动适配 NapCat / SnowLuma / OneBot，以及 MaiBot 仓库内置的 **QQ 官方（`qq_official`）**、**Telegram（`telegram`）** 和 **微信 ClawBot（`weixin_clawbot`）** 适配器；也可在 `general.adapter_mode` 中手工指定。
6. 在私聊或群里发一条**公开可访问**的 B 站视频链接。默认无需加命令或 @；普通聊天不拦截。发相同链接测试时注意默认有 **300 秒**的会话内防抖。

## 平台与配置

默认启用 **B 站、抖音、快手、微博、小红书、小黑盒**。另有 A 站、CPP 无差别同人站、QQ 空间、微信视频号、知乎、TikTok、YouTube、Instagram、X/Twitter、网易云音乐、NGA、MeTube 共 12 个可选解析器。每个平台有独立的 `enable`、`use_proxy` 和平台专属设置；YouTube 与 MeTube 同时开启时优先选择 MeTube。平台注册不等于所有链接都可用，实际下载受站点权限、Cookie、网络及服务状态影响。

优先在麦麦 WebUI 修改配置；配置节、字段标题、说明和提示均已汉化。手动编辑时，使用首次加载生成的插件目录内 `config.toml`。以下是**已有字段的示例值**，不要把同名 TOML 节重复追加到文件末尾：

```toml
[general]
adapter_mode = "auto"
admins = ["qq:12345678"] # 换为实际管理员的平台和账号；默认为空
require_at_in_group = false
enable_reply_parse = false
enable_emoji_reaction = true
show_download_fail_tip = true
show_parse_fail_tip = true
auto_compress_video = true
send_timeout = 300
cache_retention_hours = 24
whitelist = []            # 填 MaiBot 的 session_id，不是群号或 AstrBot 会话串
blacklist = []

[zhihu]
enable = true
```

- **命令**：授权管理员可用 `/解析状态` 查询当前会话 ID、适配器、启用平台数、贴表情仲裁和发送超时；`/关闭解析`、`/开启解析` 的效果跨重启保留。配置黑名单优先于白名单，命令不会覆盖配置中的限制。管理员按 `平台:用户ID` 精确区分；Host 已认证的本地操作员也可管理。
- **B 站登录**：管理员在**私聊**发送 `/登录B站` 或 `/blogin` 扫码。需要登录态的平台也可以在对应配置节填写自己的 Cookie。运行数据位于实例的 `data/plugins/local.media-parser/`；Cookie、二维码和配置不要公开。缓存清理只针对 `cache`，不会清除登录态。
- **分享卡片 / 引用**：能从结构化 JSON、小程序卡片或适配器保留的分享文字提取链接。开启 `enable_reply_parse` 后，支持解析引用中实际附带的文字；若适配器只传了消息 ID，不会凭空还原原文。专门 @ 其他人的消息会跳过。
- **媒体发送与多适配器**：
  - **NapCat / SnowLuma / OneBot**：支持合并转发、图片、语音、视频和文件；20 MiB 以内走内联发送，更大媒体在开启 `shared_media_paths` 时走共享路径，否则自动通过 NapCat `upload_file_stream` 分片流式上传，无需跨容器挂载目录即可发送大视频。
  - **QQ 官方（内置）**：按顺序逐项发送文本、图片、语音、MP4 视频与文件；不支持的语音格式自动降级为文件；视频超出内联上限时可通过 `auto_compress_video` 自动压缩后发送。
  - **Telegram（内置）**：支持文本、图片、语音，多图自动通过转发节点合并为相册；不支持的视频/文件自动取消下载并改发预览卡片，支持提取转发消息中的链接。
  - **微信 ClawBot（内置）与基础模式**：发送文本、图片和预览卡片，自动跳过不支持的媒体类型。
  - **失败提示开关**：`general.show_download_fail_tip` 控制媒体获取/超限/不支持提示，`general.show_parse_fail_tip` 控制链接解析失败提示；关闭后静默跳过，不向聊天发送报错文本。
  - 媒体发送等待适配器确认的最长时间由 `general.send_timeout` 控制，默认 **300 秒**；失败时不会立即回退成带视频链接的文字消息，避免适配器延迟送达时出现“先链接、后视频”。自动缓存清理只删除超过 `general.cache_retention_hours`（默认 24 小时）未修改的文件。
- **模型工具**：`parse_media_url` 只在有会话上下文时发送，遵守相同的黑白名单。其他插件如需调用，可手动打开 `general.enable_plugin_api`，使用 `ctx.api.call("local.media-parser.parse_and_send", version="1", url=..., stream_id=...)`。跨进程只返回状态，不传旧版带本地文件和异步任务的 `ParseResult` 对象。
- **贴表情与多机器人**：NapCat 群聊自动解析会恢复原项目的表情仲裁：使用 QQ 表情 289 占位、124 确认胜出，并给触发解析的用户消息贴表情。默认开启，可在配置 `general.enable_emoji_reaction` 关闭；适配器未提供贴表情 API 时自动跳过仲裁，不影响正常解析。

## 验证

在本插件目录执行 `python -m unittest discover -s tests -v`。测试使用真实 SDK、临时数据目录和模拟的站点/发送回执，不会登录账号或向真实聊天发消息。

已使用 MaiBot 1.4.9 的官方插件加载器和依赖流水线验证清单、组件、生命周期及缺失依赖自动安装，并离线对照 NapCat 和 QQ 官方适配器编码器验证图片、语音、文件、视频的出站结构。真实站点下载和机器人账号投递仍需在部署环境确认。

## 原作与许可

本适配项目基于 [饰乐（Zhalstar）的 AstrBot 万能解析器](https://github.com/Zhalstar/astrbot_plugin_parser) v1.6.2 移植，不是原作者的官方 MaiBot 发布版本。

- 原项目：`astrbot_plugin_parser` / 万能解析器
- 原作者：饰乐（Zhalstar）
- 原项目地址：https://github.com/Zhalstar/astrbot_plugin_parser
- 许可证：GNU Affero General Public License v3.0（AGPL-3.0）

本适配版保留了原项目的解析器、渲染资源与 `LICENSE`，并针对 MaiBot 1.4.x、插件 SDK 2.x、配置界面和依赖安装流程进行了适配修改。完整来源与修改声明见 [NOTICE](NOTICE)。