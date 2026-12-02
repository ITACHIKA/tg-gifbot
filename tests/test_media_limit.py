import asyncio
from datetime import timedelta
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telegram.error import RetryAfter, TimedOut

from tg_gifbot.bot import BotService, Job
from tg_gifbot.config import Settings
from tg_gifbot.errors import UserError
from tg_gifbot.media import Pipeline, extract_media, select_media
from tg_gifbot.process import Result, run_process
from tg_gifbot.urls import Post, parse_post_url


def metadata(count=21):
    return {"_type": "playlist", "entries": [
        {"duration": 0.4, "formats": [{
            "ext": "mp4", "url": f"https://video.twimg.com/{index}.mp4", "height": 90,
        }]} for index in range(count)
    ]}


class MediaLimitTests(unittest.TestCase):
    def test_default_and_configurable_media_limit(self):
        self.assertEqual(Settings().max_media, 20)
        self.assertEqual(Settings.from_env({}, require_token=False).max_media, 20)
        for limit in (1, 4, 20):
            self.assertEqual(Settings.from_env(
                {"MAX_MEDIA_PER_POST": str(limit)}, require_token=False).max_media, limit)
        for limit in (0, 21):
            with self.assertRaises(ValueError):
                Settings.from_env({"MAX_MEDIA_PER_POST": str(limit)}, require_token=False)

    def test_extended_job_budget_and_existing_overrides(self):
        self.assertEqual(Settings().job_timeout, 3000)
        self.assertEqual(Settings.from_env({}, require_token=False).job_timeout, 3000)
        self.assertEqual(Settings.from_env(
            {"JOB_TIMEOUT_SECONDS": "600"}, require_token=False).job_timeout, 600)
        self.assertEqual(Settings.from_env(
            {"JOB_TIMEOUT_SECONDS": "7200"}, require_token=False).job_timeout, 7200)
        with self.assertRaises(ValueError):
            Settings.from_env({"JOB_TIMEOUT_SECONDS": "7201"}, require_token=False)

    def test_attachment_links_support_indices_one_through_twenty(self):
        for kind in ("video", "photo"):
            for index in (1, 4, 5, 9, 10, 19, 20):
                with self.subTest(kind=kind, index=index):
                    self.assertEqual(parse_post_url(
                        f"https://x.com/a/status/123/{kind}/{index}").id, "123")
            for index in (0, 21, 99):
                with self.subTest(kind=kind, index=index), self.assertRaises(UserError):
                    parse_post_url(f"https://x.com/a/status/123/{kind}/{index}")

    def test_selection_keeps_twenty_and_preserves_lower_operator_limit(self):
        selected = select_media(metadata(), Settings())
        self.assertEqual(len(selected), 20)
        self.assertTrue(selected[-1].url.endswith("/19.mp4"))
        self.assertEqual(len(select_media(metadata(), Settings(max_media=4))), 4)


class BatchAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_extractor_passes_twenty_to_yt_dlp_and_returns_twenty(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("tg_gifbot.media.run_process", return_value=Result(
                    json.dumps(metadata()).encode(), b"")) as run:
                items = await extract_media(Post("123"), Path(tmp), Settings())
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("--playlist-end") + 1], "20")
            self.assertEqual(len(items), 20)

    async def test_retry_after_reopens_consumed_file(self):
        for retry_delay in (1, timedelta(seconds=1)):
            with self.subTest(retry_delay=retry_delay), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "file.gif"
                path.write_bytes(b"GIF89a-content")
                received = []

                async def send(**kwargs):
                    received.append(kwargs["document"].input_file_content.read())
                    if len(received) == 1:
                        raise RetryAfter(retry_delay)

                with patch("tg_gifbot.bot.asyncio.sleep", new_callable=AsyncMock) as sleep:
                    await BotService.send_file(send, path, parameter="document", filename="x.gif")
                self.assertEqual(received, [b"GIF89a-content", b"GIF89a-content"])
                sleep.assert_awaited_once_with(1.25)

    async def test_ambiguous_upload_timeout_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file.gif"
            path.write_bytes(b"GIF89a")
            send = AsyncMock(side_effect=TimedOut("test"))
            with self.assertRaises(TimedOut):
                await BotService.send_file(send, path, parameter="document", filename="x.gif")
            send.assert_awaited_once()

    async def test_flood_retry_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "file.gif"
            path.write_bytes(b"GIF89a")
            send = AsyncMock(side_effect=RetryAfter(1))
            with patch("tg_gifbot.bot.asyncio.sleep", new_callable=AsyncMock):
                with self.assertRaises(RetryAfter):
                    await BotService.send_file(send, path, parameter="document", filename="x.gif")
            self.assertEqual(send.await_count, 3)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class TwentyMediaIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_real_conversions_and_uploads_with_per_item_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = Settings(work_dir=root / "jobs", gif_edge=128, gif_fps=5)
            settings.check_runtime()
            source = root / "fixture.mp4"
            await run_process([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=5", "-t", "0.4",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "1", source,
            ], timeout=20, label="fixture")
            previous_dirs = []

            async def download(media, destination, config):
                self.assertTrue(all(not path.exists() for path in previous_dirs))
                previous_dirs.append(destination.parent)
                shutil.copyfile(source, destination)

            pipeline = Pipeline(settings)
            pipeline.extract = AsyncMock(return_value=select_media(metadata(20), settings))
            gif_names, preview_names = [], []

            async def send_document(**kwargs):
                attachment = kwargs["document"]
                self.assertIn(attachment.input_file_content.read(6), (b"GIF87a", b"GIF89a"))
                self.assertTrue(kwargs["disable_content_type_detection"])
                gif_names.append(attachment.filename)

            async def send_animation(**kwargs):
                attachment = kwargs["animation"]
                self.assertEqual(attachment.input_file_content.read(8)[4:8], b"ftyp")
                preview_names.append(attachment.filename)

            app = SimpleNamespace(bot=SimpleNamespace(
                send_document=AsyncMock(side_effect=send_document),
                send_animation=AsyncMock(side_effect=send_animation)))
            status = SimpleNamespace(edit_text=AsyncMock())
            message = SimpleNamespace(chat_id=7, message_id=10)
            with patch("tg_gifbot.media.download_media", side_effect=download):
                await asyncio.wait_for(BotService(settings, pipeline).process_job(
                    app, Job(Post("123"), message, status)), timeout=120)
            self.assertEqual(len(gif_names), 20)
            self.assertEqual(len(preview_names), 20)
            self.assertEqual(gif_names[-1], "x-123-20.gif")
            self.assertEqual(len(set(gif_names)), 20)
            self.assertEqual(list(settings.work_dir.iterdir()), [])
            self.assertIn("20", status.edit_text.call_args.args[0])
