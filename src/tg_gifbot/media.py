import asyncio
from dataclasses import dataclass, field
import json
import logging
import math
from pathlib import Path
import shutil
import sys
from urllib.parse import urljoin, urlsplit

import httpx

from .config import Settings
from .errors import ProcessFailure, UserError
from .process import run_process
from .urls import Post

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Media:
    url: str = field(repr=False)
    duration: float | None = None
    headers: dict = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class VideoInfo:
    duration: float
    width: int
    height: int
    codec: str
    has_audio: bool


def check_media_url(url):
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https" and parts.hostname is not None
                 and (parts.hostname == "twimg.com" or parts.hostname.endswith(".twimg.com"))
                 and parts.username is None and parts.password is None
                 and parts.port in (None, 443))
    except ValueError:
        valid = False
    if not valid:
        raise UserError("媒体地址不是受支持的 X 媒体 CDN 地址。")
    return url


def select_media(info: dict, settings: Settings) -> list[Media]:
    entries = info.get("entries") if info.get("_type") in {"playlist", "multi_video"} else [info]
    selected = []
    seen = set()
    for entry in (entries or [])[:settings.max_media]:
        if not isinstance(entry, dict):
            continue
        candidates = []
        for item in entry.get("formats", []):
            if (item.get("ext") != "mp4" or item.get("vcodec") == "none"
                    or item.get("protocol") not in (None, "http", "https")):
                continue
            try:
                check_media_url(item.get("url", ""))
            except UserError:
                continue
            size = item.get("filesize") or item.get("filesize_approx")
            if size and size > settings.max_download_bytes:
                continue
            candidates.append(item)
        if not candidates:
            continue
        chosen = max(candidates, key=lambda value: (
            value.get("height") or 0, value.get("width") or 0, value.get("tbr") or 0))
        url = chosen["url"]
        if url in seen:
            continue
        seen.add(url)
        headers = {key: str(value) for key, value in
                   {**entry.get("http_headers", {}), **chosen.get("http_headers", {})}.items()
                   if key.lower() in {"user-agent", "referer", "origin"}}
        selected.append(Media(url, entry.get("duration"), headers))
    if not selected:
        raise UserError("贴文中没有可下载的 MP4 动图或视频，或媒体超过下载大小限制。")
    return selected


async def extract_media(post: Post, directory: Path, settings: Settings) -> list[Media]:
    # Rebuild the URL from the numeric ID. Never pass arbitrary chat text to yt-dlp.
    args = [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir",
        "--no-warnings", "--quiet", "--skip-download", "--dump-single-json",
        "--use-extractors", "Twitter", "--playlist-end", str(settings.max_media),
        "--socket-timeout", "20", "--retries", "1", "--extractor-retries", "1",
        "--proxy", settings.media_proxy or "",
    ]
    if settings.cookies_file:
        if settings.cookies_file.stat().st_size > 4 * 1024 * 1024:
            raise UserError("cookies 文件过大，请使用仅包含 X 登录信息的 Netscape cookies 文件。")
        cookie_copy = directory / "cookies.txt"
        shutil.copyfile(settings.cookies_file, cookie_copy)
        cookie_copy.chmod(0o600)
        # yt-dlp may update the cookie jar; never write to the mounted original.
        args.extend(["--cookies", str(cookie_copy)])
    apis = ["graphql"] if settings.cookies_file else ["graphql", "syndication"]
    failure = None
    for api in apis:
        try:
            result = await run_process(
                [*args, "--extractor-args", f"twitter:api={api}", post.url],
                timeout=settings.extract_timeout, label="X 贴文解析",
            )
            info = json.loads(result.stdout)
            if not isinstance(info, dict):
                raise ValueError("Expected a metadata object")
            return select_media(info, settings)
        except ProcessFailure as exc:
            failure = exc
            logger.warning("X extractor %s failed; trying available fallback", api)
        except (ValueError, TypeError):
            raise UserError("X 解析器返回了无法识别的数据，请更新 yt-dlp 后重试。") from None
    if failure and ("429" in failure.stderr or "rate-limit" in failure.stderr.lower()):
        raise UserError("X 暂时限流，请稍后重试。")
    raise UserError("无法解析这条贴文。请检查链接是否公开、是否仍存在；需要登录时请配置 X cookies。")


async def download_media(media: Media, destination: Path, settings: Settings,
                         client: httpx.AsyncClient | None = None):
    if client is None:
        async with httpx.AsyncClient(
            proxy=settings.media_proxy, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(30, connect=15),
        ) as owned:
            return await download_media(media, destination, settings, owned)
    url = check_media_url(media.url)
    try:
        async with asyncio.timeout(settings.download_timeout):
            for _ in range(4):
                async with client.stream("GET", url, headers=media.headers) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise UserError("媒体下载发生无效重定向。")
                        url = check_media_url(urljoin(url, location))
                        continue
                    response.raise_for_status()
                    try:
                        declared_size = int(response.headers.get("content-length", "0"))
                    except ValueError:
                        declared_size = 0
                    if declared_size > settings.max_download_bytes:
                        raise UserError("媒体文件超过下载大小限制。")
                    total = 0
                    with destination.open("wb") as handle:
                        async for chunk in response.aiter_bytes(64 * 1024):
                            total += len(chunk)
                            if total > settings.max_download_bytes:
                                raise UserError("媒体文件超过下载大小限制。")
                            handle.write(chunk)
                    if total == 0:
                        raise UserError("下载到的媒体文件为空。")
                    return
            raise UserError("媒体下载重定向次数过多。")
    except TimeoutError:
        raise UserError("媒体下载超时，请稍后重试。") from None
    except httpx.HTTPError:
        raise UserError("X 媒体下载失败，链接可能已失效，请重新发送贴文链接。") from None


class Converter:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def probe(self, source: Path) -> VideoInfo:
        try:
            result = await run_process([
                self.settings.ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
                "-show_streams", "-show_format", "-of", "json", source,
            ], timeout=20, label="媒体检查")
            data = json.loads(result.stdout)
            streams = data.get("streams", [])
            video = next(item for item in streams if item.get("codec_type") == "video")
            duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
            width, height = int(video["width"]), int(video["height"])
            if (not math.isfinite(duration) or duration <= 0 or width < 2 or height < 2
                    or width > 4096 or height > 4096):
                raise UserError("媒体尺寸或时长不受支持。")
            if duration > self.settings.max_duration + 0.1:
                raise UserError(f"媒体超过 {self.settings.max_duration} 秒限制；不会自动截断内容。")
            return VideoInfo(duration, width, height, video.get("codec_name", ""),
                             any(item.get("codec_type") == "audio" for item in streams))
        except (ProcessFailure, ValueError, KeyError, StopIteration):
            raise UserError("下载文件不是可处理的视频。") from None

    @staticmethod
    def scale(edge):
        return (f"scale=w='min({edge},iw)':h='min({edge},ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos")

    async def ffmpeg(self, args, label="GIF 转换"):
        try:
            await run_process([
                self.settings.ffmpeg, "-hide_banner", "-loglevel", "error",
                # Filter graphs otherwise size thread pools from the host CPU count,
                # which can exhaust a container's PID budget despite a small CPU quota.
                "-nostdin", "-y", "-filter_threads", "2", "-filter_complex_threads", "2", *args,
            ], timeout=self.settings.convert_timeout, label=label)
        except ProcessFailure:
            raise UserError(f"{label}失败，请尝试其他贴文。") from None

    async def gif(self, source: Path, directory: Path) -> Path:
        palette = directory / "palette.png"
        output = directory / "animation.gif"
        profiles = list(dict.fromkeys([
            (self.settings.gif_edge, self.settings.gif_fps),
            (min(self.settings.gif_edge, 480), min(self.settings.gif_fps, 12)),
            (min(self.settings.gif_edge, 320), min(self.settings.gif_fps, 10)),
        ]))
        for edge, fps in profiles:
            filters = f"fps={fps},{self.scale(edge)}"
            # Two passes avoid buffering every video frame while building a palette.
            await self.ffmpeg([
                "-protocol_whitelist", "file,pipe", "-i", source,
                "-vf", filters + ",palettegen=stats_mode=diff",
                "-frames:v", "1", "-threads", "1", "-update", "1", palette,
            ])
            await self.ffmpeg([
                "-protocol_whitelist", "file,pipe", "-i", source,
                "-protocol_whitelist", "file,pipe", "-i", palette,
                "-lavfi", f"[0:v]{filters}[v];[v][1:v]paletteuse=dither=sierra2_4a",
                "-an", "-threads", "2", "-loop", "0", output,
            ])
            if 0 < output.stat().st_size <= self.settings.max_upload_bytes:
                return output
        raise UserError("降低尺寸和帧率后 GIF 仍超过上传限制，请选择更短的媒体。")

    async def preview(self, source: Path, directory: Path, info: VideoInfo) -> Path | None:
        if not self.settings.send_preview:
            return None
        if (info.codec == "h264" and not info.has_audio
                and source.stat().st_size <= self.settings.max_upload_bytes):
            return source
        output = directory / "preview.mp4"
        await self.ffmpeg([
            "-protocol_whitelist", "file,pipe", "-i", source,
            "-an", "-vf", self.scale(640),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-pix_fmt", "yuv420p", "-threads", "2", "-movflags", "+faststart", output,
        ], label="动图预览生成")
        return output if output.stat().st_size <= self.settings.max_upload_bytes else None


class Pipeline:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.converter = Converter(settings)

    async def extract(self, post, directory):
        return await extract_media(post, directory, self.settings)

    async def prepare(self, media, directory):
        directory.mkdir()
        if media.duration:
            try:
                if float(media.duration) > self.settings.max_duration + 0.1:
                    raise UserError(f"媒体超过 {self.settings.max_duration} 秒限制。")
            except (ValueError, TypeError):
                pass
        source = directory / "source.mp4"
        await download_media(media, source, self.settings)
        info = await self.converter.probe(source)
        gif = await self.converter.gif(source, directory)
        try:
            preview = await self.converter.preview(source, directory, info)
        except UserError:
            preview = None
            logger.warning("Optional preview generation failed")
        return gif, preview, info
