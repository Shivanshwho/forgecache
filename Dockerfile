FROM python:3.11-slim AS builder

WORKDIR /src
COPY pyproject.toml README.md ./
COPY forgecache ./forgecache
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.11-slim

RUN useradd --create-home --shell /usr/sbin/nologin forgecache
WORKDIR /app
COPY --from=builder /install /usr/local
RUN mkdir -p /var/cache/forgecache && chown -R forgecache:forgecache /var/cache/forgecache

USER forgecache
EXPOSE 8085

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8085/health', timeout=2)" || exit 1

ENTRYPOINT ["python3", "-m", "forgecache.cli", "serve"]
CMD ["--host", "0.0.0.0", "--port", "8085", "--cache-dir", "/var/cache/forgecache", "--max-bytes", "104857600", "--token", "forge-ci-token"]
