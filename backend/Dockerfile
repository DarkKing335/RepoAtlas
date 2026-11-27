FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PORT=8080 \
    REPOATLAS_DEMO_DIR=/app/demo_repo

WORKDIR /app

# git is required by RepositoryScanner for cloning remote repositories
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY tests/fixtures/sample_repo ./demo_repo

# Remove any prebuilt .NET obj/ artifacts and run as an unprivileged non-root user
RUN rm -rf /app/demo_repo/identity/IdentityApi/obj \
    && groupadd --system app \
    && useradd --system --gid app --create-home appuser \
    && chown -R appuser:app /app

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/api/health', timeout=3)" || exit 1

# Single worker keeps in-memory analysis cache consistent across requests;
# exec ensures PID 1 signal propagation, --proxy-headers handles TLS termination.
CMD ["sh", "-c", "exec uvicorn api:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*' --no-server-header"]
