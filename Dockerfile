# NexFlow Telegram Bridge · sidecar container
# Base: Python 3.12 slim (minimal footprint)
FROM python:3.12-slim

# Install system deps required by telethon (cryptography compiled wheels available, no build deps needed)
# Keep image small — no gcc, no headers.

WORKDIR /app

# Install Python deps first (layer cache)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy bridge code
COPY bridge.py .

# /data volume for persistent .session file (Telethon MTProto)
# Will be mounted by docker-compose as named volume `telegram_session`
RUN mkdir -p /data

# Listen on 8080 internally — never exposed externally by compose
EXPOSE 8080

# Healthcheck: hit /health endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3).read()" || exit 1

# Run via uvicorn directly (avoids __main__ overhead and gives better signal handling)
CMD ["uvicorn", "bridge:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "info"]
