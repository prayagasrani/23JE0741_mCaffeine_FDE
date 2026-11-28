FROM python:3.11-slim

# Tesseract for the optional OCR path (scanned / garbled PDFs).
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# OMP_THREAD_LIMIT=1: one Tesseract thread; the free plan's tiny CPU gains nothing from more.
ENV PYTHONUNBUFFERED=1 \
    OMP_THREAD_LIMIT=1
RUN useradd --create-home appuser
USER appuser
EXPOSE 8000
# Render sets $PORT. --proxy-headers so the app knows the original request was HTTPS.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
