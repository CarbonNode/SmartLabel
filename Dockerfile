# SmartLabel — hosted web build.
# Serves the same renderer UI + Flask backend that the desktop app uses,
# so the browser app and the Electron app share one codebase.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install Python deps first (layer caching).
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

# Backend + static UI assets.
COPY backend /app/backend
COPY renderer /app/renderer
COPY docs /app/docs
COPY assets /app/assets
COPY build /app/build
COPY package.json /app/package.json

ENV SMARTLABEL_WEB_ROOT=/app \
    HOST=0.0.0.0 \
    PORT=8080

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health')" || exit 1

# One worker keeps the in-process job/progress registry coherent; threads cover
# concurrent requests. (Scaling to more workers needs a shared progress store.)
WORKDIR /app/backend
CMD ["gunicorn", "-w", "1", "--threads", "8", "--timeout", "120", "-b", "0.0.0.0:8080", "server:app"]
