from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from .errors import UserError

HOSTS = {"x.com", "www.x.com", "m.x.com", "mobile.x.com",
         "twitter.com", "www.twitter.com", "m.twitter.com", "mobile.twitter.com"}
PATH = re.compile(
    r"/(?:[A-Za-z0-9_]{1,15}/status|i/web/status)/([0-9]{1,25})"
    r"(?:/(?:video|photo)/([0-9]{1,2}))?/?"
)


@dataclass(frozen=True)
class Post:
    id: str

    @property
    def url(self):
        return f"https://x.com/i/status/{self.id}"


def parse_post_url(url: str) -> Post:
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise UserError("链接格式不正确。请发送完整的 X 贴文链接。") from None
    if (parts.scheme.lower() not in {"https", "http"} or parts.hostname not in HOSTS
            or parts.username is not None or parts.password is not None
            or port not in (None, 443)):
        raise UserError("只接受 x.com 或 twitter.com 的贴文链接。")
    match = PATH.fullmatch(parts.path)
    if not match or int(match[1]) == 0:
        raise UserError("请发送具体贴文的链接，例如 https://x.com/用户名/status/贴文ID。")
    if match[2] is not None and not 1 <= int(match[2]) <= 20:
        raise UserError("贴文媒体序号必须在 1 到 20 之间。")
    return Post(str(int(match[1])))


def extract_post(text: str, hidden_urls=()) -> Post:
    candidates = re.findall(r"https?://[^\s<>]+", text or "", re.IGNORECASE)
    candidates.extend(hidden_urls)
    found = {}
    for candidate in candidates:
        try:
            post = parse_post_url(candidate.rstrip(".,;!?)，。；！）】」"))
        except UserError:
            continue
        found[post.id] = post
    if not found:
        raise UserError("没有找到有效的 X 贴文链接，请粘贴完整链接。")
    if len(found) != 1:
        raise UserError("每条消息请只发送一个贴文链接。")
    return next(iter(found.values()))
