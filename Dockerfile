FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QT_QPA_PLATFORM=offscreen

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    libharfbuzz0b \
    libfontconfig1 \
    libfreetype6 \
    libgl1 \
    libglx0 \
    libegl1 \
    libopengl0 \
    libglu1-mesa \
    libgmp10 \
    libgpg-error0 \
    libcom-err2 \
    libx11-6 \
    libxext6 \
    libxrender1 \
    libxcb1 \
    libgraphite2-3 \
    libexpat1 \
    libpng16-16 \
    libbz2-1.0 \
    libbrotli1 \
    libxkbcommon0 \
    libdbus-1-3 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /bin/bash appuser

WORKDIR /app

# Fetch Gridfinity Extended OpenSCAD library and latest OpenSCAD snapshot (Manifold + textmetrics)
COPY scripts/setup_assets.sh ./scripts/setup_assets.sh
RUN chmod +x ./scripts/setup_assets.sh \
    && ./scripts/setup_assets.sh \
    && /app/tools/openscad/squashfs-root/AppRun --version

ENV GFWRAP_ROOT=/app \
    GFWRAP_OUTPUT_DIR=/app/output

COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

RUN chmod -R a+rX /app/tools /app/vendor && mkdir -p /app/output && chown -R appuser:appuser /app/output

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/status', timeout=3)" || exit 1

CMD ["gfwrap", "serve", "--host", "0.0.0.0", "--port", "8000", "--output-dir", "/app/output"]
