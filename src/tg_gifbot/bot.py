import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import tempfile

from telegram import InputFile, ReplyParameters, Update
from telegram.error import RetryAfter, TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from .config import Settings
from .errors import UserError
from .media import Pipeline
from .urls import Post, extract_post

logger = logging.getLogger(__name__)
HELP = ("发送一条公开的 X / Twitter 贴文链接，我会回复可下载的 GIF 文件"
        "以及可选的动图预览。\n"
        "默认每条贴文最多处理 20 个视频或动图，单媒体不超过 30 秒；具体限制见 /status。\n"
        "/whoami 查看你的用户 ID\n/status 查看任务状态")


class RedactingFormatter(logging.Formatter):
    def __init__(self, token):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.token = token

    def format(self, record):
        text = super().format(record)
        if self.token:
            text = text.replace(self.token, "[REDACTED]")
        text = re.sub(r"(https?://api\.telegram\.org/(?:file/)?bot)[^/\s]+",
                      r"\1[REDACTED]", text)
        return re.sub(r"((?:https?|socks5h?)://)[^/\s:@]+:[^/\s@]+@", r"\1[REDACTED]@", text)


def configure_logging(settings):
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(settings.token))
    logging.basicConfig(level=settings.log_level, handlers=[handler], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


@dataclass
class Job:
    post: Post
    message: object
    status: object


class BotService:
    def __init__(self, settings: Settings, pipeline=None):
        self.settings = settings
        self.pipeline = pipeline or Pipeline(settings)
        self.queue = asyncio.Queue(maxsize=settings.queue_size)
        self.admission = asyncio.Lock()
        self.tasks = []
        self.active = 0
        self.closing = False

    @staticmethod
    def private(update):
        return bool(update.effective_chat and update.effective_chat.type == "private"
                    and update.effective_user and update.effective_message)

    def authorized(self, update):
        return (self.private(update)
                and update.effective_user.id in self.settings.allowed_user_ids)

    async def identity(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.private(update):
            await update.effective_message.reply_text(
                f"你的 Telegram 用户 ID：{update.effective_user.id}\n"
                "服务器管理员需将此 ID 加入 ALLOWED_USER_IDS 后才能处理链接。")

    async def help(self, update, context):
        if self.authorized(update):
            await update.effective_message.reply_text(HELP)
        else:
            await self.identity(update, context)

    async def status(self, update, context):
        if not self.authorized(update):
            return await self.identity(update, context)
        await update.effective_message.reply_text(
            f"处理中：{self.active}；排队：{self.queue.qsize()}/{self.settings.queue_size}。\n"
            f"单贴媒体上限：{self.settings.max_media}；"
            f"时长上限：{self.settings.max_duration} 秒；"
            f"GIF 上传上限：{self.settings.max_upload_bytes // (1024 * 1024)} MiB。")

    async def enqueue(self, update, context):
        if not self.private(update):
            return
        if not self.authorized(update):
            return await self.identity(update, context)
        message = update.effective_message
        hidden = [entity.url for entity in (message.entities or [])
                  if entity.type == "text_link" and entity.url]
        try:
            post = extract_post(message.text or "", hidden)
        except UserError as exc:
            return await message.reply_text(str(exc))
        async with self.admission:
            if self.closing:
                return await message.reply_text("服务正在停止，请稍后重试。")
            if self.queue.full():
                return await message.reply_text("任务队列已满，请等当前任务完成后重试。")
            status = await message.reply_text("已加入队列，稍后开始解析贴文。")
            self.queue.put_nowait(Job(post, message, status))

    async def start(self, app):
        self.settings.work_dir.mkdir(parents=True, exist_ok=True)
        self.tasks = [asyncio.create_task(self.worker(app), name=f"gif-worker-{index}")
                      for index in range(self.settings.workers)]
        if not self.settings.allowed_user_ids:
            logger.warning("ALLOWED_USER_IDS is empty: identity-only mode; all downloads denied")
        logger.info("Started %s workers; queue capacity %s",
                    self.settings.workers, self.settings.queue_size)

    async def stop(self, app):
        self.closing = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        pending = []
        while not self.queue.empty():
            pending.append(self.queue.get_nowait())
            self.queue.task_done()
        await asyncio.gather(
            *(self.edit_status(job, "服务已停止；请在服务恢复后重新发送链接。")
              for job in pending), return_exceptions=True,
        )
        self.tasks.clear()

    @staticmethod
    async def edit_status(job, text):
        try:
            await asyncio.wait_for(job.status.edit_text(text), timeout=3)
        except (TelegramError, TimeoutError):
            logger.warning("Could not update a status message")

    @staticmethod
    async def send_file(method, path, *, parameter, filename, **kwargs):
        # Only retry explicit flood-control responses, not uncertain upload failures.
        for attempt in range(3):
            try:
                with path.open("rb") as handle:
                    return await method(**{
                        parameter: InputFile(handle, filename=filename, read_file_handle=False),
                        **kwargs,
                    })
            except RetryAfter as exc:
                if attempt == 2:
                    raise
                delay = exc.retry_after
                if hasattr(delay, "total_seconds"):
                    delay = delay.total_seconds()
                logger.warning("Telegram requested a flood-control wait before retrying upload")
                # Reopen the file on the next attempt so its stream starts at byte zero.
                await asyncio.sleep(max(0, float(delay)) + 0.25)

    async def process_job(self, app, job):
        await self.edit_status(job, "正在解析 X 贴文……")
        count, failures = 0, []
        # Per-job cookies, downloads and GIFs are deleted on success, error or cancellation.
        with tempfile.TemporaryDirectory(prefix="job-", dir=self.settings.work_dir) as tmp:
            directory = Path(tmp)
            media_items = await self.pipeline.extract(job.post, directory)
            for index, media in enumerate(media_items, 1):
                # Keep disk usage bounded to one prepared media item per worker.
                with tempfile.TemporaryDirectory(prefix=f"media-{index}-", dir=directory) as media_tmp:
                    try:
                        await self.edit_status(job, f"正在处理第 {index}/{len(media_items)} 个媒体……")
                        gif, preview, info = await self.pipeline.prepare(media, Path(media_tmp) / "files")
                    except UserError as exc:
                        failures.append(str(exc))
                        continue
                    reply = ReplyParameters(message_id=job.message.message_id,
                                            allow_sending_without_reply=True)
                    timeout = self.settings.upload_timeout
                    # Send the real GIF first. Preview failure never prevents document delivery.
                    await self.send_file(
                        app.bot.send_document, gif, parameter="document",
                        filename=f"x-{job.post.id}-{index}.gif", chat_id=job.message.chat_id,
                        disable_content_type_detection=True,
                        caption=f"GIF {index}\n{job.post.url}", reply_parameters=reply,
                        write_timeout=timeout, read_timeout=timeout,
                    )
                    count += 1
                    if preview:
                        try:
                            await self.send_file(
                                app.bot.send_animation, preview, parameter="animation",
                                filename=f"x-{job.post.id}-{index}.mp4", chat_id=job.message.chat_id,
                                caption="动图预览", reply_parameters=reply,
                                write_timeout=timeout, read_timeout=timeout,
                            )
                        except TelegramError:
                            logger.warning("Optional Telegram preview upload failed")
        if count:
            text = f"完成，已发送 {count} 个 GIF 文件。"
            if failures:
                text += f"\n另有 {len(failures)} 个媒体未处理：" + failures[0]
            await self.edit_status(job, text)
        else:
            raise UserError(failures[0] if failures else "没有找到可处理的媒体。")

    async def worker(self, app):
        while True:
            job = await self.queue.get()
            self.active += 1
            try:
                async with asyncio.timeout(self.settings.job_timeout):
                    await self.process_job(app, job)
            except asyncio.CancelledError:
                await self.edit_status(job, "任务因服务停止而取消，请稍后重新发送链接。")
                raise
            except UserError as exc:
                await self.edit_status(job, str(exc))
            except TimeoutError:
                await self.edit_status(job, "任务处理超时，请选择较短的媒体或稍后重试。")
            except TelegramError:
                logger.exception("Telegram upload failed")
                await self.edit_status(job, "Telegram 上传未能确认完成，请检查聊天后再决定是否重试。")
            except Exception:
                logger.exception("Unexpected processing error")
                await self.edit_status(job, "处理失败，请联系管理员查看服务日志。")
            finally:
                self.active -= 1
                self.queue.task_done()


def build_application(settings: Settings):
    service = BotService(settings)
    builder = (Application.builder().token(settings.token).concurrent_updates(8)
               .connect_timeout(20).read_timeout(30).write_timeout(settings.upload_timeout)
               .get_updates_read_timeout(40).get_updates_connect_timeout(20)
               .post_init(service.start).post_stop(service.stop))
    if settings.telegram_proxy:
        builder = builder.proxy(settings.telegram_proxy).get_updates_proxy(settings.telegram_proxy)
    app = builder.build()
    app.bot_data["service"] = service
    app.add_handler(CommandHandler(["start", "help"], service.help, filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("whoami", service.identity, filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("status", service.status, filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("gif", service.enqueue, filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, service.enqueue))

    async def on_error(update, context):
        logger.error("Telegram update handler failed", exc_info=context.error)

    app.add_error_handler(on_error)
    return app
