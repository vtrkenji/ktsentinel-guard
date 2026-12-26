FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENTINEL_CONFIG_DIR=/config \
    SENTINEL_DATA_DIR=/data \
    OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;tcp|stimeout;15000000

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# OpenCV 5.x remove readNetFromCaffe (modelo de pessoa).
RUN pip install --no-cache-dir . "opencv-python-headless>=4.8,<5" tomli-w

COPY docker/entrypoint.sh docker/render_config.py /docker/
RUN chmod 755 /docker/entrypoint.sh && mkdir -p /config /data

EXPOSE 8765
VOLUME ["/config", "/data"]
ENTRYPOINT ["/docker/entrypoint.sh"]
