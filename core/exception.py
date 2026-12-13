class ParseException(Exception):
    """异常基类"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class TipException(ParseException):
    """提示异常"""

    pass


class DownloadException(ParseException):
    """下载异常"""

    def __init__(self, message: str | None = None):
        super().__init__(message or "媒体下载失败")


class DownloadLimitException(DownloadException):
    """下载超过限制异常"""

    pass


class SizeLimitException(DownloadLimitException):
    """下载大小超过限制异常"""

    def __init__(self):
        super().__init__("媒体大小超过配置限制，取消下载")


class DurationLimitException(DownloadLimitException):
    """下载时长超过限制异常"""

    def __init__(self):
        super().__init__("媒体时长超过配置限制，取消下载")


class UnsupportedMediaException(DownloadLimitException):
    """当前适配器不支持该媒体类型"""

    def __init__(self, kind: str = "", adapter: str = ""):
        detail = f"当前适配器({adapter})不支持发送 {kind} 类型媒体" if kind or adapter else "当前适配器不支持该媒体类型"
        super().__init__(detail)
        self.kind = kind
        self.adapter = adapter


class TransferLimitException(DownloadLimitException):
    """媒体超过当前适配器传输大小限制"""

    def __init__(self, size_bytes: int = 0, limit_bytes: int = 0):
        if size_bytes and limit_bytes:
            msg = f"媒体体积 {size_bytes / 1024 / 1024:.1f} MB 超过当前适配器传输上限 {limit_bytes / 1024 / 1024:.1f} MB"
        else:
            msg = "媒体体积超过当前适配器传输上限"
        super().__init__(msg)
        self.size_bytes = size_bytes
        self.limit_bytes = limit_bytes


class ZeroSizeException(DownloadException):
    """下载大小为 0 异常"""

    def __init__(self):
        super().__init__("媒体大小为 0, 取消下载")


class RedirectException(DownloadException):
    """下载重定向异常"""

    def __init__(self):
        super().__init__("媒体链接重定向时出现异常")
