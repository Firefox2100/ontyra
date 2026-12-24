# The Ontyra daemon: REST + MCP on one port. SurrealDB runs as its own container (compose.yaml).
# Released as firefox2100/ontyra by .github/workflows/release.yml; to build one yourself:
#   docker build --build-arg VERSION=1.0.0 -t ontyra:local .
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
ARG VERSION=0.0.0
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_PREFERENCE=only-system \
    SETUPTOOLS_SCM_PRETEND_VERSION=${VERSION} UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
# the document parsers the ingestion worker uses
COPY packages/ingest-core ./packages/ingest-core
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --extra mcp --extra langchain --extra openai --extra ingest
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --extra mcp --extra langchain --extra openai --extra ingest

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 --home-dir /nonexistent ontyra
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 \
    ONTYRA_SERVER__HOST=127.0.0.1 ONTYRA_SERVER__PORT=8080 ONTYRA_MCP__ENABLED=true
USER ontyra
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=5 \
    CMD python -c "import os,urllib.request as u;u.urlopen('http://127.0.0.1:%s/health'%os.environ.get('ONTYRA_SERVER__PORT','8080'),timeout=2)"
ENTRYPOINT ["ontyra"]
CMD ["serve"]
