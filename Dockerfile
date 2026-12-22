# The frontend (spec 0013, AC-16): built in a Node stage; only web/dist reaches the runtime image.
FROM node:24-slim AS web

WORKDIR /web
RUN corepack enable

# Dependencies first, so source changes reuse this layer. Corepack reads pnpm's pin from package.json.
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./
RUN pnpm build

FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, so code changes reuse this layer.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

RUN useradd --create-home --uid 10001 app
COPY --from=web --chown=app:app /web/dist /app/web/dist
USER app

# 0.0.0.0 is needed inside a container. The API has no auth: publish the port on your machine only,
# with `docker run -p 127.0.0.1:8000:8000 ...` (spec 0013, AC-16).
ENV PATH="/app/.venv/bin:$PATH" \
    FACTCHECK_LOG_FORMAT=json \
    FACTCHECK_API__HOST=0.0.0.0 \
    FACTCHECK_API__WEB_DIR=/app/web/dist

EXPOSE 8000
CMD ["factcheck", "serve"]
