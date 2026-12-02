from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
from typing import Mapping
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    token: str = field(default="", repr=False)
    allowed_user_ids: frozenset[int] = frozenset()
    work_dir: Path = Path("/data/jobs")
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    cookies_file: Path | None = None
    telegram_proxy: str | None = field(default=None, repr=False)
    media_proxy: str | None = field(default=None, repr=False)
    send_preview: bool = True
    queue_size: int = 3
    workers: int = 1
    max_media: int = 20
    max_duration: int = 30
    max_download_bytes: int = 80 * 1024 * 1024
    max_upload_bytes: int = 45 * 1024 * 1024
    gif_edge: int = 640
    gif_fps: int = 15
    extract_timeout: int = 60
    download_timeout: int = 90
    convert_timeout: int = 90
    upload_timeout: int = 120
    job_timeout: int = 3000
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, require_token: bool = True):
        env = os.environ if env is None else env

        def integer(key, default, low, high):
            try:
                value = int(env.get(key, str(default)))
            except ValueError:
                raise ValueError(f"{key} must be an integer") from None
            if not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
            return value

        def boolean(key, default):
            value = env.get(key, str(default)).strip().lower()
            if value not in {"true", "false", "1", "0", "yes", "no"}:
                raise ValueError(f"{key} must be true or false")
            return value in {"true", "1", "yes"}

        def proxy(key):
            value = env.get(key, "").strip()
            if not value:
                return None
            if urlsplit(value).scheme not in {"http", "https", "socks5", "socks5h"}:
                raise ValueError(f"{key} has an unsupported proxy scheme")
            return value

        token = env.get("BOT_TOKEN", "").strip()
        token_file = env.get("BOT_TOKEN_FILE", "").strip()
        if token and token_file:
            raise ValueError("Set only one of BOT_TOKEN and BOT_TOKEN_FILE")
        if token_file:
            token = Path(token_file).read_text().strip()
        if require_token and not re.fullmatch(r"[0-9]{5,}:[A-Za-z0-9_-]{20,}", token):
            raise ValueError("Configure a valid BOT_TOKEN or BOT_TOKEN_FILE")
        ids = env.get("ALLOWED_USER_IDS", "").strip()
        try:
            allowed = frozenset(int(value) for value in re.split(r"[,\s]+", ids) if value)
        except ValueError:
            raise ValueError("ALLOWED_USER_IDS must contain comma-separated numeric IDs") from None
        if any(value <= 0 or value >= 2**63 for value in allowed):
            raise ValueError("ALLOWED_USER_IDS must contain positive user IDs")
        cookie_path = env.get("X_COOKIES_FILE", "").strip()
        if cookie_path and not Path(cookie_path).is_file():
            raise ValueError("X_COOKIES_FILE must point to a readable Netscape cookies file")
        log_level = env.get("LOG_LEVEL", "INFO").upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("Unsupported LOG_LEVEL")
        return cls(
            token=token, allowed_user_ids=allowed,
            work_dir=Path(env.get("WORK_DIR", "/data/jobs")),
            ffmpeg=env.get("FFMPEG_PATH", "ffmpeg"),
            ffprobe=env.get("FFPROBE_PATH", "ffprobe"),
            cookies_file=Path(cookie_path) if cookie_path else None,
            telegram_proxy=proxy("TELEGRAM_PROXY"), media_proxy=proxy("MEDIA_PROXY"),
            send_preview=boolean("SEND_PREVIEW", True),
            queue_size=integer("QUEUE_SIZE", 3, 1, 20),
            workers=integer("WORKERS", 1, 1, 4),
            max_media=integer("MAX_MEDIA_PER_POST", 20, 1, 20),
            max_duration=integer("MAX_DURATION_SECONDS", 30, 1, 120),
            max_download_bytes=integer("MAX_DOWNLOAD_MIB", 80, 1, 200) * 1024 * 1024,
            max_upload_bytes=integer("MAX_UPLOAD_MIB", 45, 1, 45) * 1024 * 1024,
            gif_edge=integer("GIF_MAX_EDGE", 640, 128, 1280),
            gif_fps=integer("GIF_FPS", 15, 5, 30),
            extract_timeout=integer("EXTRACT_TIMEOUT_SECONDS", 60, 5, 300),
            download_timeout=integer("DOWNLOAD_TIMEOUT_SECONDS", 90, 5, 600),
            convert_timeout=integer("CONVERT_TIMEOUT_SECONDS", 90, 5, 600),
            upload_timeout=integer("UPLOAD_TIMEOUT_SECONDS", 120, 5, 600),
            job_timeout=integer("JOB_TIMEOUT_SECONDS", 3000, 10, 7200),
            log_level=log_level,
        )

    def check_runtime(self):
        for name, executable in (("FFmpeg", self.ffmpeg), ("ffprobe", self.ffprobe)):
            if not shutil.which(executable):
                raise ValueError(f"{name} executable not found; configure its path")
        self.work_dir.mkdir(parents=True, exist_ok=True)
        if self.cookies_file:
            with self.cookies_file.open("rb") as handle:
                handle.read(1)
