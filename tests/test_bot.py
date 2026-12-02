import asyncio
import logging
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from telegram.error import TelegramError

from tg_gifbot.bot import BotService, Job, RedactingFormatter, build_application
from tg_gifbot.config import Settings
from tg_gifbot.errors import UserError
from tg_gifbot.media import Media, VideoInfo
from tg_gifbot.urls import Post


def update(user_id=7, chat_type="private"):
    status = SimpleNamespace(edit_text=AsyncMock())
    message = SimpleNamespace(
        text="https://x.com/a/status/123", entities=[], chat_id=7, message_id=10,
        reply_text=AsyncMock(return_value=status),
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(type=chat_type),
        effective_user=SimpleNamespace(id=user_id), effective_message=message,
    )


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthorized_user_cannot_submit_job(self):
        service = BotService(Settings(allowed_user_ids=frozenset({7})))
        item = update(user_id=8)
        await service.enqueue(item, None)
        self.assertTrue(service.queue.empty())
        self.assertIn("ID", item.effective_message.reply_text.call_args.args[0])

    async def test_group_messages_are_ignored(self):
        service = BotService(Settings(allowed_user_ids=frozenset({7})))
        item = update(chat_type="group")
        await service.enqueue(item, None)
        item.effective_message.reply_text.assert_not_called()

    async def test_queue_capacity_is_enforced(self):
        service = BotService(Settings(allowed_user_ids=frozenset({7}), queue_size=1))
        await service.enqueue(update(), None)
        second = update()
        await service.enqueue(second, None)
        self.assertEqual(service.queue.qsize(), 1)
        self.assertIn("队列已满", second.effective_message.reply_text.call_args.args[0])

    async def test_document_is_sent_and_temp_files_cleaned_after_preview_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Settings(work_dir=Path(tmp))
            async def prepare(media, directory):
                directory.mkdir()
                gif, preview = directory / "a.gif", directory / "a.mp4"
                gif.write_bytes(b"GIF89a")
                preview.write_bytes(b"preview")
                return gif, preview, VideoInfo(2, 160, 90, "h264", False)
            pipeline = SimpleNamespace(
                extract=AsyncMock(return_value=[Media("https://video.twimg.com/a.mp4")]),
                prepare=AsyncMock(side_effect=prepare))
            service = BotService(config, pipeline)
            app = SimpleNamespace(bot=SimpleNamespace(
                send_document=AsyncMock(), send_animation=AsyncMock(side_effect=TelegramError("test"))))
            item = update()
            await service.process_job(app, Job(Post("123"), item.effective_message,
                                              item.effective_message.reply_text.return_value))
            app.bot.send_document.assert_awaited_once()
            self.assertTrue(app.bot.send_document.call_args.kwargs["disable_content_type_detection"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    async def test_worker_handles_error_without_leaking_job_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            pipeline = SimpleNamespace(extract=AsyncMock(side_effect=UserError("test failure")))
            service = BotService(Settings(work_dir=Path(tmp)), pipeline)
            app = SimpleNamespace()
            item = update()
            status = item.effective_message.reply_text.return_value
            await service.start(app)
            service.queue.put_nowait(Job(Post("123"), item.effective_message, status))
            await asyncio.wait_for(service.queue.join(), timeout=2)
            self.assertEqual(service.active, 0)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(status.edit_text.call_args.args[0], "test failure")
            await service.stop(app)

    async def test_application_builds_without_network_access(self):
        app = build_application(Settings(token="123456:abcdefghijklmnopqrstuvwxyz123456"))
        self.assertIn("service", app.bot_data)

    async def test_log_formatter_redacts_token_and_proxy_password(self):
        token = "123456:abcdefghijklmnopqrstuvwxyz123456"
        record = logging.LogRecord(
            "test", logging.ERROR, "", 0,
            f"https://api.telegram.org/bot{token}/getUpdates http://u:p@proxy/ socks5://u:p@proxy/", (), None)
        text = RedactingFormatter(token).format(record)
        self.assertNotIn(token, text)
        self.assertNotIn("u:p", text)
