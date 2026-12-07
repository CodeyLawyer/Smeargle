# Smeargle: three targets from one file.
#   server  (default)  MCP server, port 8000, HEALTHCHECK on /health
#   crawler            indexer loop, no port
#   test               same code plus pytest (CI only; never deployed)
# No secrets are baked in: configuration comes from env files at run time.

FROM python:3.15-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY pyproject.toml ./
# Dependencies in their own layer: only re-run when pyproject.toml changes.
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'], sep=chr(10))" > /tmp/req.txt \
    && pip install -r /tmp/req.txt
COPY smeargle ./smeargle
RUN pip install --no-deps .

FROM python:3.15-slim AS base
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SMEARGLE_DATA_DIR=/data PORT=8000
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir /data && chown app:app /data
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY scripts/keys.py ./scripts/keys.py
COPY scripts/hide.py ./scripts/hide.py
USER app

FROM base AS crawler
CMD ["python", "-m", "smeargle.crawler", "--loop"]

FROM base AS test
USER root
COPY pyproject.toml ./
COPY scripts ./scripts
COPY tests ./tests
RUN pip install --no-cache-dir "pytest>=9,<10"
USER app
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--ignore=tests/test_no_secrets.py", "--ignore=tests/test_deploy_files.py"]

FROM base AS server
# Inside the container the server must listen on all interfaces (Caddy reaches it over the
# `edge` network; no port is published). Outside the image the default is loopback.
ENV SMEARGLE_HOST=0.0.0.0
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'), timeout=4)"]
CMD ["python", "-m", "smeargle.server"]
