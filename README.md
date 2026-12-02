# tg-gifbot

私人 Telegram bot：发送一条 X / Twitter 贴文链接，自动下载媒体、转换为真正的 GIF 文件，并在原聊天中回复。可以另外发送无声 MP4 动图预览。

程序通过长轮询连接 Telegram。内网 Linux 主机只需能访问 Telegram API、X 和 X 媒体 CDN，无需域名、入站端口或内网穿透。

## 当前功能

- 仅处理私聊；使用数字用户 ID 白名单。
- 白名单为空时进入身份查询模式：允许 /whoami，但拒绝全部媒体任务。
- 支持 x.com / twitter.com 贴文链接、分享参数和常见移动端链接。
- 使用 yt-dlp 解析公开贴文。匿名 GraphQL 提取失败时尝试公开 syndication 接口；需要登录的内容可配置 cookies。
- 每条消息一个贴文，默认最多处理 20 个视频/动图媒体，可配置为 1～20 个。
- 默认一个工作任务、三个排队位置，限制下载大小、实际视频时长及输出大小。
- FFmpeg 两遍调色板转换；GIF 过大时降低尺寸和帧率，不自动截断时长。
- 以 Telegram 文件附件发送真实 .gif；可选 MP4 预览。
- 每个任务使用独立临时目录，每个媒体发送后即清理对应文件；异常或取消时也会清理。
- 遇到 Telegram 明确的限流响应时按指定时间等待并重试，上传超时等结果不确定的错误不自动重发。
- 子进程具有超时和进程组终止处理；日志对 bot token 和常见代理凭据作脱敏。

X 提供的视频重新编码为 GIF，无法恢复上传前原始 GIF 的字节、透明度或精确配色。普通短视频也可转换。只有图片、直播或无法提供直接 MP4 的帖子不受支持。

## 在 Linux 上从源码启动

需要 Linux Docker Engine 和 Docker Compose 插件。镜像内自带 Python、FFmpeg、ffprobe 及 Python 依赖。

1. 将整个源码目录放到 Linux 主机。
2. 进入项目目录，复制配置模板：

    cp .env.example .env
    chmod 600 .env

3. 编辑 .env，填写从官方 @BotFather 创建的 BOT_TOKEN。
4. 如果已知自己的数字 ID，填写 ALLOWED_USER_IDS，例如 123456789。多个 ID 用逗号分隔。
5. 构建并启动：

    sudo docker compose build
    sudo docker compose up -d

如果不知道 ID，先让 ALLOWED_USER_IDS 保持空白，启动后私聊 bot 发送 /whoami。将返回的数字写入 .env，再执行：

    sudo docker compose up -d --force-recreate

空白名单不会开放下载权限。token 和 cookies 应保留在部署环境的本地配置中。

常用命令：

    sudo docker compose logs -f --tail=100
    sudo docker compose ps
    sudo docker compose down

restart: unless-stopped 在 Docker 已启动的前提下恢复服务。Compose 没有配置入站端口。

## 构建镜像并复制到部署主机

以下命令中的路径均以项目根目录为基准。请将示例路径替换为实际项目位置。

在安装了 Docker 的 Linux 或 WSL 中，进入项目根目录后执行：

    cd /path/to/tg-gifbot
    sudo bash scripts/build-image.sh linux/amd64

输出：

- dist/tg-gifbot-linux-amd64.tar
- dist/tg-gifbot-linux-amd64.tar.sha256

将这两个文件、compose.yaml 和 .env.example 复制到目标 Linux 的同一目录，然后：

    sha256sum -c tg-gifbot-linux-amd64.tar.sha256
    sudo docker image load -i tg-gifbot-linux-amd64.tar
    cp .env.example .env
    chmod 600 .env

编辑 .env，填写 token 和白名单，随后：

    sudo docker compose up -d --no-build --pull never

此路线不要求目标主机访问镜像仓库或安装 FFmpeg；运行 bot 时仍需访问 Telegram 和 X。

使用 uname -m 检查目标架构：x86_64 对应 linux/amd64；aarch64 对应 linux/arm64。脚本允许选择 arm64，但跨架构构建需要可用的模拟器或原生构建器。已记录的验证结果仅覆盖 amd64，ARM64 仍需独立验证。

## 更新源码后重新构建 dist

更新源码后，在项目根目录打开 PowerShell 并执行。`Ubuntu` 是 WSL 发行版名称示例，请按实际情况修改：

```powershell
wsl.exe -d Ubuntu -u root -- bash scripts/build-image.sh linux/amd64
```

该命令重新构建 Linux amd64 镜像，并覆盖生成以下两个文件：

```text
dist/tg-gifbot-linux-amd64.tar
dist/tg-gifbot-linux-amd64.tar.sha256
```

将这两个文件复制到 Linux 服务器的原部署目录，在该目录中执行：

```bash
sha256sum -c tg-gifbot-linux-amd64.tar.sha256
sudo docker image load -i tg-gifbot-linux-amd64.tar
sudo docker compose up -d --force-recreate --no-build --pull never
sudo docker compose logs --tail=50
```

当前构建脚本固定使用 `tg-gifbot:0.1.0` 标签；更新后通过 `--force-recreate` 重新创建容器，使其使用刚导入的镜像。保留服务器原有的 `.env`、cookies 和数据卷，无需重新创建凭据，也不要用配置模板覆盖正在使用的 `.env`。

当前脚本只更新镜像包和 SHA256 校验文件，不会自动运行测试，也不会刷新 `dist` 中的 `compose.yaml`、`.env.example`、`DEPLOY.md` 或 `manifest.json`。如果更新涉及部署配置，需要同步更新对应文件；旧 `manifest.json` 记录的是上次构建和验证结果，不能作为本次构建的验证记录。

从原先最多 4 个资源的版本升级时，检查服务器已有 `.env`。已有配置不会被新镜像或 `.env.example` 覆盖；要处理最多 20 个资源，请设置：

```dotenv
MAX_MEDIA_PER_POST=20
JOB_TIMEOUT_SECONDS=3000
```

随后按上面的命令重新创建容器。可以通过 `/status` 查看实际生效的单贴媒体上限，或运行 `sudo docker compose run --rm --no-deps bot check` 检查配置；`check` 不启动消息监听。分享链接中的 `/video/5` 到 `/video/20` 也会识别为该贴文，并按配置处理其中的视频/动图。


## Bot 命令

- /start、/help：帮助。
- /whoami：返回发送者自己的数字用户 ID。
- /status：授权用户可查看活动任务、队列及限制。
- 直接发送贴文链接，或使用 /gif 链接。

不处理群聊、图片上传或任意网站。每次提交最多一个贴文；同一贴文中可处理多个媒体。

先发送 GIF 文件附件，再发送可选预览。预览发送失败不会撤回已经发送的 GIF。上传超时可能无法确认 Telegram 是否已收件，应先检查聊天再重试。

## 配置

完整配置及默认值见 .env.example。

| 配置 | 默认值 / 说明 |
| --- | --- |
| BOT_TOKEN / BOT_TOKEN_FILE | 二选一；FILE 是容器内的文件路径 |
| ALLOWED_USER_IDS | 空白时仅能查询 ID；媒体处理需要白名单 |
| SEND_PREVIEW | true |
| WORKERS / QUEUE_SIZE | 1 / 3 |
| MAX_MEDIA_PER_POST | 20；允许 1～20，已有较小配置仍生效 |
| MAX_DURATION_SECONDS | 30；超限拒绝，不截断 |
| MAX_DOWNLOAD_MIB | 80；检查响应长度和实际接收字节 |
| MAX_UPLOAD_MIB | 45；低于普通 Bot API 50 MB 上限 |
| GIF_MAX_EDGE / GIF_FPS | 640 / 15；过大时尝试 480/12 和 320/10 |
| WORK_DIR | /data/jobs |
| X_COOKIES_FILE | 可选，容器内的 Netscape cookies 文件路径 |
| TELEGRAM_PROXY | Telegram API 与长轮询的代理 |
| MEDIA_PROXY | yt-dlp 和媒体下载的代理 |
| EXTRACT / DOWNLOAD / CONVERT_TIMEOUT_SECONDS | 60 / 90 / 90 |
| UPLOAD / JOB_TIMEOUT_SECONDS | 120 / 3000；整条任务上限可设为 10～7200 秒 |

代理仅使用上述显式配置，避免不同组件对宿主环境代理变量的处理不同。支持 HTTP、HTTPS 和 SOCKS5。容器的 127.0.0.1 指向容器自己；代理位于其他设备时应使用容器可达的地址。Docker 拉取镜像的代理属于 Docker daemon 配置，与这两个设置分开。

## 需要 X 登录时

公开贴文可以先匿名尝试。敏感内容、仅登录可见内容或 X 的接口限制可能需要 cookies；cookies 不能赋予账号本来没有的访问权限。

1. 准备仅包含 X 登录信息的 Netscape cookies 文件，不要导出全部网站会话。
2. 在 compose.yaml 启用 secrets 到 /run/secrets 的只读挂载。
3. 将文件放入 secrets/x-cookies.txt，确保容器 UID 10001 可以读取。
4. 设置 X_COOKIES_FILE=/run/secrets/x-cookies.txt，然后重建容器配置。

例如在 Linux 上，使用管理员权限安装文件并限制读取者：

    sudo install -d -m 0750 -o 10001 -g 10001 ./secrets
    sudo install -m 0400 -o 10001 -g 10001 /path/to/exported-x-cookies.txt ./secrets/x-cookies.txt
    sudo docker compose up -d --force-recreate

提取器会把只读 cookies 复制到本次任务的私有临时目录，因为 yt-dlp 可能更新 cookie jar；任务结束后删除该副本，不会改写原文件。

secrets、.env、work、outputs、dist 都被镜像构建白名单排除。BOT_TOKEN_FILE 也可以通过同一只读挂载使用。

## 本地验证

不需要真实 token 的运行环境检查及 FFmpeg 自检：

    sudo docker run --rm tg-gifbot:0.1.0 check
    sudo docker run --rm tg-gifbot:0.1.0 self-test

运行容器中的自动测试：

    sudo docker run --rm --init --network none --read-only \
      --tmpfs /tmp:rw,nosuid,size=128m -e WORK_DIR=/tmp/jobs \
      --mount "type=bind,source=$(pwd)/tests,target=/tests,readonly" \
      --entrypoint python tg-gifbot:0.1.0 -m unittest discover -s /tests -v

测试覆盖链接校验、白名单、队列限制、下载大小、重定向限制、进程超时/取消、GIF 附件回传及临时目录清理。self-test 使用真实 FFmpeg 转换合成视频。

这些自动测试不等同于真实 Telegram 收发或 X 线上提取验证。实际联调还需配置 token，并使用实际贴文测试。X 页面/API 变动时可能需要更新 yt-dlp、重新构建镜像。

## 源码结构

- src/tg_gifbot/config.py：环境变量、限制及运行依赖检查。
- src/tg_gifbot/urls.py：贴文链接识别与规范化。
- src/tg_gifbot/process.py：可超时、可取消的子进程执行。
- src/tg_gifbot/media.py：X 提取、CDN 下载、媒体检查、GIF 和预览生成。
- src/tg_gifbot/bot.py：Telegram 命令、授权、任务队列、文件回传、日志脱敏。
- src/tg_gifbot/__main__.py：运行、配置检查和 FFmpeg 自检入口。
- tests：不使用真实账号的自动测试。
- Dockerfile / compose.yaml：镜像构建及常驻运行配置。
- scripts/build-image.sh：构建并导出单一架构的部署镜像。
- WORK_LOG.md：跨 Codex 实例的进度及验证记录。
- work、outputs：之前的环境测试和当前验证记录；不进入生产镜像。

运行临时数据位于 Compose 的 bot-data Docker volume，属于目标 Docker 主机的数据目录。项目目录与 Docker 数据目录彼此独立；移动源码或导出文件不会自动迁移 Docker 镜像、容器或数据卷。

任务队列保存在内存中。服务停止、崩溃或主机断电后，未完成任务需要重新提交。临时目录在正常异常处理及取消时清理；进程被强制杀死时可能残留文件，管理员可在确认没有活动任务后清理 bot-data 中的 job-* 目录。同一个 token 仅运行一个 bot 实例。

## 上游文档

- Telegram Bot API：https://core.telegram.org/bots/api
- python-telegram-bot：https://docs.python-telegram-bot.org/en/stable/
- yt-dlp：https://github.com/yt-dlp/yt-dlp
- FFmpeg：https://ffmpeg.org/ffmpeg-filters.html

## 历史验证（2026-11-23）

- 正式 linux/amd64 镜像已构建，26 项自动测试通过。
- 普通用户、只读根文件系统下的真实 FFmpeg 自检通过；Docker named volume 写入权限检查通过。
- 使用 yt-dlp 自带的公开短媒体样例 https://x.com/i/status/719944021058060289，成功完成 X 解析、媒体下载与 GIF 转换；媒体时长 3.178667 秒，GIF 大小 5660542 字节。
- 正式部署镜像和配套文件位于 dist 目录，镜像归档 231403008 字节，SHA256 为 5f8b2679d3fdcc8505d87215c43bd1d1f0fbf337d4d86a5693320d591ff184b8。
- Telegram 文件发送逻辑通过模拟接口测试；尚未使用真实 token 验证 Telegram 收发，尚未部署到内网目标主机，未构建 ARM64 镜像。
- 详细测试日志位于 work/bot-validation/validation.log，真实 X 测试结果位于 work/bot-validation/live-x/live-x-probe.json。
## 20 资源更新（2026-12-02）

- 默认单贴视频/动图数量提高到 20，可配置范围为 1～20；分享链接中的媒体序号也支持 1～20。
- 整条任务默认预算提高到 3000 秒，单媒体时长、下载和上传大小限制保持原有配置。
- 发送每个媒体后立即清理对应临时文件；遇到 Telegram 明确限流时等待并重试，其他上传结果不确定的错误不自动重发。
- FFmpeg 滤镜线程数显式限制为 2，避免其按宿主机 CPU 数创建线程池后耗尽容器进程额度。
- 35 项自动测试通过，包括在部署资源限制下连续真实转换 20 个合成视频，并用模拟接口检查 20 个 GIF 和预览回传、逐项清理及限流重试。
- 本次没有测试真实 20 资源 X 贴文或对真实 Telegram 账号发送消息。最新镜像标识和 SHA256 请查 dist/manifest.json 及镜像校验文件；历史构建记录不代表当前包。
- 已有部署应先调整原有 .env 中的 MAX_MEDIA_PER_POST=20 和 JOB_TIMEOUT_SECONDS=3000，再导入新镜像并强制重新创建容器。仅替换镜像不会覆盖原有较小配置。
