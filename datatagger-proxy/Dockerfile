FROM python:3.11-slim

WORKDIR /app

# Non-root, like the elabmcp image.
RUN useradd --create-home --uid 10001 mcp

# Copy and install the datatagger-mcp library (pure MCP, no hosting).
# "mcp" without the [cli] extra: both entry points use argparse, so typer,
# rich and the rest of the CLI stack were never imported.
COPY datatagger-mcp/ /app/datatagger-mcp/
RUN pip install --no-cache-dir /app/datatagger-mcp/ --no-deps \
 && pip install --no-cache-dir "mcp>=2.2.0,<3" "httpx>=0.28.0"

# Copy and install the proxy
COPY datatagger-proxy/ /app/datatagger-proxy/
RUN pip install --no-cache-dir uvicorn fastapi starlette \
 && pip install --no-cache-dir -e /app/datatagger-proxy/

RUN mkdir -p /app/logs && chown -R mcp:mcp /app
USER mcp

EXPOSE 8000
ENV URL_PREFIX=/dt \
    PYTHONUNBUFFERED=1

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/status', timeout=4)"

CMD ["python", "-m", "datatagger_proxy"]
