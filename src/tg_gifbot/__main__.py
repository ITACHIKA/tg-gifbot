import argparse
import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import tempfile

from . import __version__
from .config import Settings
from .media import Converter
from .process import run_process


async def self_test(settings, output_dir=None):
    from importlib.metadata import version
    settings.check_runtime()

    async def execute(directory):
        source = directory / "source.mp4"
        result = await run_process([
            settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12", "-t", "2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "2", source,
        ], timeout=30, label="测试视频生成")
        converter = Converter(settings)
        info = await converter.probe(source)
        gif = await converter.gif(source, directory)
        preview = await converter.preview(source, directory, info)
        header = gif.read_bytes()[:6]
        if header not in (b"GIF87a", b"GIF89a"):
            raise RuntimeError("GIF signature verification failed")
        return {
            "passed": True, "app_version": __version__, "uid": os.getuid() if hasattr(os, "getuid") else None,
            "platform": platform.machine(), "python": platform.python_version(),
            "python_telegram_bot": version("python-telegram-bot"), "yt_dlp": version("yt-dlp"),
            "source_duration": info.duration, "gif_bytes": gif.stat().st_size,
            "gif_sha256": hashlib.sha256(gif.read_bytes()).hexdigest(),
            "preview_available": preview is not None,
            "scope": "Real FFmpeg conversion only; no X extraction or Telegram account requests.",
        }

    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
        report = await execute(output_dir)
        (output_dir / "self-test.json").write_text(json.dumps(report, indent=2) + "\n")
        return report
    with tempfile.TemporaryDirectory(prefix="self-test-", dir=settings.work_dir) as tmp:
        return await execute(Path(tmp))


def main():
    parser = argparse.ArgumentParser(description="Private X-to-GIF Telegram bot")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "self-test"])
    parser.add_argument("--output-dir", type=Path, help="Retain self-test artifacts in this directory")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        settings = Settings.from_env(require_token=args.command == "run")
        settings.check_runtime()
    except (ValueError, OSError) as exc:
        parser.exit(2, f"Configuration error: {exc}\n")
    if args.command == "self-test":
        print(json.dumps(asyncio.run(self_test(settings, args.output_dir)), indent=2))
        return
    if args.command == "check":
        print(json.dumps({
            "version": __version__, "runtime_check": "passed",
            "authorized_users": len(settings.allowed_user_ids),
            "identity_only": not bool(settings.allowed_user_ids),
            "max_media_per_post": settings.max_media,
            "job_timeout_seconds": settings.job_timeout,
            "work_dir": str(settings.work_dir),
        }, indent=2))
        return
    from .bot import build_application, configure_logging
    configure_logging(settings)
    logging.getLogger(__name__).info("Starting tg-gifbot %s", __version__)
    app = build_application(settings)
    app.run_polling(allowed_updates=["message"], drop_pending_updates=False,
                    timeout=30, bootstrap_retries=0)


if __name__ == "__main__":
    main()
