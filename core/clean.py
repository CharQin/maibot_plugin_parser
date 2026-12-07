import asyncio
import time

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import PluginConfig
from .log import logger


class CacheCleaner:
    """每天删除过期缓存文件，保留正在下载或发送的媒体。"""

    JOBNAME = "CacheCleaner"

    def __init__(self, config: PluginConfig):
        self.cfg = config
        self.scheduler = AsyncIOScheduler(timezone=self.cfg.timezone)
        self.scheduler.start()
        self.register_task()
        logger.info(f"{self.JOBNAME} 已启动，任务周期：{self.cfg.clean_cron}")

    def register_task(self):
        try:
            self.trigger = CronTrigger.from_crontab(
                self.cfg.clean_cron, timezone=self.cfg.timezone
            )
            self.scheduler.add_job(
                func=self._clean_plugin_cache,
                trigger=self.trigger,
                name=f"{self.JOBNAME}_scheduler",
                max_instances=1,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[{self.JOBNAME}] Cron 格式错误：{exc}")

    async def _clean_plugin_cache(self) -> None:
        """删除超过保留时长的文件，不直接移除缓存目录。"""

        deleted = await asyncio.to_thread(self._clean_expired_files)
        logger.info(f"缓存清理完成，删除 {deleted} 个过期文件")

    def _clean_expired_files(self) -> int:
        cache_dir = self.cfg.cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - self.cfg.cache_retention_hours * 3600
        deleted = 0

        for path in sorted(cache_dir.rglob("*"), reverse=True):
            if not (path.is_file() or path.is_symlink()):
                continue
            try:
                if path.stat().st_mtime <= cutoff:
                    path.unlink(missing_ok=True)
                    deleted += 1
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning(f"删除缓存文件失败：{path.name}：{exc}")

        for path in sorted(
            (item for item in cache_dir.rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            try:
                path.rmdir()
            except OSError:
                pass
        return deleted

    async def stop(self):
        self.scheduler.remove_all_jobs()
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        logger.info(f"[{self.JOBNAME}] 已停止")
