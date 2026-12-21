# SPDX-License-Identifier: Apache-2.0

# Build from the repository root: docker build -f deploy/Dockerfile .
# Base images are pinned by tag; dependabot's docker ecosystem proposes updates.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
# Exec form, so the process is PID 1 and receives SIGTERM directly.
ENTRYPOINT ["triagebot"]
