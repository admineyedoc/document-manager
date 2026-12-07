# Document Manager by bah software — Linux container with Tesseract OCR (English + French + orientation detection)
FROM python:3.14-slim
LABEL org.opencontainers.image.source="https://github.com/admineyedoc/document-manager" \
      org.opencontainers.image.title="Document Manager by bah software" \
      org.opencontainers.image.vendor="bah software" \
      org.opencontainers.image.description="Local-first document ingestion, renaming and search"

ARG OCR_LANG_PACKS="tesseract-ocr-eng tesseract-ocr-fra"
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd ${OCR_LANG_PACKS} \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# requirements.txt is the lock file (every package pinned, generated from requirements.in by pip-compile).
# --no-deps + pip check: install exactly the lock, and fail the build if it's missing anything.
RUN pip install --no-cache-dir --no-deps -r requirements.txt && pip check

COPY app ./app
COPY tests ./tests

# Stamped by CI: release version ("1.2.3") or "edge", and the git commit
ARG DM_VERSION=dev
ARG DM_COMMIT=
LABEL org.opencontainers.image.version="${DM_VERSION}" \
      org.opencontainers.image.revision="${DM_COMMIT}"

ENV DM_VERSION=${DM_VERSION} \
    DM_COMMIT=${DM_COMMIT} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DM_HOST=0.0.0.0 \
    DM_PORT=8765 \
    DM_DATA_DIR=/data \
    DM_WATCH_DIR=/inbox \
    DM_OCR_ENGINE=tesseract \
    DM_OCR_LANGS=eng+fra

# Runs as UID 1000 by default; override with `user:` (e.g. Synology users are 1026+)
RUN useradd --create-home --uid 1000 dm \
 && mkdir -p /data /inbox \
 && chown dm:dm /data /inbox
USER dm

VOLUME ["/data", "/inbox"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('DM_PORT', '8765'), timeout=4)"

CMD ["python", "-m", "app.main"]
