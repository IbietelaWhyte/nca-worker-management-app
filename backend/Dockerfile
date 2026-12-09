# Production image for the API (Railway builds this; see railway.toml).
#
# Debian trixie is named explicitly because it ships OpenSSL 3.5, the first release that offers the
# hybrid post-quantum key exchange (X25519MLKEM768) by default. The official Python image compiles
# against the system libssl, so the suite decides which OpenSSL every outbound call (Supabase,
# Twilio, GitHub) uses. The CI `backend-image` job fails if the image ever drops below 3.5.
FROM python:3.13-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv

# UV_PYTHON_DOWNLOADS=never is load-bearing: a uv-managed Python bundles its own, older OpenSSL,
# which would silently undo the point of this image.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app

# Dependencies first, so a code-only change reuses this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 --no-create-home app
USER app

# Shell form so Railway's $PORT expands. The venv's uvicorn is called directly rather than through
# `uv run`, which would re-sync the environment on every start.
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
