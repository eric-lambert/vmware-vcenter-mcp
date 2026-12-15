# vmware-vcenter-mcp over streamable HTTP.
#   docker build -t vmware-vcenter-mcp .
#   docker run -d -p 8000:8000 --env-file vcenter.env vmware-vcenter-mcp
FROM python:3.13-slim

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable && rm -rf /root/.cache

RUN useradd --system --uid 10001 mcp
USER mcp

ENV PATH="/app/.venv/bin:$PATH" \
    VCENTER_MCP_HTTP_HOST=0.0.0.0 \
    VCENTER_MCP_HTTP_PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

ENTRYPOINT ["vmware-vcenter-mcp", "--transport", "streamable-http"]
