# Document Manager — Linux container with Tesseract OCR (English + French + orientation detection)
FROM python:3.14-slim

ARG OCR_LANG_PACKS="tesseract-ocr-eng tesseract-ocr-fra"
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd ${OCR_LANG_PACKS} \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY tests ./tests

ENV PYTHONUNBUFFERED=1 \
    DM_HOST=0.0.0.0 \
    DM_PORT=8765 \
    DM_DATA_DIR=/data \
    DM_WATCH_DIR=/inbox \
    DM_OCR_ENGINE=tesseract \
    DM_OCR_LANGS=eng+fra

RUN useradd --create-home --uid 1000 dm \
 && mkdir -p /data /inbox \
 && chown dm:dm /data /inbox
USER dm

VOLUME ["/data", "/inbox"]
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/changes', timeout=4)"

CMD ["python", "-m", "app.main"]
