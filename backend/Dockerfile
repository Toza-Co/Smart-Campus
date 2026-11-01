# syntax=docker/dockerfile:1
# =============================================================================
# Smart Campus Backend - Multi-stage production image
# =============================================================================

# -----------------------------------------------------------------------------
# Stage 1: Builder - compile all wheels (incl. native DB drivers)
# -----------------------------------------------------------------------------
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

COPY requirements.txt .

# NOTE: --no-deps is intentionally NOT used: the full dependency tree must be
# wheeled here so the runner stage can install fully offline (--no-index)
# without needing compilers or network access.
# Use the PyTorch CPU index so sentence-transformers resolves CPU-only torch
# (~180 MB) instead of pulling 3+ GB of unused CUDA/NVIDIA wheels.
RUN pip wheel --no-cache-dir \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    -r requirements.txt -w /install

# -----------------------------------------------------------------------------
# Stage 2: Runner - minimal runtime image, non-root
# -----------------------------------------------------------------------------
FROM python:3.11-slim AS runner

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime-only system packages: curl (health check) + libpq5 (Postgres client lib)
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl libpq5 fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Install pre-built wheels from the builder, then discard them
COPY --from=builder /install /install
RUN pip install --no-cache-dir --no-index --find-links=/install /install/* \
    && rm -rf /install

# Non-root runtime identity
RUN groupadd --system --gid 1001 appgroup \
    && useradd --system --uid 1001 --gid appgroup --no-create-home --shell /usr/sbin/nologin appuser \
    && install -d -o appuser -g appgroup /app

WORKDIR /app

COPY --chown=appuser:appgroup . /app
# Create the home & cache directory for the existing appuser:appgroup
RUN mkdir -p /home/appuser/.cache/huggingface \
    && chown -R appuser:appgroup /home/appuser

ENV HOME=/home/appuser \
    HF_HOME=/home/appuser/.cache/huggingface

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -f http://localhost:8000/api/v1/health || exit 1

# Fail-fast pre-flight: validate configuration in the parent process BEFORE
# uvicorn forks workers (otherwise its supervisor keeps respawning workers that
# crash on a ValidationError and the container never stops). On success, `exec`
# hands PID 1 to the CMD so signals (docker stop) still reach uvicorn directly.
ENTRYPOINT ["sh", "-c", "python -m app.core.config && exec \"$@\"", "--"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
