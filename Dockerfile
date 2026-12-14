FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

# Install curl for container health checks
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged user for security
RUN groupadd -g 10001 botgroup \
    && useradd -u 10001 -g botgroup -s /bin/bash -m botuser

# Copy project specification, metadata, and source code
COPY pyproject.toml README.md LICENSE ./
COPY bot/ bot/
RUN pip install .

# Create database directory with proper permissions for botuser
RUN mkdir -p /app/database && chown -R botuser:botgroup /app

USER botuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:${PORT}/healthz || exit 1

CMD ["python", "-m", "bot.main"]
