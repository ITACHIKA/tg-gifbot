import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import httpx

from tg_gifbot.config import Settings
from tg_gifbot.errors import UserError
from tg_gifbot.media import Media, check_media_url, download_media, select_media
from tg_gifbot.process import run_process
from tg_gifbot.urls import extract_post, parse_post_url


class UrlTests(unittest.TestCase):
    def test_normalizes_share_urls(self):
        for url in (
            "https://x.com/example/status/123456789?s=20",
            "https://mobile.twitter.com/example/status/123456789/video/1",
            "https://x.com/i/web/status/123456789",
        ):
            self.assertEqual(parse_post_url(url).url, "https://x.com/i/status/123456789")

    def test_rejects_other_hosts_credentials_ports_and_paths(self):
        for url in (
            "https://x.com.evil.test/a/status/1", "https://evilx.com/a/status/1",
            "https://x.com@127.0.0.1/a/status/1", "https://u:p@x.com/a/status/1",
            "https://x.com:8443/a/status/1", "file:///a/status/1",
            "https://x.com/example", "https://x.com/a/status/0",
            "https://x.com/a/status/1/../../private", "https://x.com/a/status/%31",
        ):
            with self.subTest(url=url), self.assertRaises(UserError):
                parse_post_url(url)

    def test_one_post_per_message_and_hidden_links(self):
        self.assertEqual(extract_post("看这里", ["https://x.com/a/status/9"]).id, "9")
        self.assertEqual(extract_post("https://x.com/a/status/9。 https://twitter.com/a/status/9").id, "9")
        with self.assertRaises(UserError):
            extract_post("https://x.com/a/status/1 https://x.com/a/status/2")
        with self.assertRaises(UserError):
            extract_post("https://example.com/a/status/1")


class ConfigTests(unittest.TestCase):
    def test_empty_allowlist_is_identity_only(self):
        config = Settings.from_env({}, require_token=False)
        self.assertFalse(config.allowed_user_ids)

    def test_parses_allowlist_and_rejects_unsafe_limits(self):
        config = Settings.from_env({"ALLOWED_USER_IDS": "123, 456 123"}, require_token=False)
        self.assertEqual(config.allowed_user_ids, frozenset({123, 456}))
        for env in ({"MAX_UPLOAD_MIB": "50"}, {"WORKERS": "0"},
                    {"ALLOWED_USER_IDS": "-2"}, {"SEND_PREVIEW": "maybe"}):
            with self.subTest(env=env), self.assertRaises(ValueError):
                Settings.from_env(env, require_token=False)

    def test_token_file_and_token_not_exposed_in_repr(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            token = "123456:abcdefghijklmnopqrstuvwxyz123456"
            path.write_text(token + "\n")
            config = Settings.from_env({"BOT_TOKEN_FILE": str(path)})
            self.assertEqual(config.token, token)
            self.assertNotIn(token, repr(config))
            with self.assertRaises(ValueError):
                Settings.from_env({"BOT_TOKEN": token, "BOT_TOKEN_FILE": str(path)})

    def test_run_requires_token(self):
        with self.assertRaises(ValueError):
            Settings.from_env({})


class SelectionTests(unittest.TestCase):
    def test_selects_best_direct_mp4_and_rejects_external_media(self):
        info = {"formats": [
            {"ext": "mp4", "url": "https://video.twimg.com/low.mp4", "height": 240},
            {"ext": "mp4", "url": "https://video.twimg.com/high.mp4", "height": 720},
            {"ext": "mp4", "url": "https://127.0.0.1/internal.mp4", "height": 4096},
            {"ext": "mp4", "url": "https://video.twimg.com/live.m3u8", "protocol": "m3u8_native"},
        ]}
        self.assertTrue(select_media(info, Settings())[0].url.endswith("high.mp4"))

    def test_playlist_is_bounded_and_headers_are_filtered(self):
        entry = {"http_headers": {"Authorization": "secret", "Referer": "https://x.com/"},
                 "formats": [{"ext": "mp4", "url": "https://video.twimg.com/a.mp4"}]}
        result = select_media({"_type": "playlist", "entries": [entry, entry]}, Settings(max_media=1))
        self.assertEqual(len(result), 1)
        self.assertNotIn("Authorization", result[0].headers)
        self.assertIn("Referer", result[0].headers)

    def test_missing_or_oversized_formats_are_rejected(self):
        for info in ({"formats": []}, {"formats": [
            {"ext": "mp4", "url": "https://video.twimg.com/a.mp4", "filesize": 999}]}):
            with self.subTest(info=info), self.assertRaises(UserError):
                select_media(info, Settings(max_download_bytes=10))

    def test_cdn_check_rejects_non_https_and_domain_suffix_spoof(self):
        for url in ("http://video.twimg.com/a.mp4", "https://video.twimg.com.evil.test/a.mp4",
                    "https://video.twimg.com@localhost/a.mp4"):
            with self.subTest(url=url), self.assertRaises(UserError):
                check_media_url(url)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_download(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"media"))) as client:
            with tempfile.TemporaryDirectory() as tmp:
                destination = Path(tmp) / "source.mp4"
                await download_media(Media("https://video.twimg.com/a.mp4"), destination,
                                     Settings(), client)
                self.assertEqual(destination.read_bytes(), b"media")

    async def test_download_cap_even_without_content_length(self):
        def handler(request):
            response = httpx.Response(200, content=b"x" * 100)
            del response.headers["content-length"]
            return response
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(UserError):
                await download_media(Media("https://video.twimg.com/a.mp4"),
                                     Path(tmp) / "out", Settings(max_download_bytes=10), client)

    async def test_redirect_cannot_reach_private_network(self):
        requests = []
        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(UserError):
                await download_media(Media("https://video.twimg.com/a.mp4"),
                                     Path(tmp) / "out", Settings(), client)
        self.assertEqual(len(requests), 1)


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_terminates_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "pid"
            code = "import os,sys,time;open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(60)"
            with self.assertRaises(UserError):
                await run_process([sys.executable, "-c", code, pidfile], timeout=0.3, label="test")
            pid = int(pidfile.read_text())
            if os.name == "posix":
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    async def test_cancellation_terminates_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "pid"
            code = "import os,sys,time;open(sys.argv[1],'w').write(str(os.getpid()));time.sleep(60)"
            task = asyncio.create_task(run_process(
                [sys.executable, "-c", code, pidfile], timeout=60, label="test"))
            for _ in range(100):
                if pidfile.exists():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(pidfile.exists())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            if os.name == "posix":
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(pidfile.read_text()), 0)

class ExtractorTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_cookie_source_is_never_modified(self):
        from unittest.mock import patch
        from tg_gifbot.media import extract_media
        from tg_gifbot.process import Result
        from tg_gifbot.urls import Post
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / "original.txt"
            original.write_text("# Netscape HTTP Cookie File\n")
            original.chmod(0o400)
            job = root / "job"
            job.mkdir()
            async def metadata(args, **kwargs):
                copied = Path(args[args.index("--cookies") + 1])
                self.assertNotEqual(copied, original)
                copied.write_text("updated jar")
                info = {"formats": [{"ext": "mp4", "url": "https://video.twimg.com/a.mp4"}]}
                return Result(json.dumps(info).encode(), b"")
            with patch("tg_gifbot.media.run_process", side_effect=metadata):
                media = await extract_media(Post("123"), job, Settings(cookies_file=original))
            self.assertEqual(len(media), 1)
            self.assertEqual(original.read_text(), "# Netscape HTTP Cookie File\n")

    async def test_probe_enforces_actual_duration(self):
        from unittest.mock import patch
        from tg_gifbot.media import Converter
        from tg_gifbot.process import Result
        data = {"streams": [{"codec_type": "video", "codec_name": "h264",
                             "width": 160, "height": 90}],
                "format": {"duration": "31"}}
        with patch("tg_gifbot.media.run_process",
                   return_value=Result(json.dumps(data).encode(), b"")):
            with self.assertRaisesRegex(UserError, "30"):
                await Converter(Settings()).probe(Path("source.mp4"))


@unittest.skipUnless(os.name == "posix", "POSIX process-group cleanup")
class DescendantTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_kills_child_after_parent_has_exited(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp) / "child-pid"
            code = ("import subprocess,sys;"
                    "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                    "open(sys.argv[1],'w').write(str(p.pid))")
            with self.assertRaises(UserError):
                await run_process([sys.executable, "-c", code, pidfile],
                                  timeout=0.3, label="test")
            pid = int(pidfile.read_text())
            for _ in range(100):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.01)
            else:
                self.fail("Descendant remained alive after the process timeout")
