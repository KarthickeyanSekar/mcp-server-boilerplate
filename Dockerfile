# Pinned by digest (threat T10). Dependabot proposes updates.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ARG MCP_BUILD_ID=""
ENV MCP_BUILD_ID=${MCP_BUILD_ID}

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MCP_HOST=0.0.0.0 MCP_PORT=8000

WORKDIR /app
COPY pyproject.toml requirements.lock.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock.txt
COPY src ./src
RUN pip install --no-cache-dir --no-deps . && useradd --uid 10001 --no-create-home app

USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"
CMD ["mcp-server"]
