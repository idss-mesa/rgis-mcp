# rgis-mcp: stateless Streamable HTTP image (MCP 2026-07-28). Keyless and read-only upstream.
# An independent client by IDSS-MESA at UNM; not operated or endorsed by EDAC.
#
# The Python base is pinned by version and digest. Keep the uv pin equal to UV_VERSION in
# .github/workflows/release.yml (tests/test_release.py checks both); add its @sha256 digest
# when it is next bumped (RELEASING.md).
FROM python:3.13.16-slim-trixie@sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /usr/local/bin/uv
# Build against the base image's interpreter so the runtime stage can run the venv.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-editable --no-install-project
COPY README.md LICENSE NOTICE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13.16-slim-trixie@sha256:bf44cdfcb76cd3b41e879bc058fc37ec5872002ccfde7fcb765e218cde0cd79c
LABEL org.opencontainers.image.title="rgis-mcp" \
      org.opencontainers.image.description="Independent MCP 2026-07-28 server for New Mexico RGIS (EDAC GSToRE v3); not operated or endorsed by EDAC" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="IDSS-MESA, University of New Mexico" \
      org.opencontainers.image.source="https://github.com/idss-mesa/rgis-mcp" \
      org.opencontainers.image.url="https://github.com/idss-mesa/rgis-mcp"
# The cache directory belongs to the service user before the VOLUME is declared, so a new
# named or anonymous volume starts owned by it (mode 0700).
RUN useradd --create-home --uid 10001 rgis \
    && install -d -o rgis -g rgis -m 0700 /var/cache/rgis-mcp
COPY --from=build --chown=rgis:rgis /app/.venv /app/.venv
USER rgis
WORKDIR /app
# Fails closed: only Host localhost:8080 / 127.0.0.1:8080 reach /mcp (DNS-rebinding guard).
# Behind a proxy set RGIS_MCP_SERVER__PUBLIC_BASE_URL (its host joins the allow-list) or
# override RGIS_MCP_SERVER__ALLOWED_HOSTS. /healthz and /readyz are not host-guarded.
# DNS_REBINDING_PROTECTION=true keeps the guard on even when ALLOWED_HOSTS is overridden
# with an empty value (an empty variable counts as unset): /mcp then refuses every Host
# (421) instead of accepting any. An open bind must say so with ...PROTECTION=false.
# The disk cache persists the D13 index across restarts (no re-crawl on every start) and
# keeps stale-if-error copies; it is capped by RGIS_MCP_CACHE__DISK_MAX_MB. One container
# per volume.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RGIS_MCP_SERVER__TRANSPORT=http \
    RGIS_MCP_SERVER__BIND_ADDRESS=0.0.0.0 \
    RGIS_MCP_SERVER__BIND_PORT=8080 \
    RGIS_MCP_SERVER__ALLOWED_HOSTS=localhost:8080,127.0.0.1:8080 \
    RGIS_MCP_SERVER__DNS_REBINDING_PROTECTION=true \
    RGIS_MCP_SERVER__LOG_LEVEL=info \
    RGIS_MCP_CACHE__DISK_DIR=/var/cache/rgis-mcp
VOLUME /var/cache/rgis-mcp
EXPOSE 8080
# The check reads the port the server was told to bind.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,sys,urllib.request; p=os.environ.get('RGIS_MCP_SERVER__BIND_PORT','8080'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{p}/healthz', timeout=4).status == 200 else 1)"
# No flags: the environment above (or docker run -e) controls transport and bind.
CMD ["rgis-mcp"]
