FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/tg-gifbot
COPY requirements.lock pyproject.toml ./
RUN python -m pip install --no-cache-dir -r requirements.lock
COPY src ./src
RUN python -m pip install --no-cache-dir --no-deps . \
    && groupadd --gid 10001 bot \
    && useradd --uid 10001 --gid 10001 --no-create-home bot \
    && mkdir -p /data/jobs \
    && chown -R 10001:10001 /data

USER 10001:10001
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 WORK_DIR=/data/jobs
ENTRYPOINT ["python", "-m", "tg_gifbot"]
CMD ["run"]
