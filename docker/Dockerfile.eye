FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    SENTINEL_EYE_MODEL=/models/yolo26n.onnx

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /eye
COPY eye/detector.py eye/server.py ./
RUN pip install --no-cache-dir "numpy" "onnxruntime>=1.17" "opencv-python-headless>=4.8,<5"

COPY docker/eye-entrypoint.sh /eye-entrypoint.sh
RUN chmod 755 /eye-entrypoint.sh && mkdir -p /models

EXPOSE 8770
VOLUME ["/models"]
ENTRYPOINT ["/eye-entrypoint.sh"]
